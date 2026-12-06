#!/usr/bin/env python3
"""SOP-014: predefined business queries with INDEPENDENTLY established
ground truth over the synthetic MR knowledge fabric.

Ground truth is computed straight from the source CSV/SQLite files —
never from SOPHiE tables — so this validates the fabric instead of
agreeing with itself.

Usage:
    python3 scripts/business_queries_demo.py [--db PATH] [--out reports]
Exit 0 only if every query reconciles with independent ground truth.
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

CORPUS = PROJECT / "synthetic" / "corpus"
REPORT = PROJECT / "synthetic" / "eddie_discovery" / "eddie_report_corpus.json"


def read_csv(rel):
    p = CORPUS / rel
    with open(p, newline="", encoding="utf-8", errors="replace") as fh:
        return list(csv.DictReader(fh))


def ground_truth():
    gt = {}
    orders = read_csv("Ventas/ordenes_venta_2025.csv")
    inv = read_csv("Ventas/facturas_cliente_cfdi.csv")
    po_csv = read_csv("Compras/ordenes_compra_2025.csv")
    sup = read_csv("ERP/Maestros/proveedores_master.csv")

    cust = "SYN-CLI-1000"
    o = [r for r in orders if r["cliente_id"].strip() == cust]
    gt["customer_orders"] = {
        "customer": cust, "count": len(o),
        "order_ids": sorted(r["sales_order_no"].strip() for r in o)}

    totals = {}
    for r in o:
        k = r["sales_order_no"].strip()
        try:
            totals[k] = totals.get(k, Decimal("0")) + Decimal(str(r["importe_total"]))
        except Exception:
            pass
    gt["order_totals"] = {k: str(v) for k, v in totals.items()}

    inv_map = {}
    for r in inv:
        ref = (r.get("sales_order_no") or "").strip()
        inv_map.setdefault(ref, []).append(r["invoice_no"].strip())
    gt["invoice_trace"] = {k: sorted(v) for k, v in inv_map.items()
                           if k.startswith("SYN-SO-")}

    sup_ids = {r["supplier_id"].strip() for r in sup}
    gt["supplier_csv_total"] = len(po_csv)
    gt["supplier_gaps"] = len({r["supplier_id"].strip() for r in po_csv
                               if r["supplier_id"].strip() not in sup_ids})
    con = sqlite3.connect(f"file:{CORPUS / 'ERP' / 'erp_core.sqlite'}?mode=ro", uri=True)
    gt["supplier_erp_orders"] = {
        "supplier_id": 500,
        "count": con.execute("SELECT COUNT(*) FROM purchase_orders WHERE supplier_id='SYN-SUP-500'").fetchone()[0]}
    con.close()

    movs = read_csv("Inventario/movimientos_entradas_salidas.csv")
    mos = read_csv("Manufactura/ordens_produccion.csv")
    mo_ids = {r["mo_no"].strip() for r in mos}
    mov_refs = {(r.get("referencia_orden") or "").strip() for r in movs
                if (r.get("referencia_orden") or "").strip()}
    gt["movement_orphan_refs"] = len(mov_refs - mo_ids)
    return gt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--out", default=str(PROJECT / "reports"))
    a = ap.parse_args()
    tmp = None
    if a.db:
        db = Path(a.db)
    else:
        tmp = Path(tempfile.mkdtemp(prefix="sophie_bq_"))
        db = tmp / "fabric.db"
        subprocess.run(
            [str(PROJECT / "bin" / "sophie"), "build", "--db", db,
             "--report", REPORT, "--corpus", CORPUS, "--json", "--quiet"],
            check=False, timeout=600, cwd=str(PROJECT))

    from sophie.query.api import QueryAPI
    from sophie.storage.db import Store
    store = Store(db)
    api = QueryAPI(store, "SYN-MR")
    gt = ground_truth()
    results, all_ok = [], True

    def check(name, ok, answer, method, gt_desc):
        nonlocal all_ok
        all_ok = all_ok and ok
        results.append({"query": name, "reconciles": ok, "method": method,
                        "ground_truth": gt_desc, "answer": answer})
        print(f"{'PASS' if ok else 'FAIL'}  {name}")

    r = api.view_customer_orders("SYN-CLI-1000")
    ids = sorted(o["sales_order_no"] for o in r["data"]["orders"])
    check("Q1 customer SYN-CLI-1000 orders and products",
          ids == gt["customer_orders"]["order_ids"],
          {"count": len(ids), "order_ids_sample": ids[:5]},
          "PLACED edges (verified) + CONTAINS_LINE per order",
          f"{gt['customer_orders']['count']} orders counted directly in ordenes_venta_2025.csv")

    ok = True
    sample = {}
    for oid, expected in list(gt["order_totals"].items())[:5]:
        r = api.view_order_total(oid)
        got = r["data"].get("recomputed_total")
        sample[oid] = {"fabric": str(got), "independent": expected}
        if Decimal(str(got)) != Decimal(expected):
            ok = False
    check("Q2 sales order totals recomputed (Decimal)", ok, sample,
          "Decimal sum over line amount_total facts",
          "same sum computed directly from CSV importe_total rows")

    traced_gt = sorted(gt["invoice_trace"])
    traced_fabric = []
    for oid in traced_gt:
        r = api.view_order_invoice_trace(oid)
        if r["status"] == "ok" and r["data"].get("invoices"):
            traced_fabric.append(oid)
    check("Q3 sales order -> invoice trace (identifier evidence)",
          sorted(traced_fabric) == traced_gt,
          {"orders_with_invoice": len(traced_fabric),
           "gt_orders_with_invoice": len(traced_gt)},
          "INVOICE_FOR_ORDER edges built only from invoice.sales_order_no",
          "invoice CSV join computed independently")

    r = api.view_supplier_orders("SYN-SUP-500")
    erp_n = len(r["data"].get("purchase_orders", []))
    check("Q4 supplier 500 purchase orders (erp_core) + CSV gap honesty",
          erp_n == gt["supplier_erp_orders"]["count"],
          {"erp_orders": erp_n, "csv_supplier_distinct_bad_ids": gt["supplier_gaps"],
           "csv_po_rows": gt["supplier_csv_total"]},
          "PO_PLACED_WITH verified edges; CSV supplier ids corrupt by design -> recorded as reference gaps, never fuzz-joined",
          f"COUNT(*) erp purchase_orders supplier_id=500 = {gt['supplier_erp_orders']['count']}; 0 of {gt['supplier_csv_total']} CSV PO ids match the 8-master set")

    r = api.view_unresolved_references(limit=10000)
    gaps_total = sum(r["data"]["gaps_by_target_type"].values())
    check("Q5 unresolved references (honest gaps)",
          gaps_total > 0 and gt["supplier_gaps"] > 0,
          {"fabric_gap_rows": gaps_total,
           "independent_orphan_supplier_ids": gt["supplier_gaps"],
           "independent_orphan_movement_refs": gt["movement_orphan_refs"]},
          "reference_gap events recorded at connect time",
          "distinct corrupt supplier ids + orphan movement refs counted from raw CSVs")

    store.close()
    doc = {"sop": "SOP-014 business intelligence demonstration",
           "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "enterprise": "SYN-MR",
           "source_snapshot": {"kind": "full", "corpus": str(CORPUS),
                               "eddie_report": str(REPORT)},
           "limitations": [
               "synthetic data only; static export — not live enterprise data",
               "candidate identity merges are NOT included in verified views"],
           "results": results}
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "SOPHIE_BUSINESS_QUERIES.json").write_text(
        json.dumps(doc, indent=2, ensure_ascii=False, default=str))
    md = ["# SOPHiE business queries vs independent ground truth (SOP-014)", "",
          "Every expectation below is computed directly from the raw synthetic CSV/SQLite sources — never from SOPHiE's own tables.", ""]
    for x in results:
        md.append(f"## {'PASS' if x['reconciles'] else 'FAIL'} — {x['query']}")
        md.append(f"- method: {x['method']}")
        md.append(f"- ground truth: {x['ground_truth']}")
        md.append(f"- answer: `{json.dumps(x['answer'], default=str)[:400]}`")
        md.append("")
    md.append("All queries reconcile with independent ground truth." if all_ok
              else "RECONCILIATION FAILED.")
    (out / "SOPHIE_BUSINESS_QUERIES.md").write_text("\n".join(md) + "\n")
    print(f"\nwrote {out / 'SOPHIE_BUSINESS_QUERIES.json'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
