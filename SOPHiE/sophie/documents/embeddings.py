"""Replaceable embedding-provider layer (CD-002 §7).

Architecture contract
---------------------
GLINX stores provider OUTPUT next to its evidence, never truth. This
module defines the interface every embedding backend must satisfy, a
NULL provider (default: no vectors, lexical retrieval only), and one
deliberately NON-SEMANTIC deterministic stub used to test the plumbing.

Honesty rules enforced in code:
* A provider must declare `semantic` truthfully. The stub declares
  False; nothing in the retrieval path may present non-semantic
  vectors as semantic results — the flag travels with every hit.
* No provider may fetch models at runtime. Providers are registered
  explicitly by name; unknown names FAIL CLOSED. Model download and
  activation require human approval and stay outside this process.
* Every stored vector binds passage_id + provider@version +
  text_sha256-at-embed-time, so staleness is mechanically detectable
  after document updates.

Future local backends (when a human authorizes a model) register here;
the Qdrant integration replaces `vector_search`'s brute-force scan with
a server-side ANN query behind the SAME function signature — no caller
changes. See docs/GLINX_SEMANTIC_RETRIEVAL_DESIGN.md.
"""
from __future__ import annotations

import hashlib
import math
import struct
from collections.abc import Callable
from dataclasses import dataclass


class EmbeddingError(Exception):
    """Provider-level failure. Callers degrade to lexical, never guess."""


@dataclass(frozen=True)
class ProviderInfo:
    name: str            # stable id, e.g. "hash-stub@1"
    model: str           # model id or "nonsemantic-stub"
    dim: int
    semantic: bool       # TRUTHFUL declaration, surfaced in every hit
    max_texts: int       # per-call cap enforced by the runner
    max_input_chars: int


class EmbeddingProvider:
    """Interface. Implementations must be pure functions of text."""

    info: ProviderInfo

    def embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError


class NullProvider(EmbeddingProvider):
    """Default: embeddings disabled. Retrieval stays lexical."""

    def __init__(self):
        self.info = ProviderInfo("null@1", "none", 0, False, 0, 0)

    def embed(self, texts):
        raise EmbeddingError("embedding provider disabled (null): no model "
                             "is authorized on this host")


class HashStubProvider(EmbeddingProvider):
    """DETERMINISTIC STRUCTURAL STUB — NOT SEMANTIC INTELLIGENCE.

    Signed feature hashing over word tokens and character 3-grams into
    a fixed 256-dim L2-normalised vector. Similar texts sharing literal
    tokens score high; pure paraphrase scores zero. Its ONLY purpose is
    to exercise the embedding storage/retrieval contract while no
    authorized model exists. Results must always carry semantic=False.
    """

    def __init__(self, dim: int = 256):
        self.info = ProviderInfo("hash-stub@1", "nonsemantic-stub", dim,
                                 False, 64, 8000)

    def embed(self, texts):
        if len(texts) > self.info.max_texts:
            raise EmbeddingError(f"batch too large ({len(texts)} > "
                                 f"{self.info.max_texts})")
        dim = self.info.dim
        out = []
        for t in texts:
            if len(t) > self.info.max_input_chars:
                raise EmbeddingError("input longer than provider cap")
            v = [0.0] * dim
            toks = ["", *(w for w in t.lower().split() if w)]
            grams = [toks[i:i + 2] for i in range(1, len(toks))]
            feats = [w for w in toks[1:]] + [" ".join(g) for g in grams]
            low = t.lower()
            feats += [low[i:i + 3] for i in range(0, max(0, len(low) - 2), 2)]
            for f in feats:
                h = hashlib.sha256(f.encode()).digest()
                idx = int.from_bytes(h[:4], "little") % dim
                v[idx] += 1.0 if h[4] & 1 else -1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


_PROVIDERS: dict[str, Callable[[], EmbeddingProvider]] = {
    "null": NullProvider,
    "hash-stub": HashStubProvider,
}


def get_provider(name: str) -> EmbeddingProvider:
    """Registry lookup, fail closed. Unknown name is an error, never a
    silent default and never an implicit download."""
    key = name.split("@", 1)[0]
    ctor = _PROVIDERS.get(key)
    if ctor is None:
        raise EmbeddingError(
            f"unregistered embedding provider {name!r}: registered = "
            f"{sorted(_PROVIDERS)}; adding a backend requires code + "
            "human approval (no runtime model download)")
    return ctor()


