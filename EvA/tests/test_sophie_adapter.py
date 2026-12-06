"""SOPHiE adapter contract + integration tests (EVA-004).

Negative tests use an injected runner (no subprocess); positive tests run
the REAL SOPHiE CLI against a freshly built synthetic fabric (setUpClass,
built once per module, non-destructive scratch workspace).
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eva.errors import (ContractViolation, SecurityRefusal, ToolNotAllowed,
                        TransportError, UsageError)
from eva.tools.sophie_adapter import SophieAdapter, SophieConfig

SOPHIE = Path(__file__).resolve().parents[2] / "SOPHiE"  # canonical sibling in glinx.ai
CORPUS = SOPHIE / "synthetic" / "corpus"
REPORT = SOPHIE / "synthetic" / "eddie_discovery" / "eddie_report_corpus.json"
MAPPING = SOPHIE / "synthetic" / "mappings" / "mr_mappings.json"
ENV_DB = os.environ.get("EVA_TEST_DB")


def _env(**over):
    base = {
        "ok": True, "operation": "capabilities", "status": "ok",
        "data": {"engine": "sophie", "operations": ["list_entities"],
                 "limits": {}, "arbitrary_sql": False},
        "limitations": [],
        "provenance": {"generation": 1, "snapshot": {"id": 1}},
    }
    base.update(over)
    return base


def _runner(payload: str, rc: int = 0):
    def run(argv, cwd, timeout):
        return rc, payload, ""
    return run


class ContractNegativeTests(unittest.TestCase):
    def _adapter(self, payload, rc=0):
        cfg = SophieConfig(sophie_root=SOPHIE, db=Path(__file__),
                           enterprise="SYN-MR")
        return SophieAdapter(cfg, runner=_runner(payload, rc))

    def test_non_json_rejected(self):
        a = self._adapter("not json at all")
        with self.assertRaises(ContractViolation):
            a.capabilities()

    def test_missing_status_rejected(self):
        env = _env()
        del env["status"]
        a = self._adapter(json.dumps(env))
        with self.assertRaises(ContractViolation):
            a.capabilities()

    def test_operation_mismatch_rejected(self):
        a = self._adapter(json.dumps(_env(operation="evil_op")))
        with self.assertRaises(ContractViolation):
            a.capabilities()

    def test_bad_status_enum_rejected(self):
        a = self._adapter(json.dumps(_env(status="probably_fine")))
        with self.assertRaises(ContractViolation):
            a.capabilities()

    def test_ok_with_null_data_rejected(self):
        a = self._adapter(json.dumps(_env(data=None)))
        with self.assertRaises(ContractViolation):
            a.capabilities()

    def test_missing_declared_data_key_rejected(self):
        env = _env()
        del env["data"]["operations"]
        a = self._adapter(json.dumps(env))
        with self.assertRaises(ContractViolation):
            a.capabilities()

    def test_provenance_required(self):
        env = _env()
        env["provenance"] = {}
        a = self._adapter(json.dumps(env))
        with self.assertRaises(ContractViolation):
            a.capabilities()

    def test_security_exit_maps_to_refusal(self):
        a = self._adapter(json.dumps(_env()), rc=5)
        with self.assertRaises(SecurityRefusal):
            a.capabilities()

    def test_unexpected_exit_is_transport_error(self):
        a = self._adapter("", rc=1)
        with self.assertRaises(TransportError):
            a.capabilities()

    def test_allowlist_rejects_unknown_op(self):
        a = self._adapter(json.dumps(_env()))
        with self.assertRaises(ToolNotAllowed):
            a.call("arbitrary_sql", {"q": "DROP TABLE fact"})

    def test_param_bounds_fail_fast(self):
        a = self._adapter(json.dumps(_env()))
        with self.assertRaises(UsageError):
            a.traverse(1, depth=9)
        with self.assertRaises(UsageError):
            a.list_entities(limit=100_000)
        with self.assertRaises(UsageError):
            a.traverse(1, direction="sideways")
        with self.assertRaises(UsageError):
            a.call("get_entity", {"bogus": 1})

    def test_partial_flag(self):
        a = self._adapter(json.dumps(_env()), rc=4)
        env = a.capabilities()
        self.assertTrue(env["_partial"])
        self.assertEqual(env["status"], "ok")


@unittest.skipUnless(ENV_DB or CORPUS.is_dir() and REPORT.is_file(),
                     "SOPHiE synthetic corpus unavailable")
class LiveIntegrationTests(unittest.TestCase):
    """Real subprocess CLI against a freshly built fabric."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(
            dir=os.path.expanduser("~/.hermes/cache/scratch"))
        db = Path(ENV_DB) if ENV_DB else Path(cls._tmp.name) / "fabric.db"
        if not db.exists():
            r = subprocess.run(
                ["bin/sophie", "build", "--report",
                 str(REPORT), "--corpus", str(CORPUS), "--mapping",
                 str(MAPPING), "--db", str(db), "--enterprise", "SYN-MR",
                 "--quiet"], cwd=SOPHIE, capture_output=True, text=True,
                timeout=300)
            if r.returncode not in (0, 4):
                raise RuntimeError(f"fabric build failed rc={r.returncode}")
        cls.adapter = SophieAdapter(
            SophieConfig(sophie_root=SOPHIE, db=db, enterprise="SYN-MR"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_capabilities(self):
        env = self.adapter.capabilities()
        self.assertFalse(env["data"]["arbitrary_sql"])
        self.assertIn("view_order_total", env["data"]["operations"])

    def test_customer_orders_view_matches_anchor(self):
        env = self.adapter.view_customer_orders("SYN-CLI-1000")
        self.assertEqual(env["status"], "ok")
        self.assertEqual(len(env["data"]["orders"]), 29,
                         "independent anchor: SYN-CLI-1000 has 29 orders")

    def test_order_total_is_decimal_string_with_method(self):
        env = self.adapter.view_customer_orders("SYN-CLI-1000")
        so = env["data"]["orders"][0]["sales_order_no"]
        tot = self.adapter.view_order_total(so)
        self.assertEqual(tot["status"], "ok")
        d = tot["data"]
        self.assertIsInstance(d["calculation"], str)
        self.assertTrue(d["matches_header"])
        from decimal import Decimal
        Decimal(d["recomputed_total"])  # parses as decimal

    def test_no_data_never_zero(self):
        env = self.adapter.view_customer_orders("SYN-CLI-99999")
        self.assertEqual(env["status"], "no_data")
        self.assertIsNone(env["data"])
        self.assertTrue(any("invented" in l or "not" in l
                            for l in env["limitations"]))

    def test_evidence_round_trip(self):
        # pull an evidence id from a customer order graph walk
        ent = self.adapter.resolve_source_identifier(
            "ERP-CSV", "Customer:ERP", "SYN-CLI-1000")
        self.assertEqual(ent["status"], "ok")
        eid = ent["data"]["canonical_entity_id"]
        tr = self.adapter.traverse(eid, direction="in", depth=1, limit=5)
        self.assertEqual(tr["status"], "ok")
        edges = tr["data"]["edges"]
        self.assertTrue(edges)
        ev_id = edges[0]["evidence_id"]
        ev = self.adapter.evidence(ev_id)
        self.assertEqual(ev["status"], "ok")
        self.assertEqual(ev["data"]["enterprise_id"], "SYN-MR")
        self.assertIn("rel_path", ev["data"])

    def test_cross_enterprise_no_data_no_oracle(self):
        other = SophieAdapter(SophieConfig(
            sophie_root=SOPHIE, db=self.adapter.cfg.db,
            enterprise="SYN-OTHER-TENANT"))
        env = other.view_customer_orders("SYN-CLI-1000")
        mine = self.adapter.view_customer_orders("SYN-CLI-1000")
        self.assertEqual(env["status"], "no_data")
        self.assertEqual(mine["status"], "ok")

    def test_freshness_always_declares_static_export(self):
        env = self.adapter.freshness()
        self.assertTrue(any("static" in l for l in env["limitations"]))


if __name__ == "__main__":
    unittest.main()
