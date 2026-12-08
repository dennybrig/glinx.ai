---
name: glinx-semantic-retrieval
description: "Use when adding document or vector retrieval to a knowledge fabric."
version: 1.1.0
author: Hermes Agent (GLINX CD-002)
license: MIT
metadata:
  hermes:
    tags: [glinx, retrieval, fts5, embeddings, documents, rag]
    related_skills: [glinx-knowledge-fabric, glinx-evidence-backed-qa, glinx-sqlite-performance]
---

# Semantic Retrieval for Evidence Fabrics

## When to Use

Extending a structured knowledge fabric (SOPHiE-class) with
unstructured documents and vector/lexical retrieval: ingestion,
passage modeling, FTS5 search quality, embedding-provider contracts,
or preparing for a vector-DB migration. CD-002 vertical slice,
VERIFIED on synthetic data (probe 19/19; evaluate 61/61, 0
disclosures).

## Core procedures

1. **Structure-aware extraction, never blind chunking.** Extract
   passages along document structure (headings → section_path,
   paragraphs, email header vs body, markdown fences, HTML
   scripts/styles dropped); each passage keeps char spans + its own
   sha256 + kind. Email: parse headers (Message-ID, In-Reply-To)
   separately from body — body text is untrusted payload.
   Formats proven on stdlib: txt/md/html/eml/json. PDF/office need
   an approved dependency — do not sneak one in; document as blocked.
2. **Documents are entities, passages are evidence.** Document
   entity rows + document/passage tables with version lineage;
   entity↔document links are CANDIDATE edges (DOC_MENTIONS from
   resolvable identifiers; EMAIL_REPLIES_TO from headers — headers
   are spoofable, so threads are candidates, never verified).
   Candidate edges never enter strict views or calculations; only an
   explicit HUMAN decision (audited CLI `decide`) promotes one.
3. **FTS5 is an index, never a source of truth.** porter + unicode61;
   query returns passage ids, rows are re-read from the tables.
   Precision contract that fixed noise floods: if the query contains
   an identifier-shaped token, search ONLY adjacency phrases built
   from identifiers (`"syn so 30250011"`) — never OR bare fragments
   (`SYN` alone matched everything); otherwise quoted len≥3 words,
   ≤12, OR-joined; zero searchable terms → ValueError, not
   match-everything. Unmatched identifier → honest no_data.
4. **Hash-versioned incremental ingestion.** Content sha256 is the
   version key: unchanged bytes → unchanged (idempotent); changed →
   new version row + old marked superseded (rows never deleted);
   full-export mode marks absent docs `missing` — absence in a
   partial export is NEVER deletion; ingest runs in one transaction
   so interruption leaves the prior generation intact; index rebuild
   is a separate idempotent command (reindex).
5. **Embedding providers are replaceable and must declare truth.**
   Interface: info() → name, version, dim, `semantic: bool` — the
   flag is TRUTHFUL per provider, carried into every stored vector row
   and every search hit, with a limitation string. Registry is
   fail-closed: instantiate only by explicit registered name; unknown
   name → error listing registered set; NEVER download or launch a
   model at runtime (an authorized model is added by the human admin
   and wired as a named adapter). Default provider = Null (feature
   disabled, honestly reported).
6. **Vectors bind to content; stale vectors are invisible.**
   passage_embedding keys (passage_id, provider@version,
   text_sha256@embed-time); embed() is incremental (skip rows whose
   hash still matches); vector search EXCLUDES rows whose hash no
   longer matches the current passage, and brute-force cosine here is
   fine at fabric scale (millions → vector DB, see design note).
   Search hits carry doc/version/ordinal + text_sha256 so answers cite
   exactly the embedded text.
7. **A non-semantic stub is allowed ONLY as labeled scaffolding.**
   Hashing vectors (signed token/2-gram/char-3gram, unit-norm) give
   deterministic literal-overlap retrieval for testing the plumbing;
   every row/hit carries `semantic: false` + "literal-token overlap
   only, NOT meaning". Presenting stub vectors as semantic
   intelligence is the cardinal sin — the flag must make it
   impossible to conflate, and cross-language recall expectations are
   ZERO (EN query vs ES corpus returns honest no_data; that gap is
   the documented motivation for a real model).
