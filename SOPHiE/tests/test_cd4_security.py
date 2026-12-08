"""CD4-016 security expansion: information leakage through
observability surfaces, cross-tenant isolation on every CD4 op,
injection into workflow/evidence/param surfaces."""
import json
import os
import shutil
import tempfile
import unittest

from sophie.memory.org import propose
from sophie.query.api import QueryAPI
from sophie.sources import registry
from sophie.storage.db import Store

ENT = "SYN-MR"
OTHER = "SYN-OTH"


class SecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sophie-sec4-")
        cls.store = Store(os.path.join(cls.tmp, "f.db"))
        cls.store.con.execute("INSERT INTO enterprise(id,name)"
                              " VALUES(?,?)", (ENT, "MR"))
        cls.store.con.execute("INSERT INTO enterprise(id,name)"
                              " VALUES(?,?)", (OTHER, "Other"))
        cls.store.con.commit()
        registry.register(cls.store, ENT, {"source_key": "s1",
                                           "name": "src one",
                                           "source_type":
                                               "csv_dataset"},
                          registered_by="human:admin")
        api = QueryAPI(cls.store, ENT)
        api.dq_assess()
        api.anomaly_scan()
        api.generations_list()          # emits nothing, must not crash
        cls.api = api
        cls.api_other = QueryAPI(cls.store, OTHER)

    @classmethod
    def tearDownClass(cls):
        cls.store.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---- leakage through operational surfaces ----
    def test_30_ops_status_no_secrets_or_paths(self):
        env = self.api.ops_status()
        self.assertEqual(env["status"], "ok")
        blob = json.dumps(env)
        for needle in ("-----BEGIN", "password", "secret",
                       "/home/", "sqlite:", ".db"):
            self.assertNotIn(needle, blob.lower(),
                             f"ops_status leaks {needle!r}")

    def test_31_ops_events_ids_only(self):
        env = self.api.ops_events(limit=50)
        blob = json.dumps(env).lower()
        self.assertNotIn("/home/", blob)
        self.assertNotIn("password", blob)
        for e in env["data"]["events"]:
            self.assertIn("kind", e)
            # details are bounded
            self.assertLessEqual(len(json.dumps(e)), 1200)

    def test_32_sync_deliveries_cross_tenant_isolation(self):
        env = self.api_other.sync_deliveries()
        self.assertEqual(env["status"], "ok")
        self.assertEqual(env["data"]["count"], 0)

    def test_33_memory_cross_tenant_isolation(self):
        propose(self.store, ENT, kind="business_definition",
                key="secret_def", title="margin rule",
                body={"rule": "gross margin excludes freight"},
                proposed_by="human:a")
        from sophie.memory.org import approve
        p = self.store.con.execute(
            "SELECT id FROM org_memory WHERE key='secret_def'"
            " AND enterprise_id=?", (ENT,)).fetchone()
        approve(self.store, ENT, p["id"], approved_by="human:admin")
        mine = self.api.memory_list()
        self.assertTrue(any(e["key"] == "secret_def"
                            for e in mine["data"]["entries"]))
        theirs = self.api_other.memory_list()
        self.assertEqual(theirs["data"]["entries"], [])
        self.assertEqual(theirs["data"].get("proposals", []), [])

    def test_34_evidence_probing_is_uniform(self):
        for bad in (999999, "999999 OR 1=1", -1, None,
                    "1;DROP TABLE evidence"):
            env = self.api.evidence(bad)
            self.assertIn(env["status"], ("no_data", "error"))
        # table intact
        self.assertEqual(self.api.evidence(999999)["status"],
                         "no_data")

    def test_35_anomaly_scan_other_enterprise_empty_not_error(self):
        env = self.api_other.anomaly_scan()
        self.assertIn(env["status"], ("ok", "no_data"))
        self.assertEqual(
            (env.get("data") or {}).get("anomalies_total", 0), 0)

    def test_36_generations_other_enterprise_no_data(self):
        env = self.api_other.generations_compare()
        self.assertEqual(env["status"], "no_data")
        env = self.api_other.generations_list()
        self.assertIn(env["status"], ("ok", "no_data"))
        self.assertEqual(
            (env.get("data") or {}).get("generations", []), [])

    def test_37_workflow_param_injection_bounded(self):
        wf = {"workflow_id": "sec_wf", "version": 1,
              "name": "security probe workflow",
              "title": "t", "objective": "o",
              "business_purpose": "p",
              "plan": [{"step": 1, "op": "view_customer_orders",
                        "args": {}}],
              "known_limitations": ["l"]}
        r = self.api.workflow_register(json.dumps(wf),
                                       actor="human:admin")
        self.assertEqual(r["status"], "ok")
        # run with a hostile parameter override attempt
        run = self.api.workflow_run("sec_wf", actor="human:admin",
                                    params={"metric":
                                            "rev; DROP TABLE fact"})
        self.assertIn(run["status"], ("ok", "error", "partial"))
        # facts still there or still zero; table must exist
        n = self.store.con.execute(
            "SELECT COUNT(*) FROM fact").fetchone()[0]
        self.assertIsInstance(n, int)

    def test_38_arbitrary_op_execution_impossible(self):
        from sophie.cli import ALLOWED_OPS
        wf = {"workflow_id": "evil2", "version": 1,
              "name": "evil", "title": "t",
              "objective": "o", "business_purpose": "p",
              "plan": [{"step": 1, "op": "os.system", "args": {}}],
              "known_limitations": ["l"]}
        env = self.api.workflow_register(json.dumps(wf),
                                         actor="human:admin")
        self.assertEqual(env["status"], "error")
        self.assertNotIn("os.system", ALLOWED_OPS)

    def test_39_status_reports_capabilities_not_promises(self):
        env = self.api.ops_status()
        d = env["data"]
        self.assertTrue(d.get("limitations"))
        blob = json.dumps(d).lower()
        # honest deflection, not a simulated provider status
        self.assertTrue(any("model-provider" in x.lower()
                            for x in d["limitations"]))
        self.assertIn("synthetic", blob)


if __name__ == "__main__":
    unittest.main()
