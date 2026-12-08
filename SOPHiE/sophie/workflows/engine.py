"""Reusable analytical workflows (CD4-008).

A workflow is a REGISTERED, VERSIONED, DECLARATIVE analytical
methodology: objective, params schema, and a validated execution plan
of allowlisted read operations. Plans are DATA (JSON): only ops present
in the QueryAPI allowlist may be referenced — there is NO code
execution path.

Definitions are separate from results: a workflow stays valid while its
past run results become generation-stale. Re-running a workflow against
a newer knowledge generation is the supported refresh; results persist
as immutable runs, never overwritten.
"""
from __future__ import annotations

import json
import time

from ..cli import ALLOWED_OPS
from ..storage.db import Store  # noqa: F401 (typing)

MAX_STEPS = 12
MAX_RESULT_LIMIT = 500
PARAM_TYPES = {"str": str, "int": int, "float": (int, float),
               "bool": bool}


class WorkflowError(ValueError):
    pass


def _validate_plan(plan: list) -> None:
    if not isinstance(plan, list) or not (1 <= len(plan) <= MAX_STEPS):
        raise WorkflowError(f"plan must be a list of 1..{MAX_STEPS} "
                            "steps")
    seen = set()
    for st in plan:
        if not isinstance(st, dict):
            raise WorkflowError("steps must be objects")
        sid, op = st.get("step"), st.get("op")
        if not sid or not op:
            raise WorkflowError("steps need {step, op, args?}")
        if sid in seen:
            raise WorkflowError(f"duplicate step id {sid!r}")
        seen.add(sid)
        if op not in ALLOWED_OPS:
            raise WorkflowError(
                f"op {op!r} is not an allowlisted QueryAPI operation; "
                "workflow plans may only compose governed ops — "
                "arbitrary code/SQL is not executable here")
        args = st.get("args", {})
        if not isinstance(args, dict):
            raise WorkflowError("step args must be an object")
        for k, v in args.items():
            if isinstance(v, dict) and "$param" in v:
                continue
            if isinstance(v, (str, int, float, bool)) or v is None:
                continue
            raise WorkflowError(
                f"arg {k!r} must be scalar or a $param reference")


def _validate_params_schema(schema: dict) -> None:
    if not isinstance(schema, dict):
        raise WorkflowError("params_schema must be an object")
    for name, spec in schema.items():
        t = spec.get("type") if isinstance(spec, dict) else None
        if t not in PARAM_TYPES:
            raise WorkflowError(
                f"param {name!r}: type must be one of "
                f"{sorted(PARAM_TYPES)}")


def register(store, ent: str, definition: dict, *, actor: str) -> dict:
    if not (isinstance(actor, str) and actor.strip()):
        raise WorkflowError("actor is mandatory; workflows are never "
                            "registered anonymously")
    for field in ("workflow_id", "version", "name", "objective",
                  "plan"):
        if not definition.get(field):
            raise WorkflowError(f"definition.{field} is required")
    _validate_params_schema(definition.get("params_schema", {}))
    _validate_plan(definition["plan"])
    limits = definition.get("resource_limits", {})
    if int(limits.get("max_steps", MAX_STEPS)) > MAX_STEPS:
        raise WorkflowError(f"resource_limits.max_steps <= {MAX_STEPS}")
    d = dict(definition)
    d.setdefault("params_schema", {})
    d.setdefault("evidence_requirements", [])
    d.setdefault("known_limitations", [])
    d.setdefault("resource_limits", {"max_steps": MAX_STEPS})
    d.setdefault("coverage_requirements", [])
    d.setdefault("metric_definitions", [])
    d.setdefault("authorization", "enterprise-scoped read")
    with store.con:
        dup = store.con.execute(
            "SELECT 1 FROM workflow_def WHERE enterprise_id=? AND"
            " workflow_id=? AND version=?",
            (ent, d["workflow_id"], d["version"])).fetchone()
        if dup:
            raise WorkflowError("workflow version already registered; "
                                "publish a new version instead")
        store.con.execute(
            "INSERT INTO workflow_def(enterprise_id,workflow_id,"
            "version,name,objective,purpose,params_schema_json,"
            "plan_json,coverage_requirements_json,"
            "metric_definitions_json,evidence_requirements_json,"
            "known_limitations_json,resource_limits_json,"
            "authorization_note,status,created_by,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'active',?,?)",
            (ent, d["workflow_id"], d["version"], d["name"],
             d["objective"], d.get("purpose", ""),
             json.dumps(d["params_schema"]), json.dumps(d["plan"]),
             json.dumps(d["coverage_requirements"]),
             json.dumps(d["metric_definitions"]),
             json.dumps(d["evidence_requirements"]),
             json.dumps(d["known_limitations"]),
             json.dumps(d["resource_limits"]),
             d["authorization"], actor.strip(), store.now()))
    return {"registered": d["workflow_id"], "version": d["version"]}


def get(store, ent: str, workflow_id: str,
        version: int | None = None) -> dict | None:
    q = ("SELECT * FROM workflow_def WHERE enterprise_id=? AND"
         " workflow_id=?")
    a: list = [ent, workflow_id]
    if version is not None:
        q += " AND version=?"
        a.append(version)
    else:
        q += " AND status='active'"
    q += " ORDER BY version DESC LIMIT 1"
    r = store.con.execute(q, a).fetchone()
    if r is None:
        return None
    d = dict(r)
    for k in ("params_schema_json", "plan_json",
              "coverage_requirements_json", "metric_definitions_json",
              "evidence_requirements_json", "known_limitations_json",
              "resource_limits_json"):
        d[k[:-5]] = json.loads(d.pop(k))
    return d


