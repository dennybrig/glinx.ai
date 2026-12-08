"""CD4-005 dependency-aware maintenance tests: impact closure over real
provenance, generation-aware staleness, non-destructive invalidation."""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from sophie.dependencies import (current_generation, impact_of_paths,
                                 invalidate_for_paths,
                                 stale_artifacts_active)
from sophie.sources import registry
from sophie.storage.db import (SCHEMA_V1, SCHEMA_V2, SCHEMA_V3, SCHEMA_V4,
                               SCHEMA_V5, SCHEMA_V6, SCHEMA_VERSION, Store)
from sophie.sync import SyncEngine

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
CORPUS = os.path.join(REPO, "SOPHiE", "synthetic", "corpus")
MAPPING = os.path.join(REPO, "SOPHiE", "synthetic", "mappings",
                       "mr_mappings.json")
EDDIE = os.path.join(REPO, "EDDiE", "bin", "eddie")
ENT = "SYN-MR"
SALES = "Ventas/ordenes_venta_2025.csv"
FILES = ["ERP/Maestros/clientes_master.csv",
         "ERP/Maestros/proveedores_master.csv",
         SALES,
         "Compras/ordenes_compra_2025.csv"]


class ImpactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sophie-deps-")
        cls.store = Store(os.path.join(cls.tmp, "fabric.db"))
        cls.store.con.execute("INSERT INTO enterprise(id,name) VALUES(?,?)",
                              (ENT, "MR"))
        cls.store.con.commit()
        registry.register(cls.store, ENT,
                          {"source_key": "erp.sales.csv",
                           "name": "x", "source_type": "csv_dataset"},
                          registered_by="human:admin")
        staging = os.path.join(cls.tmp, "staging")
        for rel in FILES:
            dst = os.path.join(staging, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(os.path.join(CORPUS, rel), dst)
        eng = SyncEngine(cls.store, ENT, eddie_bin=EDDIE,
                         mapping_path=MAPPING,
                         work_root=os.path.join(cls.tmp, "syncroot"))
        eng.register_delivery("erp.sales.csv", "D1", seq=1, kind="full",
                              staging_root=staging, actor="human:admin")
        out = eng.apply_delivery("erp.sales.csv", "D1",
                                 staging_root=staging)
        assert out["status"] == "applied", out
        cls.gen = current_generation(cls.store.con)
        cls.staging = staging

    @classmethod
    def tearDownClass(cls):
        cls.store.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_01_impact_closure_over_real_provenance(self):
        imp = impact_of_paths(self.store, ENT, [SALES])
        self.assertGreaterEqual(imp["datasets"]["count"], 1)
        self.assertGreater(imp["evidence"]["count"], 0)
        self.assertGreater(imp["facts_current"], 0)
        self.assertGreater(imp["entities"]["count"], 0)
        # sales orders link customers -> relationships exist and are
        # reachable from the changed dataset
        self.assertGreater(imp["relationships"]["count"], 0)
        self.assertTrue(any("over-approximat" in s.lower()
                            for s in imp["limitations"]))

    def test_02_unknown_path_is_honest(self):
        imp = impact_of_paths(self.store, ENT, ["nope/nothere.csv"])
        self.assertEqual(imp["datasets"]["count"], 0)
        self.assertEqual(imp["evidence"]["count"], 0)
        self.assertEqual(imp["facts_current"], 0)

    def test_03_stale_without_artifact_store(self):
        s = stale_artifacts_active(self.store, ENT)
        self.assertEqual(s["count"], 0)
        self.assertIn("artifact", s["note"])

    def _attach_fake_artifacts(self):
        self.store.con.execute(
            "CREATE TABLE artifacts(id TEXT PRIMARY KEY,"
            " enterprise TEXT, user TEXT, metric TEXT, snapshot_json"
            " TEXT, status TEXT DEFAULT 'active', invalidated_at TEXT,"
            " invalidation_reason TEXT)")
        self.store.con.execute(
            "INSERT INTO artifacts(id,enterprise,user,metric,"
            "snapshot_json) VALUES('A1',?, 'u','m',?)",
            (ENT, json.dumps({"generation": self.gen - 1})))
        self.store.con.execute(
            "INSERT INTO artifacts(id,enterprise,user,metric,"
            "snapshot_json) VALUES('A2',?, 'u','m',?)",
            (ENT, json.dumps({"generation": self.gen})))
        self.store.con.commit()

    def test_04_staleness_and_invalidation(self):
        self._attach_fake_artifacts()
        s = stale_artifacts_active(self.store, ENT)
        ids = [x["id"] for x in s["items"]]
        self.assertIn("A1", ids)        # older generation -> stale
        self.assertNotIn("A2", ids)     # current generation -> valid
        res = invalidate_for_paths(self.store, ENT, [SALES],
                                   actor="human:admin")
        self.assertTrue(res["recorded"])
        self.assertEqual(res["artifacts_invalidated"], 1)
        row = self.store.con.execute(
            "SELECT status, invalidation_reason FROM artifacts"
            " WHERE id='A1'").fetchone()
        self.assertEqual(row["status"], "invalidated")
        cur = self.store.con.execute(
            "SELECT status FROM artifacts WHERE id='A2'").fetchone()
        self.assertEqual(cur["status"], "active")   # NOT touched
        ev = self.store.con.execute(
            "SELECT cause, paths_json, actor FROM invalidation_event"
            " ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(ev["cause"], "source_change")
        self.assertIn(SALES, json.loads(ev["paths_json"]))
        self.assertEqual(ev["actor"], "human:admin")

    def test_05_invalidation_requires_actor(self):
        with self.assertRaises(ValueError):
            invalidate_for_paths(self.store, ENT, [SALES], actor="  ")

    def test_06_api_surface(self):
        from sophie.query.api import QueryAPI
        api = QueryAPI(self.store, ENT)
        r = api.impact_analysis(paths=SALES)
        self.assertEqual(r["status"], "ok")
        self.assertGreater(
            r["data"]["impact"]["evidence"]["count"], 0)
        r2 = api.invalidate_affected(paths=[SALES], actor="human:admin")
        self.assertEqual(r2["status"], "ok")
        self.assertTrue(r2["data"]["recorded"])

    def test_07_v6_to_v7_migration(self):
        db = os.path.join(self.tmp, "v6.db")
        con = sqlite3.connect(db)
        con.executescript(SCHEMA_V1 + SCHEMA_V2 + SCHEMA_V3 + SCHEMA_V4
                          + SCHEMA_V5 + SCHEMA_V6)
        con.execute("PRAGMA user_version=6")
        con.execute("INSERT INTO meta(key,value) VALUES('keep','me')")
        con.commit()
        con.close()
        st = Store(db)
        self.assertEqual(
            st.con.execute("PRAGMA user_version").fetchone()[0],
            SCHEMA_VERSION)
        self.assertEqual(st.get_meta("keep"), "me")
        st.con.execute(
            "INSERT INTO invalidation_event(enterprise_id,cause,"
            "paths_json,detail_json,generation,actor,created_at)"
            " VALUES('E','x','[]','{}',1,'human:a','2026-01-01')")
        st.con.close()


if __name__ == "__main__":
    unittest.main()
