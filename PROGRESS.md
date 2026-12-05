# EDDiE — Implementation Status

Last updated: 2026-12-05 (CST) · Version **0.1.2** · Branch `main`

## Status: v0.1.2 COMPLETE for synthetic use. Suite **194 tests, 0
failures, 1 documented skip** (124 pre-existing + 70 new). Benchmarks,
migration verification, binary raw-value audit, boundary hardening and
all docs done. Acceptance report:
`reports/EDDiE_v0.1.2_ACCEPTANCE.md`. Corporate pilot: **NO-GO** until
the admin-enabled OS isolation boundary is verified (SECURITY.md,
ops/ADMIN_BOUNDARY.md).

### v0.1.2 progress checklist (EDD-013 … EDD-022 + §3/§4)
- ✔ EDD-013 unified detection+protection policy (single table drives
  both; PAN/password/token/api-key FULLY REDACTED, never stored, never
  a business identifier; email/phone/RFC/CURP/SSN keyed pseudonyms;
  contextual credential detection incl. Spanish clave/usuario).
- ✔ EDD-014 `eddie/identity.py`: HMAC-SHA256 keyed pseudonyms
  `{type}@{keyver}~{TAG}` (128-bit base32 tag), identifier-type domain
  separation, scope separation, per-type normalization; key via
  `EDDIE_PSEUDO_KEY_FILE` → `secrets/pseudo.key` → break-glass env;
  fail-safe ephemeral per-process key + loud warning when unprovisioned
  (identities then NOT stable across runs — documented); `eddie keys
  generate|status` CLI never prints key material; key version in every
  pseudonym; rotation documented (SECURITY.md pending).
- ✔ EDD-015 recursive `scrub_payload`: dict KEYS, values, nested
  containers, numeric identifiers with field context (phone/PAN/SSN via
  validation, NOT ordinary quantities/prices/dates), collision-safe
  (renames on key clash, loss counted), applied to all persisted
  payloads, evidence, error/exception strings, CLI error path.
- ✔ EDD-016 `eddie/safefile.py` SafeRoot: component-wise openat +
  O_NOFOLLOW (parents too), rejects `..`/absolute/special files,
  fstat-on-held-fd validation, (dev,ino,size,mtime) pinning vs the
  discovery record → replaced file refused as `source_changed`; wired
  into analyze + adapters (fd-based zip/tar/gzip/docx/xlsx; validate-
  then-path for mailbox/sqlite with documented residual micro-race);
  scanner persists dev/ino. Defense-in-depth, NOT OS isolation.
- ✔ EDD-017 sensitive invalidation: whole-scan generation replace
  (findings that disappeared are no longer current), per-file
  invalidation on change/removal, failed assessment recorded as
  UNASSESSED failure, never "clean"; stage completed_partial when
  anything unassessed.
- ✔ EDD-018 entity identity: `protect_identity()` at extraction →
  (id_kind, protected_key, display); protected key is the matching
  identity, display never used as key; plain business identifiers
  (part_no, invoice_no, po_no) pass through unchanged so legitimate
  joins keep working; provenance in detail_json
  {column,protection,protection_version}; entities.origin='hint'.
- ✔ EDD-019 bounded relationship discovery: NO pairwise file loop —
  inverted identifier + schema indexes, generic-value/generic-column
  suppression (frequency fraction + posting-list cap), budgets
  (`rel_limits`: max_candidate_pairs, max_relationships,
  max_posting_list, …) with explicit `completed_partial` + coverage
  statement on exhaustion; index_stats reported. BENCHMARKS DONE:
  `scripts/bench_relationships.py` → 100 f: 0.026 s / 1 000: 0.103 s /
  10 000: 0.978 s @ 320 MB, hot-identifier stress suppressed;
  legacy v0.1.1 loop measured 3.48 s @3 k (1.47 GB) — quadratic.
  Results: `reports/bench_relationships_v012.json`.
- ✔ EDD-020 invalidation: `invalidate_files()` (changed/gone +
  canonical twins) deletes derived rows + marks stages stale;
  `stage_policy_hash` (protection+schema versions + relevant options,
  no data/keys) recorded per stage; `--resume` skips only completed,
  non-stale, matching-policy stages; `eddie status` shows stale +
  current generations.
