"""CD-002 §10: batched transport CLI tests (real CLI via subprocess)."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.base import CORPUS, PROJECT, REPORT

BIN = PROJECT / "bin" / "sophie"
MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"
ENT = "SYN-MR"


class BatchCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_batch_"))
        cls.db = cls.ws / "f.db"
        import os
        import subprocess
        subprocess.run(
            [str(BIN), "build", "--report", str(REPORT), "--corpus",
             str(CORPUS), "--mapping", str(MAPPING),
             "--db", str(cls.db), "--enterprise", ENT, "--quiet"],
            capture_output=True, timeout=600, check=False)
        cls.calls2 = json.dumps([
            {"op": "view_order_total",
             "args": {"sales_order_no": "SYN-SO-30250011"}},
            {"op": "view_customer_orders",
             "args": {"customer_id": "SYN-CLI-1000"}}])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.ws, ignore_errors=True)

    def sophie(self, *argv):
        import os
        import subprocess
        e = dict(os.environ)
        e.pop("SOPHIE_MODE", None)
        return subprocess.run([str(BIN), *map(str, argv)],
                              capture_output=True, text=True, timeout=180,
                              env=e, cwd=str(PROJECT))

    def test_two_ops_one_process(self):
        p = self.sophie("batch", "--json", "--db", self.db,
                        "--enterprise", ENT, "--calls", self.calls2)
        self.assertEqual(p.returncode, 0, p.stderr[:300])
        d = json.loads(p.stdout)
        self.assertTrue(d["ok"])
        kids = d["data"]["results"]
        self.assertEqual([k["operation"] for k in kids],
                         ["view_order_total", "view_customer_orders"])
        self.assertEqual(kids[0]["data"]["sales_order_no"],
                         "SYN-SO-30250011")
        self.assertEqual(len(kids[1]["data"]["orders"]), 29)

    def test_bad_op_isolated_not_side_door(self):
        calls = json.dumps([
            {"op": "arbitrary_sql", "args": {"q": "DROP TABLE entity"}},
            {"op": "view_order_total",
             "args": {"sales_order_no": "SYN-SO-30250011"}}])
        p = self.sophie("batch", "--json", "--db", self.db,
                        "--enterprise", ENT, "--calls", calls)
        self.assertEqual(p.returncode, 4)   # PARTIAL, not 0, not crash
        kids = json.loads(p.stdout)["data"]["results"]
        self.assertFalse(kids[0]["ok"])
        self.assertTrue("not on the allowlist" in kids[0]["error"]
                        or "unknown query operation" in kids[0]["error"],
                        kids[0]["error"])
        self.assertTrue(kids[1]["ok"])      # good call still executed

    def test_empty_and_oversized_and_malformed_rejected(self):
        for bad, why in [("[]", "empty"),
                         (json.dumps([{"op": "freshness"}] * 21), "huge"),
                         ("{not json", "malformed")]:
            p = self.sophie("batch", "--json", "--db", self.db,
                            "--enterprise", ENT, "--calls", bad)
            self.assertEqual(p.returncode, 3, f"{why}: {p.stderr[:200]}")

    def test_enterprise_scoping(self):
        p = self.sophie("batch", "--json", "--db", self.db,
                        "--enterprise", "SYN-OTHER", "--calls",
                        json.dumps([{"op": "coverage"}]))
        self.assertEqual(p.returncode, 0, p.stderr[:200])
        kids = json.loads(p.stdout)["data"]["results"]
        # unknown enterprise: identical no_data shape, existence hidden
        self.assertNotEqual(kids[0].get("status"), None)
