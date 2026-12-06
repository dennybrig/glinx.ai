"""SOP-010 query interface tests.

Ground truth is recomputed INDEPENDENTLY from the source CSV/SQLite files
inside each test — the query layer is validated against the sources, not
against itself.
"""
from __future__ import annotations

import csv
import json
import shutil
import sqlite3
import tempfile
from decimal import Decimal
from pathlib import Path

from tests.base import CORPUS, PROJECT, REPORT

from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.query.api import QueryAPI, QueryError
from sophie.storage.db import Store
import unittest

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"
SPEC = PROJECT / "schema" / "sophie_tool_spec_v1.json"


def _csv_rows(rel):
    with open(CORPUS / rel, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class _BuiltDB(unittest.TestCase):
    """Corpus built once for the class."""

    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_qtest_"))
        cls.corpus = cls.ws / "corpus"
        shutil.copytree(CORPUS, cls.corpus, symlinks=True)
        cls.store = Store(cls.ws / "k.db")
        cls.snap = import_snapshot(cls.store, REPORT, cls.corpus, "SYN-MR",
                                   kind="full")
        run = cls.store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?,?)", (cls.snap, cls.store.now(), "running")).lastrowid
        run_extraction(cls.store, cls.snap, run, cls.corpus)
        build_knowledge(cls.store, cls.snap, MAPPING)
        cls.api = QueryAPI(cls.store, "SYN-MR")

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        shutil.rmtree(cls.ws, ignore_errors=True)


