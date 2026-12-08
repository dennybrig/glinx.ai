"""CD3-005 temporal knowledge: business effective time vs GLINX
transaction time, historical reconstruction, late-arriving records and
honest UNKNOWN for sources that never stated validity."""
from __future__ import annotations

import csv
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.base import CORPUS, PROJECT, REPORT

from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.query.api import QueryAPI
from sophie.storage.db import Store

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"


def _ingest_build(store, corpus: Path, snap_id=None):
    snap = import_snapshot(store, REPORT, corpus, "SYN-MR", kind="full")
    run = store.con.execute(
        "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
        " VALUES(?,?,?)", (snap, store.now(), "running")).lastrowid
    assert run is not None
    run_extraction(store, snap, run, corpus)
    build_knowledge(store, snap, MAPPING)
    return snap


class TemporalStampTests(unittest.TestCase):
    """Datasets that declare an effective-date column stamp business
    time on facts; datasets that don't stay UNKNOWN."""

    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_time1_"))
        cls.corpus = cls.ws / "corpus"
        shutil.copytree(CORPUS, cls.corpus, symlinks=True)
        cls.store = Store(cls.ws / "k.db")
        _ingest_build(cls.store, cls.corpus)
        cls.api = QueryAPI(cls.store, "SYN-MR")

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        shutil.rmtree(cls.ws, ignore_errors=True)

    def _customer(self):
        return self.store.con.execute(
            "SELECT id FROM entity WHERE enterprise_id='SYN-MR'"
            " AND etype='Customer' AND display_name LIKE 'SYN-CLI-1000 %'"
            " LIMIT 1").fetchone()

    def test_declared_column_stamps_effective_time(self):
        ent = self._customer()
        assert ent is not None
        row = self.store.con.execute(
            "SELECT effective_from, observed_at FROM fact WHERE"
            " entity_id=? AND attr='registration_date'"
            " AND status='current'", (ent["id"],)).fetchone()
        # business effective date (CSV alta_fecha) recorded
        self.assertIsNotNone(row["effective_from"])
        self.assertRegex(row["effective_from"], r"^\d{4}-\d{2}-\d{2}$")
        # transaction time is a DIFFERENT axis (timestamp, not date)
        self.assertIsNotNone(row["observed_at"])
        self.assertNotEqual(row["observed_at"], row["effective_from"])

    def test_undeclared_source_effective_time_is_unknown(self):
        # invoices: no effective-date column declared → NULL = UNKNOWN,
        # never the ingestion timestamp. (CD4-009: sales orders now DO
        # declare fecha_orden, so they can no longer serve as the
        # undeclared example.)
        r = self.store.con.execute(
            "SELECT COUNT(*) FROM fact f JOIN entity e ON e.id=f.entity_id"
            " WHERE e.etype='Invoice' AND f.attr='amount_total'"
            " AND f.status='current' AND f.effective_from IS NOT NULL"
        ).fetchone()[0]
        self.assertEqual(r, 0)


