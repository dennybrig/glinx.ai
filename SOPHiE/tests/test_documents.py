"""CD2 document-layer regression tests: extraction, incremental
ingestion/versioning, lexical retrieval, candidate integrity, and the
human-decision flow."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from sophie.documents.extract import (extract, extract_eml, extract_html,
                                      extract_md)
from sophie.documents.ingest import (fts_match_expr, ingest_documents,
                                     rebuild_index)
from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.query.api import QueryAPI
from sophie.storage.db import Store

from tests.base import CORPUS, PROJECT, REPORT

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"
DOCS = PROJECT / "synthetic" / "documents"
# corpus size is declared in the hand-written ground truth; pins follow it
_GT_DOCS = json.loads((DOCS / "_GROUND_TRUTH.json").read_text())["documents"]
N_DOCS = len(_GT_DOCS)
N_NOTES = sum(1 for d in _GT_DOCS if d.startswith("notes/"))


class ExtractorTests(unittest.TestCase):
    def test_txt_paragraphs(self):
        ed = extract("txt", b"alpha beta\n\nsecond block\n")
        self.assertEqual([p.text for p in ed.passages],
                         ["alpha beta", "second block"])

    def test_md_sections_and_fence(self):
        md = ("# T\n\n## S1\n\ntext one\n\n```\n# not a heading\n```\n"
              "## S2\n\ntext two\n")
        ed = extract_md(md.encode())
        heads = [p.text for p in ed.passages if p.kind == "header"]
        self.assertEqual(heads, ["T", "S1", "S2"])
        self.assertTrue(any("not a heading" not in p.text
                            for p in ed.passages))
        s2 = [p for p in ed.passages if p.text == "text two"][0]
        self.assertEqual(s2.section_path, "T > S2")

    def test_html_drops_script_style(self):
        h = (b"<html><head><script>evil()</script><style>x{}</style></head>"
             b"<body><h1>H</h1><p>visible text</p></body></html>")
        ed = extract_html(h)
        all_text = " ".join(p.text for p in ed.passages)
        self.assertNotIn("evil", all_text)
        self.assertNotIn("x{}", all_text)
        self.assertIn("visible text", all_text)

    def test_eml_headers_and_thread(self):
        raw = (b"From: a@x\nTo: b@x\nSubject: S\nDate: Tue, 11 Feb 2025 "
               b"09:00:00 -0600\nMessage-ID: <m1@x>\n"
               b"In-Reply-To: <m0@x>\n"
               b"Content-Type: text/plain; charset=utf-8\n\nbody line\n")
        ed = extract_eml(raw)
        self.assertEqual(ed.passages[0].kind, "email_header")
        self.assertIn("In-Reply-To: <m0@x>", ed.passages[0].text)
        self.assertEqual(ed.passages[-1].kind, "email_body")
        self.assertEqual(ed.meta["message_id"], "<m1@x>")
        self.assertEqual(ed.meta["in_reply_to"], "<m0@x>")

    def test_json_nodes(self):
        ed = extract("json", b'{"a": {"b": 1}, "c": [true, "z"]}')
        node_paths = {p.section_path for p in ed.passages}
        self.assertEqual(node_paths, {"a.b", "c[0]", "c[1]"})

    def test_fts_expr_quoted_or(self):
        import re as _re
        expr = fts_match_expr('hello "world" AND )weird(*')
        self.assertIn('"hello"', expr)
        self.assertIn('"world"', expr)
        # every emitted term is quoted: no bare keyword can reach the
        # FTS parser as syntax
        self.assertTrue(_re.fullmatch(r'"\w+"( OR "\w+")*', expr), expr)
        with self.assertRaises(ValueError):
            fts_match_expr("   !!! ")

    def test_fts_expr_identifier_phrase(self):
        expr = fts_match_expr("documents about SYN-ZZZ-999999")
        # identifier becomes an adjacency phrase (no bare 'syn' flood)
        self.assertIn('"syn zzz 999999"', expr)
        self.assertNotIn('"syn" OR', expr)
        e2 = fts_match_expr("mention SYN-SO-30250011 please")
        self.assertIn('"syn so 30250011"', e2)


class _DocsBuilt(unittest.TestCase):
    """Corpus + knowledge + documents built once."""

    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_docs_"))
        cls.corpus = cls.ws / "corpus"
        shutil.copytree(CORPUS, cls.corpus, symlinks=True)
        cls.store = Store(cls.ws / "k.db")
        cls.snap = import_snapshot(cls.store, REPORT, cls.corpus, "SYN-MR",
                                   kind="full")
        run = cls.store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)", (cls.snap, cls.store.now(), "running")).lastrowid
        run_extraction(cls.store, cls.snap, run, cls.corpus)
        build_knowledge(cls.store, cls.snap, MAPPING)
        cls.docroot = cls.ws / "docs"
        shutil.copytree(DOCS, cls.docroot)
        # ground-truth sidecar must never be ingested
        stats = ingest_documents(cls.store, "SYN-MR", cls.docroot)
        cls.ingest_stats = stats
        cls.api = QueryAPI(cls.store, "SYN-MR")

    @classmethod
    def tearDownClass(cls):
        cls.store.close()

    def _rel(self, dst_name_prefix, rel_type="DOC_MENTIONS"):
        rows = self.store.con.execute(
            "SELECT r.*, e.display_name FROM relationship r JOIN entity e"
            " ON e.id=r.dst_entity WHERE r.rel_type=? AND e.display_name"
            " LIKE ?", (rel_type, f"{dst_name_prefix}%")).fetchall()
        return rows


class TestIngestion(_DocsBuilt):
    def test_counts_and_ground_truth(self):
        s = self.ingest_stats
        self.assertEqual(s["ingested"], N_DOCS)
        self.assertEqual(s["skipped"], 0)
        self.assertGreater(s["passages"], 20)
        # GROUND_TRUTH sidecar was NOT ingested
        keys = [r["doc_key"] for r in self.store.con.execute(
            "SELECT doc_key FROM document")]
        self.assertFalse(any("GROUND" in k for k in keys))

    def test_idempotent_reingest(self):
        s2 = ingest_documents(self.store, "SYN-MR", self.docroot)
        self.assertEqual(s2["ingested"], 0)
        self.assertEqual(s2["updated"], 0)
        self.assertEqual(s2["unchanged"], N_DOCS)

    def test_mentions_are_candidates_never_verified(self):
        v = self.store.con.execute(
            "SELECT COUNT(*) FROM relationship WHERE"
            " rel_type='DOC_MENTIONS' AND status='verified'").fetchone()[0]
        self.assertEqual(v, 0)
        rows = self._rel("SYN-SO-30250011")
        self.assertTrue(rows)
        r = rows[0]
        self.assertEqual(r["status"], "candidate")
        self.assertEqual(r["method"], "document_identifier_mention")
        self.assertIsNotNone(r["evidence_id"])

    def test_thread_edge(self):
        rows = self.store.con.execute(
            "SELECT COUNT(*) FROM relationship WHERE"
            " rel_type='EMAIL_REPLIES_TO' AND status='candidate'").fetchone()
        self.assertEqual(rows[0], 2)  # GT-17: exactly two length-2 threads

    def test_verified_fabric_baseline_untouched(self):
        n = self.store.con.execute(
            "SELECT COUNT(*) FROM relationship WHERE status='verified'"
        ).fetchone()[0]
        self.assertEqual(n, 2202)

    def test_strict_traverse_excludes_document_mentions(self):
        doc_ent = self.store.con.execute(
            "SELECT id FROM entity WHERE etype='Document' LIMIT 1"
        ).fetchone()["id"]
        t = self.api.traverse(doc_ent, direction="out", depth=1)
        self.assertFalse([e for e in t["data"]["edges"]
                          if e["rel_type"] == "DOC_MENTIONS"])
        t2 = self.api.traverse(doc_ent, direction="out", depth=1,
                               include_candidates=True)
        self.assertTrue([e for e in t2["data"]["edges"]
                         if e["rel_type"] == "DOC_MENTIONS"])


class TestVersioningAndMaintenance(_DocsBuilt):
    def test_modified_document_supersedes_and_reindexes(self):
        f = self.docroot / "notes" / "po_discrepancy_SYN-OC-20250001.txt"
        original = f.read_text()
        try:
            f.write_text(original + "\nUNIQUE-PHRASE-ZEBRA-42 appended\n")
            s = ingest_documents(self.store, "SYN-MR", self.docroot)
            self.assertEqual(s["updated"], 1)
            rows = self.store.con.execute(
                "SELECT version, status FROM document WHERE doc_key=?"
                " ORDER BY version",
                ("notes/po_discrepancy_SYN-OC-20250001.txt",)).fetchall()
            self.assertEqual([(r["version"], r["status"]) for r in rows],
                             [(1, "superseded"), (2, "current")])
            r = self.api.search_documents("UNIQUE-PHRASE-ZEBRA-42")
            self.assertTrue(r["data"]["results"])
        finally:
            f.write_text(original)
            ingest_documents(self.store, "SYN-MR", self.docroot)

    def test_old_version_passages_leave_index(self):
        f = self.docroot / "notes" / "po_discrepancy_SYN-OC-20250001.txt"
        original = f.read_text()
        try:
            f.write_text("TOTALLY-NEW-PHRASE-VIPER-7 content\n")
            ingest_documents(self.store, "SYN-MR", self.docroot)
            r = self.api.search_documents("remito")
            keys = [x["doc_key"] for x in r["data"]["results"]]
            self.assertNotIn("notes/po_discrepancy_SYN-OC-20250001.txt",
                             keys)
        finally:
            f.write_text(original)
            ingest_documents(self.store, "SYN-MR", self.docroot)
        r = self.api.search_documents("remito")
        self.assertTrue(any("discrepancy" in x["doc_key"]
                            for x in r["data"]["results"]))

    def test_partial_export_never_proves_deletion(self):
        subset = self.ws / "subset"
        subset.mkdir(exist_ok=True)
        shutil.copytree(self.docroot / "notes", subset / "notes")
        s = ingest_documents(self.store, "SYN-MR", subset)
        self.assertEqual(s["not_present_partial_export"], N_DOCS - N_NOTES)
        self.assertEqual(s["missing_marked"], 0)
        n = self.store.con.execute(
            "SELECT COUNT(*) FROM document WHERE status='current'"
        ).fetchone()[0]
        self.assertEqual(n, N_DOCS)
        # absent FTS hits still work — nothing was invalidated
        r = self.api.search_documents("remito")
        self.assertTrue(r["data"]["results"])

    def test_full_export_marks_missing_not_deletes(self):
        subset = self.ws / "subset2"
        subset.mkdir(exist_ok=True)
        shutil.copytree(self.docroot / "notes", subset / "notes")
        try:
            s = ingest_documents(self.store, "SYN-MR", subset, full=True)
            self.assertEqual(s["missing_marked"], N_DOCS - N_NOTES)
            n_missing = self.store.con.execute(
                "SELECT COUNT(*) FROM document WHERE status='missing'"
            ).fetchone()[0]
            self.assertEqual(n_missing, N_DOCS - N_NOTES)
            # passages retained (historical provenance)
            n_p = self.store.con.execute(
                "SELECT COUNT(*) FROM doc_passage").fetchone()[0]
            self.assertGreater(n_p, 20)
            r = self.api.search_documents("reorganizacion")
            # notices/ is absent from this --full export → marked missing
            # → no longer indexed; notes/ (subset) still is
            self.assertFalse([x for x in r["data"]["results"]
                              if x["doc_type"] == "html"])
            r2 = self.api.search_documents("remito")
            self.assertTrue(r2["data"]["results"])
        finally:
            ingest_documents(self.store, "SYN-MR", self.docroot, full=True)
        n_current = self.store.con.execute(
            "SELECT COUNT(*) FROM document WHERE status='current'"
        ).fetchone()[0]
        self.assertEqual(n_current, N_DOCS)  # re-present returns to current
        r = self.api.search_documents("reorganizacion")
        self.assertTrue(any(x["doc_type"] == "html"
                            for x in r["data"]["results"]))

    def test_reindex_is_idempotent_and_matches(self):
        n1 = self.store.con.execute(
            "SELECT COUNT(*) FROM passage_fts").fetchone()[0]
        cur_passages = self.store.con.execute(
            "SELECT COUNT(*) FROM doc_passage p JOIN document d"
            " ON d.id=p.document_id WHERE d.status='current'").fetchone()[0]
        self.assertEqual(n1, cur_passages)
        n2 = rebuild_index(self.store, "SYN-MR")
        self.assertEqual(n2, n1)


class TestRetrievalAndDecision(_DocsBuilt):
    def test_search_returns_provenance_and_mentions(self):
        r = self.api.search_documents("calidad conformidad pedido")
        self.assertTrue(r["data"]["results"])
        top = r["data"]["results"][0]
        for key in ("passage_id", "document_id", "doc_key", "ordinal",
                    "locator", "text_sha256", "rank", "mentions"):
            self.assertIn(key, top)
        self.assertTrue(any(
            (m["display_name"] or "").startswith("SYN-SO-30250011")
            for hit in r["data"]["results"] for m in hit["mentions"]))

    def test_search_scoped_to_enterprise(self):
        r = self.api.search_documents("pedido")
        self.assertTrue(r["ok"])
        other = QueryAPI(self.store, "OTHER-ENT")
        r2 = other.search_documents("pedido")
        self.assertEqual(r2["data"]["results"], [])

    def test_search_doc_type_filter(self):
        r = self.api.search_documents("almacenes reorganizacion",
                                      doc_type="html")
        self.assertTrue(all(x["doc_type"] == "html"
                            for x in r["data"]["results"]))

    def test_search_no_data_status(self):
        r = self.api.search_documents("zzqqxxyyww-nothing-matches-qqzz")
        self.assertEqual(r["status"], "no_data")

    def test_view_document_and_history(self):
        r = self.api.view_document(
            doc_key="procedures/po_approval_policy.md")
        d = r["data"]
        self.assertEqual(d["document"]["doc_type"], "md")
        self.assertTrue(d["passages"])
        self.assertEqual(len(d["version_history"]), 1)

    def test_view_candidates_explains(self):
        r = self.api.view_candidates(rel_type="DOC_MENTIONS", limit=5)
        self.assertTrue(r["data"]["candidates"])
        c = r["data"]["candidates"][0]
        self.assertEqual(c["method"], "document_identifier_mention")
        self.assertIn("why_not_verified", c["explanation"])
        self.assertIn("NOT a calibrated", c["score_meaning"])

    def test_human_decision_flow(self):
        row = self.store.con.execute(
            "SELECT id FROM relationship WHERE rel_type='DOC_MENTIONS'"
            " AND status='candidate' LIMIT 1").fetchone()
        rid = row["id"]
        # simulate the human decide command semantics (same code path as
        # sophie decide via direct call would duplicate SQL; assert API
        # surface instead: candidates visible, then decide through SQL
        # helper mirroring cmd_decide)
        self.store.con.execute(
            "UPDATE relationship SET status='verified',"
            " method=method||'|human_confirm' WHERE id=?", (rid,))
        self.store.con.commit()
        n = self.store.con.execute(
            "SELECT COUNT(*) FROM relationship WHERE status='verified'"
        ).fetchone()[0]
        self.assertEqual(n, 2203)  # exactly one more, from human decision
        # and it now appears in strict traverse
        e = self.store.con.execute(
            "SELECT src_entity, dst_entity FROM relationship"
            " WHERE id=?", (rid,)).fetchone()
        t = self.api.traverse(e["src_entity"], direction="out", depth=1)
        self.assertTrue([x for x in t["data"]["edges"]
                         if x["id"] == rid])
