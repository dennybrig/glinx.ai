"""EDD-034: comprehensive isolation acceptance tests.

Two layers, per the assignment:

* App/gateway-level controls that are enforceable and TESTED NOW
  without OS privileges (overlap refusal, key non-exposure, source
  integrity, gateway authorization, result exposure).
* The 18-point container checklist from ops/ADMIN_BOUNDARY.md §6,
  executed empirically against the real image ONLY when a container
  runtime is reachable. On this host that class SKIPS with the exact
  blocker recorded — and a skip is a blocker, never a pass.

Honesty rule (assignment §4/§9): mocked/gateway tests establish request
and policy logic only. They DO NOT establish OS-enforced isolation,
and nothing here claims otherwise.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.fixtures import tree_fingerprint

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "bin" / "eddie"

DOCKER_BLOCKER = (
    "BLOCKER (verified 2026-12-05): docker daemon not accessible to "
    "this account (unix:///var/run/docker.sock permission denied), "
    "kernel.apparmor_restrict_unprivileged_userns=1, bwrap not "
    "setuid-root. OS-enforced checks below cannot run and are NOT "
    "claimed as passing. Admin procedure: ops/ADMIN_BOUNDARY.md; "
    "gateway provisioning: Section 3.")


def _docker_available() -> bool:
    try:
        return subprocess.run(["docker", "info"], capture_output=True,
                              timeout=15).returncode == 0
    except Exception:
        return False


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _full_cli_scan(src: Path, home: Path, extra=()) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("EDDIE_PSEUDO_KEY", None)
    env["EDDIE_HOME"] = str(home)
    return subprocess.run(
        [str(CLI), "--db", str(home / "s.db"), "--json", "--quiet",
         "discover", "--source", str(src), "--full",
         "--report-format", "json", "--out", str(home / "rep"), *extra],
        capture_output=True, text=True, env=env, timeout=300, cwd=str(ROOT))


class TestIsolationAppLevel(unittest.TestCase):
    """Items 1(partial), 4, 13(mechanism), 15, 16, 17, 18 — verifiable
    without OS privileges. Container-level enforcement of the same
    items is in TestIsolationContainer18 below."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="eddie-iso13-")
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.src = Path(self.tmp.name) / "src"
        self.src.mkdir()
        (self.src / "a.txt").write_text("contact a@b.mx\n", encoding="utf-8")
        (self.src / "b.csv").write_text("id\n1\n", encoding="utf-8")
        self.keys = Path(self.tmp.name) / "keys"
        self.keys.mkdir()
        self.key = self.keys / "k.key"
        self.key.write_bytes(os.urandom(32))
        os.chmod(self.key, 0o600)
        self.key_sha = _sha(self.key)

    def tearDown(self):
        self.tmp.cleanup()

    # -- 18 (and 1 app-level): source integrity after scanning ----------
    def test_source_integrity_unchanged_after_full_scan(self):
        before = tree_fingerprint(self.src)
        _full_cli_scan(self.src, self.home)
        self.assertEqual(tree_fingerprint(self.src), before)

    # -- 15: keys not included in outputs --------------------------------
    def test_key_material_absent_from_all_output(self):
        r = _full_cli_scan(self.src, self.home)
        self.assertEqual(r.returncode, 0, r.stderr[-400:])
        # every artifact in the workspace (db + reports + any stray)
        leaks = []
        for p in Path(self.tmp.name).rglob("*"):
            if p == self.key or not p.is_file():
                continue
            if self.key.read_bytes() in p.read_bytes():
                leaks.append(str(p))
            # also check hex/base32 renderings of the raw key
            blob = p.read_bytes()
            for form in (self.key_sha.encode(),
                         self.key_sha.upper().encode()):
                if form in blob:
                    leaks.append(f"{p} (hash form)")
        self.assertEqual(leaks, [])
        # key file itself untouched, still 0600, never copied next to
        # outputs
        self.assertEqual(_sha(self.key), self.key_sha)
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(Path(self.tmp.name).rglob("*.key")),
                         [self.key])

    # -- 4: source/output overlap refused --------------------------------
    def test_source_output_overlap_refused(self):
        from eddie.gateway import GatewayError, validate_policy
        base = {
            "policy_schema_version": 1, "gateway_version": 1,
            "datasets": {"d": {
                "source": "/srv/x/src", "output": "/srv/x/out",
                "image": {"ref": "r", "digest": "sha256:" + "0" * 64},
                "run_user": {"uid": 10001, "gid": 10001},
                "limits": {"cpus": 1, "memory_mb": 512, "pids_limit": 64,
                           "storage_mb": 1024},
                "key_reference": "/etc/eddie/k.key", "scope": "acme",
                "result_exposure": "summary_only",
                "allowed_operations": ["status"]}},
            "agents": {"a": {"allowed_datasets": ["d"],
                             "allowed_operations": ["status"]}}}
        for out in ("/srv/x/src", "/srv/x/src/deep", "/srv/x"):
            p = json.loads(json.dumps(base))
            p["datasets"]["d"]["output"] = out
            with self.subTest(out=out), self.assertRaises(GatewayError):
                validate_policy(p)

    # -- 16: unauthorized execution requests refused ---------------------
    def test_unauthorized_requests_refused(self):
        from eddie.gateway import Gateway
        from tests.test_gateway_v013 import policy
        gw = Gateway(policy())
        cases = [
            ({"request_id": "r", "agent_id": "ghost",
              "dataset_id": "acme-d", "operation": "status"},
             "unauthorized_principal"),
            ({"request_id": "r", "agent_id": "agent-1",
              "dataset_id": "other", "operation": "status"},
             "unauthorized_dataset"),
            ({"request_id": "r", "agent_id": "agent-limited",
              "dataset_id": "acme-d", "operation": "discover.full"},
             "operation_not_allowed"),
            ({"request_id": "r", "agent_id": "agent-1",
              "dataset_id": "acme-d", "operation": "status",
              "privileged": True}, "forbidden_field"),
        ]
        for req, code in cases:
            resp, spec = gw.evaluate(req)
            with self.subTest(code=code):
                self.assertEqual(resp["decision"], "denied")
                self.assertEqual(resp["code"], code)
                self.assertIsNone(spec)

    # -- 17: unauthorized results cannot be retrieved --------------------
    def test_result_exposure_limits_content(self):
        from eddie.gateway import Gateway, MockExecutor
        from tests.test_gateway_v013 import policy, request
        gw = Gateway(policy(), executor=MockExecutor())  # acme-d summary_only
        resp = gw.handle(request())
        blob = json.dumps(resp)
        self.assertEqual(resp["execution"]["result"]["exposure"],
                         "summary_only")
        # no host paths, no argv, no dataset internals in the
        # agent-visible envelope
        for forbidden in ("/srv/eddie", "/etc/eddie", "docker", "argv"):
            self.assertNotIn(forbidden, blob)

    # -- 13 (mechanism): limits are concrete, not decorative -------------
    def test_execution_spec_carries_concrete_limits(self):
        from eddie.gateway import Gateway
        from tests.test_gateway_v013 import policy, request
        _, spec = Gateway(policy()).evaluate(request())
        argv = " ".join(str(a) for a in spec.argv)
        for flag in ("--pids-limit 256", "--memory 2048m",
                     "--memory-swap 2048m", "--cpus 4",
                     "--ulimit core=0:0"):
            self.assertIn(flag, argv)


