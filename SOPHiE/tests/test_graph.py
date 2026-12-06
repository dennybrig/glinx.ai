"""SOP-013: bounded self-contained HTML graph tests."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from tests.base import PROJECT, REPORT, SophieTestCase
from sophie.reports.graph_html import render_graph_html
from sophie.storage.db import Store

BIN = PROJECT / "bin" / "sophie"


class GraphTestCase(SophieTestCase):
    def setUp(self):
        super().setUp()
        self.corpus = self.corpus_copy()
        self.db = self.ws / "k.db"
        env = dict(os.environ)
        env.pop("SOPHIE_MODE", None)
        p = subprocess.run(
            [str(BIN), "build", "--db", self.db, "--report", str(REPORT),
             "--corpus", self.corpus, "--json", "--quiet"],
            capture_output=True, text=True, timeout=180, env=env,
            cwd=str(PROJECT))
        assert p.returncode == 4, p.stdout[-200:] + p.stderr[-200:]


class TestGraph(GraphTestCase):
    def _strip_generated(self, text: str) -> str:
        return re.sub(r"generated \S+", "generated X", text)

    def test_deterministic_and_bounded(self):
        a = self.ws / "g1.html"
        b = self.ws / "g2.html"
        s1_store = Store(self.db)
        s2_store = Store(self.db)
        self.addCleanup(s1_store.close)
        self.addCleanup(s2_store.close)
        s1 = render_graph_html(s1_store, "SYN-MR", a, max_nodes=250)
        s2 = render_graph_html(s2_store, "SYN-MR", b, max_nodes=250)
        self.assertEqual(s1["nodes"], 250)
        self.assertTrue(s1["truncated_nodes"])
        self.assertEqual(self._strip_generated(a.read_text()),
                         self._strip_generated(b.read_text()),
                         "render not byte-deterministic")
        html = a.read_text()
        self.assertIn("<svg", html)
        self.assertNotIn("http://", html.replace("http://www.w3.org", ""))
        self.assertNotIn("https://", html)   # self-contained
        self.assertIn("STATIC EXPORT", html)
        self.assertIn("UNVERIFIED", html)

    def test_focus_entity_and_facts(self):
        out = self.ws / "g.html"
        store = Store(self.db)
        self.addCleanup(store.close)
        cid = store.con.execute(
            "SELECT id FROM entity WHERE enterprise_id='SYN-MR' AND"
            " etype='Customer' ORDER BY id LIMIT 1").fetchone()["id"]
        render_graph_html(store, "SYN-MR", out)
        html = out.read_text()
        self.assertIn("FOCUS".lower(), html.lower())
        self.assertIn("SYN-CLI-1000", html)

    def test_candidates_rendered_as_unverified(self):
        store = Store(self.db)
        ids = [r["id"] for r in store.con.execute(
            "SELECT id FROM entity WHERE enterprise_id='SYN-MR' AND"
            " etype='Customer' ORDER BY id LIMIT 2")]
        store.con.execute(
            "INSERT INTO entity_candidate(enterprise_id,entity_a,entity_b,"
            "basis,status,created_at) VALUES('SYN-MR',?,?,'test-basis',"
            "'candidate','now')", (ids[0], ids[1]))
        store.con.commit()
        out = self.ws / "g.html"
        s = render_graph_html(store, "SYN-MR", out)
        self.assertEqual(s["candidates"], 1)
        html = out.read_text()
        self.assertIn("identity CANDIDATE (unverified)", html)
        self.assertIn("test-basis", html)
        store.close()

    def test_untrusted_data_escaped(self):
        store = Store(self.db)
        cur = store.con.execute(
            "INSERT INTO entity(enterprise_id,etype,canonical_key,"
            "display_name) VALUES('SYN-MR','Customer','xss-key',"
            "'<script>alert(1)</script>')")
        store.con.commit()
        out = self.ws / "g.html"
        render_graph_html(store, "SYN-MR", out, max_nodes=2000)
        html = out.read_text()
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        store.close()

    def test_cli_graph_command(self):
        out = self.ws / "cli.html"
        env = dict(os.environ)
        env.pop("SOPHIE_MODE", None)
        p = subprocess.run(
            [str(BIN), "graph", "--db", self.db, "--out", str(out),
             "--json"], capture_output=True, text=True, timeout=120,
            env=env, cwd=str(PROJECT))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        d = json.loads(p.stdout)
        self.assertTrue(d["ok"] and out.exists())
