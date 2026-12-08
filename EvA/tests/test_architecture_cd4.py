"""CD4-012/013: UI backend contracts and cross-engine architecture
drift. Build-time source/contract checks only — no engine imports
(EvA consumes SOPHiE subprocess-only; that boundary is itself asserted
here)."""
import json
import re
import unittest
from pathlib import Path

EVA_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EVA_ROOT.parent
CONTRACT_PATH = EVA_ROOT / "schema" / "sophie_eva_contract_v1.json"
UI_CONTRACT_PATH = EVA_ROOT / "schema" / "glinx_ui_contracts_v1.json"
INTENTS_PATH = EVA_ROOT / "schema" / "eva_intents_v1.json"
EVA_SRC = EVA_ROOT / "eva"
SOPHIE_SRC = REPO_ROOT / "SOPHiE" / "sophie"
EDDIE_SRC = REPO_ROOT / "EDDiE" / "eddie"
PLAN_SRC = (EVA_SRC / "planner" / "plan.py").read_text()
ANSWER_SRC = (EVA_SRC / "knowledge" / "answer.py").read_text()
IDENT = re.compile(r"^[a-z][a-z_]*$")


def _py_files(root: Path):
    yield from root.rglob("*.py")


class UiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ops = set(json.loads(
            CONTRACT_PATH.read_text())["operations"])
        cls.ui = json.loads(UI_CONTRACT_PATH.read_text())

    def test_01_all_screen_ops_contracted(self):
        for screen, spec in self.ui["screens"].items():
            for kind in ("reads", "writes"):
                for entry in spec.get(kind, []):
                    name = entry.split(" ")[0]
                    if not IDENT.match(name):
                        continue
                    if spec.get("engine") == "eva":
                        continue  # EvA-side surfaces (ask/sessions)
                    self.assertIn(
                        name, self.ops,
                        f"screen {screen} {kind}: {name} not in"
                        " interface contract")

    def test_02_every_screen_declares_reads(self):
        for screen, spec in self.ui["screens"].items():
            self.assertTrue(spec.get("reads") or spec.get("notes"),
                            f"screen {screen} declares nothing")

    def test_03_honesty_principles_present(self):
        blob = " ".join(self.ui["principles"]).lower()
        for needle in ("limitations", "never presents static",
                       "accountable actor"):
            self.assertIn(needle, blob)


class VocabularyPlannerDriftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.vocab = json.loads(
            INTENTS_PATH.read_text())["intents"]
        cls.ops = set(json.loads(
            CONTRACT_PATH.read_text())["operations"])

    def test_10_vocab_tools_contracted(self):
        for intent, spec in self.vocab.items():
            for tool in spec.get("tools", []):
                if tool.startswith("sophie."):
                    self.assertIn(tool[len("sophie."):], self.ops,
                                  f"intent {intent} tool {tool} not"
                                  " in interface contract")

    def _handled(self, src: str, intent: str) -> bool:
        # an intent is handled by `intent == "x"` or by membership in a
        # tuple branch: intent in ("x", "y")
        return (f'intent == "{intent}"' in src
                or re.search(
                    rf'intent (?:==|in)[^\n]*"{intent}"', src)
                is not None)

    def test_11_every_intent_planned(self):
        for intent in self.vocab:
            self.assertTrue(self._handled(PLAN_SRC, intent),
                            f"intent {intent} has no planner branch")

    def test_12_every_intent_answerable(self):
        for intent in self.vocab:
            self.assertTrue(self._handled(ANSWER_SRC, intent),
                            f"intent {intent} has no answer-layer "
                            "branch")

    def test_13_planner_intents_are_in_vocab(self):
        planned = set(re.findall(r'intent == "([a-z_]+)"', PLAN_SRC))
        for grp in re.findall(r'intent in \(([^)]*)\)', PLAN_SRC):
            planned.update(re.findall(r'"([a-z_]+)"', grp))
        for intent in planned:
            self.assertIn(intent, set(self.vocab) | {""},
                          f"planner handles {intent} but vocabulary"
                          " does not declare it")


class EngineBoundaryTests(unittest.TestCase):
    """CD4-013: three engines, no fourth, no cross-boundary imports.
    EDDiE->SOPHiE is the versioned report contract; SOPHiE->EvA is the
    versioned envelope contract. Nobody imports anybody's internals."""

    def _offenders(self, root: Path, forbidden: tuple):
        bad = []
        for f in _py_files(root):
            if "__pycache__" in str(f):
                continue
            text = f.read_text(errors="ignore")
            for mod in forbidden:
                if re.search(rf"^\s*(import {mod}\b|from {mod}[.\s]"
                             rf"import\b|from {mod}\.[a-z_]+ import)",
                             text, re.M):
                    bad.append(f"{f.relative_to(REPO_ROOT)}: {mod}")
        return bad

    def test_20_eva_does_not_import_sophie_or_eddie(self):
        self.assertEqual(
            [], self._offenders(EVA_SRC, ("sophie", "eddie")))

    def test_21_sophie_does_not_import_eva_or_eddie(self):
        self.assertEqual(
            [], self._offenders(SOPHIE_SRC, ("eva", "eddie")))

    def test_22_eddie_does_not_import_sophie_or_eva(self):
        if not EDDIE_SRC.is_dir():
            self.skipTest("eddie package layout differs")
        self.assertEqual(
            [], self._offenders(EDDIE_SRC, ("sophie", "eva")))

    def test_23_no_fourth_engine(self):
        # the repo root must not grow a new top-level engine package
        # with its own intelligence responsibilities: only the three
        # known engine dirs plus support dirs are allowed.
        top = {p.name for p in REPO_ROOT.iterdir() if p.is_dir()
               and (p / "__init__.py").exists()}
        self.assertTrue(top <= {"SOPHiE", "EvA", "EDDiE"},
                        f"unexpected engine-shaped dir: {top}")


if __name__ == "__main__":
    unittest.main()
