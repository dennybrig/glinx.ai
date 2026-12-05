# EDDiE v0.1.2 — Acceptance Report

Release: **v0.1.2** (security, scalability & analytical consistency)
Date: 2026-12-05 · Branch `main` · Release HEAD: `258b589` (this
report is committed in the final v0.1.2 commit immediately after it)
Scope: corrective requirements EDD-013 … EDD-022 plus §3 (deployment
boundary) and §4 (persistence/migration) of the v0.1.2 assignment.
Data: synthetic corpus `synthetic/MR-sample` only; all v0.1.2
acceptance runs used fresh isolated databases under
`~/.hermes/cache/scratch/eddie_v012_acc/` — the v0.1.1 acceptance
database, reports, Git history and fixtures are preserved untouched
(no destructive commands were used at any point).

---

## 1. Verdicts

| Scope | Verdict | Basis |
|---|---|---|
| Synthetic use (development/demo/acceptance) | **GO** | 194/194 tests (1 documented skip), full pipeline verified E2E on fresh isolated DBs, binary raw-value audit PASS with working positive controls |
| Controlled corporate-data pilot | **NO-GO** (unchanged blocker) | OS-enforced isolation boundary cannot be established by the agent on this host: AppArmor restricts unprivileged user namespaces, bwrap is not setuid-root, Docker socket denied to the service user. Admin action per `ops/ADMIN_BOUNDARY.md` + independent re-verification required. Sensitive-data protection is implemented and tested but requires independent human verification for pilot sign-off, and corporate key provisioning (EDD-014) must be done by an operator |
| Production | **NO-GO** | Automated test success is explicitly not a production-readiness claim: single-host/single-corpus evidence, non-exhaustive detection by design, LLM/classification heuristics unvalidated at enterprise scale, boundary unverified |

---

## 2. Requirement-by-requirement

### EDD-013 — Unified sensitive-information protection
- **Root cause:** detection (`PATTERNS`) and persistence sanitization
  (`_SCRUB_RES`) were independent lists; `_SCRUB_RES` covered only
  e-mail/CURP/SSN, so phone_mx, PAN and secret-assignment values could
  be persisted in payloads, examples, entity rows and reports.
- **Implementation:** one policy table in `eddie/sensitive.py` drives
  detection AND protection for all 10 required classes. Identity
  classes (e-mail, phone_mx, rfc_mx, curp_mx, ssn_us) → keyed pseudonyms
  (EDD-014). Credential/payment classes (password, api_key, auth_token,
  secret_assignment, credit_card) → full redaction `[REDACTED:type]`,
  never stored, never business identifiers (PAN removed from the v0.1.1
  business-key exemption). Contextual detection: credential-named
  columns/fields short-circuit to `password` regardless of value shape
  (defect found by new tests: `classify_identity` returned `plain` for a
  secret in a credential column — fixed); Spanish `clave/contraseña/
  usuario` context supported. Protection applied at: scan examples,
  inspection payloads, entity keys, relationship evidence, report
  rendering, CLI stdout/stderr, and the top-level exception handler
  (`scrub_text` on crash messages).
- **Regression tests:** `tests/test_protection_v012.py` (31 tests,
  synthetic-only fixtures, positive controls proving fixtures are
  detectable in raw form when unprotected); `tests/test_pipeline.py::
  test_hits_masked_not_raw` (strengthened, format-independent).
- **Limitations (explicit):** NOT exhaustive DLP — unsupported:
  UTF-16/binary-embedded values, values outside the 512 KiB sampled
  window, secrets without field context, exotic separators; phone
  detection is MX-format-biased. Documented in SECURITY.md.

### EDD-014 — Cryptographic pseudonymization
- **Root cause:** first-char+domain masking collapsed distinct e-mails
  and was neither stable nor collision-free.
- **Implementation:** `eddie/identity.py` —
  `{etype}@{key_version}~base32(HMAC-SHA256(K,
  scope‖key_version‖etype‖norm(v)))[:16]`. Deterministic within a
  (key, scope, type) triple; type in the MAC message prevents
  cross-type collapse; scope separation prevents automatic
  cross-enterprise linkage. Keys: `eddie keys generate` (0600 file,
  material never printed — test-enforced), `EDDIE_PSEUDO_KEY_FILE`,
  min 32-hex-byte key, warnings on weak modes; **fail-safe** ephemeral
  per-process key + loud warnings when unprovisioned (cross-run
  matching disabled, reported). Rotation documented (ADR-014,
  SECURITY.md). Pseudonyms labelled confidential, never anonymous.
