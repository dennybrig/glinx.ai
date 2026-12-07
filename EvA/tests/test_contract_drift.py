"""CD3-001: contract drift detection — EvA side.

Meta-level verification of the SOPHiE↔EvA interface. These tests
deliberately inspect source TEXT (regex) rather than importing
sophie.*, preserving the contract invariant that the runtime data path
is subprocess-only; a test reading files is a build-time check, not a
consumer dependency. Any addition/removal/rename in either engine
without a matching contract update fails here.
"""
import json
import re
import unittest
from pathlib import Path

EVA_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EVA_ROOT.parent
CONTRACT_PATH = EVA_ROOT / "schema" / "sophie_eva_contract_v1.json"
SOPHIE_CLI = REPO_ROOT / "SOPHiE" / "sophie" / "cli.py"
SOPHIE_API = REPO_ROOT / "SOPHiE" / "sophie" / "query" / "api.py"


def _contract():
    return json.loads(CONTRACT_PATH.read_text())


class ContractDriftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = _contract()
        cls.ops = set(cls.contract["operations"])

    def test_contract_ops_nonempty_and_shape(self):
        self.assertGreaterEqual(len(self.ops), 17)
        for name, spec in self.contract["operations"].items():
            self.assertIsInstance(spec.get("params"), dict)
            self.assertIsInstance(spec.get("data"), dict)
            self.assertRegex(name, r"^[a-z][a-z_]*$")

    def test_eva_references_only_contracted_ops(self):
        """Every sophie.<op> mentioned anywhere in EvA code must exist in
        the contract."""
        used = set()
        for p in (EVA_ROOT / "eva").rglob("*.py"):
            used |= set(re.findall(r"sophie\.([a-z_]+)",
                                   p.read_text(encoding="utf-8")))
        strays = used - self.ops
        self.assertFalse(strays,
                         f"EvA references uncontracted ops: {sorted(strays)}")

    @unittest.skipUnless(SOPHIE_CLI.is_file(),
                         "sibling SOPHiE not present")
    def test_sophie_allowlist_matches_contract(self):
        src = SOPHIE_CLI.read_text(encoding="utf-8")
        m = re.search(r"ALLOWED_OPS = \{([^}]+)\}", src)
        if not m:
            self.fail("could not locate ALLOWED_OPS in SOPHiE cli")
        allow = set(re.findall(r'"([a-z_]+)"', m.group(1)))
        self.assertEqual(allow, self.ops,
                         f"engine allowlist and contract diverge: "
                         f"engine-only={sorted(allow - self.ops)} "
                         f"contract-only={sorted(self.ops - allow)}")

    @unittest.skipUnless(SOPHIE_API.is_file(), "sibling SOPHiE not present")
    def test_contract_ops_exist_in_sophie_api_source(self):
        defined = set()
        for p in SOPHIE_API.parent.glob("*.py"):
            defined |= set(re.findall(r"    def ([a-z_]+)\(",
                                      p.read_text(encoding="utf-8")))
        missing = self.ops - defined
        self.assertFalse(missing,
                         f"contract declares ops SOPHiE does not define: "
                         f"{sorted(missing)}")

    def test_batch_cap_consistent_three_ways(self):
        """Adapter constant == contract == SOPHiE cli constant (parsed)."""
        from eva.tools.sophie_adapter import MAX_BATCH_ITEMS
        cap = self.contract["transport"]["batch"]["max_calls_per_process"]
        self.assertEqual(MAX_BATCH_ITEMS, cap)
        if SOPHIE_CLI.is_file():
            src = SOPHIE_CLI.read_text(encoding="utf-8")
            m = re.search(r"MAX_BATCH_CALLS = (\d+)", src)
            if not m:
                self.fail("MAX_BATCH_CALLS not found in SOPHiE cli")
            self.assertEqual(int(m.group(1)), cap)

    def test_adapter_rc_literals_are_mapped(self):
        """Every exit code the adapter branches on must appear in the
        contract's exit_code_mapping (documentation cannot rot away)."""
        src = (EVA_ROOT / "eva" / "tools" / "sophie_adapter.py").read_text()
        rcs = set(re.findall(r"rc == (\d+)", src))
        named = re.findall(r"(EXIT_OK|EXIT_PARTIAL)\b", src)
        from eva import errors as E
        for n in named:
            rcs.add(str(getattr(E, n)))
        mapping = set(self.contract["exit_code_mapping"])
        self.assertTrue(rcs <= mapping,
                        f"unmapped rc values in adapter: {sorted(rcs - mapping)}")

    def test_envelope_required_fields_match_validator(self):
        """The validator checks ok/operation/status/limitations/provenance;
        the contract must declare them required."""
        req = set(self.contract["envelope"]["required"])
        for field in ("ok", "operation", "status", "limitations",
                      "provenance"):
            self.assertIn(field, req)


if __name__ == "__main__":
    unittest.main()
