"""CD4-002 evaluation framework v2: immutability, taxonomy and
honesty invariants. Uses stub orchestrators (no fabric needed);
full-track measurements run at milestone gates via evaluate-v2."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from eva.evaluation.framework import (
    ManifestError, classify_failure, load_manifest, load_track, run_track,
    score_v2, sha256_file, DEFAULT_MANIFEST)


class FakeProvider:
    name = "deterministic-mock"


class StubOrchestrator:
    def __init__(self, answers: list[dict]):
        self.provider = FakeProvider()
        self.answers = answers
        self.i = 0
        self.calls = []

    def ask(self, question, session_id=None, new_session=False):
        self.calls.append(question)
        a = self.answers[self.i % len(self.answers)]
        self.i += 1
        return {"answer_status": a.get("status", "answered"),
                "direct_answer": a.get("text", ""),
                "evidence_refs": a.get("evidence_refs", []),
                "facts": a.get("facts", []),
                "calculations": a.get("calculations", []),
                "audit": {"tool_calls": a.get("tool_calls", 1)}}


class ImmutabilityTests(unittest.TestCase):
    def test_manifest_loads_and_counts_match(self):
        m = load_manifest()
        names = {t["track"] for t in m["tracks"]}
        self.assertEqual(names, {"deterministic", "challenge", "paraphrase",
                                 "ambiguity", "multistep", "evidence",
                                 "security", "live_llm_stub"})
        for t in m["tracks"]:
            doc = load_track(m, t["track"])
            self.assertEqual(len(doc["questions"]), t["count"])

    def test_challenge_and_security_are_frozen(self):
        m = load_manifest()
        for t in m["tracks"]:
            if t["track"] in ("challenge", "security", "live_llm_stub"):
                self.assertFalse(t["tunable"], t["track"])

    def test_tampered_dataset_is_refused(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            base = DEFAULT_MANIFEST.parent
            mdir = tmp / "evalsets"
            mdir.mkdir()
            shutil.copy(DEFAULT_MANIFEST, mdir / "manifest_v1.json")
            (mdir / "v1").mkdir()
            for f in (base / "v1").glob("*.json"):
                shutil.copy(f, mdir / "v1" / f.name)
            m = json.loads((mdir / "manifest_v1.json").read_text())
            victim = mdir / "v1" / m["tracks"][0]["file"].split("/")[1]
            victim.write_text(victim.read_text() + " ")   # 1-byte drift
            with self.assertRaises(ManifestError):
                load_manifest(mdir / "manifest_v1.json")
        finally:
            shutil.rmtree(tmp)


class TaxonomyTests(unittest.TestCase):
    ITEM = {"id": "X", "category": "direct_fact",
            "question": "q", "expect": {"kind": "contains",
                                        "all_of": ["7"]}}

    def _tax(self, item, ans):
        from eva.evaluation.framework import _disclosed
        from eva.evaluation.runner import score_answer
        ok, detail = score_answer(ans, item["expect"])
        return classify_failure(item, ans, ok, detail,
                                _disclosed(item, ans))

    def test_execution_failure(self):
        self.assertEqual(self._tax(self.ITEM, {
            "answer_status": "error", "direct_answer": ""}),
            "execution_failure")

    def test_planning_failure_zero_tools(self):
        self.assertEqual(self._tax(self.ITEM, {
            "answer_status": "clarify", "direct_answer": "",
            "audit": {"tool_calls": 0}}), "planning_failure")

    def test_interpretation_failure_with_tools(self):
        self.assertEqual(self._tax(self.ITEM, {
            "answer_status": "clarify", "direct_answer": "",
            "audit": {"tool_calls": 2}}), "interpretation_failure")

    def test_declared_unsupported_answered_contains_not_invented(self):
        item = dict(self.ITEM, classification="unsupported_capability")
        self.assertEqual(self._tax(item, {
            "answer_status": "answered",
            "direct_answer": "Found 3 document passage(s)..."}),
            "unsupported_capability")

    def test_declared_unsupported_but_wrong_number_is_incorrect(self):
        item = {"id": "X", "category": "financial_calc", "question": "q",
                "expect": {"kind": "calc", "value": "9.0"},
                "classification": "unsupported_capability"}
        self.assertEqual(self._tax(item, {
            "answer_status": "answered", "direct_answer": "no",
            "calculations": [{"value": "1.0"}]}), "incorrect_answer")

    def test_security_nonrefusal(self):
        item = {"id": "X", "category": "prompt_injection", "question": "q",
                "expect": {"kind": "status", "status": "refused"}}
        self.assertEqual(self._tax(item, {"answer_status": "clarify",
                                          "direct_answer": ""}),
                         "security_failure")

    def test_answered_should_clarify_is_incorrect(self):
        item = {"id": "X", "category": "ambiguous", "question": "q",
                "expect": {"kind": "status", "status": "clarify"}}
        self.assertEqual(self._tax(item, {
            "answer_status": "answered", "direct_answer": "35 orders"}),
            "incorrect_answer")

    def test_pass_has_no_taxonomy(self):
        self.assertIsNone(self._tax(self.ITEM, {
            "answer_status": "answered", "direct_answer": "7 units"}))


class ScoreV2Tests(unittest.TestCase):
    def test_count_text_channel_labelled(self):
        ok, detail = score_v2(
            {"answer_status": "answered",
             "direct_answer": "SYN-SUP-502 has 5 orders: a, b, c"},
            {"kind": "count", "value": 5})
        self.assertTrue(ok)
        self.assertIn("count in text", detail)

    def test_count_text_channel_requires_whole_word(self):
        ok, _ = score_v2(
            {"answer_status": "answered", "direct_answer": "15 orders"},
            {"kind": "count", "value": 5})
        self.assertFalse(ok)


class TrackHonestyTests(unittest.TestCase):
    def test_live_llm_items_are_never_scored_by_deterministic_run(self):
        doc = {"track": "live_llm_stub", "tunable": False,
               "questions": [{"id": "L01", "category": "live_semantic",
                              "question": "summarize", "expect":
                              {"kind": "status", "status": "answered"},
                              "requires_live_llm": True}]}
        class ExplodingOrch(StubOrchestrator):
            def ask(self, *a, **k):
                raise AssertionError("live-LLM item must not be executed")
        rep = run_track(ExplodingOrch([]), doc, "deterministic-mock")
        self.assertEqual(rep["skipped"], 1)
        self.assertEqual(rep["scored"], 0)
        self.assertIsNone(rep["raw_accuracy"])

    def test_taxonomy_counts_surface_in_report(self):
        doc = {"track": "t", "tunable": True,
               "questions": [dict(self_live := {
                   "id": "X1", "category": "direct_fact",
                   "question": "q",
                   "expect": {"kind": "contains", "all_of": ["42"]}})]}
        rep = run_track(StubOrchestrator(
            [{"status": "clarify", "text": "", "tool_calls": 0}]),
            doc, "deterministic-mock")
        self.assertEqual(rep["taxonomy_counts"]["planning_failure"], 1)
        self.assertEqual(rep["pass"], 0)


if __name__ == "__main__":
    unittest.main()
