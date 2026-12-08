# EvA v0.1.0 — Enterprise virtual Analyst

**Talk to your company.** Powered by GLINX.

EvA is the customer-facing intelligence engine of the GLINX platform:
it interprets natural-language business questions (English/Spanish),
investigates the enterprise knowledge fabric built by SOPHiE through
SOPHiE's **public interfaces only**, performs deterministic
calculations, and returns **evidence-backed answers with explicit
limitations** — including honest abstention.

EDDiE discovers. SOPHiE connects. EvA understands.
The LLM is replaceable. The knowledge fabric is the durable asset.

## What this release is — and is not

EvA v0.1.0 is a working, tested, deterministic end-to-end vertical
slice. The demonstrable reasoning provider is a **deterministic rule
interpreter**, always self-disclosed as such. A replaceable
LLM-provider interface exists and an OpenAI-compatible **local**
adapter (`qwen-local`) is implemented and tested against a local stub
server; live LLM integration is blocked by EVA-B1 (endpoint credential
policy). **No cloud LLMs. Nothing demonstrated here is LLM reasoning.**

## Quick start

Requirements: Python 3.11+ (stdlib only), SOPHiE at
`/home/glinx-admin/Desktop/SOPHiE`, a synthetic fabric.

```sh
export EVA_SOPHIE_DB=/path/to/fabric.db          # SOPHiE knowledge fabric
./bin/eva validate                               # wiring self-check
./bin/eva ask "How many orders has customer SYN-CLI-1000 placed?"
./bin/eva --json ask "¿Cuál es el valor total de pedidos del cliente SYN-CLI-1002?"
./bin/eva chat                                   # interactive session
./bin/eva evaluate                               # 53-question evaluation
```

Every answer states its provider, the data snapshot (static EDDiE
export — **never** live enterprise state), freshness, coverage
limitations, evidence references and their verification status.

## Commands

| command | purpose |
|---|---|
| `validate` | adapter + fabric + provider wiring self-check |
| `capabilities` | what EvA can answer (from the intent vocabulary) |
| `ask <question>` | one question (`--json` is a global flag: `eva --json ask …`) |
| `chat` | interactive multi-turn session (follow-ups resolve by context) |
| `sessions` | list own sessions (enterprise+user partitioned) |
| `evaluate` | run the evaluation set; `--question-set`, `--out` |
| `status` | enterprise scope, provider, snapshot, freshness |
| `report` | machine-readable status bundle |

Exit codes: `0` ok/no_data/abstain/clarify/unsupported · `1` error ·
`2` auth · `3` usage · `4` partial · `5` security refusal / corporate
mode fail-closed · `6` interrupted.

## Layout

```
bin/eva                 CLI entry
eva/model/              provider interface, deterministic mock, qwen-local
eva/interpretation/     ES/EN rule interpreter (closed intent vocabulary)
eva/planner/            bounded query planner (validated before execution)
eva/tools/              SOPHiE adapter (subprocess CLI transport) + executor
eva/calc/               Decimal business calculation engine
eva/evidence/           evidence sampling + re-fetch verification
eva/knowledge/          structured answer assembly
eva/conversation/       SQLite session store (partitioned, scrubbed)
eva/security/           trusted context + question screening + auditor
eva/evaluation/         evaluation framework
schema/                 9 versioned machine-readable contracts
synthetic/              question set + live SOPHiE fixtures
scripts/                ground-truth builder, integrated GLINX demo
tests/                  100 tests (unit + live integration)
reports/                demo transcripts, acceptance report
```

## Documentation map

- `ARCHITECTURE.md` — pipeline and module responsibilities
- `SECURITY.md` — controls, screening, fail-closed behaviour
- `MODEL_INTERFACE.md` / `TOOL_INTERFACE.md` — replaceable model + SOPHiE contract
- `EVALUATION.md` — methodology, results (deterministic only; LLM not demonstrated)
- `GLINX_ARCHITECTURE.md` — three-engine picture
- `CAPABILITIES.md`, `ROADMAP.md`, `DECISIONS.md`, `AGENT_GUIDE.md`, `CHANGELOG.md`
- `reports/EvA_v0.1.0_ACCEPTANCE.md` — requirement-by-requirement results

## Advanced multi-step reasoning (CD3-007)

EvA executes typed analytical plans with three bounded control
constructs, all statically validated before anything runs
(`eva/planner/plan.py`), and all disclosed in the answer:

- **Conditional execution** (`when: {from, op, value}`): a closed
  predicate set (`eq ne gt gte lt lte empty non_empty status`) over an
  upstream result. Anything unevaluable conservatively SKIPS the step
  with the reason disclosed — a guess never executes work.
- **Bounded iteration** (`foreach: {from, max_items}`): fans out only
  `sophie.*` calls, hard-capped at 10 items and further capped by the
  plan's remaining tool-call budget; duplicate parameter sets execute
  once; items missing the referenced field are counted, never silent.
  Collected results are aggregated once by a `calc.*` step.
- **Optional steps**: an optional step that returns no_data or fails
  never poisons the plan; the answer is marked partial with the
  missing part disclosed.

Batch transport coalescing (CD-002) composes safely with both:
conditional and iterative steps NEVER join a batch, so a batch can
never execute an unevaluated condition or carry an unresolved
`{'item': …}` template to the transport layer.

Four composite intents use them (intent vocabulary v1.1, 22 intents):
`top_customers_by_value`, `top_customers_with_products` (rank then
expand, ≤ n calls), `metric_period_comparison` (requires TWO explicit
periods — a baseline is never invented), and
`complaint_inventory_research` (documentary complaint evidence →
part ids → inventory, ONLY when the documents themselves name parts
by source identifier; the linkage is regex identity, never inferred).

Verified at this checkpoint: 31-test suite (`tests/test_reasoning_advanced.py`);
top-3 customer ranking and Jan/Feb sales and invoiced period figures
re-derived independently from the raw CSV corpus (exact match);
live EN and ES answers on the synthetic fabric; evaluation 61/61 with
the new rules installed.

## Status

Synthetic development: functional and evaluated (61/61 questions,
189 EvA tests OK; SOPHiE 211, EDDiE 312 sk=18). Corporate-data pilot
and production deployment: **NO-GO** (OS-enforced isolation
unverified; independent human acceptance pending). See the acceptance
report for all four release decisions.
