# EDDiE v0.1.3 — Acceptance Report
## Correctness, Integration & Secure Deployment Readiness

**Date:** 2026-12-05 (CST) · **Baseline:** v0.1.2 (`1364512`) ·
**Release HEAD:** see §10 · **Platform:** GLINX · **Host:** DGX Spark
(uid 1001, Ubuntu 24.04, Python 3.12.3, no sudo used)

**Verdicts (§11): SYNTHETIC USE: GO · CORPORATE PILOT: NO-GO ·
PRODUCTION: NO-GO.**

---

## 1. Scope and method

v0.1.3 is a corrective release addressing EDD-023 … EDD-040, derived
from defects independently discovered during human-operated acceptance
of v0.1.2. All work used synthetic data in fresh workspaces with
independently generated test keys; no host security policy was changed;
no sudo executed; the preserved human evidence directory
`/home/glinx-admin/eddie-verify-v012.e6QA4eW8/` was listed once and
never modified (its key and DB were never opened); no existing key
material was accessed; no destructive cleanup performed.

Evidence produced this release:

* Full regression suite: **312 tests, 0 failures, 18 documented skips**
  (every skip is an OS-gated boundary probe blocked on this host — see
  §7; no security test was concealed or converted to a pass).
* A comprehensive synthetic acceptance exercise (§4) reproducing the
  human baseline numbers and every §7 scenario via real CLI subprocesses.
* Ground-truth-scored benchmarks (§5): `reports/bench_relationships_v013.json`.
* A binary raw-sensitive-value audit with live positive controls (§6).

## 2. Baseline reconciliation (v0.1.2 human acceptance vs v0.1.3 fresh run)

Fresh comprehensive run
(`./bin/eddie --db acc.db --json --quiet discover --source synthetic/MR-sample
--full --report-format all --out out/run1`, new DB, new key):

| Metric | Human v0.1.2 | v0.1.3 fresh run |
|---|---|---|
| Physical files | 59 | **59** |
| Unique contents | 57 | **57** |
| Directories (walked) | 25 | **25** |
| Successful inspections | 56 | **56** (3 files retain adapter errors) |
| Entity mentions | 484 | **484** |
| Unique entities (etype,value) | 272 | **272** (268 distinct values; 4 values span 2 types) |
| Relationships | 26 (4 candidate joins) | **26** (candidate_join 4 + shared_entity_reference 22) |
| Sensitive files / detections | 13 / 293 | **13 / 293** (email 239, phone_mx 42, curp_mx 8, credit_card 2, password 1, secret_assignment 1) |
| Report artifacts | 20 | **20** (json+md+html+17 CSV bundle files) |
| Unresolved inspection errors | 3 | **3** (`provenance.unresolved_errors`) |
| Exit code | n/a (v0.1.2 defect) | **4 = partial = JSON status = pipeline overall** |

### EDD-025 errata (14 vs 13 sensitive files)
Root cause established by differential analysis, **detector unchanged**:
the v0.1.2 acceptance workspace contained one extra file,
`IT/config_erp.txt`, an EDDiE-authored credential-probe fixture created
during v0.1.2 invalidation testing; it legitimately contains detectable
probes, so that workspace reported 14 sensitive files. The pristine
corpus yields 13/293 with per-type totals identical to the independent
run (reproduced again in this release: 13/293, exact profile above).
The discrepancy was a **fixture/reporting** matter — file-count
findings are corpus-scoped; detection logic was not modified to chase a
number (per assignment). Record:
`~/.hermes/cache/scratch/eddie_v013_acc/edd025_findings.md`.

## 3. Requirement-by-requirement findings

For each: finding → corrective implementation → verification.

### EDD-023 — Complete discovery CLI integration — FIXED
Finding: `discover` had no `--out`; reports could only be redirected by
Python workaround. Fix: `discover --out DIR` routes **every** requested
format to the destination (csv keeps its `<base>_csv/` bundle);
standalone `report --out` untouched; CLI help, README, tool spec and
reproduction commands updated. Verified: subprocess tests assert all
artifacts land under `--out` and pipeline-recorded paths lie inside it
(`tests/test_cli_v013.py`); acceptance run wrote 20 artifacts to
`out/run1` with no workaround.

