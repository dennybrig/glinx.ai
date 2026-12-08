"""CD4-003: enterprise source registry — validation, versioning,
audit, accountability, enterprise isolation, persistence."""
from __future__ import annotations

import os
import tempfile
import unittest

from sophie.query.api import QueryAPI
from sophie.storage.db import Store

SRC = {"source_type": "csv_dataset", "business_function": "sales",
       "data_owner": "sales-ops", "responsible_department": "Comercial",
       "refresh_frequency": "weekly", "authority": 80,
       "coverage_from": "2025-01-01", "coverage_to": "2025-06-30"}


class RegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="cd4003_")
        cls.db = os.path.join(cls.tmp, "fabric.db")
        s = Store(cls.db)
        # enterprise rows normally exist from a build; register() is
        # enterprise-scoped (FK enforced), so seed the tenants under test
        s.con.execute("INSERT INTO enterprise(id,name) VALUES"
                      " ('SYN-MR','test'),('SYN-OTHER','test')")
        s.con.commit()
        s.con.close()

    def api(self, ent="SYN-MR"):
        store = Store(self.db)
        self._stores.append(store)
        return QueryAPI(store, ent)

    def setUp(self):
        self._stores = []

    def tearDown(self):
        for s in self._stores:
            s.con.close()

    def test_register_roundtrip_defaults(self):
        a = self.api()
        r = a.source_register("erp-sales-csv", "ERP Sales Orders Export",
                              registered_by="human:analyst", **SRC)
        self.assertEqual(r["status"], "ok")
        g = a.source_get("erp-sales-csv")["data"]["source"]
        self.assertEqual(g["source_type"], "csv_dataset")
        self.assertEqual(g["authority"], 80)
        self.assertEqual(g["status"], "registered")
        self.assertEqual(g["availability"], "unknown")
        self.assertEqual(g["version"], 1)
        self.assertEqual(g["access_scope"], "local_synthetic")
        self.assertEqual(g["limitations"], [])

    def test_unknown_type_rejected(self):
        r = self.api().source_register("bad-type", "X", "magic_oracle",
                                       registered_by="human:a")
        self.assertEqual(r["status"], "error")
        self.assertIn("source_type", r["data"]["refusal"])

    def test_anonymous_registration_refused(self):
        r = self.api().source_register("anon", "X", "csv_dataset",
                                       registered_by="   ")
        self.assertEqual(r["status"], "error")
        self.assertIn("anonymous", r["data"]["refusal"])

    def test_bad_authority_and_key_rejected(self):
        r = self.api().source_register("ok-key", "X", "csv_dataset",
                                       registered_by="human:a", authority=140)
        self.assertEqual(r["status"], "error")
        r = self.api().source_register("BAD KEY!!", "X", "csv_dataset",
                                       registered_by="human:a")
        self.assertEqual(r["status"], "error")
        self.assertIn("source_key", r["data"]["refusal"])

    def test_duplicate_rejected_then_update_versions_and_audits(self):
        a = self.api()
        a.source_register("dup-src", "V1", "csv_dataset",
                          registered_by="human:owner")
        r = a.source_register("dup-src", "again", "csv_dataset",
                              registered_by="human:owner")
        self.assertEqual(r["status"], "error")
        u = a.source_update("dup-src", "human:owner", name="V2",
                            authority=65)
        self.assertEqual(u["status"], "ok")
        self.assertEqual(u["data"]["version"], 2)
        g = a.source_get("dup-src")["data"]["source"]
        self.assertEqual((g["name"], g["authority"]), ("V2", 65))
        rows = a.store.con.execute(
            "SELECT action,actor FROM source_registry_audit WHERE"
            " enterprise_id=? AND source_key=? ORDER BY id",
            ("SYN-MR", "dup-src")).fetchall()
        self.assertEqual([tuple(x) for x in rows],
                         [("registered", "human:owner"),
                          ("updated", "human:owner")])

    def test_update_anonymous_and_unknown_field_rejected(self):
        a = self.api()
        a.source_register("guard-src", "X", "csv_dataset",
                          registered_by="human:owner")
        r = a.source_update("guard-src", "", name="hijack")
        self.assertEqual(r["status"], "error")
        r = a.source_update("guard-src", "human:a", authority="high")
        self.assertEqual(r["status"], "error")
        # identity is structurally immutable: source_key cannot even be
        # passed as a change through the op signature
        with self.assertRaises(TypeError):
            a.source_update("guard-src", "human:a", source_key="evil")
        r = a.source_update("not-there", "human:a", name="x")
        self.assertEqual(r["status"], "error")

    def test_observations_update_timestamps_availability(self):
        a = self.api()
        a.source_register("obs-src", "X", "erp_export",
                          registered_by="human:owner")
        r = a.source_observation("obs-src", "discovery", "system:eddie",
                                 availability="available",
                                 detail={"files": 4})
        self.assertEqual(r["status"], "ok")
        g = a.source_get("obs-src")["data"]["source"]
        self.assertIsNotNone(g["last_observed_at"])
        self.assertEqual(g["availability"], "available")
        self.assertIsNone(g["last_sync_at"])
        r = a.source_observation("obs-src", "sync", "system:sophie-sync")
        self.assertIsNotNone(
            a.source_get("obs-src")["data"]["source"]["last_sync_at"])
        r = a.source_observation("ghost", "sync", "system:x")
        self.assertEqual(r["status"], "error")   # registration required
        r = a.source_observation("obs-src", "teleport", "system:x")
        self.assertEqual(r["status"], "error")

    def test_list_filters_scoped_to_enterprise(self):
        a, b = self.api("SYN-MR"), self.api("SYN-OTHER")
        a.source_register("list-mr", "MR source", "csv_dataset",
                          registered_by="human:a")
        b.source_register("list-other", "Other source", "csv_dataset",
                          registered_by="human:b")
        ka = {s["source_key"] for s in
              a.source_list()["data"]["sources"]}
        kb = {s["source_key"] for s in
              b.source_list()["data"]["sources"]}
        self.assertIn("list-mr", ka)
        self.assertNotIn("list-mr", kb)
        self.assertIn("list-other", kb)
        # unknown status filter -> no rows, not an error leak
        self.assertEqual(
            a.source_list(status="exploded")["data"]["count"], 0)

    def test_status_lifecycle_and_persistence(self):
        a = self.api()
        a.source_register("life-src", "X", "sqlite_database",
                          registered_by="human:owner")
        r = a.source_update("life-src", "human:owner", status="suspended")
        self.assertEqual(r["status"], "ok")
        r = a.source_update("life-src", "human:owner", status="zombie")
        self.assertEqual(r["status"], "error")
        # reopen the DB: registration persists; version keeps counting
        a2 = self.api()
        g = a2.source_get("life-src")["data"]["source"]
        self.assertEqual(g["status"], "suspended")
        self.assertEqual(g["version"], 2)
        rows = a2.store.con.execute(
            "SELECT action FROM source_registry_audit WHERE source_key=?"
            " ORDER BY id", ("life-src",)).fetchall()
        self.assertEqual([x["action"] for x in rows],
                         ["registered", "status_changed"])

    def test_registry_stores_no_credential_shaped_values(self):
        # registry accepts them as DATA only in free-text labels; verify
        # the module never invents extra columns for secrets: schema has
        # exactly the declared governance fields.
        cols = {r["name"] for r in self.api().store.con.execute(
            "PRAGMA table_info(source_registration)")}
        self.assertFalse({c.lower() for c in cols} & {
            "password", "token", "api_key", "credential", "secret",
            "connection_string", "path"})

    def test_v4_to_v5_migration_in_place(self):
        """A real v4 database (pre-registry) upgrades on open without
        touching existing data."""
        import sqlite3
        from sophie.storage.db import SCHEMA_V1, SCHEMA_V2, SCHEMA_V3, SCHEMA_V4
        v4 = os.path.join(self.tmp, "v4.db")
        con = sqlite3.connect(v4)
        con.executescript(SCHEMA_V1 + SCHEMA_V2 + SCHEMA_V3 + SCHEMA_V4)
        con.execute("PRAGMA user_version=4")
        con.execute("INSERT INTO enterprise(id,name) VALUES('SYN-MR','old')")
        con.execute("INSERT INTO meta(key,value) VALUES('keep','me')")
        con.commit()
        con.close()
        st = Store(v4)                       # opens -> migrates
        from sophie.storage.db import SCHEMA_VERSION
        v = st.con.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(v, SCHEMA_VERSION)  # chained 4->5->6
        self.assertEqual(st.get_meta("keep"), "me")   # data untouched
        st.con.execute("INSERT INTO source_registration(enterprise_id,"
                       "source_key,name,source_type,registered_by,"
                       "registered_at) VALUES('SYN-MR','x','x',"
                       "'csv_dataset','human:a','2026-01-01')")  # new table works
        st.con.execute("INSERT INTO sync_file_state(enterprise_id,"
                       "source_key,rel_path,sha256,status,updated_at)"
                       " VALUES('SYN-MR','x','a.csv','f','present',"
                       "'2026-01-01')")      # v6 table works too
        st.con.close()


if __name__ == "__main__":
    unittest.main()
