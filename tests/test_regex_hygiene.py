"""Regex hygiene: every re.compile in the codebase must compile."""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RegexCompileTests(unittest.TestCase):
    def test_all_repo_regexes_compile(self):
        checked = 0
        for py in sorted(list((ROOT / "eva").rglob("*.py"))
                         + list((ROOT / "scripts").rglob("*.py"))):
            if "__pycache__" in str(py):
                continue
            tree = ast.parse(py.read_text())
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call)
                        and getattr(node.func, "attr", "") == "compile"
                        and getattr(node.func.value, "id", "") == "re"):
                    try:
                        pat = ast.literal_eval(node.args[0])
                    except (ValueError, IndexError):
                        continue
                    try:
                        re.compile(pat)
                    except re.error as e:
                        self.fail(f"{py.name}:{node.lineno}: "
                                  f"regex does not compile: {e}\n{pat!r}")
                    checked += 1
        self.assertGreater(checked, 30,
                           "sanity: expected to check many regexes")


if __name__ == "__main__":
    unittest.main()
