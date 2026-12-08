"""CD3-003 analytical memory tests: governed reuse, snapshot
invalidation, scope isolation, and knowledge-class separation."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eva.analysis import AnalysisMemory, analyze
from eva.tools.sophie_adapter import SophieAdapter, SophieConfig

SOPHIE = Path(__file__).resolve().parents[2] / "SOPHiE"
CORPUS = SOPHIE / "synthetic" / "corpus"
REPORT = SOPHIE / "synthetic" / "eddie_discovery" \
    / "eddie_report_corpus.json"
MAPPING = SOPHIE / "synthetic" / "mappings" / "mr_mappings.json"


class _Fabric(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(
            dir=os.path.expanduser("~/.hermes/cache/scratch"))
        cls.dir = Path(cls.tmp.name)
        cls.db = cls.dir / "fabric.db"
        r = subprocess.run(
            ["bin/sophie", "build", "--report", str(REPORT),
             "--corpus", str(CORPUS), "--mapping", str(MAPPING),
             "--db", str(cls.db), "--enterprise", "SYN-MR", "--quiet"],
            cwd=SOPHIE, capture_output=True, text=True, timeout=600)
        if r.returncode not in (0, 4):
            raise RuntimeError(f"fabric build failed rc={r.returncode}")
        cls.adapter = SophieAdapter(SophieConfig(
            sophie_root=SOPHIE, db=cls.db, enterprise="SYN-MR"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()


class AnalysisMemoryTests(_Fabric):
    def setUp(self):
        self.mem = AnalysisMemory(self.dir / f"am-{id(self)}.db")
        self.addCleanup(self.mem.close)

    def test_first_run_computes_fresh_then_reuses(self):
        r1 = analyze(self.adapter, self.mem, enterprise="SYN-MR",
                     user="u1", metric="order_count")
        self.assertEqual(r1["status"], "ok")
        self.assertFalse(
            r1["provenance"]["analysis"]["reused"])
        r2 = analyze(self.adapter, self.mem, enterprise="SYN-MR",
                     user="u1", metric="order_count")
        self.assertTrue(r2["provenance"]["analysis"]["reused"])
        self.assertEqual(
            r2["data"]["count"], r1["data"]["count"])
        self.assertTrue(any("reused from analytical artifact" in l
                            for l in r2["limitations"]),
                        "reuse must be disclosed")
        # historical result is labeled, never authoritative
        self.assertEqual(
            r2["provenance"]["analysis"]["knowledge_class"],
            "historical_analytical_result")

    def test_no_reuse_across_users_or_enterprises(self):
        analyze(self.adapter, self.mem, enterprise="SYN-MR",
                user="alice", metric="order_count")
        r = analyze(self.adapter, self.mem, enterprise="SYN-MR",
                    user="bob", metric="order_count")
        self.assertFalse(r["provenance"]["analysis"]["reused"])
        r2 = analyze(self.adapter, self.mem, enterprise="SYN-OTHER",
                     user="alice", metric="order_count")
        # other enterprise has no data: no_data + fresh (never reuse
        # another enterprise's artifact)
        self.assertFalse(r2["provenance"]["analysis"].get(
            "reused", False))
        hist_alice = self.mem.history(enterprise="SYN-MR",
                                      user="alice")
        hist_bob = self.mem.history(enterprise="SYN-MR", user="bob")
        self.assertNotEqual(
            {h["id"] for h in hist_alice},
            {h["id"] for h in hist_bob})

    def test_fact_change_invalidates_and_recomputes(self):
        r1 = analyze(self.adapter, self.mem, enterprise="SYN-MR",
                     user="u1", metric="sales_order_value")
        v1 = r1["data"]["total"]
        aid = r1["provenance"]["analysis"]["artifact_id"]
        # mutate one order's amount directly in the fabric (simulating
        # a changed source record)
        con = sqlite3.connect(self.db)
        row = con.execute(
            "SELECT f.id, f.value_json FROM fact f JOIN entity e"
            " ON e.id=f.entity_id WHERE e.etype='SalesOrder'"
            " AND f.attr='amount_total' AND f.status='current'"
            " LIMIT 1").fetchone()
        con.execute("UPDATE fact SET value_json='\"5.0\"'"
                    " WHERE id=?", (row[0],))
        con.commit()
        con.close()
        r2 = analyze(self.adapter, self.mem, enterprise="SYN-MR",
                     user="u1", metric="sales_order_value")
        self.assertFalse(r2["provenance"]["analysis"]["reused"],
                         "changed knowledge must NOT reuse the cached "
                         "result")
        self.assertNotEqual(r2["data"]["total"], v1)
        h = self.mem.history(enterprise="SYN-MR", user="u1",
                             metric="sales_order_value")
        old = next(x for x in h if x["id"] == aid)
        self.assertEqual(old["status"], "invalidated")
        self.assertIn("amount_total",
                      old["invalidation_reason"] or "")
        # and the stale artifact is preserved as history, not deleted
        self.assertGreaterEqual(len(h), 2)

    def test_reuse_counter_and_history(self):
        analyze(self.adapter, self.mem, enterprise="SYN-MR",
                user="u1", metric="order_count")
        for _ in range(3):
            analyze(self.adapter, self.mem, enterprise="SYN-MR",
                    user="u1", metric="order_count")
        h = self.mem.history(enterprise="SYN-MR", user="u1",
                             metric="order_count")
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["reuse_count"], 3)

    def test_period_filter_is_part_of_identity(self):
        r1 = analyze(self.adapter, self.mem, enterprise="SYN-MR",
                     user="u1", metric="sales_order_value",
                     params={"date_from": "2025-01-01",
                             "date_to": "2025-01-31"})
        self.assertFalse(r1["provenance"]["analysis"]["reused"])
        r2 = analyze(self.adapter, self.mem, enterprise="SYN-MR",
                     user="u1", metric="sales_order_value",
                     params={"date_from": "2025-02-01",
                             "date_to": "2025-02-28"})
        self.assertFalse(
            r2["provenance"]["analysis"]["reused"],
            "different period = different analytical question")
        self.assertEqual(
            len(self.mem.history(enterprise="SYN-MR", user="u1",
                                 metric="sales_order_value")), 2)

    def test_refusals_are_not_poisonous_artifacts(self):
        # a governed refusal (period on dateless metric) computes
        # no_data; it may be stored but must never masquerade as a
        # value, and a later valid question is unaffected
        r = analyze(self.adapter, self.mem, enterprise="SYN-MR",
                    user="u1", metric="inventory_available_qty",
                    params={"date_from": "2025-01-01"})
        self.assertEqual(r["status"], "no_data")
        self.assertIn("refusal", r["data"])
        ok = analyze(self.adapter, self.mem, enterprise="SYN-MR",
                     user="u1", metric="inventory_available_qty")
        self.assertEqual(ok["status"], "ok")


if __name__ == "__main__":
    unittest.main()
