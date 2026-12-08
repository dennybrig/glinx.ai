"""CD3-09 EvA side: document-level complaint->inventory chain."""
import unittest

from eva.calc.engine import CALC_OPS
from eva.planner.plan import build_plan
from eva.errors import PlanValidationError


class PlanShapeTests(unittest.TestCase):
    def setUp(self):
        self.plan = build_plan("complaint_inventory_research",
                               {"query": "queja calidad cascos"})

    def test_chain_is_document_level_and_bounded(self):
        tools = [s["tool"] for s in self.plan["steps"]]
        self.assertEqual(tools, [
            "sophie.search_documents", "calc.collect_document_ids",
            "sophie.view_document", "calc.mentioned_parts",
            "sophie.view_product_inventory"])
        s3 = self.plan["steps"][2]
        self.assertEqual(s3["foreach"]["max_items"], 4)
        s5 = self.plan["steps"][4]
        self.assertEqual(s5["foreach"]["max_items"], 5)
        # worst-case tool calls fit the plan budget
        self.assertLessEqual(1 + 4 + 5, self.plan["limits"]
                             ["max_tool_calls"])

    def test_inventory_is_conditional_on_real_links(self):
        s5 = self.plan["steps"][4]
        self.assertEqual(s5["when"], {"from": "s4.count",
                                      "op": "non_empty"})
        # s4 consumes document-level links, not passage regexes
        s4 = self.plan["steps"][3]
        self.assertEqual(s4["args"]["items"], {"from": "s3.items"})


class CalcUnitTests(unittest.TestCase):
    def test_collect_document_ids_dedupes_and_filters(self):
        f = CALC_OPS["collect_document_ids"]
        r = f(rows=[{"document_id": 3}, {"document_id": 3},
                    {"document_id": "x"}, {"document_id": -1},
                    {"nope": 1}, {"document_id": 5}])
        self.assertEqual(r["value"], [3, 5])
        self.assertEqual(r["count"], 2)

    def test_mentioned_parts_product_only_and_counts_skips(self):
        f = CALC_OPS["mentioned_parts"]
        items = [
            {"status": "ok", "data": {"mentions": [
                {"etype": "Product", "source_id": "SYN-PRT-9001"},
                {"etype": "SalesOrder", "source_id": "SYN-SO-1"},
                {"etype": "Product", "display_name": "no id"}]}},
            {"status": "no_data", "data": None},
            {"status": "ok", "data": {"mentions": [
                {"etype": "Product", "source_id": "SYN-PRT-9001"},
                {"etype": "Product", "source_id": "SYN-PRT-9002"}]}},
        ]
        r = f(items=items)
        self.assertEqual(r["value"], ["SYN-PRT-9001", "SYN-PRT-9002"])
        self.assertEqual(r["iterations_skipped"], 1)
        self.assertEqual(r["count"], 2)

    def test_mentioned_parts_empty_is_honest(self):
        f = CALC_OPS["mentioned_parts"]
        self.assertEqual(f(items=[])["value"], [])
        self.assertEqual(f(items=[{"status": "error"}])["value"], [])


if __name__ == "__main__":
    unittest.main()