### EDD-024 — Process exit semantics — FIXED
Finding: `discover --full` returned 0 even when the pipeline reported
unsuccessful completion. Fix: outcome map 0 complete · 1 execution
failure · 2 authorization failure · 3 usage · **4 partial** ·
**5 security refusal** · 6 interrupted; process exit == `--json`
status == pipeline `overall`. Verified: exit-4 partial run, exit-2
authorization, exit-5 security refusal, agreement assertions — all via
subprocess (`tests/test_cli_v013.py`); acceptance steady resume rc=4 =
status `partial` = overall `partial`.

### EDD-025 — Sensitive-file counting discrepancy — RESOLVED (§2 errata)

### EDD-026 — New-file analytical invalidation — FIXED (confirmed defect)
Finding: invalidation considered only changed/gone; a new file left all
six stages skipped on resume and the pipeline declared completed
success. Fix: scanner records `new` alongside `changed`
(`_invalidated_rels`), invalidates on new/changed/gone with reason
`discover: N new, M changed, K gone`; inventory revision (`invrev`)
drives freshness for all stages. Verified: subprocess tests (new file
forces re-analysis; unchanged dataset stays fresh — no spurious
invalidation); acceptance: added `NUEVO_cliente_extra.txt` → all five
analytical generations advanced 1→2 and the sensitive current
generation went 13→**14** files on resume.

### EDD-027 — Report dependency invalidation — FIXED (confirmed defect)
Finding: report reuse used the generic stage-freshness check — blind to
destination/formats/artifact existence — so reports were "reused" while
analytical generations advanced, and a deleted artifact still counted
as success. Fix: dedicated dependency fingerprint {inventory revision,
per-stage generations, policy versions, coverage/failure states,
formats, destination, artifact existence, schema version}; missing
artifacts regenerate; same-second collisions append `-2`, `-3` so
history is never overwritten. Verified: 4 subprocess freshness tests
(reuse only on dependency match; new destination regenerates; missing
artifact recovered; analytical change regenerates).

### EDD-028 — Cryptographic tag length — FIXED (docs were wrong; code now ≥128-bit)
Finding: implementation truncated tags to 16 base32 chars = **80
effective bits** while the CLI claimed 128. Fix: tags are 26 base32
chars = **130 bits**; scheme constant `p2-t130` is mixed into the MAC
message so legacy 80-bit tags are cryptographically unreachable under
the same key (no silent scheme mixing); `PROTECTION_VERSION=0.1.3-p3`
marks affected stages stale; type/scope/key-version separation
retained; docs corrected (pseudonymization, not anonymization). No
automatic re-tagging of historical data (would fabricate cross-scheme
links). Verified: length/entropy-floor tests, cross-scheme
non-interchangeability, CLI output shape.

### EDD-029 — Preserve partial completion through resume — FIXED (confirmed defect)
Finding: a prior partial stage became "skipped_already_completed" on
resume and the pipeline declared completed success. Fix: execution
disposition separated from analytical outcome
(`status: skipped` + `analytical_outcome: completed|completed_partial|failed`);
overall computed from analytical outcomes only; original coverage and
unresolved errors exposed. Verified: subprocess tests; acceptance
steady resume: `inspect completed_partial`, skipped stages carry
`analytical_outcome: completed`, overall stays **partial (rc 4)**.
(One documented assertion rename in `tests/test_generations_v012.py`,
strengthened with the new field.)

### EDD-030 — Preserve unresolved inspection failures — FIXED (confirmed defect)
Finding: after modifying one file, incremental inspection reported 1
success / 0 errors while 3 adapter errors remained unresolved in the
inventory; the pipeline declared complete success. Fix: provenance now
carries cumulative `unresolved_errors` (current inspection outcomes
across runs), distinct from latest-run stats; non-zero keeps the run
`partial`; resolved errors and unassessed formats are distinguished
(definitions embedded in provenance). Verified: subprocess test
(incremental success cannot hide open errors) + acceptance report
provenance `unresolved_errors: 3` with rc 4.

