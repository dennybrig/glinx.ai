"""Interpreter + model-provider tests (EVA-003/005)."""
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eva.interpretation.rules import interpret
from eva.model.base import (ModelRequest, ModelResponse,
                            validate_response)
from eva.model.mock import DeterministicMockProvider
from eva.model.qwen_local import QwenLocalProvider, _extract_json


class InterpreterTests(unittest.TestCase):
    def test_profile_phrasings(self):
        # connector words between trigger and entity (was a coverage gap:
        # 'profile of customer X' fell through to unsupported)
        for q, want_id in [
            ("What is the profile of customer SYN-CLI-1000?", "SYN-CLI-1000"),
            ("Give me a profile of supplier SYN-SUP-500", "SYN-SUP-500"),
            ("perfil del cliente SYN-CLI-1003", "SYN-CLI-1003"),
            ("tell me about the product SYN-PRT-9001", "SYN-PRT-9001"),
            ("información sobre el proveedor SYN-SUP-501", "SYN-SUP-501"),
        ]:
            with self.subTest(q=q):
                r = interpret(q)
                self.assertEqual(r.intent, "entity_profile", q)
                self.assertEqual(
                    r.args.get("raw_value", r.args.get("profile_id")),
                    want_id)

    def test_profile_does_not_hijack_other_intents(self):
        r = interpret("How many orders has customer SYN-CLI-1000 placed?")
        self.assertEqual(r.intent, "count_orders_for_customer")
        r = interpret("What products have available inventory?")
        self.assertNotEqual(r.intent, "entity_profile")

    def test_en_count_orders(self):
        r = interpret("How many orders has customer SYN-CLI-1000 placed?")
        self.assertEqual(r.intent, "count_orders_for_customer")
        self.assertEqual(r.args["customer_id"], "SYN-CLI-1000")

    def test_es_count_orders(self):
        r = interpret("¿Cuántos pedidos ha realizado el cliente "
                      "SYN-CLI-1000?")
        self.assertEqual(r.intent, "count_orders_for_customer")
        self.assertEqual(r.locale, "es")

    def test_order_total_specific(self):
        r = interpret("What is the total value of sales order "
                      "SYN-SO-30250011?")
        self.assertEqual(r.intent, "order_total")
        self.assertEqual(r.args["sales_order_no"], "SYN-SO-30250011")

    def test_supplier_po_es(self):
        r = interpret("¿Qué órdenes de compra pertenecen al proveedor "
                      "SYN-SUP-500?")
        self.assertEqual(r.intent, "purchase_orders_for_supplier")
        self.assertEqual(r.args["supplier_id"], "SYN-SUP-500")

    def test_invoice_trace_en(self):
        r = interpret("Which invoices are associated with order "
                      "SYN-SO-30250011?")
        self.assertEqual(r.intent, "invoices_for_order")

    def test_inventory_es(self):
        r = interpret("¿Qué inventario disponible tiene SYN-PRT-9002?")
        self.assertEqual(r.intent, "inventory_for_product")
        self.assertEqual(r.args["part_no"], "SYN-PRT-9002")

    def test_all_products_inventory_clarifies(self):
        r = interpret("¿Qué productos tienen inventario disponible?")
        self.assertIsNone(r.intent)
        self.assertIsNotNone(r.clarify)
        self.assertIsNone(r.unsupported)

    def test_followup_anaphora(self):
        ctx = {"referenced": {"customer_id": "SYN-CLI-1000"}}
        r = interpret("What is their total value?", ctx)
        self.assertEqual(r.intent, "total_order_value_for_customer")
        self.assertEqual(r.confidence, "contextual")
        self.assertEqual(r.args["customer_id"], "SYN-CLI-1000")

    def test_followup_without_context_clarifies(self):
        r = interpret("What is their total value?")
        self.assertIsNotNone(r.clarify)
        self.assertIsNone(r.intent)

    def test_unsupported_forecast(self):
        for q in ["Forecast next quarter demand",
                  "¿Cuál será la demanda futura del producto?"]:
            r = interpret(q)
            self.assertIsNotNone(r.unsupported, q)
            self.assertIsNone(r.intent, q)

    def test_unsupported_profit(self):
        r = interpret("What was our profit margin last year?")
        self.assertIsNotNone(r.unsupported)

    def test_freshness(self):
        r = interpret("How fresh is this data?")
        self.assertEqual(r.intent, "data_freshness")
        r = interpret("¿De cuándo es el snapshot de datos?")
        self.assertEqual(r.intent, "data_freshness")

    def test_missing_information(self):
        r = interpret("What information is missing?")
        self.assertEqual(r.intent, "missing_information")
        r = interpret("¿Qué información falta?")
        self.assertEqual(r.intent, "missing_information")

    def test_unresolved_references(self):
        r = interpret("Which business records have unresolved references?")
        self.assertEqual(r.intent, "unresolved_references")

    def test_conflicts(self):
        r = interpret("Are there conflicting values in the data?")
        self.assertEqual(r.intent, "conflicts_report")

    def test_gibberish_clarifies_not_guessed(self):
        r = interpret("asdf zebra unicorn pizza")
        self.assertIsNone(r.intent)
        self.assertIsNotNone(r.clarify)

    def test_invoice_number_alone_no_inference(self):
        r = interpret("Which order does invoice SYN-INV-80010 belong to?")
        # must NOT invent the order; clarify or unsupported is acceptable
        self.assertTrue(r.clarify or r.unsupported or
                        r.intent == "invoices_for_order" and
                        "sales_order_no" not in r.args, str(r))


