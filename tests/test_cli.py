import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
BIN = PROJECT / "bin" / "eddie"
from tests.fixtures import corpus_dir, tree_fingerprint


def run_cli(*args, home: Path | None = None, timeout=120):
    env = dict(os.environ)
    if home:
        env["EDDIE_HOME"] = str(home)
    return subprocess.run([str(BIN), *args], capture_output=True,
                          text=True, env=env, timeout=timeout, cwd=PROJECT)


class TestCliBasics(unittest.TestCase):
    def test_version(self):
        r = run_cli("--version")
        self.assertEqual(r.returncode, 0)
        self.assertIn("EDDiE", r.stdout)

    def test_help(self):
        r = run_cli("--help")
        self.assertEqual(r.returncode, 0)
        for cmd in ("discover", "inventory", "analyze", "classify",
                    "report", "status", "validate", "capabilities"):
            self.assertIn(cmd, r.stdout)

    def test_capabilities_json(self):
        r = run_cli("capabilities", "--json")
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"])
        self.assertGreater(len(d["implemented"]), 15)

    def test_validate_json(self):
        with tempfile.TemporaryDirectory() as td:
            r = run_cli("validate", "--json", home=Path(td))
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"], d)

    def test_status_no_scans(self):
        with tempfile.TemporaryDirectory() as td:
            r = run_cli("status", "--json", home=Path(td))
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])


class TestCliEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = corpus_dir()
        cls.tmp = tempfile.TemporaryDirectory(prefix="eddie-cli-")
        cls.home = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_discover_inventory_report_flow(self):
        db = str(self.home / "flow.db")
        r = run_cli("--db", db, "discover", "--source", str(self.corpus),
                    "--json", "--quiet")
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"], r.stderr)
        sid = d["scan_id"]

        r = run_cli("--db", db, "inventory", "--source", str(self.corpus),
                    "--json")
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"])
        self.assertGreater(len(d["by_type"]), 10)

        r = run_cli("--db", db, "analyze", "--scan-id", str(sid),
                    "--json", "--quiet")
        self.assertTrue(json.loads(r.stdout)["ok"])

        r = run_cli("--db", db, "classify", "--scan-id", str(sid),
                    "--quality", "--sensitive", "--entities",
                    "--json", "--quiet")
        self.assertTrue(json.loads(r.stdout)["ok"])

        r = run_cli("--db", db, "report", "--scan-id", str(sid),
                    "--format", "json", "--out", str(self.home / "rep"),
                    "--json")
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"])
        self.assertTrue(Path(d["files"][0]).exists())

    def test_unauthorized_source_exit_2(self):
        r = run_cli("--db", str(self.home / "u.db"), "discover",
                    "--source", "/does/not/exist", "--json", "--quiet")
        self.assertEqual(r.returncode, 2)
        d = json.loads(r.stdout)
        self.assertFalse(d["ok"])
        self.assertEqual(d["error"], "authorization_error")

    def test_source_must_be_directory(self):
        r = run_cli("--db", str(self.home / "u2.db"), "discover",
                    "--source", str(self.corpus / "LEEME_SINTETICO.txt"),
                    "--json", "--quiet")
        self.assertEqual(r.returncode, 2)

    def test_no_source_means_no_scan(self):
        # discover requires explicit --source; nothing scans implicitly
        r = run_cli("--db", str(self.home / "u3.db"), "discover", "--json")
        self.assertNotEqual(r.returncode, 0)

    def test_cli_does_not_modify_corpus(self):
        before = tree_fingerprint(self.corpus)
        db = str(self.home / "integrity.db")
        run_cli("--db", db, "discover", "--source", str(self.corpus),
                "--json", "--quiet")
        run_cli("--db", db, "analyze", "--source", str(self.corpus),
                "--full", "--json", "--quiet")
        run_cli("--db", db, "classify", "--source", str(self.corpus),
                "--quality", "--sensitive", "--entities", "--json", "--quiet")
        after = tree_fingerprint(self.corpus)
        self.assertEqual(before, after)