def list_workflows(store, ent: str) -> list[dict]:
    rows = store.con.execute(
        "SELECT workflow_id, version, name, objective, status,"
        " created_by, created_at FROM workflow_def WHERE enterprise_id=?"
        " ORDER BY workflow_id, version DESC", (ent,)).fetchall()
    return [dict(r) for r in rows]


def _bind(args: dict, params: dict, schema: dict) -> dict:
    out = {}
    for k, v in args.items():
        if isinstance(v, dict) and "$param" in v:
            pname = v["$param"]
            if pname in params:
                out[k] = params[pname]
            elif "default" in v:
                out[k] = v["default"]
            elif schema.get(pname, {}).get("required"):
                raise WorkflowError(f"missing required param {pname!r}")
            # else: omit -> op default
        else:
            out[k] = v
    return out


def _check_params(params: dict, schema: dict) -> dict:
    params = dict(params or {})
    for name, spec in schema.items():
        if name in params:
            v = params[name]
            if not isinstance(v, PARAM_TYPES[spec["type"]]):
                raise WorkflowError(f"param {name!r} must be "
                                    f"{spec['type']}")
            if spec["type"] == "int":
                lo, hi = spec.get("min", 1), spec.get("max",
                                                      MAX_RESULT_LIMIT)
                if not (lo <= v <= hi):
                    raise WorkflowError(
                        f"param {name!r} out of bounds [{lo},{hi}]")
        elif spec.get("required"):
            raise WorkflowError(f"missing required param {name!r}")
    unknown = set(params) - set(schema)
    if unknown:
        raise WorkflowError(f"undeclared params: {sorted(unknown)}")
    return params


def run(store, ent: str, workflow_id: str, params: dict | None = None,
        *, actor: str, version: int | None = None) -> dict:
    """Bounded execution of a registered plan; results are persisted
    as an immutable, generation-stamped run."""
    from ..query.api import QueryAPI
    if not (isinstance(actor, str) and actor.strip()):
        raise WorkflowError("actor is mandatory")
    wf = get(store, ent, workflow_id, version)
    if wf is None:
        raise WorkflowError(f"workflow {workflow_id!r} not registered"
                            " for this enterprise")
    params = _check_params(params or {}, wf["params_schema"])
    api = QueryAPI(store, ent)
    t0 = time.monotonic()
    gen = store.con.execute(
        "SELECT COALESCE(MAX(generation),0) FROM knowledge_generation"
        " WHERE stage='build' AND status='committed'").fetchone()[0]
    with store.con:
        cur = store.con.execute(
            "INSERT INTO workflow_run(enterprise_id,workflow_id,"
            "version,params_json,status,generation,triggered_by,"
            "started_at) VALUES(?,?,?,?, 'running', ?,?,?)",
            (ent, workflow_id, wf["version"], json.dumps(params),
             gen, actor.strip(), store.now()))
        run_id = cur.lastrowid
    results: dict = {}
    errors: list[str] = []
    evidence: set = set()
    for st in wf["plan"]:
        try:
            bound = _bind(st.get("args", {}), params,
                          wf["params_schema"])
            res = getattr(api, st["op"])(**bound)
            results[st["step"]] = res
            if res.get("status") not in ("ok", "no_data", "partial"):
                errors.append(f"{st['step']}: {res.get('status')}")
            data = res.get("data") or {}
            ev = data.get("evidence")
            if isinstance(ev, list):
                evidence.update(ev)
        except Exception as e:            # recorded, never hidden
            results[st["step"]] = {"error": f"{type(e).__name__}: {e}"}
            errors.append(f"{st['step']}: {type(e).__name__}: {e}")
    status = "completed" if not errors else "partial" if results else \
        "failed"
    payload = {"workflow_id": workflow_id, "version": wf["version"],
               "objective": wf["objective"], "params": params,
               "steps": results, "errors": errors}
    with store.con:
        store.con.execute(
            "UPDATE workflow_run SET status=?, result_json=?,"
            " evidence_json=?, finished_at=? WHERE id=?",
            (status, json.dumps(payload, default=str),
             json.dumps(sorted(evidence)), store.now(), run_id))
    return {"run_id": run_id, "status": status, "generation": gen,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "result": payload}


def runs(store, ent: str, workflow_id: str | None = None,
         limit: int = 20) -> list[dict]:
    q = ("SELECT id, workflow_id, version, status, generation,"
         " triggered_by, started_at, finished_at FROM workflow_run"
         " WHERE enterprise_id=?")
    a: list = [ent]
    if workflow_id:
        q += " AND workflow_id=?"
        a.append(workflow_id)
    q += " ORDER BY id DESC LIMIT ?"
    a.append(max(1, min(int(limit), 200)))
    return [dict(r) for r in store.con.execute(q, a).fetchall()]


def get_run(store, ent: str, run_id: int) -> dict | None:
    r = store.con.execute(
        "SELECT * FROM workflow_run WHERE enterprise_id=? AND id=?",
        (ent, run_id)).fetchone()
    if r is None:
        return None
    d = dict(r)
    for k in ("params_json", "result_json", "evidence_json"):
        key = k[:-5]
        val = d.pop(k)
        d[key] = json.loads(val) if val else None
    return d