- **Tests:** determinism, type/scope/key-version separation, distinct
  same-initial e-mails stay distinct, key file mode 0600, short/
  malformed/absent key fail-safe, `keys generate` output contains no
  key material.

### EDD-015 — Recursive sanitization
- **Root cause:** `scrub_payload` sanitized string values only — not
  dict keys, nested containers, or numeric identifiers.
- **Implementation:** recursive over dicts (keys AND values), lists,
  tuples; numeric ints/floats checked against validated digit forms
  (PAN-by-Luhn, SSN, 10/11-digit MX phone) only when field context
  indicates an identifier — quantities, dates, prices, dimensions pass
  through (negative fixtures assert this); key collisions after mapping
  are resolved deterministically with a counted, surfaced rename; JSON
  serialization-safe by construction; applied to adapter metadata and
  evidence before persistence.
- **Tests:** nested/keys/numeric/collision/ordinary-number fixtures in
  `tests/test_protection_v012.py`.

### EDD-016 — Secure filesystem access
- **Root cause:** 8 path-based open sites (`Path.is_file()` then
  `open()`): a file discovered as regular could be swapped to a symlink
  or replaced before use (TOCTOU).
- **Implementation:** `eddie/safefile.py::SafeRoot` — per-component
  `openat` + `O_NOFOLLOW` from a held root fd; `fstat` on the opened
  descriptor (never a pre-open path check as the control); regular-file
  only with `O_NONBLOCK` on the final open (a FIFO would otherwise
  block forever — real DoS found by the new tests, fixed); bounded
  reads; `(dev,ino,size,mtime_ns)` pinning from the discovery record →
  replaced file refused as `source_changed`. All adapters rewired:
  zip/tar/gzip/docx/xlsx read through validated fds; mailbox/SQLite
  validate-then-path (stdlib requires a path — residual race
  documented, not hidden). Scanner persists dev/ino per file.
- **Tests:** `tests/test_safeaccess_v012.py` (14): traversal
  (`../`, absolute, mid-path), final-component symlink refusal even
  when it targets inside the root, symlinked-parent refusal, FIFO
  refusal (non-blocking), inode swap with spoofed mtime, mtime change,
  read bound; integration proves refused content NEVER reaches the DB
  and the sensitive stage records the refusal reason.
- **Honesty:** application-level defense-in-depth only — not OS
  isolation (see §3).

### EDD-017 — Invalidate stale sensitive findings
- **Root cause:** stage appended rows only on hits; no invocation path
  for `clear_derived()`; removed sensitive data left rows that read as
  current.
- **Implementation:** sensitive stage publishes a whole generation —
  a file whose findings disappeared has NO current row; changed/gone
  files invalidate per-file (including canonical twins); unreadable /
  refused files become `files_unassessed` with reasons and drive
  `completed_partial`; report coverage states a failed assessment is
  never evidence of absence.
- **Tests:** add → detect → remove → rescan → not current
  (`tests/test_generations_v012.py`); E2E on the isolated corpus:
  injected secret detected (gen 2), removed, after rescan the file has
  zero rows at the current generation (verified directly against
  `cgen:1:sensitive`).

### EDD-018 — Preserve entity identity
- **Root cause:** relationship matching consumed possibly-masked
  values; lossy masks could create false joins and display masks were
  used as keys.
- **Implementation:** `entities.value` holds the PROTECTED identity key
  (pseudonym or plain business id) — `id_kind` ∈ plain|pseudo|redacted;
  `display` kept separately for humans; `origin` ∈ hint|extract.
  `protect_identity()` at extraction; matching runs on protected keys.
  Business identifiers (part_no, invoice_no, orden_compra_no, po_no)
  verified to pass through untouched (100 % `plain` in the acceptance
  run) so legitimate joins survive.
- **Fixtures:** same initial+domain e-mails remain distinct; same
  authorized id matches across files; identical string under different
  etypes never relates; scopes isolated (`tests/test_protection_v012.py`,
  `tests/test_relationships_v012.py`).

### EDD-019 — Scalable relationship discovery
- **Root cause:** `for i: for j:` pairwise comparison — quadratic, and
  `MAX_RELATIONSHIPS` bounded only output rows, not candidate work.