def pack(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def unpack(blob: bytes) -> list[float]:
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


def embed_passages(store, enterprise: str, provider_name: str,
                   batch: int = 32) -> dict:
    """Incremental embedding of doc_passage rows for `enterprise`.

    A passage is (re)embedded when no row exists for
    (passage, provider), or its stored text_sha256 no longer matches
    the passage (document was versioned/updated). Rows for other
    providers and superseded passages are never touched here; history
    is preserved (rows are updated in place per (passage,provider) and
    the old vector's hash stays observable via document versions).
    """
    prov = get_provider(provider_name)
    info = prov.info
    if isinstance(prov, NullProvider):
        return {"provider": info.name, "embedded": 0, "skipped_current": 0,
                "limitations": ["embedding provider disabled (null): "
                                "lexical retrieval only"]}
    todo = store.con.execute(
        """SELECT p.id, p.text, p.text_sha256 FROM doc_passage p
           WHERE p.enterprise_id = ?
             AND NOT EXISTS (
               SELECT 1 FROM passage_embedding e
               WHERE e.passage_id = p.id AND e.provider = ?
                 AND e.text_sha256 = p.text_sha256)""",
        (enterprise, info.name)).fetchall()
    now = store.now()
    embedded = 0
    for i in range(0, len(todo), min(batch, info.max_texts)):
        chunk = todo[i:i + min(batch, info.max_texts)]
        vecs = prov.embed([r["text"] for r in chunk])
        for r, v in zip(chunk, vecs):
            if len(v) != info.dim:
                raise EmbeddingError("provider returned wrong dim")
            store.con.execute(
                """INSERT OR REPLACE INTO passage_embedding
                   (passage_id, enterprise_id, provider, model, dim,
                    vector, text_sha256, embedded_at, semantic)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (r["id"], enterprise, info.name, info.model, info.dim,
                 pack(v), r["text_sha256"], now, 1 if info.semantic else 0))
            embedded += 1
    store.con.commit()
    lim = ([] if info.semantic else
           ["provider is a NON-SEMANTIC structural stub: vectors encode "
            "shared literal tokens only; these are NOT semantic "
            "embeddings and must not be presented as such"])
    return {"provider": info.name, "model": info.model, "dim": info.dim,
            "semantic": info.semantic, "embedded": embedded,
            "candidates": len(todo), "limitations": lim}


def vector_search(store, enterprise: str, provider_name: str,
                  query_text: str, k: int = 10) -> dict:
    """Cosine top-k over stored vectors (brute force; synthetic-scale).

    Qdrant replacement point: this exact signature becomes an ANN
    query; callers stay unchanged. Stale rows (passage hash moved) are
    EXCLUDED — stale vectors never answer as current.
    """
    prov = get_provider(provider_name)
    info = prov.info
    n_stored = store.con.execute(
        "SELECT COUNT(*) c FROM passage_embedding WHERE enterprise_id=? "
        "AND provider=?", (enterprise, info.name)).fetchone()["c"]
    if n_stored == 0:
        return {"hits": [], "provider": info.name, "semantic": info.semantic,
                "limitations": ["no embeddings stored for this provider"]}
    qv = prov.embed([query_text])[0]
    rows = store.con.execute(
        """SELECT e.passage_id, e.vector, p.document_id, p.text,
                  p.text_sha256
           FROM passage_embedding e JOIN doc_passage p ON p.id = e.passage_id
           JOIN document d ON d.id = p.document_id
           WHERE e.enterprise_id=? AND e.provider=?
             AND e.text_sha256 = p.text_sha256
             AND d.status='current'""",
        (enterprise, info.name)).fetchall()
    scored = []
    stale = n_stored - len(rows)
    for r in rows:
        v = unpack(r["vector"])
        dot = sum(a * b for a, b in zip(qv, v))
        scored.append((dot, r))
    scored.sort(key=lambda x: (-x[0], x[1]["passage_id"]))
    lim = ([] if info.semantic else
           ["NON-SEMANTIC stub vectors: literal-token overlap only, "
            "not meaning; do not treat as semantic retrieval"])
    if stale:
        lim.append(f"{stale} stale embedding row(s) excluded (passage "
                   "content changed after embedding)")
    return {"provider": info.name, "model": info.model,
            "semantic": info.semantic, "k": k,
            "hits": [{"rank": i + 1,
                      "passage_id": r["passage_id"],
                      "document_id": r["document_id"],
                      "score": round(s, 6),
                      "text_sha256": r["text_sha256"],
                      "excerpt": r["text"][:180]}
                     for i, (s, r) in enumerate(scored[:k])],
            "limitations": lim}
