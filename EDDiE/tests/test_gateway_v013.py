"""EDD-033/EDD-037: gateway request validation, policy enforcement,
execution-spec construction, audit and result-exposure tests.

All tests use MockExecutor - no container runtime is involved, and no
test ever claims that mocking proves OS isolation (assignment rule:
mocked tests establish request/policy logic only).
"""
import copy
import json
import unittest
from pathlib import Path

from eddie.gateway import (ALLOWED_OPERATIONS, AuditLog, ExecutionSpec,
                           Gateway, GatewayError, MockExecutor,
                           Request, load_policy, validate_policy)

DIG = "sha256:" + "ab" * 32


def policy() -> dict:
    return {
        "policy_schema_version": 1,
        "gateway_version": 1,
        "datasets": {
            "acme-d": {
                "source": "/srv/eddie/src",
                "output": "/srv/eddie/out",
                "image": {"ref": "eddie-app", "digest": DIG},
                "run_user": {"uid": 10001, "gid": 10001},
                "limits": {"cpus": 4, "memory_mb": 2048,
                           "pids_limit": 256, "storage_mb": 10240},
                "key_reference": "/etc/eddie/keys/acme.key",
                "scope": "acme-mx",
                "result_exposure": "summary_only",
                "allowed_operations": sorted(ALLOWED_OPERATIONS),
            },
            "secretive-d": {
                "source": "/srv/eddie/src2",
                "output": "/srv/eddie/out2",
                "image": {"ref": "eddie-app", "digest": DIG},
                "run_user": {"uid": 10002, "gid": 10002},
                "limits": {"cpus": 2, "memory_mb": 1024,
                           "pids_limit": 128, "storage_mb": 5120},
                "key_reference": "/etc/eddie/keys/acme2.key",
                "scope": "acme-mx",
                "result_exposure": "full",
                "allowed_operations": ["status"],
            },
        },
        "agents": {
            "agent-1": {"allowed_datasets": ["acme-d"],
                        "allowed_operations": sorted(ALLOWED_OPERATIONS)},
            "agent-limited": {"allowed_datasets": ["acme-d"],
                              "allowed_operations": ["status"]},
        },
    }


def request(**over) -> dict:
    req = {"request_id": "req-1", "agent_id": "agent-1",
           "dataset_id": "acme-d", "operation": "discover.full",
           "options": {"report_formats": ["json"]}}
    req.update(over)
    return req


class TestRequestValidation(unittest.TestCase):
    def test_valid_request_parses(self):
        r = Request.parse(request())
        self.assertEqual(r.operation, "discover.full")

    def test_unknown_field_rejected(self):
        with self.assertRaises(GatewayError) as cm:
            Request.parse(request(extra_field="x"))
        self.assertEqual(cm.exception.code, "unknown_field")

    def test_host_authority_fields_rejected_by_name(self):
        for bad in ("image", "uid", "gid", "mounts", "cmd", "shell",
                    "env", "network", "privileged", "source", "path"):
            with self.subTest(field=bad):
                with self.assertRaises(GatewayError) as cm:
                    Request.parse(request(**{bad: "whatever"}))
                self.assertEqual(cm.exception.code, "forbidden_field")

    def test_nested_forbidden_field_rejected(self):
        with self.assertRaises(GatewayError) as cm:
            Request.parse(request(options={"report_formats": ["json"],
                                           "docker": {"privileged": 1}}))
        self.assertEqual(cm.exception.code, "forbidden_field")

    def test_path_like_values_rejected_in_tokens(self):
        for bad in ("/etc/passwd", "../../x", "a b", "x; rm -rf /"):
            with self.subTest(v=bad):
                with self.assertRaises(GatewayError):
                    Request.parse(request(dataset_id=bad))

    def test_bad_format_rejected(self):
        with self.assertRaises(GatewayError):
            Request.parse(request(options={"report_formats": ["exe"]}))

    def test_operation_allowlist(self):
        with self.assertRaises(GatewayError):
            Request.parse(request(operation="rm.rf.rf"))


