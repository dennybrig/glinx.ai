"""EDDiE execution gateway (EDD-033 + EDD-037).

An unprivileged, testable interface through which GLINX agents request
APPROVED EDDiE operations. The gateway holds NO host-security authority
of its own and grants none to agents:

  * requests are small, structured documents - dataset identifiers from
    an administrator-maintained catalog, never filesystem paths, never
    commands, never Docker arguments;
  * every field outside the allowlist is REJECTED (unknown_field),
    including anything that smells like host authority (image, uid,
    gid, mounts, cmd, shell, env, network, privileged, limits);
  * the execution specification is built EXCLUSIVELY from the
    administrator-owned policy file: immutable image digest, execution
    identity (uid/gid, never 0), mounts (source read-only, dedicated
    output, key file read-only), enterprise scope, resource limits;
  * requests can only select an operation among the dataset's allowed
    operations; argv is a fixed mapping - user text never reaches it
    (injection-safe by construction, no shell anywhere);
  * every evaluation is written to an append-only audit log carrying
    no secrets and no source content;
  * result exposure is policy-controlled (summary_only | full).

Trust model (see ops/ADMIN_BOUNDARY.md): the policy file, this code,
the audit log and the runner script must be owned by the administrator
account and read-only to the agent account. The gateway never installs
or activates privileged services; the Docker daemon access belongs to
whatever service identity the administrator provisions, not to agents.

Scaffold executors:
  MockExecutor      - deterministic canned results; the default. Used by
                      all tests. Proves request/policy/spec/audit logic
                      without any container runtime.
  SubprocessExecutor- passes the validated argv list straight to
                      subprocess (NO shell). Instantiated only when an
                      administrator wires it; refused by default here.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import subprocess  # nosec B404: list argv, never shell; scaffold only
import time
from dataclasses import dataclass, field
from pathlib import Path

GATEWAY_VERSION = 1
POLICY_SCHEMA_VERSION = 1

SAFE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SCOPE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")

ALLOWED_OPERATIONS = frozenset(
    {"discover.full", "discover.incremental", "status", "report"})
ALLOWED_FORMATS = frozenset({"json", "csv", "markdown", "html", "all"})
DEFAULT_REPORT_FORMATS = ("json",)

# any request field (at any nesting depth) matching these is refused
FORBIDDEN_KEYS = frozenset({
    "image", "image_id", "docker", "dockerfile", "uid", "gid", "user",
    "mount", "mounts", "volume", "volumes", "cmd", "command", "argv",
    "shell", "script", "env", "environment", "network", "privileged",
    "capabilities", "cap_add", "cap_drop", "limits", "resources",
    "path", "paths", "source", "output", "dest", "destination",
    "key", "key_file", "api_key", "token", "secret",
})


class GatewayError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ------------------------------------------------------------------ request
@dataclass(frozen=True)
class Request:
    request_id: str
    agent_id: str
    dataset_id: str
    operation: str
    options: dict

    @staticmethod
    def parse(obj) -> "Request":
        if not isinstance(obj, dict):
            raise GatewayError("invalid_request", "request must be an object")

        def walk(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if str(k).lower() in FORBIDDEN_KEYS:
                        raise GatewayError(
                            "forbidden_field",
                            f"field '{k}' is administrator-controlled and "
                            f"cannot be requested")
                    walk(v)
            elif isinstance(node, list):
                for it in node:
                    walk(it)
        walk(obj)

        unknown = set(obj) - {"request_id", "agent_id", "dataset_id",
                              "operation", "options"}
        if unknown:
            raise GatewayError(
                "unknown_field",
                f"fields not accepted: {sorted(unknown)}")
        for req_field in ("request_id", "agent_id", "dataset_id",
                          "operation"):
            val = obj.get(req_field)
            if not isinstance(val, str) or not SAFE_TOKEN.match(val):
                raise GatewayError(
                    "invalid_request",
                    f"{req_field} is required and must match "
                    f"^[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$")
        op = obj["operation"]
        if op not in ALLOWED_OPERATIONS:
            raise GatewayError("invalid_request",
                               f"operation '{op}' is not a known operation")
        opts = obj.get("options", {})
        if not isinstance(opts, dict):
            raise GatewayError("invalid_request", "options must be an object")
        unknown_o = set(opts) - {"report_formats", "resume"}
        if unknown_o:
            raise GatewayError(
                "unknown_field",
                f"options not accepted: {sorted(unknown_o)}")
        fmts = opts.get("report_formats", list(DEFAULT_REPORT_FORMATS))
        if (not isinstance(fmts, list) or not fmts
                or not all(isinstance(f, str) and f in ALLOWED_FORMATS
                           for f in fmts)):
            raise GatewayError(
                "invalid_request",
                f"report_formats must be a non-empty list from "
                f"{sorted(ALLOWED_FORMATS)}")
        resume = opts.get("resume", False)
        if not isinstance(resume, bool):
            raise GatewayError("invalid_request", "resume must be boolean")
        return Request(obj["request_id"], obj["agent_id"],
                       obj["dataset_id"], op,
                       {"report_formats": list(fmts), "resume": resume})


# ------------------------------------------------------------------- policy
def _abs_clean(p: str) -> Path:
    path = Path(p)
    if not path.is_absolute() or ".." in path.parts:
        raise GatewayError("policy_invalid", f"path must be absolute and "
                                            f"normalized: {p}")
    return Path(os.path.normpath(str(path)))


def validate_policy(policy: dict) -> dict:
    """Validate the administrator policy; returns it when acceptable.
    Fail closed on ANY structural problem - the gateway never guesses."""
    def need(cond, msg):
        if not cond:
            raise GatewayError("policy_invalid", msg)
    need(isinstance(policy, dict), "policy must be an object")
    need(policy.get("policy_schema_version") == POLICY_SCHEMA_VERSION,
         f"policy_schema_version must be {POLICY_SCHEMA_VERSION}")
    need(policy.get("gateway_version") == GATEWAY_VERSION,
         f"gateway_version must be {GATEWAY_VERSION}")
    datasets = policy.get("datasets")
    need(isinstance(datasets, dict) and len(datasets) > 0,
         "datasets must be a non-empty object")
    for ds_id, cfg in datasets.items():
        need(SAFE_TOKEN.match(str(ds_id)), f"dataset id invalid: {ds_id}")
        src = _abs_clean(cfg["source"])
        out = _abs_clean(cfg["output"])
        need(src != out, f"dataset {ds_id}: source equals output")
        need(str(src) not in str(out) and str(out) not in str(src),
             f"dataset {ds_id}: source/output overlap")
        img = cfg.get("image") or {}
        need(DIGEST.match(str(img.get("digest", ""))),
             f"dataset {ds_id}: image.digest must be sha256:<64 hex> "
             f"(mutable tags are not a security authority)")
        ru = cfg.get("run_user") or {}
        need(isinstance(ru.get("uid"), int) and ru["uid"] > 0,
             f"dataset {ds_id}: run_user.uid must be an integer > 0")
        need(isinstance(ru.get("gid"), int) and ru["gid"] > 0,
             f"dataset {ds_id}: run_user.gid must be an integer > 0")
        lim = cfg.get("limits") or {}
        for k, hi in (("cpus", 32), ("memory_mb", 65536),
                      ("pids_limit", 4096), ("storage_mb", 1048576)):
            v = lim.get(k)
            need(isinstance(v, (int, float)) and 0 < v <= hi,
                 f"dataset {ds_id}: limits.{k} must be in (0, {hi}]")
        key_ref = _abs_clean(cfg["key_reference"])
        need(not str(key_ref).startswith(str(src) + os.sep),
             f"dataset {ds_id}: key_reference must not be under source")
        need(not str(key_ref).startswith(str(out) + os.sep),
             f"dataset {ds_id}: key_reference must not be under output")
        scope = cfg.get("scope", "")
        need(isinstance(scope, str) and SCOPE_TOKEN.match(scope)
             and scope != "default-scope",
             f"dataset {ds_id}: explicit enterprise scope required")
        need(cfg.get("result_exposure") in ("summary_only", "full"),
             f"dataset {ds_id}: result_exposure must be "
             f"'summary_only' or 'full'")
        ops = cfg.get("allowed_operations")
        need(isinstance(ops, list) and ops
             and set(ops) <= ALLOWED_OPERATIONS,
             f"dataset {ds_id}: allowed_operations must be a non-empty "
             f"subset of {sorted(ALLOWED_OPERATIONS)}")
    agents = policy.get("agents")
    need(isinstance(agents, dict), "agents must be an object")
    for ag, acfg in agents.items():
        need(SAFE_TOKEN.match(str(ag)), f"agent id invalid: {ag}")
        need(isinstance(acfg.get("allowed_datasets"), list)
             and set(acfg["allowed_datasets"]) <= set(datasets),
             f"agent {ag}: allowed_datasets must reference known datasets")
        need(isinstance(acfg.get("allowed_operations"), list)
             and set(acfg["allowed_operations"]) <= ALLOWED_OPERATIONS,
             f"agent {ag}: allowed_operations must be a subset of known "
             f"operations")
    return policy


def load_policy(path: str | Path) -> dict:
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except OSError as e:
        raise GatewayError("policy_invalid", f"policy unreadable: {e}")
    except json.JSONDecodeError as e:
        raise GatewayError("policy_invalid", f"policy not valid JSON: {e}")
    return validate_policy(raw)


# ---------------------------------------------------------- execution spec
@dataclass(frozen=True)
class ExecutionSpec:
    """Strictly validated execution specification (EDD-037). Constructed
    only from administrator policy + allowlisted request choices."""
    request_id: str
    agent_id: str
    dataset_id: str
    operation: str
    image_digest: str
    argv: tuple
    run_uid: int
    run_gid: int
    limits: dict
    exposure: str

    def digest(self) -> str:
        canon = json.dumps(dataclasses.asdict(self), sort_keys=True,
                           default=str)
        return hashlib.sha256(canon.encode()).hexdigest()

    def validate(self) -> None:
        if self.run_uid <= 0 or self.run_gid <= 0:
            raise GatewayError("spec_invalid",
                               "uid/gid 0 (root) is not an authorized "
                               "execution identity")
        if not DIGEST.match(self.image_digest):
            raise GatewayError("spec_invalid", "image digest malformed")
        joined = [str(a) for a in self.argv]
        for bad in ("--privileged", "docker.sock", "--net=host",
                    "--network=host", "--cap-add", "--pid=host",
                    "--pid host"):
            if any(bad in a for a in joined):
                raise GatewayError("spec_invalid",
                                   f"forbidden runtime argument: {bad}")
        if any(a.startswith("sh ") or ";" in a or "| " in a
               for a in joined if isinstance(a, str)):
            raise GatewayError("spec_invalid",
                               "shell interpolation is never permitted")
        # exactly the three sanctioned mounts
        mounts = [joined[i + 1] for i, a in enumerate(joined)
                  if a == "-v"]
        if len(mounts) != 3:
            raise GatewayError("spec_invalid",
                               f"expected exactly 3 mounts, got {len(mounts)}")
        if not mounts[0].endswith(":/source:ro"):
            raise GatewayError("spec_invalid", "source mount must be :ro")
        if not mounts[2].endswith(":ro"):
            raise GatewayError("spec_invalid", "key mount must be :ro")
        for a in joined:
            if isinstance(a, str) and a.startswith("EDDIE_PSEUDO_KEY="):
                raise GatewayError("spec_invalid",
                                   "key material never travels in argv")


_OP_ARGV = {
    "status": ("status",),
    "report": ("report", "--format", "json", "--out", "/output/reports"),
    "discover.full": ("discover", "--source", "/source", "--full",
                      "--out", "/output/reports"),
    "discover.incremental": ("discover", "--source", "/source"),
}


def build_execution_spec(req: Request, ds: dict) -> ExecutionSpec:
    storage_bytes = int(ds["limits"]["storage_mb"]) * 1024 * 1024
    base = ["docker", "run", "--rm", "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--network", "none",
            "--user", f"{ds['run_user']['uid']}:"
                      f"{ds['run_user']['gid']}",
            "--pids-limit", str(ds["limits"]["pids_limit"]),
            "--memory", f"{ds['limits']['memory_mb']}m",
            "--memory-swap", f"{ds['limits']['memory_mb']}m",
            "--cpus", str(ds["limits"]["cpus"]),
            "--ulimit", "nofile=4096:4096",
            # per-file cap only; aggregate quota is verified by the
            # runner against the filesystem (EDD-039)
            "--ulimit", f"fsize={storage_bytes}:{storage_bytes}",
            "--ulimit", "core=0:0",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m",
            "-v", f"{ds['source']}:/source:ro",
            "-v", f"{ds['output']}:/output",
            "-v", f"{ds['key_reference']}:/run/eddie/keys/pseudo.key:ro",
            "--env", "EDDIE_MODE=corporate",
            "--env", "EDDIE_PSEUDO_KEY_FILE=/run/eddie/keys/pseudo.key",
            "--env", f"EDDIE_PSEUDO_SCOPE={ds['scope']}",
            f"{ds['image'].get('ref', 'eddie-app')}@"
            f"{ds['image']['digest']}",
            "--db", "/output/eddie.db"]
    argv = list(base) + list(_OP_ARGV[req.operation])
    if req.operation in ("discover.full", "report"):
        for fmt in req.options["report_formats"]:
            argv += ["--format" if req.operation == "report"
                     else "--report-format", fmt]
    if req.options.get("resume") and req.operation == "discover.full":
        argv.append("--resume")
    spec = ExecutionSpec(
        request_id=req.request_id, agent_id=req.agent_id,
        dataset_id=req.dataset_id, operation=req.operation,
        image_digest=ds["image"]["digest"], argv=tuple(argv),
        run_uid=ds["run_user"]["uid"], run_gid=ds["run_user"]["gid"],
        limits=dict(ds["limits"]), exposure=ds["result_exposure"])
    spec.validate()
    return spec


# ---------------------------------------------------------------- executor
class MockExecutor:
    """Deterministic, dependency-free executor for tests and scaffolding.
    Records every argv it was handed; returns canned successful output."""
    name = "mock"

    def __init__(self):
        self.calls: list[list[str]] = []

    def run(self, argv: list[str]) -> tuple[int, str, str]:
        self.calls.append(list(argv))
        return 0, json.dumps({"ok": True, "status": "completed",
                              "executed_by": "MockExecutor"}), ""


class SubprocessExecutor:
    """Scaffold for the admin-wired runtime: list argv, no shell. The
    gateway refuses to run it unless explicitly instantiated by the
    administrator's deployment code."""
    name = "subprocess"

    def run(self, argv: list[str]) -> tuple[int, str, str]:
        r = subprocess.run(argv, capture_output=True, text=True,
                           timeout=3600)  # nosec B603: fixed argv, no shell
        return r.returncode, r.stdout, r.stderr


