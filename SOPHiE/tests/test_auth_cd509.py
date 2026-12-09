"""CD5-009: foundational authentication (local synthetic application)."""
import hashlib
import os
import shutil
import tempfile
import time
import unittest

from sophie.storage.db import Store
from sophie.security import auth

ENT = "SYN-MR"
PW = "correct-horse-battery-9"


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sophie-auth-")
        self.db = os.path.join(self.tmp, "f.db")
        self.store = Store(self.db)
        self.store.con.execute(
            "INSERT INTO enterprise(id,name) VALUES(?,?)", (ENT, "MR"))
        self.store.con.commit()

    def tearDown(self):
        self.store.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _mk(self, username="alice", pw=PW, grant=None):
        return auth.create_user(self.store, username, pw,
                                grant=grant or [(ENT, "business_analyst")])

    # ---- accounts ------------------------------------------------------
    def test_01_no_default_accounts_exist(self):
        self.assertEqual(self.store.con.execute(
            "SELECT COUNT(*) n FROM app_user").fetchone()["n"], 0)

    def test_02_create_and_login(self):
        uid = self._mk()
        r = auth.authenticate(self.store, "alice", PW)
        self.assertTrue(r["ok"], r)
        self.assertIsInstance(r["token"], str)
        self.assertGreaterEqual(len(r["token"]), 32)
        ctx = auth.verify_session(self.store, r["token"])
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx["user_id"], uid)
        self.assertEqual(ctx["memberships"],
                         [{"enterprise_id": ENT,
                           "role": "business_analyst"}])
        self.assertEqual(ctx["username"], "alice")

    def test_03_password_policy(self):
        with self.assertRaises(auth.AuthError):
            self._mk(pw="short9")
        with self.assertRaises(auth.AuthError):
            self._mk(username="alice", pw="alice1")
        with self.assertRaises(auth.AuthError):
            self._mk(pw="password123")
        with self.assertRaises(auth.AuthError):
            self._mk(username="not valid!")
        self._mk()
        with self.assertRaises(auth.AuthError):
            self._mk()  # duplicate username

    def test_04_no_plaintext_anywhere(self):
        self._mk()
        auth.authenticate(self.store, "alice", PW)
        auth.authenticate(self.store, "alice", "wrong-password-xx")
        raw = open(self.db, "rb").read()
        self.assertNotIn(PW.encode(), raw)
        self.assertNotIn(b"wrong-password-xx", raw)
        row = self.store.con.execute(
            "SELECT * FROM app_user").fetchone()
        self.assertNotEqual(row["pw_hash_hex"], PW)
        self.assertEqual(len(bytes.fromhex(row["pw_hash_hex"])), 32)
        import json
        self.assertEqual(json.loads(row["pw_params_json"])["n"], 32768)

    def test_05_token_stored_only_as_hash(self):
        self._mk()
        r = auth.authenticate(self.store, "alice", PW)
        raw = open(self.db, "rb").read()
        self.assertNotIn(r["token"].encode(), raw)
        thead = hashlib.sha256(r["token"].encode()).hexdigest()
        self.assertIsNotNone(self.store.con.execute(
            "SELECT 1 FROM app_session WHERE token_hash=?",
            (thead,)).fetchone())

    # ---- failures -------------------------------------------------------
    def test_10_bad_password_uniform_reason(self):
        self._mk()
        r1 = auth.authenticate(self.store, "alice", "x" * 12)
        r2 = auth.authenticate(self.store, "nobody-here", PW)
        self.assertEqual(r1["reason"], "invalid credentials")
        self.assertEqual(r2, {"ok": False,
                              "reason": "invalid credentials"})

    def test_11_unknown_user_still_derives(self):
        # timing equalization: unknown user costs at least ~1 scrypt
        t0 = time.monotonic()
        auth.authenticate(self.store, "ghost-user-xyz", PW)
        d_unknown = time.monotonic() - t0
        self.assertGreater(d_unknown, 0.01)

    def test_12_lockout_after_max_failures(self):
        self._mk()
        t = time.time()
        r = None
        for i in range(auth.MAX_FAILED_ATTEMPTS):
            r = auth.authenticate(self.store, "alice", "bad" + "x" * 12,
                                  now_ts=t + i)
        self.assertIn("locked", r["reason"])
        # correct password DURING the lockout is refused
        r2 = auth.authenticate(self.store, "alice", PW,
                               now_ts=t + auth.MAX_FAILED_ATTEMPTS + 1)
        self.assertFalse(r2["ok"])
        self.assertIn("locked", r2["reason"])
        # after the window, the correct password succeeds
        r3 = auth.authenticate(self.store, "alice", PW,
                               now_ts=t + auth.MAX_FAILED_ATTEMPTS
                               + auth.LOCKOUT_SECONDS + 5)
        self.assertTrue(r3["ok"], r3)

    # ---- sessions --------------------------------------------------------
    def test_20_expiry(self):
        self._mk()
        t = time.time()
        tok = auth.authenticate(self.store, "alice", PW, ttl_seconds=30,
                                now_ts=t)["token"]
        self.assertIsNotNone(
            auth.verify_session(self.store, tok, now_ts=t + 5))
        self.assertIsNone(
            auth.verify_session(self.store, tok, now_ts=t + 31))

    def test_21_logout(self):
        self._mk()
        tok = auth.authenticate(self.store, "alice", PW)["token"]
        self.assertTrue(auth.logout(self.store, tok))
        self.assertIsNone(auth.verify_session(self.store, tok))
        self.assertFalse(auth.logout(self.store, tok))

    def test_22_disable_revokes_sessions(self):
        self._mk()
        tok = auth.authenticate(self.store, "alice", PW)["token"]
        auth.set_user_status(self.store, "alice", "disabled",
                             actor="operator:root")
        self.assertIsNone(auth.verify_session(self.store, tok))
        self.assertFalse(
            auth.authenticate(self.store, "alice", PW)["ok"])

    def test_23_revoke_all(self):
        self._mk()
        t = time.time()
        tok1 = auth.authenticate(self.store, "alice", PW,
                                 now_ts=t)["token"]
        tok2 = auth.authenticate(self.store, "alice", PW,
                                 now_ts=t + 1)["token"]
        n = auth.revoke_all_sessions(self.store, "alice",
                                     actor="operator:root",
                                     reason="key rotation")
        self.assertEqual(n, 2)
        self.assertIsNone(auth.verify_session(self.store, tok1))
        self.assertIsNone(auth.verify_session(self.store, tok2))

    def test_24_garbage_tokens_rejected(self):
        self._mk()
        for bad in ("", "x", "a" * 300, None, 123):
            self.assertIsNone(auth.verify_session(self.store, bad))

    def test_25_expire_housekeeping(self):
        self._mk()
        t = time.time()
        tok = auth.authenticate(self.store, "alice", PW, ttl_seconds=5,
                                now_ts=t)["token"]
        n = auth.expire_stale_sessions(self.store, now_ts=t + 10)
        self.assertGreaterEqual(n, 1)
        self.assertIsNone(auth.verify_session(self.store, tok,
                                              now_ts=t + 6))

    # ---- memberships / audit ------------------------------------------
    def test_30_membership_rules(self):
        self._mk(grant=[])
        with self.assertRaises(auth.AuthError):
            auth.grant_membership(self.store, "alice", ENT, "supreme_"
                                  "overlord", granted_by="op:x")
        with self.assertRaises(auth.AuthError):
            auth.grant_membership(self.store, "alice", ENT,
                                  "auditor", granted_by="  ")
        auth.grant_membership(self.store, "alice", ENT, "auditor",
                              granted_by="operator:root")
        ctx = auth.verify_session(
            self.store,
            auth.authenticate(self.store, "alice", PW)["token"])
        self.assertEqual(ctx["memberships"][0]["role"], "auditor")
        # upgrade path
        auth.grant_membership(self.store, "alice", ENT,
                              "enterprise_admin",
                              granted_by="operator:root")
        ctx = auth.verify_session(
            self.store,
            auth.authenticate(self.store, "alice", PW)["token"])
        self.assertEqual(ctx["memberships"][0]["role"],
                         "enterprise_admin")

    def test_31_audit_never_contains_credentials(self):
        self._mk()
        tok = auth.authenticate(self.store, "alice", PW)["token"]
        auth.authenticate(self.store, "alice", "bad" + "z" * 12)
        auth.logout(self.store, tok)
        rows = self.store.con.execute(
            "SELECT * FROM auth_audit").fetchall()
        kinds = {r["kind"] for r in rows}
        self.assertIn("login_ok", kinds)
        self.assertIn("login_bad", kinds)
        self.assertIn("logout", kinds)
        blob = " ".join((r["kind"] or "") + (r["detail_json"] or "")
                        for r in rows)
        self.assertNotIn(PW, blob)
        self.assertNotIn(tok, blob)

    def test_32_tampered_hash_fails(self):
        self._mk()
        h = self.store.con.execute(
            "SELECT pw_hash_hex FROM app_user").fetchone()["pw_hash_hex"]
        flipped = ("0" if h[0] != "0" else "1") + h[1:]
        with self.store.con:
            self.store.con.execute(
                "UPDATE app_user SET pw_hash_hex=?", (flipped,))
        self.assertFalse(
            auth.authenticate(self.store, "alice", PW)["ok"])


if __name__ == "__main__":
    unittest.main()
