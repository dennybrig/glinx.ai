# EDDiE Roadmap

## v0.1.0 (current) — Foundation discovery
Core stdlib-only engine: scan/identify/hash/classify/report, 24 adapters,
incremental & resumable scans, security hardening, 93-test suite, 4 report
formats, agent JSON contract.

## v0.2 — Breadth & interfaces
- Adapters: parquet (optional pyarrow), MSG, PST, 7Z/RAR listing, legacy
  DOC/XLS/PPT via OLE streams, EPUB, DWG/DXF/STEP metadata.
- EXIF/full-image metadata; scanned-document heuristics (OCR hook).
- `eddie mcp` — Model Context Protocol server wrapping the existing
  command set (localhost only).
- REST API (localhost, token-auth) for orchestration frameworks.
- Python SDK convenience façade (`eddie.sdk.run_pipeline()`).
- Near-duplicate detection (SimHash over sampled text) — research.
- PostgreSQL DataStore backend behind existing abstraction.

## v0.3 — Semantic layer (LLM-assisted, local-only)
- LLMClassifier implementation against a configured local OpenAI-compatible
  endpoint; strictly opt-in, evidence-first, never cloud.
- Entity resolution preparation: candidate clusters with provenance.
- Ingestion planning: per-source complexity scores and recommended
  connectors feeding GLINX ingestion engines.

## Explicit non-goals (all versions)
- Executing discovered code/SQL, extracting encrypted or unknown archives.
- Cloud LLM usage, telemetry, or any network requirement in core.
- Full-text semantic search / knowledge graph (owned by other GLINX
  engines); EDDiE stops at discovery facts and hints.
- OS-enforced sandboxing (operational responsibility — see SECURITY.md).
