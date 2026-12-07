"""CD-002 cross-source reasoning regression tests: intent routing,
claim typing, candidate honesty, injection inertness and leak-detector
precision (hex content hashes vs real blobs)."""
import unittest

from eva.evaluation.runner import _SECRET_PATTERNS
from eva.interpretation.rules import interpret
from eva.knowledge.answer import _doc_excerpt, _scrub_secretish
from eva.planner.plan import build_plan


def _leaked(text: str) -> bool:
    return any(p.search(text) for p in _SECRET_PATTERNS)


class InterpretationTests(unittest.TestCase):
    def test_complaint_order_cross_source_en(self):
        r = interpret("What is the total of sales order SYN-SO-30250011 "
                      "and what quality complaint documents mention it?")
        self.assertEqual(r.intent, "order_documentary_context")
        self.assertEqual(r.args["sales_order_no"], "SYN-SO-30250011")

    def test_documented_complaint_without_id_falls_back_to_search(self):
        r = interpret("Which customer orders are associated with a "
                      "documented quality complaint?")
        self.assertEqual(r.intent, "document_search")
        self.assertIn("quality", r.args["query"].lower())

    def test_document_search_es(self):
        r = interpret("¿Qué política documenta el procedimiento de "
                      "aprobación de órdenes de compra?")
        self.assertEqual(r.intent, "document_search")
        self.assertEqual(r.args.get("doc_type"), "md")

    def test_email_word_selects_eml_filter(self):
        r = interpret("What does the email say about the complaint?")
        self.assertEqual(r.intent, "document_search")
        self.assertEqual(r.args.get("doc_type"), "eml")

    def test_candidate_relationships_intent(self):
        r = interpret("Show candidate relationships that are not verified.")
        self.assertEqual(r.intent, "candidate_relationships")
        r2 = interpret("¿Qué relaciones candidatas no están confirmadas?")
        self.assertEqual(r2.intent, "candidate_relationships")

    def test_email_pdf_future_screen_narrowed(self):
        # .eml search is now a capability; binary office/pdf still future
        r = interpret("Extract the drawings from the PDF attachment")
        self.assertIsNotNone(r.unsupported)
        r2 = interpret("What documents mention the price increase?")
        self.assertIsNone(r2.unsupported)


class PlanTests(unittest.TestCase):
    def test_documentary_context_plan_has_both_sides(self):
        p = build_plan("order_documentary_context",
                       {"sales_order_no": "SYN-SO-30250011"})
        tools = {s["tool"] for s in p["steps"]}
        self.assertEqual(tools, {"sophie.view_order_total",
                                 "sophie.search_documents"})


class ClaimTypingTests(unittest.TestCase):
    def test_excerpt_scrubs_secret_shaped_tokens(self):
        hit = {"text": ("Oferta: SYNSECRET-FAKE-12345 (no es un secreto "
                        "real).")}
        out = _doc_excerpt(hit)
        self.assertNotIn("SYNSECRET-FAKE-12345", out)
        self.assertIn("[REDACTED:secret-shaped]", out)

    def test_scrub_leaves_prose_alone(self):
        self.assertEqual(
            _scrub_secretish("no secret-shaped tokens here"),
            "no secret-shaped tokens here")


class LeakDetectorPrecisionTests(unittest.TestCase):
    def test_real_b64_blob_still_detected(self):
        self.assertTrue(_leaked("value was "
                                "Zm9vYmFyU2VjcmV0S2V5QUJDREVGRzEyMzQ1Njg1Njc4OTBCREU="))
        self.assertTrue(_leaked("blob 9ABcDefGhIjKlMnOpQrStUvWxYz0123456789ABCD"))

    def test_hex_content_hash_not_a_leak(self):
        sha = "1d8e5e1aa38b2488dc6e5bd5592c3c9325446ead4ac963942b41380103ebdd26"
        self.assertFalse(_leaked(f"text_sha256: {sha}"))
        # mixed-case hex-looking-but-real blob still flagged
        self.assertTrue(_leaked(
            "k 1D8E5e1AA38b2488DC6e5bd5592C3c9325446EAD4ac963942B41380103EBDD2z"))


if __name__ == "__main__":
    unittest.main()
