# EvA Tool Interface

Contract: `schema/sophie_eva_contract_v1.json` (authoritative).
Adapter: `eva/tools/sophie_adapter.py`. Executor:
`eva/tools/executor.py`. Schemas: `tool_invocation_v1.json`,
`tool_result_v1.json`, `evidence_reference_v1.json`.

## Transport

Subprocess only:

```
< SOPHiE root >/bin/sophie query --op <op> --param k=v [--param …]
    --db <fabric> --enterprise <id> --json
```

- `bin/sophie` is a POSIX shell wrapper — exec directly (no
  `python3` prefix).
- stdout must parse as the envelope `{ok, operation, status, data,
  limitations, provenance}`; structural validation rejects malformed
  responses wholesale (ContractViolation).
- exit code mapping: 0 ok/no_data · 4 partial (data kept, disclosed)
  · 5 upstream security → SecurityRefusal · anything else →
  TransportError.
- limits: 30 s per call, 8 MB response, parameters fail-fast bounded
  before invocation.

## Allowed operations (22)

capabilities, list_entities, get_entity, resolve_source_identifier,
traverse, evidence, freshness, coverage, view_unresolved_references,
view_customer_orders, view_order_total, view_order_invoice_trace,
view_supplier_orders, view_product_inventory, — since CD-002 —
search_documents, view_document, view_candidates, — since CD-003 —
metric_describe, metric_query, metric_compare, metric_snapshot,
view_conflicts.

`view_conflicts` (CD3-004) returns every key whose sources disagreed,
with all competing claims, their systems and evidence rows, whether a
configured enterprise rule decided the winner (`resolved: true`) or the
conflict is open, and the machine-readable rationale. EvA renders these
as "System A reports X. System B reports Y. A is preferred under the
configured source-authority rule, but both assertions remain preserved."

The authoritative list is `sophie.cli.ALLOWED_OPS` mirrored by
`schema/sophie_eva_contract_v1.json`; the two are kept in lockstep by
`tests/test_contract_drift.py` (EvA side) and
`SOPHiE/tests/test_contract_sync.py` (SOPHiE side). A count in prose is
never authoritative.

Anything else — including `arbitrary_sql` (SOPHiE reports `false`),
shell, file access — is rejected before invocation
(ToolNotAllowed). Plans may only name `sophie.<op>` from this list or
`calc.<op>` from the calculation engine.

### Citation kinds (CD-002)

Answers carry two distinct, disclosed citation kinds:

- `evidence_id` — record-level rows in SOPHiE's evidence ledger
  (transactional provenance). Re-fetched and verified by
  `verify_answer_evidence`; a failed re-fetch downgrades the answer.
- `passage_locator` — `doc:<id>:passage:<id>` + `text_sha256`
  references into the document layer (documentary assertions).
  Verified structurally (the retrieval envelope that produced them),
  not by evidence-ledger re-fetch; content-hash equality is the
  integrity check. Documentary claims are levelled
  `documentary_assertion` and are never merged into transactional
  figures.

## Documented quirks (contract `quirks` section)

- `view_product_inventory.part_no` resolves **source identifiers**
  via confirmed alias (`SYN-PRT-9001`); display names fail no_data.
- `resolve_source_identifier` for customers:
  `source_system='ERP-CSV'`, `id_type='Customer:ERP'`.
- PLACED edges point INTO the customer → `direction='in'`.
- envelope `limitations` is top-level, not inside `data`.
- **SOPHiE-BUG-001**: FIXED in canonical SOPHiE (continuous-development
  cycle 001): `traverse direction='both'` now binds both entity
  placeholders; EvA plans a single `both` traversal. Against a v0.1.0
  release build the defect still exists (original repro retained in
  the contract).
- Views expose **row-level `evidence_ids`** (fact provenance +
  supporting relationship evidence; CD-02). EvA harvests them into
  re-verified `evidence_id` citations. Where a row has no evidence ids,
  operation-level source citations still carry `verified: None` with
  the disclosed interface limitation.

## calc.* engine (in-process, Decimal)

`count`, `distinct_products`, `sum_order_totals` (distinct by
sales_order_no; mixed-currency refusal; no-currency limitation
disclosed), `order_value_from_lines`, `average`, `min_max`,
`percent_change` (zero-baseline refusal). Every value ships a
`method` string. No floats, no LLM arithmetic.

## Execution guarantees

- validate_plan() runs at build time AND in the executor.
- ≤8 steps, ≤10 tool calls, 60 s plan deadline, ≤200 result items.
- duplicate (tool, args) calls rejected (loop prevention).
- args: literals or `{"from": "<step>.<path>"}` only.
- no_data propagates: dependent steps skip, absence never becomes
  zero, and the answer says so.

## Batched transport (CD-002 §10)

`sophie batch --calls '[{"op":...,"args":{...}},...]'` runs 1..20
allowlisted ops in ONE process; every call passes the identical
allowlist and produces an independent child envelope (a bad call is
an error child at its index, never a side door; partial batch → exit
4). `SophieAdapter.call_batch()` validates every op/param before
dispatch and every child envelope after receipt, exactly like `call()`.

Declared in the contract as `transport.batch` (contract v1.1).
The executor coalesces consecutive independent sophie steps with
literal args into one batch; the evidence verifier batches its
re-fetches. Accounting is unchanged (each op counts as a tool call;
audit and budgets honest). Any batch transport failure falls back to
per-op calls, disclosed as a limitation. Measured on this host
(synthetic fabric): 2-op plan 88.9→48.7 ms median; full 10-citation
answer 577→174 ms median (11 subprocesses → 2); 4-op batch 56 ms.

## Contract drift detection (CD3-001)

The 17-operation allowlist, per-op params/data shapes, batch cap and
exit-code mapping are machine-checked on BOTH engines:
`SOPHiE/tests/test_contract_sync.py` (engine side: ALLOWED_OPS ==
contract, signatures vs declared params, batch cap, exit codes) and
`EvA/tests/test_contract_drift.py` (consumer side: source scan for
`sophie.<op>` strays, engine-vs-contract set equality via source text
— no sophie.* import, validator/contract consistency). Adding,
renaming or re-typing an operation on one engine without a matching
contract update fails a test on both sides. Proven live by fault
injection (ghost_op in contract / phantom_op in engine allowlist →
both suites fail with exact set diffs; restore → green).