# -------------------------------------------------------------- audit log
class AuditLog:
    """Append-only JSONL audit. Entries carry decisions and digests -
    never key material, never argv, never source content."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, event: dict) -> None:
        event = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                     time.gmtime()), **event}
        for secret_key in ("argv", "key", "key_material", "token"):
            event.pop(secret_key, None)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, sort_keys=True, default=str) + "\n")


# ---------------------------------------------------------------- gateway
class Gateway:
    def __init__(self, policy: dict, executor=None,
                 audit: AuditLog | None = None):
        self.policy = validate_policy(policy)
        self.executor = executor  # None => evaluation only (never executes)
        self.audit = audit

    def evaluate(self, request_obj) -> tuple[dict, "ExecutionSpec | None"]:
        """Authorize a request and build its execution spec. No execution.
        Returns (public_response, spec_or_None)."""
        try:
            req = Request.parse(request_obj)
        except GatewayError as e:
            return {"decision": "denied", "code": e.code,
                    "reason": e.message}, None
        agent_cfg = self.policy["agents"].get(req.agent_id)
        if agent_cfg is None:
            return {"decision": "denied",
                    "code": "unauthorized_principal",
                    "reason": f"agent '{req.agent_id}' is not in the "
                              f"policy", "request_id": req.request_id}, None
        if req.dataset_id not in agent_cfg["allowed_datasets"]:
            return {"decision": "denied",
                    "code": "unauthorized_dataset",
                    "reason": f"agent '{req.agent_id}' is not authorized "
                              f"for dataset '{req.dataset_id}'",
                    "request_id": req.request_id}, None
        if req.operation not in agent_cfg["allowed_operations"]:
            return {"decision": "denied",
                    "code": "operation_not_allowed",
                    "reason": f"agent '{req.agent_id}' may not perform "
                              f"'{req.operation}'",
                    "request_id": req.request_id}, None
        ds = self.policy["datasets"][req.dataset_id]
        if req.operation not in ds["allowed_operations"]:
            return {"decision": "denied",
                    "code": "operation_not_allowed",
                    "reason": f"dataset '{req.dataset_id}' does not permit "
                              f"'{req.operation}'",
                    "request_id": req.request_id}, None
        try:
            spec = build_execution_spec(req, ds)
        except GatewayError as e:
            return {"decision": "denied", "code": e.code,
                    "reason": e.message,
                    "request_id": req.request_id}, None
        return {"decision": "authorized", "request_id": req.request_id,
                "agent_id": req.agent_id, "dataset_id": req.dataset_id,
                "operation": req.operation,
                "spec_digest": spec.digest()}, spec


    def handle(self, request_obj) -> dict:
        """Evaluate and (when an executor is wired) execute; audit both."""
        resp, spec = self.evaluate(request_obj)
        req_id = resp.get("request_id")
        if self.audit is not None:
            self.audit.log({"event": "authorization", "request_id": req_id,
                            "agent_id": resp.get("agent_id"),
                            "dataset_id": resp.get("dataset_id"),
                            "operation": resp.get("operation"),
                            "decision": resp["decision"],
                            "code": resp.get("code", "authorized"),
                            "spec_digest": resp.get("spec_digest")})
        if spec is None:
            return resp
        if self.executor is None:
            resp["execution"] = {"status": "not_executed",
                                 "reason": "no executor wired "
                                           "(evaluation only)"}
            return resp
        rc, out, err = self.executor.run(list(spec.argv))
        try:
            parsed = json.loads(out)
        except (TypeError, ValueError):
            parsed = {"raw_excerpt": str(out)[:500]}
        if spec.exposure == "summary_only":
            parsed = {"status": parsed.get("status"),
                      "ok": parsed.get("ok"),
                      "exposure": "summary_only",
                      "note": "full results withheld by policy "
                              "(result_exposure=summary_only)"}
        resp["execution"] = {"returncode": rc, "result": parsed}
        if self.audit is not None:
            self.audit.log({"event": "execution", "request_id": req_id,
                            "agent_id": resp.get("agent_id"),
                            "dataset_id": resp.get("dataset_id"),
                            "operation": resp.get("operation"),
                            "returncode": rc,
                            "spec_digest": spec.digest()})
        return resp


# --------------------------------------------------------------- scaffold CLI
def main(argv=None) -> int:  # pragma: no cover - scaffold entry point
    """Evaluation-side scaffold CLI.

    check-policy  validate an administrator policy file
    evaluate      decide a request (no execution; no executor is wired
                  here BY DESIGN - execution wiring is administrator
                  deployment code, never the agent-facing entry point)
    spec          administrator helper: render the ExecutionSpec JSON a
                  boundary runner consumes (writes only --out)
    """
    import argparse
    ap = argparse.ArgumentParser(prog="eddie-gateway")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("check-policy")
    p1.add_argument("--policy", required=True)
    p2 = sub.add_parser("evaluate")
    p2.add_argument("--policy", required=True)
    p2.add_argument("--request", required=True,
                    help="JSON request file (agent-supplied)")
    p2.add_argument("--audit", help="append-only audit JSONL path")
    p3 = sub.add_parser("spec")
    p3.add_argument("--policy", required=True)
    p3.add_argument("--request", required=True)
    p3.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    if args.cmd == "check-policy":
        try:
            load_policy(args.policy)
        except GatewayError as e:
            print(json.dumps({"ok": False, "code": e.code,
                              "message": e.message}))
            return 1
        print(json.dumps({"ok": True, "policy": "valid"}))
        return 0

    try:
        policy = load_policy(args.policy)
        request_obj = json.loads(Path(args.request).read_text("utf-8"))
    except GatewayError as e:
        print(json.dumps({"ok": False, "code": e.code,
                          "message": e.message}))
        return 1
    except (OSError, json.JSONDecodeError) as e:
        print(json.dumps({"ok": False, "code": "invalid_request",
                          "message": str(e)[:300]}))
        return 1

    if args.cmd == "evaluate":
        gw = Gateway(policy, executor=None,
                     audit=AuditLog(args.audit) if args.audit else None)
        print(json.dumps(gw.handle(request_obj), indent=2))
        return 0

    if args.cmd == "spec":
        gw = Gateway(policy)
        resp, spec = gw.evaluate(request_obj)
        if spec is None:
            print(json.dumps(resp))
            return 1
        out = Path(args.out)
        # full dataclass fields so the runner can RECONSTRUCT,
        # re-validate and re-verify the digest before executing
        out.write_text(json.dumps({
            "spec_digest": spec.digest(), "spec": {
                "request_id": spec.request_id, "agent_id": spec.agent_id,
                "dataset_id": spec.dataset_id,
                "operation": spec.operation,
                "image_digest": spec.image_digest,
                "argv": list(spec.argv), "run_uid": spec.run_uid,
                "run_gid": spec.run_gid, "limits": spec.limits,
                "exposure": spec.exposure}}, indent=2), encoding="utf-8")
        print(json.dumps({"ok": True, "written": str(out),
                          "spec_digest": spec.digest()}))
        return 0
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())