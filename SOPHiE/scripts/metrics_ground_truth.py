#!/usr/bin/env python3
"""CD3-006 acceptance tool: governed-metric ground truth.

Recomputes every governed metric value INDEPENDENTLY from the raw
synthetic corpus (its own dedup/selection logic) and compares against
the SOPHiE metric engine over the CLI. Usage:

    python3 scripts/metrics_ground_truth.py <fabric.db>

Exit 0 = engine agrees with raw-corpus ground truth on every check.
Findings this tool produced during CD3-006 (all fixed in
sophie/metrics/engine.py, regression-tested in tests/test_metrics.py):
  * period filters compared raw JSON (with quotes) against bare params
  * date-bound parameters bound out of order (silent zero-row filter)
  * INVOICE_FOR_ORDER coverage used the wrong relationship endpoint
  * group_by join was unanchored (Cartesian fan-out: sum-of-groups was
    260x the grand total)
Ground-truth semantics follow SOPHiE's DOCUMENTED selection rules:
business-line identity for restated order lines; first-seen winner in
dataset order (ERP precedes Inventario CSV) for inventory updates.
The recency-of-selection governance gap is CD3-004/005 scope.
"""
#!/usr/bin/env python3

import csv
import json
import subprocess
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

CORPUS = Path("SOPHiE/synthetic/corpus")
DB = Path(sys.argv[1]).expanduser().resolve()
ENT = "SYN-MR"
BIN = "./SOPHiE/bin/sophie"


def q_op(op, **params):
    argv = [BIN, "query", "--json", "--quiet", "--db", str(DB),
            "--enterprise", ENT, "--op", op]
    for k, v in params.items():
        if v is not None:
            argv += ["--param", f"{k}={json.dumps(v)}"]
    out = subprocess.run(argv, capture_output=True, text=True)
    return json.loads(out.stdout)


