"""CD5-007: document lifecycle integrated into the synchronization engine.

One fabric, deliveries applied in alphabetical order (multi-generation by
design). Covers: new documents, unchanged re-delivery, duplicate delivery
replay, modified documents (supersede + history retained + FTS current),
partial-export absence proves nothing, full-export absence marks missing,
reappearance, revised email threads, out-of-order rejection, and fault-
injected interruption leaving the previous document generation intact
and queryable.

Retrieval assertions go through the PUBLIC query surface
(QueryAPI.search_documents); history-retention guarantees are checked
against the document table directly.
"""
import os
import shutil
import tempfile
import unittest

from sophie.storage.db import Store
from sophie.sources import registry
from sophie.sync import SyncEngine
from sophie.query.api import QueryAPI

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
CORPUS = os.path.join(REPO, "SOPHiE", "synthetic", "corpus")
MAPPING = os.path.join(REPO, "SOPHiE", "synthetic",
                       "mappings", "mr_mappings.json")
EDDIE = os.path.join(REPO, "EDDiE", "bin", "eddie")
ENT = "SYN-MR"

DATA_FILES = [
    "ERP/Maestros/clientes_master.csv",
    "ERP/Maestros/proveedores_master.csv",
    "Ventas/ordenes_venta_2025.csv",
    "Compras/ordenes_compra_2025.csv",
]

DOC_A = """# Aviso de almacen SYNTH-CD507

Umbral de inventario critico: 77 unidades.
Codigo unico ALPHA-7777.
"""

DOC_B = (
    "From: almacen@syn-example.example\r\n"
    "To: operaciones@syn-example.example\r\n"
    "Subject: Reposicion SYNTH-CD507\r\n"
    "Message-ID: <SYNTH-CD507-R0@syn-example.example>\r\n"
    "\r\n"
    "Reponer bodega ALM-VZ. Codigo unico BRAVO-8888.\r\n")

DOC_B_REV = (
    "From: almacen@syn-example.example\r\n"
    "To: operaciones@syn-example.example\r\n"
    "Subject: Re: Reposicion SYNTH-CD507\r\n"
    "Message-ID: <SYNTH-CD507-R1@syn-example.example>\r\n"
    "In-Reply-To: <SYNTH-CD507-R0@syn-example.example>\r\n"
    "\r\n"
    "Correccion: reponer bodega ALM-MTY. Codigo unico BRAVO-8888.\r\n")

# revision changes content AND drops the old unique code, so the FTS
# assertion below proves the superseded text is gone from current hits
DOC_A_MOD = DOC_A.replace("77 unidades", "99 unidades").replace(
    "Codigo unico ALPHA-7777.", "Codigo unico GAMMA-1111.")


def make_staging(root, data=True, docs=None):
    staging = os.path.join(root, "staging")
    if os.path.exists(staging):
        shutil.rmtree(staging)
    if data:
        for rel in DATA_FILES:
            src = os.path.join(CORPUS, rel)
            dst = os.path.join(staging, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
    for rel, text in (docs or {}).items():
        fp = os.path.join(staging, "documents", rel)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "w", encoding="utf-8") as f:
            f.write(text)
    return staging


# data-only staging tree shared by the tests that do not change data
BASE_STAGING = make_staging(tempfile.mkdtemp(prefix="sophie-sd-base-"),
                            data=True)


