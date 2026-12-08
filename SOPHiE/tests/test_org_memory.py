"""CD4-010 governed organizational memory + CD4-011 observability."""
import os
import shutil
import tempfile
import unittest

from sophie.memory.org import (KINDS, MemoryError, approve, audit_log,
                               get, list_memory, propose, reject)
from sophie.ops import emit, events, status
from sophie.query.api import QueryAPI
from sophie.storage.db import Store

ENT = "SYN-MR"


class OrgMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sophie-mem-")
        self.store = Store(os.path.join(self.tmp, "f.db"))
        self.store.con.execute("INSERT INTO enterprise(id,name)"
                               " VALUES(?,?)", (ENT, "MR"))
        self.store.con.execute("INSERT INTO enterprise(id,name)"
                               " VALUES('SYN-OTH','Other')")
        self.store.con.commit()
        self.api = QueryAPI(self.store, ENT)

    def tearDown(self):
        self.store.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _proposal(self, key="revenue", **kw):
        return propose(self.store, ENT,
                       kind=kw.get("kind", "business_definition"),
                       key=key,
                       title=kw.get("title", "Revenue definition"),
                       body=kw.get("body",
                                   {"rule": "sum of order totals"}),
                       evidence=kw.get("evidence",
                                       [{"kind": "document", "id": 7}]),
                       supersedes_id=kw.get("supersedes_id"),
                       proposed_by=kw.get("proposed_by",
                                          "human:controller"))

    def test_01_proposal_is_not_truth(self):
        r = self._proposal()
        self.assertEqual(r["status"], "proposed")
        live = list_memory(self.store, ENT)
        self.assertEqual(live["count"], 0)   # NOT authoritative yet
        self.assertEqual(len(live["pending_or_rejected"]), 1)

    def test_02_approval_makes_it_authoritative(self):
        r = self._proposal()
        approve(self.store, ENT, r["memory_id"],
                approved_by="human:ceo")
        live = list_memory(self.store, ENT)
        self.assertEqual(live["count"], 1)
        self.assertEqual(live["entries"][0]["body"],
                         {"rule": "sum of order totals"})
        self.assertEqual(live["entries"][0]["approved_by"],
                         "human:ceo")

    def test_03_non_human_principals_refused(self):
        for bad in ("model:llm", "eva", "", "human:", "human:a b"):
            with self.assertRaises(MemoryError,
                                   msg=f"accepted {bad!r}"):
                propose(self.store, ENT, kind="methodology",
                        key="k", title="t", body={"x": 1},
                        proposed_by=bad)
        p = self._proposal()
        with self.assertRaises(MemoryError):
            approve(self.store, ENT, p["memory_id"],
                    approved_by="model:llm")

    def test_04_supersession_versions_and_preserves_history(self):
        p1 = self._proposal()
        approve(self.store, ENT, p1["memory_id"],
                approved_by="human:ceo")
        p2 = self._proposal(body={"rule": "net of returns"},
                            supersedes_id=p1["memory_id"])
        self.assertEqual(p2["version"], 2)
        approve(self.store, ENT, p2["memory_id"],
                approved_by="human:ceo")
        live = list_memory(self.store, ENT)
        self.assertEqual(live["count"], 1)   # latest approved only
        self.assertEqual(live["entries"][0]["version"], 2)
        old = get(self.store, ENT, p1["memory_id"])
        self.assertEqual(old["status"], "superseded")   # preserved

    def test_05_rejection_recorded_not_dropped(self):
        p = self._proposal()
        reject(self.store, ENT, p["memory_id"],
               rejected_by="human:legal", reason="outdated metric")
        e = get(self.store, ENT, p["memory_id"])
        self.assertEqual(e["status"], "rejected")
        with self.assertRaises(MemoryError):
            approve(self.store, ENT, p["memory_id"],
                    approved_by="human:ceo")

    def test_06_audit_trail(self):
        p = self._proposal()
        approve(self.store, ENT, p["memory_id"],
                approved_by="human:ceo")
        log = audit_log(self.store, ENT)
        acts = [e["action"] for e in log["events"]]
        self.assertIn("propose", acts)
        self.assertIn("approve", acts)

    def test_07_kind_and_key_validation(self):
        with self.assertRaises(MemoryError):
            self._proposal(kind="gossip")
        with self.assertRaises(MemoryError):
            self._proposal(key="Bad KEY")
        with self.assertRaises(MemoryError):
            self._proposal(body={})

    def test_08_cross_enterprise_isolation(self):
        p = self._proposal()
        approve(self.store, ENT, p["memory_id"], approved_by="human:x")
        # other enterprise sees nothing, and cannot fetch by id
        self.assertEqual(list_memory(self.store,
                                     "SYN-OTH")["count"], 0)
        with self.assertRaises(MemoryError):
            get(self.store, "SYN-OTH", p["memory_id"])

    def test_09_api_surface_and_governance(self):
        r = self.api.memory_propose(
            kind="documented_limitation", key="no-live-access",
            title="No live ERP access", body=json_dumps(
                {"state": "synthetic fixtures only"}),
            proposed_by="human:admin")
        self.assertEqual(r["status"], "ok")
        mid = r["data"]["memory_id"]
        self.assertEqual(
            self.api.memory_list()["data"]["count"], 0)
        r2 = self.api.memory_approve(mid, approved_by="human:admin")
        self.assertEqual(r2["data"]["status"], "approved")
        r3 = self.api.memory_list()
        self.assertEqual(r3["data"]["count"], 1)
        # anonymous approve refused
        r4 = self.api.memory_approve(mid, approved_by="")
        self.assertEqual(r4["status"], "error")
        # memory kinds are the closed governance set
        self.assertIn("conflict_decision", KINDS)


class ObservabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sophie-obs-")
        self.store = Store(os.path.join(self.tmp, "f.db"))
        self.store.con.execute("INSERT INTO enterprise(id,name)"
                               " VALUES(?,?)", (ENT, "MR"))
        self.store.con.commit()
        self.api = QueryAPI(self.store, ENT)

    def tearDown(self):
        self.store.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_10_events_written_and_read(self):
        emit(self.store, "sophie", "sync_applied",
             enterprise_id=ENT, detail={"delivery_id": "D1",
                                        "generation": 1})
        emit(self.store, "sophie", "anomaly_scanned",
             enterprise_id=ENT, detail={"total": 3})
        r = events(self.store, ENT)
        self.assertEqual(r["count"], 2)
        kinds = {e["kind"] for e in r["events"]}
        self.assertEqual(kinds, {"sync_applied", "anomaly_scanned"})
        r2 = events(self.store, ENT, kind="sync_applied")
        self.assertEqual(r2["count"], 1)

    def test_11_event_write_never_breaks_operation(self):
        # close the DB to force a write failure; emit must swallow it
        self.store.con.close()
        emit(self.store, "sophie", "sync_failed", enterprise_id=ENT)
        self.store = Store(os.path.join(self.tmp, "f.db"))

    def test_12_status_contract(self):
        emit(self.store, "sophie", "sync_applied", enterprise_id=ENT,
             detail={})
        env = self.api.ops_status()
        self.assertEqual(env["status"], "ok")
        d = env["data"]
        for k in ("enterprise", "schema_version", "counts",
                  "sources", "limitations",
                  "committed_generations",
                  "data_quality_by_severity", "last_delivery",
                  "workflow_recent_runs"):
            self.assertIn(k, d)
        self.assertEqual(d["enterprise"], ENT)
        self.assertIsInstance(d["counts"]["entities"], int)
        self.assertTrue(any("authentication" in x or "static" in x
                            for x in d["limitations"]))
        # no secrets-shaped keys anywhere in the status payload
        blob = str(d).lower()
        for bad in ("password", "credential", "token"):
            self.assertNotIn(bad, blob)

    def test_13_ops_events_api(self):
        emit(self.store, "sophie", "workflow_ran", enterprise_id=ENT,
             detail={"workflow_id": "w"})
        r = self.api.ops_events()
        self.assertEqual(r["status"], "ok")
        self.assertGreaterEqual(r["data"]["count"], 1)

    def test_14_v10_to_v11_migration(self):
        import sqlite3
        from sophie.storage.db import (SCHEMA_V1, SCHEMA_V2,
                                       SCHEMA_V3, SCHEMA_V4,
                                       SCHEMA_V5, SCHEMA_V6,
                                       SCHEMA_V7, SCHEMA_V8,
                                       SCHEMA_V9, SCHEMA_V10)
        db = os.path.join(self.tmp, "v10.db")
        con = sqlite3.connect(db)
        con.executescript(SCHEMA_V1 + SCHEMA_V2 + SCHEMA_V3
                          + SCHEMA_V4 + SCHEMA_V5 + SCHEMA_V6
                          + SCHEMA_V7 + SCHEMA_V8 + SCHEMA_V9
                          + SCHEMA_V10)
        con.execute("PRAGMA user_version=10")
        con.execute("INSERT INTO meta(key,value) VALUES('keep','me')")
        con.commit()
        con.close()
        st = Store(db)
        self.assertEqual(st.get_meta("keep"), "me")
        tables = {r[0] for r in st.con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"org_memory", "org_memory_audit",
                         "op_event"} <= tables)
        st.con.close()


def json_dumps(x):
    import json
    return json.dumps(x)


if __name__ == "__main__":
    unittest.main()
