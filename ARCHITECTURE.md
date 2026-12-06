# EvA Architecture

EvA turns a natural-language business question into a bounded,
validated investigation over the SOPHiE knowledge fabric and returns a
structured, evidence-backed answer.

```
question (ES/EN)
   │
   ▼
[1] Security screening          eva/security/context.py
    trusted context from ENV only (enterprise never from text/model);
    credential / override / code-exec / cross-enterprise → REFUSED
    (exit 5) before any tool is invoked.
   │
   ▼
[2] Model interpretation        eva/model/{base,mock,qwen_local}.py
    ModelRequest → ModelResponse (schema/model_interface_v1.json).
    The response is DATA: intent must be in the closed vocabulary
    (schema/eva_intents_v1.json) with typed args, else rejected.
    Providers: deterministic-mock (active) · qwen-local (adapter,
    stub-tested; live blocked: EVA-B1).
   │
   ▼
[3] Query planning              eva/planner/plan.py
    intent → plan (schema/query_plan_v1.json): steps use ONLY
    sophie.<contract-op> or calc.<engine-op>; args are literals or
    {"from": "<step.path>"}; forward deps only; duplicate tool calls
    rejected; hard caps: ≤8 steps, ≤10 tool calls, 60s deadline,
    ≤200 result items. validate_plan() runs again in the executor —
    a model-authored plan passes the same gate.
   │
   ▼
[4] Execution                   eva/tools/executor.py + sophie_adapter.py
    calc.* in-process (Decimal); sophie.* via subprocess
    `bin/sophie query --op … --json` (never import sophie, never open
    its SQLite, never send SQL; schema/sophie_eva_contract_v1.json).
    Envelopes validated structurally; malformed responses rejected
    wholesale. no_data propagates as ABSENCE (never zero). Timeouts,
    size caps, tool-call budget enforced.
   │
   ▼
[5] Answer assembly             eva/knowledge/answer.py
    direct answer + facts (epistemic level) + entities + calculations
    + evidence refs + snapshot/generation/freshness + conflicts +
    missing + limitations + provider disclosure + audit.
   │
   ▼
[6] Evidence verification       eva/evidence/verify.py
    every evidence_id ref re-fetched through SOPHiE; unverifiable
    citation downgrades the answer to partial (disclosed).
   │
   ▼
[7] Session state               eva/conversation/store.py
    turns stored per (enterprise, user); credential-shaped strings
    scrubbed at the store boundary; retention 200 turns; follow-up
    anaphora resolved ONLY from this session's referenced entities.
```

## Key properties

- **Model-independent.** Replacing the provider means implementing
  `ModelProvider.interpret` returning vocabulary-conformant data.
  Nothing else changes; the knowledge fabric is untouched.
- **Fail-closed.** Corporate mode raises at context construction
  (exit 5). Unknown intents, malformed envelopes, unverified evidence:
  each stops or downgrades — never silently proceeds.
- **Epistemic honesty.** Answers distinguish verified_fact /
  reported_assertion / candidate / calculation; conflicts list BOTH
  values and assert neither; static-export freshness is on every
  answer; "I do not have sufficient verified information" is a first-
  class outcome (abstain, exit 0).
- **Metric discipline.** Decimal end-to-end; sums deduplicate by
  order id; mixed currencies refused without a conversion rule;
  "order value" is never labelled "revenue".

## Known interface limitations (documented, not hidden)

- SOPHiE views other than customer-orders/invoice-trace do not expose
  per-record evidence ids → operation-level source citations
  (`verified: None`, explicitly labelled in answer limitations).
- SOPHiE-BUG-001: `traverse direction='both'` fails upstream
  (ProgrammingError); EvA plans `in`+`out` and discloses it.
- Conflict detail beyond counts requires entity_profile (SOPHiE view
  limitation); EvA never selects a "true" value.
