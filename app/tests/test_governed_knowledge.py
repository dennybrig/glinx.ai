"""Developer regression tests through the same publication and scoped operations as Ask."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app/scripts"))
from publish_exports import publish_manifest
from sophie.query.api import QueryAPI
from sophie.query.governed import InvalidAction, ScopeChanged
from sophie.security import auth
from sophie.storage.db import Store


class GovernedDataTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.db = self.base / "fabric.db"
        self.files = self.base / "sierra"
        shutil.copytree(ROOT / "SOPHiE/synthetic/registers/sierra", self.files)
        self.manifest = self.files / "manifest.json"
        self.publish()
        publish_manifest(
            self.db, ROOT / "SOPHiE/synthetic/registers/harbor/manifest.json"
        )
        self.st = Store(self.db)
        self.addCleanup(self.st.close)
        self.tenant = "SYN-SIERRA"
        self.spaces = {}
        for user, role in [
            ("analyst", "business_analyst"),
            ("viewer", "read_only_viewer"),
        ]:
            auth.create_user(
                self.st, user, "fixture-pass-78", grant=[(self.tenant, role)]
            )
            token = auth.authenticate(self.st, user, "fixture-pass-78")["token"]
            self.spaces[user] = QueryAPI(self.st, self.tenant).governed(
                lambda t=token: auth.verify_session(self.st, t, touch=False)
            )

    def publish(self):
        return publish_manifest(self.db, self.manifest)

    def query(self, user="analyst", **action):
        with self.spaces[user].view() as view:
            return view.execute(dict(op="query", dataset="orders", **action))

    def test_temporal_grain_and_permissions(self):
        rank = dict(field="entered_at", direction="desc")
        full = self.query(rank=rank, limit=1)
        self.assertEqual(full["rows"][0]["order_id"], "P-623")
        self.assertEqual(full["omitted_nulls"], 1)
        visible = self.query("viewer", rank=rank, limit=1)
        self.assertEqual([r["order_id"] for r in visible["rows"]], ["P-338", "P-406"])
        dated = self.query(rank=dict(field="order_date", direction="desc"), limit=1)
        self.assertEqual([r["order_id"] for r in dated["rows"]], ["P-338", "P-406"])
        for user, n in [("analyst", 6), ("viewer", 5)]:
            self.assertEqual(
                self.query(user, aggregate={"fn": "count"})["rows"][0]["value"], n
            )
        total = self.query(
            filters=[{"field": "status", "op": "eq", "value": "open"}],
            aggregate={"fn": "sum", "field": "net"},
        )
        self.assertEqual((total["rows"][0]["value"], total["unit"]), ("38.89", "USD"))
        with self.spaces["analyst"].view() as view:
            related = view.execute(
                {"op": "related", "dataset": "reports", "ref": full["rows"][0]["_ref"]}
            )
            note = related["rows"][0]
            self.assertIn("sellos", note["passage"])
            self.assertEqual(view.record(note["_ref"])["locator"], "loma.md#passage=1")
        with self.spaces["viewer"].view() as view:
            self.assertNotIn("reports", view.datasets)
            self.assertEqual(view.datasets["orders"]["links"], [])
            self.assertIsNone(view.record(note["_ref"]))
            self.assertIsNone(view.record(full["rows"][0]["_ref"]))

    def test_group_field_named_value_preserves_count_and_label(self):
        spec = json.loads(self.manifest.read_text())
        mapping = spec["bindings"]["register"]
        mapping["version"] = "2.0"
        mapping["fields"]["value"] = mapping["fields"].pop("status")
        self.manifest.write_text(json.dumps(spec))
        self.publish()
        result = self.query(aggregate={"fn": "count", "group_by": "value"})
        self.assertEqual(result["group_column"], "group_value")
        self.assertEqual(sum(r["value"] for r in result["rows"]), 6)
        self.assertIn("open", [r["group_value"] for r in result["rows"]])

    def test_publication_retry_revoke_and_remove(self):
        ref = self.query()["rows"][0]["_ref"]

        def count():
            return self.st.con.execute(
                "SELECT COUNT(*) FROM governed_record"
            ).fetchone()[0]

        before = count()
        self.publish()
        self.assertEqual(before, count())
        path = self.files / "register/folios.csv"
        path.rename(path.with_name("renamed.csv"))
        self.assertEqual(self.publish()[0]["queryable_records"], 5)
        with self.spaces["analyst"].view() as view:
            old_scope = view.scope
        spec = json.loads(self.manifest.read_text())
        spec["sources"][-1]["roles"] = []
        self.manifest.write_text(json.dumps(spec))
        self.publish()
        with self.assertRaises(ScopeChanged), self.spaces["analyst"].view(old_scope):
            self.fail("stale access scope")
        path = path.with_name("renamed.csv")
        path.write_text(path.read_text().replace("folio,", "unapproved,"))
        report = self.publish()[0]
        self.assertEqual(
            (report["state"], report["parsed_records"], report["queryable_records"]),
            ("mapping_required", 5, 0),
        )
        with self.spaces["viewer"].view() as view:
            self.assertNotIn("orders", view.datasets)
            self.assertIsNone(view.record(ref))

    def test_changes_conflicts_and_nulls(self):
        path = self.files / "supplement/journal.csv"
        path.write_text(path.read_text().replace("16.75", "26.75"))
        self.publish()
        args = dict(
            filters=[dict(field="status", op="eq", value="closed")],
            aggregate=dict(fn="sum", field="net"),
        )
        self.assertEqual(self.query(**args)["rows"][0]["value"], "41.95")
        path.write_text(path.read_text().replace("10.05", "12.87"))
        self.publish()
        with self.assertRaisesRegex(InvalidAction, "disagree"):
            self.query(**args)
        self.assertEqual(self.query("viewer", **args)["rows"][0]["value"], "15.20")
        path.unlink()
        self.assertEqual(self.publish()[1]["queryable_records"], 0)
        self.assertEqual(self.query(**args)["rows"][0]["value"], "15.20")
