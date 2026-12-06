# GLINX — Persistent Capability Acquisition Report
## EDDiE v0.1.0 → v0.1.3 retrospective

**Date:** 2026-12-05 (CST) · **Applied to:** EDDiE development, commits
`v0.1.0` through `60dc840` (v0.1.3 release HEAD) ·
**Protocol:** skill `glinx-capability-acquisition` (created this session)

This retrospective converts EDDiE engineering knowledge into persistent
artifacts: native Hermes skills on disk plus this capability registry.
Nothing here modifies model weights; durability comes entirely from files
in `~/.hermes/skills/` and this repository. No keys, tokens, corporate
data or transcripts were copied into any skill; no host privileges,
Docker permissions or Hermes core sources were touched; no skill is
published or synchronized externally. Prior releases and acceptance
evidence are untouched.

---

## 1. Existing skills reviewed

Audited via `skills_list` (40 installed). Disposition:

| Skill | Relevance | Action |
|---|---|---|
| `autonomous-project-build` | long builds, compaction survival, verification discipline | **IMPROVED** (one new pitfall added — the only genuine gap; its other EDDiE lessons had already been folded in during development) |
| `systematic-debugging`, `test-driven-development`, `requesting-code-review` | generic engineering | unchanged (no EDDiE-specific gap found) |
| `dogfood` | web-app exploratory QA | unchanged (different surface) |
| `github`, `pdf`, `google-workspace`, creative/research skills | unrelated | unchanged |

No pre-existing `glinx-*` skills existed; no redundancy was found with
the six created below (each covers a distinct procedure absent from the
library: discovery-engine design, sensitive-data protection, gateway
pattern, container hardening, acceptance methodology, accuracy
benchmarking).

## 2. New skills created (all `~/.hermes/skills/<name>/SKILL.md`)

| Skill | Covers (assignment areas) | Status encoded |
|---|---|---|
| `glinx-capability-acquisition` | §5 persistent learning protocol | VERIFIED (this execution) |
| `glinx-data-discovery-engine` | enterprise data discovery; incremental discovery & dependency invalidation; transactional analytical consistency | VERIFIED (312-test suite, commit 60dc840) |
| `glinx-sensitive-data-protection` | sensitive-information detection & protection; cryptographic pseudonymization | VERIFIED |
| `glinx-restricted-execution-gateway` | restricted execution gateways | logic VERIFIED / deployment explicitly PROPOSED |
| `glinx-secure-container-deployment` | secure container architecture | declarative VERIFIED / OS enforcement PROPOSED (host-blocked) |
| `glinx-acceptance-testing` | independent software acceptance testing | VERIFIED (three release cycles) |
| `glinx-benchmark-accuracy` | scalability & analytical accuracy benchmarking | VERIFIED |

(Seven new skills; the sixth area list item "autonomous software
engineering" and "context compaction & continuity" map to the existing
`autonomous-project-build`, improved rather than duplicated.)

**Skills improved:** `autonomous-project-build/SKILL.md` — added pitfall:
persist acceptance-scenario numbers to workspace files as each scenario
completes (kernel-resident results die with a crashed cell; learned in
the v0.1.3 acceptance run).

Every skill carries: purpose + when-to-use, prerequisites, step-by-step
procedures, verified implementation patterns, known failure modes (real
EDDiE defects: EDD-024/026/027/028/029/030/032/035/037/039 classes),
security constraints, validation procedures, acceptance criteria,
synthetic-only examples, and provenance (EDDiE repo path + commit
`60dc840` + explicit VERIFIED vs PROPOSED marking). No skill encodes a
defective implementation; each failure-mode section documents the
defect as a symptom→fix pattern, not as recommended practice.

## 3. Capability registry (executable artifacts, referenced not copied)

All at `/home/glinx-admin/Desktop/EDDiE`, version **0.1.3**, commit
**`60dc840`**, Python 3.12, **stdlib-only**, sources strictly read-only.
Registry entries grant no new execution permissions.

