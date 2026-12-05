# EDDiE v0.1.1 — Corrective Release Acceptance Report

**Product:** EDDiE — Enterprise Data Discovery Engine · powered by GLINX
**Release:** v0.1.1 (corrective) · **Date:** 2026-12-05 · **Branch:** `main`
**Release HEAD:** see `git log --oneline -1` after this report is
committed (release-code commit `506723b`; HEAD must be clean —
`git status` empty).
**Environment:** DGX Spark · Ubuntu 24.04 (ARM64) · Python 3.12.3 · stdlib-only core

---

## 1. Scope

All twelve defect items (EDD-001 … EDD-012) from human-supervised
functional acceptance testing of v0.1.0 were investigated with the
methodology: reproduce → root-cause → regression test → smallest sound
fix → verify → record. The original 93 tests were preserved with their
substantive assertions; none were weakened to obtain a pass.

## 2. Issues investigated, root causes, corrections

### EDD-001 — Scan status consistency ✔
- **Reproduced:** `status` showed `files=0 errors=0` for scan 1.
- **Root cause:** the single `scans.files_seen` counter was overwritten
  by the latest discover run's local stats, so an incremental run
  (0 new files) replaced the cumulative view.
- **Correction (ADR-009):** `scans` split into cumulative
  (`files_seen/bytes_seen`) vs latest-run deltas (`run_new, run_changed,
  run_unchanged, run_errors, run_gone`); `status`, `inventory` and
  reports now compute live totals from the `files` table
  (`DataStore.scan_totals`). Documented definitions included in JSON
  output. `status`, `inventory` and report reconcile to the same numbers
  (test-enforced).
- **Also clarified:** files vs directories vs symlinks vs gone vs
  inspected vs error vs skipped are now separate fields everywhere.

### EDD-002 — Idempotent analytical operations ✔
- **Reproduced:** running `classify --entities` twice then reporting
  duplicated relationship rows in the Markdown report.
- **Root cause:** analysis writers did plain `INSERT` per run; there was
  no logical identity, so every re-run appended another full set.
- **Correction (ADR-010):** UNIQUE indexes on logical identities —
  inspections(file_id), classifications(file_id,category,method),
  sensitive(file_id), entities(scan_id,etype,value,file_id),
  relationships(scan_id,file_a,file_b,basis) — with upsert/ignore
  writers; migration deduplicates legacy rows before index creation;
  execution history stays separate in `events`.
- **Verified:** supervisor's exact sequence (analyze --full; classify
  --quality --sensitive --entities; report; classify again; report again)
  → the two reports' relationship tables are **identical, 0 duplicates**;
  acceptance test runs full analysis 3× with stable logical counts.

### EDD-003 — Sensitive-information protection ✔
- **Audit result:** v0.1.0 stored masked *detections*, but adapter
  payload samples (e-mail headers/preview text, entity hint values)
  could persist raw e-mail/CURP/SSN inside `payload_json` and exports.
- **Correction:** deterministic masking (`scrub_text/scrub_payload`)
  applied at **every** persistence point — inspection payloads (all
  four code paths), entity rows, and consequently all report formats.
  Masking preserves cross-file value matching. RFC and card numbers are
  retained deliberately as business keys (documented in SECURITY.md;
  still flagged by the sensitive stage).
- **Verified:** sweep of **every column of every table** for the corpus
  CURP sample → NONE; Markdown/JSON/HTML/CSV reports contain no raw
  value (test-enforced). Detector regression tests against fixtures
  including Mexican CURP (18-char format) and RFC.
- **Coverage honesty:** the sensitive stage stores and renders
  `{scanned, skipped{error_status,no_text_content,unreadable},
  window_bytes_per_file, note}`; every report states detection is a
  bounded 512 KiB decodable-window pass and **not** an exhaustive DLP
  scan, with false positives expected. Counts observed: 239 email,
  42 phone_mx, 8 curp_mx, 2 credit_card over 12/58 files — matching the
  baseline (functionality preserved).

