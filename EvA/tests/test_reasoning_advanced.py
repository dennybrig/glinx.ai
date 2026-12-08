"""CD3-007: advanced multi-step reasoning — conditional execution,
bounded iteration, duplicate-call elimination, batch-coalescing safety,
plan validation for the new constructs, and the two new calculation
operations.

These tests exercise the executor against stub transports ONLY: no
SOPHiE database, no model. Every guarantee asserted here is structural
(what the engine may NEVER do) or exact-arithmetic (what it MUST do).
"""
import json
import unittest

from eva.planner.plan import (FOREACH_MAX, MAX_STEPS, WHEN_OPS,
                              PlanValidationError, build_plan,
                              validate_plan)
from eva.tools.executor import Executor, _dig, _MISSING


def _env(status="ok", data=None, limitations=None):
    return {"status": status, "data": data or {},
            "limitations": limitations or [], "evidence_ids": []}


def _no_item_templates(args: dict) -> bool:
    """True when no value anywhere in args is a raw {'item': ...} dict
    (such a dict reaching the transport means an unresolved template)."""
    def walk(v):
        if isinstance(v, dict):
            if set(v) == {"item"}:
                return False
            return all(walk(x) for x in v.values())
        if isinstance(v, list):
            return all(walk(x) for x in v)
        return True
    return walk(args)


class _Stub:
    """Per-call transport stub; records every resolved call."""

    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls: list[tuple] = []

    def call(self, op, args):
        self.calls.append((op, dict(args)))
        assert _no_item_templates(args), \
            f"unresolved item template reached transport for {op}"
        r = self.responses.get(op)
        if callable(r):
            return r(args)
        return r if r is not None else _env("no_data")


class _BatchStub(_Stub):
    def __init__(self, responses=None):
        super().__init__(responses)
        self.batch_groups = 0

    def call_batch(self, calls):
        self.batch_groups += 1
        return [self.call(op, args) for op, args in calls]


def _plan(steps, max_calls=10, deadline=30):
    return {"objective": "t", "intent": "x", "steps": steps,
            "limits": {"max_steps": MAX_STEPS, "max_tool_calls": max_calls,
                       "deadline_s": deadline}}


def _lit(sid, op, args=None, **kw):
    return {"id": sid, "tool": f"sophie.{op}", "args": args or {},
            "depends_on": [], "provides": sid, **kw}


GROUPS = [{"group_source_id": f"SYN-CLI-100{i}"} for i in range(4)]


class WhenGateTests(unittest.TestCase):
    def _two_step(self, when, s1_data=None, s1_status="ok"):
        return _plan([
            _lit("s1", "coverage"),
            {"id": "s2", "tool": "sophie.freshness", "args": {},
             "depends_on": ["s1"], "provides": "f", "when": when},
        ]), {"coverage": _env(s1_status, s1_data or {"count": 3}),
             "freshness": _env("ok", {"snapshot": "S1"})}

    def test_condition_true_fires(self):
        p, resp = self._two_step({"from": "s1.count", "op": "gt",
                                  "value": 0})
        a = _Stub(resp)
        r = Executor(a).execute(p)
        self.assertEqual(r.results["s2"]["status"], "ok")
        self.assertEqual(len(a.calls), 2)

    def test_condition_false_skips_with_disclosed_reason(self):
        p, resp = self._two_step({"from": "s1.count", "op": "gt",
                                  "value": 99})
        a = _Stub(resp)
        r = Executor(a).execute(p)
        self.assertEqual(r.results["s2"]["status"], "skipped")
        self.assertIn("condition not met",
                      r.results["s2"]["limitations"][0])
        # the skipped step's operation was NEVER invoked
        self.assertEqual([op for op, _ in a.calls], ["coverage"])

    def test_non_empty_op_on_lists(self):
        p, resp = self._two_step({"from": "s1.items", "op": "non_empty"},
                                 s1_data={"items": []})
        r = Executor(_Stub(resp)).execute(p)
        self.assertEqual(r.results["s2"]["status"], "skipped")
        p, resp = self._two_step({"from": "s1.items", "op": "non_empty"},
                                 s1_data={"items": [1]})
        r = Executor(_Stub(resp)).execute(p)
        self.assertEqual(r.results["s2"]["status"], "ok")

    def test_status_op(self):
        p, resp = self._two_step({"from": "s1", "op": "status",
                                  "value": "partial"})
        r = Executor(_Stub(resp)).execute(p)   # s1 is ok, not partial
        self.assertEqual(r.results["s2"]["status"], "skipped")

    def test_unevaluable_predicate_conservatively_skips(self):
        p, resp = self._two_step({"from": "s1.no_such_field",
                                  "op": "gt", "value": 1})
        a = _Stub(resp)
        r = Executor(a).execute(p)
        self.assertEqual(r.results["s2"]["status"], "skipped")
        self.assertIn("not present", r.results["s2"]["limitations"][0])

    def test_upstream_not_ok_blocks_predicate(self):
        p, resp = self._two_step({"from": "s1.count", "op": "gt",
                                  "value": 0}, s1_status="error")
        # dependency check already skips it; condition must not fire
        a = _Stub(resp)
        r = Executor(a).execute(p)
        self.assertEqual(r.results["s2"]["status"], "skipped")
        self.assertEqual([op for op, _ in a.calls], ["coverage"])


