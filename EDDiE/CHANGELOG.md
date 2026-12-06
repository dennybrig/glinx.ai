# Changelog

## v0.1.3 — 2026-12-05 (correctness, integration & secure-deployment readiness)
Corrective release for requirements EDD-023 … EDD-040 identified during
independent human-operated acceptance testing of v0.1.2. Schema remains
version 3 (no migration needed; pseudonym tag scheme changed, see
EDD-028). Suite: **312 tests, 0 failures, 18 documented skips** (all
18 are OS-gated boundary probes blocked by this host — skips are
blockers, not passes). Acceptance report:
`reports/EDDiE_v0.1.3_ACCEPTANCE.md`.

### Fixed
- **EDD-023** `discover --out` exposes the output-directory capability
  through the public CLI; all four report formats (json/csv/markdown/
  html + `all`) honour it. The documented comprehensive command now
  runs with no Python workaround. Standalone `report --out` unchanged.
  Subprocess-tested end to end.
- **EDD-024** Exit semantics: `discover --full` no longer returns 0 on
  unsuccessful completion. Machine-readable outcome map now: 0 complete,
  1 execution failure, 2 authorization failure, 3 usage, 4 **partial
  completion**, 5 **security refusal**, 6 interrupted. Process exit
  code, `--json` status and pipeline `overall` agree (subprocess-tested).
- **EDD-026** New files now invalidate derived analysis (the invalidator
  considered only changed/gone). Restored files (which return as new)
  and re-canonicalised duplicates invalidate too; inventory revisions
  drive analytical freshness; unchanged datasets are not spuriously
  invalidated.
- **EDD-027** Report freshness is decided by a dedicated dependency
  fingerprint (inventory revision, per-stage generations, formats,
  destination, artifact existence, schema version), never the generic
  stage-freshness check. Missing artifacts are never "successful reuse";
  same-second regeneration writes `-2`/`-3` suffixed files so historical
  reports are never overwritten.
- **EDD-029** A skipped-on-resume stage keeps its prior analytical
  outcome (`status: "skipped"` + `analytical_outcome: completed|
  completed_partial|failed`); overall outcome is computed from
  analytical outcomes only — resume can no longer turn partial analysis
  into "completed success". (Documented assertion rename in
  `tests/test_generations_v012.py`, with a strengthened carry assertion.)
- **EDD-030** Cumulative unresolved inspection errors are exposed in
  report provenance (`provenance.unresolved_errors`) and keep the
  overall outcome `partial`; a successful incremental run cannot hide
  open adapter errors. Latest-run stats, cumulative coverage, active
  unresolved and resolved errors are distinguished.
- **EDD-031** Inspection revision semantics documented in provenance
  (`provenance.inspection`): one current row per file (freshness via
  inventory revision); the generation counter counts completed
  inspection executions for provenance.
- **EDD-028** Pseudonym tags were 16 base32 chars (80 bits) while the
  CLI claimed 128. Tags are now **26 chars = 130 effective bits** with
  scheme domain separation (`PSEUDONYM_SCHEME="p2-t130"` mixed into the
  MAC message): legacy tags are never produced and cryptographically
  unreachable under the same key. `PROTECTION_VERSION=0.1.3-p3` marks
  affected stages stale automatically; no silent interchanging of
  schemes (type/scope/key-version separation retained).

### Implemented
- **EDD-032** Corporate mode (`EDDIE_MODE=corporate`) fails CLOSED
  before any work on absent/unreadable/malformed/<256-bit keys, loose
  file modes, key-version mismatch, missing/default scope, or env-var
  keys (exit 5, `corporate_key_error`); no ephemeral degradation.
  `keys status` stays runnable as a non-disclosing diagnostic (exit 5
  when invalid). `rotation_fingerprint()` (non-secret) is baked into
  the sensitive/entities policy hashes so key/version/scope changes
  invalidate affected analysis. Cross-process identity stability proven
  with the same key across independent CLI invocations.
- **EDD-033** Restricted execution gateway (`eddie/gateway.py`):
  structured requests carry only dataset IDs; deny-all field policy
  (host-authority fields refused by name at any depth); administrator
  policy catalog (image by digest, run identity, limits, key reference,
  scope, exposure, per-agent grants); ExecutionSpec validated and
  digest-bound; append-only audit carrying no argv/secrets/paths;
  MockExecutor + evaluation-only scaffold CLI. No privileged service
  installed.
- **EDD-037** `ops/run_readonly_docker.sh` rewritten spec-driven:
  accepts only `--spec`; positional source/output, trailing arguments,
  `EDDIE_IMAGE/UID/GID` overrides and the live-repository mount removed;
  spec digest re-verified and structurally revalidated before exec
  (root uid, `--privileged`, `--cap-add`, docker.sock, host network all
  refused).
