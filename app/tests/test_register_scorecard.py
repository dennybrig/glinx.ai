import copy
import sys
import os
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app/evaluation"))
from run_registers import Harness, HERE, FIXTURE, RawFixture, load_cases, score_case


class ScorecardTests(unittest.TestCase):
    def test_score_from_raw_records_fails_on_invented_claim_or_missing_evidence(self):
        cases, _ = load_cases(HERE / "development-tasks.json", None)
        task = cases[0]
        with tempfile.TemporaryDirectory() as temp:
            harness = Harness(Path(temp))
            try:
                scored = score_case(harness, task, "replay")
                self.assertTrue(scored["passed"])
                turn = scored["turns"][0]
                truth = RawFixture(FIXTURE, task["layout"], task["role"])
                extra = copy.deepcopy(turn["answer"])
                extra["direct_answer"] += "\nThe losses total USD 20000."
                self.assertIn(
                    "unsupported text claim",
                    truth.grade(extra, task["expect"], turn["proofs"])[0],
                )
                self.assertFalse(
                    truth.grade(turn["answer"], task["expect"], [])[0] == []
                )
                wrong_language = copy.deepcopy(scored)
                wrong_language["turns"][0]["trace"]["finish"]["language"] = "es"
                self.assertIn(
                    "response language",
                    score_case(harness, task, "replay", wrong_language)["failures"],
                )
            finally:
                harness.close()

    def test_missing_value_needs_matching_raw_records(self):
        task = {
            "id": "registered-null",
            "layout": "sierra",
            "role": "analyst",
            "category": "missing",
            "language": "en",
            "question": "When was P-519 entered?",
            "expect": {
                "kind": "missing",
                "dataset": "orders",
                "fields": ["entered_at"],
                "where": {"order_id": "P-519"},
            },
        }
        with tempfile.TemporaryDirectory() as temp:
            harness = Harness(Path(temp))
            try:
                scored = score_case(harness, task, "replay")
                self.assertTrue(scored["passed"], scored["failures"])
                turn = scored["turns"][0]
                wrong_order = dict(task["expect"], where={"order_id": "P-107"})
                truth = RawFixture(FIXTURE, task["layout"], task["role"])
                self.assertIn(
                    "schema evidence",
                    truth.grade(turn["answer"], wrong_order, turn["proofs"])[0],
                )
            finally:
                harness.close()

    def test_benchmark_records_one_and_four_turns_with_scripted_transport(self):
        from test_governed_browser import ScriptedEndpoint
        from register_benchmark import measure
        from run_registers import reference_actions

        model = ScriptedEndpoint()
        self.addCleanup(model.close)
        cases, _ = load_cases(HERE / "development-tasks.json", None)
        task = cases[0]

        def action(messages):
            if len(messages) == 2:
                return reference_actions(task["expect"])[0]
            return {"op": "answer", "use": [0], "language": "en"}

        model.script(*[action for _ in range(10)])
        config = {
            "EVA_LOCAL_LLM_MODEL": "scripted-transport",
            "EVA_LOCAL_LLM_CONCURRENCY": "4",
            "EVA_LOCAL_LLM_BASE_URL": f"http://127.0.0.1:{model.port}/v1",
        }
        with patch.dict(os.environ, config), tempfile.TemporaryDirectory() as temp:
            h = Harness(Path(temp))
            try:
                loads = measure(
                    h, task, None, RawFixture(FIXTURE, task["layout"], task["role"])
                )
                self.assertEqual([g["verified_turns"] for g in loads], [1, 4])
                for load in loads:
                    self.assertGreater(load["peak_sampled_memory"]["host_used_mib"], 0)
                    for turn in load["turns"]:
                        self.assertIsNotNone(turn["first_token_ms"])
                        self.assertLessEqual(
                            turn["first_token_ms"], turn["completion_ms"]
                        )
            finally:
                h.close()