- **Implementation:** inverted indexes (value→canonical files,
  column→canonical files), posting-list caps, generic-value/generic-
  column suppression (frequency fraction, floor 2 — shared-by-exactly-2
  is the strongest evidence, not noise), deterministic rare-first
  expansion, explicit budgets in `ScanOptions.rel_limits`
  (`max_candidate_pairs` 250 000, `max_relationships` 2 000,
  `max_posting_list` 200, `time_budget_s` 120), batched persistence;
  exhaustion ⇒ `completed_partial` + `coverage.budget_exceeded` +
  PARTIAL note (never silent).
- **Benchmark (measured, synthetic generated fixtures,
  `scripts/bench_relationships.py` → `reports/bench_relationships_v012.json`):**

  | files | discover time | relationships | status | peak RSS |
  |---|---|---|---|---|
  | 100 | 0.026 s | 450 | completed | ~25 MB |
  | 1 000 | 0.103 s | 2 000 (budgeted) | completed_partial | ~55 MB |
  | 10 000 | 0.978 s | 2 000 (budgeted) | completed_partial (`max_candidate_pairs(schema)`, `max_relationships`) | ~320 MB |

  High-frequency identifier stress (value in 30 % of all files):
  suppressed as generic at every size. Legacy v0.1.1 double loop
  measured on identical structures: 0.339 s @1 000 (0.17 GB), 3.48 s
  @3 000 (1.47 GB), kept == total pairs at every size (no suppression);
  at 10 000 that is 49 995 000 combinatorial pairs — not executed
  (exceeds the 6 GB test cap); no enterprise-scale extrapolation is
  claimed.
- **Tests:** budget/partial/coverage assertions, posting-list cap,
  generic suppression positive+negative, repeated-run idempotency.

### EDD-020 — Invalidate obsolete analysis
- **Root cause:** UPSERT kept obsolete rows current; `--resume` keyed
  only on stage completion.
- **Implementation:** `invalidate_files()` (changed/gone files +
  canonical twins) deletes derived sensitive/quality/classification/
  entity/relationship rows and marks stages stale; scanner invokes it
  on every change/removal; `stage_policy_hash()` (SHA-256 over
  stage-relevant options + protection/schema versions, no data/keys);
  `--resume` skips only completed AND non-stale AND identical-policy
  stages (verified live: source edit → 5 stages stale → `--full
  --resume` re-ran exactly those, report stage skipped, generations
  advanced 1→2).
- **Tests:** changed/deleted/canonical-twin/relationship-disappearance,
  resume gating incl. policy-mismatch not-skipped.

### EDD-021 — Relationship semantics
- **Root cause:** overlapping column names alone produced
  shared-identifier-flavoured relationships; `basis` collapsed kinds
  into legacy `shared_ids`/`shared_schema`.
- **Implementation:** three explicit kinds persisted in
  `relationships.basis`; `candidate_join` requires shared identifier
  values AND compatible key columns (evidence detail:
  shared_values_by_type, coverage_of_smaller_side, schema_overlap,
  confidence_basis with VERIFY); cardinality `unknown (…)` unless
  sample-count evidence yields `possible_1:1 (…NOT verified)` — never
  a 1:1 claim from distinct-value overlap.
- **Tests:** positive + negative fixtures incl. unrelated datasets with
  identical generic column names → zero relationships; gone-file
  relationships disappear.
- **Accepted count/label change (per assignment):** `basis` labels
  changed from `shared_ids`/`shared_schema` to the three explicit
  kinds; per-scan relationship totals are unchanged (26 on the corpus).

### EDD-022 — Transactional analytical consistency
- **Root cause:** `clear_derived()` committed deletions immediately — a
  crash after delete lost the previous results; upsert-only kept
  obsolete rows.
- **Implementation:** generation-numbered rows + `commit_generation()`:
  delete-old-generation + insert-new + `meta` pointer flip + stage
  record in ONE transaction; failure ⇒ rollback, prior generation
  stays current, stage recorded `failed` (stale) with
  `previous_generation_still_current` in detail. Readers resolve rows
  through the current-generation pointer; reports carry `provenance`
  (inventory scan id, analytical generations, stale stages). Stage
  completion status corresponds to the committed generation (the
  `report` stage of a failed run renders the OLD generation with
  provenance showing exactly that).
- **Fault-injection tests:** `EDDIE_FAULT_AT` at
  `after_replace` / `after_insert` / `before_commit` — all three prove
  no partial generation visible and prior generation intact; recovery
  re-run publishes gen 2 cleanly. Concurrency architecture unchanged
  (single-writer SQLite + busy_timeout), as required absent evidence.

---

## 3. Before / after metrics

