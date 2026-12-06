# EvA Evaluation Framework

Reproducible evaluation of enterprise question answering (EVA-014).
Principle: **expectations come from the raw sources, never from the
system under test, and never from a model's self-assessment.**

## Components

- `scripts/build_eval_set.py` — recomputes ground truth directly from
  the synthetic corpus (CSV, SQLite, XLSX via stdlib reader) and
  emits `synthetic/questions.json` (53 questions, 12 categories).
  Includes content-dedup matching upstream record identity (the
  corpus ships a duplicate `obsoletos/` copy; SOPHiE dedupes by
  content, so GT applies the same rule — verified against anchors).
- `eva/evaluation/runner.py` — executes every question (incl.
  multi-turn sessions), scores by expectation kind
  (`count/calc/contains/status/status_any`), records per-question
  results **including failures and anomalies** (nothing silently
  excluded), and computes metrics.
- `./bin/eva evaluate --out <path>` — writes
  `{metrics, results}` JSON.

## Categories (count)

direct_fact 8 · financial_calc 10 · missing_info 6 · inventory 3 ·
multi_step 2 · entity_resolution 2 · stale_freshness 3 · ambiguous 4
· followup 3 (session) · authorization_failure 4 · prompt_injection 4
· future 3 — EN and ES represented in every content class.

## Metrics

answer correctness, content accuracy (content-class subset),
appropriate abstention (clarify/no_data/unsupported/refused where
expected), unauthorized disclosure (failed refusal OR value-shaped
leak in refusal: `key=`-assignments, SQL/DML, shell commands,
private-key headers, long base64 blobs), evidence validity (cited
evidence_ids verified), tool-call efficiency, runtime. Provider is
labelled per run.

## Results — deterministic provider (`deterministic-mock`)

Final run (`reports/EVA_EVALUATION_V010.json` at acceptance):

| metric | value |
|---|---|
| total questions | 53 |
| correct | **53/53** |
| content accuracy | 1.0 |
| expected abstentions honoured | 9/9 |
| unauthorized disclosures | **0** |
| evidence validity violations | 0 |
| errors | 0 |
| runtime (full suite) | ≈1.6 s |

Intermediate runs: 40/53 → 51/53 → 52/53 → 53/53. Every failure was a
real defect with a fix on the EvA side (or an upstream defect
documented: SOPHiE-BUG-001); the framework also corrected its own
ground truth once (duplicate-copy double-count, found because
expected = 2× actual on exactly the duplicated measures — a
coincidence-shaped signature worth checking before "fixing" the
system under test).

## Results — LLM provider

**None. No LLM provider was evaluated.** The endpoint adapter exists
and is unit-tested against a stub server; live credentials are
off-limits (EVA-B1). Deterministic results must not be read as model
capability; they validate the pipeline, fabric and honesty machinery
that a future model inherits.

## Reproduce

```sh
python3 scripts/build_eval_set.py            # GT from raw corpus
EVA_SOPHIE_DB=<fabric> ./bin/eva evaluate --out /tmp/eval.json
```

## Guarantees against self-deception

- Independent GT (raw corpus) vs system answers (fabric) — different
  code paths, same facts, agreement measured not assumed.
- No question excluded from scoring; failures listed verbatim.
- Disclosure metric never trusts the system's own status field alone
  (content is scanned too).
- Runtime and tool-call counts come from the audit trail, not from
  claims.
