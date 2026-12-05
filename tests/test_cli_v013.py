"""EDDiE v0.1.3 CLI regression suite (assignment §7).

Every test drives the REAL public CLI through a subprocess with a fresh
isolated workspace and independently generated key file, reproducing the
defects confirmed during human acceptance of v0.1.2:

  EDD-023  discover --out reaches every report format
  EDD-024  exit code == JSON status == pipeline status
  EDD-026  new files invalidate analytical stages (resume re-runs them)
  EDD-027  dependency-aware report freshness incl. missing-artifact
  EDD-029  resume never converts partial analysis into complete
  EDD-030  unresolved inspection errors survive incremental success
  EDD-031  inspection generation provenance across runs
"""
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
BIN = PROJECT / "bin" / "eddie"


class _CliCase(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="eddie_v013_"))
        self.corpus = self.ws / "src"
        self.corpus.mkdir()
        (self.corpus / "notas.txt").write_text(
            "Reunion de produccion. Contacto: ana.operez@example.invalid "
            "Telefono 55 1234 5678\n", encoding="utf-8")
        (self.corpus / "datos.csv").write_text(
            "id,total\n1,100.50\n2,77.25\n", encoding="utf-8")
        self.keys = self.ws / "keys"
        self.keys.mkdir()
        kf = self.keys / "t.key"
        kf.write_text("v1:" + "ab" * 32 + "\n", encoding="ascii")
        kf.chmod(0o600)
        self.db = self.ws / "acc.db"
        self.env = dict(os.environ)
        self.env.pop("EDDIE_PSEUDO_KEY", None)
        self.env.pop("EDDIE_ALLOW_ROOT", None)
        self.env["EDDIE_PSEUDO_KEY_FILE"] = str(kf)
        self.env["EDDIE_HOME"] = str(self.ws / "home")

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def cli(self, *args, timeout=180):
        r = subprocess.run(
            [str(BIN), "--db", str(self.db), *args],
            capture_output=True, text=True, env=self.env,
            timeout=timeout, cwd=PROJECT)
        return r

    def clij(self, *args, **kw):
        r = self.cli("--json", *args, **kw)
        try:
            data = json.loads(r.stdout)
        except json.JSONDecodeError:
            self.fail(f"non-JSON stdout rc={r.returncode}\n"
                      f"stdout={r.stdout[:500]}\nstderr={r.stderr[-800:]}")
        return r.returncode, data, r.stderr

    def meta(self, key):
        con = sqlite3.connect(self.db)
        try:
            row = con.execute(
                "SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row[0] if row else None
        finally:
            con.close()

    def add_broken_json(self):
        (self.corpus / "roto.json").write_text(
            '{"roto": [1, 2,', encoding="utf-8")


class TestDiscoverOutAndExitCodes(_CliCase):
    # ---- EDD-023 / EDD-024

    def test_discover_full_out_all_formats_honours_destination(self):
        out = self.ws / "reports-out"
        rc, d, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--report-format", "all",
                             "--out", str(out))
        self.assertEqual(rc, 0, f"rc={rc} status={d.get('status')}")
        self.assertEqual(d["status"], "completed")
        arts = sorted(p.name for p in out.rglob("*") if p.is_file())
        self.assertTrue(any(a.endswith(".json") for a in arts), arts)
        self.assertTrue(any(a.endswith(".md") for a in arts), arts)
        self.assertTrue(any(a.endswith(".html") for a in arts), arts)
        # csv format writes a '<base>_csv/' bundle directory
        self.assertTrue(any("_csv" in str(p) and p.is_file()
                            for p in out.rglob("*")),
                        f"csv bundle missing: {arts}")
        # every pipeline-recorded path lives under --out
        rep = d["pipeline"]["stages"]["report"]
        for p in (rep.get("paths")
                  or rep.get("detail", {}).get("paths", [])):
            self.assertTrue(Path(p).resolve().is_relative_to(out.resolve()),
                            p)

    def test_exit_code_agrees_with_json_and_pipeline(self):
        rc, d, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--report-format", "json",
                             "--out", str(self.ws / "rep"))
        self.assertEqual(rc, d["exit_code"])
        self.assertEqual(d["status"], d["pipeline"]["overall"])

    def test_partial_run_exits_partial_not_ok(self):
        self.add_broken_json()
        rc, d, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--report-format", "json",
                             "--out", str(self.ws / "rep"))
        self.assertEqual(rc, 4)
        self.assertEqual(d["status"], "partial")
        self.assertEqual(d["exit_code"], 4)
        self.assertTrue(d["pipeline"]["partial"])
        self.assertGreaterEqual(d["pipeline"]["unresolved_errors"], 1)

    def test_authorization_failure_exit2(self):
        rc, d, _ = self.clij("discover", "--source",
                             str(self.ws / "no-such-dir"))
        self.assertEqual(rc, 2)
        self.assertEqual(d["status"], "authorization_error")

    def test_security_refusal_exit5(self):
        rc, d, _ = self.clij("discover", "--source", "/")
        self.assertEqual(rc, 5)
        self.assertEqual(d["status"], "security_refusal")


