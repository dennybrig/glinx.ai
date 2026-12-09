"""CD5-008: exact evidence-dependency lineage pilot.

Demonstrates the seven required behaviors end-to-end:
  1 a document changes;
  2 its previous passages stop being current;
  3 dependent analytical artifacts become stale;
  4 UNRELATED artifacts remain valid (exact lineage);
  5 historical results remain accessible (labelled, never deleted);
  6 a new analysis retrieves current authorized evidence;
  7 cached stale answers are never incorrectly reused.
Plus the deny-by-default and isolation rules, and the sync-engine
integration hook that triggers exact invalidation.
"""
import os
import shutil
import tempfile
import unittest

from sophie.storage.db import Store, SCHEMA_VERSION
from sophie.sources import registry
from sophie.sync import SyncEngine
from sophie.documents.ingest import ingest_documents
from sophie.dependencies import lineage

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
CORPUS = os.path.join(REPO, "SOPHiE", "synthetic", "corpus")
MAPPING = os.path.join(REPO, "SOPHiE", "synthetic",
                       "mappings", "mr_mappings.json")
EDDIE = os.path.join(REPO, "EDDiE", "bin", "eddie")
ENT = "SYN-MR"
ACCOUNT = "human:analyst-1"
SCOPE = "scope:test"

DOC_1 = """# Politica de devoluciones CD508

El umbral de aprobacion es 50000.00 MXN.
"""
DOC_1_NEW = """# Politica de devoluciones CD508

El umbral de aprobacion es 60000.00 MXN.
"""
DOC_2 = """# Inventario CD508

La bodega ALM-VZ tiene 111 unidades disponibles.
"""


class LineagePilotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sophie-lineage-")
        self.store = Store(os.path.join(self.tmp, "f.db"))
        self.store.con.execute(
            "INSERT INTO enterprise(id,name) VALUES(?,?)", (ENT, "MR"))
        # a committed build generation so lineage records one
        g = self.store.begin_generation("build")
        self.store.commit_generation("build", g)
        self.docs = os.path.join(self.tmp, "docs")
        os.makedirs(self.docs)
        self._write("politica.md", DOC_1)
        self._write("inventario.md", DOC_2)
        ingest_documents(self.store, ENT, self.docs)

    def tearDown(self):
        self.store.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, rel, text):
        fp = os.path.join(self.docs, rel)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "w", encoding="utf-8") as f:
            f.write(text)

    def _passage(self, doc_key, needle):
        row = self.store.con.execute(
            "SELECT p.id FROM doc_passage p JOIN document d"
            " ON d.id=p.document_id WHERE d.enterprise_id=?"
            " AND d.doc_key=? AND d.status='current'"
            " AND p.text LIKE ?", (ENT, doc_key, f"%{needle}%")).fetchone()
        assert row is not None, f"no passage with {needle!r}"
        return row["id"]

    def _artifact(self, doc_key, needle, scope=SCOPE):
        return lineage.register_artifact(
            self.store, ENT, op="document_fact",
            params={"doc": doc_key, "needle": needle},
            authscope=scope, passage_ids=[self._passage(doc_key, needle)])

    # ---- schema -----------------------------------------------------
    def test_01_schema_v12_tables_present(self):
        self.assertGreaterEqual(SCHEMA_VERSION, 12)
        for t in ("lineage_artifact", "lineage_dependency",
                  "lineage_answer"):
            self.assertIsNotNone(self.store.con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                f" AND name='{t}'").fetchone())

    # ---- deny by default --------------------------------------------
    def test_02_deny_by_default(self):
        with self.assertRaises(ValueError):
            lineage.register_artifact(self.store, ENT, op="x",
                                      params={}, authscope=SCOPE)
        v = lineage.validate_artifact(self.store, ENT, "nope")
        self.assertEqual(v["status"], "unknown")

    def test_03_anchors_to_current_rows_only(self):
        # a superseded document row id may not anchor new lineage
        did = self.store.con.execute(
            "SELECT id FROM document WHERE enterprise_id=?"
            " AND doc_key='politica.md' AND status='current'",
            (ENT,)).fetchone()["id"]
        self._write("politica.md", DOC_1_NEW)
        ingest_documents(self.store, ENT, self.docs)
        with self.assertRaises(ValueError):
            lineage.register_artifact(self.store, ENT, op="x",
                                      params={}, authscope=SCOPE,
                                      document_ids=[did])

    # ---- the seven-point demo ---------------------------------------
    def test_10_full_lifecycle(self):
        # baseline artifact + cached answer over politica.md passage
        art = self._artifact("politica.md", "umbral")
        aid = lineage.store_answer(
            self.store, ENT, artifact_id=art, account=ACCOUNT,
            question="Cual es el umbral?",
            answer={"value": "50000.00"},
            evidence=[{"passage": self._passage("politica.md",
                                                "umbral")}],
            authscope=SCOPE)
        r = lineage.reusable(self.store, ENT, account=ACCOUNT,
                             question="Cual es el umbral?",
                             authscope=SCOPE)
        self.assertTrue(r["reusable"], r)
        self.assertEqual(r["answer"]["value"], "50000.00")

        # unrelated artifact over inventario.md
        art_b = self._artifact("inventario.md", "ALM-VZ")
        lineage.store_answer(
            self.store, ENT, artifact_id=art_b, account=ACCOUNT,
            question="Cuantas unidades en ALM-VZ?",
            answer={"value": "111"}, evidence=[], authscope=SCOPE)

        # 1. the document changes (v2 supersedes v1)
        self._write("politica.md", DOC_1_NEW)
        ingest_documents(self.store, ENT, self.docs)
        # 2. its previous passages are no longer current
        self.assertEqual(self.store.con.execute(
            "SELECT COUNT(*) n FROM doc_passage p JOIN document d"
            " ON d.id=p.document_id WHERE d.doc_key='politica.md'"
            " AND d.status='superseded'"
            " AND p.text LIKE '%umbral%'").fetchone()["n"], 1)
        # 3. the dependent artifact goes stale via the change hook
        res = lineage.on_documents_changed(self.store, ENT,
                                           ["politica.md"])
        self.assertEqual(res["checked"], 1)
        self.assertEqual(res["artifacts_staled"][0]["artifact_id"], art)
        # 4. the UNRELATED artifact remains valid (exact lineage)
        vb = lineage.validate_artifact(self.store, ENT, art_b)
        self.assertEqual(vb["status"], "valid", vb)
        rb = lineage.reusable(self.store, ENT, account=ACCOUNT,
                              question="Cuantas unidades en ALM-VZ?",
                              authscope=SCOPE)
        self.assertTrue(rb["reusable"])
        # 7. the stale cached answer is refused
        r = lineage.reusable(self.store, ENT, account=ACCOUNT,
                             question="Cual es el umbral?",
                             authscope=SCOPE)
        self.assertFalse(r["reusable"])
        self.assertIn("stale", r["reason"])
        # 5. historical results remain accessible and labelled
        hist = lineage.history(self.store, ENT, artifact_id=art,
                               account=ACCOUNT)
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["status"], "stale")
        self.assertEqual(hist[0]["answer"]["value"], "50000.00")
        self.assertIsNotNone(aid)
        # 6. a NEW analysis over current evidence is valid and reusable
        art2 = self._artifact("politica.md", "umbral")
        lineage.store_answer(
            self.store, ENT, artifact_id=art2, account=ACCOUNT,
            question="Cual es el umbral?",
            answer={"value": "60000.00"}, evidence=[], authscope=SCOPE)
        r = lineage.reusable(self.store, ENT, account=ACCOUNT,
                             question="Cual es el umbral?",
                             authscope=SCOPE)
        self.assertTrue(r["reusable"], r)
        self.assertEqual(r["answer"]["value"], "60000.00")
        # and the old artifact row is untouched history
        self.assertEqual(lineage.validate_artifact(self.store, ENT,
                                                   art)["status"],
                         "stale")

    # ---- isolation ----------------------------------------------------
    def test_20_account_isolation(self):
        art = self._artifact("politica.md", "umbral")
        lineage.store_answer(self.store, ENT, artifact_id=art,
                             account=ACCOUNT, question="Q?",
                             answer={"v": 1}, evidence=[],
                             authscope=SCOPE)
        r = lineage.reusable(self.store, ENT, account="human:other",
                             question="Q?", authscope=SCOPE)
        self.assertFalse(r["reusable"])
        self.assertEqual(r["reason"], "no cached answer")

    def test_21_enterprise_isolation(self):
        art = self._artifact("politica.md", "umbral")
        self.store.con.execute(
            "INSERT INTO enterprise(id,name) VALUES('SYN-OTHER','O')")
        self.store.con.commit()
        v = lineage.validate_artifact(self.store, "SYN-OTHER", art)
        self.assertEqual(v["status"], "unknown")

    def test_22_authscope_cannot_be_widened(self):
        art = self._artifact("politica.md", "umbral")
        with self.assertRaises(ValueError):
            lineage.store_answer(self.store, ENT, artifact_id=art,
                                 account=ACCOUNT, question="Q?",
                                 answer={"v": 1}, evidence=[],
                                 authscope="scope:other")

    def test_23_live_validation_without_sync_event(self):
        # a document changed WITHOUT calling on_documents_changed:
        # reusable() must catch it at read time
        art = self._artifact("politica.md", "umbral")
        lineage.store_answer(self.store, ENT, artifact_id=art,
                             account=ACCOUNT, question="Q?",
                             answer={"v": 1}, evidence=[],
                             authscope=SCOPE)
        self._write("politica.md", DOC_1_NEW)
        ingest_documents(self.store, ENT, self.docs)
        r = lineage.reusable(self.store, ENT, account=ACCOUNT,
                             question="Q?", authscope=SCOPE)
        self.assertFalse(r["reusable"])
        self.assertIn("no longer valid", r["reason"])


