"""Bounded step executor (EVA-006; CD3-007 conditional execution,
bounded iteration, duplicate-call elimination, partial-result
handling)."""
from __future__ import annotations

import json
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
        elif isinstance(cur, list) and part.isdigit():
            k = int(part)
            if k >= len(cur):
                return _MISSING
            cur = cur[k]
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
                            self._apply_env(res, s["id"], s["tool"], env,
                                            optional=bool(
                                                s.get("optional")))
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
            # ---- CD3-007 conditional execution ----
            w = st.get("when")
            if w is not None:
                cond, why = self._eval_when(w, res)
                if not cond:
                    res.results[sid] = {
                        "step_id": sid, "tool": tool,
                        "status": "skipped",
                        "limitations": [f"condition not met: {why}"]}
                    i += 1
                    continue
            if time.monotonic() > deadline:
                res.results[sid] = {"step_id": sid, "tool": tool,
                                    "status": "skipped",
                                    "limitations": ["deadline exceeded"]}
                res.limitations.append("plan deadline exceeded; remaining "
                                       "steps skipped")
                break
            if "foreach" in st:
                self._run_foreach(st, res, max_calls, deadline)
                if st.get("optional") and res.results[sid].get(
                        "status") not in ("ok",):
                    res.limitations.append(
                        f"{sid}: optional step did not complete "
                        f"({res.results[sid]['status']}); the answer is "
                        "partial and the missing part is disclosed")
                i += 1
                continue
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
            # ---- CD5-004: closed local set algebra (no transport,
            # no tool-call budget; deterministic, fabric-free) ----
            if tool.startswith("setop."):
                from ..calc.setops import SET_OPS
                fn = SET_OPS[tool.split(".", 1)[1]]
                try:
                    out = fn(**args)
                except (TypeError, ValueError) as e:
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
            self._apply_env(res, sid, tool, env,
                            optional=bool(st.get("optional")))
            i += 1
        res.duration_ms = int((time.monotonic() - t0) * 1000)
        return res

    # ------------------------------------------------------------------
    @staticmethod
    def _apply_env(res: ExecutionResult, sid: str, tool: str, env: dict,
                   optional: bool = False):
        """Record one sophie envelope into the result (single shared
        path for per-call and batched transports — identical
        accounting, evidence harvest and no_data propagation).
        CD3-007: an OPTIONAL step's no_data never poisons the whole
        plan's status; it is disclosed as a limitation instead."""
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
            if optional:
                res.limitations.append(
                    f"{sid}: optional step returned no_data; the answer "
                    "covers everything else")
            else:
                res.no_data = True

    @staticmethod
    def _has_binding(v) -> bool:
        if isinstance(v, dict):
            # "from" = step reference; "item" = foreach item reference.
            # Both make the args non-literal: coalescing either into a
            # transport batch would send an unresolved template dict.
            return "from" in v or "item" in v or any(
                Executor._has_binding(x) for x in v.values())
        if isinstance(v, list):
            return any(Executor._has_binding(x) for x in v)
        return False

    def _literal_groups(self, steps: list[dict]) -> dict[int, int]:
        """start-index -> run length for consecutive sophie steps with
        literal args and no dependencies (safe to coalesce into one
        batch transport; per-step semantics unchanged).
        CD3-007: conditional (when) and iterative (foreach) steps are
        NEVER coalesced — a batch would execute a step whose condition
        has not been evaluated yet, or send an unresolved {'item': ...}
        template to the transport layer."""
        def eligible(st):
            return (st["tool"].startswith("sophie.")
                    and not (st.get("depends_on") or [])
                    and "foreach" not in st and "when" not in st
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
    # CD3-007: conditional execution + bounded iteration
    # ------------------------------------------------------------------
    @staticmethod
    def _eval_when(when: dict, res: ExecutionResult) -> tuple[bool, str]:
        """Closed, side-effect-free predicate over an upstream result.

        NO eval()/expressions: only {from, op, value} with op in a
        frozen set. Anything that cannot be evaluated conservatively
        means FALSE (step skipped, reason disclosed) — never a guess."""
        from decimal import InvalidOperation
        ref, op = str(when.get("from") or ""), str(when.get("op"))
        want = when.get("value")
        sid = ref.split(".", 1)[0]
        sub = ref.split(".", 1)[1] if "." in ref else ""
        prev = res.results.get(sid) or {}
        if op == "status":
            cur = prev.get("status")
            return cur == want, f"status of {sid} is {cur!r}, want {want!r}"
        if prev.get("status") != "ok":
            return False, f"upstream {sid} status {prev.get('status')!r}"
        val = _dig(prev.get("data"), sub) if sub else prev.get("data")
        if val is _MISSING:
            return False, f"{ref} not present in upstream data"
        try:
            if op == "empty":
                e = val is None or (isinstance(val, (list, dict, str))
                                    and len(val) == 0)
                return e, f"{ref} empty={e}"
            if op == "non_empty":
                e = not (val is None or
                         (isinstance(val, (list, dict, str))
                          and len(val) == 0))
                return e, f"{ref} non_empty={e}"
            if op in ("eq", "ne"):
                same = str(val) == str(want)
                return (same if op == "eq" else not same), \
                    f"{ref}={val!r} {op} {want!r}"
            if op in ("gt", "gte", "lt", "lte"):
                from decimal import Decimal
                v, w = Decimal(str(val)), Decimal(str(want))
                r = {"gt": v > w, "gte": v >= w,
                     "lt": v < w, "lte": v <= w}[op]
                return r, f"{ref}={v} {op} {w} -> {r}"
        except (InvalidOperation, TypeError, ValueError) as e:
            return False, f"predicate on {ref} not evaluable ({e})"
        return False, f"unknown when.op {op!r}"

    def _run_foreach(self, st: dict, res: ExecutionResult,
                     max_calls: int, deadline: float) -> None:
        """Expand one step into AT MOST max_items parameterized calls,
        further limited by the plan's remaining tool-call budget.
        Duplicate parameter sets are executed once. Every iteration is
        accounted for: executed, deduplicated, skipped (item missing
        the referenced field) or budget-cut — none silently vanish."""
        sid, tool = st["id"], st["tool"]
        fe = st["foreach"]
        src_sid = str(fe["from"]).split(".", 1)[0]
        sub = str(fe["from"]).split(".", 1)[1]
        prev = res.results.get(src_sid) or {}
        if prev.get("status") != "ok":
            res.results[sid] = {
                "step_id": sid, "tool": tool, "status": "skipped",
                "limitations": [f"foreach source {src_sid} not ok"]}
            return
        lst = _dig(prev.get("data"), sub)
        if lst is _MISSING or not isinstance(lst, list):
            res.results[sid] = {
                "step_id": sid, "tool": tool, "status": "error",
                "errors": ["foreach source is not a list"]}
            res.errors.append(f"{sid}: foreach source is not a list")
            return
        cap = int(fe["max_items"])
        candidates = lst[:cap]
        list_truncated = len(lst) > cap
        calls, skipped_items, seen_params, deduped = \
            [], [], set(), 0
        for pos, item in enumerate(candidates):
            params, ok = {}, True
            for k, v in st["args"].items():
                if isinstance(v, dict) and "item" in v:
                    iv = item if v["item"] == "this" \
                        else _dig(item, v["item"])
                    if iv is _MISSING or isinstance(iv, (dict, list)):
                        ok = False
                        break
                    params[k] = iv
                else:
                    params[k] = v
            if not ok:
                skipped_items.append(
                    {"position": pos,
                     "error": "item lacks the referenced field"})
                continue
            pkey = json.dumps(params, sort_keys=True,
                              ensure_ascii=False)
            if pkey in seen_params:
                deduped += 1
                continue
            seen_params.add(pkey)
            calls.append((pos, params))
        budget = max(0, max_calls - res.tool_calls)
        allowed = calls[:min(len(calls), budget, 20)]
        if len(allowed) < len(calls):
            res.limitations.append(
                f"{sid}: bounded iteration cut {len(calls) - len(allowed)} "
                f"call(s) to respect the tool-call budget ({max_calls})")
        op = tool.split(".", 1)[1]
        envs: list[dict] | None = None
        if len(allowed) > 1 and hasattr(self.adapter, "call_batch"):
            try:
                envs = self.adapter.call_batch(
                    [(op, p) for _, p in allowed])
            except EvaError as e:
                envs = None
                res.limitations.append(
                    f"{sid}: batch transport failed "
                    f"({type(e).__name__}); per-call fallback")
        items_out: list[dict] = []
        n_ok = n_no_data = n_err = 0
        for j, (pos, params) in enumerate(allowed):
            if time.monotonic() > deadline:
                res.limitations.append(
                    f"{sid}: deadline reached; "
                    f"{len(allowed) - j} iteration(s) not executed")
                break
            if envs is not None:
                env = envs[j]
            else:
                env = self.adapter.call(op, params)
            res.tool_calls += 1
            res.evidence_ids.extend(Executor._collect_evidence(
                env.get("data")))
            status = env.get("status")
            if status == "ok":
                n_ok += 1
            elif status == "no_data":
                n_no_data += 1
            else:
                n_err += 1
            items_out.append({
                "position": pos, "params": params,
                "status": status, "data": env.get("data"),
                "limitations": list(env.get("limitations", []))})
        executed = len(items_out)
        overall = ("error" if executed and n_err == executed else
                   "no_data" if executed and n_no_data == executed else
                   "ok" if executed else "error")
        if n_err:
            res.limitations.append(
                f"{sid}: {n_err} of {executed} iteration(s) failed; "
                "the answer covers the remaining iterations only")
        res.results[sid] = {
            "step_id": sid, "tool": tool, "status": overall,
            "data": {"items": items_out, "expanded": executed,
                     "deduped": deduped,
                     "list_truncated": list_truncated,
                     "skipped_items": skipped_items},
            "limitations": []}
        if overall == "no_data" and not st.get("optional"):
            res.no_data = True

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
