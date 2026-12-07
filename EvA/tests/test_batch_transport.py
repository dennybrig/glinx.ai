"""CD-002 §10: batched transport — adapter client + executor coalescing.

Adapter tests use injected fake runners over a temp sophie root; the
SOPHiE-side real CLI batch behavior is covered by
SOPHiE/tests/test_batch.py.
"""
import json
import tempfile
import unittest
from pathlib import Path

from eva.errors import (ContractViolation, ToolNotAllowed, TransportError,
                        UsageError)
from eva.tools.executor import Executor
from eva.tools.sophie_adapter import SophieAdapter, SophieConfig


_SPEC_DATA = {
    "freshness": {"generation": 1, "snapshot": {"id": 1}},
    "coverage": {"rows": []},
}


def _child(op, status="ok", data=None):
    if data is None:
        data = _SPEC_DATA.get(op, {"x": 1})
    return {"ok": status == "ok", "operation": op, "status": status,
            "limitations": [],
            "provenance": {"generation": 1, "snapshot": {"id": 1}},
            "data": data}


def _batch_env(children):
    return {"ok": all(c["ok"] for c in children), "operation": "batch",
            "status": "ok", "limitations": [],
            "data": {"results": children}}


class _TempRootMixin:
    def make_root(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "bin").mkdir()
        b = root / "bin" / "sophie"
        b.write_text("#!/bin/sh\nexit 0\n")
        b.chmod(0o755)
        return root

    def adapter(self, root, payload, rc=0, calls_seen=None):
        def runner(argv, cwd, timeout):
            if calls_seen is not None:
                calls_seen.append(argv)
            return rc, (payload if isinstance(payload, str)
                        else json.dumps(payload)), ""
        cfg = SophieConfig(sophie_root=root, db=Path(__file__),
                           enterprise="SYN-MR")
        return SophieAdapter(cfg, runner=runner)


class AdapterBatchTests(_TempRootMixin, unittest.TestCase):
    def test_batch_argv_and_result_order(self):
        root = self.make_root()
        seen = []
        env = _batch_env([_child("freshness"),
                          _child("coverage")])
        a = self.adapter(root, env, calls_seen=seen)
        outs = a.call_batch([("freshness", {}),
                             ("coverage", {})])
        self.assertEqual([o["operation"] for o in outs],
                         ["freshness", "coverage"])
        self.assertEqual(len(seen), 1)          # ONE subprocess
        argv = seen[0]
        self.assertIn("batch", argv)
        payload = json.loads(argv[argv.index("--calls") + 1])
        self.assertEqual([c["op"] for c in payload],
                         ["freshness", "coverage"])

    def test_disallowed_op_rejected_before_dispatch(self):
        root = self.make_root()
        seen = []
        a = self.adapter(root, {}, calls_seen=seen)
        with self.assertRaises(ToolNotAllowed):
            a.call_batch([("arbitrary_sql", {})])
        self.assertEqual(seen, [])              # nothing spawned

    def test_bad_child_envelope_rejected(self):
        root = self.make_root()
        env = _batch_env([_child("freshness"),
                          {"ok": True, "operation": "coverage",
                           # missing status/provenance: invalid
                           }])
        a = self.adapter(root, env)
        with self.assertRaises(ContractViolation):
            a.call_batch([("freshness", {}), ("coverage", {})])

    def test_count_mismatch_contract_violation(self):
        root = self.make_root()
        env = _batch_env([_child("freshness")])     # only 1 of 2
        a = self.adapter(root, env)
        with self.assertRaises(ContractViolation):
            a.call_batch([("freshness", {}), ("coverage", {})])

    def test_empty_and_oversize_rejected(self):
        root = self.make_root()
        a = self.adapter(root, {})
        with self.assertRaises(UsageError):
            a.call_batch([])
        with self.assertRaises(UsageError):
            a.call_batch([("freshness", {})] * 21)