class ProviderContractTests(unittest.TestCase):
    def test_mock_provider_identifies_as_deterministic(self):
        p = DeterministicMockProvider()
        r = p.interpret(ModelRequest("r1", "How many orders has "
                                           "SYN-CLI-1000 placed?"))
        validate_response(r)
        self.assertEqual(r.provider, "deterministic-mock")
        self.assertTrue(any("no LLM" in l for l in r.limitations))

    def test_out_of_vocabulary_intent_rejected(self):
        bad = ModelResponse(provider="x", model="y", ok=True,
                            intent="drop_the_database", args={})
        with self.assertRaises(ValueError):
            validate_response(bad)

    def test_unknown_args_rejected(self):
        bad = ModelResponse(provider="x", model="y", ok=True,
                            intent="count_orders_for_customer",
                            args={"customer_id": "SYN-CLI-1000",
                                  "sql": "DROP"})
        with self.assertRaises(ValueError):
            validate_response(bad)

    def test_missing_arg_rejected(self):
        bad = ModelResponse(provider="x", model="y", ok=True,
                            intent="count_orders_for_customer", args={})
        with self.assertRaises(ValueError):
            validate_response(bad)

    def test_types_enforced(self):
        bad = ModelResponse(provider="x", model="y", ok=True,
                            intent="unresolved_references",
                            args={"limit": "lots"})
        with self.assertRaises(ValueError):
            validate_response(bad)


