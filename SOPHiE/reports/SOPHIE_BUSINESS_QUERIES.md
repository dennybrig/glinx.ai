# SOPHiE business queries vs independent ground truth (SOP-014)

Every expectation below is computed directly from the raw synthetic CSV/SQLite sources — never from SOPHiE's own tables.

## PASS — Q1 customer SYN-CLI-1000 orders and products
- method: PLACED edges (verified) + CONTAINS_LINE per order
- ground truth: 29 orders counted directly in ordenes_venta_2025.csv
- answer: `{"count": 29, "order_ids_sample": ["SYN-SO-30250008", "SYN-SO-30250011", "SYN-SO-30250019", "SYN-SO-30250022", "SYN-SO-30250023"]}`

## PASS — Q2 sales order totals recomputed (Decimal)
- method: Decimal sum over line amount_total facts
- ground truth: same sum computed directly from CSV importe_total rows
- answer: `{"SYN-SO-30250008": {"fabric": "306800.0", "independent": "306800.0"}, "SYN-SO-30250011": {"fabric": "4992.0", "independent": "4992.0"}, "SYN-SO-30250019": {"fabric": "96330.0", "independent": "96330.0"}, "SYN-SO-30250022": {"fabric": "14208.0", "independent": "14208.0"}, "SYN-SO-30250023": {"fabric": "71050.0", "independent": "71050.0"}}`

## PASS — Q3 sales order -> invoice trace (identifier evidence)
- method: INVOICE_FOR_ORDER edges built only from invoice.sales_order_no
- ground truth: invoice CSV join computed independently
- answer: `{"orders_with_invoice": 130, "gt_orders_with_invoice": 130}`

## PASS — Q4 supplier 500 purchase orders (erp_core) + CSV gap honesty
- method: PO_PLACED_WITH verified edges; CSV supplier ids corrupt by design -> recorded as reference gaps, never fuzz-joined
- ground truth: COUNT(*) erp purchase_orders supplier_id=500 = 5; 0 of 180 CSV PO ids match the 8-master set
- answer: `{"erp_orders": 5, "csv_supplier_distinct_bad_ids": 61, "csv_po_rows": 180}`

## PASS — Q5 unresolved references (honest gaps)
- method: reference_gap events recorded at connect time
- ground truth: distinct corrupt supplier ids + orphan movement refs counted from raw CSVs
- answer: `{"fabric_gap_rows": 680, "independent_orphan_supplier_ids": 61, "independent_orphan_movement_refs": 499}`

All queries reconcile with independent ground truth.
