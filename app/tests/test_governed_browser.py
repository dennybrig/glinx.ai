"""Signed-in HTTP and Chromium tests with an explicitly scripted local transport."""

import json
import os
import queue
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from test_gateway_cd511 import gw, req, jbody
from test_governed_knowledge import ROOT, publish_manifest, Store, auth

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


class ScriptedEndpoint:
    def __init__(self):
        self.actions = queue.Queue()
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.path != "/v1/chat/completions":
                    return self.send_error(404)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                try:
                    action = outer.actions.get_nowait()
                except queue.Empty:
                    return self.send_error(503)
                if callable(action):
                    action = action(body["messages"])
                packet = json.dumps(
                    {
                        "id": "dev-script",
                        "model": "scripted-transport",
                        "choices": [{"delta": {"content": json.dumps(action)}}],
                    }
                )
                data = ("data: " + packet + "\n\ndata: [DONE]\n\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def script(self, *actions):
        for action in actions:
            self.actions.put(action)

    def close(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


RANK = {
    "op": "query",
    "dataset": "orders",
    "rank": {"field": "entered_at", "direction": "desc"},
    "limit": 1,
}
DATED = {**RANK, "rank": {"field": "order_date", "direction": "desc"}}
ANSWER = {"op": "answer", "use": [0], "language": "en"}


class BrowserPathTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.fabric = self.base / "fabric.db"
        self.files = self.base / "sierra"
        shutil.copytree(ROOT / "SOPHiE/synthetic/registers/sierra", self.files)
        self.manifest = self.files / "manifest.json"
        publish_manifest(self.fabric, self.manifest)
        publish_manifest(
            self.fabric, ROOT / "SOPHiE/synthetic/registers/harbor/manifest.json"
        )
        self.model = ScriptedEndpoint()
        self.addCleanup(self.model.close)
        self.pw = "local-fixture-only-42"
        self.store = Store(self.fabric)
        self.addCleanup(self.store.close)
        for name, role in [
            ("analyst", "business_analyst"),
            ("viewer", "read_only_viewer"),
            ("steward", "enterprise_admin"),
        ]:
            auth.create_user(
                self.store,
                name,
                self.pw,
                grant=[("SYN-SIERRA", role), ("SYN-HARBOR", role)],
            )
        env = {
            "EVA_LOCAL_LLM_BASE_URL": f"http://127.0.0.1:{self.model.port}/v1",
            "EVA_LOCAL_LLM_MODEL": "scripted-transport",
            "EVA_LOCAL_LLM_TIMEOUT_S": "3",
        }
        self.patch = patch.dict(os.environ, env)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.srv, thread = gw.start(str(self.fabric), 0)
        self.port = self.srv.server_port
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def login(self, user):
        code, hdr, _ = req(
            self.port, "POST", "/api/login", {"username": user, "password": self.pw}
        )
        self.assertEqual(code, 200)
        return hdr["Set-Cookie"].split(";")[0]

    def ask(self, cookie, q, ent="SYN-SIERRA"):
        code, _, body = req(
            self.port,
            "POST",
            "/api/ask",
            {"question": q, "session_id": "conversation", "enterprise": ent},
            cookie=cookie,
        )
        self.assertEqual(code, 200, body)
        return jbody(body)["answer"]

    def get(self, cookie, path, **params):
        code, _, body = req(
            self.port,
            "GET",
            path + "?" + urlencode(dict(enterprise="SYN-SIERRA", **params)),
            cookie=cookie,
        )
        return code, jbody(body).get("data")

    def test_context_evidence_update_and_revoke(self):
        ck = self.login("analyst")
        reader = self.login("viewer")
        self.model.script(RANK, ANSWER)
        a = self.ask(ck, "What was the last purchase order entered?")
        self.assertEqual(a["answer_status"], "answered")
        self.assertIn("P-623", a["direct_answer"])
        order_ref, proof = [r["ref"] for r in a["evidence_refs"]]
        self.assertTrue(self.get(ck, "/api/evidence", ref=proof)[1]["verified"])
        self.assertEqual(self.get(reader, "/api/evidence", ref=order_ref)[0], 404)

        def related(messages):
            ctx = json.loads(messages[1]["content"])
            (ref,) = ctx["history"][0]["records"]
            return {"op": "related", "dataset": "reports", "ref": ref["ref"]}

        self.model.script(related, ANSWER)
        a = self.ask(ck, "Which supplier was it, and what did they report?")
        self.assertIn("Loma", a["direct_answer"])
        self.assertIn("sellos", a["direct_answer"])
        note = a["evidence_refs"][0]["ref"]
        self.assertEqual(
            self.get(ck, "/api/evidence", ref=note)[1]["locator"], "loma.md#passage=1"
        )
        self.assertEqual(self.get(reader, "/api/evidence", ref=note)[0], 404)
        self.assertEqual(
            self.get(reader, "/api/history", session_id="conversation")[1], []
        )

        self.model.script(RANK, ANSWER)
        limited = self.ask(reader, "Latest known entry time?")
        self.assertEqual(
            [r["order_id"] for r in limited["facts"][0]["rows"]], ["P-338", "P-406"]
        )
        self.assertNotIn(
            "reports",
            json.loads(self.model.requests[-1]["messages"][1]["content"])["catalog"],
        )

        spec = json.loads(self.manifest.read_text())
        spec["sources"][-1]["roles"] = []
        self.manifest.write_text(json.dumps(spec))
        p = self.files / "supplement/journal.csv"
        p.write_text(
            p.read_text().replace(
                "2026-02-12T16:30:00-06:00", "2026-01-30T16:30:00-06:00"
            )
        )
        publish_manifest(self.fabric, self.manifest)
        count = self.store.con.execute(
            "SELECT COUNT(*) FROM governed_record"
        ).fetchone()[0]
        publish_manifest(self.fabric, self.manifest)
        self.assertEqual(
            self.store.con.execute("SELECT COUNT(*) FROM governed_record").fetchone()[
                0
            ],
            count,
        )
        self.assertEqual(self.get(ck, "/api/history", session_id="conversation")[1], [])
        for old in [note, order_ref, proof]:
            self.assertEqual(self.get(ck, "/api/evidence", ref=old)[0], 404)
        self.model.script(RANK, ANSWER)
        new = self.ask(ck, "Latest entered order?")
        self.assertEqual(
            [r["order_id"] for r in new["facts"][0]["rows"]], ["P-338", "P-406"]
        )
        self.assertEqual(
            json.loads(self.model.requests[-1]["messages"][1]["content"])["history"], []
        )

    def test_order_date_only_and_disconnected_model(self):
        ck = self.login("viewer")
        self.model.script(
            DATED,
            dict(
                ANSWER,
                language="es",
                missing={"dataset": "orders", "field": "entered_at"},
            ),
        )
        a = self.ask(ck, "¿Cuál fue la última orden registrada?", "SYN-HARBOR")
        self.assertEqual(a["answer_status"], "insufficient_evidence")
        self.assertIn("entered at", a["direct_answer"])
        self.assertEqual(
            [r["order_id"] for r in a["facts"][0]["rows"]], ["HB-40", "HB-54"]
        )
        self.model.close()
        self.assertEqual(
            self.ask(ck, "Try another question")["answer_status"],
            "inference_unavailable",
        )

    def test_change_during_reasoning_discards_inflight_answer(self):
        ck = self.login("analyst")

        def revoke(messages):
            spec = json.loads(self.manifest.read_text())
            spec["sources"][1]["roles"] = []
            self.manifest.write_text(json.dumps(spec))
            publish_manifest(self.fabric, self.manifest)
            return ANSWER

        self.model.script(RANK, revoke)
        a = self.ask(ck, "Newest entry?")
        self.assertEqual((a["answer_status"], a["facts"]), ("scope_changed", []))
        self.assertNotIn("P-623", json.dumps(a))
        self.assertEqual(self.get(ck, "/api/history")[1], [])

    def test_steward_can_suspend_and_resume_a_source(self):
        steward, analyst, viewer = [
            self.login(user) for user in ("steward", "analyst", "viewer")
        ]

        def control(cookie, state):
            return req(
                self.port,
                "POST",
                "/api/setup/source",
                {
                    "enterprise": "SYN-SIERRA",
                    "source_id": "quality",
                    "suspended": state,
                    "reason": "Synthetic access review",
                },
                cookie=cookie,
            )[0]

        self.assertEqual(control(viewer, True), 403)
        self.assertEqual(self.get(analyst, "/api/setup")[0], 403)
        self.assertEqual(control(steward, True), 200)
        self.assertEqual(control(steward, True), 200)
        publish_manifest(self.fabric, self.manifest)
        self.assertNotIn("reports", self.get(analyst, "/api/catalog")[1]["datasets"])
        suspended = self.get(steward, "/api/setup")[1]["sources"][0]
        self.assertEqual((suspended["state"], suspended["files"]), ("suspended", []))
        self.assertEqual(control(steward, False), 200)
        self.assertIn("reports", self.get(analyst, "/api/catalog")[1]["datasets"])
        self.assertEqual(
            self.store.con.execute(
                "SELECT COUNT(*) FROM governed_control_event"
            ).fetchone()[0],
            2,
        )

    def test_call_budget_and_transport_deadline(self):
        ck = self.login("analyst")
        self.model.script(*[{"op": "unknown"} for _ in range(7)])
        a = self.ask(ck, "Find a supported answer")
        self.assertEqual(
            (a["answer_status"], len(self.model.requests)), ("inconclusive", 7)
        )

        def slow(messages):
            time.sleep(2)
            return ANSWER

        self.model.script(slow)
        self.srv.cfg.ask_timeout = 1
        started = time.monotonic()
        a = self.ask(ck, "Count purchases")
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(a["answer_status"], "inference_unavailable")
        self.assertEqual(self.get(ck, "/api/history")[1], [])

    @unittest.skipUnless(
        sync_playwright and shutil.which("chromium"), "requires Playwright and Chromium"
    )
    def test_chromium_conversation(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=shutil.which("chromium"), headless=True
            )
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{self.port}/")
            page.locator("#login-user").fill("steward")
            page.locator("#login-pass").fill(self.pw)
            page.locator("#login-btn").click()
            page.locator("#enterprise-select").select_option("SYN-SIERRA")

            def ask(text):
                page.locator("#ask-input").fill(text)
                page.locator("#ask-form button").click()

            self.model.script(RANK, ANSWER)
            ask("What was the last purchase order entered?")
            page.get_by_role("button", name="P-623", exact=True).click()
            page.locator("#evidence-dialog").get_by_text(
                "journal.csv#record=2"
            ).wait_for()
            page.locator("#close-evidence").click()
            self.model.script(
                lambda ms: {
                    "op": "related",
                    "dataset": "reports",
                    "ref": json.loads(ms[1]["content"])["history"][-1]["records"][0][
                        "ref"
                    ],
                },
                ANSWER,
            )
            ask("Which supplier was it, and what did they report?")
            page.get_by_role("button", name="S-Q1/1", exact=True).click()
            page.locator("#evidence-dialog").get_by_text("loma.md#passage=1").wait_for()
            page.locator("#close-evidence").click()
            page.reload()
            page.get_by_role("button", name="S-Q1/1", exact=True).wait_for()
            page.locator('[data-view="map"]').click()
            page.locator("#map-body .map-edge").first.wait_for()
            page.locator("#map-body .map-edge").get_by_role(
                "button", name="reports · S-Q1/1", exact=True
            ).click()
            page.locator("#evidence-dialog").get_by_text("loma.md#passage=1").wait_for()
            page.locator("#close-evidence").click()
            page.locator('[data-view="discovery"]').click()
            page.locator("#discovery-body").get_by_text(
                "Purchasing register"
            ).wait_for()
            page.locator('[data-view="setup"]').click()
            page.get_by_text("Gateway host", exact=True).wait_for()
            quality = page.locator("#setup-body details").filter(
                has_text="Supplier quality notes"
            )
            quality.locator("summary").click()
            quality.get_by_text("loma.md", exact=True).wait_for()
            quality.get_by_label("Reason for access change").fill(
                "Pause quality note access"
            )
            quality.get_by_role("button", name="Suspend source").click()
            page.locator("#setup-body").get_by_text("suspended", exact=True).wait_for()
            page.locator('[data-view="ask"]').click()
            page.get_by_text(
                "Start a conversation with a question about your sources."
            ).wait_for()
            self.assertNotIn("sellos", page.locator("#chat").text_content())
            page.locator("#logout-btn").click()
            page.locator("#login-user").fill("viewer")
            page.locator("#login-pass").fill(self.pw)
            page.locator("#login-btn").click()
            page.locator("#enterprise-select").select_option("SYN-SIERRA")
            self.model.script(RANK, ANSWER)
            ask("What is the latest known entry I can see?")
            page.get_by_role("button", name="P-338", exact=True).wait_for()
            page.get_by_role("button", name="P-406", exact=True).wait_for()
            self.assertNotIn("P-623", page.locator("#chat").text_content())
            page.locator('[data-view="ask"]').click()
            self.model.close()
            ask("Which supplier came first?")
            page.locator("#chat").get_by_text(
                "inference_unavailable", exact=True
            ).wait_for()
            page.set_viewport_size({"width": 390, "height": 844})
            self.assertTrue(
                page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            )
            page.locator("#logout-btn").click()
            page.locator("#login-btn").wait_for()
            self.assertNotIn("P-623", page.locator("body").text_content())
            self.assertEqual(errors, [])
            browser.close()