def dedup_rows(path):
    seen, rows = set(), []
    with path.open(newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            k = tuple(sorted(r.items()))
            if k in seen:
                continue
            seen.add(k)
            rows.append(r)
    return rows


# ---- ground truth from raw ------------------------------------------------
orders = {}
amount_conflicts = 0
for f in [CORPUS / "Ventas/ordenes_venta_2025.csv",
          CORPUS / "Ventas/obsoletos/"
                   "ordenes_venta_2025_copia_final_FINAL.csv"]:
    if not f.exists():
        continue
    for r in dedup_rows(f):
        so = r["sales_order_no"].strip()
        amt = Decimal(r["importe_total"])
        line = (so, r["part_no"].strip())
        # Business-row identity is (order, part): the corpus ships an
        # 'obsoletos' copy whose rows differ in non-amount columns; they
        # restate the SAME line amount. SOPHiE collapses identical amount
        # facts; GT must count the line amount ONCE, never sum versions.
        prev = orders.get(so)
        if prev is not None and line in prev["lines"]:
            if prev["lines"][line] != amt:
                amount_conflicts += 1
            continue
        o = orders.setdefault(so, {"total": Decimal("0"),
                                   "date": r["fecha_orden"].strip(),
                                   "cust": r["cliente_id"].strip(),
                                   "lines": {}})
        o["total"] += amt
        o["lines"][line] = amt

gt_count = len(orders)
gt_value = sum((o["total"] for o in orders.values()), Decimal("0"))
gt_jan = sum((o["total"] for o in orders.values()
              if o["date"] and "2025-01-01" <= o["date"] <= "2025-01-31"),
             Decimal("0"))
gt_feb = sum((o["total"] for o in orders.values()
              if o["date"] and "2025-02-01" <= o["date"] <= "2025-02-28"),
             Decimal("0"))
gt_cnt_jan = sum(1 for o in orders.values()
                 if o["date"] and o["date"] <= "2025-01-31")

inv_total = Decimal("0")
inv_by_so = set()
with (CORPUS / "Ventas/facturas_cliente_cfdi.csv").open(
        newline="", encoding="utf-8") as fh:
    inv_rows = dedup_rows(CORPUS / "Ventas/facturas_cliente_cfdi.csv")
gt_invoiced = sum((Decimal(r["total"]) for r in inv_rows), Decimal("0"))
invoiced_sos = {r["sales_order_no"].strip() for r in inv_rows}
gt_cov_total = len(orders)
gt_cov_linked = len({so for so in orders if so in invoiced_sos})

qty = defaultdict(Decimal)
_seen_inv: dict[tuple, tuple] = {}
inv_conflicts = 0
# Dataset order at build: ERP first, then the CSV — SOPHiE's documented
# first-seen winner therefore prefers ERP rows for shared (wh,part) keys,
# and the CSV versions persist as status='conflicted'. GT mirrors the
# documented rule; the recency-of-selection gap feeds CD3-004/005.
import sqlite3 as _sq
_erp = _sq.connect(f"file:{CORPUS / 'ERP/erp_core.sqlite'}?mode=ro",
                   uri=True)
for wh, pno, q in _erp.execute(
        "SELECT warehouse_id, part_no, qty FROM inventory"):
    key = (wh, pno)
    if key in _seen_inv:
        continue
    _seen_inv[key] = ("", Decimal(q))
for r in dedup_rows(CORPUS / "Inventario/inventario_actual.csv"):
    key = (r["warehouse_id"].strip(), r["part_no"].strip())
    q = Decimal(r["cantidad_disponible"])
    d = r["ultimo_movimiento_fecha"].strip()
    if key in _seen_inv:
        if _seen_inv[key][1] != q:
            inv_conflicts += 1
        continue
    _seen_inv[key] = (d, q)
for (wh, part), (d, q) in _seen_inv.items():
    qty[part] += q
gt_qty = sum(qty.values(), Decimal("0"))
print(f"NOTE inventory: {inv_conflicts} CSV updates conflict with the "
      f"first-seen winner; GT follows SOPHiE's documented first-seen "
      f"rule (ERP dataset precedes CSV), not latest-date")

# product costs for valuation
cost = {}
import sqlite3
erp = sqlite3.connect(f"file:{CORPUS / 'ERP/erp_core.sqlite'}?mode=ro",
                      uri=True)
for pno, uc in erp.execute("SELECT part_no, unit_cost FROM products"):
    cost[pno] = Decimal(str(uc))
gt_valuation = sum((qty.get(p, Decimal("0")) * c for p, c in cost.items()
                    if p in qty), Decimal("0"))
gt_val_products = sum(1 for p in cost if p in qty)

# POs
pos = {}
for r in dedup_rows(CORPUS / "Compras/ordenes_compra_2025.csv"):
    pos[r["orden_compra_no"].strip()] = Decimal(r["importe_total"])
gt_po_value = sum(pos.values(), Decimal("0"))
gt_avg = (gt_value / Decimal(gt_count)).quantize(Decimal("0.01"))

# ---- engine ----------------------------------------------------------------
fails = 0


def check(label, gt, env_get, env):
    global fails
    got = env_get(env)
    ok = str(gt) == str(got)
    print(f"{'OK ' if ok else 'FAIL'} {label}: GT={gt} engine={got}"
          + ("" if ok else f"   [{env.get('status')}]"))
    if not ok:
        fails += 1


D = lambda e: e["data"]
d = lambda e: Decimal(D(e).get("total", "0"))

e = q_op("metric_query", metric="order_count")
check("order_count", gt_count, lambda e: D(e)["count"], e)
e = q_op("metric_query", metric="sales_order_value")
check("sales_order_value", gt_value, d, e)
e = q_op("metric_query", metric="sales_order_value",
         date_from="2025-01-01", date_to="2025-01-31")
check("sales_order_value Jan", gt_jan, d, e)
e = q_op("metric_query", metric="order_count",
         date_from="2025-01-01", date_to="2025-01-31")
check("order_count Jan", gt_cnt_jan, lambda e: D(e)["count"], e)
e = q_op("metric_query", metric="invoiced_value")
check("invoiced_value", gt_invoiced, d, e)
e = q_op("metric_query", metric="purchase_order_value")
check("purchase_order_value", gt_po_value, d, e)
e = q_op("metric_query", metric="inventory_available_qty")
check("inventory_available_qty", str(gt_qty),
      lambda e: str(d(e)), e)
e = q_op("metric_query", metric="avg_order_value")
check("avg_order_value", str(gt_avg), lambda e: D(e)["value"], e)
e = q_op("metric_query", metric="order_invoice_coverage")
check("coverage linked", gt_cov_linked,
      lambda e: D(e)["orders_with_invoice"], e)
check("coverage total", gt_cov_total,
      lambda e: D(e)["orders_total"], e)
e = q_op("metric_query", metric="inventory_valuation")
check("inventory_valuation", str(gt_valuation),
      lambda e: D(e)["value"], e)
check("valuation coverage", gt_val_products,
      lambda e: D(e)["products_valued"], e)

# comparison
e = q_op("metric_compare", metric="sales_order_value",
         period_a_from="2025-02-01", period_a_to="2025-02-28",
         period_b_from="2025-01-01", period_b_to="2025-01-31")
check("compare Feb-Jan delta", str(gt_feb - gt_jan),
      lambda e: D(e)["delta"], e)

# refusals
e = q_op("metric_query", metric="inventory_available_qty",
         date_from="2025-01-01")
r = "refusal" in D(e) and e["status"] == "no_data"
print(f"{'OK ' if r else 'FAIL'} dateless-metric period refusal: "
      f"{D(e).get('refusal', 'NO REFUSAL')[:70]}")
fails += 0 if r else 1
e = q_op("metric_query", metric="revenue")
r = "refusal" in D(e) and "revenue" not in D(e).get("registered", [])
print(f"{'OK ' if r else 'FAIL'} unknown metric refusal")
fails += 0 if r else 1
e = q_op("metric_describe")
r = len(D(e)["metrics"]) == 9 and "cash_collections" in \
    D(e)["explicitly_not_registered"]
print(f"{'OK ' if r else 'FAIL'} describe lists 9 metrics + do-not-invent")
fails += 0 if r else 1

print("\nRESULT:", "ALL MATCH" if fails == 0 else f"{fails} MISMATCHES")
sys.exit(1 if fails else 0)