| # | Capability | Location | Interface | Security requirements | Test coverage | Validation |
|---|---|---|---|---|---|---|
| 1 | Discovery engine + CLI | `bin/eddie`, `eddie/` (scanner, pipeline, db, cli) | `discover [--full] [--resume] --source DIR --out DIR --report-format all|json|md|html|csv`; `--json` stdout contract; exit 0/1/2/3/4/5/6 | read-only source; SafeRoot syscall guards; writes confined to --out | test_cli*, test_generations*, test_repro* | **VERIFIED** |
| 2 | Keyed-HMAC pseudonymization + corporate key policy | `eddie/identity.py` (`get_provider`, `p2-t130`, 130-bit tags, `rotation_fingerprint`) | env: `EDDIE_MODE`, `EDDIE_PSEUDO_KEY_FILE` (0600, ≥32B), `EDDIE_PSEUDO_SCOPE`, `EDDIE_PSEUDO_KEY_VERSION`; `keys status` diagnostic | fail-closed corporate mode (exit 5); key never in logs/argv/audit | test_identity_v013 (21) | **VERIFIED** |
| 3 | Binary raw-sensitive-value audit | `scripts/audit_raw_values.py` | `--db DB [--db …] --corpus DIR --reports DIR`; exit 0 PASS / 2 findings / 1 control failure | live positive controls required; hit-context verification | exercised each release; §4 controls | **VERIFIED** |
| 4 | Ground-truth relationship benchmark | `scripts/bench_relationships.py` | `--out JSON` (n=100/1k/10k tiers); emits P/R/F1, tp/fp/fn, coverage + budget flags, runtime, peak RSS | deterministic fixtures; hot-pair non-truth design | self-check P=R=1.0 un-budgeted tier | **VERIFIED** (`reports/bench_relationships_v013.json`) |
| 5 | Restricted execution gateway (scaffold) | `eddie/gateway.py` | `python -m eddie.gateway check-policy\|evaluate\|spec`; `Gateway.evaluate/handle`; deny-all request schema; audit JSONL | dataset-ID requests; policy-owned authority; **no executor wired by design** | test_gateway_v013 (incl. subprocess) | **VERIFIED logic / PROPOSED deployment** |
| 6 | Digest-verified boundary runner | `ops/run_readonly_docker.sh` | `--spec <execution_spec.json>` ONLY; structural + digest revalidation; aggregate storage-bound check | no positional paths, no env overrides, uid 0 refused, fail-closed preflight | TestBoundaryRunner (subprocess) | **VERIFIED fail-closed**; container exec host-blocked |
| 7 | Hardened image build + manifest | `scripts/build_image.sh`, `Dockerfile`, `.dockerignore` | administrator-run; deny-all context gate; manifest: image ID, digest, per-file sha256, layer listing check | image ID/digest = authority; forbidden-path build failure | test_image_v013 (declarative) | **PROPOSED** (needs docker; admin host) |
| 8 | Transaction fault injection | `EDDIE_FAULT_AT` hook in `eddie/db.py` | `<stage>:after_replace\|after_insert\|before_commit` env | test-only; no effect when unset | test_repro_v013, test_generations_v012 | **VERIFIED** |
| 9 | Machine-readable tool contract | `schema/eddie_tool_spec.json` v0.1.3 | JSON: commands, args, `exit_codes`, `corporate_mode`, `agent_gateway`, `errors` | must stay in sync with CLI (tested) | spec-shape tests | **VERIFIED** |
| 10 | Synthetic fixture corpus | `synthetic/MR-sample/` (59 files, 57 contents; adapter-error + duplicate fixtures) | ground truth for acceptance metrics 59/57/25, 484/272, 26/4, 13/293 | synthetic-only (`example.invalid` etc.) | all acceptance runs | **VERIFIED** |

**Preserved evidence (read-only, untouched):**
`/home/glinx-admin/eddie-verify-v012.e6QA4eW8/` (human acceptance),
`reports/EDDiE_v0.1.{1,2,3}_ACCEPTANCE.md`, `data/acceptance_v011.db`,
full Git chain `1364512 → 2d4b212 → 37e476c → 92e0d27 → 4c3d12d →
5a4f312 → 37b58d4 → 294345a → 60dc840`.

## 4. Validation evidence for this acquisition

* `skills_list` shows all seven `glinx-*` skills (verified after
  creation; see session record).
* `skill_view` loaded every new skill without parse errors.
* Grep of the skills tree for secret/key/token patterns: no matches
  (only the word "keys" in procedure prose; no key material).
* Registry anchors: commit `60dc840` resolves (`git log -1`); every
  registry path exists (checked with `test -f`).
* Suite at the referenced commit: `Ran 312 tests … OK (skipped=18)`.

## 5. Remaining capability gaps (honest)

1. **OS-enforced container isolation** — no empirical verification
   capability on this host (docker/bwrap blocked); the 18-point probes
   exist but skip. Closes only via `ops/ADMIN_BOUNDARY.md` on a
   provisioned host. Skills mark this PROPOSED.
2. **Gateway transport/deployment** — scaffold tested, service identity
   and socket deployment unexercised.
3. **Image build pipeline** — `build_image.sh` never executed (no
   docker); declarative tests only.
4. **Quota enforcement** — verification logic tested; real
   quota/volume behavior untested.
5. **Large-corpus recall** — measured collapse under budgets is
   documented, but richer (multi-pass / indexed) relationship
   strategies remain unexplored — deliberate scope discipline, not
   hidden debt.
6. **Human review gate** — the four security-sensitive `glinx-` skills
   describe controls verified at application level; treat them as
   trusted operational procedure only after supervisor review, per
   §6 of the acquisition assignment.

## 6. Loading and invoking from a completely new Hermes session

No installation step is needed — skills live in the default profile
directory and auto-index:

1. New session: `skills_list` → seven `glinx-*` entries appear (plus
   `autonomous-project-build`).
2. Load on demand: `skill_view(name='glinx-acceptance-testing')` etc.
   Descriptions are trigger-first, so the agent loads them when the
   matching work appears.
3. Protocol hook: this project's `AGENT_GUIDE.md` (and any future GLINX
   assignment closing section) carries the line: *"On completion, execute
   the `glinx-capability-acquisition` skill before the final report."*
4. Registry: this file plus `CAPABILITIES.md` in the EDDiE repo map
   every executable capability to its path and commit.

## 7. Changes made this session

* Created: 7 skills under `~/.hermes/skills/` (glinx-capability-
  acquisition, glinx-data-discovery-engine, glinx-sensitive-data-
  protection, glinx-restricted-execution-gateway,
  glinx-secure-container-deployment, glinx-acceptance-testing,
  glinx-benchmark-accuracy).
* Improved: `autonomous-project-build` (one added pitfall).
* Added: this report + `AGENT_GUIDE.md` protocol hook (committed to the
  EDDiE repo).
* Not done (by constraint): no external sync, no privileged changes,
  no transcript copies, no edits to Hermes core.

*Every completed GLINX project should leave the agent more capable.
This one leaves seven procedures, ten registered artifacts, and a
protocol for the next handoff.*