### EDD-031 — Inspection generation consistency — DOCUMENTED & EXPOSED
Finding: the inspection generation appeared frozen because inspection
stores ONE current row per file (freshness rides the inventory
revision); its generation counter counts completed inspection
executions. Fix: semantics now explicit in
`provenance.inspection {generation, semantics}` with definitions;
dependency invalidation against inspection revisions tested (generation
advanced 1→2 when inspection re-ran during resume; report reuse keys
on it).

### EDD-032 — Mandatory persistent identity key for corporate mode — IMPLEMENTED
`EDDIE_MODE=corporate` fails closed **before any work** on: absent /
unreadable / malformed key, <32 bytes (256-bit floor), any group/other
permission bits, key-version mismatch, absent/default
(`default-scope`) scope, or `EDDIE_PSEUDO_KEY` env usage → exit 5
`security_refusal` / `corporate_key_error`; **no ephemeral
degradation**. `keys status` remains runnable as the non-disclosing
diagnostic (exit 5 when invalid — proven this release). Same key across
separate processes → identical pseudonym sets (subprocess-proven).
Key/version/scope changes flow into sensitive/entities stage policy
hashes via a non-secret rotation fingerprint → affected analysis goes
stale automatically. Key material never appears in argv, logs, audits
or reports (tested). Ephemeral keys remain allowed only in the
explicit default `synthetic` mode. Pseudonymized data is never treated
as anonymous (docs + report disclaimers). 21 tests
(`tests/test_identity_v013.py`) + subprocess repro
(`tests/test_repro_v013.py`).

### EDD-033 — Restricted execution gateway — IMPLEMENTED (scaffold, no privileged service)
`eddie/gateway.py`: agents submit `{request_id, agent_id, dataset_id,
operation, options}` — dataset IDs, never paths/commands. Deny-all
field policy: unknown fields rejected (`unknown_field`); host-authority
fields (image/uid/gid/mounts/cmd/shell/env/network/privileged/source/
key/…) refused **by name at any nesting depth** (`forbidden_field`).
Administrator policy (`ops/gateway_policy.example.json`) determines:
approved dataset, authorized operations, image **digest**, run uid/gid
(>0), key reference, enterprise scope, output destination, resource
limits, result exposure, per-agent grants. ExecutionSpec is built only
from policy over a fixed operation argv map (request text never
reaches argv — injection-safe by construction); audit log is
append-only JSONL with decisions/digests only (argv/paths/secrets
stripped; tested). MockExecutor tests cover authorization, validation,
spec construction, exposure and audit; scaffold CLI
(`python -m eddie.gateway check-policy|evaluate|spec`) exercised via
subprocess. **No privileged service installed or activated**; trust
boundary and account separation documented (ADMIN_BOUNDARY §1).

### EDD-034 — Comprehensive isolation acceptance tests — IMPLEMENTED (§7 table)
`tests/test_isolation_v013.py`: app-level acceptance (passes now):
source integrity after full scan; key material absent from every output
artifact (raw + hash forms) with the key untouched at 0600;
source/output overlap refusal; unauthorized execution requests refused;
summary-only result envelope free of paths/argv; concrete resource
limits in the spec. The 18-point OS checklist runs as real container
probes against the built image and **skips on this host with the exact
recorded blocker** (docker.sock permission denied; AppArmor userns
restriction; bwrap not setuid). Mocked/gateway tests are explicitly NOT
claimed to establish OS isolation.

### EDD-035 — Benchmark analytical accuracy — IMPLEMENTED (§5)

### EDD-036 — Minimal immutable application image — IMPLEMENTED
Deny-all `.dockerignore` (first rule `*`; only `eddie/**` +
`schema/**` included; explicit belt-and-braces exclusions: `.git`,
`*.db`/`*.sqlite`, `reports/`, `keys/`, `*.key`, `.env*`,
`hermes_session_backup.json`, logs, `.venv`, `synthetic/`, `tests/`,
ssh/aws/gnupg material). Dockerfile: `COPY .` replaced by two explicit
enumerated COPYs; nologin uid 10001 (must match policy `run_user` —
tested); exec-form entrypoint; no venv. `scripts/build_image.sh`
(administrator): refuses a non-deny-all context, builds, writes a
**build manifest** (immutable image ID = authority, repo digest, base,
per-file sha256 of included sources, image app listing) and post-build
content verification that **fails** on forbidden paths, then prints the
exact policy `image.digest` line to pin. The gateway refuses any policy
whose image lacks a digest — mutable tags are never the security
authority. The v0.1.2 live-repo runtime mount is gone (tested:
runner contains no `-v $PROJECT_DIR` / `/opt/eddie`). No image was
built or published from this host (no docker access; admin procedure).

