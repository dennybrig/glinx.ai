# GLINX Semantic Retrieval Architecture (CD-002 §7)

Status legend: **[IMPLEMENTED+TESTED]** runs today with regression
tests · **[INTERFACE-READY]** contract exists, backend missing ·
**[BLOCKED]** requires human authorization.

## 1. Principles

1. **The fabric is the asset; models are interchangeable.** Embeddings
   are stored *inside* the SOPHiE SQLite fabric, always bound to
   `(passage_id, provider@version, text_sha256-at-embed-time)`. Any
   provider can be replaced and the corpus re-embedded without schema
   change; staleness is mechanically detectable, never silent.
2. **Honesty over appearance.** A provider must truthfully declare
   `semantic`. The only currently available non-null provider is a
   deterministic **non-semantic structural stub** for plumbing tests;
   every hit it produces carries `semantic: false` plus a limitation
   string saying the vectors encode literal-token overlap, not
   meaning. Nothing in the retrieval path can present stub output as
   semantic intelligence.
3. **No runtime downloads, ever.** Provider registration is by explicit
   name in code (`_PROVIDERS`); unknown names fail closed with an error
   naming the registered set. Model acquisition requires human
   approval and stays outside the engine process.
4. **No vendor lock-in.** The vector-search function signature
   (`vector_search(store, enterprise, provider, query_text, k)`) is
   deliberately vendor-neutral: the brute-force scan is the *current*
   implementation, and a Qdrant (or any ANN) backend replaces the
   function body, not the callers.

## 2. Layered retrieval [IMPLEMENTED+TESTED]

| Layer | Mechanism | Status |
|---|---|---|
| Lexical | SQLite **FTS5** (porter, unicode61) over structure-aware passages; identifier-shaped query terms become adjacency phrases and scope the query (unknown id → honest `no_data`, never noise) | implemented, 24+1 tests |
| Structured | allowlisted parameterized query ops (17) | implemented |
| Graph | typed relationship traversal, verified/candidate separation | implemented |
| Dense vectors | interface + storage + incremental embedding + cosine top-k (brute force, synthetic scale) + staleness exclusion + enterprise scoping | implemented with stub provider; **semantic quality BLOCKED** on an authorized model |
| Metadata/temporal filters | passage kind, document status, effective dates in structured layer | partial — combination into one hybrid call is next-cycle work |

EvA consumes retrieval only through the SOPHiE CLI contract; document
hits are cited as `passage_locator` references (doc/version/ordinal +
content hash), never as evidence-ledger rows (disclosed distinction).

## 3. Embedding provider interface [INTERFACE-READY]

`sophie/documents/embeddings.py`:

- `EmbeddingProvider.embed(texts) -> list[list[float]]` — pure function
  of text; caps on batch size and input length are declared, not
  assumed.
- `ProviderInfo(name, model, dim, semantic, max_texts, max_input_chars)`.
- Providers today: `null@1` (default; embeddings disabled) and
  `hash-stub@1` (`semantic=False`, signed feature hashing over
  tokens/2-grams/char-3grams, 256-dim, unit-norm — plumbing tests only).
- `embed_passages(store, enterprise, provider)` — incremental:
  (re)embeds exactly the passages whose stored hash diverges; idempotent
  (second run embeds 0); never touches other providers' rows.
- `vector_search(...)` — excludes rows whose passage hash moved
  (stale vectors never answer as current, disclosed in limitations);
  returns hits with score, hash and provider honesty fields.

CLI: `sophie embed status | run --provider P | query --provider P
--text ... --k N` (human/maintenance surface; EvA gets ops only via
contract).

Schema v2 adds `passage_embedding` via a real in-place migration
(v1 → v2 tested; older databases upgrade on first open, data intact;
newer-than-software is rejected).

## 4. What is BLOCKED and exactly why [BLOCKED]

- **No authorized embedding model exists on this host.** The running
  llama.cpp server serves the chat model (`Qwen3.8-Flash-Next-UD-IQ4_XS`)
  with `--models-max 1`; loading an embedding model would evict the
  gateway's model and requires a gateway-scheduled restart → human
  administrator action. Downloading a new model requires explicit
  approval (assignment §7, §12).
- Cross-language lexical gap (English question vs Spanish corpus →
  honest `no_data`) is *the* motivation for dense retrieval; the
  designed fix is embeddings, not translation heuristics.
- Until then: retrieval quality = FTS5 only, and the stub proves the
  contract, **not** semantic capability. No benchmark in this repo
  claims semantic accuracy.

## 5. Local embedding integration plan (for the human administrator)

Recommended profile for this host (GB10, ARM64, llama.cpp already in
use by the gateway):

1. Model: a small multilingual embedding GGUF (e.g. bge-m3-class,
   568-dim) served by llama.cpp's own `llama-server` **embedding
   endpoint** (`/v1/embeddings`) on a loopback port, separate from the
   gateway's chat server (avoids `--models-max 1` eviction), or as a
   second gateway-scheduled model slot.
2. New provider class in `sophie/documents/embeddings.py` (~40 lines):
   POST `/v1/embeddings`, model id pinned, `semantic=True`, dim taken
   from `ProviderInfo` and validated per response; API key from a
   mode-600 file path in env — engines never read credential values.
3. Ingestion is offline/batch (`sophie embed run`), query-time cost is
   one embed call + scan.
4. Retrieval evaluation gate before any EvA exposure: bilingual
   paraphrase-vs-negatives suite (recall@k, MRR) with thresholds;
   publish numbers per glinx-benchmark-accuracy (no thresholds → no
   claims).

## 6. Qdrant integration requirements (eventual ANN backend)

- **Data model:** collection per enterprise (hard tenant isolation at
  the API layer; never rely on payload filters alone); point id =
  SQLite `passage_embedding.rowid`; payload: passage_id, document_id,
  text_sha256, provider@version, model, kind, section_path,
  embedded_at.
- **Consistency:** Qdrant is a *cache/index of the fabric*, never a
  source of truth. SOPHiE SQLite stays authoritative; every point
  carries the passage hash; a background reconciliation job prunes
  points whose hash diverges from the fabric (same staleness rule as
  the brute-force path).
- **Versioning:** one collection (or named vector per collection) per
  provider@version; switching embedding model never mixes vector
  spaces in one ANN query.
- **Deployment constraint (assignment §12):** loopback/private
  network only — no public exposure; local single-node mode; no cloud.
- **API surface:** gRPC preferred locally; `search` with
  `filter(provider=...)`, `limit=k`, `with_payload`; upserts batched;
  deletion by document on re-ingest. The `vector_search` signature
  absorbs this without touching callers; results must still be
  re-validated against the fabric (existence + hash) before being
  cited to EvA.
- **Scale trigger:** brute-force cosine is fine to ~10⁵ passages
  (measured cost O(N·256)); Qdrant becomes justified with real corpus
  growth or multi-provider/hybrid reranking needs.

## 7. Hybrid retrieval (next cycle sketch)

Fuse FTS5 (lexical) + vector + structured/graph hits via Reciprocal
Rank Fusion (deterministic, no learned weights), keep per-source
limitations and honesty flags through fusion, and cap reranking to
candidates whose provenance resolves. Document-level claims keep the
documentary-vs-transactional typing already enforced in EvA answers.
