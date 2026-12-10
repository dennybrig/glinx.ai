"""Tests for ontology validation (SOP-004), canonical identity (SOP-005),
relationship construction and knowledge-building semantics (SOP-006/009).

Ground-truth numbers below were independently established from the source
records of the synthetic corpus (csv/sqlite inspection), not from the
implementation's own output.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from tests.base import PROJECT, REPORT, SophieTestCase

from sophie.identity.resolution import IdentityService, canonical_key, normalize_name
from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.ontology.loader import (OntologyError, effective_attributes,
                                    load_ontology, register_ontology,
                                    validate_ontology)
from sophie.storage.db import Store

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"


class OntologyTests(SophieTestCase):
    def test_ontology_loads_and_validates(self):
        onto = load_ontology()
        self.assertEqual(onto["version"], "1.0.0")
        for required in ("Customer", "Supplier", "Product", "SalesOrder",
                         "SalesOrderLine", "PurchaseOrder", "Invoice",
                         "InventoryRecord", "Warehouse", "ProductionOrder",
                         "QualityInspection", "Nonconformance", "Employee",
                         "Document"):
            self.assertIn(required, onto["entity_types"])
        for rel in ("PLACED", "CONTAINS_LINE", "REFERENCES_PRODUCT"):
            self.assertIn(rel, onto["relationship_types"])

    def test_validator_rejects_bad_structures(self):
        onto = load_ontology()
        bad = copy.deepcopy(onto)
        bad["entity_types"]["Ghost"] = {"parent": "Nonexistent"}
        with self.assertRaises(OntologyError):
            validate_ontology(bad)
        bad = copy.deepcopy(onto)
        bad["relationship_types"]["Weird"] = {"src": "Customer", "dst": "Nope"}
        with self.assertRaises(OntologyError):
            validate_ontology(bad)
        bad = copy.deepcopy(onto)
        bad["relationship_types"]["Weird"] = {"src": "Customer", "dst": "Product",
                                              "cardinality": "MANY-WILD"}
        with self.assertRaises(OntologyError):
            validate_ontology(bad)
        bad = copy.deepcopy(onto)   # parent cycle
        bad["entity_types"]["Party"] = {"parent": "Customer"}
        with self.assertRaises(OntologyError):
            validate_ontology(bad)

    def test_inheritance(self):
        onto = load_ontology()
        self.assertIn("order_date", effective_attributes(onto, "SalesOrder"))
        self.assertNotIn("order_date", effective_attributes(onto, "Customer"))
        attrs = effective_attributes(onto, "Customer")
        self.assertEqual(attrs["phone"], "restricted_text")   # inherited protection

    def test_register_idempotent(self):
        store = Store(self.ws / "k.db")
        onto = load_ontology()
        register_ontology(store, onto, "x")
        register_ontology(store, onto, "x")
        n = store.con.execute("SELECT COUNT(*) c FROM ontology").fetchone()["c"]
        self.assertEqual(n, 1)
        store.close()


class IdentityTests(SophieTestCase):
    def _svc(self):
        store = Store(self.ws / "k.db")
        svc = IdentityService(store, "SYN-MR", {
            "Customer": {"namespace": "ERP",
                         "systems": ["ERP-CSV", "ERP-SQLITE"]}})
        return store, svc

    def test_canonical_key_stability_and_separation(self):
        k1 = canonical_key("SYN-MR", "Customer", "ERP", " syn-cli-1 ")
        k2 = canonical_key("SYN-MR", "Customer", "ERP", "SYN-CLI-1")
        self.assertEqual(k1, k2)                      # normalized, stable
        self.assertNotEqual(k1, canonical_key("OTHER", "Customer", "ERP", "SYN-CLI-1"))
        self.assertNotEqual(k1, canonical_key("SYN-MR", "Supplier", "ERP", "SYN-CLI-1"))
        self.assertNotEqual(k1, canonical_key("SYN-MR", "Customer", "CRM", "SYN-CLI-1"))

    def test_namespace_equivalence_and_isolation(self):
        store, svc = self._svc()
        a = svc.resolve_or_create("Customer", "SYN-CLI-1", "ERP-CSV")
        b = svc.resolve_or_create("Customer", "SYN-CLI-1", "ERP-SQLITE")
        self.assertEqual(a, b)                        # same namespace: merge
        c = svc.resolve_or_create("Customer", "SYN-CLI-1", "SAP-LEGACY")
        self.assertNotEqual(a, c)                     # unconfigured system: own ns
        # second resolve does not duplicate aliases
        svc.resolve_or_create("Customer", "SYN-CLI-1", "ERP-CSV")
        n = store.con.execute(
            "SELECT COUNT(*) c FROM entity_alias").fetchone()["c"]
        self.assertEqual(n, 3)       # one per source system, no duplicates
        self.assertEqual(svc.find("Customer", " SYN-CLI-1 ", "ERP-SQLITE"), a)
        store.close()

    def test_enterprise_isolation(self):
        s1, svc1 = self._svc()
        e1 = svc1.resolve_or_create("Customer", "X-1", "ERP-CSV")
        svc2 = IdentityService(s1, "SYN-OTHER", {})
        e2 = svc2.resolve_or_create("Customer", "X-1", "ERP-CSV")
        self.assertNotEqual(e1, e2)
        s1.close()

    def test_names_never_merge_only_candidates(self):
        store, svc = self._svc()
        a = svc.resolve_or_create("Customer", "CLI-1", "ERP-CSV",
                                  display_name="Acme Comercial")
        b = svc.resolve_or_create("Customer", "CLI-2", "ERP-CSV",
                                  display_name="  acme   comercial ")
        self.assertNotEqual(a, b)
        added = svc.scan_name_candidates("Customer")
        self.assertEqual(added, 1)
        row = store.con.execute(
            "SELECT * FROM entity_candidate WHERE basis='normalized_name_equal'"
        ).fetchone()
        self.assertEqual(row["status"], "candidate")
        statuses = [r["status"] for r in
                    store.con.execute("SELECT status FROM entity")]
        self.assertNotIn("merged_into", statuses)     # scan never merges
        # duplicate scan adds nothing
        self.assertEqual(svc.scan_name_candidates("Customer"), 0)
        store.close()

    def test_confirm_and_revert_merge_roundtrip(self):
        store, svc = self._svc()
        a = svc.resolve_or_create("Customer", "CLI-1", "ERP-CSV")
        b = svc.resolve_or_create("Customer", "CLI-2", "ERP-CSV")
        svc.candidate_from_name(a, b, "normalized_name_equal", 0.6)
        cid = store.con.execute("SELECT id FROM entity_candidate").fetchone()["id"]
        survivor = svc.confirm_candidate(cid)
        self.assertEqual(survivor, b)
        self.assertEqual(svc.resolve(a), b)
        self.assertEqual(svc.resolve(b), b)
        svc.revert_merge(cid)
        self.assertEqual(svc.resolve(a), a)
        row = store.con.execute("SELECT status FROM entity WHERE id=?",
                                (a,)).fetchone()
        self.assertEqual(row["status"], "active")
        store.close()

    def test_normalize_name(self):
        self.assertEqual(normalize_name("  Acme   S.A.  "), "acme s.a.")
        self.assertEqual(normalize_name(None), "")


class BuilderTests(SophieTestCase):
    """End-to-end on the authorized corpus copy. Independent ground truth
    (computed directly from source files): 10 customers, 8 suppliers,
    12 products, 130 invoices, 260 sales orders (CSV), 180 POs,
    invoice→SO refs 130/130 match; CSV PO→supplier refs 0/180 match
    (corrupt suffixes), erp PO→supplier 20/20 match; movement→OC refs
    0/499 match (orphans); MO→inspections 120/120 match."""

    def _pipeline(self, corpus=None, report=REPORT, kind="full"):
        corpus = corpus or self.corpus_copy()
        store = Store(self.ws / "k.db")
        snap = import_snapshot(store, report, corpus, "SYN-MR", kind=kind)
        run = store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)", (snap, store.now(), "running")).lastrowid
        run_extraction(store, snap, run, Path(corpus))
        return store, snap

    def test_end_to_end_fabric_counts(self):
        store, snap = self._pipeline()
        b = build_knowledge(store, snap, MAPPING)
        cur = store.con
        counts = dict(cur.execute(
            "SELECT etype, COUNT(*) FROM entity GROUP BY 1"))
        self.assertEqual(counts["Customer"], 10)
        self.assertEqual(counts["Supplier"], 8)
        self.assertEqual(counts["Product"], 12)
        self.assertEqual(counts["Invoice"], 130)
        self.assertEqual(counts["SalesOrder"], 260)
        self.assertEqual(counts["PurchaseOrder"], 180)
        self.assertEqual(counts["Warehouse"], 3)
        self.assertEqual(counts["Employee"], 8)
        rels = dict(cur.execute(
            "SELECT rel_type, COUNT(*) FROM relationship"
            " WHERE status='verified' GROUP BY 1"))
        self.assertEqual(rels["INVOICE_FOR_ORDER"], 130)
        self.assertEqual(rels["INVOICE_TO_CUSTOMER"], 130)
        self.assertEqual(rels["PO_PLACED_WITH"], 20)      # only erp refs valid
        self.assertEqual(rels["MO_GENERATED_LOT"], 120)
        self.assertEqual(rels["INSPECTION_FOUND_NC"], 40)
        self.assertGreaterEqual(rels["PLACED"], 260)
        # honest gap accounting: broken refs recorded, never invented entities
        gaps = dict(cur.execute(
            "SELECT substr(message,1,instr(message,' id ')-1) t, COUNT(*)"
            " FROM error_log WHERE error_type='reference_gap' GROUP BY t"))
        self.assertEqual(gaps.get("PurchaseOrder"), 500)
        self.assertEqual(gaps.get("Supplier"), 180)
        self.assertEqual(counts.get("Nonconformance", 0), 40)
        # partial discovery carried through, never laundered
        self.assertEqual(b["carried_discovery_status"], "partial")
        self.assertEqual(b["status"], "partial")
        store.close()

    def test_idempotent_rebuild_zero_delta(self):
        store, snap = self._pipeline()
        build_knowledge(store, snap, MAPPING)
        b2 = build_knowledge(store, snap, MAPPING)
        for k in ("entities_new", "facts_new", "facts_superseded",
                  "facts_retracted", "relationships_verified"):
            self.assertEqual(b2[k], 0, f"{k} nonzero on unchanged rebuild")
        # no duplicate entities/relationships structurally
        dup = store.con.execute(
            "SELECT COUNT(*) FROM (SELECT enterprise_id, etype, canonical_key"
            " FROM entity GROUP BY 1,2,3 HAVING COUNT(*)>1)").fetchone()[0]
        self.assertEqual(dup, 0)
        store.close()

    def test_fault_injection_atomic_rollback(self):
        store, snap = self._pipeline()
        build_knowledge(store, snap, MAPPING)
        before_ent = store.con.execute("SELECT COUNT(*) c FROM entity").fetchone()["c"]
        before_fact = store.con.execute("SELECT COUNT(*) c FROM fact").fetchone()["c"]
        os.environ["SOPHIE_FAULT_AT"] = "build:commit"
        try:
            with self.assertRaises(RuntimeError):
                build_knowledge(store, snap, MAPPING)
        finally:
            os.environ.pop("SOPHIE_FAULT_AT", None)
        gen_row = store.con.execute(
            "SELECT status FROM knowledge_generation WHERE stage='build'"
            " ORDER BY generation DESC LIMIT 1").fetchone()
        self.assertEqual(gen_row["status"], "abandoned")
        self.assertEqual(store.current_generation("build"), 1)
        after_ent = store.con.execute("SELECT COUNT(*) c FROM entity").fetchone()["c"]
        after_fact = store.con.execute("SELECT COUNT(*) c FROM fact").fetchone()["c"]
        self.assertEqual((after_ent, after_fact), (before_ent, before_fact))
        store.close()

    def _edit_corpus(self, corpus, rel, mutate):
        p = corpus / rel
        lines = p.read_text(encoding="utf-8").splitlines()
        p.write_text(mutate(lines), encoding="utf-8")

    def test_changed_record_supersedes_fact(self):
        corpus = self.corpus_copy()
        store, snap1 = self._pipeline(corpus)
        build_knowledge(store, snap1, MAPPING)
        # change one customer's city in the corpus
        def mutate(lines):
            head, *rows = lines
            cid_field = head.split(",").index("ciudad")
            first = rows[0].split(",")
            first[cid_field] = "OTRA CIUDAD"
            return "\n".join([head, ",".join(first)] + rows[1:])
        self._edit_corpus(corpus, "ERP/Maestros/clientes_master.csv", mutate)
        snap2 = import_snapshot(store, REPORT, corpus, "SYN-MR", kind="full")
        self.assertNotEqual(snap1, snap2)
        run2 = store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)", (snap2, store.now(), "running")).lastrowid
        run_extraction(store, snap2, run2, Path(corpus))
        b2 = build_knowledge(store, snap2, MAPPING)
        self.assertGreaterEqual(b2["facts_superseded"], 1)
        chain = store.con.execute(
            "SELECT f.value_json, p.value_json FROM fact f"
            " JOIN fact p ON f.supersedes_id=p.id LIMIT 3").fetchall()
        self.assertTrue(chain)
        self.assertTrue(any("OTRA CIUDAD" in r["value_json"] for r in chain))
        store.close()

    def test_approved_register_schema_survives_rename(self):
        corpus = self.corpus_copy()
        (corpus / "Compras/ordenes_compra_2025.csv").rename(corpus / "register.csv")
        store, snap = self._pipeline(corpus)
        self.addCleanup(store.close)
        build_knowledge(store, snap, MAPPING)
        count = store.con.execute(
            "SELECT COUNT(DISTINCT record_no) FROM evidence WHERE rel_path='register.csv'"
        ).fetchone()[0]
        self.assertEqual(count, 180)

    def test_full_snapshot_removal_retracts(self):
        corpus = self.corpus_copy()
        store, snap1 = self._pipeline(corpus)
        build_knowledge(store, snap1, MAPPING)
        # delete the employees file; report copy adjusted to new file count
        (corpus / "Recursos_Humanos" / "nomina_empleados.csv").unlink()
        rep = json.loads(Path(REPORT).read_text())
        rep["report"]["summary"]["files"] -= 1
        rp = self.ws / "report2.json"
        rp.write_text(json.dumps(rep))
        snap2 = import_snapshot(store, rp, corpus, "SYN-MR", kind="full")
        run2 = store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)", (snap2, store.now(), "running")).lastrowid
        run_extraction(store, snap2, run2, Path(corpus))
        b2 = build_knowledge(store, snap2, MAPPING)
        self.assertGreaterEqual(b2["facts_retracted"], 1)
        live_emp_facts = store.con.execute(
            "SELECT COUNT(*) c FROM fact f JOIN entity e ON f.entity_id=e.id"
            " WHERE e.etype='Employee' AND f.status='current'").fetchone()["c"]
        self.assertEqual(live_emp_facts, 0)   # nothing falsely current
        store.close()

    def test_partial_export_absence_is_not_deletion(self):
        corpus = self.corpus_copy()
        store, snap1 = self._pipeline(corpus)
        build_knowledge(store, snap1, MAPPING)
        # drop one customer row; import as PARTIAL snapshot
        def mutate(lines):
            head, *rows = lines
            return "\n".join([head] + rows[1:])
        self._edit_corpus(corpus, "ERP/Maestros/clientes_master.csv", mutate)
        snap2 = import_snapshot(store, REPORT, corpus, "SYN-MR", kind="partial")
        run2 = store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)", (snap2, store.now(), "running")).lastrowid
        run_extraction(store, snap2, run2, Path(corpus))
        b2 = build_knowledge(store, snap2, MAPPING)
        self.assertEqual(b2["facts_retracted"], 0)
        self.assertGreaterEqual(b2["absent_in_partial_not_retracted"], 1)
        # the vanished customer's facts remain current (absence != proof)
        still = store.con.execute(
            "SELECT COUNT(*) c FROM fact WHERE status='current'").fetchone()["c"]
        self.assertGreater(still, 0)
        store.close()

    def test_conflict_resolution_deterministic(self):
        store, snap = self._pipeline()
        b = build_knowledge(store, snap, MAPPING)
        self.assertGreater(b["facts_conflicted"], 0)
        log = store.con.execute(
            "SELECT message FROM error_log WHERE error_type='fact_conflict'"
            " ORDER BY id LIMIT 1").fetchone()
        self.assertIn("distinct usable", log["message"])
        # winner stable across rebuild: no churn
        b2 = build_knowledge(store, snap, MAPPING)
        self.assertEqual(b2["facts_superseded"], 0)
        self.assertEqual(b2["facts_conflicted"], b["facts_conflicted"])
        store.close()

    def test_unrelated_same_named_columns_no_cross_join(self):
        """Two datasets using similar column names but disjoint id spaces
        must not join (SOP-006 test requirement)."""
        corpus = self.corpus_copy()
        # HR 'empleado_id' vs CRM numeric ids: verify no relationship
        # type joins Employee to non-Employee entities
        store, snap = self._pipeline(corpus)
        build_knowledge(store, snap, MAPPING)
        bad = store.con.execute(
            "SELECT COUNT(*) FROM relationship r JOIN entity s ON r.src_entity=s.id"
            " JOIN entity d ON r.dst_entity=d.id"
            " WHERE (s.etype='Employee') != (d.etype='Employee')").fetchone()[0]
        self.assertEqual(bad, 0)
        store.close()
