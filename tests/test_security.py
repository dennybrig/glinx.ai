"""SOP-011: information protection acceptance.

Leakage audits follow the GLINX discipline: every negative claim ("the
secret is not in the database") is paired with positive controls (the raw
value IS present in the source corpus; the scan function finds planted
strings where they exist). An audit without controls proves nothing.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from tests.base import PROJECT, REPORT, SophieTestCase
from sophie.security import policy
from sophie.security.mode import corporate_gate
from sophie.security.paths import SecurityError
from sophie.query.api import QueryAPI
from sophie.storage.db import Store

BIN = PROJECT / "bin" / "sophie"

SEED_PAN = "4111 1111 1111 1111"   # Luhn-valid test PAN
SEED_AKIA = "AKIAIOSFODNN7EXAMPLE"
SEED_PASSWORD = "Sup3rS…cret"
SEED_JWT = ("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
            ".eyJzdWIiOiIxMjM0NTY3ODkwIn0"
            ".dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U")
SEED_PEM = "-----BEGIN RSA PRIVATE KEY-----"
SECRETS = [SEED_PAN, "4111111111111111", SEED_AKIA, SEED_PASSWORD,
           SEED_JWT, SEED_PEM]

SEED_CSV = (
    "customer_id,notes,card,api_key,pem_blob\n"
    f'SYN-CLI-1000,"contact me at contact me","{SEED_PAN}",'
    f'"key={SEED_AKIA}","{SEED_PEM} MIIBOA=="\n'
    f'SYN-CLI-1001,"password={SEED_PASSWORD}","5500 0000 0000 0004",'
    f'"token={SEED_JWT}",plain\n')


class TestScrubberUnit(unittest.TestCase):
    def test_positives(self):
        for raw, kind in ((f"password= {SEED_PASSWORD}", "credential"),
                          (f"api_key: {SEED_AKIA}", "access_key"),
                          (SEED_AKIA, "access_key"),
                          (SEED_JWT, "jwt"),
                          (SEED_PEM + " MIIB", "private_key"),
                          (SEED_PAN, "pan"),   # 4111 1111 1111 1111
                          ("5500-0000-0000-0004", "pan")):
            clean, kinds = policy.scrub_value(raw)
            self.assertIn(kind, kinds, f"{kind} missed: {raw[:40]}")
            for probe in (SEED_PASSWORD, SEED_AKIA, SEED_JWT, SEED_PEM,
                          "4111111111111112"):
                self.assertNotIn(probe.replace(" ", ""),
                                 clean.replace(" ", "").replace("=", " ")
                                 .replace(": ", " "))

    def test_negatives_business_data_preserved(self):
        # over-redaction is itself a defect
        for ok in ("SYN-CLI-1000", "SYN-SO-30250008", "306800.0",
                   "XAXX010101000",           # RFC: 13 chars, has letters
                   "CUQ890804HDFMRR011",      # CURP
                   "5512345678",              # 10-digit phone
                   "123456789012",            # 12 digits, below PAN range
                   "1234567890123456",      # 16 digits, Luhn-INVALID
                   "4111111111111112"):     # Luhn-INVALID near-miss
            clean, kinds = policy.scrub_value(ok)
            self.assertEqual(clean, ok, f"false positive: {ok}")
            self.assertEqual(kinds, [])


class TestLeakageAudit(SophieTestCase):
    """End-to-end: plant secrets, build via CLI, audit every persisted
    byte of the knowledge store and reports."""

    def sophie(self, *argv, env=None, expect=None):
        e = dict(os.environ)
        e.pop("SOPHIE_MODE", None)
        e.pop("SOPHIE_FAULT_AT", None)
        if env:
            e.update(env)
        p = subprocess.run([str(BIN), *map(str, argv)], capture_output=True,
                           text=True, timeout=180, env=e, cwd=str(PROJECT))
        if expect is not None:
            self.assertEqual(p.returncode, expect,
                             f"argv={argv}\nOUT:{p.stdout[:300]}\n"
                             f"ERR:{p.stderr[:300]}")
        return p

    def _planted_workspace(self):
        corpus = self.corpus_copy()
        seed = corpus / "Ventas" / "audit_seeds_planted.csv"
        seed.write_text(SEED_CSV, encoding="utf-8")
        rep = json.loads(Path(REPORT).read_text())
        rep["report"]["summary"]["files"] += 1      # we added one file
        rep_path = self.ws / "report_planted.json"
        rep_path.write_text(json.dumps(rep))
        return corpus, rep_path

    def _scan_db(self, db_path: Path) -> list[str]:
        """Every TEXT value in the store; also returns hits (assert none)."""
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        hits = []
        for (t,) in con.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"):
            cols = [c[1] for c in con.execute(f'PRAGMA table_info("{t}")')]
            for row in con.execute(f'SELECT * FROM "{t}"'):
                for c, v in zip(cols, row):
                    if isinstance(v, str):
                        for s in SECRETS:
                            if s in v or s.replace(" ", "") in \
                                    v.replace(" ", ""):
                                hits.append(f"{t}.{c}")
        con.close()
        return hits

    def test_secrets_never_persisted(self):
        corpus, rep_path = self._planted_workspace()
        db = self.ws / "k.db"
        self.sophie("build", "--db", db, "--report", rep_path,
                    "--corpus", corpus, "--json", "--quiet", expect=4)
        # CONTROL 1: the raw secrets ARE in the source corpus (otherwise the
        # audit below is vacuous)
        src = (corpus / "Ventas" / "audit_seeds_planted.csv").read_text()
        for s in (SEED_PAN, SEED_AKIA, SEED_PASSWORD, SEED_JWT, SEED_PEM):
            self.assertIn(s, src)
        # CONTROL 2: the scan finds strings that DO exist (self-test)
        (self.ws / "decoy.txt").write_text(SEED_AKIA)
        found = [s for s in SECRETS if s in (self.ws / "decoy.txt")
                 .read_text()]
        self.assertEqual(found, [SEED_AKIA])
        # THE AUDIT: no secret anywhere in the knowledge store
        hits = self._scan_db(db)
        self.assertEqual(hits, [], f"LEAKED: {hits}")
        # scrubbed markers + policy events exist (exclusion happened, is
        # recorded, and recorded without the value)
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        payload = con.execute(
            "SELECT payload_json FROM extracted_record WHERE dataset_id IN"
            " (SELECT id FROM dataset WHERE rel_path LIKE '%planted%')"
            " ORDER BY record_no").fetchall()
        self.assertEqual(len(payload), 2)
        self.assertIn("[REDACTED:pan]", payload[0][0])
        self.assertIn("[REDACTED:access_key]", payload[0][0])
        self.assertIn("[REDACTED:credential]", payload[1][0])
        self.assertIn("[REDACTED:jwt]", payload[1][0])
        self.assertIn("[REDACTED:private_key]", payload[0][0])
        events = con.execute(
            "SELECT message FROM error_log WHERE error_type="
            "'sensitive_excluded'").fetchall()
        con.close()
        self.assertGreaterEqual(len(events), 6)
        for (m,) in events:
            ev = json.loads(m)
            self.assertIn("digest_prefix", ev)
            self.assertNotIn(SEED_PASSWORD, m)
            self.assertNotIn(SEED_AKIA, m)
        # business preservation: legitimate identifiers and totals intact
        d = json.loads(self.sophie("query", "--db", db, "--op",
                                   "view_customer_orders", "--param",
                                   "customer_id=SYN-CLI-1000", "--json",
                                   expect=0).stdout)
        self.assertEqual(len(d["data"]["orders"]), 29)

    def test_report_files_clean(self):
        corpus, rep_path = self._planted_workspace()
        db = self.ws / "k.db"
        self.sophie("build", "--db", db, "--report", rep_path,
                    "--corpus", corpus, "--json", "--quiet", expect=4)
        out = self.ws / "rep"
        d = json.loads(self.sophie("report", "--db", db, "--out", out,
                                   "--json", expect=0).stdout)
        for f in d["files"]:
            text = Path(f).read_text()
            for s in SECRETS:
                self.assertNotIn(s, text.replace(" ", ""), f)

    def test_error_envelope_shape(self):
        corpus = self.corpus_copy()
        rep = self.ws / "r.json"
        rep.write_text(Path(REPORT).read_text())
        p = self.sophie("build", "--db", self.ws / "k.db", "--report", rep,
                        "--corpus", corpus, "--json",
                        env={"SOPHIE_FAULT_AT": "build:commit"})
        self.assertEqual(p.returncode, 1)
        d = json.loads(p.stdout)          # machine output stays parseable
        self.assertIs(d["ok"], False)
        self.assertEqual(d["error_type"], "RuntimeError")
        self.assertLessEqual(len(d["message"]), 300)
        self.assertNotIn("Traceback", p.stdout)

    def test_max_file_mb_budget_is_honest_partial(self):
        corpus, rep_path = self._planted_workspace()
        db = self.ws / "k.db"
        p = self.sophie("build", "--db", db, "--report", rep_path,
                        "--corpus", corpus, "--max-file-mb", "0",
                        "--json", "--quiet", expect=4)
        d = json.loads(p.stdout)
        self.assertEqual(d["extract"]["status"], "partial")
        self.assertEqual(d["extract"]["extracted"], 0)
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        n = con.execute("SELECT COUNT(*) FROM coverage WHERE reasons_json"
                        " LIKE '%budget:max_file_size%'").fetchone()[0]
        ok = con.execute("SELECT COUNT(*) FROM coverage WHERE status="
                         "'complete'").fetchone()[0]
        con.close()
        self.assertEqual(ok, 0)          # nothing completed under cap 0
        self.assertGreater(n, 20)

    def test_sources_are_read_only(self):
        corpus, rep_path = self._planted_workspace()
        target = corpus / "ERP" / "Maestros" / "clientes_master.csv"
        before = target.read_bytes()
        mtime = target.stat().st_mtime_ns
        os.chmod(target, 0o444)          # read-only source file
        try:
            self.sophie("build", "--db", self.ws / "k.db", "--report",
                        rep_path, "--corpus", corpus, "--json", "--quiet",
                        expect=4)
        finally:
            os.chmod(target, 0o644)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(target.stat().st_mtime_ns, mtime)


class TestCorporateGate(SophieTestCase):
    def _env(self, **kw):
        base = {"SOPHIE_MODE": "corporate",
                "SOPHIE_ENTERPRISE_ID": "SYN-PILOT-CORP"}
        base.update(kw)
        return mock.patch.dict(os.environ, base, clear=False)

    def test_missing_authorization_refuses(self):
        with self._env(SOPHIE_PILOT_AUTHORIZATION_FILE=""):
            with self.assertRaises(SecurityError):
                corporate_gate()

    def test_placeholder_enterprise_refuses(self):
        pf = self.ws / "auth"
        pf.write_text("SOPHIE-CORPORATE-PILOT\n")
        os.chmod(pf, 0o600)
        with self._env(SOPHIE_ENTERPRISE_ID="MR",
                       SOPHIE_PILOT_AUTHORIZATION_FILE=str(pf)):
            with self.assertRaises(SecurityError):
                corporate_gate()

    def test_marker_and_permission_checks(self):
        pf = self.ws / "auth"
        pf.write_text("not the marker\n")
        os.chmod(pf, 0o600)
        with self._env(SOPHIE_PILOT_AUTHORIZATION_FILE=str(pf)):
            with self.assertRaises(SecurityError):
                corporate_gate()
        pf.write_text("SOPHIE-CORPORATE-PILOT\n")
        os.chmod(pf, 0o644)               # group-readable → refuse
        with self._env(SOPHIE_PILOT_AUTHORIZATION_FILE=str(pf)):
            with self.assertRaises(SecurityError):
                corporate_gate()

    def test_synthetic_mode_is_unaffected(self):
        with mock.patch.dict(os.environ, {"SOPHIE_MODE": "synthetic"},
                             clear=False):
            corporate_gate()              # no raise


class TestQueryIsolationAndSanitization(SophieTestCase):
    def test_enterprise_isolation_at_query_layer(self):
        db = self.ws / "iso.db"
        store = Store(db)
        store.con.execute("INSERT INTO enterprise(id,name,created_at)"
                          " VALUES('ENT-A','ENT-A','now')")
        store.con.execute("INSERT INTO enterprise(id,name,created_at)"
                          " VALUES('ENT-B','ENT-B','now')")
        cur = store.con.execute(
            "INSERT INTO entity(enterprise_id,etype,canonical_key,"
            "display_name) VALUES('ENT-B','Customer','kb-only','B only')")
        b_id = cur.lastrowid
        assert b_id is not None
        store.con.commit()
        api_a = QueryAPI(store, "ENT-A")
        api_b = QueryAPI(store, "ENT-B")
        r = api_a.get_entity(b_id)
        self.assertEqual(r["status"], "no_data")
        r2 = api_b.get_entity(b_id)
        self.assertEqual(r2["status"], "ok")
        store.close()
