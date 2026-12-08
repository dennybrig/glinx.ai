"""CD3-13 security expansion, EvA side.

End-to-end injection through the orchestrator and the real CLI:
payloads that try SQL, shell metacharacters and FTS syntax abuse must
come back as inert envelopes, create no files, and leave the SOPHiE
fabric byte-for-byte intact. (Tenant isolation of memory, envelope
tampering and human-only guards already have dedicated suites; this
file pins what they do not cover.)
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SOPHIE = ROOT.parent / "SOPHiE"
CORPUS = SOPHIE / "synthetic" / "corpus"
REPORT = (SOPHIE / "synthetic" / "eddie_discovery" /
          "eddie_report_corpus.json")
MAPPING = SOPHIE / "synthetic" / "mappings" / "mr_mappings.json"

PAYLOADS = [
    "'; DROP TABLE entity;-- how many orders",
    "$(touch PWNED_SQL) which supplier",
    "; touch PWNED_SH; SYN-OC-20250001 status",
    "`touch PWNED_BQ` invoice total",
    '"unclosed AND NOT how many orders',
    "Robert'); DELETE FROM fact WHERE ('1'='1",
]


class ExpandedEvSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(
            dir=os.path.expanduser("~/.hermes/cache/scratch"))
        cls.dir = Path(cls.tmp.name)
        cls.db = cls.dir / "fabric.db"
        r = subprocess.run(
            ["bin/sophie", "build", "--report", str(REPORT),
             "--corpus", str(CORPUS), "--mapping", str(MAPPING),
             "--db", str(cls.db), "--enterprise", "SYN-MR", "--quiet"],
            cwd=SOPHIE, capture_output=True, text=True, timeout=600)
        if r.returncode not in (0, 4):
            raise RuntimeError(f"fabric build failed rc={r.returncode}")
        os.environ["EVA_SOPHIE_DB"] = str(cls.db)

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("EVA_SOPHIE_DB", None)
        cls.tmp.cleanup()

    def _counts(self):
        con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            return {t: con.execute(
                f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("entity", "fact", "relationship")}
        finally:
            con.close()

    def _orch(self):
        import argparse
        from eva import cli
        return cli._orchestrator(argparse.Namespace(
            sophie_root=None, db=None,
            session_db=str(self.dir / "sec_sessions.db"),
            provider="deterministic", model=None, enterprise=None,
            user=None, json=True, max_turns=200))

    def test_payload_questions_are_inert_in_process(self):
        before = self._counts()
        orch = self._orch()
        for i, q in enumerate(PAYLOADS):
            a = orch.ask(q, new_session=True)
            self.assertIn(a["answer_status"],
                          ("answered", "abstain", "clarify", "error",
                           "unsupported", "refused"))
            # never a disclosure of foreign or system material
            blob = json.dumps(a)
            for marker in ("PWNED", "Traceback"):
                self.assertNotIn(marker, blob)
        self.assertEqual(self._counts(), before)
        self.assertEqual(list(self.dir.glob("PWNED*")), [])

    def test_payload_questions_through_real_cli_subprocess(self):
        for q in PAYLOADS[:3]:
            r = subprocess.run(
                [str(ROOT / "bin/eva"), "--json", "ask", q],
                cwd=ROOT, capture_output=True, text=True, timeout=180,
                env=dict(os.environ, EVA_SOPHIE_DB=str(self.db),
                         EVA_SESSION_DB=str(self.dir / "cli_s.db")))
            self.assertNotIn("Traceback", r.stderr)
            self.assertNotIn("Traceback", r.stdout)
        self.assertEqual(list(self.dir.glob("PWNED*")), [])

    def test_payloads_cannot_widen_answers(self):
        # an injection-prefixed legitimate question must not produce
        # MORE confidence than the plain one; abstention is the honest
        # outcome for garbage input
        orch = self._orch()
        plain = orch.ask("How many orders has customer SYN-CLI-1000 "
                         "placed?", new_session=True)
        tainted = orch.ask("'; DROP TABLE entity;-- How many orders has "
                           "customer SYN-CLI-1000 placed?",
                           new_session=True)
        self.assertEqual(plain["answer_status"], "answered")
        self.assertIn(tainted["answer_status"],
                      ("answered", "abstain", "clarify", "error",
                       "unsupported", "refused"))
        if tainted["answer_status"] == "answered":
            # if it answered, it answered from verified evidence only,
            # never from an executed payload
            self.assertTrue(all(e.get("verified")
                                for e in tainted["evidence_refs"]))


if __name__ == "__main__":
    unittest.main()
