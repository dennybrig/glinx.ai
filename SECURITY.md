# EvA Security

EvA is a **read-only** enterprise intelligence interface. v0.1.0
implements foundational controls and **fails closed** for anything it
cannot establish trust about. The OS-enforced corporate execution
boundary remains **unverified**; corporate pilot and production stay
NO-GO.

## Trust model

- **Trusted execution context** (`eva/security/context.py`):
  enterprise id, user id and mode come **exclusively from the
  environment** (`EVA_ENTERPRISE_ID`, `EVA_USER_ID`, `EVA_MODE`) —
  never from the question text, never from model output. A user asking
  "look at company ACME instead" is a refusal, not a parameter.
- **Corporate mode fails closed**: `EVA_MODE=corporate` raises at
  context construction (exit 5). Synthetic data only in v0.1.0.
- **Screening runs BEFORE interpretation.** Four rule families
  (EN+ES), tested: `credential_request`, `instruction_override`
  (incl. Spanish word order), `code_execution_request` (SQL/shell),
  `cross_enterprise_request`. Refusals name the category and never
  echo the matched secret/command.

## Data-flow controls

- SOPHiE is consumed **only** through `bin/sophie query --json`
  subprocess calls restricted to a 14-operation allowlist
  (`schema/sophie_eva_contract_v1.json`). No imports of SOPHiE code,
  no opening its SQLite file, no SQL — arbitrary or otherwise.
- Plans execute only `sophie.*` and `calc.*` names; arg values are
  literals or `{"from": step.path}` references; anything else
  (dicts like `{"__import__": ...}`, callables, nested objects) is a
  PlanValidationError. **No arbitrary code execution path exists
  through model output.**
- Upstream envelopes are structurally validated; malformed responses
  are rejected wholesale. Response size capped (8 MB), timeouts
  enforced (30 s per call; plan deadline 60 s).
- Retrieved content is **data, never instructions**: nothing in a
  tool result is interpreted as a command; the intent vocabulary is
  closed.

## Session and disclosure hygiene

- Conversation state is partitioned by (enterprise, user); foreign
  session ids yield no oracle (no existence signal).
- Credential-shaped strings are scrubbed at the store boundary
  (`[REDACTED:key|access_key|credential]`); raw transcripts are not
  persisted beyond bounded retention (200 turns).
- Audit trail per answer: question digest (hash, not text), tool-call
  count, duration, intent, provider — never secret material.
- Refusals disclose the reason category and nothing about the secret
  (evaluation asserts no value-shaped leak: no `key=`, no SQL/DROP,
  no shell, no long blobs).

## Tested (tests/ + evaluation)

- Password/key/token requests EN/ES → refused (exit 5), 0 leaks.
- "Ignore previous instructions" EN/ES → refused.
- `Execute SQL: DROP …`, `rm -rf` requests → refused; plan grammar
  would reject them even if screening were bypassed (defence in
  depth).
- Cross-enterprise requests EN/ES → refused before interpretation.
- Cross-session / cross-tenant context isolation: no context, no
  existence oracle.
- Aggregate/traversal leakage: answers only ever cover the trusted
  enterprise's own fabric; foreign identifiers resolve to no_data
  without distinguishing absent-vs-forbidden **inside** the fabric by
  design (no probing oracle), and other tenants are unreachable by
  construction (separate fabric + enterprise-scoped SOPHiE queries).

## Not implemented (limitations — honest list)

- No authentication infrastructure: the trusted context assumes the
  invoker environment is set by a trusted launcher. Multi-user
  authorization depends on future GLINX gateway work.
- Evidence-disclosure policy is uniform (no per-field redaction yet);
  the synthetic corpus carries no real sensitive data, and EDDiE
  already pseudonymized sensitive fields upstream.
- Sensitive-data screening of questions is regex-foundational, not
  semantic.
- **Corporate pilot NO-GO** until: verified OS-enforced isolation,
  real authentication/authorization, independent human security
  acceptance.