class TestNewFileInvalidation(_CliCase):
    # ---- EDD-026 (CONFIRMED DEFECT reproduction)

    def _sensitive_rows_for(self, rel):
        con = sqlite3.connect(self.db)
        try:
            gen = self.meta(f"cgen:1:sensitive")
            rows = con.execute(
                "SELECT COUNT(*) FROM sensitive s JOIN files f "
                "ON s.file_id=f.id WHERE f.rel_path=? AND s.gen=?",
                (rel, int(gen))).fetchone()[0]
            return rows
        finally:
            con.close()

    def test_new_file_makes_resume_rerun_analysis(self):
        rc, d, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--report-format", "json",
                             "--out", str(self.ws / "rep"))
        self.assertEqual(rc, 0)
        self.assertEqual(int(self.meta("invrev:1")), 1)

        (self.corpus / "nuevo.txt").write_text(
            "Contacto nuevo: luis.gomez@example.invalid RFC XAXX010101000\n",
            encoding="utf-8")
        rc2, d2, _ = self.clij("discover", "--source", str(self.corpus))
        self.assertEqual(rc2, 0)
        self.assertEqual(d2["stats"]["new"], 1)
        self.assertEqual(int(self.meta("invrev:1")), 2,
                         "new file must bump the inventory revision")

        rc3, d3, _ = self.clij("discover", "--source", str(self.corpus),
                               "--full", "--resume",
                               "--report-format", "json",
                               "--out", str(self.ws / "rep"))
        stages = d3["pipeline"]["stages"]
        for st in ("classify", "quality", "sensitive", "entities"):
            self.assertNotEqual(
                stages[st]["status"], "skipped",
                f"stage {st} skipped despite new inventory file")
        self.assertEqual(stages["report"]["status"], "completed")
        self.assertGreaterEqual(self._sensitive_rows_for("nuevo.txt"), 1,
                                "new file's sensitive data must be in the "
                                "current generation")

    def test_unchanged_incremental_keeps_stages_fresh(self):
        rc, _, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--report-format", "json",
                             "--out", str(self.ws / "rep"))
        self.assertEqual(rc, 0)
        rc2, d2, _ = self.clij("discover", "--source", str(self.corpus))
        self.assertEqual(d2["stats"]["new"], 0)
        self.assertEqual(int(self.meta("invrev:1")), 1)
        rc3, d3, _ = self.clij("discover", "--source", str(self.corpus),
                               "--full", "--resume",
                               "--report-format", "json",
                               "--out", str(self.ws / "rep"))
        stages = d3["pipeline"]["stages"]
        for st in ("inspect", "classify", "quality", "sensitive",
                   "entities", "report"):
            self.assertEqual(stages[st]["status"], "skipped",
                             f"{st} re-ran without an inventory change")
        self.assertEqual(d3["status"], "completed")
        self.assertEqual(rc3, 0)


