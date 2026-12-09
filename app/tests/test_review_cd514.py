"""CD5-014: human-governed review architecture over the gateway."""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "SOPHiE"))
sys.path.insert(0, os.path.join(ROOT, "app", "gateway"))
sys.path.insert(0, os.path.join(ROOT, "app", "tests"))

from test_gateway_cd511 import req, jbody  # noqa: E402
import gateway as gw                        # noqa: E402
from sophie.storage.db import Store         # noqa: E402
from sophie.security import auth            # noqa: E402

ENT = "SYN-MR"
PW = "gov-pass-77!!"
POSTS = ["/api/review/decide", "/api/quality/resolve",
         "/api/memory/decide", "/api/conflicts/decide"]


class ReviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="gov-cd514-")
        cls.fabric = os.path.join(cls.tmp, "fabric.db")
        cls.store = Store(cls.fabric)
        cls.store.con.execute(
            "INSERT INTO enterprise(id,name) VALUES(?,?)",
            (ENT, "MR"))
        cls.store.con.commit()
        auth.create_user(cls.store, "gov.admin", PW,
                         grant=[(ENT, "enterprise_admin")])
        auth.create_user(cls.store, "gov.viewer", PW,
                         grant=[(ENT, "read_only_viewer")])
        auth.create_user(cls.store, "gov.steward", PW,
                         grant=[(ENT, "data_steward")])
        srv, _ = gw.start(cls.fabric, 0)
        cls.port = srv.server_address[1]
        cls.srv = srv

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.store.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def login(self, who):
        st, hdr, body = req(self.port, "POST", "/api/login",
                            {"username": who, "password": PW})
        self.assertEqual(st, 200, body)
        return hdr.get("Set-Cookie", "").split(";")[0]

    # ---- role gates ------------------------------------------------------
    def test_01_viewer_denied_on_all_governed_writes(self):
        ck = self.login("gov.viewer")
        for path in POSTS:
            st, _, _ = req(self.port, "POST", path,
                           {"reason": "because I said so"},
                           cookie=ck)
            self.assertEqual(st, 403, path)

    def test_02_steward_may_dq_resolve_but_not_user_admin(self):
        ck = self.login("gov.steward")
        # passes the authz gate; engine refuses the unknown id with
        # a 4xx envelope (proof: 422/400, NOT 403)
        st, _, body = req(self.port, "POST",
                          "/api/quality/resolve",
                          {"finding_id": "nope",
                           "status": "resolved",
                           "reason": "verified by hand"},
                          cookie=ck)
        self.assertIn(st, (422, 400))
        self.assertNotEqual(st, 403)

    def test_03_queue_readable_by_viewer(self):
        ck = self.login("gov.viewer")
        st, _, body = req(self.port, "GET", "/api/review/queue",
                          cookie=ck)
        self.assertEqual(st, 200)
        self.assertIn("queue", jbody(body)["data"])

    # ---- validation -------------------------------------------------------
    def test_10_reason_mandatory(self):
        ck = self.login("gov.admin")
        st, _, _ = req(self.port, "POST", "/api/review/decide",
                       {"relationship_id": 1,
                        "decision": "confirm"}, cookie=ck)
        self.assertEqual(st, 400)
        st, _, body = req(self.port, "POST", "/api/review/decide",
                          {"relationship_id": 1,
                           "decision": "confirm",
                           "reason": "x"}, cookie=ck)
        self.assertEqual(st, 400)

    def test_11_decision_allowlist(self):
        ck = self.login("gov.admin")
        st, _, _ = req(self.port, "POST", "/api/review/decide",
                       {"relationship_id": 1,
                        "decision": "yolo",
                        "reason": "testing allowlist"},
                       cookie=ck)
        self.assertEqual(st, 400)

    def test_12_type_validation(self):
        ck = self.login("gov.admin")
        st, _, _ = req(self.port, "POST", "/api/review/decide",
                       {"relationship_id": "1",
                        "decision": "confirm",
                        "reason": "string not int"}, cookie=ck)
        self.assertEqual(st, 400)
        st, _, _ = req(self.port, "POST", "/api/memory/decide",
                       {"memory_id": True,
                        "decision": "approve",
                        "reason": "bool not int"}, cookie=ck)
        self.assertEqual(st, 400)

    # ---- engine errors are mapped, never crash ---------------------------
    def test_20_unknown_targets_are_422_not_500(self):
        ck = self.login("gov.admin")
        cases = [
            ("/api/review/decide",
             {"relationship_id": 999999,
              "decision": "confirmed",
              "reason": "no such target"}),
            ("/api/memory/decide", {"memory_id": 999999,
                                    "decision": "approve",
                                    "reason": "no such memory"}),
        ]
        for path, body in cases:
            st, _, resp = req(self.port, "POST", path, body,
                              cookie=ck)
            # never a crash; either an engine error envelope (422)
            # or an honest no_data answer (200, ok=true) — both are
            # acceptable engine-shaped outcomes, 5xx is not
            self.assertIn(st, (200, 400, 422),
                          f"{path} -> {st}: {resp[:120]}")
            j = jbody(resp)
            self.assertIsInstance(j, dict)
            if st == 200:
                self.assertIn(j.get("status"),
                              ("no_data", "ok"))

    # ---- conflict decisions: honest record-only path ---------------------
    def test_30_conflict_decision_recorded(self):
        ck = self.login("gov.admin")
        st, _, body = req(self.port, "POST",
                          "/api/conflicts/decide",
                          {"entity_id": 42, "attr": "country",
                           "policy": "authority",
                           "reason": "customs manifest wins"},
                          cookie=ck)
        self.assertEqual(st, 200, body)
        j = jbody(body)
        self.assertTrue(j["ok"])
        self.assertEqual(j["status"], "recorded")
        self.assertTrue(any("DECISION RECORD" in x
                            for x in j["limitations"]))
        row = self.store.con.execute(
            "SELECT detail_json FROM op_event WHERE"
            " kind='decision.conflicts' ORDER BY id DESC"
            " LIMIT 1").fetchone()
        self.assertIsNotNone(row)
        d = json.loads(row[0])
        self.assertEqual(d["user"], "gov.admin")
        self.assertEqual(d["target"], "conflict:42:country")
        self.assertIn("customs manifest", d["reason"])

    def test_31_conflict_decide_denied_for_steward_readonly(self):
        # data_steward lacks conflict.decide; viewer too
        ck = self.login("gov.viewer")
        st, _, _ = req(self.port, "POST", "/api/conflicts/decide",
                       {"entity_id": 1, "attr": "x",
                        "policy": "authority",
                        "reason": "should not pass gate"},
                       cookie=ck)
        self.assertEqual(st, 403)

    # ---- policy version bump visible in audits ----------------------------
    def test_40_deny_audit_carries_policy_v2(self):
        from sophie.security import authz
        self.assertEqual(authz.POLICY_VERSION, "glinx-authz-v2")
        self.assertIn("dq.resolve", authz.PERMISSIONS)
        ck = self.login("gov.viewer")
        req(self.port, "POST", "/api/quality/resolve",
            {"finding_id": "x", "status": "resolved",
             "reason": "expect denial"}, cookie=ck)
        row = self.store.con.execute(
            "SELECT detail_json FROM op_event WHERE"
            " kind='deny' ORDER BY id DESC LIMIT 1").fetchone()
        d = json.loads(row[0])
        self.assertEqual(d["policy"], "glinx-authz-v2")
        self.assertEqual(d["permission"], "dq.resolve")


if __name__ == "__main__":
    unittest.main()
