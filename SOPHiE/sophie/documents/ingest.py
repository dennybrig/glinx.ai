"""Document ingestion (CD2-02/CD2-04/CD2-07): incremental, hash-versioned,
provenance-preserving, with identifier-mention linking.

Invariants:
- Content hash is the version key. Same bytes → unchanged (no churn).
- Superseded document versions and their passages are RETAINED.
- A missing file in a partial export never proves deletion; only an
  explicit --full re-ingest marks documents status='missing' (rows are
  never deleted).
- Document→entity mentions are CANDIDATE edges (rel_type='DOC_MENTIONS',
  method='document_identifier_mention'): the identifier occurrence is
  certain, the semantic link is documentary evidence, not a verified
  transactional fact. They never appear in strict views or totals and
  can never become verified without an explicit confirmation step.
- The FTS index is derived and rebuildable; it is rebuilt for a document
  version on ingest and can be rebuilt wholesale (rebuild_index).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..identity.resolution import _norm_id
from .extract import (DOC_TYPES, MAX_DOC_BYTES, sha256_bytes, extract)

# SYN-<NS>-<id> synthetic identifiers; also ALM-* warehouse codes
MENTION_RE = re.compile(
    r"\bSYN-[A-Z]{2,6}-[0-9][A-Za-z0-9._-]*\b|\bALM-[A-Z]{2,4}\b")

EXTRACTOR_ID = "sophie-docs-1"


def _doc_entity(store, enterprise_id: str, doc_key: str, title: str | None):
    """Documents participate in the graph as canonical Document entities."""
    row = store.con.execute(
        "SELECT id FROM entity WHERE enterprise_id=? AND etype='Document'"
        " AND canonical_key=?", (enterprise_id, doc_key)).fetchone()
    if row:
        return row["id"]
    return store.con.execute(
        "INSERT INTO entity(enterprise_id,etype,canonical_key,display_name,"
        "status,created_run,first_seen,updated_at) VALUES(?,'Document',?,?,"
        "'active',NULL,?,?)",
        (enterprise_id, doc_key, title or doc_key, store.now(),
         store.now())).lastrowid


def _connect_generation(store) -> int:
    row = store.con.execute(
        "SELECT id FROM knowledge_generation WHERE stage='connect'"
        " AND status='committed' ORDER BY id DESC LIMIT 1").fetchone()
    return row["id"] if row else 0


def _purge_version_fts(store, document_id: int):
    ids = [r["id"] for r in store.con.execute(
        "SELECT id FROM doc_passage WHERE document_id=?",
        (document_id,))]
    for pid in ids:
        store.con.execute("DELETE FROM passage_fts WHERE passage_id=?",
                          (str(pid),))


def _index_document(store, enterprise_id: str, doc_id: int, ed):
    """(Re)build passages + FTS for a freshly created document row."""
    for p in ed.passages:
        phash = sha256_bytes(p.text.encode("utf-8"))
        pid = store.con.execute(
            "INSERT INTO doc_passage(document_id,enterprise_id,ordinal,kind,"
            "section_path,start_char,end_char,text,text_sha256)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (doc_id, enterprise_id, p.ordinal, p.kind, p.section_path,
             p.start_char, p.end_char, p.text, phash)).lastrowid
        store.con.execute(
            "INSERT INTO passage_fts(passage_id,enterprise_id,document_id,"
            "text) VALUES(?,?,?,?)",
            (str(pid), enterprise_id, str(doc_id), p.text))
    return len(ed.passages)


def _link_mentions(store, enterprise_id: str, doc_id: int, doc_entity: int,
                   doc_key: str, gen: int):
    """Identifier occurrences → candidate DOC_MENTIONS edges with evidence.

    Returns count of NEW candidate edges (idempotent per pair via the
    partial unique index on active relationships)."""
    new = 0
    passages = store.con.execute(
        "SELECT id, ordinal, text, text_sha256 FROM doc_passage"
        " WHERE document_id=? ORDER BY ordinal", (doc_id,)).fetchall()
    for ps in passages:
        tokens = sorted(set(MENTION_RE.findall(ps["text"])))
        for tok in tokens:
            try:
                norm = _norm_id(tok)
            except ValueError:
                continue
            tgt = store.con.execute(
                "SELECT a.entity_id FROM entity_alias a JOIN entity e"
                " ON e.id=a.entity_id WHERE a.enterprise_id=?"
                " AND a.normalized_value=? AND a.revoked_at IS NULL"
                " AND a.decision='confirmed' AND e.etype!='Document'"
                " LIMIT 1", (enterprise_id, norm)).fetchone()
            if tgt is None or tgt["entity_id"] == doc_entity:
                continue
            ev_id = store.con.execute(
                "INSERT INTO evidence(dataset_id,rel_path,sheet,record_no,"
                "locator,content_sha256,extraction_version,method,"
                "observed_at,quality,authorization) VALUES("
                "NULL,"        # dataset_id
                "?,"           # rel_path
                "?,"           # sheet
                "?,"           # record_no
                "?,"           # locator
                "?,"           # content_sha256
                "?,"           # extraction_version
                "'document_extraction',"   # method
                "?,"           # observed_at
                "'source_record',"         # quality
                "'internal'"               # authorization
                ")",
                (doc_key, None, ps["ordinal"],
                 f"doc:{doc_id}:passage:{ps['id']}", ps["text_sha256"],
                 EXTRACTOR_ID, store.now())).lastrowid
            c = 0
            rejected = store.con.execute(
                "SELECT 1 FROM relationship WHERE enterprise_id=?"
                " AND rel_type='DOC_MENTIONS' AND src_entity=? AND"
                " dst_entity=? AND status='rejected' LIMIT 1",
                (enterprise_id, doc_entity, tgt["entity_id"])).fetchone()
            # CD3-08: a human-rejected mention is never resurrected by
            # re-ingestion; it stays rejected until a human reopens it.
            if not rejected:
                c = store.con.execute(
                    "INSERT OR IGNORE INTO relationship(enterprise_id,rel_type,"
                    "src_entity,dst_entity,status,method,score,generation,"
                    "evidence_id,dataset_ref,record_ref,created_at)"
                    " VALUES(?,'DOC_MENTIONS',?,?,'candidate',"
                    "'document_identifier_mention',NULL,?,?,?,?,?)",
                    (enterprise_id, doc_entity, tgt["entity_id"], gen, ev_id,
                     doc_key, f"passage:{ps['ordinal']}",
                     store.now())).lastrowid
                if c:
                    new += 1
                    store.con.execute(
                        "INSERT INTO candidate_review(enterprise_id,"
                        " relationship_id, action, actor, reason, generation,"
                        " created_at) VALUES(?,?,?,?,?,?,?)",
                        (enterprise_id, c, "proposed",
                         "system:document_ingest",
                         f"identifier mention in {doc_key} "
                         f"passage:{ps['ordinal']}", gen, store.now()))
    return new


def _thread_emails(store, enterprise_id: str, gen: int):
    """EMAIL_REPLIES_TO candidate edges via In-Reply-To within the corpus."""
    docs = store.con.execute(
        "SELECT id, doc_key, meta_json FROM document WHERE enterprise_id=?"
        " AND status='current' AND doc_type='eml'",
        (enterprise_id,)).fetchall()
    by_mid = {}
    for d in docs:
        meta = json.loads(d["meta_json"] or "{}")
        mid = (meta.get("message_id") or "").strip()
        if mid:
            by_mid[mid] = d
    n = 0
    for d in docs:
        meta = json.loads(d["meta_json"] or "{}")
        irt = (meta.get("in_reply_to") or "").strip()
        if not irt or irt not in by_mid:
            continue
        parent = by_mid[irt]
        src = _doc_entity(store, enterprise_id, d["doc_key"], None)
        dst = _doc_entity(store, enterprise_id, parent["doc_key"], None)
        if src == dst:
            continue
        c = 0
        rejected = store.con.execute(
            "SELECT 1 FROM relationship WHERE enterprise_id=?"
            " AND rel_type='EMAIL_REPLIES_TO' AND src_entity=?"
            " AND dst_entity=? AND status='rejected' LIMIT 1",
            (enterprise_id, src, dst)).fetchone()
        if not rejected:
            c = store.con.execute(
                "INSERT OR IGNORE INTO relationship(enterprise_id,rel_type,"
                "src_entity,dst_entity,status,method,score,generation,"
                "dataset_ref,record_ref,created_at) VALUES(?,'EMAIL_REPLIES_TO',"
                "?,?,'candidate','email_in_reply_to',NULL,?,?,?,?)",
                (enterprise_id, src, dst, gen, d["doc_key"],
                 f"in_reply_to:{irt}", store.now())).lastrowid
            if c:
                n += 1
                store.con.execute(
                    "INSERT INTO candidate_review(enterprise_id,"
                    " relationship_id, action, actor, reason, generation,"
                    " created_at) VALUES(?,?,?,?,?,?,?)",
                    (enterprise_id, c, "proposed",
                     "system:document_ingest",
                     f"In-Reply-To header {irt} in {d['doc_key']}",
                     gen, store.now()))
    return n


def ingest_documents(store, enterprise_id: str, root: str | Path,
                     full: bool = False) -> dict:
    """Incremental ingest. Returns stats; commits once at the end."""
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"document root not found: {root}")
    gen = _connect_generation(store)
    stats = {"ingested": 0, "updated": 0, "unchanged": 0, "skipped": 0,
             "missing_marked": 0, "passages": 0, "mentions_new": 0,
             "thread_edges_new": 0, "not_present_partial_export": 0,
             "symlinks_skipped": 0, "changed_keys": [],
             "limitations": []}
    seen_keys = set()
    all_entries = sorted(root.rglob("*"))
    syms = [p for p in all_entries if p.is_symlink()]
    if syms:
        stats["symlinks_skipped"] = len(syms)
        stats["limitations"].append(
            f"{len(syms)} symlink(s) under root ignored: documents"
            " must be real files inside the declared ingest root"
            " (symlinks can escape it)")
    files = [p for p in all_entries if p.is_file() and not p.is_symlink()]
    for fp in files:
        rel = fp.relative_to(root).as_posix()
        if fp.name.startswith("_"):
            continue  # sidecar/instructions files are never documents
        ext = fp.suffix.lower()
        if ext not in DOC_TYPES:
            stats["skipped"] += 1
            continue
        raw = fp.read_bytes()
        if len(raw) > MAX_DOC_BYTES:
            stats["skipped"] += 1
            stats["limitations"].append(
                f"{rel}: exceeds {MAX_DOC_BYTES} bytes; not ingested")
            continue
        seen_keys.add(rel)
        sha = sha256_bytes(raw)
        cur = store.con.execute(
            "SELECT id, content_sha256, version FROM document"
            " WHERE enterprise_id=? AND doc_key=? AND status='current'",
            (enterprise_id, rel)).fetchone()
        if cur and cur["content_sha256"] == sha:
            stats["unchanged"] += 1
            continue
        ed = extract(DOC_TYPES[ext], raw)
        stat = fp.stat()
        maxv = store.con.execute(
            "SELECT MAX(version) v FROM document WHERE enterprise_id=?"
            " AND doc_key=?", (enterprise_id, rel)).fetchone()["v"] or 0
        version = maxv + 1
        if cur:
            _purge_version_fts(store, cur["id"])
            store.con.execute(
                "UPDATE document SET status='superseded' WHERE id=?",
                (cur["id"],))
            stats["updated"] += 1
            stats["changed_keys"].append(rel)
        else:
            # a document previously marked 'missing' that reappears gets a
            # NEW version row; status history is never rewritten backwards
            store.con.execute(
                "UPDATE document SET status='superseded'"
                " WHERE enterprise_id=? AND doc_key=? AND status='missing'"
                " AND content_sha256!=?", (enterprise_id, rel, sha))
            stats["ingested"] += 1
            stats["changed_keys"].append(rel)
        import time as _t
        src_mod = _t.strftime("%Y-%m-%dT%H:%M:%S%z",
                              _t.localtime(stat.st_mtime))
        doc_id = store.con.execute(
            "INSERT INTO document(enterprise_id,doc_key,version,doc_type,"
            "mime,title,bytes,content_sha256,src_modified,ingested_at,"
            "extractor,status,meta_json,limitations) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (enterprise_id, rel, version, ed.doc_type,
             {"txt": "text/plain", "md": "text/markdown",
              "html": "text/html", "eml": "message/rfc822",
              "json": "application/json"}[ed.doc_type],
             ed.title, len(raw), sha, src_mod, store.now(), EXTRACTOR_ID,
             "current", json.dumps(ed.meta, ensure_ascii=False),
             "; ".join(ed.limitations) or None)).lastrowid
        stats["passages"] += _index_document(store, enterprise_id, doc_id,
                                             ed)
        doc_entity = _doc_entity(store, enterprise_id, rel, ed.title)
        stats["mentions_new"] += _link_mentions(store, enterprise_id, doc_id,
                                                doc_entity, rel, gen)
    # missing-document semantics (CD2-07)
    present_missing = store.con.execute(
        "SELECT doc_key FROM document WHERE enterprise_id=?"
        " AND status='current'", (enterprise_id,)).fetchall()
    for r in present_missing:
        if r["doc_key"] in seen_keys:
            continue
        if full:
            row = store.con.execute(
                "SELECT id FROM document WHERE enterprise_id=? AND doc_key=?"
                " AND status='current'", (enterprise_id, r["doc_key"]
                                          )).fetchone()
            _purge_version_fts(store, row["id"])
            store.con.execute(
                "UPDATE document SET status='missing' WHERE id=?",
                (row["id"],))
            stats["missing_marked"] += 1
            stats["changed_keys"].append(r["doc_key"])
        else:
            stats["not_present_partial_export"] += 1
    stats["thread_edges_new"] = _thread_emails(store, enterprise_id, gen)
    store.con.commit()
    return stats


def rebuild_index(store, enterprise_id: str) -> int:
    """Rebuild the FTS index for all current passages (idempotent)."""
    store.con.execute("DELETE FROM passage_fts")
    rows = store.con.execute(
        "SELECT p.id, p.enterprise_id, p.document_id, p.text"
        " FROM doc_passage p JOIN document d ON d.id=p.document_id"
        " WHERE p.enterprise_id=? AND d.status='current'",
        (enterprise_id,)).fetchall()
    for r in rows:
        store.con.execute(
            "INSERT INTO passage_fts(passage_id,enterprise_id,document_id,"
            "text) VALUES(?,?,?,?)",
            (str(r["id"]), r["enterprise_id"], str(r["document_id"]),
             r["text"]))
    store.con.commit()
    return len(rows)


_IDENT_RE = re.compile(r"\b[a-z]{2,}(?:-[a-z0-9]*)*\d[a-z0-9-]*\b", re.I)


def fts_match_expr(query: str) -> str:
    """Build a SAFE FTS5 match expression. Plain terms are ORed
    (passage-level AND is too strict for multi-section documents; bm25
    ranks passages matching more/rarer terms first), each term quoted so
    user punctuation never reaches the FTS parser (syntax injection).
    Identifier-shaped tokens (SYN-OC-20250001) become PHRASES of their
    tokens and, when present, SCOPE the query to those identifiers: an
    identifier question is a lookup, so prose noise words ('documents',
    'find') must not flood results when the identifier matches nothing
    (that must surface as honest no_data)."""
    q = query or ""
    idents = [m.group(0) for m in _IDENT_RE.finditer(q) if "-" in m.group(0)]
    if idents:
        return " OR ".join(
            f'"{" ".join(re.split(r"-+", i))}"'.lower() for i in idents)
    words = [w for w in re.findall(r"\w+", q, re.UNICODE) if len(w) >= 3]
    if not words:
        raise ValueError("query contains no searchable terms")
    return " OR ".join(f'"{w}"' for w in words[:12])
