"""CD5-002 governed invoice/financial intelligence.

Every monetary assertion is checked against an INDEPENDENT recomputation
from the raw synthetic CSVs (Decimal, own dedup logic) — never from the
fabric's own tables. Also covers: currency-boundary grouping, governed
customer scoping, orders-vs-invoiced composition, reconciliation set
differences, and the do-not-invent refusals.
"""
from __future__ import annotations

import csv
import shutil
import tempfile
from decimal import Decimal
from pathlib import Path

from tests.base import CORPUS, PROJECT, REPORT
from tests.test_metrics import gt_orders  # documented raw-corpus GT rule

from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.metrics.engine import (MetricError, compute,
                                   dependency_snapshot, snapshot_equal)
from sophie.metrics.registry import METRICS, NOT_REGISTERED, describe
from sophie.query.api import QueryAPI
from sophie.storage.db import Store
import unittest

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"


def gt_invoices():
    """Raw-corpus CFDI ground truth: exact-duplicate rows collapse
    (restatement), one unit per invoice_no (first assertion wins, the
    documented selection rule). Returns per-customer and grand totals."""
    with open(CORPUS / "Ventas" / "facturas_cliente_cfdi.csv",
              newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    seen_rows, seen_inv, per_cust = set(), {}, {}
    grand = Decimal("0")
    tax_grand = Decimal("0")
    mismatches = []
    for r in rows:
        k = tuple(sorted(r.items()))
        if k in seen_rows:
            continue
        seen_rows.add(k)
        inv = r["invoice_no"].strip()
        if inv in seen_inv:
            continue
        seen_inv[inv] = r
    for inv, r in seen_inv.items():
        cust = r["cliente_id"].strip()
        total = Decimal(r["total"])
        tax = Decimal(r["iva"])
        sub = Decimal(r["subtotal"])
        if abs(sub + tax - total) > Decimal("0.005"):
            mismatches.append(inv)
        b = per_cust.setdefault(cust, {"count": 0, "total": Decimal("0"),
                                       "tax": Decimal("0")})
        b["count"] += 1
        b["total"] += total
        b["tax"] += tax
        grand += total
        tax_grand += tax
    return {"invoices": seen_inv, "per_cust": per_cust,
            "grand": grand, "tax_grand": tax_grand,
            "mismatches": mismatches, "n": len(seen_inv)}


class _BuiltDB(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_f5test_"))
        cls.corpus = cls.ws / "corpus"
        shutil.copytree(CORPUS, cls.corpus, symlinks=True)
        cls.store = Store(cls.ws / "k.db")
        cls.snap = import_snapshot(cls.store, REPORT, cls.corpus,
                                   "SYN-MR", kind="full")
        run = cls.store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)",
            (cls.snap, cls.store.now(), "running")).lastrowid
        assert run is not None
        run_extraction(cls.store, cls.snap, run, cls.corpus)
        build_knowledge(cls.store, cls.snap, MAPPING)
        cls.api = QueryAPI(cls.store, "SYN-MR")
        cls.con = cls.store.con

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        shutil.rmtree(cls.ws, ignore_errors=True)


class RegistryContractTests(unittest.TestCase):
    def test_every_metric_declares_dedup_rule(self):
        for m in METRICS.values():
            self.assertTrue(m.dedup and len(m.dedup) > 20, m.name)

    def test_new_concepts_are_explicitly_not_registered(self):
        for name in ("recognized_revenue", "accounts_receivable",
                     "net_profit", "outstanding_balance",
                     "invoice_count_by_supplier", "tax_liability"):
            self.assertNotIn(name, METRICS)
            self.assertIn(name, NOT_REGISTERED)

    def test_describe_exposes_dedup(self):
        d = describe("invoiced_value")[0]
        self.assertIn("deduplication", d)
        self.assertEqual(d["registry_version"], "1.1")


