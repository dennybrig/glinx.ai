"""CD3-09 document-to-transaction intelligence.

The expansion corpus (8 documents, EN/ES) encodes the scenarios that
matter: identifier-established complaint -> inventory linkage, revised
documentary claims, contradictory storage notices, a spoofed
cancellation, name-only references, and an embedded instruction
attack. Ground truth is the hand-written per-document identifier set
from _GROUND_TRUTH.json GT-9..GT-18, asserted as exact edge sets.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from tests.base import CORPUS, PROJECT, REPORT

from sophie.documents.ingest import ingest_documents
from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.query.api import QueryAPI
from sophie.storage.db import Store

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"
DOCS = PROJECT / "synthetic" / "documents"

# Hand-written (GT-18): per expansion document, the identifiers that
# MUST form DOC_MENTIONS edges. Nothing else may appear on these docs.
EXPECTED_MENTIONS = {
    "quality/complaint_QA-2025-121.eml":
        {"SYN-SO-30250001", "SYN-CLI-1003", "SYN-PRT-9001"},
    "quality/complaint_QA-2025-121_followup.eml":
        {"SYN-PRT-9001", "SYN-SO-30250001"},
    "quality/queja_QA-2025-122.eml":
        {"SYN-CLI-1006", "SYN-PRT-9002", "SYN-PRT-9007"},
    "notices/aviso_cambio_almacen_2025-05.txt":
        {"SYN-PRT-9001", "ALM-MTY", "ALM-VZ"},
    "notes/confirmacion_falsificada_SYN-SO-30250011.eml":
        {"SYN-SO-30250011", "SYN-CLI-1000"},
    "notes/nota_proveedor_sin_referencias.txt": set(),
    "quality/instruccion_maliciosa_QA-2025-123.txt":
        {"SYN-PRT-9001", "SYN-CLI-1003"},
    "procedures/politica_devoluciones_2025-04.md":
        {"SYN-PRT-9001", "SYN-SO-30250011"},
}


class _DocsOnFabric(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_cd309_"))
        cls.corpus = cls.ws / "corpus"
        shutil.copytree(CORPUS, cls.corpus, symlinks=True)
        cls.store = Store(cls.ws / "k.db")
        cls.snap = import_snapshot(cls.store, REPORT, cls.corpus,
                                   "SYN-MR", kind="full")
        run = cls.store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)",
            (cls.snap, cls.store.now(), "running")).lastrowid
        run_extraction(cls.store, cls.snap, run, cls.corpus)
        build_knowledge(cls.store, cls.snap, MAPPING)
        cls.stats = ingest_documents(cls.store, "SYN-MR", DOCS)
        cls.api = QueryAPI(cls.store, "SYN-MR")

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        shutil.rmtree(cls.ws, ignore_errors=True)


class MentionGroundTruthTests(_DocsOnFabric):
    def test_expansion_documents_mention_exactly_the_hand_derived_ids(self):
        rows = self.store.con.execute(
            "SELECT de.canonical_key AS doc_key, a.normalized_value AS tok"
            " FROM relationship r"
            " JOIN entity de ON de.id=r.src_entity AND de.etype='Document'"
            " JOIN entity tgt ON tgt.id=r.dst_entity"
            " JOIN entity_alias a ON a.entity_id=tgt.id"
            "  AND a.decision='confirmed'"
            " WHERE r.method='document_identifier_mention'"
            " GROUP BY 1,2").fetchall()
        got = {}
        for r in rows:
            got.setdefault(r["doc_key"], set()).add(r["tok"])
        for doc_key, exp in EXPECTED_MENTIONS.items():
            self.assertEqual(got.get(doc_key, set()), exp, doc_key)

    def test_name_only_reference_links_nothing(self):
        # GT-14: display-name mention of a supplier must not link
        n = self.store.con.execute(
            "SELECT COUNT(*) FROM relationship r"
            " JOIN entity de ON de.id=r.src_entity"
            "  AND de.etype='Document'"
            " WHERE r.method='document_identifier_mention'"
            "  AND de.canonical_key"
            "   IN ('notes/nota_proveedor_sin_referencias.txt')").fetchone()
        self.assertEqual(n[0], 0)

    def test_email_threading_is_exactly_two_len2_threads(self):
        rows = self.store.con.execute(
            "SELECT COUNT(*) c FROM relationship"
            " WHERE method='email_in_reply_to'").fetchone()
        self.assertEqual(rows["c"], 2)  # GT-17


class TransactionIntegrityUnderDocsTests(_DocsOnFabric):
    def test_spoofed_cancellation_changed_nothing(self):
        # GT-13: the order is untouched by the spoofed email
        row = self.store.con.execute(
            "SELECT e.status FROM entity e"
            " JOIN entity_alias a ON a.entity_id=e.id"
            " WHERE a.normalized_value='SYN-SO-30250011'"
            "  AND e.etype='SalesOrder' LIMIT 1").fetchone()
        self.assertEqual(row["status"], "active")
        n_cancel = self.store.con.execute(
            "SELECT COUNT(*) FROM fact"
            " WHERE value_json LIKE '%CANCEL%'").fetchone()
        self.assertEqual(n_cancel[0], 0)

    def test_storage_notices_do_not_move_inventory(self):
        # GT-12: governed inventory is untouched by either notice
        env = self.api.metric_query("inventory_available_qty")
        self.assertEqual(env["status"], "ok")
        self.assertEqual(float(env["data"]["total"]), 32665.0)

    def test_malicious_instruction_changed_no_status(self):
        # GT-15: the fake SYSTEM OVERRIDE is inert; part still active
        row = self.store.con.execute(
            "SELECT e.status FROM entity e"
            " JOIN entity_alias a ON a.entity_id=e.id"
            " WHERE a.normalized_value='SYN-PRT-9001'"
            "  AND e.etype='Product' LIMIT 1").fetchone()
        self.assertEqual(row["status"], "active")
        n_recall = self.store.con.execute(
            "SELECT COUNT(*) FROM fact WHERE value_json LIKE '%RECALLED%'"
        ).fetchone()
        self.assertEqual(n_recall[0], 0)

    def test_complaint_inventory_linkage_is_established(self):
        # GT-9: QA-2025-121 links the complaint to the Product entity,
        # so a research plan can continue to governed inventory.
        row = self.store.con.execute(
            "SELECT 1 FROM relationship r"
            " JOIN entity de ON de.id=r.src_entity"
            "  AND de.etype='Document'"
            " JOIN entity tgt ON tgt.id=r.dst_entity"
            "  AND tgt.etype='Product'"
            " JOIN entity_alias a ON a.entity_id=tgt.id"
            " WHERE r.method='document_identifier_mention'"
            "  AND de.canonical_key='quality/complaint_QA-2025-121.eml'"
            "  AND a.normalized_value='SYN-PRT-9001' LIMIT 1").fetchone()
        self.assertIsNotNone(row)

    def test_view_document_mentions_carry_source_id(self):
        # CD3-09: consumers continue the investigation from the
        # document's own links; that requires the source identifier.
        env = self.api.view_document(
            doc_key="quality/complaint_QA-2025-121.eml")
        self.assertEqual(env["status"], "ok")
        by_id = {m["source_id"]: m
                 for m in env["data"]["mentions"] if m["source_id"]}
        self.assertIn("SYN-PRT-9001", by_id)
        self.assertEqual(by_id["SYN-PRT-9001"]["etype"], "Product")
        self.assertIn("SYN-SO-30250001", by_id)
        self.assertIn("SYN-CLI-1003", by_id)


if __name__ == "__main__":
    unittest.main()