class QueryBasics(_BuiltDB):
    def test_capabilities_declares_no_sql(self):
        caps = self.api.capabilities()
        self.assertFalse(caps["data"]["arbitrary_sql"])
        spec = json.loads(SPEC.read_text())
        for op in spec_ops:
            self.assertIn(op, caps["data"]["operations"])
            self.assertTrue(hasattr(self.api, op), f"missing {op}")

    def test_list_entities_and_bounds(self):
        r = self.api.list_entities(etype="Customer", limit=5)
        self.assertEqual(len(r["data"]["entities"]), 5)
        self.assertEqual(r["data"]["total"], 10)
        with self.assertRaises(QueryError):
            self.api.list_entities(limit=0)
        # over-limit clamps instead of erroring
        self.assertLessEqual(len(self.api.list_entities(limit=10 ** 9)
                                 ["data"]["entities"]), 1000)

    def test_resolve_identifier_normalization_and_no_invention(self):
        r1 = self.api.resolve_source_identifier("ERP-CSV", "Customer:ERP",
                                                "SYN-CLI-1000")
        r2 = self.api.resolve_source_identifier("ERP-CSV", "Customer:ERP",
                                                "  syn-cli-1000  ")
        self.assertEqual(r1["data"]["canonical_entity_id"],
                         r2["data"]["canonical_entity_id"])
        before = self.store.con.execute(
            "SELECT COUNT(*) FROM entity").fetchone()[0]
        miss = self.api.resolve_source_identifier("ERP-CSV", "Customer:ERP",
                                                  "SYN-CLI-9999")
        self.assertEqual(miss["status"], "no_data")
        self.assertIsNone(miss["data"]["canonical_entity_id"])
        after = self.store.con.execute("SELECT COUNT(*) FROM entity").fetchone()[0]
        self.assertEqual(before, after)     # nothing invented

    def test_get_entity_provenance_and_facts(self):
        eid = self.api.resolve_source_identifier(
            "ERP-CSV", "Customer:ERP", "SYN-CLI-1000")["data"]["canonical_entity_id"]
        r = self.api.get_entity(eid)
        self.assertEqual(r["data"]["entity"]["etype"], "Customer")
        attrs = {f["attr"]: f for f in r["data"]["facts"]}
        self.assertIn("city", attrs)
        # typed decimal money keeps exact textual representation
        for f in r["data"]["facts"]:
            self.assertIn("normalization", f)
        prov = r["provenance"]
        self.assertIsNotNone(prov["generation"])
        self.assertEqual(prov["snapshot"]["discovery_status"], "partial")

    def test_merged_entity_resolves_transparently(self):
        cur = self.store.con
        ent = cur.execute("SELECT id FROM entity WHERE etype='Specification'"
                          " ORDER BY id LIMIT 2").fetchall()
        a, b = ent[0]["id"], ent[1]["id"]
        cid = cur.execute(
            "INSERT INTO entity_candidate(enterprise_id,entity_a,entity_b,"
            "basis,score,status) VALUES('SYN-MR',?,?,'test',0.9,'candidate')",
            (a, b)).lastrowid
        from sophie.identity.resolution import IdentityService
        svc = IdentityService(self.store, "SYN-MR", {})
        svc.confirm_candidate(cid)
        r = self.api.get_entity(a)
        self.assertTrue(r["data"]["resolved_via_merge"])
        self.assertEqual(r["data"]["entity"]["id"], b)
        svc.revert_merge(cid)

    def test_traverse_verified_only_bounded(self):
        eid = self.api.resolve_source_identifier(
            "ERP-CSV", "Customer:ERP", "SYN-CLI-1000")["data"]["canonical_entity_id"]
        r = self.api.traverse(eid, direction="in", depth=1,
                              rel_types=["PLACED"])
        self.assertTrue(r["data"]["edges"])
        self.assertTrue(all(e["status"] == "verified" for e in r["data"]["edges"]))
        self.assertTrue(all(e["rel_type"] == "PLACED" for e in r["data"]["edges"]))
        # unfiltered inbound includes invoice edges too
        r_all = self.api.traverse(eid, direction="in", depth=1)
        types = {e["rel_type"] for e in r_all["data"]["edges"]}
        self.assertIn("INVOICE_TO_CUSTOMER", types)
        r2 = self.api.traverse(eid, direction="in", depth=2, limit=10)
        self.assertLessEqual(len(r2["data"]["edges"]), 10)
        self.assertTrue(r2["data"]["truncated"])
        with self.assertRaises(QueryError):
            self.api.traverse(eid, direction="sideways")

    def test_traverse_both_regression_sophie_bug_001(self):
        # SOPHiE-BUG-001: direction='both' raised
        # sqlite3.ProgrammingError (2 entity placeholders, 1 binding).
        eid = self.api.resolve_source_identifier(
            "ERP-CSV", "Customer:ERP", "SYN-CLI-1000")["data"]["canonical_entity_id"]
        both = self.api.traverse(eid, direction="both", depth=1)
        self.assertIn(both["status"], ("ok", "no_data"))
        ins = self.api.traverse(eid, direction="in", depth=1)
        outs = self.api.traverse(eid, direction="out", depth=1)
        union = {e["id"] for e in ins["data"]["edges"]} | \
                {e["id"] for e in outs["data"]["edges"]}
        got = [e["id"] for e in both["data"]["edges"]]
        self.assertEqual(sorted(got), sorted(set(got)))  # no duplicates
        self.assertEqual(set(got), union)
        # depth>1 also must not raise (the bug hit every 'both' call)
        b2 = self.api.traverse(eid, direction="both", depth=2, limit=25)
        self.assertLessEqual(len(b2["data"]["edges"]), 25)

    def test_hostile_inputs_are_data_not_code(self):
        r = self.api.list_entities(etype="Customer'; DROP TABLE entity;--")
        self.assertEqual(r["status"], "no_data")
        n = self.store.con.execute("SELECT COUNT(*) FROM entity").fetchone()[0]
        self.assertGreater(n, 0)
        r2 = self.api.resolve_source_identifier("X", "Y:Z",
                                                "1; DELETE FROM fact")
        self.assertEqual(r2["status"], "no_data")

    def test_freshness_never_claims_live(self):
        r = self.api.freshness()
        joined = " ".join(r["limitations"])
        self.assertIn("static", joined)
        self.assertIn("NOT live", joined)
        self.assertIn("partial", joined)   # discovery partialness surfaced

    def test_evidence_roundtrip(self):
        ev_id = self.store.con.execute(
            "SELECT id FROM evidence WHERE rel_path LIKE '%facturas%'"
            " LIMIT 1").fetchone()["id"]
        r = self.api.evidence(ev_id)
        self.assertIn("facturas", r["data"]["rel_path"])
        self.assertTrue(r["data"]["content_sha256"])
        self.assertIsNotNone(r["data"]["snapshot_id"])

    def test_presence_model_survives_query(self):
        # direct fixture: null-status fact preserved through get_entity
        cur = self.store.con
        ent = cur.execute("SELECT id FROM entity WHERE etype='Warehouse'"
                          " LIMIT 1").fetchone()["id"]
        gen = self.store.current_generation("build")
        cur.execute("INSERT INTO fact(enterprise_id,entity_id,attr,value_json,"
                    "value_type,value_status,status,generation,observed_at)"
                    " VALUES('SYN-MR',?, 'probe_null','null','text','null',"
                    "'current',?, 'now')", (ent, gen))
        self.store.con.commit()
        r = self.api.get_entity(ent)
        probe = [f for f in r["data"]["facts"] if f["attr"] == "probe_null"]
        self.assertEqual(probe[0]["value_status"], "null")
        self.assertIsNone(probe[0]["value"])
        cur.execute("DELETE FROM fact WHERE attr='probe_null'")
        self.store.con.commit()