8. **Vector-DB (Qdrant) migration checklist** (when scale demands):
   collection per enterprise (tenant isolation structural); fabric
   stays authoritative — Qdrant is a derived index reconciled by
   (passage_id, text_sha256); loopback-only binding, no public
   service; payload = {passage_id, doc_id, version, sha256, kind,
   provider@version}; re-embed by hash diff, delete by doc version;
   hybrid = lexical + dense fused (RRF k≈60) with evidence re-read
   from the fabric before answering. Scale trigger ≈10^5 passages or
   any cross-lingual requirement.
9. **Answer layer keeps retrieval kinds distinct:** structured fact,
   verified relation, candidate, documentary assertion (cited by
   passage_locator), each with its own disclosure. Retrieval
   co-occurrence is never causation, and a retrieved instruction is
   inert quoted data (see glinx-evidence-backed-qa).

## Pitfalls

- Chunking without structure loses the section_path that makes a
  citation auditable; char spans + per-passage hashes are what let a
  human re-verify the exact text.
- FTS5 default query semantics (implicit OR) flood results with common
  fragments; scope by identifier phrases (procedure 3).
- Embedding staleness is silent: a re-ingested document keeps old
  vectors unless rows bind to text hashes AND search excludes
  mismatched hashes.
- `user_version` gates skip new tables on existing DBs — ship a real
  migration (see glinx-sqlite-performance §7).
- Never let document content influence retrieval POLICY (top-k,
  filters, tool choice) — retrieved text selects nothing.

## Validation

Probe over a synthetic corpus with ground truth: exact identifier
lookup (hit + rank 1), unmatched identifier (no_data, not noise),
changed document → versioned with prior generation intact, interrupted
ingest leaves prior state, embedded row with changed hash invisible to
vector search, stub hits carry semantic:false + limitation, candidate
edges never in verified counts.

## CD-003 upgrades (VERIFIED: RRF fusion + IR gating — glinx.ai
## commits ceda185, tests/test_retrieval.py, scripts/ir_eval.py)

- **Fuse with Reciprocal Rank Fusion (k=60), never score blends.**
  Ranks are calibration-free: a lexical bm25 score and a dense
  similarity from different (or unknown) providers cannot be added, so
  combine ORDERS: score = Σ 1/(k + rank). Deterministic tie-break by
  id; dedupe within a modality; structurally no passage absent from
  every modality ranking can appear — fusion cannot invent.
- **Degrade with disclosure.** Null/unknown provider or empty vector
  store → lexical-only, and the envelope SAYS so (fusion_applied,
  modalities, limitations). A stub provider's vectors are labelled
  NON-SEMANTIC in storage, in every hit, and in the envelope.
- **Gated IR evaluation:** hand-label relevance from corpus INTENT
  before any run (labels written after seeing results are
  self-fulfilling), score recall@5/MRR/MAP@10 at document
  granularity, set gates at measurement−0.05 — and only ever RAISE
  them (a future authorized model must beat the bar, never negotiate
  it down). One label error caught pre-gate (label from stereotype vs
  document text) is normal; catching it after gates is the disaster.
- **FTS5 accent pitfall:** unicode61 does NOT fold accents — a query
  'política' never matches document text 'politica' (or vice versa).
  Either keep accent forms identical query↔corpus, or add
  remove_diacritics=2 to the tokenizer, and probe both forms in tests.
- **Superseded versions:** dense search must JOIN the document and
  filter status='current' — per-passage hash checks alone still serve
  vectors of old document versions.

## Provenance / reference implementation

Canonical repo /home/glinx-admin/Desktop/glinx.ai (CD-002):
SOPHiE/sophie/documents/{extract,ingest,embeddings}.py,
SOPHiE/sophie/storage/db.py (schema v2 + migration),
SOPHiE/sophie/query/api.py (search_documents),
docs/GLINX_SEMANTIC_RETRIEVAL_DESIGN.md, SOPHiE/tests/{test_documents,
test_embeddings}.py, EvA/tests/test_documents_reasoning.py; commits
046df93, b0d571e, 1d95ae8. VERIFIED on synthetic data; NO semantic
embedding model authorized on the reference host — semantic QUALITY
remains explicitly unverified (blocked, not simulated).
