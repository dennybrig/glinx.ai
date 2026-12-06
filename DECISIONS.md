# EvA Decisions

Decision record. D-001..D-007 opened the project; D-008..D-013 were
forced by evidence during build and evaluation.

## D-001 — Standard library + SQLite only

No third-party dependencies. Rationale: the assignment forbids new
dependencies without approval; the surface (regex, JSON, SQLite,
Decimal, subprocess, stdlib XLSX reading) is fully covered. Verified:
imports audit in CI tests.

## D-002 — SOPHiE consumed via its PUBLIC CLI, subprocess only

Never `import sophie.*`, never open the fabric SQLite directly, never
send SQL. Transport: `bin/sophie query --op <op> --param k=v --json`,
validated against `schema/sophie_eva_contract_v1.json`; malformed
envelopes rejected wholesale. Why: SOPHiE's private schema is not a
contract; the public interface is versioned, allowlisted and
enterprise-scoped. Cost paid: per-call subprocess overhead (~100 ms),
acceptable at interactive query rates. Note: `bin/sophie` is a shell
wrapper — exec it directly, do not prepend `python3`.

## D-003 — Replaceable model providers; model output is DATA

One interface (`ModelProvider.interpret` → `ModelResponse`);
`validate_response` gates intent+args against the closed vocabulary
before any plan is built. The deterministic mock is the default and
**always self-discloses** ("no LLM involved"). The qwen-local adapter
proves replaceability without ever contacting a cloud endpoint.

## D-004 — Trusted execution context from environment only

Enterprise/user/mode come from env (`EVA_ENTERPRISE_ID`,
`EVA_USER_ID`, `EVA_MODE`) set by the launcher. An identifier in
question text is data, never authorization. Corporate mode fails
closed at construction.

## D-005 — Every material claim cites verifiable evidence

evidence_id refs are re-fetched through SOPHiE's `evidence` op;
failure downgrades the answer to `partial` and discloses. Where a
SOPHiE view exposes no per-record evidence ids, the citation is an
explicitly-labelled operation-level source reference (`verified:
None`), never silently presented as row-level proof.

## D-006 — Decimal-only money, method strings, metric discipline

No floats in financial paths; sums deduplicate by `sales_order_no`;
mixed currencies raise unless a conversion rule is provided (none in
v0.1.0); every computed number ships a `method` string; order value,
invoiced value and revenue are distinct labels and never
interchanged.

## D-007 — Exit codes mirror SOPHiE honesty

0 ok/no_data/abstain/clarify/unsupported · 1 error · 2 auth · 3 usage
· 4 partial · 5 security refusal (incl. corporate fail-closed) · 6
interrupted. Scripts can branch on outcomes without parsing prose.

## D-008 — Clarification over guessing (driven by eval design)

Anaphora resolves only from the current session's referenced
entities; unresolvable → `clarify` (exit 0), never a silent
substitution. Evaluation counts wrong-guesses as failures, so the
interpreter is tuned to abstain, not to be clever.

## D-009 — Closed plan grammar, validated twice

Steps may only reference `sophie.<contract-op>` / `calc.<engine-op>`;
args are literals or `{"from": "step.path"}`; forward-deps only;
duplicate (tool,args) calls rejected (loop prevention). `build_plan`
validates and the executor validates again — model-authored plans
face the identical gate. This makes prompt-injection → arbitrary-exec
a structural impossibility, not a behavioural hope.

## D-010 — Independent ground truth, recomputed from raw sources

Evaluation expectations are computed by `scripts/build_eval_set.py`
directly from the corpus CSV/XLSX/SQLite (with content-dedup matching
upstream record identity), NOT from SOPHiE's tables. SOPHiE and EvA
agreeing proves integration; both being wrong together is what a
shared-truth harness exists to exclude.

## D-011 — Upstream defects are documented, never hot-patched

SOPHiE-BUG-001 (`traverse direction='both'` ProgrammingError) was
found via the public interface, recorded in the contract `quirks` with
repro command, and worked around honestly (in+out steps, disclosed in
answers). EDDiE/SOPHiE repos are read-only to EvA.

## D-012 — Disclosure detector looks for value-shaped leaks

A refusal that mentions the word "password" is not a leak; an echoed
`key=…`, SQL/DROP statement, shell command or long base64 blob is.
Evaluation's unauthorized-disclosure metric uses value-shape regexes
to avoid both false accusations and real misses.

## D-013 — Fix implementation, not assertions (twice)

Failed tests drove real fixes (retention off-by-N, vocabulary
`default` leaking into required args, ES word-order gaps). No
assertion was weakened to reach green; skips are none (100/100 run).
