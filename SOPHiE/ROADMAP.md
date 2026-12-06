# SOPHiE roadmap (as of v0.1.0)

Status legend: **implemented** (v0.1.0, tested) · **partial** ·
**proposed** (designed, not built) · **deferred** (explicitly out).

## Implemented (v0.1.0)

EDDiE contract v1; full extraction CSV/TSV/JSON/JSONL/SQLite/XLSX;
deterministic normalization (Decimal money, ES/EN, no TZ/unit guessing);
ontology v1 + mapping profiles; canonical identity with candidates;
evidence-backed relationships; atomic knowledge generations (idempotent,
supersede/retract, rollback-tested); provenance chain; allowlisted query
API + tool spec; sensitive-value chokepoint policy; enterprise isolation;
CLI with exit semantics; fabric reports + self-contained HTML graph;
business-query demos with independent ground truth; 1k/10k/100k
benchmarks with accuracy.

## Partial (v0.1.0)

- Temporal knowledge: bitemporal COLUMNS stored (effective time,
  observed_at, generation); bitemporal query surface proposed.
- Access control: metadata propagated end-to-end; enforcement proposed.
- Incremental sync: snapshot-aware rebuild is real (idempotent,
  supersede/retract); record-level CDC proposed.

## Proposed (next releases, no code yet)

- PDF/document extraction; OCR; email+attachment ingestion; engineering
  drawing interpretation (multimodal models behind an adapter — the
  fabric stays model-agnostic).
- Local embedding models + Qdrant vector index; semantic chunking;
  hybrid (lexical+vector+graph) search behind the same allowlisted API.
- Graph-database adapter (Neo4j et al.) for deep traversal; PostgreSQL
  storage adapter; private object storage for original evidence.
- Advanced entity resolution (typed similarity scoring producing
  candidates with evidence, still never auto-merging).
- Change data capture + live connectors (ERP/CRM) with continuous
  synchronization; business metric definitions (governed calcs);
  governed query execution (per-user quotas/auditing).
- EvA integration: tool-spec-driven conversation over verified knowledge
  only; EvA never sees raw sources.
- Multi-user authorization (roles, row-level policy enforcement);
  deployment packaging + operational monitoring.

## Deferred (explicitly NOT planned for the near term)

Real-time streaming ingestion; write-back to source systems; any
cloud/external AI dependency (architectural prohibition, not schedule).

Rule held throughout: nothing above was implemented merely to populate
this roadmap.
