# Changelog

## v0.1.1 — 2026-12-05 (corrective release)
Fixes for defects found in human-supervised functional acceptance testing
(EDD-001 … EDD-012). Schema version 2, auto-migrated in place.

### Fixed
- **EDD-001** `status` reported 0 files/errors: scans counters are now
  split into cumulative inventory (`files_seen`, `bytes_seen`) vs
  latest-run deltas (`run_new/changed/unchanged/errors/gone`); `status`
  and reports read live totals from the files table via
  `DataStore.scan_totals()` — status/inventory/report reconcile exactly.
  Incremental scans no longer touch cumulative columns.
- **EDD-002** duplicate relationship/entity rows on repeated analysis:
  root cause was plain INSERT per run with no logical identity. Added
  UNIQUE indexes on the logical identities (inspections(file_id),
  classifications(file_id,category,method), sensitive(file_id),
  entities(scan_id,etype,value,file_id), relationships(scan_id,file_a,
  file_b,basis)) with upsert/ignore semantics; migration dedups existing
  rows first. History preserved separately in `events`.
- **EDD-003** raw PII lifecycle: e-mails, CURPs and SSNs are now scrubbed
  (deterministic masking) from every persisted payload, entity value and
  report export; detection coverage (scanned/skipped/window/note) is
  reported and every report states this is NOT an exhaustive DLP pass.
- **EDD-005** quality methodology replaced: 7 separated dimensions
  (readability, structure, completeness, consistency, coverage,
  readiness + composite score over assessable dimensions only); score
  NULL = NOT_ASSESSED — metadata-only/unsupported files are never
  credited a good score; small-sample missing/duplicate rates are noted,
  not penalized; duplicate issue observations deduped; security findings
  excluded from the score. Synthetic-corpus average is now computed over
  the 47 assessable files (12 NOT_ASSESSED listed separately).
- **EDD-007** classification specificity: whole-segment path matching
  (no more `ti` matching "sintética"), filename vs directory signals
  scored independently, content matched against payload VALUES only
  (dict keys no longer match — 'excerpt' contained 'erp'), emission
  requires a specific signal; IT category dropped from 26 to 4 files,
  ERP-related section now token-evidenced only, ambiguous files land in
  `uncategorized` with weak candidates recorded as evidence.
- **EDD-008** relationship honesty: computed on canonical content
  identities (duplicate copies can't relate to each other), scores
  bounded to ≤0.85, every relationship carries kind
  (shared_entity_reference | candidate_join), shared-value counts,
  coverage, cardinality hint, confidence justification and sampling
  limitation. 48 inflated relationships → 26 evidenced ones.

### Added
- **EDD-004** `eddie discover --source PATH --full [--resume]
  [--report-format F]`: one-command comprehensive workflow; every stage
  (inspect/classify/quality/sensitive/entities/report) records explicit
  state (completed | completed_partial | failed; absent = NOT_EXECUTED).
  Standalone commands record the same states.
- **EDD-006** canonical content identity: `contents` table keyed on
  FULL SHA-256; `files.content_id`; partial hashes never grant identity;
  duplicate analysis de-duplicated; all locations/provenance preserved;
  no source files touched.
- **EDD-009** per-dataset ingestion recommendations consuming
  classification value, quality readiness, parser capability, duplicate
  status, sensitivity and relationship degree
  (`ingest_first/ingest/restricted_ingest/repair_then_ingest/
  skip_duplicate/defer_unsupported/defer`) with blockers and
  prerequisites; sensitive datasets never get unrestricted recommendations.
- **EDD-010** report improvements: stage-status table, zero findings vs
  NOT_EXECUTED distinction, coverage blocks, totals vs displayed
  subsets, unique contents vs physical files, unique entities vs
  mentions, verified/inferred labeling, ERP section evidence-gated.
- **EDD-011** acceptance suite (`tests/test_acceptance.py`, 19 tests):
  full workflow on fresh DB, repeated-run logical-count stability,
  generator-derived ground truth, source-fingerprint integrity.
- **EDD-012** isolation work + scripts (`ops/`): attack-resistance tests
  (symlink escape, traversal names, prompt injection, active content,
  archive expansion, resource bounds); OS-level read-only via
  bwrap/docker documented with the exact verified host blocker
  (AppArmor restricts unprivileged user namespaces; bwrap not setuid;
  docker.sock not accessible to this user) and an admin procedure.

### Tests
- 93 → **124 tests**, all green (1 documented skip: the bwrap boundary
  test, pending admin enablement).

## v0.1.0 — 2026-12-05
First functional release of the Enterprise Data Discovery Engine (GLINX).

### Added
- Stdlib-only core: config, SQLite (WAL) store with versioned schema,
  signature-first file identification, threaded scanner (bounded, resumable,
  incremental, symlink-escape refusal, per-file error isolation).
- 24 format adapters: CSV/TSV/XLSX/XLSM/JSON/JSONL/XML/SQLite/SQL-dump,
  PDF/DOCX/TXT/MD/HTML/RTF/OLE, EML/MBOX, PNG/JPEG/GIF/BMP/TIFF,
  ZIP/TAR/GZIP (+7z/RAR signature-only).
- Evidence-backed classification (19 enterprise categories), quality
  scoring, sensitive-information detection (MX RFC/CURP/phone, email,
  card+Luhn, SSN, secret assignments) with masked-at-rest storage,
  entity/relationship hint discovery.
- Reports: JSON, CSV (multi-file), Markdown, self-contained HTML dashboard
  (EDDiE · powered by GLINX, no JS, escaped).
- CLI `eddie` (9 subcommands, `--json` machine contract, dry-run, limits)
  and importable Python API; JSON tool specification.
- Synthetic enterprise corpus generator (fictional Mexican industrial-safety
  company, 59 files incl. adversarial fixtures).
- Test suite: 93 tests (unit, integration, pipeline, security) + 20-run
  incremental soak.
- Documentation set: README, ARCHITECTURE, SECURITY, CAPABILITIES,
  AGENT_GUIDE, DECISIONS, ROADMAP, PROGRESS, CHANGELOG.

### Fixed (pre-release)
- pysqlite prepared-statement cache race causing intermittent re-tagging of
  unchanged files during incremental scans (reads now execute+fetch
  atomically under the connection lock — ADR-003).
- OOXML subtype detection, threaded DB access, incremental visit_seq
  bookkeeping, drain-loop starvation, several adapter payload bugs.
