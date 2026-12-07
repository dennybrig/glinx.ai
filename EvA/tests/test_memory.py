"""CD3-002 persistent conversational memory: salience, ambiguity,
restoration, staleness, budgets, invalidation, and scope isolation.
"""
import argparse
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eva.conversation.store import (MAX_RENDERED_CHARS,
                                    MAX_WORKING_ITEMS, SessionStore)
from eva.interpretation.rules import interpret

SOPHIE = Path(__file__).resolve().parents[2] / "SOPHiE"
CORPUS = SOPHIE / "synthetic" / "corpus"
REPORT = SOPHIE / "synthetic" / "eddie_discovery" \
    / "eddie_report_corpus.json"
MAPPING = SOPHIE / "synthetic" / "mappings" / "mr_mappings.json"

E, U = "SYN-MR", "tester"


class StoreMemoryTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(
            dir=os.path.expanduser("~/.hermes/cache/scratch"))
        self.path = Path(self.dir.name) / "s.db"
        self.st = SessionStore(self.path)

    def tearDown(self):
        self.st.close()
        self.dir.cleanup()

    def _sid(self):
        return self.st.create(E, U)

    def _turn(self, sid, text="q"):
        self.st.append_turn(sid, E, U, "user", text,
                            intent="x", answer_status="answered")
        self.st.append_turn(sid, E, U, "assistant", "a",
                            intent="x", answer_status="answered")

    # -- salience --------------------------------------------------------
    def test_mentions_raise_salience(self):
        sid = self._sid()
        for _ in range(3):
            self._turn(sid)
            self.st.ingest(sid, E, U, intent="list_products_for_customer",
                           args={"customer_id": "SYN-CLI-1000"})
        self._turn(sid)
        self.st.ingest(sid, E, U, intent="list_products_for_customer",
                       args={"customer_id": "SYN-CLI-1009"})
        ws = self.st.working_set(sid)
        self.assertEqual(ws["entities"][0]["key"], "SYN-CLI-1000")
        # 3 mentions vs 1 recent: decisive, NOT ambiguous
        self.assertNotIn("entity:customer", ws["ambiguous"])

    def test_tied_candidates_are_ambiguous_not_guessed(self):
        sid = self._sid()
        self._turn(sid)
        self.st.ingest(sid, E, U, intent="count_orders_for_customer",
                       args={"customer_id": "SYN-CLI-1000"})
        self._turn(sid)
        self.st.ingest(sid, E, U, intent="count_orders_for_customer",
                       args={"customer_id": "SYN-CLI-1002"})
        ws = self.st.working_set(sid)
        self.assertIn("entity:customer", ws["ambiguous"])
        self.assertEqual(sorted(ws["ambiguous"]["entity:customer"]),
                         ["SYN-CLI-1000", "SYN-CLI-1002"])
        # interpretation must clarify, never pick one
        interp = interpret("What is their total value?",
                           {"referenced": {"customer_id": "SYN-CLI-1002"},
                            "ambiguous": ws["ambiguous"]})
        self.assertTrue(interp.clarify)
        self.assertIn("More than one customer", interp.clarify)

    def test_objective_filters_metrics_recorded(self):
        sid = self._sid()
        self._turn(sid)
        self.st.ingest(sid, E, U, intent="order_total",
                       args={"sales_order_no": "SYN-SO-30250011",
                             "date_from": "2025-01-01",
                             "metric": "sales_order_value"})
        ws = self.st.working_set(sid)
        self.assertEqual(ws["objective"], "order_total")
        self.assertIn("date_from=2025-01-01", ws["filters"])
        self.assertIn("sales_order_value", ws["metrics"])

    # -- budget ------------------------------------------------------------
    def test_working_set_and_render_are_budgeted(self):
        sid = self._sid()
        self._turn(sid)
        for i in range(30):
            self.st.ingest(sid, E, U,
                           args={"customer_id": f"SYN-CLI-{4000+i}"})
        ws = self.st.working_set(sid)
        ctx = self.st.context(sid, E, U)
        assert ctx is not None
        self.assertLessEqual(len(ws["entities"]), MAX_WORKING_ITEMS)
        self.assertLessEqual(len(ctx["rendered"]), MAX_RENDERED_CHARS)
        self.assertIn("NON-AUTHORITATIVE", ctx["rendered"])

    # -- restoration / invalidation -----------------------------------------
    def test_restoration_across_store_instances(self):
        sid = self._sid()
        self._turn(sid)
        self.st.ingest(sid, E, U, intent="entity_profile",
                       args={"customer_id": "SYN-CLI-1000"},
                       generation=7)
        self.st.close()
        st2 = SessionStore(self.path)
        self.addCleanup(st2.close)
        ctx = st2.context(sid, E, U)
        assert ctx is not None
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx["working_set"]["entities"][0]["key"],
                         "SYN-CLI-1000")
        self.assertEqual(ctx["generation"], 7)

    def test_forget_invalidates_everything(self):
        sid = self._sid()
        self._turn(sid)
        self.st.ingest(sid, E, U, args={"customer_id": "SYN-CLI-1000"})
        self.assertTrue(self.st.forget(sid, E, U))
        self.assertIsNone(self.st.context(sid, E, U))
        self.assertFalse(self.st.owned(sid, E, U))
        # forget of a foreign session is refused, not executed
        sid2 = self._sid()
        self.assertFalse(self.st.forget(sid2, E, "someone-else"))
        self.assertTrue(self.st.owned(sid2, E, U))

    def test_generation_staleness_flag(self):
        sid = self._sid()
        self._turn(sid)
        r1 = self.st.ingest(sid, E, U, args={"customer_id": "X"},
                            generation=1)
        self.assertFalse(r1["fabric_changed"])
        r2 = self.st.ingest(sid, E, U, args={"customer_id": "X"},
                            generation=2)
        self.assertTrue(r2["fabric_changed"])

    # -- scope isolation -----------------------------------------------------
    def test_cross_user_and_enterprise_isolation(self):
        sid = self._sid()
        self._turn(sid)
        self.st.ingest(sid, E, U, args={"customer_id": "SYN-CLI-1000"})
        self.assertIsNone(self.st.context(sid, E, "other-user"))
        self.assertIsNone(self.st.context(sid, "SYN-OTHER", U))
        with self.assertRaises(PermissionError):
            self.st.ingest(sid, "SYN-OTHER", U,
                           args={"customer_id": "STOLEN"})
        with self.assertRaises(PermissionError):
            self.st.append_turn(sid, "other", U, "user", "x")
        self.assertEqual(self.st.transcript(sid, E, "other-user"), [])

    def test_memory_scrubs_secrets(self):
        sid = self._sid()
        self.st.append_turn(sid, E, U, "user",
                            "my password=hunter2 and orders")
        tr = self.st.transcript(sid, E, U)
        self.assertNotIn("hunter2", tr[0]["text"])

    # -- v1 migration ---------------------------------------------------------
    def test_v1_schema_file_upgrades_additively(self):
        p = Path(self.dir.name) / "v1.db"
        con = sqlite3.connect(p)
        con.executescript(
            "CREATE TABLE sessions(id TEXT PRIMARY KEY, enterprise TEXT,"
            " user TEXT, created_at TEXT, updated_at TEXT, summary TEXT);"
            "CREATE TABLE turns(session_id TEXT, seq INTEGER, role TEXT,"
            " text_scrubbed TEXT, intent TEXT, answer_status TEXT,"
            " referenced_json TEXT, created_at TEXT,"
            " PRIMARY KEY(session_id, seq));")
        con.execute("INSERT INTO sessions VALUES('old','SYN-MR','u',"
                    "'t','t',NULL)")
        con.commit()
        con.close()
        st = SessionStore(p)
        self.addCleanup(st.close)
        ctx = st.context("old", "SYN-MR", "u")
        assert ctx is not None
        self.assertIsNotNone(ctx)
        self.assertIn("working_set", ctx)
        st.ingest("old", "SYN-MR", "u",
                  args={"customer_id": "SYN-CLI-1000"})
        self.assertEqual(st.working_set("old")["entities"][0]["key"],
                         "SYN-CLI-1000")