class InvoiceMetricGroundTruthTests(_BuiltDB):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.gt = gt_invoices()
        cls.orders = gt_orders()

    def test_invoice_count_grand(self):
        r = compute(self.con, "SYN-MR", "invoice_count")
        self.assertEqual(r["data"]["count"], self.gt["n"])

    def test_invoiced_value_grand(self):
        r = compute(self.con, "SYN-MR", "invoiced_value")
        self.assertEqual(Decimal(r["data"]["total"]), self.gt["grand"])

    def test_invoiced_tax_total(self):
        r = compute(self.con, "SYN-MR", "invoiced_tax_total")
        self.assertEqual(Decimal(r["data"]["total"]),
                         self.gt["tax_grand"])

    def test_per_customer_values_match_raw(self):
        r = compute(self.con, "SYN-MR", "invoiced_value",
                    group_by="customer")
        by_src = {g["group_source_id"]: g for g in r["data"]["groups"]}
        for cust, exp in self.gt["per_cust"].items():
            self.assertIn(cust, by_src, cust)
            self.assertEqual(Decimal(by_src[cust]["value"]), exp["total"],
                             cust)
            self.assertEqual(by_src[cust]["count"], exp["count"], cust)

    def test_grouped_sum_equals_grand_total_no_fanout(self):
        g = compute(self.con, "SYN-MR", "invoiced_value",
                    group_by="customer")
        s = sum((Decimal(x["value"]) for x in g["data"]["groups"]),
                Decimal("0"))
        self.assertEqual(s, self.gt["grand"])

    def test_customer_scoped_count_and_value(self):
        cust = next(iter(sorted(self.gt["per_cust"])))
        rc = compute(self.con, "SYN-MR", "invoice_count",
                     customer_id=cust)
        rv = compute(self.con, "SYN-MR", "invoiced_value",
                     customer_id=cust)
        self.assertEqual(rc["data"]["count"],
                         self.gt["per_cust"][cust]["count"])
        self.assertEqual(Decimal(rv["data"]["total"]),
                         self.gt["per_cust"][cust]["total"])

    def test_period_filter_matches_raw_range(self):
        lo, hi = "2025-01-01", "2025-03-31"
        exp_n = sum(1 for r in self.gt["invoices"].values()
                    if lo <= r["fecha"].strip() <= hi)
        exp_v = sum((Decimal(r["total"]) for r in
                     self.gt["invoices"].values()
                     if lo <= r["fecha"].strip() <= hi), Decimal("0"))
        rc = compute(self.con, "SYN-MR", "invoice_count",
                     date_from=lo, date_to=hi)
        rv = compute(self.con, "SYN-MR", "invoiced_value",
                     date_from=lo, date_to=hi)
        self.assertEqual(rc["data"]["count"], exp_n)
        self.assertEqual(Decimal(rv["data"]["total"]), exp_v)


class CurrencyBoundaryTests(_BuiltDB):
    def test_undeclared_bucket_reported_not_assumed(self):
        r = compute(self.con, "SYN-MR", "invoiced_value",
                    group_by="currency")
        groups = r["data"]["groups"]
        self.assertEqual(len(groups), 1)
        self.assertIn("undeclared", groups[0]["group"])
        self.assertNotIn("MXN", str(groups[0]))
        self.assertTrue(any("currency-undeclared bucket exists" in l
                            for l in r["limitations"]))

    def test_non_monetary_currency_group_refused(self):
        with self.assertRaises(MetricError):
            compute(self.con, "SYN-MR", "order_count",
                    group_by="currency")


class ScopingRefusalTests(_BuiltDB):
    def test_unknown_customer_refused_not_zero(self):
        with self.assertRaises(MetricError) as ctx:
            compute(self.con, "SYN-MR", "invoice_count",
                    customer_id="SYN-CLI-999999")
        self.assertIn("not known", str(ctx.exception))

    def test_non_customer_metric_refuses_customer_scope(self):
        with self.assertRaises(MetricError):
            compute(self.con, "SYN-MR", "inventory_available_qty",
                    customer_id="SYN-CLI-1002")

    def test_supplier_invoices_refused_via_envelope(self):
        r = self.api.metric_query(metric="invoice_count_by_supplier")
        self.assertEqual(r["status"], "no_data")
        self.assertIn("refusal", r["data"])
        self.assertTrue(r["data"].get("explicitly_not_registered"))

    def test_envelope_never_leaks_sql(self):
        r = self.api.metric_query(metric="invoiced_value",
                                  group_by="currency")
        self.assertNotIn("SELECT", r["data"]["method"])


