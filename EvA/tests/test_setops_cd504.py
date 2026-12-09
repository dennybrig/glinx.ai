"""CD5-004 tests: closed set algebra, cross-source composition plan,
identifier-variant governance, routing."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eva.calc.setops import SET_OPS, SetOpError  # noqa: E402
from eva.planner.plan import PlanValidationError, build_plan, validate_plan  # noqa: E402
from eva.tools.executor import Executor  # noqa: E402
from eva.interpretation.rules import interpret  # noqa: E402


class SetOpsEngineTests(unittest.TestCase):
    def test_collect_wildcard_path_and_where(self):
        data = {"results": [
            {"doc_key": "a", "doc_mentions": [
                {"etype": "Supplier", "source_id": "SYN-SUP-501"},
                {"etype": "Product", "source_id": "SYN-PRT-9001"}]},
            {"doc_key": "b", "doc_mentions": [
                {"etype": "Supplier", "source_id": "SYN-SUP-501"},
                {"etype": "Supplier", "source_id": "SYN-SUP-500"}]},
        ]}
        out = SET_OPS["collect"](data=data,
                                 path="results.*.doc_mentions.*.source_id",
                                 where=["etype=Supplier"])
        self.assertEqual(out["value"], ["SYN-SUP-500", "SYN-SUP-501"])
        self.assertEqual(out["count"], 2)

    def test_silence_is_absence_not_none(self):
        out = SET_OPS["collect"](data={"results": []},
                                 path="*.doc_mentions.*.source_id")
        self.assertEqual(out["value"], [])

    def test_where_malformed_rejected(self):
        with self.assertRaises(SetOpError):
            SET_OPS["collect"](data={}, path="x", where=["nope"])

    def test_intersect_difference_union_deterministic(self):
        i = SET_OPS["intersect"](left=["b", "a", "c"], right=["c", "b"])
        d = SET_OPS["difference"](left=["b", "a", "c"], right=["c"])
        u = SET_OPS["union"](left=["b"], right=["a", "b"])
        self.assertEqual(i["value"], ["b", "c"])
        self.assertEqual(d["value"], ["a", "b"])
        self.assertEqual(u["value"], ["a", "b"])
        self.assertIn("intersection", i["method"])


class _FakeAdapter:
    """Minimal governed-envelope adapter for plan execution."""

    def __init__(self, docs):
        self.docs = docs       # doc_key -> {etype: [source_ids]}

    def call(self, op, args):
        if op == "search_documents":
            hits = [{"doc_key": k, "title": k, "version": 1,
                     "locator": f"doc:{i}:passage:1",
                     "text": "x", "text_sha256": "0" * 16, "rank": 0,
                     "mentions": [],
                     "doc_mentions": [
                         {"etype": et, "source_id": sid,
                          "display_name": sid}
                         for sid in sids]}
                    for i, (k, sids_by_et) in enumerate(self.docs.items())
                    for et, sids in sids_by_et.items()
                    if any(t in args["query"] for t in ("conformidad",
                                                        "precios"))]
            hits = hits[:args.get("limit", 10)]
            return {"status": "ok" if hits else "no_data",
                    "data": {"query": args["query"], "results": hits}}
        if op == "find_entity":
            return {"status": "ok",
                    "data": {"candidates": [
                        {"id": 1, "etype": args["etype"],
                         "display_name": "Synthetic Supplier SA",
                         "source_id": args["name"]}],
                        "count": 1, "truncated": False}}
        raise AssertionError(f"unexpected op {op}")


class CrossSourcePlanTests(unittest.TestCase):
    def test_shared_topic_plan_executes_to_intersection(self):
        plan = build_plan(
            "shared_documentary_topic",
            {"entity_type": "Supplier",
             "topic_a": "price_notice", "topic_b": "quality_nonconformity"})
        self.assertEqual(len(plan["steps"]), 5)
        tools = [st["tool"] for st in plan["steps"]]
        self.assertIn("setop.intersect", tools)
        validate_plan(plan)

    def test_plan_rejects_uncontrolled_topic(self):
        with self.assertRaises(PlanValidationError):
            build_plan("shared_documentary_topic",
                       {"entity_type": "Supplier",
                        "topic_a": "whatever", "topic_b": "price_notice"})

    def test_plan_rejects_unknown_entity_type(self):
        with self.assertRaises(PlanValidationError):
            build_plan("shared_documentary_topic",
                       {"entity_type": "Warehouse",
                        "topic_a": "price_notice",
                        "topic_b": "quality_nonconformity"})

    def test_routing_requires_marker_topics_and_entity(self):
        r = interpret("Which supplier has BOTH a price-notice document "
                      "and a quality non-conformity email on file?")
        self.assertEqual(r.intent, "shared_documentary_topic")
        self.assertEqual(r.args["entity_type"], "Supplier")
        # no conjunction marker -> NOT the cross-source intent
        r2 = interpret("Show me the price notice for supplier SYN-SUP-501")
        self.assertNotEqual(r2.intent, "shared_documentary_topic")
        # marker but only one topic -> normal routing
        r3 = interpret("List both open orders for customer SYN-CLI-1000")
        self.assertNotEqual(r3.intent, "shared_documentary_topic")

    def test_es_routing(self):
        r = interpret("¿Qué parte con no conformidad abierta requiere "
                      "además liberación de Calidad para devoluciones?")
        self.assertEqual(r.intent, "shared_documentary_topic")
        self.assertEqual(r.args["entity_type"], "Product")
        self.assertEqual(set(r.args.values()) >=
                         {"quality_nonconformity", "returns_release"},
                         True)


class IdentifierVariantTests(unittest.TestCase):
    def test_canonical_id_gets_no_variant_step(self):
        plan = build_plan("count_orders_for_customer",
                          {"customer_id": "SYN-CLI-1000"})
        self.assertNotIn("snear", [st["id"] for st in plan["steps"]])

    def test_variant_id_gets_conditional_near_lookup(self):
        plan = build_plan("purchase_orders_for_supplier",
                          {"supplier_id": "SYN-SUP-502-0"})
        sn = [st for st in plan["steps"] if st["id"] == "snear"]
        self.assertEqual(len(sn), 1)
        self.assertEqual(sn[0]["args"]["name"], "SYN-SUP-502")
        self.assertEqual(sn[0]["when"]["op"], "status")

    def test_executor_skips_near_lookup_when_found(self):
        plan = build_plan("purchase_orders_for_supplier",
                          {"supplier_id": "SYN-SUP-502-0"})
        calls = []

        class A(_FakeAdapter):
            def call(self, op, args):
                calls.append((op, args))
                if op == "view_supplier_orders":
                    return {"status": "ok", "data": {
                        "supplier": {"source_id": args["supplier_id"]},
                        "orders": [], "count": 0}}
                return super().call(op, args)

        out = Executor(A({})).execute(plan)
        self.assertEqual(out.results["snear"]["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