### EDD-037 — Eliminate runtime security overrides — FIXED
`ops/run_readonly_docker.sh` now accepts **only** `--spec
<execution_spec.json>`: positional source/output, trailing EDDiE
arguments, `EDDIE_IMAGE/EDDIE_UID/EDDIE_GID` overrides and arbitrary
command tails removed; the spec (rendered from administrator policy)
is digest-verified and structurally revalidated before exec — root
uid/gid, `--privileged`, `--cap-add`, docker.sock, host network and
shell-interpolation shapes all refused; unknown request parameters
rejected at the gateway. Tested: usage/positional/tamper refusals exit
3; a valid spec stops fail-closed at the (blocked) daemon — the agent
has no usable knob.

### EDD-038 — Correct mount and persistence configuration — IMPLEMENTED
Spec mounts are exactly three: `/source` (policy source, `:ro`),
`/output` (dedicated rw results; DB at `/output/eddie.db`, reports at
`/output/reports`), and the key file read-only at
`/run/eddie/keys/pseudo.key` — no project or key-directory mounts;
root filesystem `--read-only`; tmpfs scoped `noexec,nosuid,size=256m`.
Policy refuses source/output equality and ancestor/descendant overlap
in either direction (normalised paths — `.`-sneak tested); key
reference may not live under source or output. Tested against the real
spec argv (`tests/test_image_v013.py`) and end-to-end through the
runner preflight. Residual (documented): symlink substitution *on the
source* is contained by the ro mount + SafeRoot refusal inside, not by
policy path checks.

### EDD-039 — Enforce real storage constraints — IMPLEMENTED (verification fail-closed)
`RLIMIT_FSIZE` (single-file cap) explicitly documented as insufficient
for aggregate capacity. Runner verifies an **aggregate** bound before
launch: user/group quota visible on the output filesystem OR a
dedicated volume whose total size ≤ 1.5× the policy
`limits.storage_mb`; otherwise refuses (exit 3). Limits sized to
accommodate legitimate SQLite + report output (policy `storage_mb` +
fsize headroom). Corporate execution requires quota verification
(ADMIN_BOUNDARY §5 + gate §8). Real quota enforcement is PROVISIONED
BY THE ADMINISTRATOR and remains unverified on this host (skip #14
explicit).

### EDD-040 — Correct administrator deployment documentation — DONE
`ops/ADMIN_BOUNDARY.md` rewritten: four identities (human administrator
/ unprivileged GLINX agent / trusted gateway service `eddie-gw` /
container runtime uid 10001) with explicit authorities; rules: agents
never touch Docker/policy/specs; a Docker context alone is NOT an
authorization boundary; no agent Docker group membership; no global
setuid bwrap; no AppArmor disabling; rootless-Docker feasibility
checklist (subuid/subgid + newuidmap, linger, cgroup v2 controller
delegation — without which CPU/memory/pids limits are NOT enforced —
slirp4netns optional, XFS project quota); per-execution gateway flow;
aggregate storage section; 18-point independent boundary verification
list; rollback; explicit authorization gate checklist. **Manual
read-only mounting alone declared insufficient for corporate
deployment.**

## 4. Acceptance exercise (v0.1.3, fresh workspace)

Scenario results (all through `./bin/eddie` subprocesses; full record
`~/.hermes/cache/scratch/eddie_v013_final_acc/acceptance_run.json`):

1. Fresh comprehensive scan → **rc 4, status partial** (3 unresolved
   fixture errors), §2 numbers reproduced, 20 artifacts in `--out`.
2. Unchanged incremental → rc 0 `completed`, new 0 / changed 0 /
   unchanged 59 (no spurious invalidation).