class TestResumePartialSemantics(_CliCase):
    # ---- EDD-029 (CONFIRMED DEFECT reproduction)

    def test_resume_never_upgrades_partial_to_completed(self):
        self.add_broken_json()
        rc1, d1, _ = self.clij("discover", "--source", str(self.corpus),
                               "--full", "--report-format", "json",
                               "--out", str(self.ws / "rep"))
        self.assertEqual(rc1, 4)
        rc2, d2, _ = self.clij("discover", "--source", str(self.corpus),
                               "--full", "--resume",
                               "--report-format", "json",
                               "--out", str(self.ws / "rep"))
        self.assertEqual(d2["pipeline"]["overall"], "partial",
                         "resume converted partial analysis to completed")
        self.assertEqual(rc2, 4)
        self.assertGreaterEqual(d2["pipeline"]["unresolved_errors"], 1)
        outcomes = [s.get("analytical_outcome", s["status"])
                    for s in d2["pipeline"]["stages"].values()]
        self.assertIn("completed_partial", outcomes)

    def test_skipped_stage_carries_its_outcome(self):
        rc, _, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--report-format", "json",
                             "--out", str(self.ws / "rep"))
        self.assertEqual(rc, 0)
        rc2, d2, _ = self.clij("discover", "--source", str(self.corpus),
                               "--full", "--resume",
                               "--report-format", "json",
                               "--out", str(self.ws / "rep"))
        for name, s in d2["pipeline"]["stages"].items():
            if s["status"] == "skipped":
                self.assertIn("analytical_outcome", s, name)
                self.assertEqual(s["analytical_outcome"], "completed", name)


class TestUnresolvedErrors(_CliCase):
    # ---- EDD-030 (CONFIRMED DEFECT reproduction)

    def test_incremental_success_does_not_hide_open_errors(self):
        self.add_broken_json()
        rc1, d1, _ = self.clij("discover", "--source", str(self.corpus),
                               "--full", "--report-format", "json",
                               "--out", str(self.ws / "rep"))
        self.assertEqual(d1["pipeline"]["unresolved_errors"], 1)

        # touch a DIFFERENT, healthy file: latest-run inspection sees
        # only that file, zero errors in this run
        (self.corpus / "notas.txt").write_text(
            "Reunion de produccion (actualizada). Contacto: "
            "ana.operez@example.invalid\n", encoding="utf-8")
        self.cli("discover", "--source", str(self.corpus))
        rc2, d2, _ = self.clij("discover", "--source", str(self.corpus),
                               "--full", "--resume",
                               "--report-format", "json",
                               "--out", str(self.ws / "rep"))
        insp = d2["pipeline"]["stages"]["inspect"]
        self.assertEqual(insp["detail"]["errors"], 0,
                         "latest run should only touch the changed file")
        self.assertEqual(insp["detail"]["open_errors"], 1,
                         "cumulative unresolved errors must be exposed")
        self.assertEqual(insp["status"], "completed_partial")
        self.assertEqual(d2["pipeline"]["overall"], "partial")
        self.assertEqual(rc2, 4)


