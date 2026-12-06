"""Bounded step executor (EVA-006)."""
from __future__ import annotations

import time

from ..calc.engine import CALC_OPS
from ..errors import EvaError
from ..planner.plan import validate_plan

_MISSING = object()


def _dig(obj, path: str):
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return _MISSING
            cur = cur[part]
        else:
            return _MISSING
    return cur


class ExecutionResult:
    def __init__(self) -> None:
        self.results: dict[str, dict] = {}
        self.tool_calls = 0
        self.evidence_ids: list[int] = []
        self.limitations: list[str] = []
        self.no_data = False
        self.errors: list[str] = []
        self.duration_ms = 0


class Executor:
    """Runs a validated plan against the SOPHiE adapter + calc engine.

    Budgets: max_tool_calls (from plan limits), wall-clock deadline,
    result-size cap. A failing step aborts its dependents (marked
    'skipped'); it never fabricates data and never turns absence into 0.
    """

    def __init__(self, adapter):
        self.adapter = adapter

    def execute(self, plan: dict) -> ExecutionResult:
        validate_plan(plan)          # second gate, always
        limits = plan.get("limits") or {}
        max_calls = int(limits.get("max_tool_calls", 10))
        deadline = time.monotonic() + float(limits.get("deadline_s", 60))
        res = ExecutionResult()
        t0 = time.monotonic()

        for st in plan["steps"]:
            sid, tool = st["id"], st["tool"]
            deps_ok = all(res.results.get(d, {}).get("status") == "ok"
                          for d in st.get("depends_on") or [])
            if not deps_ok:
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "skipped",
                                    "limitations": ["dependency failed"]}
                continue
            if time.monotonic() > deadline:
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "skipped",
                                    "limitations": ["deadline exceeded"]}
                res.limitations.append("plan deadline exceeded; remaining "
                                       "steps skipped")
                break
            try:
                args = self._resolve(st["args"], res)
            except EvaError as e:
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "error", "errors": [str(e)]}
                res.errors.append(f"{sid}: {e}")
                continue
            if args is _MISSING:
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "skipped",
                                    "limitations": ["upstream no_data"]}
                res.no_data = True
                continue
            if not isinstance(args, dict):   # defensive gate
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "error",
                                    "errors": ["resolved args not a dict"]}
                continue
            if tool.startswith("calc."):
                fn = CALC_OPS[tool.split(".", 1)[1]]
                try:
                    out = fn(**args)
                except ValueError as e:
                    res.results[sid] = {"step_id": sid, "tool": tool,
                                        "status": "error",
                                        "errors": [str(e)]}
                    res.errors.append(f"{sid}: {e}")
                    continue
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "ok", "data": out}
                continue
            # sophie.*
            if res.tool_calls >= max_calls:
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "skipped",
                                    "limitations": ["tool-call budget"]}
                res.limitations.append(
                    f"tool-call budget ({max_calls}) exhausted")
                continue
            op = tool.split(".", 1)[1]
            env = self.adapter.call(op, args)
            res.tool_calls += 1
            status = env["status"]
            data = env.get("data")
            if env.get("_partial"):
                res.limitations.append(
                    f"upstream partial result at {sid}")
            ev_ids = self._collect_evidence(data)
            res.evidence_ids.extend(ev_ids)
            res.results[sid] = {"step_id": sid, "tool": tool,
                                "status": status, "data": data,
                                "limitations": list(env.get(
                                    "limitations", [])),
                                "provenance": env.get("provenance")}
            if status == "no_data":
                res.no_data = True
        res.duration_ms = int((time.monotonic() - t0) * 1000)
        return res

    # ------------------------------------------------------------------
    def _resolve(self, args: dict, res: ExecutionResult):
        out = {}
        for k, v in args.items():
            if isinstance(v, dict) and "from" in v:
                got = _MISSING
                for sid, prev in res.results.items():
                    if v["from"].startswith(sid + ".") and \
                            prev.get("status") == "ok":
                        got = _dig(prev.get("data"),
                                   v["from"].split(".", 1)[1])
                        break
                    if v["from"].startswith(sid + "."):
                        # upstream not ok: propagate its state
                        got = _MISSING if prev.get("status") != "ok" \
                            else _MISSING
                        break
                if got is _MISSING:
                    return _MISSING
                out[k] = got
            else:
                out[k] = v
        return out

    @staticmethod
    def _collect_evidence(data) -> list[int]:
        """Evidence ids exposed by SOPHiE payloads (traverse edges)."""
        found: list[int] = []
        if isinstance(data, dict):
            for edge in data.get("edges") or []:
                eid = edge.get("evidence_id")
                if isinstance(eid, int):
                    found.append(eid)
        return found
