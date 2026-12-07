"""CD-002 §7 embedding-provider layer tests.

These test the INTERFACE CONTRACT and storage semantics only. The
registered stub is NON-SEMANTIC by design; no test here asserts
semantic quality, and no test may present stub output as semantic
retrieval.
"""
import hashlib
import math
import tempfile
import unittest
from pathlib import Path

from sophie.documents import embeddings as E
from sophie.documents.ingest import ingest_documents
from sophie.storage.db import Store

from tests.base import PROJECT

DOCS = PROJECT / "synthetic" / "documents"
ENT = "SYN-MR"


class RegistryTests(unittest.TestCase):
    def test_unknown_provider_fails_closed(self):
        with self.assertRaises(E.EmbeddingError) as cm:
            E.get_provider("qdrant-embeddings-9000")
        self.assertIn("unregistered", str(cm.exception))
        self.assertIn("human approval", str(cm.exception))

    def test_null_provider_embed_raises(self):
        with self.assertRaises(E.EmbeddingError):
            E.get_provider("null").embed(["x"])

    def test_null_run_is_noop_with_disclosure(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "f.db")
            try:
                ingest_documents(store, ENT, DOCS)
                stats = E.embed_passages(store, ENT, "null")
                self.assertEqual(stats["embedded"], 0)
                self.assertTrue(any("lexical" in s for s in
                                    stats["limitations"]))
            finally:
                store.close()


class StubContractTests(unittest.TestCase):
    def setUp(self):
        self.p = E.get_provider("hash-stub")

    def test_declares_nonsemantic(self):
        self.assertFalse(self.p.info.semantic)
        self.assertEqual(self.p.info.model, "nonsemantic-stub")

    def test_deterministic_unit_norm(self):
        a = self.p.embed(["pedido defectivo SYN-SO-30250011 calidad"])[0]
        b = self.p.embed(["pedido defectivo SYN-SO-30250011 calidad"])[0]
        self.assertEqual(a, b)
        self.assertEqual(len(a), self.p.info.dim)
        self.assertAlmostEqual(math.sqrt(sum(x * x for x in a)), 1.0,
                               places=6)

    def test_shared_token_beats_unrelated(self):
        q = self.p.embed(["bota dielectrica inventario almacen"])[0]
        sim_rel = sum(a * b for a, b in
                      zip(q, self.p.embed(["bota dielectrica almacen"])[0]))
        sim_unrel = sum(a * b for a, b in
                        zip(q, self.p.embed(["factura proveedor pago"])[0]))
        self.assertGreater(sim_rel, sim_unrel)

    def test_batch_cap_enforced(self):
        with self.assertRaises(E.EmbeddingError):
            self.p.embed(["x"] * (self.p.info.max_texts + 1))

    def test_pack_roundtrip(self):
        v = [0.25, -1.5, 3.0]
        self.assertEqual(E.unpack(E.pack(v)), v)


class StorageSemanticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.TemporaryDirectory()
        cls.store = Store(Path(cls.d.name) / "f.db")
        ingest_documents(cls.store, ENT, DOCS)

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        cls.d.cleanup()

    def _n_rows(self, ent=ENT):
        return self.store.con.execute(
            "SELECT COUNT(*) FROM passage_embedding WHERE enterprise_id=?",
            (ent,)).fetchone()[0]

    def test_run_embeds_all_and_is_idempotent(self):
        before = self._n_rows()
        s1 = E.embed_passages(self.store, ENT, "hash-stub")
        npass = self.store.con.execute(
            "SELECT COUNT(*) FROM doc_passage WHERE enterprise_id=?",
            (ENT,)).fetchone()[0]
        self.assertEqual(s1["embedded"] + before, npass)
        self.assertFalse(s1["semantic"])
        self.assertTrue(any("NON-SEMANTIC" in s for s in s1["limitations"]))
        s2 = E.embed_passages(self.store, ENT, "hash-stub")
        self.assertEqual(s2["embedded"], 0)          # unchanged hashes

    def test_vector_search_top_hit_and_disclosure(self):
        E.embed_passages(self.store, ENT, "hash-stub")
        row = self.store.con.execute(
            "SELECT id, text FROM doc_passage WHERE enterprise_id=?"
            " AND text LIKE '%botas%' COLLATE NOCASE LIMIT 1",
            (ENT,)).fetchone()
        if row is None:  # corpus wording guard: pick any body passage
            row = self.store.con.execute(
                "SELECT id, text FROM doc_passage WHERE enterprise_id=?"
                " AND kind='email_body' LIMIT 1", (ENT,)).fetchone()
        res = E.vector_search(self.store, ENT, "hash-stub", row["text"], k=3)
        self.assertEqual(res["semantic"], False)
        self.assertTrue(any("NON-SEMANTIC" in s for s in res["limitations"]))
        self.assertEqual(res["hits"][0]["passage_id"], row["id"])
        self.assertEqual(len(res["hits"]), 3)

    def test_changed_passage_invalidates_and_reembeds(self):
        E.embed_passages(self.store, ENT, "hash-stub")
        row = self.store.con.execute(
            "SELECT id, text FROM doc_passage WHERE enterprise_id=?"
            " ORDER BY id LIMIT 1", (ENT,)).fetchone()
        # simulate an in-place content change (extraction would produce a
        # new hash; embeddings must detect staleness via text_sha256)
        new_text = row["text"] + " extra"
        self.store.con.execute(
            "UPDATE doc_passage SET text = ?, text_sha256 = ? WHERE id = ?",
            (new_text, hashlib.sha256(new_text.encode()).hexdigest(),
             row["id"]))
        # stale row must be EXCLUDED from search
        res = E.vector_search(self.store, ENT, "hash-stub", "cualquier cosa")
        stale = [h for h in res["hits"] if h["passage_id"] == row["id"]]
        self.assertEqual(stale, [])
        self.assertTrue(any("stale" in s for s in res["limitations"]))
        # and must trigger re-embed
        s = E.embed_passages(self.store, ENT, "hash-stub")
        self.assertGreaterEqual(s["embedded"], 1)

    def test_enterprise_scoping(self):
        E.embed_passages(self.store, ENT, "hash-stub")
        self.assertEqual(self._n_rows("SYN-OTHER"), 0)
        res = E.vector_search(self.store, "SYN-OTHER", "hash-stub", "x")
        self.assertEqual(res["hits"], [])

    def test_search_without_stored_vectors_is_honest(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "f.db")
            try:
                ingest_documents(store, "SYN-EMPTY", DOCS)
                res = E.vector_search(store, "SYN-EMPTY", "hash-stub", "x")
                self.assertEqual(res["hits"], [])
                self.assertTrue(any("no embeddings" in s
                                    for s in res["limitations"]))
            finally:
                store.close()