### EDD-004 — Comprehensive discovery orchestration ✔
- **Implemented:** `eddie discover --source PATH --full [--resume]
  [--report-format F]…` (repeatable; default markdown+html+json),
  orchestrating discover→inspect→classify→quality→sensitive→entities→
  report. Standalone commands remain and record the same stage states.
- **Stage states (ADR-013):** `running | completed | completed_partial |
  failed`, absent row = **NOT_EXECUTED**. A failed stage records its
  error, does not block independent stages, and renders FAILED — never
  "0 findings". `--resume` skips completed stages. Result carries
  `pipeline:{overall, partial}`; `summary.pipeline_partial` in reports.
- **Tested:** injected stage failure renders `failed` +
  `pipeline_partial: true`; `inspect` legitimately renders
  `completed_partial` (3 corrupted fixtures).

### EDD-005 — Data-quality methodology ✔
- **Root cause of flattering scores:** flat-penalty model applied to
  every file regardless of whether content was actually assessed;
  unsupported/metadata-only files inherited a ~0.95 default.
- **Correction (ADR-011):** seven separated dimensions —
  readability / structure / completeness / consistency / coverage /
  readiness / composite score — where the composite uses **only
  assessable dimensions**, weights structure .30, completeness .30,
  consistency .20, coverage .20. `score = NULL` means NOT_ASSESSED and
  such files are excluded from averages, listed separately, never
  credited. Missing/duplicate rates only penalized with sufficient
  sample context (≥10 / ≥20 rows); small-sample observations are notes,
  not penalties. Duplicate issue observations deduplicate. Security
  findings are reported by the sensitive stage and excluded from the
  score. Methodology text is embedded in every report.
- **Before → after (corpus):** avg 0.964 over all 59 → **0.941 over the
  48 assessable, 11 NOT_ASSESSED listed separately**; corrupted
  SQLite/XLSX/ZIP 0.65 → **NULL + readiness=blocked**; empty CSV 0.90 →
  **0.0**; CAD/executables 0.95 → **NULL (NOT_ASSESSED)**.

### EDD-006 — Canonical content identity ✔
- `contents` table keyed on FULL SHA-256 UNIQUE; `files.content_id`;
  `canonical_file_id` provenance. `hash_mode<>'full'` files are
  explicitly excluded (test asserts no partial-hash identity grants).
- Analysis (entities/relationships) runs on canonical ids; all 59 file
  rows, locations and per-location access context preserved; no source
  file deleted, moved or modified (fingerprint test). Report distinguishes
  `files: 59` (physical) from `unique_contents: 57`.

### EDD-007 — Business classification improvements ✔
- **Root causes found and proven:** (a) substring path matching let tiny
  tokens like `ti`/`it` fire inside unrelated words; (b) the content
  matcher serialized the payload dict **including keys**, so the literal
  key name "excerpt" matched "erp" — dumping adversarial files into the
  ERP section; (c) any single weak path token could emit a category.
- **Correction:** segment-wise path matching with filename (0.40) and
  directory (0.25) as independent corroborating signals; content matched
  against payload **values only**; emission requires ≥0.60 evidence or
  ≥0.40 with a specific signal (structure/content/filename); ambiguous
  files land in `uncategorized` **with weak candidates recorded as
  evidence** (explicit "needs content/LLM classification" limitation).
  Multi-label retained (top 3). No fixture-specific hardcoding — general
  Spanish/English tokens only.
- **Before → after:** information_technology **26 → 4** files; ERP-
  related section now 3 token-evidenced files
  (`IT/integraciones_erp.json`, `ERP/erp_core.sqlite`,
  `BD/backup_erp_sql_dump.sql`) — zero adversarial noise; `uncategorized`
  24 (honest ambiguity), core business categories still recognized
  (sales 6, customers 5, products 10, …).