| Metric (scan 1, same corpus) | v0.1.1 baseline | v0.1.2 (isolated fresh DB) | Explanation |
|---|---|---|---|
| Registered tests | 124 (123 pass, 1 skip) | **194 (193 pass, 1 skip)** | 70 new tests; nothing removed; 2 assertions strengthened |
| Physical files / contents / dirs / symlink | 59 / 57 / 25 / 1 | 59 / 57 / 25 / 1 | unchanged |
| Inspections ok / errors | 56 / 3 | 56 / 3 | unchanged |
| Quality scored / NOT_ASSESSED / avg | 48 / 11 / 0.941 | 48 / 11 / 0.941 | unchanged |
| Files flagged sensitive | 12 of 58 | 14 of 59 | v0.1.2 detects password/secret_assignment contexts in 2 files the v0.1.1 pattern missed (better detection) |
| Sensitive totals (per scan) | e-mail 478, phone 84, PAN 4, CURP 16 | e-mail 239, phone 42, PAN 2, CURP 8, password 1, secret_assignment 1 | **The v0.1.1 "478" was a cross-scan sum of two identical passes (its sensitive table held 24 = 12×2 rows). Per-scan v0.1.1 = 239 — verified by migrating a copy of `data/acceptance_v011.db` and reporting on scan 2 alone. No detector regression.** New classes add password + secret_assignment |
| Entity mentions / unique | 484 / 272 | 484 / 272 | unchanged; all rows now carry id_kind/origin/display |
| Relationships | 26 | 26 (22 shared_entity_reference + 4 candidate_join) | total unchanged; explicit kinds now persisted (EDD-021) |
| Unchanged incremental scan | 59 retained | 59 retained (new 0 / changed 0 / gone 0) | unchanged |
| Raw sensitive values in fresh DB/report | masked-only (email/CURP/SSN) | **zero raw hits** (binary audit, all pages + WAL + reports) | full protection model |
| 10 000-file relationship discovery | not viable (quadratic; legacy measured 3.48 s @3 k, 1.47 GB) | **0.978 s @ 320 MB, bounded** | EDD-019 |

---

## 4. Security audit findings (aggregate; no raw values)

`scripts/audit_raw_values.py` (in repo): extracts synthetic originals
using the detector's own patterns; POSITIVE CONTROLS prove detection —
(a) corpus files hit, (b) deliberately-raw SQLite whose rows are then
partially deleted still contains the values in pages (proving deleted
rows persist — the §4 legacy-database implication).

- Fresh v0.1.2 acceptance DB (all bytes + WAL/journal): **zero raw
  hits** for 34 synthetic e-mails, 8 CURPs, 14 PAN forms, 3 injected
  probes.
- All 20 report artefacts (json/csv/md/html bundles): **zero raw hits**.
- Targeted phone check (pattern-based audit is too noisy for corpus-
  wide digit scanning): exact-string corpus phones — zero in both
  fresh and legacy DBs; a single digit-suffix match was an all-zeros
  synthetic phone colliding with binary page-header bytes (documented
  false positive).
- Preserved v0.1.1 DB (audited read-only + migrated copy): no raw
  e-mail/CURP/PAN found (v0.1.1 masked those classes); phone examples
  were NOT covered by v0.1.1 masking — pre-v0.1.2 databases must
  therefore be treated as potentially containing raw personal data
  (ADR-019: rebuild, never promise in-place erasure).

## 5. Migration (§4)

v2→v3 auto-migration verified on a **copy** of
`data/acceptance_v011.db` (`user_version` 2→3): all row counts
preserved exactly (files 170, classifications 140, quality 118,
sensitive 24, entities 968, relationships 52, inspections 118,
contents 57 across all historical scans); `entities.origin` backfilled
`hint`, `id_kind` `plain`; legacy rows adopted as generation 1 with
pointers set; `status` and full report render on the migrated DB.
The original `data/acceptance_v011.db` was only ever opened read-only
(`user_version` re-checked = 2 after all tests).

## 6. Deployment boundary (§3)

- Blocker re-verified on this host: `kernel.apparmor_restrict_
  unprivileged_userns = 1`; bwrap not setuid-root; docker.sock denied.
  The docker runner now **fails closed** with the blocker spelled out.
