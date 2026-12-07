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

        steps = plan["steps"]
        groups = self._literal_groups(steps)
        i = 0
        while i < len(steps):
            st = steps[i]
            sid, tool = st["id"], st["tool"]
            # ---- CD-002 §10: coalesce consecutive independent sophie
            # steps with literal args into ONE batched transport call
            glen = groups.get(i, 1)
            if glen > 1 and not hasattr(self.adapter, "call_batch"):
                glen = 1          # adapter without batch support
            if glen > 1:
                glen = min(glen, max_calls - res.tool_calls, 20)
                if time.monotonic() <= deadline and glen > 1:
                    calls = [(s["tool"].split(".", 1)[1], s["args"])
                             for s in steps[i:i + glen]]
                    try:
                        envs = self.adapter.call_batch(calls)
                    except EvaError as e:
                        glen = 1      # fall through to per-call path
                        res.limitations.append(
                            "batch transport failed "
                            f"({type(e).__name__}); per-call fallback")
                    else:
                        for s, env in zip(steps[i:i + glen], envs):
                            res.tool_calls += 1
                            self._apply_env(res, s["id"], s["tool"], env)
                        i += glen
                        continue
            deps_ok = all(res.results.get(d, {}).get("status") == "ok"
                          for d in st.get("depends_on") or [])
            if not deps_ok:
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "skipped",
                                    "limitations": ["dependency failed"]}
                i += 1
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
                i += 1
                continue
            if args is _MISSING:
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "skipped",
                                    "limitations": ["upstream no_data"]}
                res.no_data = True
                i += 1
                continue
            if not isinstance(args, dict):   # defensive gate
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "error",
                                    "errors": ["resolved args not a dict"]}
                i += 1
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
                    i += 1
                    continue
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "ok", "data": out}
                i += 1
                continue
            # sophie.*
            if res.tool_calls >= max_calls:
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "skipped",
                                    "limitations": ["tool-call budget"]}
                res.limitations.append(
                    f"tool-call budget ({max_calls}) exhausted")
                i += 1
                continue
            op = tool.split(".", 1)[1]
            env = self.adapter.call(op, args)
            res.tool_calls += 1
            self._apply_env(res, sid, tool, env)
            i += 1
        res.duration_ms = int((time.monotonic() - t0) * 1000)
        return res

    # ------------------------------------------------------------------
    @staticmethod
    def _apply_env(res: ExecutionResult, sid: str, tool: str, env: dict):
        """Record one sophie envelope into the result (single shared
        path for per-call and batched transports — identical
        accounting, evidence harvest and no_data propagation)."""
        status = env["status"]
        data = env.get("data")
        if env.get("_partial"):
            res.limitations.append(f"upstream partial result at {sid}")
        res.evidence_ids.extend(Executor._collect_evidence(data))
        res.results[sid] = {"step_id": sid, "tool": tool,
                            "status": status, "data": data,
                            "limitations": list(env.get("limitations", [])),
                            "provenance": env.get("provenance")}
        if status == "no_data":
            res.no_data = True

    @staticmethod
    def _has_binding(v) -> bool:
        if isinstance(v, dict):
            return "from" in v or any(
                Executor._has_binding(x) for x in v.values())
        if isinstance(v, list):
            return any(Executor._has_binding(x) for x in v)
        return False

    def _literal_groups(self, steps: list[dict]) -> dict[int, int]:
        """start-index -> run length for consecutive sophie steps with
        literal args and no dependencies (safe to coalesce into one
        batch transport; per-step semantics unchanged)."""
        def eligible(st):
            return (st["tool"].startswith("sophie.")
                    and not (st.get("depends_on") or [])
                    and not any(self._has_binding(v)
                                for v in (st.get("args") or {}).values()))
        groups: dict[int, int] = {}
        i = 0
        while i < len(steps):
            if eligible(steps[i]):
                j = i
                while j < len(steps) and eligible(steps[j]) \
                        and j - i < 20:
                    j += 1
                if j - i > 1:
                    groups[i] = j - i
                i = j
            else:
                i += 1
        return groups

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