- ✔ EDD-021 relationship semantics: three explicit kinds
  (`structural_similarity` / `shared_entity_reference` /
  `candidate_join`); structural similarity alone NEVER claims identity;
  candidate_join requires shared identifiers + key-ish column overlap;
  cardinality `unknown` unless sample evidence, never 1:1 assertions;
  generic columns cannot create relationships; report renders kinds.
- ✔ EDD-022 transactional generations: `commit_generation()` performs
  DELETE-replace + inserts + generation-pointer flip + stage state in
  ONE transaction; any failure rolls back and the PREVIOUS generation
  stays current, failure recorded separately; readers (reports, status)
  read only the current generation; reports carry provenance block
  (inventory scan id + per-stage analytical generations + stale list);
  `EDDIE_FAULT_AT=<stage>:after_replace|after_insert|before_commit`
  test-only fault injection. FAULT TESTS DONE:
  `tests/test_generations_v012.py` (13 tests incl. all three fault
  points × previous-generation-intact, recovery rerun, resume gating).
- ✔ §4 migration: schema v3 additive migration verified on a COPY of
  `data/acceptance_v011.db` (all row counts preserved, origin→'hint'
  backfill, legacy rows adopted as gen 1, reports render on migrated DB;
  original untouched, user_version 2). Legacy-DB security: ADR-019 +
  SECURITY.md §Legacy databases; page-retention PROVEN by positive
  control in `scripts/audit_raw_values.py`.
- ✔ git continuity defect fixed: `eddie/reports/` package was never
  tracked (gitignore `reports/` matched it at any depth) — now tracked.
- ✔ Tests: `tests/test_protection_v012.py` (31),
  `tests/test_safeaccess_v012.py` (14), `tests/test_generations_v012.py`
  (13), `tests/test_relationships_v012.py` (12).
- ✔ §3 boundary: runners hardened (network none, non-root, ulimits,
  fail-closed preflight), `ops/ADMIN_BOUNDARY.md` + `Dockerfile` added;
  blocker re-verified (docker.sock denied, apparmor userns restrict).
- ✔ Docs: README/ARCHITECTURE/SECURITY/CHANGELOG/DECISIONS (ADR-014…
  019)/AGENT_GUIDE/CAPABILITIES/ROADMAP/tool spec updated to v0.1.2.
- ✔ Binary raw-value audit (`scripts/audit_raw_values.py`): fresh DB +
  all report artefacts PASS with zero raw hits (positive controls
  working); targeted phone check on legacy DB: no raw phone strings
  (single digit-sequence 'hit' was an all-zeros synthetic phone
  matching binary header bytes — false positive, documented).

## Previous: v0.1.1 corrective release (EDD-001 … EDD-012) — ALL COMPLETE
Independent human verification procedure:
`reports/EDDiE_v0.1.1_ACCEPTANCE.md`.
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
  (run with `unset EDDIE_PSEUDO_KEY_FILE` to exercise the ephemeral
  fail-safe path)
- **Ran 194 — OK (skipped=1)** (v0.1.2: 124 original + 31 protection +
  14 safe-access + 13 generations + 12 relationships). Run multiple
  times, stable. The skip is the documented docker-boundary test.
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
  (**schema v3**, auto-migrates v1/v2 in place). Reports: `reports/`.
  v0.1.2 isolated acceptance workspace (fresh DBs, keys, mutable corpus
  copy): `~/.hermes/cache/scratch/eddie_v012_acc/` (nothing destructive
  used; `data/acceptance_v011.db` preserved untouched).
- Regenerate corpus: `./bin/eddie gen-synth`; reports:
  `./bin/eddie report --format all`.
- `data/`, `reports/`, `synthetic/` are gitignored by design (the
  ACCEPTANCE report in reports/ is force-added for the release record).
- Schema v2 migration is idempotent (ALTER-if-missing → dedup →
  CREATE UNIQUE INDEX IF NOT EXISTS → user_version=2).
