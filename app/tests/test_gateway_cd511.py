"""CD5-011: restricted loopback gateway — real HTTP tests."""
import http.client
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

import gateway as gw  # noqa: E402
from sophie.storage.db import Store  # noqa: E402
from sophie.security import auth  # noqa: E402

ENT = "SYN-MR"
PW = "gateway-pass-77!"


def req(port, method, path, body=None, cookie=None, csrf=True,
        origin=None, raw_body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    headers = {}
    if csrf and method == "POST":
        headers["X-GLINX-Requested-With"] = "glinx-app"
    if cookie:
        headers["Cookie"] = cookie
    if origin:
        headers["Origin"] = origin
    data = None
    if raw_body is not None:
        data = raw_body
        headers["Content-Type"] = "application/json"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    r = conn.getresponse()
    payload = r.read()
    out = (r.status, dict(r.getheaders()), payload)
    conn.close()
    return out


def jbody(payload):
    try:
        return json.loads(payload.decode())
    except Exception:
        return {}


class GatewayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="gw-cd511-")
        cls.fabric = os.path.join(cls.tmp, "fabric.db")
        cls.store = Store(cls.fabric)
        cls.store.con.execute(
            "INSERT INTO enterprise(id,name) VALUES(?,?)",
            (ENT, "MR"))
        cls.store.con.commit()
        auth.create_user(cls.store, "admin.one", PW,
                         grant=[(ENT, "enterprise_admin")])
        auth.create_user(cls.store, "viewer.one", PW,
                         grant=[(ENT, "read_only_viewer")])
        srv, _th = gw.start(cls.fabric, 0,
                            max_concurrent=4)
        cls.port = srv.server_address[1]
        cls.srv = srv

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.store.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def login(self, user="admin.one"):
        st, hdr, body = req(self.port, "POST", "/api/login",
                            {"username": user, "password": PW})
        self.assertEqual(st, 200, body)
        sc = hdr.get("Set-Cookie", "")
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Strict", sc)
        cookie = sc.split(";")[0]
        self.assertNotIn("\n", cookie)
        return cookie

    # ---- public surface ------------------------------------------------
    def test_01_healthz_public_with_headers(self):
        st, hdr, body = req(self.port, "GET", "/api/healthz")
        self.assertEqual(st, 200)
        self.assertEqual(jbody(body)["status"], "alive")
        self.assertIn("default-src 'self'",
                      hdr["Content-Security-Policy"])
        self.assertEqual(hdr["X-Content-Type-Options"], "nosniff")
        self.assertEqual(hdr["X-Frame-Options"], "DENY")
        self.assertTrue(hdr["X-GLINX-Request-Id"])

    def test_02_unknown_route_404(self):
        st, _, body = req(self.port, "GET", "/api/secret")
        self.assertEqual(st, 404)
        st, _, body = req(self.port, "POST", "/api/secret", {})
        self.assertEqual(st, 404)

    def test_03_static_index_and_asset(self):
        st, hdr, body = req(self.port, "GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(b"GLINX", body)
        st, hdr, _ = req(self.port, "GET", "/assets/app.css")
        self.assertEqual(st, 200)

    def test_04_traversal_blocked(self):
        for path in ("/assets/..%2f..%2fgateway%2fgateway.py",
                     "/assets/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
                     "/../etc/passwd",
                     "/assets/gateway.py"):
            st, _, _ = req(self.port, "GET", path)
            self.assertEqual(st, 404, path)

    # ---- authentication -------------------------------------------------
    def test_10_protected_requires_session(self):
        for p in ("/api/overview", "/api/session", "/api/quality",
                  "/api/status", "/api/audit", "/api/documents?q=a"):
            st, _, _ = req(self.port, "GET", p)
            self.assertEqual(st, 401, p)

    def test_11_bad_password_no_cookie(self):
        st, hdr, _ = req(self.port, "POST", "/api/login",
                         {"username": "admin.one",
                          "password": "wrong"})
        self.assertEqual(st, 401)
        self.assertNotIn("Set-Cookie", hdr)

    def test_12_login_whoami_logout(self):
        cookie = self.login()
        st, _, body = req(self.port, "GET", "/api/session",
                          cookie=cookie)
        self.assertEqual(st, 200)
        self.assertEqual(jbody(body)["user"], "admin.one")
        st, _, _ = req(self.port, "POST", "/api/logout", {},
                       cookie=cookie)
        self.assertEqual(st, 200)
        # token is dead after logout
        st, _, _ = req(self.port, "GET", "/api/session",
                       cookie=cookie)
        self.assertEqual(st, 401)

    # ---- CSRF / origin --------------------------------------------------
    def test_20_post_without_csrf_header_rejected(self):
        st, _, _ = req(self.port, "POST", "/api/login",
                       {"username": "x", "password": "y"},
                       csrf=False)
        self.assertEqual(st, 403)

    def test_21_cross_origin_rejected(self):
        st, _, _ = req(self.port, "POST", "/api/login",
                       {"username": "x", "password": "y"},
                       origin="http://evil.example")
        self.assertEqual(st, 403)

    # ---- authorization --------------------------------------------------
    def test_30_role_denials(self):
        cookie = self.login("viewer.one")
        st, _, _ = req(self.port, "GET", "/api/audit",
                       cookie=cookie)
        self.assertEqual(st, 403)  # viewer lacks audit.view
        ac = self.login("admin.one")
        st, _, body = req(self.port, "GET", "/api/audit",
                          cookie=ac)
        self.assertEqual(st, 200)
        self.assertIn("data", jbody(body))

    def test_31_cross_enterprise_denied(self):
        cookie = self.login()
        st, _, _ = req(self.port, "GET",
                       "/api/overview?enterprise=SYN-NOPE",
                       cookie=cookie)
        self.assertEqual(st, 403)
        st, _, _ = req(self.port, "POST", "/api/ask",
                       {"question": "hola",
                        "enterprise": "SYN-NOPE"}, cookie=cookie)
        self.assertEqual(st, 403)

    # ---- input limits ----------------------------------------------------
    def test_40_body_limit(self):
        big = b'{"username":"' + b"a" * 200000 + b'"}'
        st, _, _ = req(self.port, "POST", "/api/login",
                       raw_body=big)
        self.assertEqual(st, 413)

    def test_41_invalid_json(self):
        st, _, _ = req(self.port, "POST", "/api/login",
                       raw_body=b"{not json")
        self.assertEqual(st, 400)

    def test_42_session_id_namespace_validated(self):
        cookie = self.login()
        st, _, _ = req(self.port, "POST", "/api/ask",
                       {"question": "hi",
                        "session_id": "evil id/../x"},
                       cookie=cookie)
        self.assertEqual(st, 400)

    # ---- engine contract --------------------------------------------------
    def test_50_ask_through_public_cli(self):
        cookie = self.login()
        st, _, body = req(
            self.port, "POST", "/api/ask",
            {"question": "How many customers do we have?",
             "session_id": "ui-1"}, cookie=cookie)
        self.assertEqual(st, 200)
        j = jbody(body)
        self.assertTrue(j["ok"])
        self.assertIsInstance(j["answer"], dict)
        # follow-up on same namespaced session works (continuity)
        st2, _, body2 = req(
            self.port, "POST", "/api/ask",
            {"question": "And how many suppliers?",
             "session_id": "ui-1"}, cookie=cookie)
        self.assertEqual(st2, 200)
        self.assertIsInstance(jbody(body2)["answer"], dict)

    def test_51_overview_shape(self):
        cookie = self.login()
        st, _, body = req(self.port, "GET", "/api/overview",
                          cookie=cookie)
        self.assertEqual(st, 200)
        d = jbody(body)["data"]
        for k in ("capabilities", "coverage", "freshness", "dq"):
            self.assertIn(k, d)

    def test_60_concurrency_limit(self):
        import time
        from unittest import mock
        srv2, _ = gw.start(self.fabric, 0, max_concurrent=1)
        port2 = srv2.server_address[1]
        cookie = self.login()
        try:
            with mock.patch.object(gw.QueryAPI, "ops_status",
                                   lambda self: time.sleep(1.0)):
                codes = []
                ts = []
                import threading

                def hit():
                    try:
                        st, _, _ = req(port2, "GET", "/api/sources",
                                       cookie=cookie)
                    except Exception:
                        st = 0
                    codes.append(st)
                for _ in range(4):
                    t = threading.Thread(target=hit)
                    t.start()
                    ts.append(t)
                for t in ts:
                    t.join(timeout=30)
            self.assertIn(503, codes, codes)
            self.assertIn(200, codes, codes)
        finally:
            srv2.shutdown()
            srv2.server_close()

    # ---- bind policy ------------------------------------------------------
    def test_61_non_loopback_bind_refused(self):
        cfg = gw.Cfg(fabric=self.fabric)
        with self.assertRaises(SystemExit):
            gw.make_server("0.0.0.0", 0, cfg)


if __name__ == "__main__":
    unittest.main()