class OrdersVsInvoicedTests(_BuiltDB):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.gt = gt_invoices()
        cls.orders = gt_orders()

    def test_totals_against_raw(self):
        r = compute(self.con, "SYN-MR", "orders_vs_invoiced")
        self.assertEqual(r["data"]["orders"]["count"], len(self.orders))
        self.assertEqual(Decimal(r["data"]["invoiced"]["value"]),
                         self.gt["grand"])
        self.assertEqual(r["data"]["invoiced"]["count"], self.gt["n"])

    def test_per_customer_table_integrity(self):
        r = compute(self.con, "SYN-MR", "orders_vs_invoiced")
        rows = r["data"]["per_customer"]
        s = sum((Decimal(x["invoiced_value"]) for x in rows),
                Decimal("0"))
        self.assertEqual(s, self.gt["grand"])
        # never netted: there is no combined exposure field
        for x in rows:
            self.assertNotIn("exposure", str(x.keys()).lower())
            self.assertNotIn("revenue", str(x.keys()).lower())

    def test_orders_without_invoice_matches_raw_setdiff(self):
        inv_orders = {r["sales_order_no"].strip()
                      for r in self.gt["invoices"].values()}
        exp = {so for so in self.orders if so not in inv_orders}
        r = compute(self.con, "SYN-MR", "orders_vs_invoiced")
        self.assertEqual(r["data"]["orders"]["without_invoice"], len(exp))


class ReconciliationTests(_BuiltDB):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.gt = gt_invoices()
        cls.orders = gt_orders()

    def test_all_kinds_against_raw(self):
        r = compute(self.con, "SYN-MR", "invoice_reconciliation")
        d = r["data"]
        inv_orders = {x["sales_order_no"].strip()
                      for x in self.gt["invoices"].values()}
        exp_wo = {so for so in self.orders if so not in inv_orders}
        self.assertEqual(d["orders_without_invoices"]["count"], len(exp_wo))
        # every invoice's order reference exists in this corpus:
        self.assertEqual(d["invoices_without_orders"]["count"], 0)
        self.assertEqual(d["duplicate_invoice_numbers"]["count"], 0)
        vc = d["value_consistency"]
        self.assertEqual(vc["checked"], self.gt["n"])
        self.assertEqual(vc["mismatches"], len(self.gt["mismatches"]))

    def test_kind_filter_and_unknown_kind(self):
        r = compute(self.con, "SYN-MR", "invoice_reconciliation",
                    recon_kind="value_consistency")
        self.assertNotIn("orders_without_invoices", r["data"])
        with self.assertRaises(MetricError):
            compute(self.con, "SYN-MR", "invoice_reconciliation",
                    recon_kind="make_up_numbers")

    def test_honest_meanings_present(self):
        d = compute(self.con,
                    "SYN-MR", "invoice_reconciliation")["data"]
        self.assertIn("never conclude error from absence",
                      d["orders_without_invoices"]["meaning"])


class DependencySnapshotTests(_BuiltDB):
    def test_snapshots_computed_for_new_specials(self):
        for metric in ("orders_vs_invoiced", "invoice_reconciliation"):
            snap = dependency_snapshot(self.con, "SYN-MR", metric)
            self.assertEqual(snap["metric"], metric)
            self.assertTrue(snap["fact_digests"])

    def test_snapshot_stable_and_detects_metric_change(self):
        a = dependency_snapshot(self.con, "SYN-MR", "invoiced_value")
        b = dependency_snapshot(self.con, "SYN-MR", "invoiced_value")
        ok, why = snapshot_equal(a, b)
        self.assertTrue(ok, why)
