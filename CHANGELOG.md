# Changelog

## 0.1.0 — 2026-12-06 (synthetic development release)

First functional release of EvA, the GLINX conversational intelligence
engine. Deterministic vertical slice; model-independent architecture.

### Added

- **Model-independent reasoning**: `ModelProvider` interface +
  `schema/model_interface_v1.json`; DeterministicMockProvider
  (self-disclosing); QwenLocalProvider (OpenAI-compatible localhost
  adapter; stub-tested; live blocked by EVA-B1). Closed ES/EN intent
  vocabulary (`schema/eva_intents_v1.json`) with validation gate:
  model output is data, rejected before planning if non-conformant.
- **SOPHiE integration**: `schema/sophie_eva_contract_v1.json`
  (subprocess-CLI transport, 14 typed ops, envelope rules, exit-code
  mapping, documented quirks incl. SOPHiE-BUG-001); adapter with
  allowlist, parameter bounds, structural envelope validation,
  timeout/size limits; 14 live fixtures.
- **Bounded planning/execution**: query planner + validator (closed
  grammar, ≤8 steps, ≤10 tool calls, deadline, duplicate-call and
  backward-dependency rejection); executor with no_data-as-absence
  semantics.
- **Deterministic calculations**: Decimal engine (count, sum over
  distinct orders, line totals, average, min/max, percent change,
  distinct products); currency-mismatch refusal; zero-baseline
  refusal; method strings on every value.
- **Evidence-backed answers**: structured answer schema (9 machine
  schemas in `schema/`); epistemic fact levels; evidence_id refs
  re-fetched and verified through SOPHiE (failure ⇒ partial
  downgrade); source-kind citations labelled; conflicts report both
  values, select neither; static-export freshness on every answer.
- **Conversation**: SQLite session store partitioned by
  (enterprise, user); follow-up anaphora resolution via session
  context only; credential scrubbing at store boundary; retention
  200 turns; no existence oracle for foreign sessions.
- **Security**: env-only trusted context; corporate mode fail-closed
  (exit 5); pre-interpretation screening (credentials, instruction
  override EN/ES, code execution, cross-enterprise); audit trail
  without secrets.
- **CLI `eva`**: validate, capabilities, ask, chat, sessions,
  evaluate, status, report; human + `--json`; SOPHiE-style exit codes
  0–6; provider disclosure on every answer.
- **Evaluation framework**: 53 questions / 12 categories with ground
  truth recomputed independently from the raw corpus; metrics for
  correctness, abstention, evidence validity, unauthorized
  disclosure, tool-call efficiency, runtime. Result: 53/53 correct,
  9/9 appropriate abstentions, 0 unauthorized disclosures
  (deterministic provider; no LLM results exist to report).
- **Integrated GLINX demo** (`scripts/glinx_demo.py`): corpus →
  EDDiE discovery → SOPHiE fabric → 18 EvA questions (EN/ES,
  multi-tool, follow-up session, refusals, unsupported, clarify,
  no-data) with transcript preserved in `reports/GLINX_DEMO_V010.*`.
- **Tests**: 100 tests OK ×2 consecutive runs (adapter 19, model /
  interpretation 32, regex hygiene, calc, executor/plan/store/
  security, orchestrator live, CLI subprocess).

### Documented defects (not fixed here — upstream is read-only)

- SOPHiE-BUG-001: `traverse direction='both'` → ProgrammingError
  (repro in contract quirks). EvA works around with in+out, disclosed.

### Blockers

- EVA-B1: local inference endpoint requires a credential that may not
  be accessed under assignment constraints → live LLM demonstration
  not performed; replaceability proven via stub-server tests only.

### Explicitly not claimed

- No LLM reasoning demonstrated. No production readiness. Corporate
  pilot and production: NO-GO.
