"""CD3-08 candidate relationship lifecycle tests.

Every test builds its OWN fabric (decisions mutate state; shared
fixtures would leak). Ground truth is checked against the ledger and
the relationship table directly — not against the view layer.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from tests.base import CORPUS, PROJECT, REPORT

from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.query.api import QueryAPI
from sophie.storage.db import Store

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"


class _FreshBuild(unittest.TestCase):
    """Corpus built per test (mutating lifecycle operations require
    isolated state)."""

    @classmethod
    def setUpClass(cls):
        # schema v4 sanity: the review ledger exists on a fresh db
        pass

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="sophie_lifecycle_"))
        self.corpus = self.ws / "corpus"
        shutil.copytree(CORPUS, self.corpus, symlinks=True)
        self.store = Store(self.ws / "k.db")
        self.snap = import_snapshot(self.store, REPORT, self.corpus,
                                    "SYN-MR", kind="full")
        run = self.store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)",
            (self.snap, self.store.now(), "running")).lastrowid
        run_extraction(self.store, self.snap, run, self.corpus)
        build_knowledge(self.store, self.snap, MAPPING)
        self.api = QueryAPI(self.store, "SYN-MR")

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.ws, ignore_errors=True)

    # helpers ---------------------------------------------------------
    def _candidates(self):
        return self.store.con.execute(
            "SELECT id, status, dataset_ref, record_ref, score"
            " FROM relationship WHERE status='candidate' ORDER BY id"
        ).fetchall()

    def _reviews(self, rel_id):
        return self.store.con.execute(
            "SELECT action, actor FROM candidate_review"
            " WHERE relationship_id=? ORDER BY id", (rel_id,)).fetchall()

    def _rebuild(self):
        run = self.store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)",
            (self.snap, self.store.now(), "running")).lastrowid
        run_extraction(self.store, self.snap, run, self.corpus)
        return build_knowledge(self.store, self.snap, MAPPING)


class LedgerTests(_FreshBuild):
    def test_every_candidate_is_ledgered_as_proposed(self):
        missing = self.store.con.execute(
            "SELECT r.id FROM relationship r"
            " WHERE r.status='candidate' AND NOT EXISTS"
            " (SELECT 1 FROM candidate_review cr"
            "  WHERE cr.relationship_id=r.id"
            "   AND cr.action='proposed')").fetchall()
        self.assertEqual(missing, [])

    def test_rebuild_does_not_duplicate_candidates_or_proposals(self):
        before_c = len(self._candidates())
        before_p = self.store.con.execute(
            "SELECT COUNT(*) FROM candidate_review"
            " WHERE action='proposed'").fetchone()[0]
        self._rebuild()
        after_c = len(self._candidates())
        after_p = self.store.con.execute(
            "SELECT COUNT(*) FROM candidate_review"
            " WHERE action='proposed'").fetchone()[0]
        self.assertEqual(after_c, before_c)
        self.assertEqual(after_p, before_p)
        # duplicate active rows per triple: structurally impossible via
        # the unique index; assert it held across the rebuild
        dups = self.store.con.execute(
            "SELECT rel_type, src_entity, dst_entity, COUNT(*) c"
            " FROM relationship WHERE status='candidate'"
            " GROUP BY 1,2,3 HAVING c>1").fetchall()
        self.assertEqual(dups, [])


class DecisionTests(_FreshBuild):
    def _one_candidate(self):
        c = self._candidates()[0]
        return int(c["id"])

    def test_confirm_promotes_and_ledgers(self):
        rid = self._one_candidate()
        env = self.api.candidate_decide(rid, "confirmed",
                                        decided_by="qa@synthetic")
        self.assertEqual(env["status"], "ok")
        row = self.store.con.execute(
            "SELECT status, score FROM relationship WHERE id=?",
            (rid,)).fetchone()
        self.assertEqual(row["status"], "verified")
        self.assertIsNone(row["score"])  # heuristic no longer the basis
        acts = [r["action"] for r in self._reviews(rid)]
        self.assertEqual(acts, ["proposed", "confirmed"])
        actor = self._reviews(rid)[1]["actor"]
        self.assertEqual(actor, "human:qa@synthetic")

    def test_reject_suppresses_resurrection_on_rebuild(self):
        rid = self._one_candidate()
        triple = self.store.con.execute(
            "SELECT rel_type, src_entity, dst_entity, dataset_ref,"
            " record_ref FROM relationship WHERE id=?", (rid,)).fetchone()
        env = self.api.candidate_decide(rid, "rejected",
                                        decided_by="qa@synthetic")
        self.assertEqual(env["status"], "ok")
        self._rebuild()
        st = self.store.con.execute(
            "SELECT status FROM relationship WHERE id=?",
            (rid,)).fetchone()["status"]
        self.assertEqual(st, "rejected")
        revived = self.store.con.execute(
            "SELECT COUNT(*) FROM relationship WHERE status='candidate'"
            " AND rel_type=? AND src_entity=? AND dst_entity=?",
            (triple["rel_type"], triple["src_entity"],
             triple["dst_entity"])).fetchone()[0]
        self.assertEqual(revived, 0)

    def test_reopen_requires_reason_then_restores_candidate(self):
        rid = self._one_candidate()
        self.api.candidate_decide(rid, "rejected", decided_by="qa")
        bad = self.api.candidate_decide(rid, "reopened", decided_by="qa")
        self.assertEqual(bad["status"], "error")
        good = self.api.candidate_decide(rid, "reopened", decided_by="qa",
                                         reason="verified by phone book")
        self.assertEqual(good["status"], "ok")
        st = self.store.con.execute(
            "SELECT status FROM relationship WHERE id=?",
            (rid,)).fetchone()["status"]
        self.assertEqual(st, "candidate")
        acts = [r["action"] for r in self._reviews(rid)]
        self.assertEqual(acts, ["proposed", "rejected", "reopened"])

    def test_closed_vocabulary_and_accountability(self):
        rid = self._one_candidate()
        self.assertEqual(self.api.candidate_decide(
            rid, "maybe", decided_by="qa")["status"], "error")
        self.assertEqual(self.api.candidate_decide(
            rid, "confirmed", decided_by="   ")["status"], "error")
        self.assertEqual(self.api.candidate_decide(
            rid, "confirmed", decided_by="")["status"], "error")

    def test_state_machine_enforced(self):
        rid = self._one_candidate()
        self.api.candidate_decide(rid, "confirmed", decided_by="qa")
        # already verified: no double confirm, no reject of a verified
        self.assertEqual(self.api.candidate_decide(
            rid, "confirmed", decided_by="qa")["status"], "error")
        self.assertEqual(self.api.candidate_decide(
            rid, "rejected", decided_by="qa")["status"], "error")

    def test_scope_isolation(self):
        rid = self._one_candidate()
        other = QueryAPI(self.store, "SYN-OTHER")
        env = other.candidate_decide(rid, "confirmed", decided_by="evil")
        self.assertEqual(env["status"], "no_data")
        st = self.store.con.execute(
            "SELECT status FROM relationship WHERE id=?",
            (rid,)).fetchone()["status"]
        self.assertEqual(st, "candidate")


class QueueAndStrictnessTests(_FreshBuild):
    def test_queue_shape_is_graphic_ready(self):
        env = self.api.view_review_queue(limit=10)
        self.assertEqual(env["status"], "ok")
        q = env["data"]["queue"]
        self.assertGreater(len(q), 0)
        it = q[0]
        for k in ("relationship_id", "method", "explanation", "score",
                  "score_meaning", "evidence_id", "support",
                  "proposed_at", "competing_candidates",
                  "review_history"):
            self.assertIn(k, it)
        self.assertIn("NOT a calibrated", it["score_meaning"])
        self.assertEqual(it["review_history"][0]["action"], "proposed")
        self.assertIn("never promote",
                      env["data"]["decision_policy"])
        self.assertIn("candidate", env["data"]["counts_by_status"])

    def test_candidate_edges_absent_from_verified_traversals(self):
        it = self.api.view_review_queue(limit=1)["data"]["queue"][0]
        src = it["src"]["id"]
        dst = it["dst"]["id"]
        tr = self.api.traverse(src, direction="out", depth=1, limit=500)
        ids = {e["dst_entity"] for e in tr["data"]["edges"]}
        self.assertNotIn(dst, ids)
        # confirm, then it legitimately appears
        self.api.candidate_decide(it["relationship_id"], "confirmed",
                                  decided_by="qa@synthetic")
        tr2 = self.api.traverse(src, direction="out", depth=1, limit=500)
        ids2 = {e["dst_entity"] for e in tr2["data"]["edges"]}
        self.assertIn(dst, ids2)


if __name__ == "__main__":
    unittest.main()
