"""CD5-013: gateway/frontend security hardening — adversarial tests."""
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
sys.path.insert(0, os.path.join(ROOT, "app", "tests"))

from test_gateway_cd511 import req, jbody  # noqa: E402
import gateway as gw                        # noqa: E402
from sophie.storage.db import Store         # noqa: E402
from sophie.security import auth            # noqa: E402

ENT = "SYN-MR"
PW = "sec-pass-77!!"
SEC_HEADERS = ("Content-Security-Policy", "X-Content-Type-Options",
               "X-Frame-Options", "Referrer-Policy",
               "X-GLINX-Request-Id")


class SecurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sec-cd513-")
        cls.fabric = os.path.join(cls.tmp, "fabric.db")
        cls.store = Store(cls.fabric)
        cls.store.con.execute(
            "INSERT INTO enterprise(id,name) VALUES(?,?)",
            (ENT, "MR"))
        cls.store.con.commit()
        auth.create_user(cls.store, "sec.admin", PW,
                         grant=[(ENT, "enterprise_admin")])
        srv, _ = gw.start(cls.fabric, 0)
        cls.port = srv.server_address[1]
        cls.srv = srv

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.store.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def login(self, user="sec.admin", pw=PW):
        st, hdr, body = req(self.port, "POST", "/api/login",
                            {"username": user, "password": pw})
        if st != 200:
            return None
        return hdr.get("Set-Cookie", "").split(";")[0]

    def raw(self, method, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=10)
        conn.putrequest(method, path, skip_host=False,
                        skip_accept_encoding=True)
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        conn.endheaders()
        r = conn.getresponse()
        out = (r.status, dict(r.getheaders()), r.read())
        conn.close()
        return out

    # ---- headers on every response --------------------------------------
    def test_01_security_headers_everywhere(self):
        cookie = self.login()
        paths = [("/", None), ("/assets/app.js", None),
                 ("/api/healthz", None), ("/api/nope", None),
                 ("/api/overview", cookie),
                 ("/api/session", cookie)]
        for p, ck in paths:
            st, hdr, _ = req(self.port, "GET", p, cookie=ck)
            for h in SEC_HEADERS:
                self.assertIn(h, hdr, f"{p} missing {h}")
            self.assertEqual(hdr.get("Cache-Control"), "no-store",
                             p)

    def test_02_no_version_disclosure(self):
        st, hdr, _ = req(self.port, "GET", "/api/healthz")
        self.assertNotIn("Python", hdr.get("Server", ""))
        self.assertIn("GLINXGateway", hdr.get("Server", ""))

    # ---- no internal leaks ----------------------------------------------
    def test_03_error_bodies_leak_nothing(self):
        cookie = self.login()
        probes = [("/api/documents", None),
                  ("/api/documents?q=" + "%00" * 50, cookie),
                  ("/assets/" + "a" * 300, None)]
        for p, ck in probes:
            st, _, body = req(self.port, "GET", p, cookie=ck)
            text = body.decode(errors="replace")
            for needle in ("/home", "Traceback", ".py", "sqlite3",
                           "fabric.db", "gateway.py"):
                self.assertNotIn(needle, text,
                                 f"{p} leaked {needle}")

    def test_04_no_credentials_never_returned(self):
        st, hdr, body = req(self.port, "POST", "/api/login",
                            {"username": "sec.admin",
                             "password": "wrong"})
        self.assertNotIn(PW, body.decode(errors="replace"))
        self.assertNotIn("pw_hash", body.decode(errors="replace"))

    def test_05_audit_stores_no_secrets(self):
        bad = "bad-pw-XYZ123"
        self.login(user="ghost.user", pw=bad)    # failed login
        cookie = self.login()                     # audited success
        tok = cookie.split("=", 1)[1]
        for table in ("op_event", "auth_audit"):
            rows = self.store.con.execute(
                f"SELECT * FROM {table}").fetchall()
            blob = " ".join(str(tuple(r)) for r in rows)
            self.assertNotIn(PW, blob)
            self.assertNotIn(bad, blob)
            self.assertNotIn(tok, blob)
        # session store holds only hashes: the plaintext token issued
        # to the client must not appear anywhere in app_session
        srows = self.store.con.execute(
            "SELECT * FROM app_session").fetchall()
        sblob = " ".join(str(tuple(r)) for r in srows)
        self.assertNotIn(tok, sblob)

    # ---- session integrity -----------------------------------------------
    def test_10_cookie_flags(self):
        st, hdr, _ = req(self.port, "POST", "/api/login",
                         {"username": "sec.admin",
                          "password": PW})
        sc = hdr.get("Set-Cookie", "")
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Strict", sc)
        self.assertIn("Path=/", sc)
        self.assertNotIn("Domain=", sc)

    def test_11_tampered_token_rejected(self):
        cookie = self.login()
        name, val = cookie.split("=", 1)
        flipped = val[:20] + ("0" if val[20] != "0" else "1") \
            + val[21:]
        st, _, _ = req(self.port, "GET", "/api/session",
                       cookie=f"{name}={flipped}")
        self.assertEqual(st, 401)

    def test_12_lockout_through_gateway(self):
        auth.create_user(self.store, "lock.target", PW,
                         grant=[(ENT, "read_only_viewer")])
        for _ in range(5):
            st, _, _ = req(self.port, "POST", "/api/login",
                           {"username": "lock.target",
                            "password": "nope"})
            self.assertEqual(st, 401)
        st, _, body = req(self.port, "POST", "/api/login",
                          {"username": "lock.target",
                           "password": PW})
        self.assertEqual(st, 401)
        self.assertIn("locked",
                      jbody(body).get("error", "").lower())

    # ---- injection / method matrix ----------------------------------------
    def test_20_crlf_in_username_no_header_split(self):
        evil = "admin\r\nSet-Cookie: pwned=1"
        st, hdr, _ = req(self.port, "POST", "/api/login",
                         {"username": evil, "password": "x"})
        self.assertIn(st, (400, 401))
        for k, v in hdr.items():
            self.assertNotIn("pwned", str(k) + str(v))

    def test_21_xss_payloads_stay_data(self):
        cookie = self.login()
        evil = "<script>alert(1)</script>"
        st, hdr, body = req(self.port, "POST", "/api/ask",
                            {"question": evil,
                             "session_id": "sec-x"},
                            cookie=cookie)
        self.assertEqual(st, 200)
        self.assertTrue(hdr["Content-Type"]
                        .startswith("application/json"))
        # the payload must survive as inert DATA: JSON-parsable,
        # never rendered as markup (app.js uses textContent only —
        # linted in the cd512 suite)
        self.assertIsInstance(jbody(body), dict)
        st, hdr, body = req(
            self.port, "GET",
            "/api/documents?q=%3Cimg%20src%3Dx%3E",
            cookie=cookie)
        self.assertEqual(st, 200)
        self.assertTrue(hdr["Content-Type"]
                        .startswith("application/json"))

    def test_22_method_matrix(self):
        cookie = self.login()
        st, _, _ = req(self.port, "GET", "/api/login",
                       cookie=cookie)
        self.assertEqual(st, 404)     # login is POST-only route
        st, _, _ = self.raw("PUT", "/api/overview",
                            {"Cookie": cookie})
        self.assertIn(st, (501, 404, 405))
        st, _, _ = self.raw("HEAD", "/api/healthz")
        self.assertLessEqual(st, 501)

    def test_23_null_byte_and_huge_paths(self):
        cookie = self.login()
        for p in ("/assets/%00", "/" + "x" * 5000):
            try:
                st, _, _ = req(self.port, "GET", p, cookie=cookie)
                self.assertIn(st, (400, 404, 414, 431))
            except http.client.HTTPException:
                pass   # connection refused/reset is also a safe end
        # server still alive:
        st, _, _ = req(self.port, "GET", "/api/healthz")
        self.assertEqual(st, 200)

    def test_24_ui_stores_no_secrets(self):
        with open(os.path.join(ROOT, "app", "web",
                               "app.js")) as fh:
            js = fh.read()
        for banned in ("localStorage", "sessionStorage",
                       "document.cookie"):
            self.assertNotIn(banned, js)

    def test_25_cookie_not_in_url_or_body(self):
        cookie = self.login()
        tok = cookie.split("=", 1)[1]
        st, _, body = req(self.port, "GET", "/api/session",
                          cookie=cookie)
        self.assertNotIn(tok, body.decode())
        self.assertNotIn(tok, json.dumps(jbody(body)))


if __name__ == "__main__":
    unittest.main()