class ForeachTests(unittest.TestCase):
    def _foreach_plan(self, max_items=3, groups=None, max_calls=10,
                      **step_kw):
        data = {"groups": GROUPS if groups is None else groups}
        return _plan([
            _lit("s1", "metric_query"),
            {"id": "s2", "tool": "sophie.view_customer_orders",
             "args": {"customer_id": {"item": "group_source_id"}},
             "depends_on": ["s1"], "provides": "per",
             "foreach": {"from": "s1.groups", "max_items": max_items},
             **step_kw},
        ], max_calls=max_calls), {"metric_query": _env("ok", data)}

    def _ok_orders(self, args):
        return _env("ok", {"orders": [
            {"sales_order_no": "SYN-SO-1",
             "lines": [{"part_no": "SYN-PRT-9001"}]}]})

    def test_bounded_by_max_items(self):
        ten = [{"group_source_id": f"C{i}"} for i in range(10)]
        p, resp = self._foreach_plan(max_items=3, groups=ten)
        a = _Stub({**resp, "view_customer_orders": self._ok_orders})
        r = Executor(a).execute(p)
        self.assertEqual(len(a.calls) - 1, 3)          # fan-out capped
        self.assertEqual(r.results["s2"]["data"]["expanded"], 3)
        self.assertTrue(r.results["s2"]["data"]["list_truncated"])

    def test_duplicate_items_call_once(self):
        dup = [{"group_source_id": "C1"}, {"group_source_id": "C1"},
               {"group_source_id": "C2"}]
        p, resp = self._foreach_plan(max_items=3, groups=dup)
        a = _Stub({**resp, "view_customer_orders": self._ok_orders})
        r = Executor(a).execute(p)
        self.assertEqual(len(a.calls) - 1, 2)
        self.assertEqual(r.results["s2"]["data"]["deduped"], 1)

    def test_tool_call_budget_is_respected_mid_fanout(self):
        p, resp = self._foreach_plan(max_items=10,
                                     groups=[{"group_source_id": f"C{i}"}
                                             for i in range(8)],
                                     max_calls=3)
        a = _Stub({**resp, "view_customer_orders": self._ok_orders})
        r = Executor(a).execute(p)
        self.assertLessEqual(r.tool_calls, 3)
        self.assertTrue(any("budget" in x for x in r.limitations),
                        "budget cut must be disclosed")

    def test_item_missing_referenced_field_is_counted_not_silent(self):
        bad = [{"group_source_id": "C1"}, {"other": 1}]
        p, resp = self._foreach_plan(groups=bad)
        a = _Stub({**resp, "view_customer_orders": self._ok_orders})
        r = Executor(a).execute(p)
        sk = r.results["s2"]["data"]["skipped_items"]
        self.assertEqual(len(sk), 1)
        self.assertEqual(sk[0]["position"], 1)

    def test_all_iterations_no_data_marks_step_no_data(self):
        p, resp = self._foreach_plan()
        r = Executor(_Stub(resp)).execute(p)   # stub: no_data default
        self.assertEqual(r.results["s2"]["status"], "no_data")
        self.assertTrue(r.no_data)

    def test_optional_foreach_no_data_is_disclosed_not_poisoning(self):
        p, resp = self._foreach_plan(optional=True)
        r = Executor(_Stub(resp)).execute(p)
        self.assertFalse(r.no_data)
        self.assertTrue(any("optional" in x for x in r.limitations))

    def test_foreach_uses_batch_transport_when_available(self):
        p, resp = self._foreach_plan(max_items=3)
        a = _BatchStub({**resp,
                        "view_customer_orders": self._ok_orders})
        r = Executor(a).execute(p)
        self.assertEqual(r.results["s2"]["data"]["expanded"], 3)
        self.assertGreaterEqual(a.batch_groups, 1)


