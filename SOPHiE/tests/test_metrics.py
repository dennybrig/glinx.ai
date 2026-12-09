"""CD3-006 governed business metrics: registry invariants, engine
correctness against INDEPENDENTLY recomputed raw-corpus ground truth,
governed refusals, and fan-out/Decimal safety.

The GT code here deliberately re-derives from CSV/SQLite sources with
its own logic (business-row dedup, documented first-seen selection);
it never calls the metric engine to validate itself.
"""
from __future__ import annotations

import csv
import shutil
import sqlite3
import tempfile
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from tests.base import CORPUS, PROJECT, REPORT

from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.metrics.engine import MetricError, compute
from sophie.metrics.registry import METRICS, NOT_REGISTERED, describe
from sophie.query.api import QueryAPI
from sophie.storage.db import Store
import unittest

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"


def _rows(rel: str):
    with open(CORPUS / rel, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _dedup(iterable):
    seen, out = set(), []
    for r in iterable:
        k = tuple(sorted(r.items()))
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def gt_orders():
    """Ground-truth order totals: business-line identity (order, part);
    restatements of the same line amount count ONCE."""
    orders: dict[str, dict] = {}
    for rel in ("Ventas/ordenes_venta_2025.csv",
                "Ventas/obsoletos/"
                "ordenes_venta_2025_copia_final_FINAL.csv"):
        p = CORPUS / rel
        if not p.exists():
            continue
        for r in _dedup(_rows(rel)):
            so, part = r["sales_order_no"].strip(), r["part_no"].strip()
            amt = Decimal(r["importe_total"])
            o = orders.setdefault(so, {"total": Decimal("0"),
                                       "date": r["fecha_orden"].strip(),
                                       "cust": r["cliente_id"].strip(),
                                       "lines": {}})
            if part in o["lines"]:
                continue
            o["total"] += amt
            o["lines"][part] = amt
    return orders


def gt_inventory_first_seen():
    """Documented SOPHiE selection: first usable assertion in dataset
    order (ERP dataset precedes Inventario CSV); losers stay as
    'conflicted' facts and must NOT enter governed totals."""
    win: dict[tuple, Decimal] = {}
    erp = sqlite3.connect(
        f"file:{CORPUS / 'ERP/erp_core.sqlite'}?mode=ro", uri=True)
    for wh, pno, q in erp.execute(
            "SELECT warehouse_id, part_no, qty FROM inventory"):
        win.setdefault((wh, pno), Decimal(q))
    erp.close()
    for r in _dedup(_rows("Inventario/inventario_actual.csv")):
        win.setdefault((r["warehouse_id"].strip(),
                        r["part_no"].strip()),
                       Decimal(r["cantidad_disponible"]))
    return win


class RegistryTests(unittest.TestCase):
    def test_registry_shape(self):
        self.assertEqual(len(METRICS), 13)  # CD5-002 adds 4 invoice metrics
        for name, m in METRICS.items():
            self.assertTrue(name and m.business_meaning
                            and m.formula and m.grain, name)
            self.assertTrue(m.required_sources, name)
            self.assertTrue(m.required_evidence, name)
            self.assertTrue(m.limitations, f"{name}: must disclose limits")

    def test_money_metrics_never_assume_currency(self):
        # The corpus carries no currency tags; declaring one would be an
        # invented fact. Monetary metrics must say currency=None and
        # disclose the limitation.
        for name, m in METRICS.items():
            if name in ("sales_order_value", "invoiced_value",
                        "purchase_order_value", "inventory_valuation",
                        "avg_order_value"):
                self.assertIsNone(m.currency, name)
                self.assertTrue(any("currenc" in l.lower()
                                    for l in m.limitations), name)

    def test_do_not_invent_registry(self):
        for name in ("cash_collections", "gross_profit",
                     "outstanding_receivables"):
            self.assertNotIn(name, METRICS)
            self.assertIn(name, NOT_REGISTERED)
            self.assertTrue(NOT_REGISTERED[name])
        d = describe(None)
        self.assertEqual(len(d), 13)  # CD5-002: +invoice_count,
        # +invoiced_tax_total, +orders_vs_invoiced, +invoice_reconciliation


class _BuiltDB(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_mtest_"))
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

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        shutil.rmtree(cls.ws, ignore_errors=True)


class MetricReconciliationTests(_BuiltDB):
    """Every governed number must equal an independently recomputed
    value from the raw corpus."""

    def setUp(self):
        self.orders = gt_orders()
        self.con = self.store.con

    def test_order_count(self):
        r = compute(self.con, "SYN-MR", "order_count")
        self.assertEqual(r["data"]["count"], len(self.orders))

    def test_sales_order_value(self):
        r = compute(self.con, "SYN-MR", "sales_order_value")
        gt = sum((o["total"] for o in self.orders.values()),
                 Decimal("0"))
        self.assertEqual(Decimal(r["data"]["total"]), gt)

    def test_period_slices_and_compare(self):
        jan = sum((o["total"] for o in self.orders.values()
                   if "2025-01-01" <= o["date"] <= "2025-01-31"),
                  Decimal("0"))
        feb = sum((o["total"] for o in self.orders.values()
                   if "2025-02-01" <= o["date"] <= "2025-02-28"),
                  Decimal("0"))
        rj = compute(self.con, "SYN-MR", "sales_order_value",
                     date_from="2025-01-01", date_to="2025-01-31")
        self.assertEqual(Decimal(rj["data"]["total"]), jan)
        rc = compute(self.con, "SYN-MR", "sales_order_value",
                     date_from="2025-01-01", date_to="2025-01-31")
        self.assertEqual(rc["data"]["count"],
                         sum(1 for o in self.orders.values()
                             if o["date"] <= "2025-01-31"))
        cmp_ = self.api.metric_compare(
            "sales_order_value", "2025-02-01", "2025-02-28",
            "2025-01-01", "2025-01-31")
        self.assertEqual(Decimal(cmp_["data"]["delta"]), feb - jan)

    def test_avg_order_value_denominator_scope(self):
        # avg = value / orders CARRYING the amount attribute, never all
        # entities of the type (silent dilution).
        r = compute(self.con, "SYN-MR", "avg_order_value")
        with_value = [o for o in self.orders.values()
                      if o["total"] != 0]
        gt = (sum(o["total"] for o in with_value)
              / Decimal(len(with_value))).quantize(Decimal("0.01"))
        self.assertEqual(Decimal(r["data"]["value"]), gt)

    def test_invoice_coverage_direction(self):
        inv = {r["sales_order_no"].strip()
               for r in _dedup(_rows("Ventas/facturas_cliente_cfdi.csv"))}
        r = compute(self.con, "SYN-MR", "order_invoice_coverage")
        self.assertEqual(r["data"]["orders_total"], len(self.orders))
        self.assertEqual(
            r["data"]["orders_with_invoice"],
            sum(1 for so in self.orders if so in inv))

    def test_inventory_first_seen_not_sum_of_updates(self):
        win = gt_inventory_first_seen()
        r = compute(self.con, "SYN-MR", "inventory_available_qty")
        self.assertEqual(Decimal(r["data"]["total"]),
                         sum(win.values(), Decimal("0")))

    def test_inventory_valuation_decimal_products(self):
        win = gt_inventory_first_seen()
        erp = sqlite3.connect(
            f"file:{CORPUS / 'ERP/erp_core.sqlite'}?mode=ro", uri=True)
        cost = {p: Decimal(str(c)) for p, c in
                erp.execute("SELECT part_no, unit_cost FROM products")}
        erp.close()
        by_part = defaultdict(Decimal)
        for (wh, p), q in win.items():
            by_part[p] += q
        gt = sum((by_part[p] * c for p, c in cost.items() if p in by_part),
                 Decimal("0"))
        r = compute(self.con, "SYN-MR", "inventory_valuation")
        self.assertEqual(Decimal(r["data"]["value"]), gt)
        self.assertEqual(r["data"]["products_valued"],
                         sum(1 for p in cost if p in by_part))

    def test_no_float_leaks_in_money(self):
        for name in ("sales_order_value", "inventory_valuation",
                     "avg_order_value", "invoiced_value",
                     "purchase_order_value"):
            r = compute(self.con, "SYN-MR", name)
            for k, v in r["data"].items():
                self.assertNotIsInstance(v, float, f"{name}.{k} is float")

    def test_group_totals_equal_grand_total(self):
        # fan-out cannot inflate: grouped sums re-sum to the grand total
        g = compute(self.con, "SYN-MR", "sales_order_value",
                    group_by="customer")
        tot = compute(self.con, "SYN-MR", "sales_order_value")
        s = Decimal("0")
        n = 0
        for row in g["data"]["groups"]:
            s += Decimal(row["value"])
            n += row["count"]
        self.assertEqual(s, Decimal(tot["data"]["total"]))
        self.assertEqual(n, len(self.orders))
        self.assertEqual(len(g["data"]["groups"]),
                         len({o["cust"] for o in self.orders.values()}))

    def test_top_n_ranking(self):
        g = compute(self.con, "SYN-MR", "sales_order_value",
                    group_by="customer", top_n=5)
        rows = g["data"]["groups"]
        self.assertLessEqual(len(rows), 5)
        vals = [Decimal(r["value"]) for r in rows]
        self.assertEqual(vals, sorted(vals, reverse=True))

    def test_evidence_ids_present(self):
        r = compute(self.con, "SYN-MR", "sales_order_value",
                    date_from="2025-01-01", date_to="2025-01-31")
        self.assertTrue(r["evidence_ids"])


class SnapshotDependencyTests(_BuiltDB):
    """CD3-003: analytical artifacts may be reused only while the
    dependency snapshot is unchanged."""

    def test_snapshot_is_deterministic(self):
        from sophie.metrics.engine import dependency_snapshot, \
            snapshot_equal
        a = dependency_snapshot(self.store.con, "SYN-MR",
                                "sales_order_value")
        b = dependency_snapshot(self.store.con, "SYN-MR",
                                "sales_order_value")
        ok, reasons = snapshot_equal(a, b)
        self.assertTrue(ok, reasons)
        self.assertTrue(a["fact_digests"])
        self.assertTrue(a["rel_digest"])
        self.assertIn("SalesOrder.amount_total", a["read_surface"])

    def test_changing_a_read_fact_invalidates(self):
        from sophie.metrics.engine import dependency_snapshot, \
            snapshot_equal
        snap = dependency_snapshot(self.store.con, "SYN-MR",
                                   "order_count")
        # order_count reads ENTITIES, not amount facts: adding an
        # entity must change the snapshot (conservative model)
        before = dependency_snapshot(self.store.con, "SYN-MR",
                                     "order_count")
        cur = self.store.con.execute(
            "INSERT INTO entity(enterprise_id,etype,canonical_key,"
            "display_name,status,first_seen,updated_at)"
            " VALUES('SYN-MR','SalesOrder','snapshot-test-x',NULL,"
            "'active',datetime('now'),datetime('now'))")
        after = dependency_snapshot(self.store.con, "SYN-MR",
                                    "order_count")
        ok, reasons = snapshot_equal(before, after)
        self.assertFalse(ok)
        self.assertTrue(any("entities" in r or "generation" in r
                            for r in reasons))
        self.store.con.execute("DELETE FROM entity WHERE id=?",
                               (cur.lastrowid,))
        self.store.con.commit()
        ok2, _ = snapshot_equal(snap, before)
        self.assertTrue(ok2)

    def test_fact_value_change_changes_fact_digest(self):
        from sophie.metrics.engine import dependency_snapshot, \
            snapshot_equal
        before = dependency_snapshot(self.store.con, "SYN-MR",
                                     "sales_order_value")
        row = self.store.con.execute(
            "SELECT f.id, f.value_json FROM fact f JOIN entity e"
            " ON e.id=f.entity_id WHERE e.etype='SalesOrder'"
            " AND f.attr='amount_total' AND f.status='current'"
            " LIMIT 1").fetchone()
        self.store.con.execute(
            "UPDATE fact SET value_json='\"1.25\"' WHERE id=?",
            (row["id"],))
        after = dependency_snapshot(self.store.con, "SYN-MR",
                                    "sales_order_value")
        self.store.con.execute(
            "UPDATE fact SET value_json=? WHERE id=?",
            (row["value_json"], row["id"]))
        self.store.con.commit()
        ok, reasons = snapshot_equal(before, after)
        self.assertFalse(ok)
        self.assertTrue(any("SalesOrder.amount_total" in r
                            for r in reasons))

    def test_unknown_metric_refused(self):
        from sophie.metrics.engine import MetricError, \
            dependency_snapshot
        with self.assertRaises(MetricError):
            dependency_snapshot(self.store.con, "SYN-MR", "revenue")

    def test_api_snapshot_compare_op(self):
        env = self.api.metric_snapshot("order_count")
        self.assertEqual(env["status"], "ok")
        cmp_ = self.api.metric_snapshot(
            "order_count", compare_snapshot=env["data"])
        self.assertTrue(cmp_["data"]["valid"])


class MetricRefusalTests(_BuiltDB):
    def test_unknown_metric(self):
        with self.assertRaises(MetricError):
            compute(self.store.con, "SYN-MR", "revenue")

    def test_do_not_invent_names_get_reason(self):
        env = self.api.metric_describe("cash_collections")
        self.assertEqual(env["status"], "no_data")
        self.assertIn("cash_collections",
                      env["data"]["explicitly_not_registered"])

    def test_period_on_dateless_metric_refused_not_ignored(self):
        env = self.api.metric_query("inventory_available_qty",
                                    date_from="2025-01-01")
        self.assertEqual(env["status"], "no_data")
        self.assertIn("refusal", env["data"])

    def test_bad_date_format_refused(self):
        env = self.api.metric_query("sales_order_value",
                                    date_from="January 2025")
        self.assertEqual(env["status"], "no_data")
        self.assertIn("refusal", env["data"])

    def test_refusal_never_returns_zero(self):
        env = self.api.metric_query("inventory_available_qty",
                                    date_from="2025-01-01")
        self.assertNotIn("total", env["data"])


if __name__ == "__main__":
    unittest.main()
