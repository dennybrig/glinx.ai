"""CD5-010: authorization — deny by default, server-side enterprise."""
import os
import shutil
import tempfile
import unittest

from sophie.storage.db import Store
from sophie.security import auth, authz

ENT = "SYN-MR"
ENT2 = "SYN-OTHER"
PW = "strong-passphrase-77"


class AuthzTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sophie-authz-")
        self.store = Store(os.path.join(self.tmp, "f.db"))
        for e, n in ((ENT, "MR"), (ENT2, "Other")):
            self.store.con.execute(
                "INSERT INTO enterprise(id,name) VALUES(?,?)", (e, n))
        self.store.con.commit()
        authz.__dict__["_seq"] = 0

    def tearDown(self):
        self.store.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _ctx(self, username, role, ent=ENT):
        auth.create_user(self.store, username, PW,
                         grant=[(ent, role)])
        tok = auth.authenticate(self.store, username, PW)["token"]
        return auth.verify_session(self.store, tok)

    def _denials(self):
        return self.store.con.execute(
            "SELECT * FROM op_event WHERE kind='deny'").fetchall() \
            if self.store.con.execute(
                "SELECT 1 FROM sqlite_master WHERE name='op_event'"
                " AND type='table'").fetchone() else []

    # ---- deny by default ---------------------------------------------
    def test_01_unknown_permission_denied(self):
        ctx = self._ctx("admin.one", "enterprise_admin")
        ok, why = authz.allowed(self.store, ctx, ENT, "launch.rocket")
        self.assertFalse(ok)
        self.assertEqual(why, "unknown permission")
        with self.assertRaises(authz.AuthzError):
            authz.require(self.store, ctx, ENT, "delete.everything")

    def test_02_no_context_denied(self):
        ok, why = authz.allowed(self.store, None, ENT, "question.ask")
        self.assertFalse(ok)
        self.assertEqual(why, "no authenticated context")

    def test_10_cross_enterprise_denied(self):
        ctx = self._ctx("analyst.a", "business_analyst", ent=ENT)
        ok, why = authz.allowed(self.store, ctx, ENT2, "question.ask")
        self.assertFalse(ok)
        self.assertIn("not a member", why)
        with self.assertRaises(authz.AuthzError):
            authz.resolve_enterprise(self.store, ctx, ENT2)

    def test_11_requested_enterprise_is_not_proof(self):
        # even an ENTERPRISE_ADMIN of ENT cannot reach ENT2 by asking
        ctx = self._ctx("admin.a", "enterprise_admin", ent=ENT)
        ok, _ = authz.allowed(self.store, ctx, ENT2, "user.admin")
        self.assertFalse(ok)

    def test_20_role_matrix(self):
        viewer = self._ctx("vu1", "read_only_viewer")
        analyst = self._ctx("an1", "business_analyst")
        auditor = self._ctx("au1", "auditor")
        steward = self._ctx("st1", "data_steward")
        admin = self._ctx("ad1", "enterprise_admin")
        # viewer: reads yes, governance/admin no
        self.assertTrue(authz.allowed(self.store, viewer, ENT,
                                      "question.ask")[0])
        self.assertFalse(authz.allowed(self.store, viewer, ENT,
                                       "candidate.decide")[0])
        self.assertFalse(authz.allowed(self.store, viewer, ENT,
                                       "audit.view")[0])
        # analyst: lineage yes, governance no
        self.assertTrue(authz.allowed(self.store, analyst, ENT,
                                      "lineage.view")[0])
        self.assertFalse(authz.allowed(self.store, analyst, ENT,
                                       "org_memory.approve")[0])
        # auditor: audit + lineage, never ask, never mutate
        self.assertTrue(authz.allowed(self.store, auditor, ENT,
                                      "audit.view")[0])
        self.assertFalse(authz.allowed(self.store, auditor, ENT,
                                       "question.ask")[0])
        self.assertFalse(authz.allowed(self.store, auditor, ENT,
                                       "conflict.decide")[0])
        # steward: governance yes, user.admin no
        self.assertTrue(authz.allowed(self.store, steward, ENT,
                                      "candidate.decide")[0])
        self.assertFalse(authz.allowed(self.store, steward, ENT,
                                       "user.admin")[0])
        # admin: everything
        self.assertTrue(authz.allowed(self.store, admin, ENT,
                                      "user.admin")[0])

    def test_30_membership_revocation_removes_access(self):
        ctx = self._ctx("st2", "data_steward")
        self.assertTrue(authz.allowed(self.store, ctx, ENT,
                                      "candidate.decide")[0])
        with self.store.con:
            self.store.con.execute(
                "UPDATE app_membership SET status='revoked'"
                " WHERE user_id=? AND enterprise_id=?",
                (ctx["user_id"], ENT))
        # context cache is irrelevant: roles come from live membership
        self.assertFalse(authz.roles_for(self.store, ctx, ENT))
        ok, why = authz.allowed(self.store, ctx, ENT,
                                "candidate.decide")
        self.assertFalse(ok)
        self.assertIn("not a member", why)

    def test_40_resolve_enterprise_rules(self):
        auth.create_user(self.store, "solo", PW,
                         grant=[(ENT, "business_analyst")])
        ctx = auth.verify_session(
            self.store, auth.authenticate(self.store, "solo",
                                          PW)["token"])
        self.assertEqual(authz.resolve_enterprise(self.store, ctx,
                                                  None), ENT)
        self.assertEqual(authz.resolve_enterprise(self.store, ctx,
                                                  ENT), ENT)
        auth.grant_membership(self.store, "solo", ENT2,
                              "read_only_viewer", granted_by="op:x")
        ctx2 = auth.verify_session(
            self.store, auth.authenticate(self.store, "solo",
                                          PW)["token"])
        with self.assertRaises(authz.AuthzError):
            authz.resolve_enterprise(self.store, ctx2, None)  # ambiguous
        self.assertEqual(authz.resolve_enterprise(self.store, ctx2,
                                                  ENT2), ENT2)
        with self.assertRaises(authz.AuthzError):
            authz.resolve_enterprise(self.store, None, ENT)

    def test_50_session_ownership(self):
        a = self._ctx("owner.a", "business_analyst")
        b = self._ctx("other.b", "business_analyst")
        self.assertTrue(authz.owned_session(a, a["user_id"]))
        self.assertFalse(authz.owned_session(a, b["user_id"]))
        self.assertFalse(authz.owned_session(None, a["user_id"]))

    def test_60_denials_are_audited_with_policy_version(self):
        import json
        ctx = self._ctx("vu2", "read_only_viewer")
        authz.allowed(self.store, ctx, ENT, "sync.admin")
        rows = self._denials()
        self.assertTrue(rows)
        last = rows[-1]
        d = json.loads(last["detail_json"] or "{}")
        self.assertEqual(d["policy"], authz.POLICY_VERSION)
        self.assertEqual(d["permission"], "sync.admin")
        self.assertEqual(d["username"], "vu2")

    def test_70_every_permission_reachable(self):
        # completeness guard: enterprise_admin holds the full universe
        admin = self._ctx("adm", "enterprise_admin")
        for p in authz.PERMISSIONS:
            self.assertTrue(authz.allowed(self.store, admin, ENT,
                                          p)[0], p)


if __name__ == "__main__":
    unittest.main()