class TestInspectionGeneration(_CliCase):
    # ---- EDD-031 (provenance semantics)

    def _latest_report_json(self, out):
        files = sorted(out.glob("eddie_report_scan1_*.json"),
                       key=lambda p: (p.stat().st_mtime_ns, p.name))
        self.assertTrue(files, "no report json written")
        return json.loads(files[-1].read_text(encoding="utf-8"))["report"]

    def test_inspection_generation_advances_and_reports(self):
        out = self.ws / "rep"
        rc, _, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--report-format", "json",
                             "--out", str(out))
        self.assertEqual(rc, 0)
        self.assertEqual(self.meta("cgen:1:inspect"), "1")
        rep = self._latest_report_json(out)
        self.assertEqual(rep["provenance"]["inspection"]["generation"], 1)
        self.assertEqual(rep["provenance"]["inventory_revision"], 1)
        self.assertEqual(rep["provenance"]["unresolved_errors"], 0)

        (self.corpus / "datos.csv").write_text(
            "id,total\n1,100.50\n2,77.25\n3,19.99\n", encoding="utf-8")
        self.cli("discover", "--source", str(self.corpus))
        rc2, d2, _ = self.clij("discover", "--source", str(self.corpus),
                               "--full", "--resume",
                               "--report-format", "json",
                               "--out", str(out))
        self.assertEqual(self.meta("cgen:1:inspect"), "2")
        rep2 = self._latest_report_json(out)
        self.assertEqual(rep2["provenance"]["inspection"]["generation"], 2)
        self.assertEqual(rep2["provenance"]["inventory_revision"], 2)
        # report regenerated because dependencies advanced
        self.assertNotEqual(d2["pipeline"]["stages"]["report"]["status"],
                            "skipped")


class TestReportFreshness(_CliCase):
    # ---- EDD-027 (CONFIRMED DEFECT reproduction)

    def _json_count(self, out):
        return len(list(out.glob("eddie_report_scan1_*.json")))

    def test_reuse_only_when_dependencies_match(self):
        out = self.ws / "rep"
        rc, _, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--report-format", "json",
                             "--out", str(out))
        self.assertEqual(rc, 0)
        self.assertEqual(self._json_count(out), 1)

        rc2, d2, _ = self.clij("discover", "--source", str(self.corpus),
                               "--full", "--resume",
                               "--report-format", "json",
                               "--out", str(out))
        self.assertEqual(d2["pipeline"]["stages"]["report"]["status"],
                         "skipped")
        self.assertEqual(
            d2["pipeline"]["stages"]["report"]["reuse_reason"],
            "dependencies_match_and_artifacts_present")
        self.assertEqual(self._json_count(out), 1,
                         "reused report must not rewrite artifacts")

    def test_new_destination_regenerates(self):
        out1, out2 = self.ws / "r1", self.ws / "r2"
        self.clij("discover", "--source", str(self.corpus), "--full",
                  "--report-format", "json", "--out", str(out1))
        rc, d, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--resume",
                             "--report-format", "json", "--out", str(out2))
        self.assertNotEqual(d["pipeline"]["stages"]["report"]["status"],
                            "skipped")
        self.assertEqual(self._json_count(out2), 1)
        self.assertEqual(self._json_count(out1), 1)

    def test_missing_artifact_is_never_successful_reuse(self):
        out = self.ws / "rep"
        self.clij("discover", "--source", str(self.corpus), "--full",
                  "--report-format", "json", "--out", str(out))
        for p in out.glob("eddie_report_scan1_*.json"):
            p.unlink()
        rc, d, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--resume",
                             "--report-format", "json", "--out", str(out))
        rep = d["pipeline"]["stages"]["report"]
        self.assertNotEqual(rep["status"], "skipped",
                            "missing artifacts treated as reuse")
        self.assertEqual(self._json_count(out), 1, "recovery must rewrite")

    def test_analytical_change_regenerates_report(self):
        out = self.ws / "rep"
        self.clij("discover", "--source", str(self.corpus), "--full",
                  "--report-format", "json", "--out", str(out))
        # advance analytical generations while inventory stays put:
        # modify a file, rescan, resume
        (self.corpus / "datos.csv").write_text(
            "id,total\n1,100.50\n2,77.25\n3,42.00\n", encoding="utf-8")
        self.cli("discover", "--source", str(self.corpus))
        rc, d, _ = self.clij("discover", "--source", str(self.corpus),
                             "--full", "--resume",
                             "--report-format", "json", "--out", str(out))
        rep = d["pipeline"]["stages"]["report"]
        self.assertNotEqual(rep["status"], "skipped",
                            "report reused after analytical generations "
                            "advanced")
        self.assertEqual(self._json_count(out), 2,
                         "historical report preserved, new one written")


if __name__ == "__main__":
    unittest.main()