class TestPolicyValidation(unittest.TestCase):
    def test_valid_policy(self):
        validate_policy(policy())

    def test_uid_zero_rejected(self):
        p = policy()
        p["datasets"]["acme-d"]["run_user"]["uid"] = 0
        with self.assertRaises(GatewayError) as cm:
            validate_policy(p)
        self.assertEqual(cm.exception.code, "policy_invalid")

    def test_mutable_tag_only_image_rejected(self):
        p = policy()
        p["datasets"]["acme-d"]["image"] = {"ref": "eddie:latest"}
        with self.assertRaises(GatewayError):
            validate_policy(p)

    def test_relative_or_traversal_paths_rejected(self):
        for bad in ("relative/src", "/srv/../etc"):
            p = policy()
            p["datasets"]["acme-d"]["source"] = bad
            with self.subTest(bad=bad), self.assertRaises(GatewayError):
                validate_policy(p)

    def test_source_output_overlap_rejected(self):
        p = policy()
        p["datasets"]["acme-d"]["output"] = "/srv/eddie/src/nested"
        with self.assertRaises(GatewayError):
            validate_policy(p)

    def test_default_scope_rejected(self):
        p = policy()
        p["datasets"]["acme-d"]["scope"] = "default-scope"
        with self.assertRaises(GatewayError):
            validate_policy(p)

    def test_key_under_source_rejected(self):
        p = policy()
        p["datasets"]["acme-d"]["key_reference"] = "/srv/eddie/src/k.key"
        with self.assertRaises(GatewayError):
            validate_policy(p)

    def test_agent_referencing_unknown_dataset_rejected(self):
        p = policy()
        p["agents"]["agent-1"]["allowed_datasets"] = ["ghost"]
        with self.assertRaises(GatewayError):
            validate_policy(p)

    def test_example_template_validates(self):
        load_policy(Path(__file__).resolve().parent.parent
                    / "ops" / "gateway_policy.example.json")


class TestAuthorization(unittest.TestCase):
    def setUp(self):
        self.gw = Gateway(policy())

    def test_authorized_happy_path(self):
        resp, spec = self.gw.evaluate(request())
        self.assertEqual(resp["decision"], "authorized")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.exposure, "summary_only")

    def test_unknown_agent_denied(self):
        resp, spec = self.gw.evaluate(request(agent_id="ghost"))
        self.assertEqual(resp["code"], "unauthorized_principal")
        self.assertIsNone(spec)

    def test_dataset_not_granted_denied(self):
        resp, spec = self.gw.evaluate(request(dataset_id="secretive-d"))
        self.assertEqual(resp["code"], "unauthorized_dataset")

    def test_operation_not_granted_denied(self):
        resp, spec = self.gw.evaluate(
            request(agent_id="agent-limited", operation="discover.full"))
        self.assertEqual(resp["code"], "operation_not_allowed")

    def test_dataset_operation_matrix(self):
        resp, _ = self.gw.evaluate(
            request(agent_id="agent-1", dataset_id="secretive-d"))
        self.assertEqual(resp["code"], "unauthorized_dataset")


class TestExecutionSpec(unittest.TestCase):
    def setUp(self):
        self.gw = Gateway(policy())
        _, self.spec = self.gw.evaluate(request())

    def test_argv_shape(self):
        argv = list(self.spec.argv)
        self.assertEqual(argv[:2], ["docker", "run"])
        for must in ("--read-only", "--cap-drop", "--network", "none",
                     "--security-opt", "no-new-privileges",
                     "--user", "10001:10001",
                     "/srv/eddie/src:/source:ro", "/srv/eddie/out:/output",
                     "/etc/eddie/keys/acme.key:/run/eddie/keys/pseudo.key:ro",
                     f"eddie-app@{DIG}", "--db", "/output/eddie.db",
                     "discover", "--source", "/source", "--full",
                     "--report-format", "json"):
            self.assertIn(must, argv)
        self.assertNotIn("--privileged", argv)
        self.assertNotIn("--cap-add", argv)

    def test_request_text_never_reaches_argv(self):
        # even a *legal* token value must not appear verbatim in argv
        resp, spec = self.gw.evaluate(
            request(request_id="INJECT_ME", agent_id="agent-1"))
        self.assertNotIn("INJECT_ME", " ".join(spec.argv))

    def test_resume_flag_only_for_allowed_ops(self):
        _, spec = self.gw.evaluate(request(options={
            "report_formats": ["json"], "resume": True}))
        self.assertIn("--resume", spec.argv)
        _, spec2 = self.gw.evaluate(request(
            operation="status", options={"resume": True}))
        self.assertNotIn("--resume", spec2.argv)

    def test_spec_rejects_root_uid(self):
        bad = ExecutionSpec(request_id="r", agent_id="a", dataset_id="d",
                            operation="status", image_digest=DIG,
                            argv=("docker", "run"), run_uid=0, run_gid=1,
                            limits={}, exposure="full")
        with self.assertRaises(GatewayError):
            bad.validate()

    def test_spec_rejects_drifted_argv(self):
        tampered = ExecutionSpec(
            request_id="r", agent_id="a", dataset_id="acme-d",
            operation="status", image_digest=DIG,
            argv=tuple(list(self.spec.argv) + ["--privileged"]),
            run_uid=10001, run_gid=10001, limits={}, exposure="full")
        with self.assertRaises(GatewayError):
            tampered.validate()

    def test_spec_rejects_socket_mount(self):
        argv = list(self.spec.argv)
        argv[argv.index("/srv/eddie/out:/output")] = "/var/run/docker.sock:/var/run/docker.sock"
        tampered = ExecutionSpec(
            request_id="r", agent_id="a", dataset_id="acme-d",
            operation="status", image_digest=DIG, argv=tuple(argv),
            run_uid=10001, run_gid=10001, limits={}, exposure="full")
        with self.assertRaises(GatewayError):
            tampered.validate()


