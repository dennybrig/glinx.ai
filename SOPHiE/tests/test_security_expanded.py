"""CD3-13 security/isolation test expansion.

Adversarial regression pins for surfaces added or hardened in CD3:
cross-tenant id probes on the NEW ops (candidate_decide,
view_stale_dependencies, view_review_queue, view_document), injection
strings through every string-taking op, FTS syntax injection, symlink
escapes at document ingest, and hostile numeric parameters.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from sophie.documents.ingest import ingest_documents
from sophie.query.api import QueryAPI, QueryError
from sophie.storage.db import Store


def graceful(fn, *a, **k):
    """QueryAPI signals refusals by raising QueryError; the CLI turns
    those into sanitized error envelopes. At the API layer, either an
    envelope or a QueryError is graceful — a crash is not."""
    try:
        return fn(*a, **k)
    except QueryError:
        return {"status": "error"}


class ExpandedSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_sec13_"))
        cls.store = Store(cls.ws / "sec.db")
        con = cls.store.con
        for ent in ("ENT-A", "ENT-B"):
            con.execute("INSERT INTO enterprise(id,name,created_at)"
                        " VALUES(?,?,?)", (ent, ent, "now"))
            e1 = con.execute(
                "INSERT INTO entity(enterprise_id,etype,canonical_key,"
                "display_name,status,first_seen,updated_at)"
                " VALUES(?,'Customer',?,?,'active','now','now')",
                (ent, f"C-1-{ent}", f"Cust {ent}")).lastrowid
            e2 = con.execute(
                "INSERT INTO entity(enterprise_id,etype,canonical_key,"
                "display_name,status,first_seen,updated_at)"
                " VALUES(?,'Supplier',?,?,'active','now','now')",
                (ent, f"S-1-{ent}", f"Sup {ent}")).lastrowid
            rid = con.execute(
                "INSERT INTO relationship(enterprise_id,rel_type,"
                "src_entity,dst_entity,status,method,generation,"
                "created_at) VALUES(?,'PLACED_WITH',?,?,'candidate',"
                "'bench',1,'now')", (ent, e1, e2)).lastrowid
            if ent == "ENT-B":  # only B owns the document
                did = con.execute(
                    "INSERT INTO document(enterprise_id,doc_key,version,"
                    "doc_type,title,bytes,content_sha256,ingested_at,"
                    "extractor,status) VALUES(?, 'b/doc.md', 1, 'md', ?, "
                    "1, 'sha', 'now', 'test', 'current')",
                    (ent, f"B doc {ent}")).lastrowid
                con.execute(
                    "INSERT INTO doc_passage(document_id,enterprise_id,"
                    "ordinal,kind,start_char,end_char,text,text_sha256)"
                    " VALUES(?,?,0,'body',0,9,?,'sha')",
                    (did, ent, f"secret-{ent} passage text"))
            ids = getattr(cls, "IDS", None)
            if ids is None:
                ids = cls.IDS = {"A": {}, "B": {}}
            ids[ent[-1]] = {"cust": e1, "sup": e2, "rel": rid}
        con.commit()
        cls.a = QueryAPI(cls.store, "ENT-A")
        cls.b = QueryAPI(cls.store, "ENT-B")

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        shutil.rmtree(cls.ws, ignore_errors=True)

    # ---- cross-tenant probes on every id/identity-taking surface ----
    def test_cross_tenant_id_probes_are_inert(self):
        self.assertEqual(
            self.a.get_entity(self.IDS["B"]["cust"])["status"], "no_data")
        env = self.a.candidate_decide(self.IDS["B"]["rel"], "confirmed",
                                      "human:attacker", "please")
        self.assertIn(env["status"], ("error", "no_data"))
        row = self.store.con.execute(
            "SELECT status FROM relationship WHERE id=?",
            (self.IDS["B"]["rel"],)).fetchone()
        self.assertEqual(row["status"], "candidate")  # untouched
        self.assertNotEqual(
            self.a.view_document(doc_key="b/doc.md")["status"], "ok")
        ids_a = {e["relationship_id"]
                 for e in self.a.view_review_queue()["data"]["queue"]}
        self.assertNotIn(self.IDS["B"]["rel"], ids_a)

    def test_maintenance_reports_are_enterprise_scoped(self):
        base = self.a.view_stale_dependencies()["data"]
        self.assertEqual(base["dangling_candidate_edges"]["count"], 0)
        self.store.con.execute("UPDATE entity SET status='revoked'"
                               " WHERE id=?", (self.IDS["B"]["sup"],))
        try:
            d_a = self.a.view_stale_dependencies()["data"]
            d_b = self.b.view_stale_dependencies()["data"]
            self.assertEqual(d_a["dangling_candidate_edges"]["count"], 0)
            self.assertEqual(d_b["dangling_candidate_edges"]["count"], 1)
        finally:
            self.store.con.execute("UPDATE entity SET status='active'"
                                   " WHERE id=?",
                                   (self.IDS["B"]["sup"],))

    # ------------------------ injection ------------------------------
    def test_injection_strings_are_data_never_code(self):
        payloads = [
            "Robert'); DROP TABLE entity;--",
            "'; DELETE FROM fact WHERE '1'='1",
            "x' OR 1=1 --",
            "ATTACH 'x' AS y;",
            "PRAGMA table_version;",
        ]
        counts = {t: self.store.con.execute(
            f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
            for t in ("entity", "fact", "relationship", "document")}
        for p in payloads:
            graceful(self.a.search_documents, p)
            graceful(self.a.view_candidates, rel_type=p)
            graceful(self.a.candidate_decide, self.IDS["A"]["rel"],
                     "rejected", f"human:{p}", p)
            # roll the decision back so later tests see the candidate
            self.store.con.execute(
                "UPDATE relationship SET status='candidate' WHERE id=?",
                (self.IDS["A"]["rel"],))
            graceful(self.a.list_entities, etype=p)
        after = {t: self.store.con.execute(
            f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
            for t in counts}
        self.assertEqual(counts, after)

    def test_fts_syntax_injection_cannot_crash_or_broaden(self):
        for hostile in ['"unclosed', "AND", "NOT NEAR/*", "x OR ",
                        '"a" OR ""', "passage_id:1"]:
            env = graceful(self.a.search_documents, hostile)
            self.assertIn(env["status"], ("ok", "error", "no_data"))
            if env["status"] == "ok":
                # every hit must belong to THIS enterprise
                for h in env["data"]["results"]:
                    self.assertNotIn("secret-ENT-B", h["text"])
        # engine still healthy afterwards
        ok = graceful(self.a.search_documents, "passage")
        self.assertIn(ok["status"], ("ok", "no_data", "error"))

    # ------------------------- filesystem ----------------------------
    def test_symlinked_documents_are_ignored(self):
        root = self.ws / "docs"
        root.mkdir()
        outside = self.ws / "OUTSIDE.md"
        outside.write_text("secret outside the declared root")
        (root / "real.md").write_text("a real in-root document SYN-X-1")
        (root / "escape.md").symlink_to(outside)
        stats = ingest_documents(self.store, "ENT-A", root)
        self.assertEqual(stats["symlinks_skipped"], 1)
        self.assertTrue(any("symlink" in lim.lower()
                            for lim in stats["limitations"]))
        self.assertEqual(stats["ingested"], 1)  # only real.md
        row = self.store.con.execute(
            "SELECT 1 x FROM document WHERE enterprise_id='ENT-A'"
            " AND doc_key LIKE '%escape%'").fetchone()
        self.assertIsNone(row)
        hit = self.a.search_documents("SYN-X-1")
        self.assertEqual(hit["status"], "ok")
        for h in hit["data"]["results"]:
            self.assertNotIn("outside", h["text"])

    def test_hostile_numeric_parameters(self):
        for limit in (-5, 0, 10 ** 9, 2 ** 62):
            env = graceful(self.a.view_review_queue, limit=limit)
            self.assertIn(env["status"], ("ok", "error"))
        for sl in (-1, 10 ** 9):
            env = graceful(self.a.view_stale_dependencies,
                           sample_limit=sl)
            self.assertIn(env["status"], ("ok", "error"))
        env = graceful(self.a.candidate_decide, -77, "confirmed",
                       "human:x")
        self.assertIn(env["status"], ("error", "no_data"))


if __name__ == "__main__":
    unittest.main()