class _Fabric(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(
            dir=os.path.expanduser("~/.hermes/cache/scratch"))
        cls.dir = Path(cls.tmp.name)
        cls.db = cls.dir / "fabric.db"
        r = subprocess.run(
            ["bin/sophie", "build", "--report", str(REPORT),
             "--corpus", str(CORPUS), "--mapping", str(MAPPING),
             "--db", str(cls.db), "--enterprise", "SYN-MR", "--quiet"],
            cwd=SOPHIE, capture_output=True, text=True, timeout=600)
        if r.returncode not in (0, 4):
            raise RuntimeError(f"fabric build failed rc={r.returncode}")
        os.environ["EVA_SOPHIE_DB"] = str(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()


def _orch(store_db, user=None):
    from eva import cli
    return cli._orchestrator(argparse.Namespace(
        sophie_root=None, db=None, session_db=str(store_db),
        provider="deterministic", model=None, enterprise=None,
        user=user, json=True, max_turns=200))


class ConversationMemoryLiveTests(_Fabric):
    """End-to-end: memory routes follow-ups, but every fact still comes
    from the fabric through the tool contract."""

    def test_followup_uses_memory_and_fresh_evidence(self):
        o = _orch(self.dir / "m1.db")
        a1 = o.ask("How many orders has customer SYN-CLI-1005 placed?",
                   new_session=True)
        self.assertEqual(a1["answer_status"], "answered")
        a2 = o.ask("And what is their total order value?",
                   session_id=a1["session_id"])
        self.assertEqual(a2["answer_status"], "answered")
        # facts are NOT from memory: fresh verified evidence every turn
        # (kind='source' refs are structural envelopes; the record-level
        # evidence_id refs carry the verification)
        ev = [e for e in a2["evidence_refs"]
              if e.get("kind") == "evidence_id"]
        self.assertTrue(ev)
        self.assertTrue(all(e.get("verified") for e in ev))
        self.assertGreater(a2["audit"]["tool_calls"], 0)
        # the working set recorded the customer
        st = SessionStore(self.dir / "m1.db")
        self.addCleanup(st.close)
        ws = st.working_set(a1["session_id"])
        assert ws is not None
        self.assertIn("SYN-CLI-1005",
                      [e["key"] for e in ws["entities"]])

    def test_two_customers_discussed_followup_must_clarify(self):
        o = _orch(self.dir / "m2.db")
        a1 = o.ask("How many orders has customer SYN-CLI-1000 placed?",
                   new_session=True)
        sid = a1["session_id"]
        a2 = o.ask("How many orders has customer SYN-CLI-1002 placed?",
                   session_id=sid)
        self.assertEqual(a2["answer_status"], "answered")
        a3 = o.ask("What is their total value?", session_id=sid)
        self.assertEqual(a3["answer_status"], "clarify")
        self.assertIn("More than one customer", a3["direct_answer"])

    def test_dominant_mention_resolves_without_clarify(self):
        o = _orch(self.dir / "m3.db")
        a1 = o.ask("How many orders has customer SYN-CLI-1000 placed?",
                   new_session=True)
        sid = a1["session_id"]
        a2 = o.ask("How many orders has customer SYN-CLI-1000 placed?",
                   session_id=sid)
        a3 = o.ask("How many orders has customer SYN-CLI-1002 placed?",
                   session_id=sid)
        self.assertEqual(a3["answer_status"], "answered")
        # SYN-CLI-1000 has 2 mentions vs 1: decisive
        a4 = o.ask("What is their total value?", session_id=sid)
        self.assertEqual(a4["answer_status"], "answered")
        self.assertEqual(a4["intent"],
                         "total_order_value_for_customer")

    def test_fabric_generation_change_is_disclosed(self):
        o = _orch(self.dir / "m4.db")
        a1 = o.ask("How many orders has customer SYN-CLI-1000 placed?",
                   new_session=True)
        sid = a1["session_id"]
        # rebuild the fabric -> new knowledge generation
        r = subprocess.run(
            ["bin/sophie", "build", "--report", str(REPORT),
             "--corpus", str(CORPUS), "--mapping", str(MAPPING),
             "--db", str(self.db), "--enterprise", "SYN-MR", "--quiet"],
            cwd=SOPHIE, capture_output=True, text=True, timeout=600)
        self.assertIn(r.returncode, (0, 4))
        a2 = o.ask("How many orders has customer SYN-CLI-1000 placed?",
                   session_id=sid)
        self.assertEqual(a2["answer_status"], "answered")
        self.assertTrue(any("advanced" in l for l in a2["limitations"]),
                        f"no staleness disclosure: {a2['limitations']}")

    def test_other_user_cannot_steer_session(self):
        o = _orch(self.dir / "m5.db", user="alice")
        a1 = o.ask("How many orders has customer SYN-CLI-1007 placed?",
                   new_session=True)
        sid = a1["session_id"]
        o2 = _orch(self.dir / "m5.db", user="bob")
        a2 = o2.ask("What is their total value?", session_id=sid)
        # bob is silently given a FRESH session: no context, clarify
        self.assertEqual(a2["answer_status"], "clarify")
        self.assertNotEqual(a2["session_id"], sid)


if __name__ == "__main__":
    unittest.main()