class BatchCoalescingSafetyTests(unittest.TestCase):
    """A transport batch must never execute a conditional step whose
    gate has not been evaluated, nor carry an unresolved item
    template."""

    def test_conditional_step_never_joins_a_batch(self):
        plan = _plan([
            _lit("s1", "coverage"),
            _lit("s2", "freshness",
                 when={"from": "s1.count", "op": "eq", "value": 999}),
            _lit("s3", "capabilities"),
        ])
        a = _BatchStub({"coverage": _env("ok", {"count": 1})})
        r = Executor(a).execute(plan)
        self.assertEqual(r.results["s2"]["status"], "skipped")
        ops = [op for op, _ in a.calls]
        self.assertNotIn("freshness", ops)   # gate held BEFORE transport

    def test_foreach_step_never_joins_a_batch_as_template(self):
        plan = _plan([
            _lit("s0", "coverage"),
            _lit("s1", "metric_query"),
            {"id": "s2", "tool": "sophie.view_customer_orders",
             "args": {"customer_id": {"item": "group_source_id"}},
             "depends_on": [], "provides": "per",
             "foreach": {"from": "s1.groups", "max_items": 3}},
        ])
        a = _BatchStub({
            "metric_query": _env("ok", {"groups": GROUPS}),
            "view_customer_orders": lambda args: _env(
                "ok", {"orders": [], "echo": args}),
        })
        r = Executor(a).execute(plan)
        # every recorded call had the item RESOLVED to a string
        fan = [args for op, args in a.calls
               if op == "view_customer_orders"]
        self.assertEqual(len(fan), 3)   # max_items=3 over 4 groups
        self.assertEqual(
            sorted(args["customer_id"] for args in fan),
            sorted(g["group_source_id"] for g in GROUPS[:3]))


class DigPathTests(unittest.TestCase):
    def test_list_digit_indexing(self):
        data = {"items": [{"params": {"cid": "C2"}},
                          {"params": {"cid": "C9"}}]}
        self.assertEqual(_dig(data, "items.1.params.cid"), "C9")
        self.assertIs(_dig(data, "items.5.params.cid"), _MISSING)
        self.assertIs(_dig(data, "nope.0"), _MISSING)


class ValidationNegativeTests(unittest.TestCase):
    def _assert_rejected(self, steps, needle=""):
        with self.assertRaises(PlanValidationError) as cm:
            validate_plan(_plan(steps))
        if needle:
            self.assertIn(needle, str(cm.exception))

    def test_foreach_only_on_sophie(self):
        self._assert_rejected([
            _lit("s1", "coverage"),
            {"id": "s2", "tool": "calc.count", "args": {},
             "depends_on": [], "provides": "c",
             "foreach": {"from": "s1.groups", "max_items": 3}},
        ], "sophie")

    def test_max_items_bounds(self):
        for mi in (0, FOREACH_MAX + 1, "3"):
            self._assert_rejected([
                _lit("s1", "coverage"),
                {"id": "s2", "tool": "sophie.view_customer_orders",
                 "args": {"customer_id": {"item": "x"}},
                 "depends_on": [], "provides": "c",
                 "foreach": {"from": "s1.groups", "max_items": mi}},
            ], "max_items")

    def test_foreach_exact_keys(self):
        self._assert_rejected([
            _lit("s1", "coverage"),
            {"id": "s2", "tool": "sophie.view_customer_orders",
             "args": {"customer_id": {"item": "x"}},
             "depends_on": [], "provides": "c",
             "foreach": {"from": "s1.groups", "max_items": 3,
                         "retries": 1}},
        ], "exactly")

    def test_when_op_closed_set(self):
        self.assertNotIn("regex", WHEN_OPS)
        self._assert_rejected([
            _lit("s1", "coverage"),
            _lit("s2", "freshness",
                 when={"from": "s1.x", "op": "regex", "value": "a"}),
        ], "when.op")

    def test_when_forward_reference_only(self):
        self._assert_rejected([
            _lit("s1", "coverage", when={"from": "s2.x", "op": "eq",
                                         "value": 1}),
            _lit("s2", "freshness"),
        ])

    def test_item_outside_foreach_rejected(self):
        self._assert_rejected([
            _lit("s1", "coverage"),
            _lit("s2", "view_customer_orders",
                 {"customer_id": {"item": "x"}}),
        ], "foreach")

    def test_optional_must_be_boolean(self):
        self._assert_rejected([_lit("s1", "coverage", optional="yes")],
                              "boolean")