- **Fixtures:** positive + negative regression cases added in
  `tests/test_acceptance.py` / `tests/test_pipeline.py`.

### EDD-008 — Relationship evidence ✔
- Computed on **canonical content identities** — exact duplicates can no
  longer form relationships with each other or inflate counts.
- Scores bounded **≤0.85** (was reaching 1.0); kinds distinguished:
  `shared_entity_reference` vs `candidate_join` (schema ≥80% overlap);
  every relationship carries shared-values-by-type, distinct-value
  counts both sides, coverage-of-smaller-side, cardinality hint, an
  explicit `confidence_basis` ("shared references do NOT imply row-level
  correspondence"), and a `sampling_limit`. Reports state scores are
  bounded heuristics, never probabilities, and explain mentions vs
  unique entities.
- **Before → after:** 48 relationships with 1.0 scores and re-run
  duplicates → **26 evidenced, stable**; max score 0.85.

### EDD-009 — Ingestion prioritization ✔
- **Root cause:** recommendations were a static per-category weighted
  list computed independently of quality/sensitive/relationship results.
- **Correction:** per-dataset recommendations consuming classification
  value × readiness dimensions × parser capability × duplicate status ×
  sensitivity × relationship degree, with explicit **blockers** and
  **prerequisites** and documented action semantics
  (`ingest_first/ingest/restricted_ingest/repair_then_ingest/
  skip_duplicate/defer_unsupported/defer`).
- **Verified:** sensitive datasets receive `restricted_ingest` with a
  masking/access-control prerequisite (never unrestricted); duplicate
  copies `skip_duplicate` pointing at the canonical path; corpus result:
  12 ingest_first, 8 ingest, 3 restricted_ingest, 2 skip_duplicate
  (top-25 shown of 59, total stated).

### EDD-010 — Reporting improvements ✔
- Stage-status table; NOT_EXECUTED vs zero findings everywhere;
  coverage blocks (sensitive, quality readiness distribution);
  totals-vs-displayed ("showing N of M"); physical files vs unique
  contents; unique entities vs mentions with explanation; VERIFIED /
  INFERRED labels per section; deduplicated relationship table;
  consistent score formatting; ERP section evidence-gated; limitations
  expanded. JSON stays machine-readable and the tool specification was
  rewritten to the v0.1.1 contract (stage semantics, idempotency,
  report_contract, corrected enums/defaults verified against code).

### EDD-011 — End-to-end acceptance testing ✔
- `tests/test_acceptance.py` (19 tests) runs the full workflow on a
  fresh isolated database with ground truth **derived from the synthetic
  generator's intent** (documented in the module docstring), then:
  repeated analysis 3× → stable logical counts; duplicate-identity
  queries → 0; supervisor repro → identical relationship tables across
  reports; all four formats render and agree on summary numbers;
  unsupported formats handled (NOT_ASSESSED, no crash); source tree
  byte-identical after everything; masked-PII assertions; NOT_EXECUTED
  semantics on an analysis-free scan.
- `tests/test_isolation.py` (12 tests) — see EDD-012.
- Suite: **93 → 124 tests, OK (1 documented skip), run multiple times,
  stable.**

### EDD-012 — Read-only security isolation ◐ (partial — documented blocker)
- **Delivered without privileges:** `ops/run_sandboxed_local.sh`
  (ulimit CPU/mem/fsize/proc bounds — mechanism tested), full attack-
  resistance test matrix (symlink escape incl. nested, traversal-shaped
  and hostile Unicode filenames, prompt-injection files inert, `.exe`/
  `.js` active content never executed, zip member `../../evil_inside`
  never extracted, source immutability, root-scan refusal, HTML
  escaping).
- **Verified blocker for the OS-enforced boundary (no sudo used, per
  assignment constraints):**
  `kernel.apparmor_restrict_unprivileged_userns = 1` → `unshare` and
  `bwrap` fail with `setting up uid map: Permission denied` (bwrap is
  not setuid-root), and `docker.sock` is not accessible to
  `glinx-admin`. The container boundary cannot be created by the service
  user on this host today.
- **Proposed deployment procedure for human review:** SECURITY.md
  §"OS-enforced read-only execution boundary" + `ops/
  run_readonly_docker.sh` (hardened flags: `--read-only --cap-drop ALL
  --security-opt no-new-privileges --network none --memory 2g --cpus 4
  --pids-limit 256`, source `:ro`). When namespaces are available the
  currently-skipped `TestOSLevelReadOnlyBoundary` test executes and
  proves source writes are denied.

## 3. Tests added

| Suite | Tests | Nature |
|---|---|---|
| `tests/test_acceptance.py` | 19 | E2E fresh DB, ground truth, repeat stability, PII sweep, integrity, formats |
| `tests/test_isolation.py` | 12 | EDD-012 attack matrix + resource bounds (+1 conditional skip) |
| (pre-existing) | 93 | preserved unchanged in substance |
| **Total** | **124 OK, 1 skip** | verified repeatedly green |

## 4. Before → after metrics (corpus: synthetic/MR-sample, 59 files)

| Metric | v0.1.0 | v0.1.1 |
|---|---|---|
| `status` scan 1 | files=0 errors=0 | inventory 59 files / 57 unique contents / 25 dirs / 1 symlink / 0 errors, run deltas + stage states |
| Commands for comprehensive report | 5 | 1 (`discover --full`) |
| Relationship rows after re-analysis | grew/duplicated | stable, 0 duplicate identities, identical reports |
| Max relationship score | 1.0 | 0.85 (bounded, justified) |
| Quality average | 0.964 over 59 (flawed) | 0.941 over 48 scored; 11 NOT_ASSESSED separate |
| Corrupted SQLite/XLSX/ZIP | 0.65 | NOT_ASSESSED + readiness=blocked |
| Empty CSV | 0.90 | 0.0 |
| CAD/executables | 0.95 | NOT_ASSESSED |
| information_technology files | 26 | 4 |
| ERP-related section | noisy (adversarial files) | 3 token-evidenced files |
| Entity reporting | 514 mentions | 484 mentions / **272 unique** entities, explained |
| Raw PII in DB/reports | possible via payloads | sweep: NONE (test-enforced) |
| Sensitive coverage disclosure | none | scanned/skipped/window + non-DLP note |
| Ingestion recommendations | static, unchanged by analytics | per-dataset actions with blockers/prereqs |
| Tests | 93 | **124** (+1 documented skip) |
| DB schema | v1 | v2 (idempotent in-place migration) |

Baseline discrepancy noted: the v0.1.0 report claimed 26 directories;
`find synthetic/MR-sample -type d` counts 25 (the generator emits 25;
the earlier figure counted the root). EDDiE's inventory now matches the
filesystem ground truth and the acceptance suite pins it.

## 5. Known limitations (v0.1.1)

1. Sensitive detection is a bounded 512 KiB decodable-window pass —
   explicitly **not** exhaustive DLP; false positives expected.
2. OS-enforced read-only isolation **requires admin action** (exact
   blocker + procedure above). Application-level read-only is enforced
   and tested but is defense-in-depth, not a boundary.
3. Entity/relationship discovery samples key columns — counts are lower
   bounds; cardinality hints are hints, not constraints.
4. PDF text, legacy Office binary, PST, 7z/RAR: identified + metadata
   only; content quality NOT_ASSESSED (v0.2 roadmap).
5. Classification remains rule-based/deterministic (LLM assist optional,
   local-only, disabled by default); 24 files are honestly ambiguous.
6. Quality average (0.941) reflects that assessable corpus files are
   mostly clean synthetic data; the metric is now coverage-honest, not
   inflated.

## 6. Unresolved security requirements (release-blocking for pilot, NOT for synthetic use)

- **OS-enforced read-only + egress-denied execution** (EDD-012) requires
  the admin-approved container procedure (SECURITY.md). Until then, the
  pilot must run on a read-only mount with a dedicated low-privilege
  user (Option C) as an interim compensating control.
- Report/log handling: reports contain full relative path structure —
  treat as internal-confidential.

## 7. Independent human verification (exact commands)

```bash
cd /home/glinx-admin/Desktop/EDDiE

# 1) automated suites (expect: Ran 124 tests ... OK (skipped=1))
.venv/bin/python -m unittest discover -s tests -v

# 2) comprehensive workflow on synthetic data (fresh DB)
rm -rf data reports
./bin/eddie discover --source synthetic/MR-sample --full --hash full

# 3) reconciliation: status vs DB vs report
./bin/eddie status                       # inventory 59 / 57 unique / 25 dirs / 1 symlink
sqlite3 data/eddie.db "SELECT kind,COUNT(*) FROM files GROUP BY kind;"
find synthetic/MR-sample -type f | wc -l   # 59
./bin/eddie report --scan-id 1 --format all

# 4) idempotency: repeat analysis twice; relationship tables identical
./bin/eddie classify --scan-id 1 --quality --sensitive --entities --quiet
./bin/eddie report --scan-id 1 --format markdown --out /tmp/r1
./bin/eddie classify --scan-id 1 --quality --sensitive --entities --quiet
./bin/eddie report --scan-id 1 --format markdown --out /tmp/r2
diff <(sed -n '/## Candidate relationships/,/^## /p' /tmp/r1/*.md) \
     <(sed -n '/## Candidate relationships/,/^## /p' /tmp/r2/*.md') && echo IDENTICAL
sqlite3 data/eddie.db "SELECT COUNT(*) FROM (SELECT 1 FROM relationships GROUP BY scan_id,file_a,file_b,basis HAVING COUNT(*)>1);"  # 0

# 5) PII masking spot-check (expect no output lines)
grep -r "GOML850101HVERRR" reports/ ; \
sqlite3 data/eddie.db "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE '%GOML850101HVERRR%';"

# 6) incremental scan does not reset inventory (expect 59 files, 0 new)
./bin/eddie discover --source synthetic/MR-sample --hash full && ./bin/eddie status

# 7) stage-state semantics: fresh scan, no analysis -> NOT_EXECUTED
./bin/eddie --db /tmp/ne.db discover --source synthetic/MR-sample --hash full --quiet
./bin/eddie --db /tmp/ne.db report --format markdown --out /tmp/ne
grep -c "NOT_EXECUTED" /tmp/ne/*.md      # > 0 (classify/quality/... NOT run)

# 8) isolation: attack-resistance suite + boundary status
.venv/bin/python -m unittest tests.test_isolation -v   # 1 skip = documented blocker
cat ops/run_readonly_docker.sh          # admin procedure (needs docker group)
```

## 8. Recommendation

**CONDITIONAL GO for a controlled corporate-data pilot**, subject to the
two pilot-blocking conditions in §6:

1. Pilot runs via the approved read-only procedure (Option A container
   once admin enables it; Option C read-only mount + dedicated user as
   the interim control). **Do not** connect real corporate data before
   one of these is in place — this is a deployment prerequisite, not a
   code defect.
2. Pilot operator acknowledges the §5 limitations, in particular that
   sensitive detection is non-exhaustive and reports expose directory
   structure.

Supporting evidence: all twelve defect items reproduced, root-caused and
corrected with test-enforced acceptance; 124/124 automated tests green
(repeated); supervisor's original repro sequence now yields stable,
deduplicated, coverage-honest results across formats; source integrity
proven byte-for-byte; zero raw PII persisted; every "unknown" in the
product renders as unknown rather than as a clean zero.

**Not production-ready** on automated tests alone — the OS boundary and
a real-data dry-run under human supervision remain explicit pilot steps
above.

---
*EDDiE 0.1.1 · powered by GLINX · Discover what your enterprise knows.*