- **EDD-036** Deny-all `.dockerignore` (only `eddie/` + `schema/`
  included; explicit exclusions for Git, DBs, reports, keys, `.env`,
  `hermes_session_backup.json`, logs, venvs, fixtures); Dockerfile uses
  explicit enumerated COPY; `scripts/build_image.sh` (administrator)
  builds, writes a build manifest with the immutable image ID as the
  authority, and fails on forbidden image content.
- **EDD-038** Explicit container paths: `/source` ro, `/output` rw,
  `/output/eddie.db`, `/output/reports`, key mounted read-only at
  `/run/eddie/keys/pseudo.key`; source/output equality and ancestor/
  descendant overlap refused in both directions (normalised); key never
  under source/output; root filesystem read-only; tmpfs scoped
  (`noexec,nosuid,size=256m`).
- **EDD-039** Aggregate storage-bound verification in the runner
  (user quota detected OR dedicated volume ≤ 1.5× policy
  `limits.storage_mb`), fail-closed otherwise; `RLIMIT_FSIZE`
  documented as single-file-only and insufficient by itself.
- **EDD-040** `ops/ADMIN_BOUNDARY.md` rewritten around four identities
  (human admin / GLINX agent / trusted gateway service / container
  runtime uid), Docker-context-is-not-authorization rule, rootless
  feasibility checks (subuid/subgid, cgroup v2 delegation), 18-point
  independent verification checklist, rollback and an explicit
  authorization gate; manual read-only mounting declared insufficient.
- **EDD-034** `tests/test_isolation_v013.py`: app-level acceptance tests
  that pass now (integrity, key non-exposure, overlap refusal, gateway
  authorization, exposure, concrete limits) plus the 18-point
  OS-enforced checklist as real container probes, skipped with the
  exact recorded host blocker.
- **EDD-035** Benchmark ground-truth scoring
  (`reports/bench_relationships_v013.json`): precision/recall/F1 vs
  fixture truth (identifier + schema pairs). n=100 complete: P=1.0
  R=1.0; hot high-frequency pairs suppressed (zero false positives);
  n=1,000 and 10,000 budget-limited: P=1.0 with recall 0.444/0.044 —
  budget exhaustion now visible AS recall loss instead of hidden by
  matching expected counts.
- **EDD-025** (investigation) The 14-vs-13 sensitive-file discrepancy
  was a fixture difference: the v0.1.2 acceptance workspace contained
  an extra EDDiE-authored probe fixture (`IT/config_erp.txt`) from
  invalidation testing. Pristine corpus reproduces the independent
  result exactly (13 files / 293 detections, same per-type totals);
  detector unchanged. Errata noted in the acceptance report.

## v0.1.2 — 2026-12-05 (security, scalability & analytical consistency)
Corrective release for requirements EDD-013 … EDD-022 identified during
human-supervised security review of v0.1.1. Schema version 3, auto-migrated
in place (verified on a copy of `data/acceptance_v011.db`: all rows
preserved, `entities.origin` backfilled to `hint`, legacy rows adopted as
generation 1).

### Fixed / implemented
- **EDD-013** Unified detection+protection policy: one policy table now
  drives both detection and protection. Previously `_SCRUB_RES` covered
  only e-mail/CURP/SSN, so detected phone numbers, payment cards and
  secret assignments could reach storage. E-mail, phone_mx, RFC, CURP,
  SSN are pseudonymized; payment cards, passwords, API keys, auth tokens
  and credential assignments (`password=`/`api_key:`/connection strings,
  credential-named columns/fields) are fully REDACTED by default. PANs
  were removed from the business-identifier exemption list. A
  credential-column context short-circuit fixes a real defect found by
  the new tests (`classify_identity` returned `plain` for a secret in a
  credential column).
- **EDD-014** Keyed pseudonymization (`eddie/identity.py`): HMAC-SHA256,
  128-bit tags, type- and scope-separated MAC messages
  (`{etype}@{key_version}~{TAG}`). Deterministic within a scope
  (cross-file matching preserved — EDD-018); distinct identifiers do
  not collapse; different scopes/keys/versions produce different
  pseudonyms. Keys never in source/Git/logs/reports; `eddie keys
  generate|status` admin CLI (0600 file, key material never printed);
  env `EDDIE_PSEUDO_KEY_FILE`; absent/short/malformed key → ephemeral
  per-process key with an explicit warning (fail-safe); rotation
  documented (re-identification requires reprocessing).
- **EDD-015** Recursive payload protection (`scrub_payload`): dict keys,
  values, nested dicts, lists/tuples, numeric identifiers (validated
  digit-forms only — quantities/prices/dates untouched), and
  credential-context fields; collision-safe key mapping; JSON-safe
  serialization behaviour tested.
