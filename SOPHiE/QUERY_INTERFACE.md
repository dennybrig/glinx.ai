# SOPHiE query interface (v0.1.0)

Machine-readable spec: `schema/sophie_tool_spec_v1.json` (this is the
contract EvA will consume). Library: `sophie/query/api.py`
(`QueryAPI(store, enterprise_id)`). CLI: `sophie query|entities|evidence|
resolve|status`.

## Guarantees

- Deterministic: same generation + same params ⇒ byte-identical JSON.
- Allowlisted + parameterized: only the operations below; NO arbitrary
  SQL, ever. Parameters are validated and bounds-clipped (`limit`).
- Enterprise-scoped: every read filters by tenant; foreign identifiers
  return `no_data` with no hint that they exist elsewhere.
- Honest envelope: `status ∈ ok | no_data | partial | error`, with
  `provenance` (generation, snapshot id/kind, discovery status) and
  `limitations` (static export, partial discovery…) on every response.

## Distinctions returned in data

verified facts vs candidate relationships vs missing (`no_data`) vs
conflicting (both values + conflict record) vs stale (superseded kept,
flagged) vs unauthorized (never silently dropped: policy refusal is an
explicit outcome).

## Operations

| op | purpose |
|---|---|
| `capabilities` | self-description incl. exit-code semantics |
| `list_entities` | by type, bounded, cursor-stable |
| `get_entity` | canonical entity + current attributes/facts (tenant-checked) |
| `resolve_source_identifier` | source system id → canonical entity / candidate / none |
| `traverse` | bounded-depth relationship walk (verified-only by default; `include_candidates` explicit) |
| `evidence` | provenance chain for a fact/relationship id |
| `freshness` / `coverage` | snapshot age, scan status, coverage accounting |
| `view_customer_orders` | customer → orders → lines/products/invoices |
| `view_product_inventory` | product → inventory records (+suppliers where evidenced) |
| `view_supplier_orders` | supplier → purchase orders |
| `view_order_invoice_trace` | order → invoices via identifier evidence only |
| `view_order_total` | Decimal recomputation from line amounts + header match flag |
| `view_unresolved_references` | recorded gaps + conflicts (the honest-holes view) |

## Exit codes (CLI)

0 ok/no_data · 1 error · 3 usage · 4 partial · 5 security refusal ·
6 interrupted. `--json`/`--quiet` accepted in any position.

## Examples

```sh
./bin/sophie query --db fabric.db --op view_order_total \
    --param sales_order_no=SYN-SO-30250008 --json
./bin/sophie query --db fabric.db --op traverse --param entity_id=477 \
    --param depth=2 --json
./bin/sophie evidence --db fabric.db --id 12 --json
```