3. New file (with a fictional e-mail) → incremental sees 1 new;
   `--full --resume` re-runs analysis: all analytical generations 1→2,
   sensitive current generation 13→14 files (EDD-026).
4. Modified / removed / restored file scenarios → re-analysis forced,
   gone files carry no current sensitive rows (`tests/test_repro_v013.py`).
5. Steady comprehensive resume → rc 4 `partial`, `inspect
   completed_partial`, skipped stages carry `analytical_outcome:
   completed`; provenance `unresolved_errors: 3`,
   `inventory_revision`, inspection semantics block present.
6. Binary raw-value audit of the fresh DB + all 20 artifacts →
   **PASS (exit 0)** with positive controls live (§6).
7. Corporate mode with missing key → exit 5 `corporate_key_error`;
   `keys status` diagnostic runs (exit 5, no key material, precise
   reason).
8. Gateway: authorized request → decision + spec digest + audit line;
   forbidden-field request → denied + audited; runner rejects tampered
   spec (digest), usage errors and unknown args (exit 3).
9. Fault injection (`EDDIE_FAULT_AT=sensitive:before_commit`) through
   the CLI → non-zero exit, zero rows committed; fault-free rerun
   recovers (generation advances, rows present).

## 5. Benchmarks — scalability AND analytical accuracy (EDD-035)

`reports/bench_relationships_v013.json` (fixture ground truth:
identifier pairs share `V-*` values; schema pairs share family
columns; high-frequency "hot" pairs are non-truth by design —
matching expected pair COUNTS is explicitly not treated as correct
identification):

| n | status | P | R | F1 | notes |
|---|---|---|---|---|---|
| 100 | complete | **1.0** | **1.0** | **1.0** | 450/450 truth pairs; 435 hot-induced pairs suppressed → **0 FP** |
| 1,000 | budget-limited (`max_relationships`) | **1.0** | 0.444 | 0.615 | top-2000 kept all 500 true identifier joins (score prioritisation) |
| 10,000 | budget-limited (`max_candidate_pairs(schema)` + `max_relationships`) | **1.0** | 0.044 | 0.085 | 2000/2000 returned pairs true; identifier recall 0.4 |

Runtime/memory (relationship stage): 0.017 s / 25.7 MB (n=100), 0.118 s
/ 56.7 MB (n=1,000), 0.972 s / 327 MB (n=10,000) — consistent with the
independent human measurements (0.017/0.108/1.064 s; 25.5/55.4/320.5
MB). **Budget exhaustion is now reported AS recall loss with explicit
`budget_limited_execution` and coverage flags**, not hidden by expected
counts. Precision holds at 1.0 because truncation drops lowest-score
pairs and generic values are suppressed; at corpora beyond budget,
recall — not precision — is the constrained axis, and reports say so.

## 6. Raw sensitive-value audit (with live positive controls)

`scripts/audit_raw_values.py --db <fresh DB> --corpus synthetic
--reports <20 artifacts>` → **PASS (exit 0)**: no raw e-mail/phone/
CURP/RFC/SSN/PAN values in any byte of the database (incl.
WAL/journal) or any report artifact. Controls re-validated live this
release: (a) originals ARE findable in the source corpus; (b) values
ARE findable in DB pages after rows are deleted (partial-DELETE
control; full-DELETE truncation trap documented). Historical caveat
carried from ADR-019: pre-v0.1.2 databases are rebuilt, never scrubbed.

## 7. Security controls — verified vs merely proposed

**VERIFIED by executed tests on this host:** exit-code honesty;
invalidation/freshness (inventory events, report dependencies, missing
artifacts); partial-outcome preservation; cumulative unresolved errors;
130-bit tag + scheme separation; corporate key policy fail-closed
(matrix + subprocess); cross-process identity stability; rotation/
scope invalidation fingerprints; gateway request/policy/spec/audit
logic; runner fail-closed behaviour (tamper/usage/daemon); context/
Dockerfile content policy; mount/limit configuration in the spec;
aggregate storage verification logic; source integrity; key
non-exposure in outputs; raw-value audit with controls; fault-injection
rollback; benchmark accuracy scoring.

