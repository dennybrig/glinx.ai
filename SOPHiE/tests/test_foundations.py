"""SOP-001 contract, SOP-002 extraction, and security-layer tests."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from tests.base import SophieTestCase, PROJECT, REPORT
from sophie.contracts.eddie_v1 import (ContractError, load_contract,
                                       load_snapshot, validate_report)
from sophie.security.paths import safe_resolve, open_readonly, SecurityError
from sophie.security.mode import corporate_gate
from sophie.storage.db import Store
from sophie.extractors import (extract_delimited, extract_json, extract_jsonl,
                               extract_sqlite, extract_xlsx, extract)
from sophie.ingestion.importer import import_snapshot
from sophie.ingestion.extractor import run_extraction


class ContractTests(SophieTestCase):
    def test_fixture_report_satisfies_contract(self):
        snap = load_snapshot(REPORT, "SYN-MR")
        self.assertEqual(snap.summary["files"], 59)
        self.assertEqual(snap.summary["unique_contents"], 57)
        self.assertEqual(snap.enterprise_id, "SYN-MR")

    def test_partial_discovery_is_never_complete(self):
        # fixture has unresolved_errors=3 → derived status must be partial
        snap = load_snapshot(REPORT, "SYN-MR")
        self.assertEqual(snap.discovery_status, "partial")
        self.assertGreaterEqual(snap.unresolved_errors, 1)

    def test_wrong_product_rejected(self):
        doc = json.loads(REPORT.read_text())
        doc["report"]["product"] = "EvilTool"
        v = validate_report(doc["report"])
        self.assertTrue(any("EDDiE" in x for x in v))

    def test_missing_required_field_rejected(self):
        doc = json.loads(REPORT.read_text())
        del doc["report"]["provenance"]["inventory_revision"]
        v = validate_report(doc["report"])
        self.assertIn("missing required field 'provenance.inventory_revision'", v)

    def test_unknown_fields_ignored_forward_compat(self):
        doc = json.loads(REPORT.read_text())
        doc["report"]["future_section"] = {"whatever": 1}
        self.assertEqual(validate_report(doc["report"]), [])

    def test_old_version_rejected(self):
        doc = json.loads(REPORT.read_text())
        doc["report"]["product_version"] = "0.0.9"
        self.assertTrue(validate_report(doc["report"]))

    def test_candidate_relationships_stay_candidates(self):
        snap = load_snapshot(REPORT, "SYN-MR")
        # contract: these are hypotheses; loading must not mark them verified
        for r in snap.candidate_relationships:
            self.assertNotIn("verified", str(r).lower().replace("verified_by", ""))


class ImportTests(SophieTestCase):
    def setUp(self):
        super().setUp()
        self.corpus = self.corpus_copy()
        self.store = Store(self.ws / "k.db")
        self.addCleanup(self.store.close)

    def test_import_and_idempotency(self):
        s1 = import_snapshot(self.store, REPORT, self.corpus, "SYN-MR")
        s2 = import_snapshot(self.store, REPORT, self.corpus, "SYN-MR")
        self.assertEqual(s1, s2, "unchanged corpus must reuse snapshot")
        n = self.store.con.execute("SELECT count(*) c FROM dataset").fetchone()["c"]
        self.assertEqual(n, 59)
        snap = self.store.con.execute("SELECT * FROM source_snapshot WHERE id=?",
                                      (s1,)).fetchone()
        self.assertEqual(snap["discovery_status"], "partial")

    def test_corpus_mismatch_is_contract_violation(self):
        (self.corpus / "extra_unreported.csv").write_text("a,b\n1,2\n")
        with self.assertRaises(ContractError):
            import_snapshot(self.store, REPORT, self.corpus, "SYN-MR")

    def test_partial_snapshot_kind_accepted(self):
        sid = import_snapshot(self.store, REPORT, self.corpus, "SYN-MR", kind="partial")
        row = self.store.con.execute("SELECT kind FROM source_snapshot WHERE id=?",
                                     (sid,)).fetchone()
        self.assertEqual(row["kind"], "partial")

    def test_extraction_full_corpus(self):
        sid = import_snapshot(self.store, REPORT, self.corpus, "SYN-MR")
        run = self.store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status) VALUES(?,?,?)",
            (sid, self.store.now(), "running")).lastrowid
        stats = run_extraction(self.store, sid, run, self.corpus)
        # 59 files; many unsupported (images etc.); supported ones fully extracted
        self.assertGreater(stats["extracted"], 700)   # far beyond EDDiE sample limits
        # erp_core.sqlite has 30 sales orders + 30-ish lines etc (full tables)
        n = self.store.con.execute(
            "SELECT count(*) c FROM extracted_record er JOIN dataset d ON er.dataset_id=d.id"
            " WHERE d.rel_path='ERP/erp_core.sqlite'").fetchone()["c"]
        self.assertEqual(n, 10 + 8 + 12 + 30 + 30 + 20 + 12)  # all master+txn rows
        # coverage rows exist for every attempted dataset
        c = self.store.con.execute(
            "SELECT count(DISTINCT dataset_id) c FROM coverage WHERE stage='extract'"
        ).fetchone()["c"]
        self.assertGreaterEqual(c, stats["datasets_ok"] + stats["datasets_partial"]
                                + stats["datasets_failed"])

    def test_unsupported_files_inventoried_not_dropped(self):
        sid = import_snapshot(self.store, REPORT, self.corpus, "SYN-MR")
        uns = self.store.con.execute(
            "SELECT rel_path FROM dataset WHERE status='unsupported'").fetchall()
        paths = {r["rel_path"] for r in uns}
        self.assertIn("Imagenes/productos/producto_0.png", paths)
        self.assertIn("Documentos/acta_asamblea_2025.pdf", paths)

    def test_fault_injection_abandons_generation(self):
        sid = import_snapshot(self.store, REPORT, self.corpus, "SYN-MR")
        run = self.store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status) VALUES(?,?,?)",
            (sid, self.store.now(), "running")).lastrowid
        os.environ["SOPHIE_FAULT_AT"] = "extract:Ventas/ordenes_venta_2025.csv"
        try:
            with self.assertRaises(RuntimeError):
                run_extraction(self.store, sid, run, self.corpus)
        finally:
            del os.environ["SOPHIE_FAULT_AT"]
        g = self.store.con.execute(
            "SELECT status FROM knowledge_generation WHERE stage='extract'").fetchone()
        self.assertEqual(g["status"], "abandoned")


class ExtractorTests(SophieTestCase):
    def test_csv_presence_model(self):
        p = self.ws / "t.csv"
        p.write_text("a,b,c\n1,,3\n4\n7,8,9\n\nx,y,z,w\n", encoding="utf-8")
        r = extract_delimited(p, ",")
        self.assertEqual(r.observed, 6)          # header + 5
        self.assertEqual(r.extracted, 3)
        self.assertEqual(r.rejected, 1)          # extra_fields
        self.assertEqual(r.skipped, 1)           # blank
        rows = r.records
        self.assertEqual(rows[0], {"a": "1", "b": "", "c": "3"})
        self.assertEqual(rows[1], {"a": "4"})    # missing fields = absent keys
        self.assertNotIn("b", rows[1])
        self.assertIn("extra_fields", r.reasons)
        self.assertEqual(r.status, "partial")    # rejections → never 'complete'

    def test_encoding_fallback(self):
        p = self.ws / "enc.csv"
        p.write_bytes("nombre,ciudad\nJos\xe9,Berl\xedn\n".encode("cp1252"))
        r = extract_delimited(p, ",")
        self.assertEqual(r.records[0]["nombre"], "José")

    def test_jsonl_and_json(self):
        p = self.ws / "t.jsonl"
        p.write_text('{"a":1}\nnot-json\n{"b":null}\n[1,2]\n')
        r = extract_jsonl(p)
        self.assertEqual(r.extracted, 2)
        self.assertEqual(r.rejected, 2)
        p2 = self.ws / "t.json"
        p2.write_text('{"users": [{"id": 1}, {"id": 2}], "meta": {"x": 1}}')
        r2 = extract_json(p2)
        self.assertEqual(r2.extracted, 2)

    def test_sqlite_readonly_and_full(self):
        src = self.ws / "s.db"
        con = sqlite3.connect(src)
        con.execute("CREATE TABLE t(x INTEGER, y TEXT)")
        con.executemany("INSERT INTO t VALUES(?,?)", [(i, f"r{i}") for i in range(5000)])
        con.commit()
        con.close()
        r = extract_sqlite(src)
        self.assertEqual(r.extracted, 5000)
        self.assertEqual(r.status, "complete")
        # read-only enforced: original file unchanged bytes
        before = src.stat().st_mtime_ns
        extract_sqlite(src)
        self.assertEqual(src.stat().st_mtime_ns, before)

    def test_sqlite_corrupt_is_failed_not_silent(self):
        p = self.ws / "db_no_sqlite.db"
        p.write_bytes(b"definitely not sqlite" * 10)
        r = extract_sqlite(p)
        self.assertIn(r.status, ("failed",))
        self.assertEqual(r.extracted, 0)

    def test_xlsx_full_records_cached_formulas(self):
        r = extract_xlsx(PROJECT / "synthetic" / "corpus" / "Catalogos"
                         / "catalogo_productos_2025.xlsx")
        self.assertEqual(r.status, "complete")
        self.assertGreater(r.extracted, 5)
        # no formula was ever evaluated: only cached values present
        self.assertNotIn("=", str(r.records)[:200])

    def test_budget_marks_partial(self):
        p = self.ws / "big.csv"
        p.write_text("a,b\n" + "".join(f"{i},{i}\n" for i in range(1000)))
        r = extract_delimited(p, ",", max_records=100)
        self.assertEqual(r.status, "partial")
        self.assertIn("budget:max_records", r.reasons)
        self.assertEqual(r.extracted, 100)

    def test_unsupported_type(self):
        r = extract("png", Path(__file__))
        self.assertEqual(r.status, "unsupported")


class SecurityTests(SophieTestCase):
    def test_traversal_refused(self):
        root = self.ws / "root"
        root.mkdir()
        with self.assertRaises(SecurityError):
            safe_resolve(root, "../escape")
        with self.assertRaises(SecurityError):
            safe_resolve(root, "a/../../escape")
        with self.assertRaises(SecurityError):
            safe_resolve(root, "/etc/passwd")

    def test_symlink_escape_refused(self):
        root = self.ws / "root"
        (root / "sub").mkdir(parents=True)
        outside = self.ws / "secret.txt"
        outside.write_text("x")
        (root / "sub" / "link").symlink_to(outside)
        with self.assertRaises(SecurityError):
            safe_resolve(root, "sub/link")

    def test_fifo_does_not_hang(self):
        root = self.ws / "root"
        root.mkdir()
        os.mkfifo(root / "pipe")
        t0 = time.perf_counter()
        with self.assertRaises(SecurityError):
            p = safe_resolve(root, "pipe")
            open_readonly(p)
        self.assertLess(time.perf_counter() - t0, 2.0)

    def test_corporate_mode_fails_closed(self):
        env = {"SOPHIE_MODE": "corporate"}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            with self.assertRaises(SecurityError):
                corporate_gate()
        finally:
            for k, v in old.items():
                os.environ.pop(k, None)

    def test_corporate_needs_marker_file(self):
        pf = self.ws / "auth"
        pf.write_text("nothing")
        pf.chmod(0o600)
        env = {"SOPHIE_MODE": "corporate", "SOPHIE_ENTERPRISE_ID": "ACME",
               "SOPHIE_PILOT_AUTHORIZATION_FILE": str(pf)}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            with self.assertRaises(SecurityError):
                corporate_gate()
            pf.write_text("SOPHIE-CORPORATE-PILOT approved-by: supervisor")
            corporate_gate()   # passes only with marker + strict perms
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_corporate_rejects_loose_perms_and_placeholder(self):
        pf = self.ws / "auth2"
        pf.write_text("SOPHIE-CORPORATE-PILOT")
        pf.chmod(0o644)
        env = {"SOPHIE_MODE": "corporate", "SOPHIE_ENTERPRISE_ID": "ACME",
               "SOPHIE_PILOT_AUTHORIZATION_FILE": str(pf)}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            with self.assertRaises(SecurityError):
                corporate_gate()
            pf.chmod(0o600)
            os.environ["SOPHIE_ENTERPRISE_ID"] = "default-enterprise"
            with self.assertRaises(SecurityError):
                corporate_gate()
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class StorageTests(SophieTestCase):
    def test_generations_atomic_and_pointer(self):
        st = Store(self.ws / "g.db")
        g = st.begin_generation("extract")
        st.commit_generation("extract", g, {"x": 1})
        self.assertEqual(st.current_generation("extract"), g)
        g2 = st.begin_generation("extract")
        st.abandon_generation("extract", g2)
        self.assertEqual(st.current_generation("extract"), g)  # pointer unmoved
        st.close()

    def test_schema_version_guard(self):
        from sophie.storage.db import SCHEMA_VERSION
        st = Store(self.ws / "g.db")
        st.con.close()
        st2 = Store(self.ws / "g.db")   # reopen fine
        self.assertEqual(st2.get_meta("schema_version"),
                         str(SCHEMA_VERSION))
        st2.con.execute("PRAGMA user_version=99")
        st2.con.commit()
        st2.con.close()
        with self.assertRaises(RuntimeError):
            Store(self.ws / "g.db")

    def test_v1_database_migrates_and_keeps_data(self):
        """Schema bumps must upgrade EXISTING fabrics in place (CD-002
        regression: new tables were only created for fresh databases)."""
        import sqlite3
        from sophie.storage.db import SCHEMA_V1, SCHEMA_VERSION
        p = self.ws / "v1.db"
        con = sqlite3.connect(p)
        con.executescript(SCHEMA_V1)
        con.execute("PRAGMA user_version=1")
        con.execute("INSERT INTO meta(key,value) VALUES('k','v1data')")
        con.commit()
        con.close()
        st = Store(p)
        try:
            self.assertEqual(st.get_meta("schema_version"),
                             str(SCHEMA_VERSION))
            self.assertEqual(st.get_meta("k"), "v1data")
            self.assertEqual(
                st.con.execute("SELECT COUNT(*) FROM passage_embedding")
                .fetchone()[0], 0)
        finally:
            st.close()


if __name__ == "__main__":
    unittest.main()


class IndexRegressionTests(SophieTestCase):
    """SOP-016 lesson: identity hot paths must stay index-served.
    These plans regressed once (quadratic resolve at 100k records)."""

    def test_entity_lookup_uses_ux_entity_key(self):
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "t.db")
            plan = " ".join(
                str(r["detail"]) for r in store.con.execute(
                    "EXPLAIN QUERY PLAN SELECT id FROM entity "
                    "WHERE enterprise_id=? AND etype=? AND canonical_key=?",
                    ("E", "Customer", "k")))
            self.assertIn("ux_entity_key", plan)
            store.close()

    def test_alias_lookup_uses_ux_alias_active(self):
        # the decision predicate is REQUIRED for SQLite to consider the
        # partial index; dropping it silently makes resolve quadratic
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "t.db")
            plan = " ".join(
                str(r["detail"]) for r in store.con.execute(
                    "EXPLAIN QUERY PLAN SELECT id FROM entity_alias "
                    "WHERE enterprise_id=? AND source_system=? AND id_type=?"
                    " AND normalized_value=? AND revoked_at IS NULL "
                    "AND decision='confirmed'",
                    ("E", "S", "T", "v")))
            self.assertIn("ux_alias_active", plan)
            store.close()