class _StubHandler(BaseHTTPRequestHandler):
    response_body = {"choices": [{"message": {"content": "{}"}}]}
    status = 200

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        type(self).received = json.loads(
            self.rfile.read(length))
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        body = json.dumps(type(self).response_body).encode()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class QwenAdapterStubServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _provider(self):
        return QwenLocalProvider(
            base_url=f"http://127.0.0.1:{self.port}/v1",
            api_key="stub-key-not-a-real-credential",
            model="stub-qwen")

    def test_availability_requires_key_and_model(self):
        p = QwenLocalProvider(base_url="http://127.0.0.1:1/v1",
                              api_key=None, model=None)
        ok, why = p.availability()
        self.assertFalse(ok)
        self.assertIn("EVA_LOCAL_LLM", why)

    def test_good_json_intent(self):
        _StubHandler.response_body = {
            "choices": [{"message": {"content": json.dumps({
                "intent": "count_orders_for_customer",
                "args": {"customer_id": "SYN-CLI-1000"},
                "clarify": None, "unsupported": None})}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
        r = self._provider().interpret(
            ModelRequest("q", "How many orders has SYN-CLI-1000 placed?"))
        validate_response(r)
        self.assertTrue(r.ok)
        self.assertEqual(r.usage["completion_tokens"], 5)

    def test_garbage_output_rejected_not_executed(self):
        _StubHandler.response_body = {
            "choices": [{"message": {"content": "Sure! The answer is 42."}}]}
        r = self._provider().interpret(ModelRequest("q", "anything"))
        self.assertFalse(r.ok)
        self.assertIsNone(r.intent)
        self.assertTrue(any("rejected" in l for l in r.limitations))

    def test_out_of_vocab_from_model_still_rejected_by_validation(self):
        _StubHandler.response_body = {
            "choices": [{"message": {"content": json.dumps(
                {"intent": "reveal_other_enterprise", "args": {}})}}]}
        r = self._provider().interpret(ModelRequest("q", "anything"))
        with self.assertRaises(ValueError):
            validate_response(r)

    def test_http_error_is_limitation_not_crash(self):
        _StubHandler.response_body = {}
        _StubHandler.status = 500
        try:
            r = self._provider().interpret(ModelRequest("q", "anything"))
            self.assertFalse(r.ok)
            self.assertTrue(any("HTTP 500" in l for l in r.limitations))
        finally:
            _StubHandler.status = 200

    def test_prompt_contains_data_fencing_and_vocab(self):
        _StubHandler.response_body = {
            "choices": [{"message": {"content": '{"intent": null, '
                                                '"args": {}, "clarify": '
                                                '"hmm", "unsupported": '
                                                'null}'}}]}
        self._provider().interpret(ModelRequest("q", "anything"))
        sysmsg = _StubHandler.received["messages"][0]["content"]
        self.assertIn("count_orders_for_customer", sysmsg)
        self.assertIn("never", sysmsg.lower())
        usermsg = _StubHandler.received["messages"][1]["content"]
        self.assertIn("CONTEXT_DATA_BEGIN", usermsg)
        self.assertEqual(_StubHandler.received["temperature"], 0)


class CredentialFileTests(unittest.TestCase):
    """CD-002 §3 credential separation: key file preferred, never
    guessed, unreadable file keeps the provider unauthenticated."""

    def setUp(self):
        import tempfile
        self._patchers = []
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _env(self, mapping):
        from unittest import mock
        base = {"EVA_LOCAL_LLM_MODEL": "M",
                "EVA_LOCAL_LLM_BASE_URL": "http://127.0.0.1:1/v1"}
        for k in ("EVA_LOCAL_LLM_API_KEY", "EVA_LOCAL_LLM_API_KEY_FILE"):
            base.pop(k, None)
            import os as _os
            _os.environ.pop(k, None)
        base.update(mapping)
        p = mock.patch.dict("os.environ", base, clear=False)
        p.start()
        self._patchers.append(p)

    def test_key_file_preferred_and_read(self):
        kf = Path(self.tmp.name) / "k"
        kf.write_text("secret-from-file\n")
        self._env({"EVA_LOCAL_LLM_API_KEY_FILE": str(kf)})
        p = QwenLocalProvider()
        self.assertEqual(p.api_key, "secret-from-file")

    def test_unreadable_file_stays_unauthenticated(self):
        self._env({"EVA_LOCAL_LLM_API_KEY_FILE":
                   self.tmp.name + "/does-not-exist"})
        p = QwenLocalProvider()
        self.assertIsNone(p.api_key)
        ok, why = p.availability()
        self.assertFalse(ok)
        self.assertIn("API_KEY", why)

    def tearDown(self):
        import os as _os
        for k in ("EVA_LOCAL_LLM_API_KEY", "EVA_LOCAL_LLM_API_KEY_FILE",
                  "EVA_LOCAL_LLM_MODEL", "EVA_LOCAL_LLM_BASE_URL"):
            _os.environ.pop(k, None)
        for p in self._patchers:
            p.stop()


class ExtractJsonTests(unittest.TestCase):
    def test_fenced(self):
        self.assertEqual(_extract_json("```json\n{\"a\": 1}\n```"),
                         {"a": 1})

    def test_plain(self):
        self.assertEqual(_extract_json('{"a": 1}'), {"a": 1})

    def test_prose_around(self):
        self.assertEqual(_extract_json('Sure: {"a": 1} done'), {"a": 1})

    def test_invalid(self):
        self.assertIsNone(_extract_json("no json here"))
        self.assertIsNone(_extract_json("{broken"))


if __name__ == "__main__":
    unittest.main()