class BitemporalHistoryTests(unittest.TestCase):
    """Two generations: supersession along business time AND along
    transaction time, plus late-arriving records."""

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="sophie_time2_"))
        self.addCleanup(shutil.rmtree, self.ws, ignore_errors=True)
        self.corpus = self.ws / "corpus"
        shutil.copytree(CORPUS, self.corpus, symlinks=True)
        self.store = Store(self.ws / "k.db")
        self.addCleanup(self.store.close)
        _ingest_build(self.store, self.corpus)
        gen1 = self.store.con.execute(
            "SELECT committed_at FROM knowledge_generation WHERE stage="
            "'build' ORDER BY generation DESC LIMIT 1").fetchone()
        self.gen1_committed = gen1["committed_at"]
        self.api = QueryAPI(self.store, "SYN-MR")
        ent = self.store.con.execute(
            "SELECT id FROM entity WHERE enterprise_id='SYN-MR'"
            " AND etype='Customer' AND display_name LIKE 'SYN-CLI-1000 %'"
            " LIMIT 1").fetchone()
        assert ent is not None
        self.ent_id = ent["id"]
        self.reg = self.store.con.execute(
            "SELECT effective_from, value_json FROM fact WHERE entity_id=?"
            " AND attr='registration_date' AND status='current'",
            (self.ent_id,)).fetchone()
        self.orig_eff = self.reg["effective_from"]

    def _edit_customer_csv(self, *, city, alta_fecha):
        p = self.corpus / "ERP/Maestros/clientes_master.csv"
        with open(p, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        fields = list(rows[0].keys())
        for r in rows:
            if r["cliente_id"] == "SYN-CLI-1000":
                r["ciudad"] = city
                r["alta_fecha"] = alta_fecha
        with open(p, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)

    def test_supersession_preserves_both_times_and_chains(self):
        self._edit_customer_csv(city="MERIDA", alta_fecha="2026-02-02")
        _ingest_build(self.store, self.corpus)
        rows = self.store.con.execute(
            "SELECT id, value_json, status, generation, effective_from,"
            " supersedes_id FROM fact WHERE entity_id=?"
            " AND attr='registration_date' ORDER BY generation",
            (self.ent_id,)).fetchall()
        self.assertEqual(len(rows), 2)
        old = next(r for r in rows if r["status"] == "superseded")
        new = next(r for r in rows if r["status"] == "current")
        self.assertEqual(new["supersedes_id"], old["id"])
        self.assertEqual(new["effective_from"], "2026-02-02")
        env = self.api.view_history(self.ent_id, attr="registration_date")
        self.assertEqual(env["status"], "ok")
        tl = env["data"]["attributes"][0]["timeline"]
        self.assertEqual(len(tl), 2)
        gens = {e["generation"] for e in tl}
        self.assertEqual(len(gens), 2)
        # BOTH business dates visible, each on its own assertion
        effs = sorted(e["effective_from"] for e in tl)
        self.assertEqual(effs, sorted([self.orig_eff, "2026-02-02"]))

    def test_late_arriving_record_is_flagged_not_hidden(self):
        # arrives NOW but was effective BEFORE the value it replaces
        self._edit_customer_csv(city="Villahermosa",
                                alta_fecha="2019-01-01")
        _ingest_build(self.store, self.corpus)
        log = self.store.con.execute(
            "SELECT message FROM error_log WHERE error_type="
            "'late_arriving_fact'").fetchall()
        self.assertTrue(log, "late arrival must be logged, not absorbed")
        cur = self.store.con.execute(
            "SELECT value_json, effective_from FROM fact WHERE entity_id=?"
            " AND attr='registration_date' AND status='current'",
            (self.ent_id,)).fetchone()
        # current-by-arrival semantics preserved (metrics stay stable)
        self.assertEqual(cur["effective_from"], "2019-01-01")
        # business time answers per date: on the original registration
        # date the original assertion still held (later effective wins)
        env = self.api.view_history(self.ent_id, attr="registration_date",
                                    as_of=self.orig_eff)
        node = env["data"]["attributes"][0]["valid_on_business_date"]
        self.assertEqual(node["value"], json.loads(self.reg["value_json"]))
        self.assertEqual(node["effective_from"], self.orig_eff)
        # before the late record's date nothing covers 2018: honest none
        env2 = self.api.view_history(self.ent_id,
                                     attr="registration_date",
                                     as_of="2018-01-01")
        node2 = env2["data"]["attributes"][0]["valid_on_business_date"]
        self.assertIsNone(node2["value"])

    def test_unknown_effective_time_never_substituted(self):
        # invoices dataset declares NO effective-date column: historical
        # business-date questions must answer UNKNOWN, never substitute
        # ingestion time
        inv = self.store.con.execute(
            "SELECT id FROM entity WHERE enterprise_id='SYN-MR'"
            " AND etype='Invoice' LIMIT 1").fetchone()
        assert inv is not None
        env = self.api.view_history(inv["id"], attr="amount_total",
                                    as_of="2020-01-01")
        node = env["data"]["attributes"][0]["valid_on_business_date"]
        self.assertIsNone(node["value"])
        self.assertIn("UNKNOWN", node["basis"])

    def test_transaction_time_what_glinx_knew_then(self):
        # at gen1's commit time GLINX knew only the original value
        env = self.api.view_history(
            self.ent_id, attr="registration_date",
            as_of_observed=self.gen1_committed)
        node = env["data"]["attributes"][0]["known_at_observed_time"]
        self.assertEqual(node["value"], json.loads(self.reg["value_json"]))

    def test_invalid_as_of_refused(self):
        with self.assertRaises(ValueError):
            self.api.view_history(self.ent_id, as_of="last Tuesday")

    def test_scope_isolation_history(self):
        env = QueryAPI(self.store, "SYN-NONE").view_history(self.ent_id)
        self.assertEqual(env["status"], "no_data")


import json  # noqa: E402  (used in test_transaction_time…)
