"""CD5-006: deterministic extractive document-fact tests (pure, no
DB): answer-type detection, topical anchoring, year/identifier noise
rejection, plural-aggregate guard, document-identifier scoping."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eva.knowledge.answer import _extract_doc_fact  # noqa: E402


def H(text, doc_key="x/doc.md", title="", section="", extra=None):
    h = {"text": text, "doc_key": doc_key, "title": title or doc_key,
         "section_path": section, "locator": f"doc:{doc_key}",
         "version": 1, "text_sha256": "sha"}
    if extra:
        h.update(extra)
    return h


class ExtractTests(unittest.TestCase):
    def test_amount_near_keywords(self):
        hits = [H("Ordenes por encima de 50000.00: doble aprobacion "
                  "(jefe de compras y direccion financiera).")]
        f = _extract_doc_fact(
            "Above what purchase-order amount does the approval policy "
            "require double approval?", hits,
            {"added_terms": ["aprobacion", "doble", "politica"],
             "phrases": []})
        self.assertIsNotNone(f)
        assert f is not None
        self.assertIn("50000", f["value"])

    def test_year_and_identifier_noise_rejected(self):
        hits = [H("SYN-SUP-501 effective 2025-06-01 price 449.0 MXN",
                 section="items[0].announced_unit_price")]
        f = _extract_doc_fact(
            "What announced unit price does the SYN-SUP-501 notice "
            "state?", hits,
            {"added_terms": ["precio", "unitario", "aviso"],
             "phrases": []})
        self.assertIsNotNone(f)
        assert f is not None
        self.assertIn("449", f["value"])

    def test_date_answer(self):
        hits = [H("- Fecha de entrada en vigor: 2025-03-01 para la "
                  "politica.")]
        f = _extract_doc_fact(
            "¿Desde qué fecha está vigente la política de aprobación?",
            hits, {"added_terms": ["politica"], "phrases": []})
        self.assertIsNotNone(f)
        assert f is not None
        self.assertEqual(f["value"], "2025-03-01")

    def test_role_answer(self):
        hits = [H("Devoluciones con valor total mayor a 7500.00 MXN "
                  "requieren autorizacion del gerente comercial.")]
        f = _extract_doc_fact(
            "¿Quién debe autorizar una devolución mayor al umbral?",
            hits, {"added_terms": ["devolucion", "umbral"],
                   "phrases": []})
        self.assertIsNotNone(f)
        assert f is not None
        self.assertIn("gerente comercial", f["value"])

    def test_product_affected(self):
        hits = [H("Producto afectado: Botas dieléctricas c/punta "
                  "composite.")]
        f = _extract_doc_fact(
            "¿Qué producto afecta la no conformidad QA-2025-114?",
            hits, {"added_terms": ["conformidad"], "phrases": []})
        self.assertIsNotNone(f)
        assert f is not None
        self.assertIn("Botas di", f["value"])

    def test_anchoring_required(self):
        hits = [H("Random line 424242 unrelated to question.")]
        f = _extract_doc_fact("What is the return threshold amount?",
                              hits, {"added_terms": [], "phrases": []})
        self.assertIsNone(f)

    def test_plural_aggregate_uses_listing(self):
        hits = [H("Pedido SYN-SO-30250001 mentioned here.")]
        f = _extract_doc_fact(
            "¿Qué pedidos están asociados a una queja de calidad?",
            hits, {"added_terms": ["queja"], "phrases": []})
        self.assertIsNone(f)

    def test_no_wh_no_extraction(self):
        hits = [H("Threshold was 999.0.")]
        f = _extract_doc_fact("find the notice about thresholds", hits,
                              {"added_terms": [], "phrases": []})
        self.assertIsNone(f)

    def test_doc_identifier_scoping(self):
        hits = [H("Aviso de reubicacion ALM-MTY proximo mes.",
                 doc_key="notices/aviso.txt"),
                H("Mensaje sobre QA-2025-114. El almacen autorizado "
                  "para la devolucion del lote es ALM-MTY segun "
                  "seguimiento.", doc_key="quality/qa114.eml")]
        f = _extract_doc_fact(
            "To which warehouse does QA-2025-114 move stock?", hits,
            {"added_terms": ["almacen"], "phrases": []})
        self.assertIsNotNone(f)
        assert f is not None
        self.assertEqual(f["doc_key"], "quality/qa114.eml")
        self.assertEqual(f["value"], "ALM-MTY")

    def test_extra_hits_used_when_scoped_pool_lacks_answer(self):
        hits = [H("cabecera QA-2025-114", doc_key="a.eml")]
        extra = [H("Producto afectado: Cascos con grietas varias.",
                  doc_key="a.eml")]
        f = _extract_doc_fact(
            "¿Qué producto afecta la no conformidad QA-2025-114?",
            hits, {"added_terms": [], "phrases": []},
            extra_hits=extra)
        self.assertIsNotNone(f)
        assert f is not None
        self.assertIn("Cascos", f["value"])


if __name__ == "__main__":
    unittest.main()