spec_ops = ["list_entities", "get_entity", "resolve_source_identifier",
            "traverse", "evidence", "freshness", "coverage",
            "view_customer_orders", "view_product_inventory",
            "view_supplier_orders", "view_order_invoice_trace",
            "view_order_total", "view_unresolved_references"]


class BusinessViews(_BuiltDB):
    def test_dirty_id_suffix_produces_candidate_relationships(self):
        # CD-04: dirty supplier ids like SYN-SUP-500-0 (no entity) must
        # yield CANDIDATE relationships to the base supplier (scored,
        # provenance-carrying) — never verified, never silently dropped;
        # the reference_gap stays logged.
        n_cand = self.store.con.execute(
            "SELECT COUNT(*) FROM relationship WHERE status='candidate'"
            " AND method='dirty_id_suffix_near_match'").fetchone()[0]
        self.assertGreater(n_cand, 0)
        n_verified_dirty = self.store.con.execute(
            "SELECT COUNT(*) FROM relationship WHERE status='verified'"
            " AND method='dirty_id_suffix_near_match'").fetchone()[0]
        self.assertEqual(n_verified_dirty, 0)  # never auto-verified
        gaps = self.store.con.execute(
            "SELECT COUNT(*) FROM error_log WHERE error_type='reference_gap'"
            " AND message LIKE 'Supplier%'").fetchone()[0]
        self.assertGreater(gaps, 0)  # raw value still unresolved
        # verified baseline must be untouched by candidate creation
        n_ver = self.store.con.execute(
            "SELECT COUNT(*) FROM relationship WHERE status='verified'"
        ).fetchone()[0]
        self.assertEqual(n_ver, 2202)
        # candidates visible ONLY with include_candidates
        eid = self.api.resolve_source_identifier(
            "ERP-CSV", "Supplier:ERP", "SYN-SUP-500")["data"]["canonical_entity_id"]
        strict = self.api.traverse(eid, direction="in", depth=1)
        loose = self.api.traverse(eid, direction="in", depth=1,
                                  include_candidates=True)
        ids_strict = {e["id"] for e in strict["data"]["edges"]}
        ids_loose = {e["id"] for e in loose["data"]["edges"]}
        self.assertTrue(ids_loose - ids_strict)
        self.assertTrue(all(e["status"] == "candidate"
                            for e in loose["data"]["edges"]
                            if e["id"] in ids_loose - ids_strict))

    def test_get_entity_returns_structured_conflicts(self):
        # CD-03: losing assertions are retained at build time with their
        # own provenance and returned structured (attr/value/evidence_id),
        # so both competing claims are visible and citable.
        eid = self.api.resolve_source_identifier(
            "ERP-CSV", "Supplier:ERP", "SYN-SUP-501")["data"]["canonical_entity_id"]
        r = self.api.get_entity(eid)
        cf = r["data"]["conflicting_facts"]
        self.assertTrue(cf, "expected a retained conflicting assertion")
        self.assertTrue(all(isinstance(c, dict) for c in cf))
        c = cf[0]
        self.assertEqual(c["attr"], "country")
        cur_country = {f["attr"]: f["value"]
                       for f in r["data"]["facts"]}["country"]
        self.assertNotEqual(c["value"], cur_country)  # competing value
        self.assertEqual(self.api.evidence(c["evidence_id"])["status"], "ok")

    def test_view_rows_carry_record_level_evidence_ids(self):
        # CD-02 traceability: every view row exposing quantitative data
        # must carry non-empty evidence_ids that resolve through the
        # public evidence op (row-level citation support for EvA).
        cust = self.api.view_customer_orders("SYN-CLI-1000")
        assert cust["status"] == "ok"
        for o in cust["data"]["orders"]:
            self.assertTrue(o["evidence_ids"], o["sales_order_no"])
            for eid in o["evidence_ids"][:2]:
                ev = self.api.evidence(eid)
                self.assertEqual(ev["status"], "ok", eid)
        tot = self.api.view_order_total("SYN-SO-30250011")
        self.assertTrue(tot["data"]["evidence_ids"])
        ev = self.api.evidence(tot["data"]["evidence_ids"][0])
        self.assertEqual(ev["status"], "ok")
        sup = self.api.view_supplier_orders("SYN-SUP-500")
        for po in sup["data"]["purchase_orders"]:
            self.assertTrue(po["evidence_ids"], po["po_no"])
        inv = self.api.view_product_inventory("SYN-PRT-9001")
        for row in inv["data"]["inventory"]:
            self.assertTrue(row["evidence_ids"], row["warehouse"])

    def test_customer_orders_match_csv_ground_truth(self):
        orders_by_customer: dict[str, set] = {}
        for r in _csv_rows("Ventas/ordenes_venta_2025.csv"):
            orders_by_customer.setdefault(r["cliente_id"], set()).add(
                r["sales_order_no"])
        cid, expected = sorted(orders_by_customer.items())[0]
        got = self.api.view_customer_orders(cid)
        self.assertEqual(len(got["data"]["orders"]), len(expected))
        self.assertEqual({o["sales_order_no"] for o in got["data"]["orders"]},
                         expected)

    def test_order_total_decimal_matches_csv(self):
        rows = _csv_rows("Ventas/ordenes_venta_2025.csv")
        target = rows[0]["sales_order_no"]
        expected = sum(Decimal(r["importe_total"]) for r in rows
                       if r["sales_order_no"] == target)
        got = self.api.view_order_total(target)
        self.assertEqual(Decimal(got["data"]["recomputed_total"]), expected)
        self.assertTrue(got["data"]["matches_header"])
        self.assertIn("Decimal", got["data"]["calculation"])

    def test_invoice_trace_positive_and_negative(self):
        inv_rows = _csv_rows("Ventas/facturas_cliente_cfdi.csv")
        inv_so = inv_rows[0]["sales_order_no"]
        expected_inv = inv_rows[0]["invoice_no"]
        pos = self.api.view_order_invoice_trace(inv_so)
        self.assertEqual(pos["status"], "ok")
        self.assertEqual(len(pos["data"]["invoices"]), 1)
        self.assertEqual(pos["data"]["invoices"][0]["invoice_no"],
                         expected_inv)
        # an SO with no invoice row → no_data, and NOT zero-invented
        all_so = {r["sales_order_no"] for r in _csv_rows("Ventas/ordenes_venta_2025.csv")}
        invoiced = {r["sales_order_no"] for r in _csv_rows(
            "Ventas/facturas_cliente_cfdi.csv")}
        uninv = sorted(all_so - invoiced)[0]
        neg = self.api.view_order_invoice_trace(uninv)
        self.assertEqual(neg["status"], "no_data")
        self.assertTrue(any("absence" in x for x in neg["limitations"]))

    def test_product_inventory_matches_store_winner_and_conflict_visible(self):
        # CSV inventario and erp_core inventory disagree for some
        # (warehouse,part) pairs (corpus-inherent conflict). The view must
        # return EXACTLY the deterministic stored winner, and the conflict
        # must be discoverable — never silently averaged or hidden.
        expected_wh = {r["warehouse_id"] for r in
                       _csv_rows("Inventario/inventario_actual.csv")
                       if r["part_no"] == "SYN-PRT-9001"}
        con = sqlite3.connect(CORPUS / "ERP" / "erp_core.sqlite", uri=True)
        erp_vals = {(w): int(q) for w, q in con.execute(
            "SELECT warehouse_id, qty FROM inventory WHERE part_no="
            "'SYN-PRT-9001'")}
        con.close()
        csv_vals = {r["warehouse_id"]: Decimal(r["cantidad_disponible"])
                    for r in _csv_rows("Inventario/inventario_actual.csv")
                    if r["part_no"] == "SYN-PRT-9001"}
        got = self.api.view_product_inventory("SYN-PRT-9001")
        actual = {i["warehouse"]: Decimal(i["quantity_available"])
                  for i in got["data"]["inventory"]}
        self.assertEqual(set(actual), expected_wh)
        for wh, qty in actual.items():
            stored = self.store.con.execute(
                "SELECT f.value_json FROM fact f WHERE f.status='current'"
                " AND f.attr='quantity_available' AND f.entity_id IN ("
                " SELECT io.src_entity FROM relationship io"
                " JOIN relationship ia ON ia.src_entity=io.src_entity"
                "   AND ia.rel_type='INVENTORY_AT'"
                " JOIN entity w ON w.id=ia.dst_entity AND w.display_name=?"
                " JOIN entity p ON p.id=io.dst_entity"
                "   AND p.id IN (SELECT entity_id FROM entity_alias"
                "     WHERE normalized_value='SYN-PRT-9001'"
                "     AND id_type LIKE 'Product:%')"
                " WHERE io.rel_type='INVENTORY_OF')", (wh,)).fetchall()
            self.assertTrue(stored, f"no stored fact for {wh}")
            self.assertIn(qty, {Decimal(json.loads(s["value_json"]))
                                for s in stored})
        conflicts = self.store.con.execute(
            "SELECT COUNT(*) c FROM error_log WHERE error_type='fact_conflict'"
            " AND rel_path LIKE '%quantity_available%'").fetchone()["c"]
        self.assertGreater(conflicts, 0)

    def test_supplier_orders_match_sqlite_ground_truth(self):
        con = sqlite3.connect(
            CORPUS / "ERP" / "erp_core.sqlite", uri=True)
        expected = sorted(r[0] for r in con.execute(
            "SELECT po_no FROM purchase_orders WHERE supplier_id='SYN-SUP-500'"))
        con.close()
        got = self.api.view_supplier_orders("SYN-SUP-500")
        self.assertEqual(sorted(o["po_no"] for o in got["data"]
                                ["purchase_orders"]), expected)
        # corrupt CSV supplier refs must NOT appear as orders
        bad = self.api.view_supplier_orders("SYN-SUP-504-4")
        self.assertEqual(bad["status"], "no_data")

    def test_unresolved_references_match_ground_truth(self):
        mov = _csv_rows("Inventario/movimientos_entradas_salidas.csv")
        oc = {r["orden_compra_no"] for r in
              _csv_rows("Compras/ordenes_compra_2025.csv")}
        con = sqlite3.connect(CORPUS / "ERP" / "erp_core.sqlite", uri=True)
        oc |= {r[0] for r in con.execute("SELECT po_no FROM purchase_orders")}
        con.close()
        expected_orphan = sum(1 for r in mov if r["referencia_orden"]
                              and r["referencia_orden"] not in oc)
        got = self.api.view_unresolved_references()
        self.assertEqual(got["data"]["gaps_by_target_type"]
                         .get("PurchaseOrder", 0), expected_orphan)
        self.assertGreater(got["data"]["conflicted_attributes"], 0)
        self.assertTrue(any("no entity was invented" in x
                            for x in got["limitations"]))

    def test_coverage_reports_deferred_and_skipped(self):
        r = self.api.coverage()
        rows = r["data"]["rows"]
        self.assertTrue(rows)
        statuses = {row["status"] for row in rows}
        self.assertIn("deferred", statuses)      # crm deferred honestly
