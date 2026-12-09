"""CD5-006: controlled bilingual lexical expansion unit tests."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sophie.documents import expand as ex  # noqa: E402


class ExpandTests(unittest.TestCase):
    def test_en_to_es_equivalents(self):
        e = ex.expand_query("double approval policy amount")
        self.assertIn("doble", e["added"])
        self.assertIn("aprobacion", e["added"])
        self.assertIn("importe", e["added"])
        self.assertTrue(e["expanded"])

    def test_es_to_en_equivalents(self):
        e = ex.expand_query("umbral de devoluciones vigente")
        self.assertIn("threshold", e["added"])
        self.assertIn("return", e["added"])

    def test_accent_folding(self):
        self.assertEqual(ex.fold("devolución"), "devolucion")
        e = ex.expand_query("¿Quién autorizó la devolución?")
        self.assertIn("autorizo", e["raw"] + e["terms"])

    def test_phrase_expansion(self):
        e = ex.expand_query("where is the purchase order notice")
        self.assertIn("orden de compra", e["phrases"])

    def test_identifier_queries_never_expand(self):
        e = ex.expand_query("find the notice QA-2025-121")
        self.assertFalse(e["expanded"])
        self.assertTrue(e["identifier"])
        self.assertIsNone(ex.expansion_match_expr(e))

    def test_ab_toggle_disables(self):
        os.environ["GLINX_LEX_EXPAND"] = "0"
        try:
            e = ex.expand_query("approval policy threshold")
            self.assertEqual(e["added"], [])
            self.assertFalse(e["expanded"])
        finally:
            os.environ.pop("GLINX_LEX_EXPAND", None)

    def test_match_expr_shape(self):
        e = ex.expand_query("approval policy")
        expr = ex.expansion_match_expr(e)
        self.assertIsNotNone(expr)
        assert expr is not None
        self.assertIn('"approval"', expr)
        self.assertIn("*", expr)          # inflection wildcards
        self.assertNotIn("'", expr)       # never single quotes

    def test_match_expr_injection_safe(self):
        import re as _re
        e = ex.expand_query('approval" OR evil:term policy')
        expr = ex.expansion_match_expr(e)
        self.assertIsNotNone(expr)
        assert expr is not None
        # every emitted piece is quoted-word or bare-word-star only
        for part in expr.split(" OR "):
            self.assertTrue(_re.fullmatch(r'"[\w ]+"|\w+\*|\w+',
                                          part.strip()), part)

    def test_lexicon_roundtrip(self):
        lex = ex._build_lexicon()
        self.assertEqual(lex["version"], ex.LEXICON_VERSION)
        self.assertIn("umbral", lex["words"])
        canonical = {ex.fold(p) for grp in ex._PAIRS for p in grp
                     if " " not in p}
        # every word-group member maps back to its siblings (derived
        # phrase-fragment keys need not be full members)
        for w, grp in lex["words"].items():
            if w not in canonical:
                continue  # derived phrase-fragment key
            for v in grp:
                if " " not in v and v in canonical:
                    self.assertIn(w, lex["words"][v])


if __name__ == "__main__":
    unittest.main()