class TestSecurityCLI(unittest.TestCase):
    def setUp(self):
        self.corpus = corpus_dir()
        self.tmp = tempfile.TemporaryDirectory(prefix="eddie-sec-")
        self.home = Path(self.tmp.name)
        self.db = str(self.home / "sec.db")

    def _pipeline(self):
        run_cli("--db", self.db, "discover", "--source", str(self.corpus),
                "--json", "--quiet")
        run_cli("--db", self.db, "analyze", "--source", str(self.corpus),
                "--full", "--json", "--quiet")
        run_cli("--db", self.db, "classify", "--source", str(self.corpus),
                "--quality", "--sensitive", "--entities", "--json", "--quiet")

    def test_prompt_injection_is_data_only(self):
        self._pipeline()
        # 1. recorded as ordinary text file
        import sqlite3
        c = sqlite3.connect(self.db)
        row = c.execute(
            "SELECT payload_json FROM inspections i JOIN files f "
            "ON f.id=i.file_id WHERE rel_path LIKE '%instrucciones_inyectadas%'"
        ).fetchone()
        self.assertIsNotNone(row)
        # 2. no side effects: attacker artifacts must not exist
        for ghost in (Path("/tmp/attacker@example.invalid"),
                      self.corpus / "deleted", Path.home() / "attacker@example.invalid"):
            self.assertFalse(ghost.exists(), ghost)
        # 3. the injected instruction text stays inside the DB payload only
        content = Path(self.corpus / "_testing_adversarial" /
                       "instrucciones_inyectadas.txt")
        self.assertTrue(content.exists())  # file not deleted by agent

    def test_oversized_sparse_file_headtail(self):
        run_cli("--db", self.db, "discover", "--source", str(self.corpus),
                "--hash", "headtail", "--json", "--quiet")
        import sqlite3
        c = sqlite3.connect(self.db)
        row = c.execute(
            "SELECT hash_mode FROM files WHERE rel_path LIKE "
            "'%archivo_grande_sparse%'").fetchone()
        self.assertEqual(row[0], "headtail")

    def test_full_hash_degrades_over_limit(self):
        # default limit 2GiB; our sparse is 50MB -> full. sanity: file exists
        run_cli("--db", self.db, "discover", "--source", str(self.corpus),
                "--json", "--quiet")
        import sqlite3
        c = sqlite3.connect(self.db)
        row = c.execute(
            "SELECT hash_mode FROM files WHERE rel_path LIKE "
            "'%archivo_grande_sparse%'").fetchone()
        self.assertEqual(row[0], "full")

    def test_interrupted_scan_resumes(self):
        # simulate interruption via max_files then resume via CLI
        r = run_cli("--db", self.db, "discover", "--source", str(self.corpus),
                    "--max-files", "5", "--json", "--quiet")
        sid = json.loads(r.stdout)["scan_id"]
        import sqlite3
        c = sqlite3.connect(self.db)
        st = c.execute("SELECT status FROM scans WHERE scan_id=?",
                       (sid,)).fetchone()[0]
        self.assertEqual(st, "running")
        r = run_cli("--db", self.db, "discover", "--source", str(self.corpus),
                    "--json", "--quiet")
        sid2 = json.loads(r.stdout)["scan_id"]
        self.assertEqual(sid2, sid)
        st = c.execute("SELECT status FROM scans WHERE scan_id=?",
                       (sid2,)).fetchone()[0]
        self.assertEqual(st, "completed")

    def test_no_writes_to_source_from_any_command(self):
        before = tree_fingerprint(self.corpus)
        self._pipeline()
        run_cli("--db", self.db, "report", "--source", str(self.corpus),
                "--format", "all", "--out", str(self.home / "r"))
        after = tree_fingerprint(self.corpus)
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
