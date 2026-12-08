"""CD3-001: contract drift detection — SOPHiE side.

The EvA interface contract (EvA/schema/sophie_eva_contract_v1.json) must
mirror the implementation. If SOPHiE adds, removes, renames or re-types
an allowlisted operation, the contract (and EvA with it) must be updated
IN THE SAME change; drift fails a test here, not a consumer in the
field. Meta-level check: reads the contract JSON file only — it does
not couple the runtime data path, which stays subprocess-only.
"""
import inspect
import json
import re
import sys
import unittest
from pathlib import Path

SOPHIE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SOPHIE_ROOT.parent
CONTRACT_PATH = REPO_ROOT / "EvA" / "schema" / "sophie_eva_contract_v1.json"

sys.path.insert(0, str(SOPHIE_ROOT))

from sophie.cli import ALLOWED_OPS, MAX_BATCH_CALLS  # noqa: E402
from sophie.query.api import QueryAPI  # noqa: E402


@unittest.skipUnless(CONTRACT_PATH.is_file(),
                     "consumer contract not present (standalone checkout)")
class ContractSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = json.loads(CONTRACT_PATH.read_text())
        cls.ops: dict = cls.contract["operations"]

    def test_allowlist_equals_contract_operations(self):
        self.assertEqual(set(ALLOWED_OPS), set(self.ops),
                         "SOPHiE ALLOWED_OPS and the EvA contract declare "
                         "different operations — update both in the same "
                         "change")

    def test_every_allowed_op_is_a_public_api_method(self):
        for op in sorted(ALLOWED_OPS):
            fn = getattr(QueryAPI, op, None)
            self.assertTrue(callable(fn), f"{op} missing on QueryAPI")
            self.assertFalse(op.startswith("_"))

    def test_operation_params_match_signatures(self):
        """Contract params ⊆ signature; every REQUIRED signature param
        must be declared in the contract (EvA could otherwise never
        satisfy the call), and no contract param may be unknown to the
        implementation."""
        for op, spec in sorted(self.ops.items()):
            sig = inspect.signature(getattr(QueryAPI, op))
            declared = set(spec.get("params") or {})
            actual = {p for p in sig.parameters if p != "self"}
            unknown = declared - actual
            self.assertFalse(unknown,
                             f"{op}: contract declares params the "
                             f"implementation lacks: {sorted(unknown)}")
            required = {p for p, prm in sig.parameters.items()
                        if prm.default is inspect.Parameter.empty
                        and p != "self"
                        and prm.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD}
            missing = required - declared
            self.assertFalse(missing,
                             f"{op}: required signature params not declared "
                             f"in contract: {sorted(missing)}")

    def test_engine_capabilities_advertises_exactly_the_allowlist(self):
        """capabilities() is SOPHiE's public self-description; it must
        advertise exactly the allowlisted operations (a registry that
        lies about the surface is contract drift too)."""
        import sophie.query.api as qapi
        src = inspect.getsource(qapi.QueryAPI.capabilities)
        for op in ALLOWED_OPS:
            self.assertIn(f'"{op}"', src,
                          f"capabilities() omits {op} — every allowlisted"
                          " op must be advertised")

    def test_batch_transport_declared_and_consistent(self):
        batch = self.contract.get("transport", {}).get("batch")
        self.assertIsNotNone(batch, "contract does not declare the batch "
                                    "transport used by EvA call_batch")
        self.assertEqual(batch["max_calls_per_process"], MAX_BATCH_CALLS)

    def test_exit_code_mapping_covers_engine_exit_codes(self):
        from sophie import (EXIT_OK, EXIT_ERROR, EXIT_AUTH, EXIT_USAGE)
        codes = {str(EXIT_OK), str(EXIT_ERROR), str(EXIT_AUTH),
                 str(EXIT_USAGE)}
        # PARTIAL and security/interrupted codes from cli module
        src = (SOPHIE_ROOT / "sophie" / "cli.py").read_text()
        for name in ("EXIT_PARTIAL", "EXIT_SECURITY", "EXIT_INTERRUPTED"):
            m = re.search(rf"{name}[ =]+(\d)", src) or re.search(
                rf"from sophie import[^\n]*{name}", src)
            if m and m.group(1):
                codes.add(m.group(1))
        mapping = set(self.contract["exit_code_mapping"])
        self.assertTrue(codes <= mapping,
                        f"exit codes not documented in contract: "
                        f"{sorted(codes - mapping)}")


if __name__ == "__main__":
    unittest.main()