**PROPOSED / admin-gated (NOT claimed here):** OS-enforced container
isolation (18-point checklist — all skip on this host), real quota
enforcement, deployed account separation (eddie-gw vs agent), image
build + digest pinning on the target host, gateway transport wiring.
Skipped tests (18): 16 container probes + 1 quota verification + 1
v0.1.2 docker-boundary — every one lists the blocker: `kernel.
apparmor_restrict_unprivileged_userns=1`, bwrap not setuid-root,
`docker info` permission denied. None can be "passed" without host
changes this assignment forbids.

## 8. Remaining limitations (honest)

1. **No OS-enforced isolation on this host** — application-level
   guards (SafeRoot, ulimits, read-only opens) are defense-in-depth,
   not a corporate boundary.
2. Pattern-based detection is **not comprehensive DLP**; formats never
   present in the corpus cannot have their false-negative rate
   measured; no exhaustive sensitive-detection claim is made.
3. Pseudonyms are **not anonymity**; the key is the bearer asset.
4. Residual TOCTOU: `mailbox`/SQLite stdlib re-open by path after
   validated access (documented; OS boundary is the control).
5. The gateway is a **scaffold**: no privileged daemon, no transport;
   production deployment (accounts, socket, approvals) is admin work
   per ADMIN_BOUNDARY.md.
6. v0.1.3 changes pseudonyms (130-bit scheme); v0.1.2 pseudonyms do
   not carry over — deliberate, cross-scheme linkage is impossible.
7. Relationship recall is budget-capped on large corpora (§5);
   budgets are explicit and reported.
8. Historical databases/reports from pre-v0.1.3 retain older tag
   formats; treat by provenance, never mix schemes in one query result.

## 9. Deployment architecture (updated)

Agent → gateway request (dataset ID only) → administrator policy
(digest-pinned image, run identity, limits, key ref, scope, exposure)
→ ExecutionSpec (digest-bound, revalidated) → spec-only boundary runner
→ container: uid 10001, `--network none`, `--cap-drop ALL`,
`no-new-privileges`, read-only rootfs, `/source` ro + `/output` rw +
key ro, aggregate storage bound verified. Details and the four-identity
trust model: `ops/ADMIN_BOUNDARY.md` (EDD-040), ADR-024.

## 10. Git commits (branch `main`, all incremental, clean tree)

| commit | content |
|---|---|
| `1364512` | v0.1.2 baseline (release HEAD) |
| `2d4b212` | EDD-023/024/026/027/029/030/031 + 15 CLI subprocess tests |
| `37e476c` | EDD-025 forensics, EDD-028/032 + 21 identity tests |
| `92e0d27` | EDD-033/037 gateway + strict execution spec + runner (35 tests) |
| `4c3d12d` | EDD-036/038/039/040 image, mounts, quota verification, admin docs (15 tests) |
| `5a4f312` | EDD-034/035 isolation acceptance + benchmark accuracy (23 tests + bench) |
| `37b58d4` | §7 reproduction suite (9 subprocess tests) |
| `294345a` | documentation pass + version 0.1.3 |
| (this) | acceptance report |

## 11. Release decisions

**SYNTHETIC USE — GO.** Corrected software behaviour, 312 regression
tests pass (18 documented, blocker-scoped skips), reproducible
synthetic acceptance results (§2/§4), accuracy-scored benchmarks (§5),
raw-value audit clean with live controls (§6).

**CORPORATE PILOT — NO-GO.** Independently verified OS-enforced
isolation does not exist on this host and cannot be created without
forbidden host changes; ADMIN_BOUNDARY §8 gate items are unmet (18-point
verification, deployed accounts, real quota, digest-pinned image). The
gateway is a tested scaffold, not a deployed service. This verdict is
expected and stands per §9 of the assignment.

**PRODUCTION — NO-GO.** Pilot gate is prior to production; no
penetration/hardening review of the deployment stack has been
performed; automated tests are not an authorization.

## 12. Independent verification commands (non-destructive)

