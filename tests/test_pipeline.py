import tempfile
import unittest
from pathlib import Path

from eddie.classify import classify_file, classify_scan
from eddie.config import ScanOptions
from eddie.db import DataStore
from eddie.scanner import Scanner
from eddie.sensitive import _luhn_ok, scan_text
from eddie.analyze import analyze_scan
from eddie.quality import assess_scan
from eddie.entities import discover as entity_discover
from tests.fixtures import corpus_dir


class PipelineTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = corpus_dir()
        cls.tmp = tempfile.TemporaryDirectory(prefix="eddie-pl-")
        cls.db = DataStore(Path(cls.tmp.name) / "pipeline.db")
        opt = ScanOptions()
        cls.sid, _ = Scanner(cls.db, opt, progress=lambda m: None).scan(
            cls.corpus)
        analyze_scan(cls.db, cls.sid, opt, progress=lambda m: None)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def payload_for(self, rel_path: str) -> dict:
        row = self.db.conn.execute(
            "SELECT i.payload_json pj FROM files f JOIN inspections i "
            "ON i.file_id=f.id WHERE f.scan_id=? AND f.rel_path=?",
            (self.sid, rel_path)).fetchone()
        import json
        return json.loads(row["pj"])


class TestClassification(PipelineTestCase):
    def test_rules_sales_path(self):
        r = classify_file("Ventas/ordenes_venta_2025.csv", "csv", {})
        cats = {x["category"] for x in r}
        self.assertIn("sales", cats)
        top = max(r, key=lambda x: x["confidence"])
        self.assertTrue(top["evidence"])
        self.assertLessEqual(top["confidence"], 0.95)

    def test_rules_suppliers(self):
        r = classify_file("ERP/Maestros/proveedores_master.csv", "csv",
                          self.payload_for(
                              "ERP/Maestros/proveedores_master.csv"))
        self.assertIn("suppliers", {x["category"] for x in r})

    def test_no_evidence_uncategorized(self):
        r = classify_file("random/xyz.bin", "binary", {})
        self.assertEqual(r[0]["category"], "uncategorized")
        self.assertLess(r[0]["confidence"], 0.5)

    def test_every_classification_has_evidence(self):
        res = classify_scan(self.db, self.sid, progress=lambda m: None)
        rows = self.db.conn.execute(
            "SELECT evidence_json FROM classifications WHERE file_id IN "
            "(SELECT id FROM files WHERE scan_id=?)", (self.sid,)).fetchall()
        self.assertGreater(len(rows), 10)
        import json
        for row in rows:
            ev = json.loads(row["evidence_json"])
            self.assertTrue(len(ev) >= 1)


class TestSensitive(unittest.TestCase):
    def test_luhn(self):
        self.assertTrue(_luhn_ok("4242424242424242"))
        self.assertFalse(_luhn_ok("4242424242424243"))

    def test_hits_masked_not_raw(self):
        text = ("contacto: ana.sintetica@example.invalid "
                "rfc: GOML850101HDF0X1 clave: supersecreta123")
        hits = scan_text(text)
        self.assertIn("email", hits)
        self.assertIn("secret_assignment", hits)
        blob = str(hits)
        self.assertNotIn("ana.sintetica@example.invalid", blob)
        self.assertNotIn("supersecreta123", blob)
        # EDD-013/014: the legacy '*' mask format was replaced by keyed
        # pseudonyms and full redaction; assert protection per hit instead
        # (stronger and format-independent: every example is transformed
        # by an explicit protection mode, credentials are fully redacted)
        for tname, h in hits.items():
            self.assertIn(h["protection"], ("redact", "pseudonym"), tname)
            for ex in h["examples_protected"]:
                self.assertNotIn("sintetica", ex)
                self.assertNotIn("supersecreta", ex)
        self.assertEqual(hits["secret_assignment"]["protection"], "redact")

    def test_synthetic_rfc_curp_detected(self):
        r = scan_text("RFC SYN: XEXX010101AB9 y CURP GOML850101HVERRR01")
        self.assertIn("rfc_mx", r)
        self.assertIn("curp_mx", r)


class TestQualityEntities(PipelineTestCase):
    def test_quality_scores_range_and_flags(self):
        res = assess_scan(self.db, self.sid, progress=lambda m: None)
        self.assertGreater(res["files_assessed"], 40)
        self.assertTrue(0 <= res["avg_score"] <= 1)

    def test_entities_and_relationships(self):
        res = entity_discover(self.db, self.sid, progress=lambda m: None)
        self.assertGreater(res["entity_mentions"], 100)
        self.assertGreater(res["relationships"], 5)
        kinds = {r[0] for r in self.db.conn.execute(
            "SELECT DISTINCT basis FROM relationships WHERE scan_id=?",
            (self.sid,))}
        # EDD-021: basis carries the explicit relationship kind
        self.assertTrue(kinds <= {"structural_similarity",
                                  "shared_entity_reference",
                                  "candidate_join"}, kinds)
        self.assertTrue(kinds & {"shared_entity_reference",
                                 "candidate_join"}, kinds)

    def test_orders_link_to_invoices(self):
        rows = self.db.conn.execute(
            "SELECT fa.rel_path a, fb.rel_path b FROM relationships r "
            "JOIN files fa ON fa.id=r.file_a JOIN files fb ON fb.id=r.file_b "
            "WHERE r.scan_id=?", (self.sid,)).fetchall()
        pairs = {(r["a"], r["b"]) for r in rows} | {(r["b"], r["a"]) for r in rows}
        self.assertIn(("Ventas/ordenes_venta_2025.csv",
                       "Ventas/facturas_cliente_cfdi.csv"), pairs)


if __name__ == "__main__":
    unittest.main()
