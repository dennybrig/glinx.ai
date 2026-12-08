"""CD3-004 EvA side: conflicts_report must EXPLAIN conflicts (both
claims, systems, verdict) from view_conflicts, citing record-level
evidence — via the real tool contract on a real fabric."""
import argparse
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOPHIE = ROOT.parent / "SOPHiE"
CORPUS = SOPHIE / "synthetic" / "corpus"
REPORT = SOPHIE / "synthetic" / "eddie_discovery" \
    / "eddie_report_corpus.json"
MAPPING = SOPHIE / "synthetic" / "mappings" / "mr_mappings.json"


class ConflictExplanationTests(unittest.TestCase):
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
        cls.tmp.cleanup()

    def _orch(self, name):
        from eva import cli
        return cli._orchestrator(argparse.Namespace(
            sophie_root=None, db=None,
            session_db=str(self.dir / f"{name}.db"),
            provider="deterministic", model=None, enterprise=None,
            user=None, json=True, max_turns=200))

    def test_conflict_question_explains_both_claims(self):
        o = self._orch("conf")
        a = o.ask("Are there conflicting values in the knowledge "
                  "fabric?", new_session=True)
        self.assertEqual(a["answer_status"], "answered")
        self.assertTrue(a["conflicts"],
                        "conflict lines must be enumerated, not just "
                        "counted")
        # find the cross-system country conflict (real fixture)
        cross = [c for c in a["conflicts"]
                 if "ERP-SQLITE reports" in c and "ERP-CSV reports" in c]
        self.assertTrue(cross,
                        f"no two-system conflict in {a['conflicts'][:2]}")
        line = cross[0]
        self.assertIn("UNRESOLVED", line,
                      "default build has no policy: the verdict must "
                      "say UNRESOLVED, never invent a preference")
        # record-level evidence cited for the competing claims
        ev = [e for e in a["evidence_refs"]
              if e.get("kind") == "evidence_id" and "claim by"
              in str(e.get("supports", ""))]
        self.assertGreaterEqual(len(ev), 2)

    def test_spanish_conflict_question(self):
        o = self._orch("conf_es")
        a = o.ask("Hay valores con conflictos o contradicciones en la "
                  "malla de conocimiento?", new_session=True)
        self.assertEqual(a["answer_status"], "answered")
        self.assertTrue(a["conflicts"])

    def test_limitations_disclose_governance_semantics(self):
        o = self._orch("conf_lim")
        a = o.ask("Are there conflicting values in the knowledge "
                  "fabric?", new_session=True)
        joined = " ".join(a["limitations"])
        self.assertIn("strict", joined,
                      "answers must disclose that conflicted claims "
                      "never enter strict calculations")


if __name__ == "__main__":
    unittest.main()
