"""CD4-008 workflow tests: declarative-only plans, bounded execution,
immutable generation-stamped runs, definitions outliving results."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

from sophie.sources import registry
from sophie.storage.db import (SCHEMA_V1, SCHEMA_V2, SCHEMA_V3,
                               SCHEMA_V4, SCHEMA_V5, SCHEMA_V6,
                               SCHEMA_V7, SCHEMA_V8, SCHEMA_VERSION,
                               Store)
from sophie.sync import SyncEngine
from sophie.workflows import WorkflowError, get, list_workflows, run

REPO = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "SOPHiE", "scripts"))
from seed_workflows import seed  # noqa: E402

CORPUS = os.path.join(REPO, "SOPHiE", "synthetic", "corpus")
MAPPING = os.path.join(REPO, "SOPHiE", "synthetic", "mappings",
                       "mr_mappings.json")
EDDIE = os.path.join(REPO, "EDDiE", "bin", "eddie")
ENT = "SYN-MR"
FILES = ["ERP/Maestros/clientes_master.csv",
         "ERP/Maestros/proveedores_master.csv",
         "Ventas/ordenes_venta_2025.csv",
         "Compras/ordenes_compra_2025.csv"]


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sophie-wf-")
        cls.store = Store(os.path.join(cls.tmp, "fabric.db"))
        cls.store.con.execute("INSERT INTO enterprise(id,name) VALUES"
                              "(?,?)", (ENT, "MR"))
        cls.store.con.execute("INSERT INTO enterprise(id,name) VALUES"
                              "('SYN-OTHER','Other')")
        cls.store.con.commit()
        registry.register(cls.store, ENT,
                          {"source_key": "erp.csv", "name": "x",
                           "source_type": "csv_dataset"},
                          registered_by="human:admin")
        cls.staging = os.path.join(cls.tmp, "staging")
        for rel in FILES:
            dst = os.path.join(cls.staging, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(os.path.join(CORPUS, rel), dst)
        cls.eng = SyncEngine(cls.store, ENT, eddie_bin=EDDIE,
                             mapping_path=MAPPING,
                             work_root=os.path.join(cls.tmp, "sync"))
        cls.eng.register_delivery("erp.csv", "D1", seq=1, kind="full",
                                  staging_root=cls.staging,
                                  actor="human:admin")
        out = cls.eng.apply_delivery("erp.csv", "D1",
                                     staging_root=cls.staging)
        assert out["status"] == "applied", out
        seed(cls.store, ENT)

    @classmethod
    def tearDownClass(cls):
        cls.store.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _def(self, **over):
        d = {"workflow_id": "t.wf", "version": 1, "name": "t",
             "objective": "o",
             "plan": [{"step": "s1", "op": "dq_summary", "args": {}}]}
        d.update(over)
        return d

    # ---- registration gates ----
    def test_01_plan_may_only_use_allowlisted_ops(self):
        with self.assertRaises(WorkflowError) as cm:
            self._register(plan=[{"step": "s", "op": "exec",
                                  "args": {"cmd":
                                           "__import__('os').system('x')"}}])
        self.assertIn("allowlisted", str(cm.exception))
        with self.assertRaises(WorkflowError):
            self._register(plan=[{"step": "s", "op": "sql",
                                  "args": {"q": "DROP TABLE fact"}}])

    def test_02_param_schema_enforced_on_run(self):
        from sophie.workflows import register
        register(self.store, ENT, self._def(
            workflow_id="t.params",
            params_schema={"limit": {"type": "int", "min": 1, "max": 10},
                           "tag": {"type": "str", "required": True}}),
            actor="human:admin")
        with self.assertRaises(WorkflowError):
            run(self.store, ENT, "t.params", {"tag": 3},
                actor="human:a")
        with self.assertRaises(WorkflowError):
            run(self.store, ENT, "t.params", {"tag": "x",
                                              "limit": 99},
                actor="human:a")
        with self.assertRaises(WorkflowError):
            run(self.store, ENT, "t.params", {"tag": "x",
                                              "sneaky": 1},
                actor="human:a")

    def test_03_registration_accountable_and_unique(self):
        from sophie.workflows import register
        with self.assertRaises(WorkflowError):
            register(self.store, ENT, self._def(), actor="  ")
        register(self.store, ENT, self._def(workflow_id="t.dup"),
                 actor="human:a")
        with self.assertRaises(WorkflowError):
            register(self.store, ENT, self._def(workflow_id="t.dup"),
                     actor="human:a")   # same version refused
        # new version OK
        register(self.store, ENT,
                 self._def(workflow_id="t.dup", version=2),
                 actor="human:a")
        self.assertEqual(get(self.store, ENT, "t.dup")["version"], 2)

    # ---- execution ----
    def test_04_run_persists_generation_stamped_result(self):
        res = run(self.store, ENT, "data_quality_assessment",
                  {"severity": "high"}, actor="human:analyst")
        self.assertEqual(res["status"], "completed", res)
        self.assertEqual(res["generation"], 1)
        steps = res["result"]["steps"]
        self.assertIn("summary", steps)
        self.assertIn("high", steps)
        row = self.store.con.execute(
            "SELECT status, generation, triggered_by FROM workflow_run"
            " WHERE id=?", (res["run_id"],)).fetchone()
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["triggered_by"], "human:analyst")

    def test_05_workflow_outlives_generation_results(self):
        r1 = run(self.store, ENT, "data_quality_assessment",
                 {"severity": "high"}, actor="human:a")
        before = get(self.store, ENT, "data_quality_assessment")
        # new sync delivery -> generation 2
        with open(os.path.join(self.staging,
                               "Ventas/ordenes_venta_2025.csv"),
                  "a", encoding="utf-8") as f:
            f.write("SO-ZZZ998,2025-12-01,CUST-ZZZ8,PN-0002,2,"
                    "123.45,OPEN\n")
        self.eng.register_delivery("erp.csv", "D2", seq=2, kind="full",
                                   staging_root=self.staging,
                                   actor="human:admin")
        out = self.eng.apply_delivery("erp.csv", "D2",
                                      staging_root=self.staging)
        assert out["status"] == "applied", out
        after = get(self.store, ENT, "data_quality_assessment")
        self.assertEqual(before["version"],
                         after["version"])       # definition unchanged
        self.assertEqual(before["plan"], after["plan"])
        r2 = run(self.store, ENT, "data_quality_assessment",
                 {"severity": "high"}, actor="human:a")
        self.assertEqual(r2["generation"], 2)
        self.assertNotEqual(r2["run_id"], r1["run_id"])
        # old run still readable and unchanged (immutable history)
        old = self.store.con.execute(
            "SELECT generation FROM workflow_run WHERE id=?",
            (r1["run_id"],)).fetchone()
        self.assertEqual(old["generation"], 1)

    def test_06_runs_history_and_result_fetch(self):
        res = run(self.store, ENT, "purchasing_concentration",
                  {"date_from": "2025-01-01",
                   "date_to": "2025-12-31"}, actor="human:a")
        self.assertEqual(res["status"], "completed")
        hist = self.store.con.execute(
            "SELECT id FROM workflow_run WHERE workflow_id=?"
            " ORDER BY id",
            ("purchasing_concentration",)).fetchall()
        self.assertGreaterEqual(len(hist), 1)
        from sophie.workflows import get_run
        got = get_run(self.store, ENT, res["run_id"])
        self.assertEqual(got["status"], "completed")
        self.assertIn("po_value", got["result"]["steps"])

    def test_07_enterprise_isolation(self):
        self.assertEqual(list_workflows(self.store, "SYN-OTHER"), [])
        with self.assertRaises(WorkflowError):
            run(self.store, "SYN-OTHER", "data_quality_assessment",
                {}, actor="human:a")

    def test_08_api_surface(self):
        from sophie.query.api import QueryAPI
        api = QueryAPI(self.store, ENT)
        r = api.workflow_list()
        self.assertGreaterEqual(r["data"]["count"], 3)
        r2 = api.workflow_run(workflow_id="sales_execution_snapshot",
                              actor="human:a",
                              params={"date_from": "2025-01-01",
                                      "date_to": "2025-12-31",
                                      "gap_limit": 5})
        self.assertIn(r2["data"]["status"], ("completed", "partial"))
        r3 = api.workflow_runs(workflow_id="sales_execution_snapshot")
        self.assertGreaterEqual(len(r3["data"]["runs"]), 1)
        rid = r2["data"]["run_id"]
        r4 = api.workflow_result(run_id=rid)
        self.assertEqual(r4["status"], "ok")

    def test_09_v8_to_v9_migration(self):
        db = os.path.join(self.tmp, "v8.db")
        con = sqlite3.connect(db)
        con.executescript(SCHEMA_V1 + SCHEMA_V2 + SCHEMA_V3
                          + SCHEMA_V4 + SCHEMA_V5 + SCHEMA_V6
                          + SCHEMA_V7 + SCHEMA_V8)
        con.execute("PRAGMA user_version=8")
        con.execute("INSERT INTO meta(key,value) VALUES('keep','me')")
        con.commit()
        con.close()
        st = Store(db)
        self.assertEqual(
            st.con.execute("PRAGMA user_version").fetchone()[0],
            SCHEMA_VERSION)
        self.assertEqual(st.get_meta("keep"), "me")
        st.con.execute(
            "INSERT INTO workflow_def(enterprise_id,workflow_id,"
            "version,name,objective,params_schema_json,plan_json,"
            "coverage_requirements_json,metric_definitions_json,"
            "evidence_requirements_json,known_limitations_json,"
            "resource_limits_json,created_by,created_at)"
            " VALUES('E','w',1,'n','o','{}','[]','[]','[]','[]','[]',"
            "'{}','human:a','2026-01-01')")
        st.con.close()

    def _register(self, **over):
        from sophie.workflows import register
        register(self.store, ENT, self._def(**over), actor="human:a")


if __name__ == "__main__":
    unittest.main()
