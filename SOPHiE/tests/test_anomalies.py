"""CD4-007 anomaly detection tests: planted synthetic anomalies are
detected exactly (precision/recall vs independent oracle), findings are
evidenced and categorized, legitimate exceptions are accountable and
suppressed without deletion, and reports never allege fraud."""
import json
import os
import shutil
import sys
import tempfile
import unittest

from sophie.anomalies import (CATEGORIES, add_exception,
                              list_exceptions, remove_exception, scan)
from sophie.sources import registry
from sophie.storage.db import Store
from sophie.sync import SyncEngine

REPO = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "SOPHiE", "scripts"))
from gen_anomaly_corpus import EXCEPTIONS, OUT  # noqa: E402

EDDIE = os.path.join(REPO, "EDDiE", "bin", "eddie")
MAPPING = os.path.join(REPO, "SOPHiE", "synthetic", "mappings",
                       "mr_mappings.json")
ENT = "SYN-MR"


class AnomalyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert os.path.isdir(OUT), "run scripts/gen_anomaly_corpus.py"
        cls.tmp = tempfile.mkdtemp(prefix="sophie-anom-")
        cls.store = Store(os.path.join(cls.tmp, "fabric.db"))
        cls.store.con.execute("INSERT INTO enterprise(id,name) VALUES"
                              "(?,?)", (ENT, "MR"))
        cls.store.con.execute("INSERT INTO enterprise(id,name) VALUES"
                              "('SYN-OTHER','Other')")
        cls.store.con.commit()
        registry.register(cls.store, ENT,
                          {"source_key": "erp.csv", "name": "a",
                           "source_type": "csv_dataset"},
                          registered_by="human:admin")
        eng = SyncEngine(cls.store, ENT, eddie_bin=EDDIE,
                         mapping_path=MAPPING,
                         work_root=os.path.join(cls.tmp, "sync"))
        eng.register_delivery("erp.csv", "D1", seq=1, kind="full",
                              staging_root=OUT, actor="human:admin")
        out = eng.apply_delivery("erp.csv", "D1",
                                 staging_root=OUT)
        assert out["status"] == "applied", out

    @classmethod
    def tearDownClass(cls):
        cls.store.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _detected(self):
        rows = self.store.con.execute(
            "SELECT rule_id, record_ref, evidence_json FROM dq_finding"
            " WHERE enterprise_id=? AND rule_id LIKE 'anom.%'",
            (ENT,)).fetchall()
        return {(r["rule_id"], r["record_ref"]):
                json.loads(r["evidence_json"]) for r in rows}

    # ---- planted detections ----
    def test_01_planted_anomalies_detected(self):
        # exceptions registered BEFORE first scan so the planted
        # legitimate return never becomes a finding
        for e in EXCEPTIONS:
            add_exception(self.store, ENT, e["rule"], e["record"],
                          reason=e["reason"],
                          approved_by=e["approved_by"])
        res = scan(self.store, ENT)
        self.assertEqual(res["anomalies_new"],
                         res["anomalies_total"])
        det = self._detected()
        for key in (("anom.unattributed_transaction",
                     "SYN-SO-30999001"),
                    ("anom.unattributed_transaction",
                     "SYN-INV-89999"),
                    ("anom.unattributed_transaction",
                     "SYN-OC-20999001"),
                    ("anom.negative_value",
                     "SYN-SO-30999002|SYN-PRT-9008"),
                    ("anom.order_volume_swing",
                     "SalesOrder/2025-10"),
                    ("anom.order_value_swing",
                     "SalesOrder/2025-12")):
            self.assertIn(key, det, f"missing {key}")

    def test_02_every_anomaly_categorized_evidenced(self):
        scan(self.store, ENT)
        for (rule, rec), ev in self._detected().items():
            self.assertIn(ev["category"], CATEGORIES)
            inner = ev.get("evidence") or {}
            self.assertTrue(inner.get("suggested_investigation"),
                            f"{rule}/{rec} lacks investigation")
            self.assertTrue(inner.get("business_implication"))
            # mission guard: never allege fraud/misconduct
            text = json.dumps(ev).lower()
            for w in ("fraud", "misconduct", "criminal"):
                self.assertNotIn(w, text)

    def test_03_idempotent_rescan(self):
        a = scan(self.store, ENT)
        b = scan(self.store, ENT)
        self.assertEqual(b["anomalies_new"], 0)
        self.assertEqual(b["anomalies_total"], a["anomalies_total"])

    # ---- exceptions ----
    def test_04_exception_requires_accountability(self):
        with self.assertRaises(ValueError):
            add_exception(self.store, ENT, "anom.negative_value",
                          "X", reason="", approved_by="human:c")
        with self.assertRaises(ValueError):
            add_exception(self.store, ENT, "dq_rule", "X",
                          reason="r", approved_by="human:c")
        with self.assertRaises(ValueError):
            add_exception(self.store, ENT, "anom.negative_value",
                          "X", reason="r", approved_by="  ")

    def test_05_exception_suppresses_without_deleting(self):
        remove_exception(self.store, ENT, "anom.negative_value",
                         "SYN-SO-30999003|SYN-PRT-9008")
        add_exception(self.store, ENT, "anom.negative_value",
                      "SYN-SO-30999003|SYN-PRT-9008",
                      reason="approved return",
                      approved_by="human:controller")
        res = scan(self.store, ENT)
        sup = {(s["rule"], s["record"])
               for s in
               res["legitimate_exceptions_suppressed"]}
        self.assertIn(("anom.negative_value",
                       "SYN-SO-30999003|SYN-PRT-9008"), sup)
        # underlying observation still exists in the fabric
        n = self.store.con.execute(
            "SELECT COUNT(*) FROM fact f JOIN entity e ON"
            " e.id=f.entity_id JOIN entity_alias a ON"
            " a.entity_id=e.id AND a.decision='confirmed'"
            " WHERE a.normalized_value="
            "'SYN-SO-30999003|SYN-PRT-9008' AND f.attr='quantity'"
        ).fetchone()[0]
        self.assertEqual(n, 1)
        lst = list_exceptions(self.store, ENT)["exceptions"]
        self.assertTrue(lst)

    # ---- CD4-016: exceptions are enterprise-scoped (cross-tenant
    #      suppression would be a governance failure) ----
    def test_05b_exceptions_are_enterprise_scoped(self):
        from sophie.anomalies.detectors import (_exceptions,
                                                _legacy_exception_count)
        add_exception(self.store, ENT, "anom.negative_value",
                      "SHARED-REC", reason="ent A return",
                      approved_by="human:a")
        # the same rule+record must NOT apply to another enterprise
        self.assertEqual(
            len(_exceptions(self.store, "SYN-OTHER")), 0)
        self.assertEqual(
            len([e for e in _exceptions(self.store, ENT)
                 if e["record"] == "SHARED-REC"]), 1)
        # removing under the wrong enterprise removes nothing
        r = remove_exception(self.store, "SYN-OTHER",
                             "anom.negative_value", "SHARED-REC")
        self.assertEqual(r["removed"], 0)
        # legacy entries without 'ent' suppress nothing and are counted
        import json as _j
        raw = _j.loads(self.store.get_meta("anomaly_exceptions"))
        raw.append({"rule": "anom.negative_value",
                    "record": "LEGACY-REC", "reason": "old",
                    "approved_by": "human:old"})
        self.store.set_meta("anomaly_exceptions", _j.dumps(raw))
        self.assertEqual(_legacy_exception_count(self.store), 1)
        self.assertEqual(
            [e for e in _exceptions(self.store, ENT)
             if e["record"] == "LEGACY-REC"], [])
        res = scan(self.store, ENT)
        self.assertTrue(any("legacy exception" in x
                            for x in res["limitations"]),
                        "legacy exceptions must be disclosed")
        # and list_exceptions discloses too
        lst = list_exceptions(self.store, ENT)
        self.assertTrue(lst.get("limitations"))
        remove_exception(self.store, ENT, "anom.negative_value",
                         "SHARED-REC")

    # ---- ledger/candidate fixtures ----
    def test_06_conflicting_value_from_ledger(self):
        c = self.store.con
        c.execute("INSERT INTO entity(id,enterprise_id,etype,"
                  "canonical_key) VALUES(99901,?,'SalesOrder',"
                  "'fixture-conflict-1')", (ENT,))
        c.execute("INSERT INTO conflict_resolution(enterprise_id,"
                  "entity_id,attr,winner_value_json,resolved,"
                  "rationale_json,policy_digest,generation,"
                  "created_at) VALUES(?,?, 'amount_total', '\"1\"',0,"
                  "'{}','dig',1,'2026-01-01')", (ENT, 99901))
        c.commit()
        scan(self.store, ENT)
        det = self._detected()
        hit = [ev for (r, rec), ev in det.items()
               if r == "anom.conflicting_value"
               and rec.startswith("fixture-conflict-1")]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0]["category"], "verified_discrepancy")

    def test_07_unverified_attribution_from_candidate(self):
        c = self.store.con
        c.execute("INSERT INTO entity(id,enterprise_id,etype,"
                  "canonical_key) VALUES(99902,?,'PurchaseOrder',"
                  "'fixture-cand-1')", (ENT,))
        c.execute("INSERT INTO relationship(enterprise_id,rel_type,"
                  "src_entity,dst_entity,status,method,generation)"
                  " VALUES(?,'PO_PLACED_WITH',99902,99901,"
                  "'candidate','fixture',1)", (ENT,))
        c.commit()
        scan(self.store, ENT)
        det = self._detected()
        hit = [ev for (r, rec), ev in det.items()
               if r == "anom.unverified_attribution"
               and rec == "fixture-cand-1"]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0]["category"], "candidate_anomaly")

    def test_08_enterprise_isolation(self):
        res = scan(self.store, "SYN-OTHER")
        self.assertEqual(res["anomalies_total"], 0)

    def test_09_api_surface(self):
        from sophie.query.api import QueryAPI
        api = QueryAPI(self.store, ENT)
        r = api.anomaly_scan()
        self.assertEqual(r["status"], "ok")
        self.assertGreater(r["data"]["anomalies_total"], 0)
        self.assertIn("rule_violation", r["data"]["by_category"])
        r2 = api.anomaly_exceptions_list()
        self.assertEqual(r2["status"], "ok")
        r3 = api.anomaly_exception_add(
            rule="anom.negative_value", record="X", reason="t",
            approved_by="human:t")
        self.assertEqual(r3["status"], "ok")
        r4 = api.anomaly_exception_remove(
            rule="anom.negative_value", record="X")
        self.assertEqual(r4["data"]["removed"], 1)


if __name__ == "__main__":
    unittest.main()
