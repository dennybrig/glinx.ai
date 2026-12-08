"""CD4-004 synchronization tests: idempotency, ordering, partial vs
full semantics, recovery, and source gating — over a real EDDiE
discovery pipeline and the real SOPHiE builder, on a 4-CSV synthetic
fixture corpus.

Tests run in alphabetical order against ONE fabric (multi-generation
by design: gen comparison is the point).
"""
import json
import os
import shutil
import tempfile
import unittest

from sophie.storage.db import Store
from sophie.sources import registry
from sophie.sync import SyncEngine

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))            # monorepo root
CORPUS = os.path.join(REPO, "SOPHiE", "synthetic", "corpus")
MAPPING = os.path.join(REPO, "SOPHiE", "synthetic",
                       "mappings", "mr_mappings.json")
EDDIE = os.path.join(REPO, "EDDiE", "bin", "eddie")
ENT = "SYN-MR"

FIXTURE_FILES = [
    "ERP/Maestros/clientes_master.csv",
    "ERP/Maestros/proveedores_master.csv",
    "Ventas/ordenes_venta_2025.csv",
    "Compras/ordenes_compra_2025.csv",
]


def make_staging(root: str, files=FIXTURE_FILES) -> str:
    staging = os.path.join(root, "staging")
    if os.path.exists(staging):
        shutil.rmtree(staging)
    for rel in files:
        src = os.path.join(CORPUS, rel)
        dst = os.path.join(staging, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    return staging


class SyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sophie-sync-")
        cls.db = os.path.join(cls.tmp, "fabric.db")
        cls.store = Store(cls.db)
        cls.store.con.execute(
            "INSERT INTO enterprise(id,name) VALUES(?,?)", (ENT, "MR"))
        cls.store.con.commit()
        cls.engine = SyncEngine(cls.store, ENT, eddie_bin=EDDIE,
                                mapping_path=MAPPING,
                                work_root=os.path.join(cls.tmp, "syncroot"))
        registry.register(cls.store, ENT,
                          {"source_key": "erp.sales.csv",
                           "name": "ERP sales CSVs",
                           "source_type": "csv_dataset"},
                          registered_by="human:admin")
        registry.register(cls.store, ENT,
                          {"source_key": "erp.other.csv",
                           "name": "Other CSVs",
                           "source_type": "csv_dataset"},
                          registered_by="human:admin")
        cls.gen_before = cls._gen()
        cls.staging = make_staging(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        cls.store.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # helpers ---------------------------------------------------------
    @classmethod
    def _gen(cls):
        r = cls.store.con.execute(
            "SELECT MAX(generation) m FROM knowledge_generation"
            " WHERE stage='build' AND status='committed'").fetchone()
        return r["m"] or 0

    @classmethod
    def _fact_count(cls):
        return cls.store.con.execute(
            "SELECT COUNT(*) n FROM fact WHERE enterprise_id=?"
            " AND status='current'", (ENT,)).fetchone()["n"]

    def _register(self, source, delivery, seq, kind, staging):
        return self.engine.register_delivery(
            source, delivery, seq=seq, kind=kind, staging_root=staging,
            actor="human:admin")

    # 01: plan is measured, not assumed --------------------------------
    def test_01_full_delivery_plans_all_new(self):
        res = self._register("erp.sales.csv", "D1", 1, "full", self.staging)
        self.assertEqual(res["status"], "ok")
        plan = res["plan"]
        self.assertEqual(plan["new"]["count"], 4)
        self.assertEqual(plan["unchanged"]["count"], 0)
        self.assertTrue(plan["changed"])

    # 02: apply builds a generation ------------------------------------
    def test_02_apply_publishes_generation(self):
        res = self.engine.apply_delivery("erp.sales.csv", "D1",
                                         staging_root=self.staging)
        self.assertEqual(res["status"], "applied", res)
        self.assertIsNotNone(res["generation"])
        self.assertGreater(res["generation"], 0)
        self.assertGreater(self._fact_count(), 0)
        n = self.store.con.execute(
            "SELECT COUNT(*) n FROM sync_file_state WHERE enterprise_id=?"
            " AND source_key='erp.sales.csv' AND status='present'",
            (ENT,)).fetchone()["n"]
        self.assertEqual(n, 4)
        src = registry.get(self.store, ENT, "erp.sales.csv")
        self.assertIsNotNone(src["last_sync_at"])

    # 03: duplicate delivery replays; no second generation --------------
    def test_03_duplicate_delivery_is_replay(self):
        reg = self._register("erp.sales.csv", "D1", 1, "full", self.staging)
        self.assertEqual(reg["status"], "replayed")
        res = self.engine.apply_delivery("erp.sales.csv", "D1",
                                         staging_root=self.staging)
        self.assertEqual(res["status"], "replayed")
        self.assertEqual(res["report"]["generation"], self._gen())

    # 04: unchanged re-delivery creates NO generation -------------------
    def test_04_unchanged_delivery_no_generation(self):
        g = self._gen()
        staging2 = make_staging(self.tmp + "/s2")
        res = self._register("erp.sales.csv", "D2", 2, "full", staging2)
        self.assertEqual(res["delivery_status"], "no_change")
        self.assertEqual(res["plan"]["unchanged"]["count"], 4)
        out = self.engine.apply_delivery("erp.sales.csv", "D2",
                                         staging_root=staging2)
        self.assertEqual(out["status"], "no_change")
        self.assertEqual(self._gen(), g)

    # 05: modified file -> only it is re-planned, new generation --------
    def test_05_modified_file_new_generation(self):
        g = self._gen()
        staging3 = make_staging(self.tmp + "/s3")
        with open(os.path.join(staging3, FIXTURE_FILES[2]),
                  "a", encoding="utf-8") as f:
            f.write("SO-ZZZ999,2025-11-30,CUST-ZZZ9,PN-0001,1,"
                    "999.00,OPEN\n")
        res = self._register("erp.sales.csv", "D3", 3, "full", staging3)
        plan = res["plan"]
        self.assertEqual(plan["new"]["count"], 0)
        self.assertEqual(plan["modified"]["items"],
                         ["Ventas/ordenes_venta_2025.csv"])
        self.assertEqual(plan["unchanged"]["count"], 3)
        out = self.engine.apply_delivery("erp.sales.csv", "D3",
                                         staging_root=staging3)
        self.assertEqual(out["status"], "applied")
        self.assertGreater(out["generation"], g)
        rows = self.store.con.execute(
            "SELECT COUNT(*) n FROM entity WHERE enterprise_id=?",
            (ENT,)).fetchone()["n"]
        self.assertGreater(rows, 0)

    # 06: partial delivery never deletes --------------------------------
    def test_06_partial_does_not_infer_deletion(self):
        partial = os.path.join(self.tmp, "partial")
        if os.path.exists(partial):
            shutil.rmtree(partial)
        rel = FIXTURE_FILES[2]
        os.makedirs(os.path.dirname(os.path.join(partial, rel)),
                    exist_ok=True)
        # take the file FROM THE CURRENT MIRROR so digests match and the
        # only question left is what absence means
        shutil.copy2(os.path.join(self.engine._mirror("erp.sales.csv"), rel),
                     os.path.join(partial, rel))
        res = self._register("erp.sales.csv", "D4", 4, "partial", partial)
        plan = res["plan"]
        self.assertEqual(plan["missing_in_delivery"]["count"], 3)
        self.assertFalse(plan["retraction_possible"])
        self.assertFalse(plan["changed"])
        out = self.engine.apply_delivery("erp.sales.csv", "D4",
                                         staging_root=partial)
        self.assertEqual(out["status"], "no_change")
        n = self.store.con.execute(
            "SELECT COUNT(*) n FROM sync_file_state WHERE enterprise_id=?"
            " AND source_key='erp.sales.csv' AND status='present'",
            (ENT,)).fetchone()["n"]
        self.assertEqual(n, 4)          # absence proved nothing

    # 07: full delivery missing files -> present->absent + retraction ---
    def test_07_full_missing_absents_files(self):
        subset = make_staging(self.tmp + "/subset", FIXTURE_FILES[:2])
        res = self._register("erp.sales.csv", "D5", 5, "full", subset)
        self.assertEqual(res["plan"]["missing_in_delivery"]["count"], 2)
        self.assertTrue(res["plan"]["retraction_possible"])
        out = self.engine.apply_delivery("erp.sales.csv", "D5",
                                         staging_root=subset)
        self.assertEqual(out["status"], "applied", out)
        absent = self.store.con.execute(
            "SELECT COUNT(*) n FROM sync_file_state WHERE enterprise_id=?"
            " AND source_key='erp.sales.csv' AND status='absent'",
            (ENT,)).fetchone()["n"]
        self.assertEqual(absent, 2)
        mirror = self.engine._mirror("erp.sales.csv")
        self.assertEqual(sum(1 for p in mirror.rglob("*") if p.is_file()), 2)

    # 08: out-of-order rejected -----------------------------------------
    def test_08_out_of_order_rejected(self):
        res = self._register("erp.sales.csv", "D6", 3, "full", self.staging)
        self.assertEqual(res["status"], "rejected")
        self.assertIn("out_of_order", res["reason"])

    # 09: unregistered source rejected ----------------------------------
    def test_09_unregistered_source_rejected(self):
        res = self._register("nope.csv", "D1", 1, "full", self.staging)
        self.assertEqual(res["status"], "rejected")
        self.assertIn("not registered", res["reason"])

    # 10: suspended / unavailable sources rejected -----------------------
    def test_10_suspended_and_unavailable_rejected(self):
        ok, _ = registry.update(self.store, ENT, "erp.other.csv",
                                {"status": "suspended"},
                                changed_by="human:admin")
        self.assertTrue(ok)
        res = self._register("erp.other.csv", "D1", 1, "full", self.staging)
        self.assertEqual(res["status"], "rejected")
        self.assertIn("suspended", res["reason"])
        registry.update(self.store, ENT, "erp.other.csv",
                        {"status": "active", "availability": "unavailable"},
                        changed_by="human:admin")
        res = self._register("erp.other.csv", "D2", 2, "full", self.staging)
        self.assertEqual(res["status"], "rejected")
        self.assertIn("unavailable", res["reason"])
        registry.update(self.store, ENT, "erp.other.csv",
                        {"availability": "available"},
                        changed_by="human:admin")

    # 11: interrupted apply -> previous gen intact, retry works ---------
    def test_11_interrupted_apply_recovers(self):
        g = self._gen()
        facts = self._fact_count()
        staging = make_staging(self.tmp + "/s11")
        self._register("erp.other.csv", "D3", 3, "full", staging)
        os.environ["SOPHIE_FAULT_AT"] = "sync:apply:before-build"
        try:
            out = self.engine.apply_delivery("erp.other.csv", "D3",
                                             staging_root=staging)
        finally:
            del os.environ["SOPHIE_FAULT_AT"]
        self.assertEqual(out["status"], "failed")
        self.assertEqual(self._gen(), g)             # no new generation
        self.assertEqual(self._fact_count(), facts)  # old data intact
        mirror = self.engine._mirror("erp.other.csv")
        self.assertFalse(mirror.exists())            # no partial swap
        out = self.engine.apply_delivery("erp.other.csv", "D3",
                                         staging_root=staging,
                                         force_retry=True)
        self.assertEqual(out["status"], "applied", out)
        self.assertGreater(self._gen(), g)

    # 12: status contract -------------------------------------------------
    def test_12_status_report(self):
        st = self.engine.status("erp.sales.csv")
        ids = [d["delivery_id"] for d in st["deliveries"]]
        self.assertIn("D1", ids)
        self.assertTrue(any(f["status"] in ("present", "absent")
                            for f in st["file_state"]))
        by_id = {d["delivery_id"]: d for d in st["deliveries"]}
        self.assertEqual(by_id["D6"]["status"], "rejected")
        self.assertEqual(by_id["D5"]["status"], "applied")


if __name__ == "__main__":
    unittest.main()
