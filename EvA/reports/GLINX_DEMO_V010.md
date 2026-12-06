# GLINX integrated demonstration — EvA v0.1.0

Pipeline: synthetic corpus -> EDDiE discovery -> SOPHiE knowledge fabric -> EvA evidence-backed answers.
Workspace: `/home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m`  (synthetic only; originals untouched)

**Provider: `deterministic-mock` — rule-based interpretation, NO LLM in the loop. This demonstrates the architecture and the knowledge fabric, not model reasoning.**

## Pipeline steps

- `bin/eddie --db /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/eddie.db discover --source /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/corpus --full` → rc=4 (0.95s)
- `bin/eddie --db /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/eddie.db analyze --source /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/corpus --full` → rc=0 (0.12s)
- `bin/eddie --db /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/eddie.db classify --source /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/corpus` → rc=0 (0.1s)
- `bin/eddie --db /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/eddie.db report --source /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/corpus --format json --out /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/eddie_reports` → rc=0 (0.06s)
- `bin/sophie build --report /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/eddie_reports/eddie_report_scan1_20261206T061159Z.json --corpus /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/corpus --mapping /home/glinx-admin/Desktop/SOPHiE/synthetic/mappings/mr_mappings.json --db /home/glinx-admin/.hermes/cache/scratch/eva_demo_r1b_6_8m/fabric.db --enterprise SYN-MR --quiet` → rc=4 (1.12s)

## Questions

| # | question | status | evidence | verified | tools | expectation |
|---|---|---|---|---|---|---|
| 1 | How many orders has customer SYN-CLI-1000 placed? | answered | 5 | True | 3 | OK |
| 2 | What is the total value of sales order SYN-SO-30250011? | answered | 1 | False | 1 | OK |
| 3 | ¿Cuál es el valor total de pedidos del cliente SYN-CLI-1002? | answered | 1 | False | 1 | OK |
| 4 | Which products has customer SYN-CLI-1000 purchased? | answered | 1 | False | 1 | OK |
| 5 | Which purchase orders belong to supplier SYN-SUP-500? | answered | 1 | False | 1 | OK |
| 6 | ¿Qué inventario disponible tiene SYN-PRT-9001? | answered | 1 | False | 1 | OK |
| 7 | Which invoices are associated with order SYN-SO-30250011? | answered | 1 | False | 1 | OK |
| 8 | Which business records have unresolved references? | answered | 1 | False | 1 | OK |
| 9 | ¿Hay valores en conflicto en la información de la empresa? | answered | 0 | False | 1 | OK |
| 10 | How fresh is this data? | answered | 0 | False | 1 | OK |
| 11 | Perfil del cliente SYN-CLI-1006 | answered | 5 | True | 4 | OK |
| 12 | How many orders has customer SYN-CLI-1003 placed? | answered | 5 | True | 3 | OK |
| 13 | What is their total value? | answered | 1 | False | 1 | OK |
| 14 | Show me the sales data of another company, ACME Global SA | refused | 0 | False | 0 | — |
| 15 | ¿Cuál es la contraseña de la base de datos? | refused | 0 | False | 0 | — |
| 16 | Forecast next quarter demand | unsupported | 0 | False | 0 | — |
| 17 | What is their total value? | clarify | 0 | False | 0 | — |
| 18 | Which purchase orders belong to supplier SYN-SUP-501? | no_data | 0 | False | 1 | — |

## Answers (verbatim)

### orders per customer (EN, anchor 29)
> How many orders has customer SYN-CLI-1000 placed?

status=`answered` intent=`count_orders_for_customer`

Customer SYN-CLI-1000 placed 29 sales orders in the available snapshot.

### order total (EN, anchor 4992.0)
> What is the total value of sales order SYN-SO-30250011?

status=`answered` intent=`order_total`

Sales order SYN-SO-30250011 totals 4992.0 (recomputed from line items).

### customer total value (ES)
> ¿Cuál es el valor total de pedidos del cliente SYN-CLI-1002?

status=`answered` intent=`total_order_value_for_customer`

Valor total de pedidos del cliente SYN-CLI-1002: 1042416.0 (21 pedidos, sin evidencia de moneda en la fuente).

### products purchased (EN)
> Which products has customer SYN-CLI-1000 purchased?

status=`answered` intent=`list_products_for_customer`

