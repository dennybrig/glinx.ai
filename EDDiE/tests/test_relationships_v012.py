"""EDD-019/021: relationship semantics and bounded discovery.

Fixtures drive entities.discover through directly-inserted hint entities
and inspection payloads so each semantic boundary is isolated:
  - structural similarity alone never claims shared identity or a join
  - candidate joins require identifier + compatible-column evidence
  - generic columns/values are suppressed
  - cardinality stays UNKNOWN without uniqueness evidence
  - budgets produce explicit completed_partial coverage statements
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from eddie.db import DataStore
from eddie.entities import discover, REL_DEFAULTS
from eddie.scanner import Scanner
from eddie.config import ScanOptions


class _Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="eddie-rel-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "src"
        self.db = DataStore(Path(self.tmp.name) / "rel.db")

    def corpus(self, names: list[str]) -> int:
        for n in names:
            (self.root / n).parent.mkdir(parents=True, exist_ok=True)
            (self.root / n).write_text(f"# {n}\n")
        sid, _ = Scanner(self.db, ScanOptions(),
                         progress=lambda m: None).scan(self.root)
        return sid

    def file_id(self, sid: int, rel: str) -> int:
        return self.db.conn.execute(
            "SELECT id FROM files WHERE scan_id=? AND rel_path=?",
            (sid, rel)).fetchone()["id"]

    def schema(self, sid: int, rel: str, cols: list[str],
               rows: int | None = None) -> None:
        fid = self.file_id(sid, rel)
        payload: dict = {"columns": [{"name": c} for c in cols]}
        if rows is not None:
            payload["rows_estimate"] = rows
        self.db.set_inspection(fid, "csv", "structure", payload)

    def hint(self, sid: int, rel: str, etype: str, value: str) -> None:
        fid = self.file_id(sid, rel)
        self.db.add_entities([(sid, etype, value, fid,
                               json.dumps({"column": "fixture"}))])

    def rels(self, sid: int) -> list[dict]:
        gen = self.db.current_gen(sid, "entities")
        return [dict(r) for r in self.db.conn.execute(
            "SELECT * FROM relationships WHERE scan_id=? AND gen=?",
            (sid, gen))]

    def kinds(self, sid: int) -> set[str]:
        return {r["basis"] for r in self.rels(sid)}


class TestSemantics(_Fixture):
    def test_structural_similarity_alone_is_only_structural(self):
        sid = self.corpus(["a.csv", "b.csv"])
        for f in ("a.csv", "b.csv"):
            self.schema(sid, f, ["sku", "descripcion", "precio_unitario"])
        st = discover(self.db, sid, progress=lambda m: None)
        self.assertEqual(self.kinds(sid), {"structural_similarity"})
        d = json.loads(self.rels(sid)[0]["detail_json"])
        self.assertEqual(d["kind"], "structural_similarity")
        self.assertNotIn("shared_values", json.dumps(d).lower().replace(
            "shared_column", ""))
        self.assertGreaterEqual(st["kinds"]["structural_similarity"], 1)

    def test_candidate_join_needs_identifier_AND_compatible_columns(self):
        sid = self.corpus(["orders.csv", "invoices.csv"])
        for f in ("orders.csv", "invoices.csv"):
            self.schema(sid, f, ["orden_no", "cliente", "total"])
        for f in ("orders.csv", "invoices.csv"):
            for v in ("ORD-1001", "ORD-1002", "ORD-1003"):
                self.hint(sid, f, "invoice_no", v)
        discover(self.db, sid, progress=lambda m: None)
        self.assertEqual(self.kinds(sid), {"candidate_join"})
        d = json.loads(self.rels(sid)[0]["detail_json"])
        self.assertEqual(d["kind"], "candidate_join")
        # EDD-021: no cardinality claim without uniqueness evidence
        self.assertTrue(d["cardinality"].startswith("unknown"))
        self.assertIn("VERIFY", d["confidence_basis"])

    def test_shared_identifier_without_columns_is_reference_not_join(self):
        sid = self.corpus(["nota1.txt", "nota2.md"])
        self.schema(sid, "nota1.txt", ["texto"])
        self.schema(sid, "nota2.md", ["body"])
        for f in ("nota1.txt", "nota2.md"):
            self.hint(sid, f, "email", "ana@example.invalid")
            self.hint(sid, f, "email", "luis@example.invalid")
        discover(self.db, sid, progress=lambda m: None)
        self.assertEqual(self.kinds(sid), {"shared_entity_reference"})
        d = json.loads(self.rels(sid)[0]["detail_json"])
        self.assertTrue(d["cardinality"].startswith("unknown"))

    def test_generic_values_suppressed(self):
        """A value shared by >generic_value_frac of files is non-
        discriminative and must not create relationships."""
        names = [f"f{i}.csv" for i in range(12)]
        sid = self.corpus(names)
        for n in names:
            self.schema(sid, n, ["id", "nombre", "fecha_alta"])
        for n in names:  # same "customer" in EVERY file -> generic
            self.hint(sid, n, "customer", "cliente-generico")
        discover(self.db, sid, progress=lambda m: None)
        # generic value suppressed AND generic columns suppressed:
        self.assertNotIn("shared_entity_reference", self.kinds(sid))
        self.assertNotIn("candidate_join", self.kinds(sid))

    def test_different_etype_same_value_do_not_collide(self):
        sid = self.corpus(["x.txt", "y.txt"])
        self.hint(sid, "x.txt", "email", "abc123")
        self.hint(sid, "y.txt", "invoice_no", "abc123")
        discover(self.db, sid, progress=lambda m: None)
        self.assertEqual(self.kinds(sid), set(),
                         "same string under different etypes is not "
                         "shared identity")

    def test_unrelated_datasets_identical_generic_columns(self):
        """EDD-021 negative fixture: datasets sharing ONLY ubiquitous
        column names must not be related."""
        names = [f"t{i}.csv" for i in range(10)]
        sid = self.corpus(names)
        for n in names:
            self.schema(sid, n, ["id", "name", "status", "created"])
        discover(self.db, sid, progress=lambda m: None)
        self.assertEqual(self.kinds(sid), set())

    def test_gone_file_never_relates(self):
        sid = self.corpus(["keep.csv", "drop.csv"])
        for f in ("keep.csv", "drop.csv"):
            self.schema(sid, f, ["orden_no", "x", "y"])
            self.hint(sid, f, "invoice_no", "Z-1")
            self.hint(sid, f, "invoice_no", "Z-2")
        discover(self.db, sid, progress=lambda m: None)
        self.assertEqual(len(self.rels(sid)), 1)
        (self.root / "drop.csv").unlink()
        Scanner(self.db, ScanOptions(),
                progress=lambda m: None).scan(self.root)
        discover(self.db, sid, progress=lambda m: None)
        self.assertEqual(self.rels(sid), [],
                         "relationship to a gone file must disappear")


class TestBoundedness(_Fixture):
    def _star(self, sid: int, n_files: int, shared: int) -> None:
        """n_files schema-equal files sharing `shared` identifier values
        -> n*(n-1)/2 candidate pairs."""
        for i in range(n_files):
            self.schema(sid, f"s{i}.csv", ["k1", "k2", "k3", "k4"])
        for v in range(shared):
            for i in range(n_files):
                self.hint(sid, f"s{i}.csv", "invoice_no", f"V-{v}")

    def test_relationship_budget_partial(self):
        n = 10
        sid = self.corpus([f"s{i}.csv" for i in range(n)])
        self._star(sid, n, shared=2)
        unlimited = n * (n - 1) // 2
        st = discover(self.db, sid, progress=lambda m: None,
                      limits={"max_relationships": 5,
                              "generic_value_frac": 1.0})
        rels = self.rels(sid)
        self.assertEqual(len(rels), 5)
        self.assertEqual(st["status"], "completed_partial")
        self.assertFalse(st["coverage"]["complete"])
        self.assertIn("max_relationships",
                      st["coverage"]["budget_exceeded"])
        self.assertIn("PARTIAL", st["coverage"]["note"].upper())
        self.assertGreater(unlimited, 5)

    def test_candidate_pair_budget_partial(self):
        n = 14
        sid = self.corpus([f"s{i}.csv" for i in range(n)])
        self._star(sid, n, shared=2)
        st = discover(self.db, sid, progress=lambda m: None,
                      limits={"max_candidate_pairs": 10,
                              "generic_value_frac": 1.0})
        self.assertEqual(st["status"], "completed_partial")
        self.assertTrue(any("candidate_pairs" in b
                            for b in st["coverage"]["budget_exceeded"]))

    def test_posting_list_limit_enforced(self):
        n = 6
        sid = self.corpus([f"s{i}.csv" for i in range(n)])
        self._star(sid, n, shared=1)
        st = discover(self.db, sid, progress=lambda m: None,
                      limits={"max_posting_list": 3,
                              "generic_value_frac": 1.0})
        # value appears in 6 files > posting limit -> suppressed
        self.assertEqual(st["kinds"]["shared_entity_reference"], 0)
        self.assertGreaterEqual(
            st["index_stats"]["generic_suppressed_values"], 1)

    def test_defaults_are_bounded(self):
        for key in ("max_candidate_pairs", "max_relationships",
                    "max_posting_list", "time_budget_s"):
            self.assertIn(key, REL_DEFAULTS)
            self.assertGreater(REL_DEFAULTS[key], 0)

    def test_repeated_discovery_idempotent_counts(self):
        sid = self.corpus(["a.csv", "b.csv", "c.csv"])
        for f in ("a.csv", "b.csv", "c.csv"):
            self.schema(sid, f, ["orden_no", "p1", "p2"])
            self.hint(sid, f, "invoice_no", "Q-1")
            self.hint(sid, f, "invoice_no", "Q-2")
        discover(self.db, sid, progress=lambda m: None)
        first = len(self.rels(sid))
        discover(self.db, sid, progress=lambda m: None)
        self.assertEqual(len(self.rels(sid)), first)
        # old generation fully replaced, no cross-generation duplicates
        total = self.db.conn.execute(
            "SELECT COUNT(*) FROM relationships WHERE scan_id=?",
            (sid,)).fetchone()[0]
        self.assertEqual(total, first)


if __name__ == "__main__":
    unittest.main()
