"""CD3-011 incremental maintenance: dependency staleness detection.

The op detects; it never mutates. Each finding must name its
predicate, so 'stale' is always a checkable claim, never vibes.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from tests.base import CORPUS, PROJECT, REPORT

from sophie.documents.embeddings import embed_passages
from sophie.documents.ingest import ingest_documents
from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.query.api import QueryAPI
from sophie.storage.db import Store

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"
DOCS = PROJECT / "synthetic" / "documents"


class StalenessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_cd311_"))
        cls.corpus = cls.ws / "corpus"
        shutil.copytree(CORPUS, cls.corpus, symlinks=True)
        cls.docroot = cls.ws / "docs"
        shutil.copytree(DOCS, cls.docroot)
        cls.store = Store(cls.ws / "k.db")
        cls.snap = import_snapshot(cls.store, REPORT, cls.corpus,
                                   "SYN-MR", kind="full")
        run = cls.store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)",
            (cls.snap, cls.store.now(), "running")).lastrowid
        run_extraction(cls.store, cls.snap, run, cls.corpus)
        build_knowledge(cls.store, cls.snap, MAPPING)
        ingest_documents(cls.store, "SYN-MR", cls.docroot)
        cls.api = QueryAPI(cls.store, "SYN-MR")

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        shutil.rmtree(cls.ws, ignore_errors=True)

    def _flags(self):
        env = self.api.view_stale_dependencies()
        self.assertEqual(env["status"], "ok")
        return env["data"]

    def test_clean_store_reports_zero_everywhere(self):
        d = self._flags()
        for key in ("stale_embeddings", "orphaned_embeddings",
                    "dangling_candidate_edges",
                    "superseded_document_mentions"):
            self.assertEqual(d[key]["count"], 0, key)
        self.assertIn("detection only", d["policy"])

    def test_edited_document_flags_stale_embeddings_and_mentions(self):
        st = embed_passages(self.store, "SYN-MR", "hash-stub")
        self.assertGreater(st["embedded"], 0)
        self.assertEqual(self._flags()["stale_embeddings"]["count"], 0)
        # change the complaint: helmet part identifier removed entirely
        f = self.docroot / "quality/complaint_QA-2025-121.eml"
        txt = f.read_text()
        f.write_text(txt.replace("SYN-PRT-9001", "un producto generico"))
        ingest_documents(self.store, "SYN-MR", self.docroot)
        d = self._flags()
        self.assertGreater(d["stale_embeddings"]["count"], 0)
        # the SYN-PRT-9001 mention is now provably absent from the
        # current version -> flagged; other mentions of the doc are not
        flagged = {(x["doc_key"], x["identifier"])
                   for x in d["superseded_document_mentions"]["examples"]}
        self.assertIn(("quality/complaint_QA-2025-121.eml",
                       "SYN-PRT-9001"), flagged)
        self.assertNotIn(
            ("quality/complaint_QA-2025-121.eml", "SYN-SO-30250001"),
            flagged)  # still present in current text -> not flagged

    def test_revoked_entity_target_becomes_dangling(self):
        # pick a mention target with exactly one candidate edge so the
        # revocation produces a single, unambiguous dangling finding
        row = self.store.con.execute(
            "SELECT r.id, r.dst_entity FROM relationship r"
            " WHERE r.status='candidate'"
            "  AND r.method='document_identifier_mention'"
            "  AND r.dst_entity IN (SELECT dst_entity FROM relationship"
            "    WHERE enterprise_id='SYN-MR' AND status='candidate'"
            "    GROUP BY dst_entity HAVING COUNT(*)=1)"
            " LIMIT 1").fetchone()
        self.store.con.execute(
            "UPDATE entity SET status='revoked' WHERE id=?",
            (row["dst_entity"],))
        try:
            d = self._flags()
            self.assertGreater(d["dangling_candidate_edges"]["count"], 0)
            ex = [x for x in d["dangling_candidate_edges"]["examples"]
                  if x["relationship_id"] == row["id"]]
            self.assertTrue(ex)
            self.assertEqual(ex[0]["status"], "revoked")
        finally:
            self.store.con.execute(
                "UPDATE entity SET status='active' WHERE id=?",
                (row["dst_entity"],))

    def test_embedding_row_without_passage_is_orphan(self):
        # Orphans cannot be created through an FK-enforced connection
        # (that is the point of the FK); they appear in pre-FK files or
        # externally tampered ones. Simulate exactly that on a private
        # store so the shared fixture is untouched.
        s2 = Store(self.ws / "orphan.db")
        now = s2.now()
        did = s2.con.execute(
            "INSERT INTO document(enterprise_id,doc_key,version,doc_type,"
            "mime,title,bytes,content_sha256,ingested_at,extractor,status)"
            " VALUES('SYN-MR','x/y.md',1,'note','text/markdown','t',1,"
            "'sha','now','test-extractor','current')").lastrowid
        pid = s2.con.execute(
            "INSERT INTO doc_passage(document_id,enterprise_id,ordinal,"
            "kind,section_path,start_char,end_char,text,text_sha256)"
            " VALUES(?,'SYN-MR',0,'body','',0,5,'hello','h1')",
            (did,)).lastrowid
        s2.con.execute(
            "INSERT INTO passage_embedding(passage_id,enterprise_id,"
            "provider,model,dim,vector,text_sha256,embedded_at,semantic)"
            " VALUES(?,'SYN-MR','ghost@1','m',1,x'2020','h1','now',0)",
            (pid,)).fetchall()
        s2.con.commit()
        api2 = QueryAPI(s2, "SYN-MR")
        self.assertEqual(api2.view_stale_dependencies()["data"]
                         ["orphaned_embeddings"]["count"], 0)
        s2.con.execute("PRAGMA foreign_keys=OFF")
        s2.con.execute("DELETE FROM doc_passage WHERE id=?", (pid,))
        s2.con.execute("PRAGMA foreign_keys=ON")
        s2.con.commit()
        d = api2.view_stale_dependencies()["data"]
        self.assertEqual(d["orphaned_embeddings"]["count"], 1)
        s2.close()


if __name__ == "__main__":
    unittest.main()