```bash
cd ~/Desktop/EDDiE

# 1. Full regression suite (expect: Ran 312 ... OK (skipped=18))
unset EDDIE_PSEUDO_KEY_FILE EDDIE_PSEUDO_KEY
.venv/bin/python -m unittest discover -s tests

# 2. Fresh comprehensive acceptance (fresh dir + fresh key).
# NOTE: scan identity is (database, absolute source path) — every scan
# below must use the SAME source path or it starts a new scan (correct
# behavior, but it would mask invalidation).
W=$(mktemp -d); mkdir -p "$W/keys" "$W/out"
cp -r synthetic/MR-sample "$W/corpus"
head -c 32 /dev/urandom | od -An -tx | tr -d ' \n' | sed 's/^/v1:/;s/$/\n/' \
  > "$W/keys/k.key"; chmod 600 "$W/keys/k.key"
EDDIE_PSEUDO_KEY_FILE="$W/keys/k.key" ./bin/eddie --db "$W/a.db" \
  --json --quiet discover --source "$W/corpus" --full \
  --report-format all --out "$W/out/run1" > "$W/run1.json"; echo "rc=$?"
# expect rc=4 (partial: 3 synthetic adapter-error fixtures),
# status == "partial"; 20 artifacts under $W/out/run1

# 3. Exit/JSON/pipeline agreement
.venv/bin/python - "$W/run1.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
assert d["status"] == d["pipeline"]["overall"] == "partial", d["status"]
assert d["exit_code"] == 4, d["exit_code"]
print("agree: exit 4 == status partial == pipeline overall partial")
PY

# 4. New-file invalidation (append file, resume; expect sensitive
# generation 2 with 14 files — the 13 corpus files + the new one)
echo "x: new.client@example.invalid" > "$W/corpus/n.txt"
EDDIE_PSEUDO_KEY_FILE="$W/keys/k.key" ./bin/eddie --db "$W/a.db" \
  --json --quiet discover --source "$W/corpus"   # expect stats.new == 1
EDDIE_PSEUDO_KEY_FILE="$W/keys/k.key" ./bin/eddie --db "$W/a.db" \
  --json --quiet discover --source "$W/corpus" --full --resume \
  --report-format json --out "$W/out/run2"
sqlite3 "$W/a.db" "SELECT value FROM meta WHERE key='cgen:1:sensitive'"
sqlite3 "$W/a.db" "SELECT count(DISTINCT s.file_id) FROM sensitive s, meta m \
  WHERE m.key='cgen:1:sensitive' AND s.gen = CAST(m.value AS INT)"
# Steady state (EDD-029): re-run the same resume; skipped stages must
# carry analytical_outcome and rc must STAY 4 (never 0):
EDDIE_PSEUDO_KEY_FILE="$W/keys/k.key" ./bin/eddie --db "$W/a.db" \
  --json --quiet discover --source "$W/corpus" --full --resume \
  --report-format json --out "$W/out/run3"
# expect: status/overall "partial"; stages like
# {"classify": ("skipped", "completed"), ...,
#  "inspect": ("completed_partial", ...)}

# 5. Corporate fail-closed (expect exit 5 corporate_key_error)
EDDIE_MODE=corporate EDDIE_PSEUDO_SCOPE=acme \
EDDIE_PSEUDO_KEY_FILE="$W/absent.key" \
  ./bin/eddie --db "$W/x.db" --json discover --source "$W/corpus"; echo "rc=$?"

# 6. Raw-value audit (expect exit 0 PASS with live controls)
.venv/bin/python scripts/audit_raw_values.py --db "$W/a.db" \
  --corpus synthetic --reports "$W/out/run1"

# 7. Gateway demo (evaluation only; expect authorized + digest, then denied)
cp ops/gateway_policy.example.json "$W/pol.json"   # edit dataset paths to $W
.venv/bin/python -m eddie.gateway check-policy --policy ops/gateway_policy.example.json

# 8. Benchmarks (regenerates v013 accuracy table; ~10 s)
.venv/bin/python scripts/bench_relationships.py --out "$W/bench.json"

# 9. Boundary probe status (expect documented skips)
.venv/bin/python -m unittest tests.test_isolation_v013 -v 2>&1 | tail
```

These commands create only new temporary artifacts; nothing existing is
modified, and none requires privilege.
