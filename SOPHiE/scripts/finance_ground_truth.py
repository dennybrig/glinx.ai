#!/usr/bin/env python3
"""CD5-002: independent financial ground-truth reconciliation.

Recomputes the governed invoice metrics DIRECTLY from the raw synthetic
CSVs (Decimal arithmetic, own dedup rules) and compares them against
every metric_query the governed engine answers. Exits non-zero on any
mismatch. Run against any fabric:

    python3 scripts/finance_ground_truth.py --db <fabric.db> \
        [--corpus <corpus dir>]

Never imports the metric engine to validate itself from the same tables
it audits: expectations come from CSV bytes only.
"""
from __future__ import annotations

import argparse
import csv
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sophie.query.api import QueryAPI          # noqa: E402
from sophie.storage.db import Store            # noqa: E402


def _csv_rows(corpus: Path, rel: str):
    with open(corpus / rel, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _dedup_exact(rows):
    seen, out = set(), []
    for r in rows:
        k = tuple(sorted(r.items()))
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def gt(corpus: Path) -> dict:
    inv_rows = _dedup_exact(
        _csv_rows(corpus, "Ventas/facturas_cliente_cfdi.csv"))
    orders: dict[str, dict] = {}
    for rel in ("Ventas/ordenes_venta_2025.csv",
                "Ventas/obsoletos/ordenes_venta_2025_copia_final_FINAL.csv"):
        p = corpus / rel
        if not p.exists():
            continue
        for r in _dedup_exact(_csv_rows(corpus, rel)):
            so, part = r["sales_order_no"].strip(), r["part_no"].strip()
            o = orders.setdefault(so, {"total": Decimal("0"),
                                       "cust": r["cliente_id"].strip(),
                                       "lines": set()})
            if part in o["lines"]:
                continue
            o["lines"].add(part)
            o["total"] += Decimal(r["importe_total"])
    per_cust: dict[str, dict] = {}
    first: dict[str, dict] = {}
    for r in inv_rows:
        inv = r["invoice_no"].strip()
        if inv in first:
            continue
        first[inv] = r
        b = per_cust.setdefault(r["cliente_id"].strip(),
                                {"count": 0, "total": Decimal("0"),
                                 "tax": Decimal("0")})
        b["count"] += 1
        b["total"] += Decimal(r["total"])
        b["tax"] += Decimal(r["iva"])
    return {
        "invoice_n": len(first),
        "invoiced_grand": sum((Decimal(r["total"]) for r in
                               first.values()), Decimal("0")),
        "tax_grand": sum((Decimal(r["iva"]) for r in first.values()),
                         Decimal("0")),
        "per_cust": per_cust,
        "orders": orders,
        "inv_order_nos": {r["sales_order_no"].strip()
                          for r in first.values()},
        "mismatched_invoices": [
            r["invoice_no"] for r in first.values()
            if abs(Decimal(r["subtotal"]) + Decimal(r["iva"])
                   - Decimal(r["total"])) > Decimal("0.005")],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--corpus",
                    default=str(Path(__file__).resolve().parents[1]
                                / "synthetic" / "corpus"))
    ap.add_argument("--enterprise", default="SYN-MR")
    a = ap.parse_args()
    store = Store(Path(a.db))
    api = QueryAPI(store, a.enterprise)
    g = gt(Path(a.corpus))
    fails = []

    def check(name, got, exp):
        ok = got == exp
        print(f"{'PASS' if ok else 'FAIL'} {name}: fabric={got} "
              f"raw={exp}")
        if not ok:
            fails.append(name)

    q = lambda **kw: api.metric_query(**kw)["data"]      # noqa: E731
    check("invoice_count",
          q(metric="invoice_count")["count"], g["invoice_n"])
    check("invoiced_value",
          Decimal(q(metric="invoiced_value")["total"]),
          g["invoiced_grand"])
    check("invoiced_tax_total",
          Decimal(q(metric="invoiced_tax_total")["total"]),
          g["tax_grand"])
    for cust in sorted(g["per_cust"])[:8]:
        d = q(metric="invoiced_value", customer_id=cust)
        check(f"invoiced_value[{cust}]", Decimal(d["total"]),
              g["per_cust"][cust]["total"])
        c = q(metric="invoice_count", customer_id=cust)
        check(f"invoice_count[{cust}]", c["count"],
              g["per_cust"][cust]["count"])
    ovi = q(metric="orders_vs_invoiced")
    check("orders_vs_invoiced.orders_count", ovi["orders"]["count"],
          len(g["orders"]))
    check("orders_vs_invoiced.invoiced_total",
          Decimal(ovi["invoiced"]["value"]), g["invoiced_grand"])
    exp_wo = len([so for so in g["orders"]
                  if so not in g["inv_order_nos"]])
    check("orders_without_invoices", ovi["orders"]["without_invoice"],
          exp_wo)
    rec = q(metric="invoice_reconciliation")
    check("recon.orders_without_invoices",
          rec["orders_without_invoices"]["count"], exp_wo)
    check("recon.value_mismatches",
          rec["value_consistency"]["mismatches"],
          len(g["mismatched_invoices"]))
    ccy = q(metric="invoiced_value", group_by="currency")
    check("currency_single_undeclared_bucket",
          len(ccy["groups"]) == 1
          and "undeclared" in ccy["groups"][0]["group"], True)
    # governance refusals
    r = api.metric_query(metric="recognized_revenue")
    check("recognized_revenue_refused", r["status"] == "no_data"
          and "refusal" in r["data"], True)
    r = api.metric_query(metric="invoice_count_by_supplier")
    check("supplier_invoices_refused", r["status"] == "no_data"
          and bool(r["data"].get("explicitly_not_registered")), True)
    store.close()
    print(f"\n{'ALL PASS' if not fails else 'FAILURES: ' + str(fails)}")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