- **EDD-016** `eddie/safefile.py` SafeRoot: component-wise
  `openat`+`O_NOFOLLOW` from a held root fd, `fstat` on the opened
  descriptor (never a path check before open), regular-file-only
  (FIFOs rejected non-blocking — a real DoS found by the new tests),
  bounded reads, `(dev,ino,size,mtime_ns)` pinning that detects
  replacement between discovery and inspection. All 8 source-open sites
  rewired (zip/tar/gzip/docx/xlsx via validated fds; mailbox/sqlite via
  validate-then-path with residual-race documented). Adversarial tests:
  traversal, symlink substitution (file + parent dir), FIFO, inode swap
  with hidden mtime; refused content provably absent from the DB.
- **EDD-017** Sensitive findings follow current content: stage now
  replaces its whole generation (file with no hits → no current row);
  unreadable/refused files are `files_unassessed` (never "clean"),
  `completed_partial`, and the report states a failed assessment is not
  evidence of absence. Regression: add → detect → remove → rescan →
  old finding not current.
- **EDD-018** Entity identity: identity keys are pseudonyms/business
  IDs, never display-masked strings (`entities.id_kind`,
  `entities.display` separated); provenance `entities.origin`
  (hint|extract); fixture-verified: same-initial/domain e-mails stay
  distinct; same authorized id matches across files; cross-etype values
  never collide; scopes isolated.
- **EDD-019** Bounded index-driven relationship discovery: inverted
  indexes for identifier values and schema columns (no pairwise file
  loop), generic value/column suppression (min floor 2 — shared-by-2 is
  the strongest evidence, not noise), posting-list caps, candidate-pair
  and relationship budgets, time budget, deterministic rare-first
  expansion, batched persistence. Budget exhaustion ⇒ explicit
  `completed_partial` with coverage note, never silent truncation.
  Benchmark (scripts/bench_relationships.py, measured): 100 files
  0.026 s; 1 000 0.103 s; 10 000 0.978 s @ 320 MB peak; legacy v0.1.1
  loop measured on identical structures: 0.339 s @1k, 3.48 s @3k
  (1.47 GB) — quadratic; at 10k it is 49 995 000 combinatorial pairs
  (not executed; exceeds test memory cap).
- **EDD-020** Change invalidation: changed/gone files (and canonical
  twins of duplicates) have their inspections-derived rows deleted and
  stages marked stale; `--resume` skips only completed AND non-stale AND
  identical-policy-hash stages (policy fingerprint = SHA-256 over stage
  options — a detector/policy change cannot reuse stale results).
- **EDD-021** Explicit relationship kinds persisted in `basis`:
  `structural_similarity` | `shared_entity_reference` |
  `candidate_join`; structural similarity alone never claims shared
  identity; joins require identifier evidence + compatible columns and
  say VERIFY; cardinality is UNKNOWN without uniqueness/multiplicity
  evidence (identical distinct-value sets never prove 1:1). Positive and
  negative fixtures included (identical generic columns ⇒ no
  relationship).
- **EDD-022** Transactional generations: analytical stages publish via
  `commit_generation` (replace + insert + generation-pointer flip in
  ONE transaction). Fault injection at after_replace / after_insert /
  before_commit (test-only hook `EDDIE_FAULT_AT`) proves the previous
  generation stays current and no partial generation is visible.
  Reports carry provenance: inventory scan id, analytical generations,
  stale stages. Destructive `clear_classifications()` pre-delete removed.

### Changed (contract, additive)
- `relationships.basis` now stores the explicit kind (was legacy
  `shared_ids`/`shared_schema`); reports show `by_kind` and short `card`.
- `sensitive.detections_json` is now
  `{"detections": …, "protection_version": …}`; readers accept both shapes.
- Report JSON gains `provenance`, `coverage.files_scanned/
  files_unassessed/failures/protection_version`,
  `entities.protected_unique_entities` (contract key `coverage.scanned`
  preserved).
- `discover --report-format all` now valid (aligned with `report --format all`).
- New CLI: `eddie keys generate|status` (never prints key material).
- Error/exception text is scrubbed before display/JSON.
- Sensitive counts per scan are single-generation now: the v0.1.1
  baseline "478 e-mails" was a cross-scan sum of two identical passes
  (24 = 12×2 rows in the acceptance DB); the per-scan value 239 matches
  v0.1.2 exactly (verified against a migrated copy of
  `data/acceptance_v011.db`) — no detector regression.

### Tests
194 registered (124 preserved unchanged in substance + 70 new):
`tests/test_protection_v012.py` (31), `tests/test_safeaccess_v012.py`
(14), `tests/test_generations_v012.py` (13), `tests/test_relationships_v012.py`
(12) + 2 strengthened assertions in `tests/test_pipeline.py` (format-
independent protection checks — never weakened).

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