- `ops/run_readonly_docker.sh` hardened to enforce the full §3 list:
  `--network none`, non-root `--user`, `--cap-drop ALL`,
  `no-new-privileges`, source `:ro`, output-only writable + quota-
  capped, `--memory/--memory-swap/--cpus/--pids-limit/--ulimit
  nofile/fsize/core=0`, tmpfs `noexec,nosuid`, no Docker socket
  (asserted), `--privileged` arguments rejected (preflight), output
  cannot be inside source. `ops/run_sandboxed_local.sh` documents its
  residual gaps (no network isolation unprivileged) and adds
  `ulimit -c 0`.
- `ops/ADMIN_BOUNDARY.md`: narrowly scoped admin procedure (rootless
  scoped Docker service account / bwrap enablement / interim read-only
  mount), including post-change verification steps. Explicitly NOT the
  procedure: agent Docker-group membership, sudo, AppArmor disablement.
- `Dockerfile` added (python:3.12-slim, non-root, stdlib-only).

## 7. Unresolved requirements & limitations

1. **OS-enforced isolation boundary** — release-blocking for corporate
   pilots; requires the admin procedure + independent verification
   (four checks in ADMIN_BOUNDARY.md §A.6).
2. **Residual stdlib TOCTOU window** (mailbox/SQLite re-open by path
   after fd validation) — documented; bounded only by the OS boundary.
3. Non-exhaustive detection (SECURITY.md "Detection limitations");
   512 KiB sampled window; unassessed ≠ clean.
4. Pseudonyms are confidential, not anonymous; key-holder can
   re-identify by design. Corporate key provisioning + rotation are
   operator duties not yet exercised with a real multi-scope setup.
5. Benchmarks are synthetic-structure measurements, not enterprise
   extrapolations (fixture density differs from real corpora).
6. Skipped test: docker-boundary (`TestDockerBoundary`) runs once an
   admin enables the boundary.

## 8. Reproduction — non-destructive independent verification

All commands are read-only against the project or write only into a
fresh scratch workspace; none touch `data/`, existing `reports/`, or
Git history. From `/home/glinx-admin/Desktop/EDDiE`:

```bash
# 1. Full test suite (expect: Ran 194 ... OK (skipped=1))
unset EDDIE_PSEUDO_KEY_FILE
.venv/bin/python -m unittest discover -s tests

# 2. Fresh isolated pipeline (never touches data/ or reports/ if --out used)
ACC=$HOME/.hermes/cache/scratch/eddie_verify_v012
mkdir -p "$ACC/keys" "$ACC/out" && cp -r synthetic "$ACC/src"
.venv/bin/python -m eddie.cli --db "$ACC/v.db" keys generate --file "$ACC/keys/p.key"
export EDDIE_PSEUDO_KEY_FILE="$ACC/keys/p.key"
.venv/bin/python -m eddie.cli --db "$ACC/v.db" discover --source "$ACC/src/MR-sample" \
    --full --report-format all --out "$ACC/out" --json

# 3. Idempotency + staleness
.venv/bin/python -m eddie.cli --db "$ACC/v.db" discover --source "$ACC/src/MR-sample" --json
#   -> new=0 changed=0 gone=0
echo "contacto test@example.invalid" >> "$ACC/src/MR-sample/README.md"
.venv/bin/python -m eddie.cli --db "$ACC/v.db" status --json   # stages show stale=1
.venv/bin/python -m eddie.cli --db "$ACC/v.db" discover --source "$ACC/src/MR-sample" \
    --full --resume --out "$ACC/out" --json                     # only stale stages re-run

# 4. Raw-value audit (expect: controls non-empty, VERDICT: PASS)
.venv/bin/python scripts/audit_raw_values.py --db "$ACC/v.db" \
    --reports "$ACC/out" --corpus synthetic

# 5. Scalability benchmark (~1 min; writes only the JSON report)
.venv/bin/python scripts/bench_relationships.py --out /tmp/bench_verify.json

# 6. Migration check (copies the v0.1.1 DB; original untouched)
cp data/acceptance_v011.db /tmp/mig_check.db
.venv/bin/python -m eddie.cli --db /tmp/mig_check.db status --json | head -c 400

# 7. Boundary runner fails closed without admin enablement (expect exit 3)
bash ops/run_readonly_docker.sh synthetic /tmp/nope --dry-run; echo "exit=$?"
```

## 9. Git record

Core `5507a71` → tests `e03b8f2` → fixes `e981b3a` → benchmark `a937855`
→ audit tool `99e08d0` → boundary/CLI `6bc9b15` → docs `258b589` →
(this acceptance report commit). Parent chain reaches v0.1.1 `64f5f8c`
and v0.1.0 history unchanged.

---

EDDiE: Discover what your enterprise knows.
Powered by GLINX.