class TestExecutionAndExposure(unittest.TestCase):
    def test_mock_execution_and_audit(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            audit = AuditLog(Path(td) / "audit.jsonl")
            ex = MockExecutor()
            gw = Gateway(policy(), executor=ex, audit=audit)
            resp = gw.handle(request())
            self.assertEqual(resp["execution"]["returncode"], 0)
            self.assertEqual(len(ex.calls), 1)
            # summary_only policy strips details
            self.assertEqual(resp["execution"]["result"]["exposure"],
                             "summary_only")
            lines = (Path(td) / "audit.jsonl").read_text().splitlines()
            self.assertEqual(len(lines), 2)  # authorization + execution
            ev = [json.loads(x) for x in lines]
            self.assertEqual(ev[0]["decision"], "authorized")
            self.assertNotIn("argv", ev[0])
            self.assertNotIn("/srv/eddie", lines[0] + lines[1])

    def test_no_executor_never_executes(self):
        ex = MockExecutor()
        gw = Gateway(policy(), executor=None)
        resp = gw.handle(request())
        self.assertEqual(resp["execution"]["status"], "not_executed")
        self.assertEqual(ex.calls, [])

    def test_full_exposure_dataset_passes_result(self):
        p = policy()
        p["agents"]["agent-1"]["allowed_datasets"].append("secretive-d")
        ex = MockExecutor()
        gw = Gateway(p, executor=ex)
        resp = gw.handle(request(dataset_id="secretive-d",
                                 operation="status"))
        self.assertEqual(resp["execution"]["result"]["status"],
                         "completed")
        self.assertNotIn("exposure", resp["execution"]["result"])


class TestBoundaryRunner(unittest.TestCase):
    """ops/run_readonly_docker.sh accepts ONLY a verified spec (EDD-037).
    On this host docker is blocked, so a valid spec must stop at the
    documented fail-closed daemon blocker - never at an agent-usable
    knob. No test here requires a working container runtime."""
    ROOT = Path(__file__).resolve().parent.parent
    RUNNER = ROOT / "ops" / "run_readonly_docker.sh"
    PY = ROOT / ".venv" / "bin" / "python"

    def _run(self, *args):
        import subprocess
        return subprocess.run(["bash", str(self.RUNNER), *args],
                              capture_output=True, text=True, timeout=60)

    def _render_spec(self, td: Path) -> Path:
        from eddie.gateway import Gateway
        gw = Gateway(policy())
        # re-point the dataset at real temp dirs so preflight passes
        gw.policy["datasets"]["acme-d"]["source"] = str(td / "src")
        gw.policy["datasets"]["acme-d"]["output"] = str(td / "out")
        (td / "src").mkdir()
        (td / "out").mkdir()
        _, spec = gw.evaluate(request())
        import json
        p = td / "spec.json"
        p.write_text(json.dumps({"spec_digest": spec.digest(),
                                 "spec": dataclass_dict(spec)}))
        return p

    def test_no_arguments_refused(self):
        r = self._run()
        self.assertEqual(r.returncode, 3)
        self.assertIn("--spec", r.stderr)

    def test_positional_paths_refused(self):
        r = self._run("/etc", "/tmp")
        self.assertEqual(r.returncode, 3)
        self.assertIn("not accepted", r.stderr)

    def test_trailing_command_refused(self):
        r = self._run("--spec", "/nonexistent.json", "--", "rm", "-rf", "/")
        self.assertEqual(r.returncode, 3)

    def test_tampered_spec_refused(self):
        import json, tempfile
        with tempfile.TemporaryDirectory() as td:
            p = self._render_spec(Path(td))
            doc = json.loads(p.read_text())
            doc["spec"]["run_uid"] = 0  # escalate to root
            p.write_text(json.dumps(doc))
            r = self._run("--spec", str(p))
            self.assertEqual(r.returncode, 3)
            self.assertIn("digest", r.stderr)

    def test_valid_spec_fails_closed_at_daemon_not_at_knobs(self):
        import os
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            p = self._render_spec(Path(td))
            with patch.dict(os.environ, {"DOCKER_HOST": f"unix://{td}/unavailable.sock",
                                         "DOCKER_CONTEXT": ""}):
                r = self._run("--spec", str(p))
            # fail closed (exit 3) either at docker CLI absence or the
            # documented daemon blocker; must NOT be a usage error and
            # must NOT launch anything else
            self.assertEqual(r.returncode, 3)
            self.assertTrue("docker" in r.stderr.lower(),
                            f"unexpected refusal: {r.stderr}")


def dataclass_dict(spec):
    import dataclasses
    d = dataclasses.asdict(spec)
    d["argv"] = list(d["argv"])
    return d


if __name__ == "__main__":
    unittest.main()
