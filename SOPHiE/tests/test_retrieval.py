"""CD3-010 hybrid retrieval: RRF, fusion disclosure, IR metrics."""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(PROJECT := Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(PROJECT / "scripts"))
import ir_eval  # noqa: E402  (scripts/ is a script dir, not a package)

doc_ranking, metrics = ir_eval.doc_ranking, ir_eval.metrics

from tests.base import CORPUS, PROJECT, REPORT

from sophie.documents.embeddings import (EmbeddingError, HashStubProvider,
                                         embed_passages)
from sophie.documents.retrieval import rrf_fuse
from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.query.api import QueryAPI
from sophie.storage.db import Store

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"
DOCS = PROJECT / "synthetic" / "documents"


class RrfFusionTests(unittest.TestCase):
    def test_single_ranking_is_identity_order(self):
        fused = rrf_fuse({"a": [7, 3, 9]})
        self.assertEqual([f["id"] for f in fused], [7, 3, 9])

    def test_fusion_prefers_documents_both_modalities_saw(self):
        fused = rrf_fuse({"lex": [1, 2, 3], "dense": [2, 4, 1]})
        order = [f["id"] for f in fused]
        self.assertEqual(order[0], 2)          # rank 2 + rank 1
        self.assertIn(1, order[:3])            # rank 1 + rank 3
        self.assertNotIn(99, order)            # fusion invents nothing

    def test_deterministic_tie_break_on_id(self):
        a = rrf_fuse({"x": [5, 6], "y": [6, 5]})
        b = rrf_fuse({"x": [5, 6], "y": [6, 5]})
        self.assertEqual(a, b)
        self.assertEqual([f["id"] for f in a], [5, 6])  # tie -> id asc

    def test_duplicate_within_modality_first_wins(self):
        fused = rrf_fuse({"x": [3, 3, 4]})
        self.assertEqual([f["id"] for f in fused], [3, 4])
        self.assertEqual(fused[0]["ranks"], {"x": 1})

    def test_bad_k_rejected(self):
        with self.assertRaises(ValueError):
            rrf_fuse({"x": [1]}, k=0)


class MetricsTests(unittest.TestCase):
    def test_hand_computed_metrics(self):
        m = metrics(["d1", "d9", "d2", "d3"], {"d2", "d3"})
        self.assertAlmostEqual(m["recall_at_5"], 1.0)
        self.assertAlmostEqual(m["mrr"], 1 / 3)
        # AP@10: hits at 3 (tp1/3) and 4 (tp2/4); /min(2,10)
        self.assertAlmostEqual(m["map_at_10"], (1 / 3 + 2 / 4) / 2)

    def test_no_hits_is_zero_not_error(self):
        m = metrics([], {"d1"})
        self.assertEqual(m, {"recall_at_5": 0.0, "mrr": 0.0,
                             "map_at_10": 0.0})

    def test_doc_ranking_dedupes_passages_in_order(self):
        self.assertEqual(
            doc_ranking([{"doc_key": "a"}, {"doc_key": "a"},
                         {"doc_key": "b"}]), ["a", "b"])


class HybridOpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_cd310_"))
        cls.corpus = cls.ws / "corpus"
        shutil.copytree(CORPUS, cls.corpus, symlinks=True)
        cls.store = Store(cls.ws / "k.db")
        cls.snap = import_snapshot(cls.store, REPORT, cls.corpus,
                                   "SYN-MR", kind="full")
        run = cls.store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)",
            (cls.snap, cls.store.now(), "running")).lastrowid
        run_extraction(cls.store, cls.snap, run, cls.corpus)
        build_knowledge(cls.store, cls.snap, MAPPING)
        from sophie.documents.ingest import ingest_documents
        ingest_documents(cls.store, "SYN-MR", DOCS)
        cls.api = QueryAPI(cls.store, "SYN-MR")

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        shutil.rmtree(cls.ws, ignore_errors=True)

    def test_unknown_provider_degrades_to_lexical_with_disclosure(self):
        env = self.api.search_hybrid("SYN-SO-30250011", provider="no-such")
        self.assertEqual(env["status"], "ok")
        self.assertEqual(env["data"]["fusion_applied"], "lexical-only")
        self.assertTrue(any("dense modality unavailable" in l
                            for l in env["limitations"]))
        self.assertTrue(env["data"]["results"])

    def test_null_provider_discloses_lexical_only(self):
        env = self.api.search_hybrid("SYN-SO-30250011", provider="null")
        d = env["data"]
        self.assertTrue(d["fusion_applied"].startswith("lexical-only"))
        self.assertEqual(d["modalities"], ["lexical"])
        self.assertTrue(any("dense modality" in l
                            for l in env["limitations"]))

    def test_stub_fusion_runs_and_is_labelled_non_semantic(self):
        st = embed_passages(self.store, "SYN-MR", "hash-stub")
        self.assertGreater(st["embedded"], 0)
        env = self.api.search_hybrid("casco grietas SYN-PRT-9001")
        self.assertEqual(env["status"], "ok")
        d = env["data"]
        self.assertEqual(d["fusion"], "reciprocal_rank_fusion")
        self.assertEqual(d["fusion_applied"], "lexical+dense RRF")
        self.assertFalse(d["dense_provider"]["semantic"])
        self.assertTrue(any("NON-SEMANTIC" in l
                            for l in env["limitations"]))
        # every fused row carries per-modality provenance; no modality
        # invents a passage for another
        dense_key = f"dense:{d['dense_provider']['name']}"
        for r in d["results"]:
            self.assertTrue(r["modality_ranks"])
            self.assertTrue(set(r["modality_ranks"]) <=
                            {"lexical"} | {dense_key})
            self.assertGreater(r["rrf_score"], 0)
        # no passage appears that neither modality returned
        lex = {h["passage_id"] for h in
               self.api.search_documents("casco grietas SYN-PRT-9001",
                                         limit=50)["data"]["results"]}
        for r in d["results"]:
            if dense_key not in r["modality_ranks"]:
                self.assertIn(r["passage_id"], lex)

    def test_stub_provider_vectors_are_deterministic(self):
        p = HashStubProvider()
        self.assertEqual(p.embed(["hola mundo"]), p.embed(["hola mundo"]))

    def test_embedding_error_on_batch_cap(self):
        p = HashStubProvider()
        with self.assertRaises(EmbeddingError):
            p.embed(["x"] * 65)


if __name__ == "__main__":
    unittest.main()
