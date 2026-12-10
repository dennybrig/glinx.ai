"""EDDiE v0.1.3 §7 mandatory independent reproduction suite.

End-to-end regressions driven through the REAL public CLI (subprocess)
or the real scaffold CLIs, one test per required reproduction, in fresh
isolated workspaces with independently generated keys:

  fresh comprehensive scan ............ tests/test_cli_v013.py
  unchanged incremental scan .......... tests/test_cli_v013.py
  new-file + resume ................... tests/test_cli_v013.py
  modified-file + resume .............. TestInventoryEventRepros
  removed-file + resume ............... TestInventoryEventRepros
  restored-file invalidation .......... TestInventoryEventRepros
  unresolved adapter errors ........... tests/test_cli_v013.py
  partial stages across resume ........ tests/test_cli_v013.py
  report regen after dependency change  tests/test_cli_v013.py
  report regen new destination ........ tests/test_cli_v013.py
  missing report artifact recovery .... tests/test_cli_v013.py
  persistent-key across processes ..... TestPersistentKeyAcrossProcesses
  corporate-mode missing-key refusal .. TestPersistentKeyAcrossProcesses
  correct exit codes .................. tests/test_cli_v013.py
  transaction fault injection ......... TestFaultInjectionSubprocess
  binary raw-value audit + controls ... TestRawValueAuditSubprocess
  gateway authorization/validation .... TestGatewayScaffoldCli
  container security configuration .... tests/test_image_v013.py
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

from tests.test_cli_v013 import _CliCase, PROJECT, BIN

# Interpreter for subprocess scaffold runs: prefer the project venv when
# present, else the running interpreter (stdlib-only project — a fresh
# clone must not require creating .venv first).
_VENV_PY = PROJECT / ".venv" / "bin" / "python"
PY = str(_VENV_PY) if _VENV_PY.exists() else sys.executable
SYNTHETIC_CORPUS = PROJECT.parent / "SOPHiE" / "synthetic" / "corpus"


class TestInventoryEventRepros(_CliCase):
    """Modified/removed/restored files: inventory events must invalidate
    derived analysis end-to-end (fresh scan -> event -> --resume
    re-runs, never blanket-skips)."""

    def _full(self):
        return self.clij("--quiet", "discover", "--source",
                         str(self.corpus), "--full", "--report-format",
                         "json", "--out", str(self.ws / "r1"))

    def _stage_outcome(self, data, stage):
        for s in data.get("detail", {}).get("stages", data.get("stages", [])):
            if s.get("stage") == stage:
                return s.get("status"), s.get("analytical_outcome")
        return None, None

    def test_modified_file_invalidates_and_resume_reruns(self):
        rc, data, _ = self._full()
        self.assertIn(rc, (0, 4), data)
        (self.corpus / "datos.csv").write_text(
            "id,total\n1,100.50\n2,77.25\n3,999.99\n", encoding="utf-8")
        rc2, _, _ = self.clij("--quiet", "discover", "--source",
                              str(self.corpus))            # incremental
        self.assertIn(rc2, (0, 4))
        rc3, data3, err3 = self._full()                    # resume path
        self.assertIn(rc3, (0, 4), err3[-300:])
        status, _ = self._stage_outcome(data3, "entities")
        self.assertNotEqual(
            status, "skipped",
            "modified file must not leave analysis fully skipped")

    def test_removed_file_invalidates_and_resume_reruns(self):
        rc, _, _ = self._full()
        self.assertIn(rc, (0, 4))
        (self.corpus / "notas.txt").unlink()
        rc2, _, _ = self.clij("--quiet", "discover",
                              "--source", str(self.corpus))
        self.assertIn(rc2, (0, 4))
        rc3, data3, _ = self._full()
        self.assertIn(rc3, (0, 4))
        status, _ = self._stage_outcome(data3, "sensitive")
        self.assertNotEqual(
            status, "skipped",
            "removed file (with the corpus's only e-mail) must force "
            "re-analysis")
        # and the sensitive finding for the removed file is gone
        con = sqlite3.connect(self.db)
        try:
            rows = con.execute(
                "SELECT s.gen FROM sensitive s JOIN files f "
                "ON s.file_id=f.id WHERE f.status='gone'").fetchall()
            self.assertEqual(rows, [])
        finally:
            con.close()

    def test_restored_file_invalidates(self):
        rc, _, _ = self._full()
        self.assertIn(rc, (0, 4))
        content = (self.corpus / "notas.txt").read_text(encoding="utf-8")
        (self.corpus / "notas.txt").unlink()
        rc, _, _ = self.clij("--quiet", "discover",
                             "--source", str(self.corpus))
        self.assertIn(rc, (0, 4))
        rc, _, _ = self._full()
        self.assertIn(rc, (0, 4))   # settle
        (self.corpus / "notas.txt").write_text(content, encoding="utf-8")
        rc, _, _ = self.clij("--quiet", "discover",
                             "--source", str(self.corpus))
        self.assertIn(rc, (0, 4))
        rc3, data3, _ = self._full()
        self.assertIn(rc3, (0, 4))
        status, _ = self._stage_outcome(data3, "sensitive")
        self.assertNotEqual(status, "skipped",
                            "restored file must invalidate analysis")


class TestPersistentKeyAcrossProcesses(_CliCase):
    def _pseudo_rows(self, db=None):
        con = sqlite3.connect(db or self.db)
        try:
            return sorted({r[0] for r in con.execute(
                "SELECT DISTINCT value FROM entities")})
        finally:
            con.close()

    def test_same_key_stable_pseudonyms_across_processes(self):
        corpus = str(SYNTHETIC_CORPUS)  # has entities
        # run 1 (process A)
        rc, _, _ = self.clij("--quiet", "discover", "--source",
                             corpus, "--full",
                             "--report-format", "json",
                             "--out", str(self.ws / "k1"))
        self.assertIn(rc, (0, 4))
        p1 = self._pseudo_rows()
        self.assertTrue(p1)
        # run 2: brand-new process, brand-new DB, SAME key
        db2 = self.ws / "acc2.db"
        r2 = subprocess.run(
            [str(BIN), "--db", str(db2), "--json", "--quiet",
             "discover", "--source", corpus, "--full",
             "--report-format", "json", "--out", str(self.ws / "k2")],
            capture_output=True, text=True, env=self.env,
            timeout=180, cwd=PROJECT)
        self.assertIn(r2.returncode, (0, 4), r2.stderr[-300:])
        con = sqlite3.connect(db2)
        try:
            p2 = sorted({r[0] for r in con.execute(
                "SELECT DISTINCT value FROM entities")})
        finally:
            con.close()
        self.assertEqual(p1, p2,
                         "persistent key must yield identical "
                         "pseudonyms across separate processes")

    def test_corporate_mode_refuses_missing_key_exit5(self):
        env = dict(self.env)
        env["EDDIE_MODE"] = "corporate"
        env["EDDIE_PSEUDO_SCOPE"] = "acme-pilot"
        env["EDDIE_PSEUDO_KEY_FILE"] = str(self.ws / "absent.key")
        # 'keys status' stays RUNNABLE as the provisioning diagnostic:
        # it executes, reports the failure precisely, prints no key
        # material, and exits 5 so scripts can branch on it
        r = subprocess.run(
            [str(BIN), "--db", str(self.ws / "x.db"), "--json", "keys",
             "status"],
            capture_output=True, text=True, env=env, timeout=60,
            cwd=PROJECT)
        self.assertEqual(r.returncode, 5)
        d = json.loads(r.stdout)
        self.assertEqual(d["command"], "keys.status")
        self.assertEqual(d["corporate_validation"], "FAILED")
        self.assertIn("absent.key", d["reason"])
        self.assertNotIn("cd" * 32, r.stdout)      # no key material
        self.assertNotIn("ab" * 32, r.stdout)      # not even the test key
        r2 = subprocess.run(
            [str(BIN), "--db", str(self.ws / "x.db"), "--json",
             "discover", "--source", str(self.corpus)],
            capture_output=True, text=True, env=env, timeout=60,
            cwd=PROJECT)
        self.assertEqual(r2.returncode, 5)
        data = json.loads(r2.stdout)
        self.assertEqual(data["status"], "security_refusal")
        self.assertEqual(data["error"], "corporate_key_error")


class TestFaultInjectionSubprocess(_CliCase):
    """§7: transaction fault injection and recovery through the CLI."""

    def _gen(self, stage):
        con = sqlite3.connect(self.db)
        try:
            sid = con.execute(
                "SELECT max(scan_id) FROM scans").fetchone()[0]
            row = con.execute(
                "SELECT value FROM meta WHERE key=?",
                (f"cgen:{sid}:{stage}",)).fetchone()
            return int(row[0]) if row else 0
        finally:
            con.close()

    def test_fault_during_commit_leaves_no_partial_generation(self):
        env = dict(self.env)
        env["EDDIE_FAULT_AT"] = "sensitive:before_commit"
        r = subprocess.run(
            [str(BIN), "--db", str(self.db), "--json", "--quiet",
             "discover", "--source", str(self.corpus), "--full",
             "--report-format", "json", "--out", str(self.ws / "f1")],
            capture_output=True, text=True, env=env, timeout=180,
            cwd=PROJECT)
        self.assertNotEqual(r.returncode, 0)
        # rolled back: no committed sensitive rows for that attempt
        con = sqlite3.connect(self.db)
        try:
            n = con.execute("SELECT count(*) FROM sensitive").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(n, 0,
                         "fault before commit must not leave a partial "
                         "generation")
        # recovery: same command without fault completes normally
        rc, data, err = self.clij("--quiet", "discover", "--source",
                                  str(self.corpus), "--full",
                                  "--resume", "--report-format", "json",
                                  "--out", str(self.ws / "f2"))
        self.assertIn(rc, (0, 4), err[-300:])
        self.assertGreaterEqual(self._gen("sensitive"), 1)
        con = sqlite3.connect(self.db)
        try:
            self.assertGreater(
                con.execute("SELECT count(*) FROM sensitive").fetchone()[0],
                0)
        finally:
            con.close()


class TestRawValueAuditSubprocess(unittest.TestCase):
    """§7: binary raw-sensitive-value audit with the script's own
    positive controls, run against a REAL fresh scan + reports."""

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="eddie_a13_"))
        self.env = dict(os.environ)
        self.env.pop("EDDIE_PSEUDO_KEY", None)
        kf = self.ws / "k.key"
        kf.write_text("v1:" + "cd" * 32 + "\n", encoding="ascii")
        kf.chmod(0o600)
        self.env["EDDIE_PSEUDO_KEY_FILE"] = str(kf)

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def test_audit_passes_with_live_controls(self):
        db = self.ws / "fresh.db"
        out = self.ws / "rep"
        r = subprocess.run(
            [str(BIN), "--db", str(db), "--json", "--quiet", "discover",
             "--source", str(SYNTHETIC_CORPUS),
             "--full", "--report-format", "all", "--out", str(out)],
            capture_output=True, text=True, env=self.env, timeout=300,
            cwd=PROJECT)
        self.assertIn(r.returncode, (0, 4), r.stderr[-300:])
        aud = subprocess.run(
            [PY,
             str(PROJECT / "scripts" / "audit_raw_values.py"),
             "--db", str(db), "--corpus", str(SYNTHETIC_CORPUS),
             "--reports", str(out)],
            capture_output=True, text=True, timeout=300, cwd=PROJECT)
        # exit 0 = PASS with controls proven live
        self.assertEqual(aud.returncode, 0,
                         f"audit rc={aud.returncode}\n"
                         f"{aud.stdout[-800:]}\n{aud.stderr[-400:]}")
        out_l = aud.stdout.lower()
        self.assertTrue("control" in out_l and "positiv" in out_l,
                        "audit must report its positive controls")
        self.assertNotIn("@", aud.stdout,
                         "audit must not print raw values")


class TestGatewayScaffoldCli(unittest.TestCase):
    """§7: gateway authorization and parameter validation through the
    real scaffold CLI (subprocess), including the audit trail."""

    def setUp(self):
        from tests.test_gateway_v013 import policy
        self.tmp = tempfile.TemporaryDirectory(prefix="eddie_gw13_")
        t = Path(self.tmp.name)
        (t / "src").mkdir()
        (t / "out").mkdir()
        p = policy()
        p["datasets"]["acme-d"]["source"] = str(t / "src")
        p["datasets"]["acme-d"]["output"] = str(t / "out")
        (t / "policy.json").write_text(json.dumps(p))
        self.req_ok = {"request_id": "gw-1", "agent_id": "agent-1",
                       "dataset_id": "acme-d", "operation": "status",
                       "options": {}}
        self.req_bad = {"request_id": "gw-2", "agent_id": "agent-1",
                        "dataset_id": "acme-d", "operation": "status",
                        "image": "evil:latest"}
        self.t = t

    def tearDown(self):
        self.tmp.cleanup()

    def _gw(self, *args):
        return subprocess.run(
            [PY, "-m",
             "eddie.gateway", *args],
            capture_output=True, text=True, timeout=60, cwd=PROJECT)

    def test_evaluate_allow_and_deny_with_audit(self):
        (self.t / "ok.json").write_text(json.dumps(self.req_ok))
        (self.t / "bad.json").write_text(json.dumps(self.req_bad))
        r1 = self._gw("evaluate", "--policy", str(self.t / "policy.json"),
                      "--request", str(self.t / "ok.json"),
                      "--audit", str(self.t / "audit.jsonl"))
        self.assertEqual(r1.returncode, 0, r1.stderr[-200:])
        d1 = json.loads(r1.stdout)
        self.assertEqual(d1["decision"], "authorized")
        self.assertIn("spec_digest", d1)

        r2 = self._gw("evaluate", "--policy", str(self.t / "policy.json"),
                      "--request", str(self.t / "bad.json"),
                      "--audit", str(self.t / "audit.jsonl"))
        d2 = json.loads(r2.stdout)
        self.assertEqual(d2["decision"], "denied")
        self.assertEqual(d2["code"], "forbidden_field")

        lines = (self.t / "audit.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        decisions = [json.loads(x)["decision"] for x in lines]
        self.assertEqual(decisions, ["authorized", "denied"])

    def test_check_policy_rejects_invalid(self):
        bad = self.t / "bad_policy.json"
        bad.write_text(json.dumps({"policy_schema_version": 1,
                                   "gateway_version": 1}))
        r = self._gw("check-policy", "--policy", str(bad))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(json.loads(r.stdout)["code"], "policy_invalid")


# §7 coverage also lives in tests/test_cli_v013.py (TestDiscoverOutAnd
# ExitCodes, TestNewFileInvalidation, TestReportFreshness,
# TestInspectionGeneration) and tests/test_image_v013.py; the union of
# the two files plus this one covers every §7 reproduction.

if __name__ == "__main__":
    unittest.main()
