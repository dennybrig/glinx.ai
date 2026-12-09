"""CD5-012: first graphical application — structure + contracts."""
import json
import os
import re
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
PW = "ui-pass-77!"
WEB = os.path.join(ROOT, "app", "web")


class AppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="app-cd512-")
        cls.fabric = os.path.join(cls.tmp, "fabric.db")
        cls.store = Store(cls.fabric)
        cls.store.con.execute(
            "INSERT INTO enterprise(id,name) VALUES(?,?)",
            (ENT, "MR"))
        cls.store.con.commit()
        auth.create_user(cls.store, "ui.admin", PW,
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

    def login(self):
        st, hdr, body = req(self.port, "POST", "/api/login",
                            {"username": "ui.admin",
                             "password": PW})
        self.assertEqual(st, 200, body)
        return hdr.get("Set-Cookie", "").split(";")[0]

    # ---- static structure ------------------------------------------------
    def test_01_pages_served(self):
        st, hdr, body = req(self.port, "GET", "/")
        self.assertEqual(st, 200)
        html = body.decode()
        for marker in ("view-login", "view-overview", "view-ask",
                       "view-sources", "view-quality", "view-audit",
                       'id="ask-form"'):
            self.assertIn(marker, html)
        self.assertIn("synthetic", html.lower())
        st, hdr, _ = req(self.port, "GET", "/assets/app.js")
        self.assertEqual(st, 200)
        self.assertIn("javascript", hdr["Content-Type"])
        st, hdr, _ = req(self.port, "GET", "/assets/app.css")
        self.assertEqual(st, 200)

    def test_02_csp_safe_structure(self):
        js = open(os.path.join(WEB, "app.js")).read()
        html = open(os.path.join(WEB, "index.html")).read()
        for banned in ("innerHTML", "eval(", "new Function",
                       "document.write"):
            self.assertNotIn(banned, js)
        self.assertNotIn("javascript:", html)
        self.assertNotIn("javascript:", js)
        # no inline event handlers, no inline script bodies
        self.assertIsNone(re.search(r"\son\w+\s*=", html))
        self.assertIsNone(
            re.search(r"<script(?![^>]*\bsrc=)[^>]*>[^<]+\S", html))
        self.assertIsNone(re.search(r'style\s*=\s*"', html))
        # every fetch is same-origin relative
        for m in re.findall(r'fetch\(\s*"([^"]+)"', js):
            self.assertTrue(m.startswith("/api/"), m)

    # ---- UI backend contracts -------------------------------------------
    def test_10_endpoints_the_ui_calls(self):
        cookie = self.login()
        for path in ("/api/session", "/api/overview",
                     "/api/status", "/api/quality"):
            st, _, body = req(self.port, "GET", path,
                              cookie=cookie)
            self.assertEqual(st, 200, f"{path}: {body[:120]}")
            self.assertIsInstance(jbody(body), dict)
        st, _, _ = req(self.port, "GET", "/api/documents",
                       cookie=cookie)
        self.assertEqual(st, 400)  # UI sends ?q=; server insists

    def test_11_documents_search_contract(self):
        cookie = self.login()
        st, _, body = req(self.port, "GET",
                          "/api/documents?q=policy", cookie=cookie)
        self.assertEqual(st, 200)
        j = jbody(body)
        self.assertIn("ok", j)

    def test_12_ask_envelope_keys_the_ui_renders(self):
        cookie = self.login()
        st, _, body = req(
            self.port, "POST", "/api/ask",
            {"question": "What is the total value of open orders"
                         " for ACME?", "session_id": "ui-x"},
            cookie=cookie)
        self.assertEqual(st, 200)
        a = jbody(body)["answer"]
        # the UI reads exactly these keys (with fallbacks); a rename
        # must update app.js in the same change
        self.assertIn("answer_status", a)
        self.assertIn("direct_answer", a)
        for k in ("facts", "calculations", "evidence_refs",
                  "limitations", "session_id"):
            self.assertIn(k, a)

    def test_13_html_response_carries_csp(self):
        st, hdr, _ = req(self.port, "GET", "/")
        self.assertEqual(st, 200)
        csp = hdr["Content-Security-Policy"]
        self.assertIn("default-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)


if __name__ == "__main__":
    unittest.main()
