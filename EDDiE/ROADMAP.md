# EDDiE Roadmap

## v0.1.2 (current) — Security, scalability & analytical consistency
Unified sensitive-information protection (keyed pseudonyms + credential
redaction), descriptor-safe source access, transactional generation
publication with change/staleness invalidation, bounded index-driven
relationship discovery (10 000-file benchmark ~1 s), hardened OS-boundary
runners + admin procedure. 194-test suite. Corporate-pilot remains
BLOCKED on the admin-enabled OS isolation boundary (SECURITY.md).

## v0.1.1 — Corrective release
Twelve acceptance defects fixed (EDD-001…012): correct status counters,
relationship idempotency, PII masking, comprehensive --full pipeline,
dimensioned quality, canonical content identity, ERP-noise suppression,
evidence-gated relationships, per-dataset recommendations, report/spec
model, OS-boundary scripts.

## v0.1.0 — Foundation discovery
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

## v0.1.3 (current) — Correctness, integration & secure-deployment readiness
Released on this host for SYNTHETIC use. Corporate pilot remains NO-GO
until an administrator completes ops/ADMIN_BOUNDARY.md §6 on the target
host (OS-enforced isolation blocked here: AppArmor userns restriction,
no setuid bwrap, no docker.sock access). Next: admin dry-run of the
gateway policy on a docker-capable staging host; wire a real submission
transport for agent requests (queue/service); quota provisioning on the
deployment volume.