class _BatchingAdapter:
    """Fake adapter that counts batch vs single calls."""
    allowed_ops = {"view_customer_orders", "search_documents", "get_entity"}

    def call_batch(self, calls):
        self.batch_calls.append(calls)
        if self.fail_batch:
            raise TransportError("simulated batch transport failure")
        return [_child(op) for op, _ in calls]

    def call(self, op, args=None):
        self.single_calls.append((op, args))
        if op == "get_entity":
            return _child(op, data={"customer_id": "C9"})
        return _child(op)

    def __init__(self, fail_batch=False):
        self.batch_calls = []
        self.single_calls = []
        self.fail_batch = fail_batch


def _plan(steps, limits=None):
    return {"objective": "o", "intent": "i", "steps": steps,
            "limits": limits or {"max_tool_calls": 10, "deadline_s": 30}}


def _step(sid, tool, args, deps=None):
    return {"id": sid, "tool": tool, "args": args,
            "depends_on": deps or []}


class ExecutorCoalescingTests(unittest.TestCase):
    def test_consecutive_literal_sophie_steps_batched(self):
        ad = _BatchingAdapter()
        plan = _plan([
            _step("s1", "sophie.view_customer_orders",
                  {"customer_id": "SYN-CLI-1000"}),
            _step("s2", "sophie.search_documents", {"query": "SYN-SO-1"}),
        ])
        res = Executor(ad).execute(plan)
        self.assertEqual(len(ad.batch_calls), 1)
        self.assertEqual(len(ad.batch_calls[0]), 2)
        self.assertEqual(ad.single_calls, [])
        self.assertEqual(res.tool_calls, 2)     # honest per-op accounting
        self.assertEqual(res.results["s1"]["status"], "ok")
        self.assertEqual(res.results["s2"]["status"], "ok")

    def test_bound_args_prevent_batching(self):
        ad = _BatchingAdapter()
        plan = _plan([
            _step("s1", "sophie.get_entity", {"entity_id": 1}),
            _step("s2", "sophie.view_customer_orders",
                  {"customer_id": {"from": "s1.customer_id"}}),
        ])
        res = Executor(ad).execute(plan)
        self.assertEqual(ad.batch_calls, [])    # s2 has a binding
        self.assertEqual(len(ad.single_calls), 2)
        self.assertEqual(res.results["s2"]["data"], {"x": 1})
        self.assertEqual(res.tool_calls, 2)

    def test_batch_failure_falls_back_per_call(self):
        ad = _BatchingAdapter(fail_batch=True)
        plan = _plan([
            _step("s1", "sophie.view_customer_orders",
                  {"customer_id": "SYN-CLI-1000"}),
            _step("s2", "sophie.search_documents", {"query": "q"}),
        ])
        res = Executor(ad).execute(plan)
        self.assertEqual(len(ad.batch_calls), 1)
        self.assertEqual(len(ad.single_calls), 2)   # both retried singly
        self.assertTrue(any("per-call fallback" in l
                            for l in res.limitations))
        self.assertEqual(res.results["s1"]["status"], "ok")
        self.assertEqual(res.tool_calls, 2)

    def test_legacy_adapter_without_batch_still_works(self):
        class Legacy(_BatchingAdapter):
            def __getattribute__(self, name):
                if name == "call_batch":
                    raise AttributeError(name)
                return object.__getattribute__(self, name)
        ad = Legacy()
        plan = _plan([
            _step("s1", "sophie.view_customer_orders",
                  {"customer_id": "C1"}),
            _step("s2", "sophie.view_customer_orders",
                  {"customer_id": "C2"}),
        ])
        res = Executor(ad).execute(plan)
        self.assertEqual(len(ad.single_calls), 2)
        self.assertEqual(res.tool_calls, 2)

    def test_budget_still_cuts_into_groups(self):
        ad = _BatchingAdapter()
        plan = _plan([
            _step("s1", "sophie.view_customer_orders",
                  {"customer_id": "C1"}),
            _step("s2", "sophie.view_customer_orders",
                  {"customer_id": "C2"}),
        ], limits={"max_tool_calls": 1, "deadline_s": 30})
        res = Executor(ad).execute(plan)
        # group clamped to remaining budget (1) -> per-call path only
        self.assertLessEqual(res.tool_calls, 1)
        self.assertEqual(ad.batch_calls, [])