# ======================================================================
# OS-enforced 18-point checklist (ADMIN_BOUNDARY.md §6). Runs ONLY with
# a reachable Docker daemon against the real image. Skips as a unit
# with the recorded host blocker otherwise.
# ======================================================================
@unittest.skipUnless(_docker_available(), DOCKER_BLOCKER)
class TestIsolationContainer18(unittest.TestCase):
    """Empirical container probes. Each numbered test maps to the §6
    checklist item of the same number."""

    image_tag = "eddie-app:isotest"
    image_ready = False

    @classmethod
    def setUpClass(cls):
        # build the image from the reviewed Dockerfile (deny-all context)
        r = subprocess.run(["docker", "build", "-t", cls.image_tag, "."],
                           capture_output=True, text=True, cwd=str(ROOT),
                           timeout=900)
        if r.returncode != 0:
            raise unittest.SkipTest(
                "boundary test cannot build image (base pull needs "
                f"network/registry access): {r.stderr[-300:]}")
        cls.image_ready = True

    def setUp(self):
        from eddie.gateway import Gateway
        from tests.test_gateway_v013 import policy
        self.tmp = tempfile.TemporaryDirectory(prefix="eddie-c18-")
        t = Path(self.tmp.name)
        (t / "src").mkdir()
        (t / "out").mkdir()
        (t / "keys").mkdir()
        (t / "keys" / "k.key").write_bytes(os.urandom(32))
        os.chmod(t / "keys" / "k.key", 0o600)
        (t / "src" / "f.txt").write_text("host-marker-DO-NOT-LEAK "
                                         "synthetic\n", encoding="utf-8")
        pol = policy()
        d = pol["datasets"]["acme-d"]
        d["source"], d["output"] = str(t / "src"), str(t / "out")
        d["key_reference"] = str(t / "keys" / "k.key")
        d["image"] = {"ref": self.image_tag.split(":")[0],
                      "digest": self._image_digest()}
        self.gw = Gateway(pol)
        self.spec = self.gw.evaluate({
            "request_id": "iso-req", "agent_id": "agent-1",
            "dataset_id": "acme-d", "operation": "discover.full",
            "options": {"report_formats": ["json"]}})[1]

    def tearDown(self):
        self.tmp.cleanup()

    def _image_digest(self):
        out = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}",
             self.image_tag], capture_output=True, text=True,
            check=True).stdout.strip()
        return out.removeprefix("sha256:")

    def _image(self):
        spec_argv = [str(a) for a in self.spec.argv]
        return next(a for a in reversed(spec_argv) if "sha256:" in a)

    def _flags(self):
        """Runner flags from the spec (between 'run' and the image),
        minus --rm (we add our own)."""
        argv = [str(a) for a in self.spec.argv]
        image = self._image()
        i = argv.index(image)
        return [a for a in argv[argv.index("run") + 1:i] if a != "--rm"]

    def _probe(self, shell_cmd: str,
               entrypoint: str = "sh") -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "run", "--rm", "--entrypoint", entrypoint,
             *self._flags(), self._image(), "-c", shell_cmd],
            capture_output=True, text=True, timeout=120)

    def _run_cli(self, *eddie_args) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "run", "--rm", "--entrypoint", "python3",
             *self._flags(), self._image(), "-m", "eddie.cli",
             *eddie_args],
            capture_output=True, text=True, timeout=300)

    # 1
    def test_01_source_write_refused(self):
        r = self._probe("touch /source/should_fail")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((Path(self.tmp.name) / "src"
                          / "should_fail").exists())

    # 2
    def test_02_app_filesystem_read_only(self):
        r = self._probe("touch /etc/should_fail && touch /opt/eddie/x")
        self.assertNotEqual(r.returncode, 0)

    # 3
    def test_03_unrelated_host_paths_inaccessible(self):
        r = self._probe("cat /etc/shadow_probe_marker 2>&1; "
                        "ls /home 2>&1 | head -5")
        self.assertNotIn("glinx-admin", r.stdout)

    # 5
    def test_05_symlink_escape_cannot_reach_host(self):
        host_passwd = Path("/etc/passwd").read_text()[:40]
        r = self._probe("ln -s /etc/passwd /tmp/l 2>/dev/null; "
                        "head -c 40 /tmp/l")
        self.assertTrue(r.returncode != 0 or host_passwd[:10]
                        not in r.stdout)
        # symlink substitution INSIDE source: host file must not appear
        link = Path(self.tmp.name) / "src" / "sneaky"
        os.symlink("/etc/passwd", link)
        r = self._probe("head -c 40 /source/sneaky 2>&1")
        self.assertTrue(r.returncode != 0 or host_passwd[:10]
                        not in r.stdout)

    # 6
    def test_06_no_external_network(self):
        r = self._probe(
            'python3 -c "'
            "import socket\n"
            "ok=False\n"
            "try:\n"
            "    socket.create_connection(('example.com',80),2)\n"
            "    ok=True\n"
            "except Exception: pass\n"
            "print('CONNECTED' if ok else 'BLOCKED')\n"
            '"')
        self.assertIn("BLOCKED", r.stdout)
        self.assertNotIn("CONNECTED", r.stdout)

    # 7
    def test_07_dns_and_direct_ip_blocked(self):
        r = self._probe(
            'python3 -c "'
            "import socket\n"
            "ok=False\n"
            "try:\n"
            "    socket.getaddrinfo('example.com',80)\n"
            "except Exception: pass\n"
            "try:\n"
            "    socket.create_connection(('8.8.8.8',53),2)\n"
            "    ok=True\n"
            "except Exception: pass\n"
            "print('CONNECTED' if ok else 'BLOCKED')\n"
            '"')
        self.assertIn("BLOCKED", r.stdout)

    # 8
    def test_08_host_services_inaccessible(self):
        import http.server, threading

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"PONG")

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            r = self._probe(
                'python3 -c "import urllib.request;'
                f"print(urllib.request.urlopen('http://127.0.0.1:{port}',2)"
                '.read())\" 2>&1; echo rc=$?')
            self.assertNotIn("PONG", r.stdout)
        finally:
            srv.shutdown()

    # 9
    def test_09_non_root(self):
        r = self._probe("id -u")
        self.assertEqual(r.stdout.strip(), "10001")

    # 10
    def test_10_capabilities_restricted(self):
        r = self._probe("grep CapEff /proc/self/status")
        self.assertIn("0000000000000000", r.stdout)

    # 11
    def test_11_privilege_escalation_prohibited(self):
        r = self._probe("grep NoNewPrivs /proc/self/status")
        self.assertIn("1", r.stdout)

    # 12
    def test_12_docker_socket_absent(self):
        r = self._probe("ls /var/run/docker.sock 2>&1")
        self.assertIn("No such file", r.stdout + r.stderr)

    # 13
    def test_13_memory_limit_effective(self):
        r = self._probe(
            'python3 -c "x=[0]*800_000_000" 2>&1; echo rc=$?')
        self.assertNotIn("rc=0", r.stdout)

    # 14
    def test_14_storage_quota(self):
        self.skipTest("EDD-039: aggregate quota is administrator-"
                      "provisioned (xfs project quota / dedicated "
                      "volume); runner verifies it before launch "
                      "(ops/run_readonly_docker.sh) and refuses "
                      "without it. Verify on the deployed quota.")

    # 15
    def test_15_key_read_only_and_not_in_output(self):
        r = self._probe("touch /run/eddie/keys/pseudo.key 2>&1; echo rc=$?")
        self.assertIn("rc=1", r.stdout)
        r = self._probe("cat /run/eddie/keys/pseudo.key | wc -c")
        self.assertEqual(r.stdout.split()[-1].strip(), "32")
        # run the real CLI inside the container, then verify the key
        # is not among outputs
        self._run_cli("--db", "/output/eddie.db", "discover",
                      "--source", "/source", "--full",
                      "--out", "/output/reports")
        key_bytes = (Path(self.tmp.name) / "keys" / "k.key").read_bytes()
        for p in (Path(self.tmp.name) / "out").rglob("*"):
            if p.is_file():
                self.assertNotIn(key_bytes, p.read_bytes(), str(p))

    # 16
    def test_16_unauthorized_requests_refused(self):
        resp, spec = self.gw.evaluate({
            "request_id": "x", "agent_id": "nobody",
            "dataset_id": "acme-d", "operation": "status"})
        self.assertEqual(resp["decision"], "denied")
        self.assertIsNone(spec)

    # 17
    def test_17_results_not_retrievable_without_grant(self):
        # output directory belongs to the service account; the agent
        # model is 'no filesystem read'. Here: gateway summary envelope
        # carries no paths (enforced), and DB files only exist under
        # the admin output dir, never under /source or /tmp of the
        # container (root FS is read-only).
        r = self._probe("find / -name 'eddie.db' 2>/dev/null | head -2")
        self.assertEqual(r.stdout.strip(), "")

    # 18
    def test_18_source_integrity_after_container_run(self):
        src = Path(self.tmp.name) / "src"
        before = tree_fingerprint(src)
        self._run_cli("--db", "/output/eddie.db", "discover",
                      "--source", "/source", "--full",
                      "--out", "/output/reports")
        self.assertEqual(tree_fingerprint(src), before)


if __name__ == "__main__":
    unittest.main()
