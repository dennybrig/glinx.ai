"""SOP-012: tests of the ACTUAL public CLI via subprocess (not internals)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tests.base import PROJECT, REPORT, SophieTestCase

BIN = PROJECT / "bin" / "sophie"


class CLITestCase(SophieTestCase):
    def sophie(self, *argv, env=None, expect=None):
        e = dict(os.environ)
        e.pop("SOPHIE_MODE", None)
        e.pop("SOPHIE_FAULT_AT", None)
        if env:
            e.update(env)
        p = subprocess.run([str(BIN), *map(str, argv)], capture_output=True,
                           text=True, timeout=180, env=e,
                           cwd=str(PROJECT))
        if expect is not None:
            self.assertEqual(
                p.returncode, expect,
                f"argv={argv}\nrc={p.returncode}\nOUT:{p.stdout[:400]}\n"
                f"ERR:{p.stderr[:400]}")
        return p

    def json_out(self, *argv, expect=0):
        p = self.sophie(*argv, "--json", expect=expect)
        return json.loads(p.stdout)


class TestBasics(CLITestCase):
    def test_capabilities_json(self):
        d = self.json_out("capabilities")
        self.assertEqual(d["engine"], "sophie")
        self.assertIn("sqlite", d["supported_formats"])
        self.assertEqual(d["exit_codes"]["5"], "security refusal")
        self.assertTrue(any("view_customer_orders" == op for op in
                            d["query_operations"]))

    def test_validate_good_and_tampered(self):
        d = self.json_out("validate", "--report", REPORT, expect=0)
        self.assertTrue(d["ok"])
        bad = json.loads(Path(REPORT).read_text())
        del bad["report"]["provenance"]
        p = self.ws / "bad.json"
        p.write_text(json.dumps(bad))
        d = self.json_out("validate", "--report", p, expect=1)
        self.assertFalse(d["ok"])
        self.assertTrue(d["problems"])

    def test_usage_errors_are_exit_3(self):
        self.sophie("status", expect=3)                    # missing --db
        self.sophie("--db", str(self.ws / "x.db"), expect=3)   # no command
        p = self.sophie("definitely-not-a-command", expect=3)

    def test_folded_stage_commands_explain_themselves(self):
        # documented SOP-012 deviation: surface exists, refuses, explains
        for folded in ("normalize", "connect"):
            d = self.json_out(folded, expect=3)
            self.assertEqual(d["error"], "usage")
            self.assertIn("atomic", d["message"])

    def test_corporate_mode_fails_closed(self):
        p = self.sophie("status", "--db", str(self.ws / "k.db"),
                        env={"SOPHIE_MODE": "corporate"}, expect=5)
        self.assertIn("SECURITY REFUSAL", p.stderr)


class TestPipelineCLI(CLITestCase):
    """Full pipeline through the CLI on the authorized corpus copy."""

    def setUp(self):
        super().setUp()
        self.db = self.ws / "k.db"
        self.corpus = self.corpus_copy()

    def test_build_then_query_and_report(self):
        d = self.json_out("build", "--db", self.db, "--report", REPORT,
                          "--corpus", self.corpus, expect=4)  # partial truth
        self.assertEqual(d["build"]["carried_discovery_status"], "partial")
        self.assertGreater(d["build"]["entities_new"], 1500)
        self.assertGreater(d["build"]["relationships_verified"], 2000)
        self.assertEqual(d["extract"]["extracted"], d["extract"]["observed"] -
                         d["extract"]["rejected"] - d["extract"]["skipped"] -
                         d["extract"]["structural"])

        d = self.json_out("status", "--db", self.db, expect=0)
        self.assertTrue(any(g["stage"] == "build" and g["status"] == "committed"
                            for g in d["generations"]))

        d = self.json_out("entities", "--db", self.db, "--type", "Customer",
                          expect=0)
        self.assertEqual(d["data"]["total"], 10)

        d = self.json_out("query", "--db", self.db, "--op",
                          "view_customer_orders",
                          "--param", "customer_id=SYN-CLI-1000", expect=0)
        self.assertEqual(len(d["data"]["orders"]), 29)   # independent GT

        d = self.json_out("query", "--db", self.db, "--op", "get_entity",
                          "--param", "entity_id=1", expect=0)
        self.assertTrue(d["ok"])

        rep = self.ws / "rep"
        d = self.json_out("report", "--db", self.db, "--out", rep, expect=0)
        self.assertTrue(Path(d["files"][0]).exists())
        self.assertTrue(Path(d["files"][1]).exists())
        data = json.loads(Path(d["files"][0]).read_text())
        self.assertGreater(data["entities_total"], 1500)
        self.assertIn("NOT live", " ".join(
            data["freshness"]["limitations"]))

    def test_rebuild_is_idempotent_via_cli(self):
        self.json_out("build", "--db", self.db, "--report", REPORT,
                      "--corpus", self.corpus, expect=4)
        d2 = self.json_out("build", "--db", self.db, "--report", REPORT,
                           "--corpus", self.corpus, expect=4)
        for k in ("entities_new", "facts_new", "relationships_verified"):
            self.assertEqual(d2["build"][k], 0, f"{k} nonzero on rebuild")

    def test_ingest_budget_marks_partial(self):
        d = self.json_out("import-discovery", "--db", self.db,
                          "--report", REPORT, "--corpus", self.corpus,
                          expect=4)
        d = self.json_out("ingest", "--db", self.db, "--corpus", self.corpus,
                          "--max-records", "1", expect=4)
        self.assertEqual(d["status"], "partial")
        self.assertLess(d["extracted"], 100)

    def test_fault_and_interrupt_semantics(self):
        self.json_out("build", "--db", self.db, "--report", REPORT,
                      "--corpus", self.corpus, expect=4)
        p = self.sophie("build", "--db", self.db, "--report", REPORT,
                        "--corpus", self.corpus, "--json",
                        env={"SOPHIE_FAULT_AT": "build:commit"}, expect=1)
        self.assertEqual(json.loads(p.stdout)["error_type"], "RuntimeError")
        d = self.json_out("status", "--db", self.db, expect=0)
        abandoned = [g for g in d["generations"]
                     if g["status"] == "abandoned" and g["stage"] == "build"]
        self.assertTrue(abandoned)
        committed = max(g["generation"] for g in d["generations"]
                        if g["stage"] == "build" and g["status"] == "committed")
        # the faulted generation came after the committed one; the current
        # pointer still names the committed generation
        self.assertEqual(max(g["generation"] for g in abandoned),
                         committed + 1)
        p = self.sophie("build", "--db", self.db, "--report", REPORT,
                        "--corpus", self.corpus,
                        env={"SOPHIE_FAULT_AT": "interrupt"}, expect=6)
        self.assertIn("rolled back", p.stderr + p.stdout)

    def test_json_envelope_agrees_with_exit_code(self):
        # every exit code path must keep --json parseable and consistent
        for argv, code in ((("capabilities",), 0),
                           (("validate", "--report", str(REPORT) + ".nope"), 3),
                           (("build", "--db", self.db, "--report", REPORT,
                             "--corpus", self.corpus), 4)):
            d = self.json_out(*argv, expect=code)
