"""EDD-017/020/022: transactional generations, fault injection,
invalidation and staleness.

Fault-injection hook: EDDIE_FAULT_AT="<stage>:after_replace|
after_insert|before_commit" (test-only; see db.commit_generation).
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from eddie.classify import classify_scan
from eddie.config import ScanOptions, stage_policy_hash
from eddie.db import DataStore
from eddie.quality import assess_scan
from eddie.sensitive import sensitive_scan


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="eddie-gen-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "src"
        self.root.mkdir()
        (self.root / "a.csv").write_text("part_no,cantidad\nX-1,2\nX-2,3\n")
        (self.root / "note.txt").write_text("hola\n")
        self.db = DataStore(Path(self.tmp.name) / "gen.db")
        self.opt = ScanOptions()
        from eddie.scanner import Scanner
        self.sid, _ = Scanner(self.db, self.opt,
                              progress=lambda m: None).scan(self.root)
        from eddie.analyze import analyze_scan
        analyze_scan(self.db, self.sid, self.opt,
                     progress=lambda m: None)
        self._fault = os.environ.get("EDDIE_FAULT_AT")
        self.addCleanup(self._clear_fault_env)
        # stage state: run classify once cleanly
        classify_scan(self.db, self.sid, progress=lambda m: None,
                      policy_hash=stage_policy_hash("classify", self.opt))

    def rescan(self):
        from eddie.scanner import Scanner
        Scanner(self.db, self.opt, progress=lambda m: None).scan(self.root)
        from eddie.analyze import analyze_scan
        analyze_scan(self.db, self.sid, self.opt, progress=lambda m: None)

    def _clear_fault_env(self):
        os.environ.pop("EDDIE_FAULT_AT", None)

    def _rows(self, table, gen=None):
        q = f"SELECT * FROM {table}"
        if gen is not None:
            q += f" WHERE gen={gen}"
        return self.db.conn.execute(q).fetchall()

    def _stage(self, name):
        return self.db.get_stages(self.sid).get(name, {})


class TestGenerationAtomicity(_Base):
    def test_baseline_generation_committed(self):
        self.assertEqual(self.db.current_gen(self.sid, "classify"), 1)
        self.assertGreater(len(self._rows("classifications", gen=1)), 0)
        self.assertEqual(self._stage("classify")["status"], "completed")

    def _fault_case(self, fault: str, stage: str, fn):
        before = len(self._rows("classifications" if stage == "classify"
                                else "sensitive", gen=1))
        os.environ["EDDIE_FAULT_AT"] = f"{stage}:{fault}"
        with self.assertRaises(RuntimeError):
            fn()
        # previous generation fully intact and still current
        self.assertEqual(self.db.current_gen(self.sid, stage), 1)
        self.assertEqual(
            len(self._rows("classifications" if stage == "classify"
                           else "sensitive", gen=1)), before)
        # no partial new-generation rows visible
        self.assertEqual(
            len(self._rows("classifications" if stage == "classify"
                           else "sensitive", gen=2)), 0)
        st = self._stage(stage)
        self.assertEqual(st["status"], "failed")
        self.assertEqual(int(st["stale"] or 0), 1)
        # failure recorded, previous generation named
        detail = json.loads(st["detail_json"])
        self.assertTrue(detail["previous_generation_still_current"] == 1)

    def test_fault_after_replace_keeps_previous_generation(self):
        def fn():
            classify_scan(self.db, self.sid, progress=lambda m: None,
                          policy_hash=stage_policy_hash("classify",
                                                        self.opt))
        self._fault_case("after_replace", "classify", fn)

    def test_fault_after_insert_keeps_previous_generation(self):
        def fn():
            classify_scan(self.db, self.sid, progress=lambda m: None,
                          policy_hash=stage_policy_hash("classify",
                                                        self.opt))
        self._fault_case("after_insert", "classify", fn)

    def test_fault_before_commit_keeps_previous_generation(self):
        def fn():
            classify_scan(self.db, self.sid, progress=lambda m: None,
                          policy_hash=stage_policy_hash("classify",
                                                        self.opt))
        self._fault_case("before_commit", "classify", fn)

    def test_recovery_rerun_publishes_new_generation(self):
        os.environ["EDDIE_FAULT_AT"] = "classify:after_replace"
        with self.assertRaises(RuntimeError):
            classify_scan(self.db, self.sid, progress=lambda m: None,
                          policy_hash=stage_policy_hash("classify",
                                                        self.opt))
        os.environ.pop("EDDIE_FAULT_AT")
        classify_scan(self.db, self.sid, progress=lambda m: None,
                      policy_hash=stage_policy_hash("classify", self.opt))
        self.assertEqual(self.db.current_gen(self.sid, "classify"), 2)
        self.assertEqual(self._stage("classify")["status"], "completed")
        self.assertEqual(int(self._stage("classify")["stale"]), 0)
        # old generation rows fully replaced, no duplicates
        n2 = len(self._rows("classifications", gen=2))
        self.assertGreater(n2, 0)
        dup = self.db.conn.execute(
            "SELECT COUNT(*) FROM (SELECT file_id,category FROM "
            "classifications GROUP BY file_id,category HAVING COUNT(*)>1)"
        ).fetchone()[0]
        self.assertEqual(dup, 0)


class TestSensitiveInvalidation(_Base):
    """EDD-017: findings follow the current content of the source."""

    def _scan(self):
        return sensitive_scan(self.db, self.sid, self.opt,
                              progress=lambda m: None,
                              policy_hash=stage_policy_hash("sensitive",
                                                            self.opt))

    def test_added_then_removed_sensitive_never_current(self):
        secret = "ana.secreta@example.invalid"
        p = self.root / "note.txt"
        p.write_text(f"contacto {secret}\n")
        self.rescan()
        stats = self._scan()
        self.assertEqual(stats["files_with_hits"], 1)
        blob = str([tuple(r) for r in self._rows("sensitive")])
        self.assertNotIn(secret, blob)
        # remove it again
        p.write_text("hola\n")
        self.rescan()
        stats = self._scan()
        self.assertEqual(stats["files_with_hits"], 0)
        # EDD-017 core: old findings are NOT represented as current
        self.assertEqual(len(self._rows("sensitive")), 0)
        self.assertEqual(self.db.current_gen(self.sid, "sensitive"), 2)

    def test_failed_assessment_not_clean(self):
        os.environ["EDDIE_FAULT_AT"] = "sensitive:after_replace"
        with self.assertRaises(RuntimeError):
            self._scan()
        os.environ.pop("EDDIE_FAULT_AT")
        st = self._stage("sensitive")
        self.assertEqual(st["status"], "failed")
        self.assertEqual(int(st["stale"]), 1)

    def test_unreadable_file_is_unassessed_not_absent(self):
        # make a file unreadable AFTER discovery -> sensitive stage must
        # record it as unassessed (completed_partial), never silently skip
        p = self.root / "a.csv"
        os.chmod(p, 0o000)
        try:
            stats = self._scan()
        finally:
            os.chmod(p, 0o644)
        self.assertGreaterEqual(stats["files_unassessed"], 1)
        self.assertEqual(self._stage("sensitive")["status"],
                         "completed_partial")


class TestStalenessAndResume(_Base):
    def test_fresh_requires_completed_and_matching_policy(self):
        ph = stage_policy_hash("classify", self.opt)
        self.assertTrue(self.db.stage_is_fresh(self.sid, "classify", ph))
        # different policy fingerprint => never fresh (EDD-020)
        opt2 = ScanOptions()
        opt2.rel_limits = {"max_candidate_pairs": 1}
        ph2 = stage_policy_hash("classify", opt2)
        self.assertFalse(self.db.stage_is_fresh(self.sid, "classify", ph2))
        # never-run stage => not fresh
        self.assertFalse(self.db.stage_is_fresh(self.sid, "quality",
                                                stage_policy_hash(
                                                    "quality", self.opt)))

    def test_invalidate_marks_stale_and_deletes_derived(self):
        assess_scan(self.db, self.sid, progress=lambda m: None,
                    policy_hash=stage_policy_hash("quality", self.opt))
        qid = self.db.conn.execute(
            "SELECT id FROM files WHERE scan_id=? AND rel_path='a.csv'",
            (self.sid,)).fetchone()["id"]
        self.assertTrue(self.db.stage_is_fresh(
            self.sid, "classify",
            stage_policy_hash("classify", self.opt)))
        n = self.db.invalidate_files(self.sid, [qid], reason="test change")
        self.assertGreater(n, 0)
        self.assertFalse(self.db.stage_is_fresh(
            self.sid, "classify",
            stage_policy_hash("classify", self.opt)))
        self.assertEqual(len(self.db.conn.execute(
            "SELECT * FROM quality WHERE file_id=?", (qid,)).fetchall()), 0)

    def test_scanner_invalidates_on_change_and_gone(self):
        from eddie.scanner import Scanner
        # change a.csv
        (self.root / "a.csv").write_text("part_no,cantidad\nX-9,9\n")
        (self.root / "note.txt").unlink()
        Scanner(self.db, self.opt,
                progress=lambda m: None).scan(self.root)
        self.assertFalse(self.db.stage_is_fresh(
            self.sid, "classify",
            stage_policy_hash("classify", self.opt)))
        gone = self.db.conn.execute(
            "SELECT COUNT(*) n FROM files WHERE scan_id=? AND status='gone'",
            (self.sid,)).fetchone()["n"]
        self.assertEqual(gone, 1)
        # derived rows for the gone file were removed
        q = ("SELECT COUNT(*) FROM classifications c JOIN files f "
             "ON f.id=c.file_id WHERE f.status='gone'")
        self.assertEqual(self.db.conn.execute(q).fetchone()[0], 0)

    def test_canonical_twin_invalidation(self):
        from eddie.entities import discover as entity_discover
        # duplicate a.csv so they share content identity
        (self.root / "a_copy.csv").write_text(
            (self.root / "a.csv").read_text())
        from eddie.scanner import Scanner
        Scanner(self.db, self.opt, progress=lambda m: None).scan(self.root)
        self.db.rebuild_contents(self.sid)
        entity_discover(self.db, self.sid, progress=lambda m: None)
        rows = self.db.conn.execute(
            "SELECT id, content_id FROM files WHERE scan_id=? AND "
            "rel_path IN ('a.csv','a_copy.csv')", (self.sid,)).fetchall()
        ids = {r["id"] for r in rows}
        self.assertEqual(len(ids), 2)
        cid = rows[0]["content_id"]
        self.assertEqual(rows[1]["content_id"], cid)
        # invalidate via the NON-canonical twin: the canonical twin's
        # rows must be invalidated too (relationships live on it)
        canon = self.db.conn.execute(
            "SELECT MIN(id) m FROM files WHERE content_id=?",
            (cid,)).fetchone()["m"]
        other = (ids - {canon}).pop()
        self.db.invalidate_files(self.sid, [other], reason="dup changed")
        n = self.db.conn.execute(
            "SELECT COUNT(*) FROM classifications WHERE file_id IN "
            "(?)", (canon,)).fetchone()[0]
        self.assertEqual(n, 0, "canonical twin's derived rows must be "
                               "invalidated together with the duplicate")


class TestPipelineResume(_Base):
    def test_resume_skips_only_fresh_completed_stages(self):
        from eddie.pipeline import run_pipeline
        run_pipeline(self.db, self.sid, self.opt, progress=lambda m: None,
                     report_formats=("json",),
                     out=Path(self.tmp.name) / "rep")
        res = run_pipeline(self.db, self.sid, self.opt,
                           progress=lambda m: None,
                           report_formats=("json",),
                           out=Path(self.tmp.name) / "rep",
                           skip_completed=True)
        # v0.1.3 (EDD-029): skip disposition renamed from
        # 'skipped_already_completed' to 'skipped'; execution disposition
        # and analytical outcome are now separate fields, so the carry
        # assertion is STRENGTHENED, not weakened.
        self.assertEqual(res["stages"]["classify"]["status"], "skipped")
        self.assertEqual(res["stages"]["classify"]["analytical_outcome"],
                         "completed")
        # invalidate -> resume must NOT skip
        fid = self.db.conn.execute(
            "SELECT id FROM files WHERE scan_id=? LIMIT 1",
            (self.sid,)).fetchone()["id"]
        self.db.invalidate_files(self.sid, [fid], reason="x")
        res2 = run_pipeline(self.db, self.sid, self.opt,
                            progress=lambda m: None,
                            report_formats=("json",),
                            out=Path(self.tmp.name) / "rep",
                            skip_completed=True)
        self.assertEqual(res2["stages"]["classify"]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