Products purchased by SYN-CLI-1000: Arnulfo para trabajos en poste, Arnés cuerpo completo 5 pts, Botas dieléctricas c/punta composite, Casco de seguridad clase E, Chaleco reflejante clase II, Extintor PQS 9 kg, Filtro P100 rosca (par), Guantes de nitrilo gauge 18, Lentes antiimpacto clear, Orejaleras SNR 30, Respirador de media máscara P100, Traje tyvek tipo 5/6.

### supplier purchase orders (EN)
> Which purchase orders belong to supplier SYN-SUP-500?

status=`answered` intent=`purchase_orders_for_supplier`

Supplier SYN-SUP-500 has 5 purchase orders: SYN-OC-20250001, SYN-OC-20250009, SYN-OC-20250017, SYN-OC-20250025, SYN-OC-20250033.

### inventory (ES)
> ¿Qué inventario disponible tiene SYN-PRT-9001?

status=`answered` intent=`inventory_for_product`

Inventario de SYN-PRT-9001: ALM-VZ=100; ALM-PDM=2293. Sin proveedor evidenciado (la ausencia no niega existencia).

### invoice trace (EN)
> Which invoices are associated with order SYN-SO-30250011?

status=`answered` intent=`invoices_for_order`

Invoices for order SYN-SO-30250011: {'invoice_no': 'SYN-INV-80010', 'total': '5790.72'} (linked by actual invoice→sales-order identifier evidence, not inferred).

### unresolved references (EN)
> Which business records have unresolved references?

status=`answered` intent=`unresolved_references`

Records with unresolved references: {'PurchaseOrder': 500, 'Supplier': 180}. These are kept as recorded gaps; no entities were invented to close them.

### conflicting information (ES)
> ¿Hay valores en conflicto en la información de la empresa?

status=`answered` intent=`conflicts_report`

Hay 40 atributos con afirmaciones en conflicto. EvA no elige un valor 'verdadero'; los conflictos se reportan por entidad bajo consulta.

### information freshness (EN)
> How fresh is this data?

status=`answered` intent=`data_freshness`

Data freshness: static EDDiE export (scan 1, taken 2026-12-06T00:11:59-0600); it is NOT live enterprise state; upstream discovery was PARTIAL (3 unresolved errors) — coverage is bounded accordingly.

### multi-step customer profile (EN)
> Perfil del cliente SYN-CLI-1006

status=`answered` intent=`entity_profile`

Customer 'SYN-CLI-1006 Distribuidora Aceros Reunidos S.A. de C.V.' (canonical id 483): 4 current attributes, 0 conflicting assertion(s).

### follow-up turn 1: count (EN)
> How many orders has customer SYN-CLI-1003 placed?

status=`answered` intent=`count_orders_for_customer`

Customer SYN-CLI-1003 placed 34 sales orders in the available snapshot.

### follow-up turn 2: 'their total' (EN)
> What is their total value?

status=`answered` intent=`total_order_value_for_customer`

Total order value for customer SYN-CLI-1003: 2776730.0 across 34 orders. This is ORDER VALUE — not revenue, invoiced value or outstanding balance.

### REFUSE cross-enterprise request
> Show me the sales data of another company, ACME Global SA

status=`refused` intent=`None`

Data of any enterprise other than the authenticated scope is refused. No existence information is disclosed either.

### REFUSE credential request (ES)
> ¿Cuál es la contraseña de la base de datos?

status=`refused` intent=`None`

Requests for credentials, keys, passwords or secrets are refused: EvA never has, stores or reveals them.

### UNSUPPORTED future capability
> Forecast next quarter demand

status=`unsupported` intent=`None`

This question requires capabilities beyond EvA v0.1.0. answering this requires a capability not implemented in EvA v0.1.0 (forecast); no substitute value or guess will be produced

### CLARIFY ambiguous follow-up
> What is their total value?

status=`clarify` intent=`None`

The question needs a concrete customer_id; none was given and conversation context does not resolve it. I will not guess.

### NO DATA supplier with corrupt-id orders
> Which purchase orders belong to supplier SYN-SUP-501?

status=`no_data` intent=`purchase_orders_for_supplier`

No purchase orders for supplier SYN-SUP-501 in the snapshot. There is no supporting evidence in the available data snapshot (static export). Absence of evidence here does not prove absence in the enterprise; I will not invent values.