class SyncDocsCD507(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sophie-syncdocs-")
        cls.db = os.path.join(cls.tmp, "fabric.db")
        cls.store = Store(cls.db)
        cls.store.con.execute(
            "INSERT INTO enterprise(id,name) VALUES(?,?)", (ENT, "MR"))
        cls.store.con.commit()
        cls.engine = SyncEngine(cls.store, ENT, eddie_bin=EDDIE,
                                mapping_path=MAPPING,
                                work_root=os.path.join(cls.tmp,
                                                       "syncroot"))
        cls.q = QueryAPI(cls.store, ENT)
        registry.register(cls.store, ENT,
                          {"source_key": "corp.docs.csv",
                           "name": "ERP with documents",
                           "source_type": "csv_dataset"},
                          registered_by="human:admin")
        cls.seq = 0

    @classmethod
    def tearDownClass(cls):
        cls.store.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # helpers ---------------------------------------------------------
    def _deliver(self, kind, staging, *, seq=None, force_retry=False,
                 did=None):
        cls = type(self)
        seq = cls.seq + 1 if seq is None else seq
        cls.seq = seq
        did = did or f"d-{seq:03d}"
        r = cls.engine.register_delivery("corp.docs.csv", did, seq=seq,
                                         kind=kind, staging_root=staging,
                                         actor="human:ops")
        if r["status"] == "rejected":
            return {"status": "rejected", "reason": r.get("reason")}
        ap = cls.engine.apply_delivery("corp.docs.csv", did,
                                       staging_root=staging,
                                       force_retry=force_retry)
        ap["delivery_id"] = did
        return ap

    def _current(self, doc_key):
        return self.store.con.execute(
            "SELECT version,status FROM document WHERE enterprise_id=?"
            " AND doc_key=? AND status='current'", (ENT, doc_key)).fetchone()

    def _rows(self, doc_key):
        return self.store.con.execute(
            "SELECT version,status FROM document WHERE enterprise_id=?"
            " AND doc_key=? ORDER BY version", (ENT, doc_key)).fetchall()

    def _search_keys(self, query):
        res = self.q.search_documents(query, limit=20)
        data = res.get("data") or {}
        return {h["doc_key"] for h in data.get("results", [])}

    def _invalidation_count(self):
        return self.store.con.execute(
            "SELECT COUNT(*) n FROM invalidation_event WHERE"
            " enterprise_id=?", (ENT,)).fetchone()["n"]

    # tests (alphabetical order = delivery order) ---------------------
    def test_a_full_delivery_with_documents(self):
        st = make_staging(self.tmp, docs={"notices/aviso_a.md": DOC_A,
                                          "notices/repo_b.eml": DOC_B})
        ap = self._deliver("full", st)
        self.assertEqual(ap["status"], "applied", ap)
        drep = ap["report"]["documents"]
        self.assertEqual(drep["mode"], "replace")
        self.assertEqual(drep["ingest"]["ingested"], 2)
        self.assertIsNotNone(self._current("notices/aviso_a.md"))
        self.assertIsNotNone(self._current("notices/repo_b.eml"))
        self.assertIn("notices/aviso_a.md", self._search_keys("ALPHA-7777"))
        self.assertIn("notices/repo_b.eml", self._search_keys("BRAVO-8888"))
        self.assertGreaterEqual(self._invalidation_count(), 1)

    def test_b_identical_redelivery_is_no_change(self):
        st = make_staging(self.tmp, docs={"notices/aviso_a.md": DOC_A,
                                          "notices/repo_b.eml": DOC_B})
        ap = self._deliver("full", st)
        self.assertEqual(ap["status"], "no_change", ap)

    def test_c_duplicate_delivery_id_replays(self):
        r = self.engine.register_delivery("corp.docs.csv", "d-001",
                                          seq=self.seq, kind="full",
                                          staging_root=BASE_STAGING,
                                          actor="human:ops")
        self.assertEqual(r["status"], "replayed")

    def test_d_modified_document_supersedes(self):
        st = make_staging(self.tmp, data=False,
                          docs={"notices/aviso_a.md": DOC_A_MOD})
        before = self._invalidation_count()
        ap = self._deliver("partial", st)
        self.assertEqual(ap["status"], "applied", ap)
        drep = ap["report"]["documents"]
        self.assertEqual(drep["mode"], "merge")
        self.assertEqual(drep["ingest"]["updated"], 1)
        cur = self._current("notices/aviso_a.md")
        assert cur is not None
        self.assertEqual(cur["version"], 2)
        rows = self._rows("notices/aviso_a.md")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["status"], "superseded")
        # the superseded text is NOT retrievable as current; the new
        # text is
        self.assertNotIn("notices/aviso_a.md",
                         self._search_keys("ALPHA-7777"))
        self.assertIn("notices/aviso_a.md", self._search_keys("GAMMA-1111"))
        self.assertGreater(self._invalidation_count(), before)

    def test_e_partial_absence_proves_nothing(self):
        st = make_staging(self.tmp, data=False, docs={})
        ap = self._deliver("partial", st)
        self.assertIn(ap["status"], ("applied", "no_change"), ap)
        self.assertIsNotNone(self._current("notices/aviso_a.md"))
        self.assertIsNotNone(self._current("notices/repo_b.eml"))
        self.assertIn("notices/repo_b.eml", self._search_keys("BRAVO-8888"))

    def test_f_full_delivery_marks_missing(self):
        reg = self.engine.register_delivery(
            "corp.docs.csv", f"d-{self.seq + 1:03d}", seq=self.seq + 1,
            kind="full", staging_root=BASE_STAGING, actor="human:ops")
        self.assertEqual(reg["delivery_status"], "planned")
        dplan = reg["plan"]["documents"]
        self.assertEqual(dplan["missing_in_delivery"]["count"], 2)
        ap = self.engine.apply_delivery("corp.docs.csv",
                                        f"d-{self.seq + 1:03d}",
                                        staging_root=BASE_STAGING)
        type(self).seq = self.seq + 1
        self.assertEqual(ap["status"], "applied", ap)
        self.assertEqual(
            ap["report"]["documents"]["ingest"]["missing_marked"], 2)
        self.assertIsNone(self._current("notices/aviso_a.md"))
        self.assertEqual(self._search_keys("GAMMA-1111"), set())
        # history retained: v1 superseded + v2 missing; nothing deleted
        rows = self._rows("notices/aviso_a.md")
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["status"] for r in rows},
                         {"superseded", "missing"})

    def test_g_document_reappears(self):
        st = make_staging(self.tmp, data=False,
                          docs={"notices/aviso_a.md": DOC_A})
        ap = self._deliver("partial", st)
        self.assertEqual(ap["status"], "applied", ap)
        cur = self._current("notices/aviso_a.md")
        assert cur is not None
        self.assertEqual(cur["version"], 3)  # never rewritten backwards
        self.assertIn("notices/aviso_a.md", self._search_keys("ALPHA-7777"))

    def test_h_revised_email_thread(self):
        st = make_staging(self.tmp, data=False,
                          docs={"quality/r0.eml": DOC_B,
                                "quality/r1.eml": DOC_B_REV})
        ap = self._deliver("partial", st)
        self.assertEqual(ap["status"], "applied", ap)
        n = self.store.con.execute(
            "SELECT COUNT(*) n FROM relationship WHERE enterprise_id=?"
            " AND rel_type='EMAIL_REPLIES_TO' AND status='candidate'",
            (ENT,)).fetchone()["n"]
        self.assertGreaterEqual(n, 1)
        st = make_staging(self.tmp, data=False,
                          docs={"quality/r1.eml":
                                DOC_B_REV + "\nActualizado a ALM-CUN.\n"})
        ap = self._deliver("partial", st)
        self.assertEqual(ap["status"], "applied", ap)
        self.assertEqual(ap["report"]["documents"]["ingest"]["updated"], 1)
        n2 = self.store.con.execute(
            "SELECT COUNT(*) n FROM relationship WHERE enterprise_id=?"
            " AND rel_type='EMAIL_REPLIES_TO' AND status='candidate'",
            (ENT,)).fetchone()["n"]
        self.assertGreaterEqual(n2, n)

    def test_i_out_of_order_rejected(self):
        st = make_staging(self.tmp, data=False,
                          docs={"notices/later.md": "# zzz-quentin\n"})
        r = self.engine.register_delivery("corp.docs.csv", "d-old",
                                          seq=self.seq - 1, kind="partial",
                                          staging_root=st,
                                          actor="human:ops")
        self.assertEqual(r["status"], "rejected")
        self.assertIn("out_of_order", r["reason"])

    def test_j_interrupted_sync_keeps_previous_intact(self):
        st = make_staging(self.tmp, data=False,
                          docs={"notices/aviso_a.md":
                                DOC_A + "\nnunca-debe-aparecer ahora\n"})
        os.environ["SOPHIE_FAULT_AT"] = "sync:apply:before-docs"
        try:
            ap = self._deliver("partial", st)
        finally:
            del os.environ["SOPHIE_FAULT_AT"]
        self.assertEqual(ap["status"], "failed", ap)
        self.assertIn("DOCUMENT stage failed", ap["note"])
        # previous document generation intact and queryable
        self.assertIn("notices/aviso_a.md", self._search_keys("ALPHA-7777"))
        hits = (self.q.search_documents("nunca debe aparecer ahora",
                                        limit=20).get("data")
                or {}).get("results", [])
        self.assertTrue(all("nunca-debe-aparecer" not in h["text"]
                            for h in hits),
                        "interrupted doc stage leaked into retrieval")
        cur = self._current("notices/aviso_a.md")
        assert cur is not None
        self.assertEqual(cur["version"], 3)  # unchanged by the failed run
        # force_retry completes against the SAME staging tree
        ap = self.engine.apply_delivery("corp.docs.csv",
                                        ap["delivery_id"],
                                        staging_root=st, force_retry=True)
        self.assertEqual(ap["status"], "applied", ap)
        cur = self._current("notices/aviso_a.md")
        assert cur is not None
        self.assertEqual(cur["version"], 4)


if __name__ == "__main__":
    unittest.main()
