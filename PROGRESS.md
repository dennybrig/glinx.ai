# EDDiE — Implementation Status

Last updated: 2026-12-05 (CST) · Version **0.1.1** · Branch `main`

## Status: v0.1.1 corrective release complete — 124/124 tests green
(1 documented skip). Independent human verification procedure:
`reports/EDDiE_v0.1.1_ACCEPTANCE.md`.

## v0.1.1 corrective assignment (EDD-001 … EDD-012) — ALL COMPLETE
- **EDD-001** ✔ status/inventory/report reconciliation: scans table now
  separates cumulative inventory (`files_seen/bytes_seen`) from
  latest-run deltas (`run_*`); `status` and reports compute live totals
  from the files table (`scan_totals`). Incremental runs never reset
  cumulative metrics (acceptance test asserts files==59 after a second
  scan with 0 new).
- **EDD-002** ✔ idempotent analysis: logical identities + UNIQUE indexes
  (inspections(file_id), classifications(file_id,category,method),
  sensitive(file_id), entities(scan_id,etype,value,file_id),
  relationships(scan_id,file_a,file_b,basis)); upsert/ignore writers;
  migration dedups legacy rows; `events` keeps execution history.
  Acceptance test runs full analysis 3× — stable logical counts, 0 dup
  identities.
- **EDD-003** ✔ sensitive lifecycle: e-mails/CURP/SSN scrubbed
  (deterministic mask) at every persistence point (inspection payloads,
  entity rows, all four report formats); coverage block (scanned /
  skipped-by-reason / window / not-an-exhaustive-DLP note) stored and
  rendered; RFC/card kept as business keys (documented). Tests assert no
  raw CURP in any table or in the JSON report.
- **EDD-004** ✔ `discover --full` orchestrates inspect→classify→quality→
  sensitive→entities→report with explicit stage states
  (completed/completed_partial/failed/absent=NOT_EXECUTED); `--resume`
  skips completed stages; failed stage → section shows FAILED with the
  error, never "0 findings"; standalone commands record the same states.
- **EDD-005** ✔ dimensioned quality (readability/structure/completeness/
  consistency/coverage/readiness + composite over assessable dims only);
  NULL = NOT_ASSESSED; unsupported/metadata-only never credited;
  small-sample context rules; duplicate issues deduped; security
  findings excluded. Corpus now: 47 scored (avg 0.96 on assessable
  files), 12 NOT_ASSESSED listed separately — no more blanket 0.964.
- **EDD-006** ✔ canonical content identity: `contents` table (FULL
  SHA-256 UNIQUE), `files.content_id`, `canonical_id()`; partial hashes
  excluded; duplicate copies collapsed for relationship computation;
  every file row/location preserved; source untouched (fingerprint test).
- **EDD-007** ✔ classification specificity: segment-wise path matching
  (filename 0.40 / directory 0.25 as independent signals), content
  matched against payload VALUES only (dict keys no longer match —
  'excerpt' contained 'erp'), evidence-gated emission, ambiguous →
  uncategorized with weak candidates as evidence. IT: 26 → 4 files; ERP
  section: 4 token-evidenced files, no adversarial noise; multi-label
  retained (cap 3).
- **EDD-008** ✔ relationship evidence: canonical-pair computation,
  bounded scores ≤0.85 (no more 1.0), kind labels
  (shared_entity_reference vs candidate_join), shared-value counts,
  coverage, cardinality hint, confidence_basis, sampling_limit;
  duplicate-copy redundancy eliminated (48 → 26 evidenced).
- **EDD-009** ✔ ingestion recommendations consume all analytics (value ×
  readiness × parser capability × duplicate status × sensitivity ×
  relationship degree) with blockers and prerequisites:
  ingest_first / ingest / restricted_ingest / repair_then_ingest /
  skip_duplicate / defer_unsupported / defer. Sensitive datasets never
  get unrestricted recommendations (test-enforced).
- **EDD-010** ✔ reports: stage-status table, NOT_EXECUTED vs zero
  findings, coverage blocks, totals vs displayed subsets, unique
  contents vs physical files, unique entities vs mentions,
  VERIFIED/INFERRED labels, deduped relationship rows, consistent score
  formatting. Tool spec `schema/eddie_tool_spec.json` rewritten to the
  v0.1.1 contract.
- **EDD-011** ✔ `tests/test_acceptance.py` (19 tests): fresh-DB full
  workflow, repeated-run logical-count stability, generator-derived
  ground truth (documented in the module docstring), format agreement,
  source integrity, plus `tests/test_isolation.py` (12 tests).
- **EDD-012** ✔ within host constraints: `ops/run_readonly_docker.sh`
  (hardened container procedure — needs admin enablement),
  `ops/run_sandboxed_local.sh` (ulimit bounds, no admin needed),
  `tests/test_isolation.py` covers symlink-escape, traversal names,
  malicious filenames, prompt-injection inertness, active content,
  archive expansion, source immutability, ulimit enforcement.
  **Verified OS blocker** (no sudo available): AppArmor restricts
  unprivileged user namespaces
  (`kernel.apparmor_restrict_unprivileged_userns=1`), bwrap is not
  setuid-root, and docker.sock is not accessible to glinx-admin. The
  bwrap boundary test skips with this reason; admin procedure in
  SECURITY.md §"OS-enforced read-only execution boundary".

## v0.1.0 baseline (preserved)
Milestones M1–M6, 93 original tests (kept with substantive assertions),
24 adapters, incremental scanner + ADR-003 concurrency fix, full doc set.

## Tests
- `cd ~/Desktop/EDDiE && .venv/bin/python -m unittest discover -s tests`
- **Ran 124 — OK (skipped=1)**, run twice consecutively, stable.
  93 original + 19 acceptance + 12 isolation.
- E2E: `./bin/eddie discover --source synthetic/MR-sample --full --hash
  full` → 59 files / 57 unique contents, all 6 stage states recorded;
  second identical run: 0 new, logical counts unchanged; all four report
  formats render and agree.

## Known limitations (documented, not defects)
- Sensitive detection = bounded 512 KiB decodable window per file;
  NOT an exhaustive DLP pass; false positives expected.
- OS-enforced read-only isolation requires admin enablement (verified
  blocker + procedure documented). App-level read-only is enforced and
  tested; it is defense-in-depth, not a boundary.
- Entity/relationship discovery uses sampled key columns → lower bounds;
  cardinality hints are not constraints.
- PDF/legacy-Office/PST/7z/RAR are metadata-only → NOT_ASSESSED content
  quality (v0.2 roadmap).
- LLM-assisted classification remains an opt-in local-endpoint stub.

## Resume notes
- Project root: `/home/glinx-admin/Desktop/EDDiE` (all state here).
- venv: `.venv` (3.12.3). Launcher: `./bin/eddie`. DB: `data/eddie.db`
  (**schema v2**, auto-migrates v1 in place). Reports: `reports/`.
- Regenerate corpus: `./bin/eddie gen-synth`; reports:
  `./bin/eddie report --format all`.
- `data/`, `reports/`, `synthetic/` are gitignored by design (the
  ACCEPTANCE report in reports/ is force-added for the release record).
- Schema v2 migration is idempotent (ALTER-if-missing → dedup →
  CREATE UNIQUE INDEX IF NOT EXISTS → user_version=2).
