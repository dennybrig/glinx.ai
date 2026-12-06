"""EDD-016: secure filesystem access (SafeRoot) adversarial tests.

Attack scenarios: path traversal, symlink substitution (file and
parent-directory), special files (FIFO), and discovery-to-inspection
file replacement (TOCTOU window). Each test proves EDDiE refuses the
unsafe access AND never ingests the outside content.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from eddie.analyze import analyze_scan
from eddie.config import ScanOptions
from eddie.db import DataStore
from eddie.safefile import (PathEscapeError, SafeAccessError, SafeRoot,
                            SourceChangedError, SpecialFileError,
                            SymlinkError)
from eddie.scanner import Scanner
from eddie.sensitive import sensitive_scan

OUTSIDE_SECRET = "OUTSIDE-OF-ROOT-SECRET-DO-NOT-INGEST"


def make_corpus(root: Path) -> Path:
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.txt").write_text("normal file one\n")
    (root / "docs" / "b.csv").write_text("part_no,cantidad\nX-1,3\n")
    return root


class TestSafeRootUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="eddie-safe-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "src"
        make_corpus(self.root)
        self.outside = Path(self.tmp.name) / "outside.txt"
        self.outside.write_text(OUTSIDE_SECRET)
        self.safe = SafeRoot(self.root)

    def _kinds(self, fn, *a, **kw):
        try:
            fn(*a, **kw)
            return None
        except SafeAccessError as e:
            return e.kind

    def test_normal_open_works(self):
        f, st = self.safe.open("docs/a.txt")
        with f:
            self.assertEqual(f.read(), b"normal file one\n")
        self.assertTrue(st.st_size > 0)

    def test_path_traversal_rejected(self):
        self.assertEqual(self._kinds(self.safe.open, "../outside.txt"),
                         "path_escape")
        self.assertEqual(self._kinds(self.safe.open, "docs/../../outside.txt"),
                         "path_escape")
        self.assertEqual(self._kinds(self.safe.open, str(self.outside)),
                         "path_escape")
        self.assertEqual(self._kinds(self.safe.open, "/etc/passwd"),
                         "path_escape")

    def test_final_component_symlink_refused_even_inside_root(self):
        link = self.root / "docs" / "link.txt"
        link.symlink_to(self.outside)
        self.assertEqual(self._kinds(self.safe.open, "docs/link.txt"),
                         "symlink_escape")
        # even a symlink that targets INSIDE the tree is refused:
        inside_link = self.root / "docs" / "ilink.txt"
        inside_link.symlink_to(self.root / "docs" / "a.txt")
        self.assertEqual(self._kinds(self.safe.open, "docs/ilink.txt"),
                         "symlink_escape")

    def test_parent_directory_symlink_refused(self):
        escape = self.root / "escape"
        escape.symlink_to(Path(self.tmp.name), target_is_directory=True)
        kind = self._kinds(self.safe.open, "escape/outside.txt")
        self.assertIn(kind, ("symlink_escape", "path_escape"),
                      "traversal through a symlinked directory must be "
                      "refused (kernel reports ENOTDIR or ELOOP)")
        self.assertNotEqual(kind, None)

    def test_special_files_refused(self):
        import os as _os
        fifo = self.root / "docs" / "pipe"
        _os.mkfifo(fifo)
        self.assertEqual(self._kinds(self.safe.open, "docs/pipe"),
                         "special_file")

    def test_replaced_file_detected_via_inode(self):
        p = self.root / "docs" / "a.txt"
        st0 = p.stat()
        expected = {"dev": st0.st_dev, "ino": st0.st_ino,
                    "size": st0.st_size, "mtime_ns": st0.st_mtime_ns}
        # attacker replaces the file between discovery and use
        p.unlink()
        decoy = self.root / "docs" / "decoy.txt"
        decoy.write_text("x")  # consume the freed inode so the swap
        p.write_text("EVIL CONTENT" + "x" * (st0.st_size - 12))
        os.utime(p, ns=(st0.st_atime_ns, st0.st_mtime_ns))  # hide mtime
        self.assertEqual(
            self._kinds(self.safe.open, "docs/a.txt", expected=expected),
            "source_changed",
            "inode swap with hidden mtime must still be refused")

    def test_modified_file_detected_via_mtime(self):
        p = self.root / "docs" / "b.csv"
        st0 = p.stat()
        expected = {"dev": st0.st_dev, "ino": st0.st_ino,
                    "size": st0.st_size, "mtime_ns": st0.st_mtime_ns}
        p.write_text("part_no,cantidad\nX-2,9999\n")
        self.assertEqual(
            self._kinds(self.safe.open, "docs/b.csv", expected=expected),
            "source_changed")

    def test_read_bound_enforced(self):
        self.assertEqual(
            self._kinds(self.safe.open, "docs/a.txt", max_bytes=4),
            "safe_access_error")

    def test_validate_row(self):
        row = {"dev": 1, "ino": 2, "size": 3, "mtime_ns": 4}
        self.assertEqual(self.safe.validate_row(row), row)
        self.assertIsNone(self.safe.validate_row({}))

    def test_non_directory_root(self):
        with self.assertRaises(PathEscapeError):
            SafeRoot(self.outside)


class TestAnalysisRefusals(unittest.TestCase):
    """Integration: after discovery, hostile replacement must be refused
    by inspect and by the sensitive scan, and outside content must never
    reach the database."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="eddie-safeint-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "src"
        make_corpus(self.root)
        self.outside = Path(self.tmp.name) / "outside.txt"
        self.outside.write_text(
            f"secret {OUTSIDE_SECRET} ana@secret.example.invalid")
        self.db = DataStore(Path(self.tmp.name) / "safe.db")
        opt = ScanOptions()
        self.sid, stats = Scanner(self.db, opt,
                                  progress=lambda m: None).scan(self.root)
        self.opt = opt

    def _db_blob(self) -> str:
        # every persisted byte from every text column of every table
        parts = []
        for (t,) in self.db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"):
            for row in self.db.conn.execute(f"SELECT * FROM {t}"):
                parts.extend(str(v) for v in row if v is not None)
        return "\n".join(parts)

    def test_scanner_persists_identity(self):
        r = self.db.conn.execute(
            "SELECT dev, ino, size, mtime_ns FROM files "
            "WHERE scan_id=? AND rel_path='docs/a.txt'",
            (self.sid,)).fetchone()
        self.assertIsNotNone(r["dev"])
        self.assertIsNotNone(r["ino"])

    def test_symlink_substitution_before_inspection(self):
        f = self.root / "docs" / "a.txt"
        f.unlink()
        f.symlink_to(self.outside)
        stats = analyze_scan(self.db, self.sid, self.opt,
                             progress=lambda m: None)
        self.assertGreaterEqual(stats.get("security_refused", 0), 1)
        self.assertNotIn(OUTSIDE_SECRET, self._db_blob())
        # refused file recorded as an error inspection, never as clean
        r = self.db.conn.execute(
            "SELECT i.capability, i.payload_json p FROM inspections i "
            "JOIN files f ON f.id=i.file_id "
            "WHERE f.scan_id=? AND f.rel_path='docs/a.txt'",
            (self.sid,)).fetchone()
        self.assertEqual(r["capability"], "error")
        self.assertIn("symlink", r["p"])

    def test_inode_replacement_before_inspection(self):
        f = self.root / "docs" / "a.txt"
        st0 = f.stat()
        f.unlink()
        (self.root / "docs" / "decoy.txt").write_text("x")  # take old inode
        f.write_text(f"evil {OUTSIDE_SECRET}")
        os.utime(f, ns=(st0.st_atime_ns, st0.st_mtime_ns))
        os.chmod(f, 0o644)
        stats = analyze_scan(self.db, self.sid, self.opt,
                             progress=lambda m: None)
        self.assertGreaterEqual(stats.get("source_changed", 0), 1)
        self.assertNotIn(OUTSIDE_SECRET, self._db_blob())

    def test_sensitive_scan_refuses_symlink_and_records_failure(self):
        f = self.root / "docs" / "a.txt"
        f.unlink()
        f.symlink_to(self.outside)
        stats = sensitive_scan(self.db, self.sid, self.opt,
                               progress=lambda m: None)
        self.assertGreaterEqual(stats["files_unassessed"], 1)
        reasons = {x["reason"] for x in stats["failures"]}
        self.assertIn("symlink_escape", reasons)
        self.assertNotIn(OUTSIDE_SECRET, self._db_blob())
        # EDD-017: unassessed != clean; the stage is completed_partial
        self.assertEqual(stats["files_unassessed"], 1)


if __name__ == "__main__":
    unittest.main()
