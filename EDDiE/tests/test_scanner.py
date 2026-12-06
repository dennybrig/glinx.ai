import os
import shutil
import tempfile
import unittest
from pathlib import Path

from eddie.config import ScanOptions
from eddie.db import DataStore
from eddie.scanner import AuthorizationError, Scanner
from tests.fixtures import corpus_dir, tree_fingerprint


class ScanTestCase(unittest.TestCase):
    def setUp(self):
        self.corpus = corpus_dir()
        self.tmp = tempfile.TemporaryDirectory(prefix="eddie-scan-")
        self.addCleanup(self.tmp.cleanup)
        self.db = DataStore(Path(self.tmp.name) / "t.db")

    def run_scan(self, dry_run=False, **kw):
        opt = ScanOptions(**kw)
        return Scanner(self.db, opt, progress=lambda m: None, dry_run=dry_run)


class TestScanBasics(ScanTestCase):
    def test_full_scan_counts(self):
        sid, stats = self.run_scan().scan(self.corpus)
        disk_files = sum(1 for p in self.corpus.rglob("*")
                         if p.is_file() and not p.is_symlink())
        self.assertEqual(stats.files, disk_files)
        scan = self.db.get_scan(sid)
        self.assertEqual(scan["status"], "completed")

    def test_no_files_dropped_under_concurrency(self):
        sid, stats = self.run_scan(max_workers=8).scan(self.corpus)
        disk_files = sum(1 for p in self.corpus.rglob("*")
                         if p.is_file() and not p.is_symlink())
        self.assertEqual(stats.files, disk_files)

    def test_hashing_complete(self):
        sid, _ = self.run_scan().scan(self.corpus)
        n = self.db.conn.execute(
            "SELECT COUNT(*) FROM files WHERE scan_id=? AND kind='file' "
            "AND status='ok' AND sha256 IS NULL", (sid,)).fetchone()[0]
        self.assertEqual(n, 0)

    def test_directories_and_symlinks_recorded(self):
        sid, stats = self.run_scan().scan(self.corpus)
        self.assertGreater(stats.dirs, 5)
        self.assertEqual(stats.symlinks, 1)

    def test_incremental_rescan_skips_unchanged(self):
        sid, _ = self.run_scan().scan(self.corpus)
        _, stats2 = self.run_scan().scan(self.corpus)
        self.assertGreater(stats2.unchanged, 10)
        self.assertEqual(stats2.new, 0)
        # nothing marked gone
        gone = self.db.conn.execute(
            "SELECT COUNT(*) FROM files WHERE scan_id=? AND status='gone'",
            (sid,)).fetchone()[0]
        self.assertEqual(gone, 0)


class TestScanAuthorization(ScanTestCase):
    def test_missing_source_rejected(self):
        with self.assertRaises(AuthorizationError):
            self.run_scan().scan("/nonexistent/path/xyz123")

    def test_file_not_dir_rejected(self):
        with self.assertRaises(AuthorizationError):
            self.run_scan().scan(self.corpus / "LEEME_SINTETICO.txt")

    def test_filesystem_root_refused_by_default(self):
        with self.assertRaises(AuthorizationError) as cm:
            self.run_scan().scan("/")
        self.assertIn("root", str(cm.exception))

    def test_symlink_escape_refused_not_followed(self):
        sid, stats = self.run_scan().scan(self.corpus)
        self.assertEqual(stats.refused_symlinks, 1)
        row = self.db.conn.execute(
            "SELECT * FROM files WHERE scan_id=? AND error_type="
            "'symlink_escape'", (sid,)).fetchone()
        self.assertIsNotNone(row)
        # /etc/passwd content must never be stored anywhere
        hits = self.db.conn.execute(
            "SELECT COUNT(*) FROM inspections WHERE payload_json LIKE "
            "'%root:x:0:0%'").fetchone()[0]
        self.assertEqual(hits, 0)


class TestScanSourceIntegrity(ScanTestCase):
    def test_scan_never_modifies_source(self):
        before = tree_fingerprint(self.corpus)
        self.run_scan().scan(self.corpus)
        self.run_scan().scan(self.corpus)   # second pass incl. incremental
        after = tree_fingerprint(self.corpus)
        self.assertEqual(before, after)

    def test_no_new_files_created_in_source(self):
        names_before = sorted(
            str(p.relative_to(self.corpus)) for p in self.corpus.rglob("*"))
        self.run_scan(hash_mode="full").scan(self.corpus)
        names_after = sorted(
            str(p.relative_to(self.corpus)) for p in self.corpus.rglob("*"))
        self.assertEqual(names_before, names_after)


class TestResumability(ScanTestCase):
    def test_partial_scan_then_resume(self):
        # simulate interrupted scan with tiny file cap
        sid, stats = self.run_scan(max_files=5).scan(self.corpus)
        scan = self.db.get_scan(sid)
        self.assertNotEqual(scan["status"], "completed")
        seen_after_partial = stats.files
        # bounded concurrency means in-flight files may also land
        self.assertLessEqual(seen_after_partial, 40)
        # resume without limit
        sid2, stats2 = self.run_scan().scan(self.corpus)
        self.assertEqual(sid2, sid)  # same scan resumed
        scan2 = self.db.get_scan(sid2)
        self.assertEqual(scan2["status"], "completed")
        total = self.db.conn.execute(
            "SELECT COUNT(*) FROM files WHERE scan_id=? AND kind='file' "
            "AND status='ok'", (sid2,)).fetchone()[0]
        disk_files = sum(1 for p in self.corpus.rglob("*")
                         if p.is_file() and not p.is_symlink())
        self.assertEqual(total, disk_files)

    def test_fresh_scan_supersedes_running(self):
        self.run_scan(max_files=4).scan(self.corpus)
        sid2, _ = self.run_scan().scan(self.corpus, new_scan=True)
        older = [s for s in self.db.conn.execute(
            "SELECT status FROM scans WHERE scan_id<>?", (sid2,))]
        self.assertTrue(any(s["status"] == "superseded" for s in older))


class TestGoneDetection(ScanTestCase):
    def test_deleted_file_marked_gone(self):
        work = Path(self.tmp.name) / "src"
        shutil.copytree(self.corpus, work, symlinks=True)
        sid, _ = self.run_scan().scan(work)
        victim = work / "Catalogos" / "especificaciones_tecnicas.csv"
        victim.unlink()
        _, _ = self.run_scan().scan(work)
        row = self.db.conn.execute(
            "SELECT status FROM files WHERE scan_id=? AND rel_path=?",
            (sid, "Catalogos/especificaciones_tecnicas.csv")).fetchone()
        self.assertEqual(row["status"], "gone")


class TestDryRun(ScanTestCase):
    def test_dry_run_writes_nothing(self):
        self.run_scan(dry_run=True).scan(self.corpus)
        n = self.db.conn.execute(
            "SELECT COUNT(*) FROM files").fetchone()[0]
        self.assertEqual(n, 0)


if __name__ == "__main__":
    unittest.main()
