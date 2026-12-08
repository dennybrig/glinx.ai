"""CD3-08: machine plans may never decide candidate relationships.

The guard is structural: it reads the human_only flag from the shared
contract, so a contract edit cannot silently widen machine authority
without also editing the contract file (which the drift tests police).
"""
import unittest

from eva.planner.plan import _HUMAN_ONLY_OPS, validate_plan
from eva.errors import PlanValidationError


def _plan(steps):
    return {"objective": "t", "intent": "x", "steps": steps,
            "limits": {"max_steps": 8, "max_tool_calls": 10,
                       "deadline_s": 30}}


class HumanOnlyGuardTests(unittest.TestCase):
    def test_candidate_decide_is_the_declared_human_only_op(self):
        self.assertEqual(_HUMAN_ONLY_OPS, frozenset(
            {"sophie.candidate_decide"}))

    def test_plan_containing_candidate_decide_is_rejected(self):
        with self.assertRaises(PlanValidationError) as cm:
            validate_plan(_plan([{
                "id": "s1", "tool": "sophie.candidate_decide",
                "args": {"relationship_id": 7, "decision": "confirmed",
                         "decided_by": "model"},
                "depends_on": [], "provides": "x"}]))
        self.assertIn("human-only", str(cm.exception))

    def test_review_queue_remains_machine_readable(self):
        validate_plan(_plan([{
            "id": "s1", "tool": "sophie.view_review_queue",
            "args": {"limit": 10}, "depends_on": [],
            "provides": "queue"}]))


if __name__ == "__main__":
    unittest.main()
