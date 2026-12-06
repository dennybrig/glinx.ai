import html as htmlmod
import json
import tempfile
import unittest
from pathlib import Path

from eddie.analyze import analyze_scan
from eddie.classify import classify_scan
from eddie.config import ScanOptions
from eddie.db import DataStore
from eddie.reports import build_report, write_report
from eddie.scanner import Scanner
from tests.fixtures import corpus_dir


class TestReports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = corpus_dir()
        cls.tmp = tempfile.TemporaryDirectory(prefix="eddie-rep-")
        cls.db = DataStore(Path(cls.tmp.name) / "rep.db")
        opt = ScanOptions()
        cls.sid, _ = Scanner(cls.db, opt, progress=lambda m: None).scan(
            cls.corpus)
        analyze_scan(cls.db, cls.sid, opt, progress=lambda m: None)
        classify_scan(cls.db, cls.sid, progress=lambda m: None)
        cls.out = Path(cls.tmp.name) / "reports"

    def _model(self):
        return build_report(self.db, self.sid)["report"]

    def test_model_sections_complete(self):
        m = self._model()
        for key in ("format_distribution", "directories", "spreadsheets",
                    "databases", "email_collections", "business_categories",
                    "duplicates", "quality", "sensitive_information",
                    "inaccessible_files", "unsupported_formats",
                    "relationships", "ingestion_complexity",
                    "ingestion_priorities", "erp_related", "largest_files"):
            self.assertIn(key, m["sections"], key)
        self.assertEqual(m["scan"]["evidence_level"], "VERIFIED")

    def test_summary_matches_db(self):
        m = self._model()
        n = self.db.conn.execute(
            "SELECT COUNT(*) c FROM files WHERE scan_id=? AND kind='file' "
            "AND status='ok'", (self.sid,)).fetchone()["c"]
        self.assertEqual(m["summary"]["files"], n)

    def test_duplicates_reported(self):
        m = self._model()
        self.assertGreaterEqual(len(m["sections"]["duplicates"]["groups"]), 2)

    def test_all_formats_write(self):
        for fmt in ("json", "markdown", "html"):
            p = write_report(self.db, self.sid, fmt, self.out / fmt)
            self.assertTrue(p.exists() and p.stat().st_size > 500, fmt)
        d = write_report(self.db, self.sid, "csv", self.out / "csv")
        self.assertTrue((d / "summary.csv").exists())
        self.assertTrue((d / "formats.csv").exists())

    def test_html_is_escaped_and_branded(self):
        p = write_report(self.db, self.sid, "html", self.out / "html")
        content = p.read_text(encoding="utf-8")
        # no raw script element injected from corpus content
        self.assertNotIn("<script>", content)
        self.assertNotIn("onerror=", content)
        self.assertIn("EDDiE", content)
        self.assertIn("GLINX", content)
        # malicious h1 text from corpus must appear only escaped
        self.assertNotIn("<b>Sint", content)

    def test_html_escapes_hostile_path(self):
        # craft a hostile filename scan
        hostile = Path(self.tmp.name) / 'src'
        hostile.mkdir(exist_ok=True)
        eviltxt = hostile / '<img src=x onerror=alert(1)>.txt'
        eviltxt.write_text("hi")
        hdb = DataStore(Path(self.tmp.name) / "hostile.db")
        opt = ScanOptions()
        hid, _ = Scanner(hdb, opt, progress=lambda m: None).scan(hostile)
        p = write_report(hdb, hid, "html", self.out / "hostile")
        content = p.read_text(encoding="utf-8")
        self.assertNotIn("<img src=x onerror", content)
        self.assertIn(htmlmod.escape("<img src=x onerror=alert(1)>.txt"),
                      content)

    def test_markdown_contains_key_sections(self):
        p = write_report(self.db, self.sid, "markdown", self.out / "md")
        text = p.read_text(encoding="utf-8")
        for needle in ("Executive summary", "Format distribution",
                       "Recommended ingestion priorities",
                       "Explicit uncertainties and limitations"):
            self.assertIn(needle, text)

    def test_json_valid(self):
        p = write_report(self.db, self.sid, "json", self.out / "json")
        data = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(data["report"]["product"], "EDDiE")


if __name__ == "__main__":
    unittest.main()