class PlanEngineTests(unittest.TestCase):
    ORIGINAL_INTENTS = {
        "count_orders_for_customer": {"customer_id": "SYN-CLI-1000"},
        "list_products_for_customer": {"customer_id": "SYN-CLI-1000"},
        "total_order_value_for_customer": {"customer_id": "SYN-CLI-1000"},
        "order_total": {"sales_order_no": "SYN-SO-30250011"},
        "purchase_orders_for_supplier": {"supplier_id": "SYN-SUP-500"},
        "invoices_for_order": {"sales_order_no": "SYN-SO-30250011"},
        "inventory_for_product": {"part_no": "SYN-PRT-9001"},
        "suppliers_for_product": {"part_no": "SYN-PRT-9001"},
        "entity_profile": {"source_system": "ERP-CSV",
                           "id_type": "Customer:ERP",
                           "raw_value": "SYN-CLI-1000"},
        "document_search": {"query": "quality complaint"},
        "order_documentary_context":
            {"sales_order_no": "SYN-SO-30250011"},
        "candidate_relationships": {"limit": 20},
        "unresolved_references": {}, "conflicts_report": {},
        "missing_information": {}, "data_freshness": {},
        "data_coverage": {}, "capabilities": {},
    }

    def test_pre_existing_plans_unchanged_by_new_constructs(self):
        """The when/foreach/optional keys are emitted ONLY when set:
        every v0/v1/v2 plan must serialize without them, so previously
        verified behaviour cannot be perturbed."""
        for intent, args in self.ORIGINAL_INTENTS.items():
            plan = build_plan(intent, args)
            for st in plan["steps"]:
                self.assertNotIn("when", st, intent)
                self.assertNotIn("foreach", st, intent)
                self.assertNotIn("optional", st, intent)

    def test_top_customers_with_products_is_bounded(self):
        plan = build_plan("top_customers_with_products", {"n": 4})
        s2 = next(s for s in plan["steps"] if "foreach" in s)
        self.assertEqual(s2["foreach"]["max_items"], 4)
        self.assertLessEqual(s2["foreach"]["max_items"], FOREACH_MAX)
        self.assertEqual(s2["args"]["customer_id"],
                         {"item": "group_source_id"})

    def test_top_n_above_cap_clarifies_not_plans(self):
        from eva.interpretation.rules import interpret
        r = interpret("Top 50 customers by order value")
        self.assertIsNotNone(r.clarify)
        self.assertIn("capped", r.clarify)

    def test_complaint_research_conditional_linkage(self):
        plan = build_plan("complaint_inventory_research",
                          {"query": "quality complaint SYN-PRT-9001"})
        s3 = plan["steps"][2]
        self.assertEqual(s3["when"]["op"], "non_empty")
        self.assertEqual(s3["foreach"]["from"], "s2.value")


class NewCalcOpTests(unittest.TestCase):
    def test_extract_ids_regex_identity_only(self):
        from eva.calc.engine import CALC_OPS
        f = CALC_OPS["extract_ids"]
        out = f(texts=[{"text": "part SYN-PRT-9001 was damaged"},
                       {"text": "no identifiers here"}], kind="part")
        self.assertEqual(out["value"], ["SYN-PRT-9001"])
        self.assertEqual(out["passages_scanned"], 2)
        self.assertEqual(f(texts=["nothing"], kind="part")["value"], [])

    def test_products_per_customer_skips_failed_iterations(self):
        from eva.calc.engine import CALC_OPS
        f = CALC_OPS["products_per_customer"]
        items = [
            {"params": {"customer_id": "C1"}, "status": "ok",
             "data": {"orders": [
                 {"sales_order_no": "O1",
                  "lines": [{"product": "P1"}]}]}},
            {"params": {"customer_id": "C2"}, "status": "no_data"},
        ]
        out = f(items=items)
        self.assertEqual(len(out["value"]), 1)
        self.assertEqual(out["iterations_skipped"], 1)
        self.assertEqual(out["value"][0]["products"], ["P1"])


class InterpreterContractTests(unittest.TestCase):
    def test_period_comparison_refuses_single_period(self):
        from eva.interpretation.rules import interpret
        r = interpret("Compare sales order value between periods")
        self.assertIsNotNone(r.clarify)
        self.assertIn("TWO explicit", r.clarify)

    def test_period_bounds_locale_independent(self):
        from eva.interpretation.rules import interpret
        en = interpret("Compare order count between January 2025 and "
                       "February 2025")
        es = interpret("Compara numero de pedidos entre enero 2025 y "
                       "febrero 2025")
        self.assertEqual(en.args, es.args)
        self.assertEqual(en.args["period_a_to"], "2025-01-31")
        self.assertEqual(en.args["period_b_to"], "2025-02-28")


if __name__ == "__main__":
    unittest.main()