class SyncIntegrationTest(unittest.TestCase):
    """The sync engine's document stage triggers EXACT invalidation."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sophie-lineage-sync-")
        self.store = Store(os.path.join(self.tmp, "f.db"))
        self.store.con.execute(
            "INSERT INTO enterprise(id,name) VALUES(?,?)", (ENT, "MR"))
        self.store.con.commit()
        self.engine = SyncEngine(self.store, ENT, eddie_bin=EDDIE,
                                 mapping_path=MAPPING,
                                 work_root=os.path.join(self.tmp, "wr"))
        registry.register(self.store, ENT,
                          {"source_key": "lin.csv",
                           "name": "lin", "source_type": "csv_dataset"},
                          registered_by="human:admin")
        self.seq = 0

    def tearDown(self):
        self.store.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _staging(self, docs):
        st = os.path.join(self.tmp, "staging")
        if os.path.exists(st):
            shutil.rmtree(st)
        for rel in ["ERP/Maestros/clientes_master.csv",
                    "ERP/Maestros/proveedores_master.csv",
                    "Ventas/ordenes_venta_2025.csv",
                    "Compras/ordenes_compra_2025.csv"]:
            src = os.path.join(CORPUS, rel)
            dst = os.path.join(st, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        for rel, text in docs.items():
            fp = os.path.join(st, "documents", rel)
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            with open(fp, "w", encoding="utf-8") as f:
                f.write(text)
        return st

    def test_sync_change_stales_lineage_exactly(self):
        st = self._staging({"p.md": DOC_1, "i.md": DOC_2})
        self.seq += 1
        self.engine.register_delivery("lin.csv", "L1", seq=self.seq,
                                      kind="full", staging_root=st,
                                      actor="human:ops")
        ap = self.engine.apply_delivery("lin.csv", "L1", staging_root=st)
        self.assertEqual(ap["status"], "applied", ap)

        def passage(doc_key, needle):
            row = self.store.con.execute(
                "SELECT p.id FROM doc_passage p JOIN document d"
                " ON d.id=p.document_id WHERE d.enterprise_id=?"
                " AND d.doc_key=? AND d.status='current'"
                " AND p.text LIKE ?",
                (ENT, doc_key, f"%{needle}%")).fetchone()
            assert row is not None
            return row["id"]

        art_a = lineage.register_artifact(
            self.store, ENT, op="document_fact", params={"d": "p.md"},
            authscope=SCOPE,
            passage_ids=[passage("p.md", "umbral")])
        art_b = lineage.register_artifact(
            self.store, ENT, op="document_fact", params={"d": "i.md"},
            authscope=SCOPE,
            passage_ids=[passage("i.md", "ALM-VZ")])
        lineage.store_answer(self.store, ENT, artifact_id=art_a,
                             account=ACCOUNT, question="umbral?",
                             answer={"v": "50000"}, evidence=[],
                             authscope=SCOPE)

        # deliver the revised document through the engine
        st = self._staging({"p.md": DOC_1_NEW})
        self.seq += 1
        self.engine.register_delivery("lin.csv", "L2", seq=self.seq,
                                      kind="partial", staging_root=st,
                                      actor="human:ops")
        ap = self.engine.apply_delivery("lin.csv", "L2", staging_root=st)
        self.assertEqual(ap["status"], "applied", ap)
        lin = ap["report"]["documents"]["lineage"]
        self.assertEqual(lin["checked"], 1)
        self.assertEqual(lin["artifacts_staled"][0]["artifact_id"],
                         art_a)
        # unrelated artifact survived exactly
        self.assertEqual(lineage.validate_artifact(
            self.store, ENT, art_b)["status"], "valid")
        # and the cached answer is refused
        r = lineage.reusable(self.store, ENT, account=ACCOUNT,
                             question="umbral?", authscope=SCOPE)
        self.assertFalse(r["reusable"])


if __name__ == "__main__":
    unittest.main()
