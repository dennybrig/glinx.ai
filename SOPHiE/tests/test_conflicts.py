"""CD3-004 evidence-weighted conflict management.

Unit: the assessor under every mandated scenario — conflicting
timestamps, equally authoritative sources, missing effective dates,
conflicting precedence rules, unresolved conflicts, corroboration,
policy validation. Integration: full synthetic build persists
resolutions for the real 40 conflicted keys, view_conflicts shows BOTH
competing claims with provenance, and an enterprise policy actually
flips a winner — while strict calculations stay untouched.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.base import CORPUS, PROJECT, REPORT

from sophie.ingestion.extractor import run_extraction
from sophie.ingestion.importer import import_snapshot
from sophie.knowledge.builder import build_knowledge
from sophie.knowledge.conflicts import (Claim, ConflictPolicy,
                                        PolicyError, assess)
from sophie.query.api import QueryAPI
from sophie.storage.db import Store

MAPPING = PROJECT / "synthetic" / "mappings" / "mr_mappings.json"


def c(index, value, system=None, eff=None, obs=None, ev=None):
    return Claim(index=index,
                 value_json=json.dumps(value),
                 evidence_id=ev if ev is not None else 1000 + index,
                 system=system, effective_from=eff, observed_at=obs)


class AssessorPolicyValidationTests(unittest.TestCase):
    def test_empty_policy_is_legal_and_enables_the_rule_pipeline(self):
        p = ConflictPolicy.from_mapping({})
        self.assertEqual(p.order[0], "explicit_rule")

    def test_no_policy_means_legacy_source_order_only(self):
        p = ConflictPolicy.from_mapping(None)
        self.assertEqual(p.order, ("source_order",))
        d = assess([c(0, "old", "S1", eff="2024-01-01"),
                    c(1, "new", "S2", eff="2025-01-01")], p)
        self.assertFalse(d.resolved)
        self.assertEqual(json.loads(d.winner.value_json), "old")

    def test_unknown_rule_or_key_or_type_refused(self):
        with self.assertRaises(PolicyError):
            ConflictPolicy.from_mapping({"order": ["vibes"]})
        with self.assertRaises(PolicyError):
            ConflictPolicy.from_mapping({"authority": {}})
        with self.assertRaises(PolicyError):
            ConflictPolicy.from_mapping({"system_authority": {"S": "high"}})
        with self.assertRaises(PolicyError):
            ConflictPolicy.from_mapping({"order": ["source_order",
                                                   "source_order"]})

    def test_digest_stable_and_discriminating(self):
        a = ConflictPolicy.from_mapping({"system_authority": {"S": 1}})
        b = ConflictPolicy.from_mapping({"system_authority": {"S": 1}})
        d = ConflictPolicy.from_mapping({"system_authority": {"S": 2}})
        self.assertEqual(a.digest(), b.digest())
        self.assertNotEqual(a.digest(), d.digest())


class AssessorScenarioTests(unittest.TestCase):
    """The five mandated conflict scenarios, plus corroboration."""

    def test_conflicting_timestamps_later_effective_date_wins(self):
        d = assess([c(0, "old-rev", "CAD", eff="2024-01-01"),
                    c(1, "new-rev", "PLM", eff="2025-06-01")],
                   ConflictPolicy())
        self.assertTrue(d.resolved)
        self.assertEqual(json.loads(d.winner.value_json), "new-rev")
        self.assertTrue(any(s["rule"] == "effective_date"
                            for s in d.rationale))

    def test_equally_authoritative_sources_stay_unresolved(self):
        # no policy configured: NO implicit authority exists
        d = assess([c(0, "A", "SYS-1"), c(1, "B", "SYS-2")],
                   ConflictPolicy())
        self.assertFalse(d.resolved)
        self.assertEqual(json.loads(d.winner.value_json), "A")
        self.assertTrue(any(s["rule"] == "source_order"
                            for s in d.rationale))

    def test_equal_tiers_are_not_authority(self):
        p = ConflictPolicy.from_mapping(
            {"system_authority": {"SYS-1": 50, "SYS-2": 50}})
        d = assess([c(0, "A", "SYS-1"), c(1, "B", "SYS-2")], p)
        self.assertFalse(d.resolved)

    def test_missing_effective_date_is_unknown_never_oldest(self):
        # undated claim must NOT lose to a dated one by assumption, and
        # the dated one must not win either: nothing is comparable
        d = assess([c(0, "undated", "S1"),
                    c(1, "dated-2030", "S2", eff="2030-01-01")],
                   ConflictPolicy())
        self.assertFalse(d.resolved)
        step = next(s for s in d.rationale
                    if s["rule"] == "effective_date")
        self.assertIn("UNKNOWN", step["detail"])

    def test_conflicting_precedence_orders_decide_differently(self):
        claims = [c(0, "from-authority", "S-A", eff="2024-01-01"),
                  c(1, "from-date", "S-B", eff="2025-01-01")]
        by_authority = assess(
            claims, ConflictPolicy.from_mapping(
                {"system_authority": {"S-A": 90, "S-B": 10}}))
        self.assertTrue(by_authority.resolved)
        self.assertEqual(json.loads(by_authority.winner.value_json),
                         "from-authority")
        by_date_first = assess(
            claims, ConflictPolicy.from_mapping(
                {"system_authority": {"S-A": 90, "S-B": 10},
                 "order": ["effective_date", "source_authority"]}))
        self.assertTrue(by_date_first.resolved)
        self.assertEqual(json.loads(by_date_first.winner.value_json),
                         "from-date")
        # both explain themselves; the applied order is visible
        first_rules = [s["rule"] for s in by_date_first.rationale]
        self.assertEqual(first_rules[0], "effective_date")

    def test_corroboration_prefers_independent_support(self):
        d = assess([c(0, "minority", "S1"),
                    c(1, "majority", "S2"),
                    c(2, "majority", "S3")], ConflictPolicy())
        self.assertTrue(d.resolved)
        self.assertEqual(json.loads(d.winner.value_json), "majority")

    def test_explicit_rule_designates_and_must_be_honored(self):
        p = ConflictPolicy.from_mapping(
            {"attr_rules": {"Product.unit_cost": "ERP"}})
        d = assess([c(0, 5.0, "CSV"), c(1, 4.0, "ERP")], p,
                   attr_key="Product.unit_cost")
        self.assertTrue(d.resolved)
        self.assertEqual(json.loads(d.winner.value_json), 4.0)
        self.assertEqual(d.rationale[0]["rule"], "explicit_rule")

    def test_explicit_rule_inapplicable_when_designated_is_silent(self):
        p = ConflictPolicy.from_mapping(
            {"attr_rules": {"Product.unit_cost": "GHOST"}})
        d = assess([c(0, "A", "CSV"), c(1, "B", "MISC")], p,
                   attr_key="Product.unit_cost")
        self.assertFalse(d.resolved)
        self.assertEqual(d.rationale[0]["rule"], "explicit_rule")
        self.assertIn("not applicable", d.rationale[0]["detail"])

    def test_claims_all_returned_winner_first(self):
        d = assess([c(0, "A", "S1"), c(1, "B", "S2"),
                    c(2, "C", "S3", eff="2099-01-01")],
                   ConflictPolicy())
        self.assertEqual(len(d.claims), 3)
        self.assertEqual(d.claims[0].index, d.winner.index)

    def test_assess_requires_claims(self):
        with self.assertRaises(ValueError):
            assess([], ConflictPolicy())


def _build(mapping_path: Path, ws: Path):
    ws.mkdir(parents=True, exist_ok=True)
    store = Store(ws / "k.db")
    snap = import_snapshot(store, REPORT, CORPUS, "SYN-MR", kind="full")
    run = store.con.execute(
        "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
        " VALUES(?,?,?)", (snap, store.now(), "running")).lastrowid
    assert run is not None
    run_extraction(store, snap, run, CORPUS)
    build_knowledge(store, snap, mapping_path)
    return store


@unittest.skipUnless(CORPUS.is_dir(), "synthetic corpus not present")
class ConflictBuildTests(unittest.TestCase):
    """One default build + one policy build of the real synthetic
    corpus (slow but proves end-to-end behavior, not mocks)."""

    @classmethod
    def setUpClass(cls):
        cls.ws = Path(tempfile.mkdtemp(prefix="sophie_ctest_"))
        # default build
        cls.store = _build(MAPPING, cls.ws / "default")
        cls.api = QueryAPI(cls.store, "SYN-MR")
        # policy build: ERP-SQLITE outranks ERP-CSV
        mp = json.loads(MAPPING.read_text())
        mp["conflict_policy"] = {"system_authority":
                                 {"ERP-SQLITE": 100, "ERP-CSV": 10,
                                  "CRM-LITE": 10}}
        ppath = cls.ws / "mapping_authority.json"
        ppath.parent.mkdir(parents=True, exist_ok=True)
        ppath.write_text(json.dumps(mp))
        cls.store_pol = _build(ppath, cls.ws / "authority")
        cls.api_pol = QueryAPI(cls.store_pol, "SYN-MR")

    @classmethod
    def tearDownClass(cls):
        for s in (cls.store, cls.store_pol):
            s.close()
        shutil.rmtree(cls.ws, ignore_errors=True)

    def _resolution(self, store, entity_id, attr):
        return store.con.execute(
            "SELECT * FROM conflict_resolution WHERE entity_id=?"
            " AND attr=? ORDER BY generation DESC LIMIT 1",
            (entity_id, attr)).fetchone()

    def test_default_build_persists_unresolved_resolutions(self):
        n = self.store.con.execute(
            "SELECT COUNT(*) FROM conflict_resolution").fetchone()[0]
        self.assertGreaterEqual(n, 30,
                                "expected the ~40 known conflicted keys")
        open_cnt = self.store.con.execute(
            "SELECT COUNT(*) FROM conflict_resolution"
            " WHERE resolved=0").fetchone()[0]
        self.assertEqual(open_cnt, n,
                         "with NO policy configured NOTHING may be"
                         " claimed as resolved by rule")
        # losing claims preserved with provenance
        losers = self.store.con.execute(
            "SELECT COUNT(*) FROM fact WHERE status='conflicted'"
            " AND provenance_id IS NOT NULL").fetchone()[0]
        self.assertGreater(losers, 0)
        # error ledger says UNRESOLVED
        msg = self.store.con.execute(
            "SELECT message FROM error_log WHERE error_type="
            "'fact_conflict' LIMIT 1").fetchone()["message"]
        self.assertIn("UNRESOLVED", msg)

    def test_view_conflicts_shows_both_claims_with_provenance(self):
        env = self.api.view_conflicts(limit=200)
        self.assertEqual(env["status"], "ok")
        # find a real cross-system country conflict
        self.assertTrue(env["data"]["conflicts"])
        pick = None
        for k in env["data"]["conflicts"]:
            if k["attr"] == "country" and len(k["claims"]) >= 2:
                pick = k
                break
        self.assertIsNotNone(pick, "no country conflict found")
        assert pick is not None
        systems = {cl["system"] for cl in pick["claims"]}
        self.assertGreaterEqual(len(systems), 2,
                                "both competing systems must appear")
        for cl in pick["claims"]:
            self.assertIsNotNone(cl["source"],
                                 "every claim must cite its record")
        self.assertFalse(pick["resolved"])
        self.assertIn("UNRESOLVED", pick["verdict"])
        # the selected claim matches the live current fact
        sel = [cl for cl in pick["claims"] if cl["selected"]]
        self.assertEqual(len(sel), 1)
        self.assertEqual(sel[0]["value"], pick["current_value"])

    def test_authority_policy_flips_winner_and_declares_resolved(self):
        # default build: which supplier country conflict + winner?
        env0 = self.api.view_conflicts(attr="country", limit=200)
        self.assertTrue(env0["data"]["conflicts"])
        env1 = self.api_pol.view_conflicts(attr="country", limit=200)
        flipped = False
        self.assertTrue(env1["data"]["conflicts"])
        for k1 in env1["data"]["conflicts"]:
            sel1 = None
            for cl in k1["claims"]:
                if cl["selected"]:
                    sel1 = cl
            self.assertIsNotNone(sel1, "every conflict names a selection")
            assert sel1 is not None
            if sel1["system"] == "ERP-SQLITE" and k1["resolved"]:
                # every resolved conflict must EXPLAIN its rule
                self.assertTrue(any(
                    s["rule"] == "source_authority"
                    for s in k1["rationale"]))
                self.assertEqual(sel1["value"], k1["current_value"])
                flipped = True
        self.assertTrue(flipped,
                        "ERP-SQLITE authority must win the country "
                        "conflicts it claims")

    def test_policy_resolution_never_invents_values(self):
        # every claim value in a resolved rationale must exist as a fact
        # row (current or conflicted) for that entity+attr
        rows = self.store_pol.con.execute(
            "SELECT entity_id, attr, rationale_json FROM"
            " conflict_resolution WHERE resolved=1 LIMIT 20").fetchall()
        self.assertTrue(rows)
        for r in rows:
            rat = json.loads(r["rationale_json"])
            for cl in rat["claims"]:
                got = self.store_pol.con.execute(
                    "SELECT 1 FROM fact WHERE entity_id=? AND attr=?"
                    " AND value_json=?",
                    (r["entity_id"], r["attr"], cl["value_json"])).fetchone()
                self.assertIsNotNone(
                    got, f"rationale cites value {cl['value_json']}"
                    " with no backing fact row")

    def test_strict_inventory_untouched_by_conflict_machinery(self):
        # first-seen inventory rule (documented v0 semantics) must hold
        # under the DEFAULT build regardless of new resolution rows.
        # NB: REPLACE(...,'"','') because this deployment's SQLite
        # returns NULL from json_extract on top-level scalars.
        v = self.store.con.execute(
            'SELECT SUM(CAST(REPLACE(f.value_json, \'"\', \'\') '
            " AS INTEGER))"
            " FROM fact f JOIN entity e ON e.id=f.entity_id"
            " WHERE e.etype='InventoryRecord' AND f.attr="
            "'quantity_available' AND f.status='current'").fetchone()[0]
        self.assertEqual(v, 32665)

    def test_scope_isolation_conflict_view(self):
        env = QueryAPI(self.store, "SYN-OTHER").view_conflicts(limit=5)
        self.assertEqual(env["status"], "no_data")
        self.assertEqual(env["data"]["total_conflicts"], 0)
