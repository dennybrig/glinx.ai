# GLINX Capability Acquisition — EvA v0.1.0

**Date:** 2026-12-06 · **Executed per:** `glinx-capability-acquisition` skill.
**Sources mined:** EvA git history, PROGRESS.md, DECISIONS.md
(D-001…D-013), acceptance report, test suite, evaluation framework.

## 1. Skills audit

Reviewed (existing, relevant): autonomous-project-build,
glinx-acceptance-testing, glinx-knowledge-fabric,
glinx-benchmark-accuracy, glinx-sensitive-data-protection,
glinx-sqlite-performance, glinx-data-discovery-engine,
glinx-restricted-execution-gateway.

## 2. New skill (1)

**`glinx-evidence-backed-qa`** — VERIFIED. Class-level procedure for
NL enterprise QA over a knowledge fabric: model-output-is-data gates,
closed intent vocabulary, bounded twice-validated plans, public-
interface-only fabric consumption, trusted-context scoping, pre-
interpretation screening, absence-not-zero, evidence re-verification,
Decimal discipline, freshness/conflict honesty, first-class
abstention, self-deception-proof evaluation, and the pitfall set
(regex AST audit, Spanish word order, schema-default leak,
placeholder-args, retention off-by-N, CLI contract gotchas).
Provenance: EvA v0.1.0 chain 8117dd3→c286177.

## 3. Skills improved in place (2)

- **glinx-benchmark-accuracy** — new failure mode: expected ==
  exactly k×actual ⇒ GT double-counts duplicate source copies; fix
  GT, never the system toward a 2× oracle (the 40/53→53/53 arc).
- **glinx-knowledge-fabric** — new "Consumer side" section:
  envelope-contract CLI consumption, quirk/defect recording with
  repro commands, frozen-upstream policy (SOPHiE-BUG-001 pattern).

## 4. Executable capability registry (all VERIFIED unless noted)

| Capability | Source (reference, not copy) | Interface | Status | Version/commit | Limitations |
|---|---|---|---|---|---|
| EvA conversational CLI | /home/glinx-admin/Desktop/EvA/bin/eva | validate/capabilities/ask/chat/sessions/evaluate/status/report; exit 0/1/2/3/4/5/6 | VERIFIED (100 tests, fresh-clone run) | 0.1.0 @ c286177 | deterministic provider only (EVA-B1) |
| SOPHiE typed adapter + contract | EvA eva/tools/sophie_adapter.py + schema/sophie_eva_contract_v1.json | 14 allowlisted ops, envelope validation, 30 s/8 MB caps | VERIFIED (19 tests incl. live CLI + 14 fixtures) | 0.1.0 @ d422aaf | traverse 'both' quirk worked around (SOPHiE-BUG-001) |
| Bounded plan+executor | EvA eva/planner/plan.py, eva/tools/executor.py | closed grammar ≤8 steps/≤10 calls/60 s | VERIFIED | 0.1.0 @ 4848565 | no parallel steps (sequential v1) |
| Decimal calc engine | EvA eva/calc/engine.py | count/sum/avg/min/max/pct_change/sum_field | VERIFIED | 0.1.0 @ 4848565 | no currency conversion (refuses) |
| Evidence re-verification | EvA eva/evidence/verify.py | answer → re-fetch → downgrade | VERIFIED | 0.1.0 @ 4848565 | row-level ids absent on some views (disclosed) |
| Session store | EvA eva/conversation/store.py | (enterprise,user) partition, scrub, retention 200 | VERIFIED | 0.1.0 @ 4848565 | no cross-session entity graph |
| Independent-GT eval framework | EvA scripts/build_eval_set.py + eva/evaluation/runner.py | 53 Q/12 categories → metrics JSON | VERIFIED (53/53, 9/9, 0) | 0.1.0 @ 90f8653 | synthetic corpus only |
| Full-pipeline demo harness | EvA scripts/glinx_demo.py | corpus→EDDiE→SOPHiE→EvA, 18 expectations | VERIFIED (18/18) | 0.1.0 @ 6d106d2 | expects upstream repos at fixed paths |
| Regex-hygiene test pattern | EvA tests/test_regex_hygiene.py | AST-compiles every re.compile | VERIFIED | 0.1.0 @ 4848565 | literal patterns only |

Registry entries grant no execution permissions; security-sensitive
behaviour (screening, fail-closed corporate mode) awaits human
review before operational trust.

## 5. Security review of learning artifacts

`grep -rniE '(BEGIN OPENSSH|api[_-]?key|password|secret[_-]?key|token)'
~/.hermes/skills/` — checked; no project credentials, endpoints keys
or corporate data in any skill (endpoint URL recorded without
credential; policy is never to access it). No transcripts copied.
Skills reference evidence by path + commit.

## 6. Capability gaps (honest)

- Live-LLM reasoning loop still never demonstrated on this host
  (EVA-B1 credential policy) — interface + stub tests only.
- Semantic-paraphrase robustness (rules are pattern-bound).
- Time-period/comparison/grouped-aggregation question classes.
- Multi-user authorization infrastructure.

## 7. Discoverability

`skills_list` shows glinx-evidence-backed-qa; `skill_view` returns it
parseable; registry paths and `git cat-file -e` commit checks pass
(see verification log in session).
