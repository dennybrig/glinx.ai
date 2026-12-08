"""CD4-009 longitudinal tests: point-in-time reconstruction, honest
activity-vs-coverage-vs-unknown classification, value changes and
retractions between committed generations."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

from sophie.knowledge.longitudinal import (LongitudinalError,
                                           compare, generations_list)
from sophie.sources import registry
from sophie.storage.db import (SCHEMA_V1, SCHEMA_V2, SCHEMA_V3,
                               SCHEMA_V4, SCHEMA_V5, SCHEMA_V6,
                               SCHEMA_V7, SCHEMA_V8, SCHEMA_V9,
                               SCHEMA_VERSION, Store)
from sophie.sync import SyncEngine

REPO = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
CORPUS = os.path.join(REPO, "SOPHiE", "synthetic", "corpus")
MAPPING = os.path.join(REPO, "SOPHiE", "synthetic", "mappings",
                       "mr_mappings.json")
EDDIE = os.path.join(REPO, "EDDiE", "bin", "eddie")
ENT = "SYN-MR"
FILES = ["ERP/Maestros/clientes_master.csv",
         "ERP/Maestros/proveedores_master.csv",
         "Ventas/ordenes_venta_2025.csv",
         "Compras/ordenes_compra_2025.csv"]


class LongitudinalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sophie-long-")
        cls.store = Store(os.path.join(cls.tmp, "fabric.db"))
        cls.store.con.execute("INSERT INTO enterprise(id,name) VALUES"
                              "(?,?)", (ENT, "MR"))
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
        cls._deliver("D1", 1)

    @classmethod
    def _deliver(cls, did, seq):
        cls.eng.register_delivery("erp.csv", did, seq=seq,
                                  kind="full",
                                  staging_root=cls.staging,
                                  actor="human:admin")
        out = cls.eng.apply_delivery("erp.csv", did,
                                     staging_root=cls.staging)
        assert out["status"] == "applied", out

    # ---- generation 2: one new activity, one late history, one
    #      value change, one retraction (test_10 runs first by order)

    def test_10_second_generation(self):
        so = os.path.join(self.staging, "Ventas/ordenes_venta_2025.csv")
        with open(so, encoding="utf-8") as f:
            lines = f.read().splitlines()
        hdr = lines[0]
        body = lines[1:]
        out = []
        for ln in body:
            # value change: bump SYN-SO-30250001 amount
            if ln.startswith("SYN-SO-30250001,"):
                parts = ln.split(",")
                parts[5] = "999999.0"
                ln = ",".join(parts)
            # retraction: drop SYN-SO-30250002 entirely (full snapshot)
            if ln.startswith("SYN-SO-30250002,"):
                continue
            out.append(ln)
        out.append("SYN-SO-30999101,SYN-CLI-1007,2099-01-05,"
                   "SYN-PRT-9008,4,4000.0,ABIERTO")   # future: NEW
        out.append("SYN-SO-30999102,SYN-CLI-1007,2025-01-10,"
                   "SYN-PRT-9008,5,5000.0,FACTURADO")  # backdated
        with open(so, "w", encoding="utf-8", newline="") as f:
            f.write(hdr + "\r\n" + "\r\n".join(out) + "\r\n")
        self._deliver("D2", 2)

    def test_20_generations_list(self):
        g = generations_list(self.store, ENT)
        gens = [x["generation"] for x in g["generations"]]
        self.assertIn(1, gens)
        self.assertIn(2, gens)   # test_10 ran first (ordered)
        g2 = next(x for x in g["generations"]
                  if x["generation"] == 2)
        self.assertTrue(g2["deliveries"])
        self.assertGreater(g2["facts_created"], 0)

    def test_30_compare_classifies_honestly(self):
        r = compare(self.store, ENT)
        self.assertEqual(r["generation_a"], 1)
        self.assertEqual(r["generation_b"], 2)
        cls_ = r["classification"]
        self.assertGreaterEqual(cls_["new_business_activity"], 1)
        self.assertGreaterEqual(cls_["late_arriving_history"], 1)
        # backdated row must NEVER be counted as new activity
        recs_new = {a["record"] for a in r["added_detail"]
                    if a["classification"] == "new_business_activity"}
        recs_late = {a["record"] for a in r["added_detail"]
                     if a["classification"] == "late_arriving_history"}
        self.assertIn("SYN-SO-30999101", recs_new)
        self.assertIn("SYN-SO-30999102", recs_late)
        self.assertNotIn("SYN-SO-30999102", recs_new)

    def test_31_value_change_and_retraction(self):
        r = compare(self.store, ENT)
        vc = {(v["record"], v["attr"])
              for v in r["value_changes"]}
        self.assertIn(("SYN-SO-30250001", "amount_total"), vc)
        rem = {(v["record"], v["attr"])
               for v in r["removed_detail"]}
        self.assertTrue(any(rec == "SYN-SO-30250002"
                            for rec, _ in rem),
                        f"retraction missing: {sorted(rem)[:5]}")
        # SYN-SO-30250002 entity (3 attrs) + its SalesOrderLine (3)
        self.assertEqual(r["facts"]["removed_retracted"], 6)

    def test_32_deliveries_and_limitations(self):
        r = compare(self.store, ENT)
        self.assertIn("D2", {d["delivery_id"]
                             for d in r["deliveries"]})
        self.assertTrue(any("effective" in x for x in
                            r["limitations"]))
        self.assertTrue(any("coverage" in x for x in
                            r["limitations"]))

    def test_40_validation(self):
        with self.assertRaises(LongitudinalError):
            compare(self.store, ENT, 2, 1)
        with self.assertRaises(LongitudinalError):
            compare(self.store, ENT, 1, 99)

    def test_41_single_generation_refuses(self):
        from sophie.query.api import QueryAPI
        tmp = tempfile.mkdtemp(prefix="sophie-long1-")
        try:
            st = Store(os.path.join(tmp, "f.db"))
            st.con.execute("INSERT INTO enterprise(id,name) VALUES"
                           "(?,?)", (ENT, "MR"))
            st.con.execute("INSERT INTO knowledge_generation(stage,"
                           "generation,status,started_at) VALUES"
                           "('build',1,'committed','2026-01-01')")
            st.con.commit()
            with self.assertRaises(LongitudinalError):
                compare(st, ENT)
            # API surface: absence of a comparable pair is no_data
            # (complete answer), not a hard error.
            env = QueryAPI(st, ENT).generations_compare()
            self.assertEqual(env["status"], "no_data")
            self.assertIn("no_comparison", env["data"])
            self.assertEqual(env["data"]["committed_generations"], [1])
            st.con.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_50_api_surface(self):
        from sophie.query.api import QueryAPI
        api = QueryAPI(self.store, ENT)
        r = api.generations_list()
        self.assertEqual(r["status"], "ok")
        self.assertGreaterEqual(r["data"]["count"], 2)
        r2 = api.generations_compare()
        self.assertEqual(r2["status"], "ok")
        self.assertEqual(r2["data"]["generation_b"], 2)
        r3 = api.generations_compare(generation_a=2,
                                     generation_b=1)
        self.assertEqual(r3["status"], "error")

    def test_60_v9_to_v10_migration(self):
        db = os.path.join(self.tmp, "v9.db")
        con = sqlite3.connect(db)
        con.executescript(SCHEMA_V1 + SCHEMA_V2 + SCHEMA_V3
                          + SCHEMA_V4 + SCHEMA_V5 + SCHEMA_V6
                          + SCHEMA_V7 + SCHEMA_V8 + SCHEMA_V9)
        con.execute("PRAGMA user_version=9")
        con.execute("INSERT INTO meta(key,value) VALUES('keep','me')")
        con.commit()
        con.close()
        st = Store(db)
        self.assertEqual(
            st.con.execute("PRAGMA user_version").fetchone()[0],
            SCHEMA_VERSION)
        self.assertEqual(st.get_meta("keep"), "me")
        cols = {r[1] for r in st.con.execute(
            "PRAGMA table_info(fact)")}
        self.assertIn("retracted_at_generation", cols)
        cols = {r[1] for r in st.con.execute(
            "PRAGMA table_info(relationship)")}
        self.assertIn("retracted_at_generation", cols)
        st.con.close()


if __name__ == "__main__":
    unittest.main()
