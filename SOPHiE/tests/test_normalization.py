"""SOP-003 normalization tests (decimal, dates, ES/EN, presence, config)."""
from __future__ import annotations

import unittest
from decimal import Decimal

from tests.base import SophieTestCase
from sophie.normalization.rules import (canon_column, load_rules, normalize_field,
                                        parse_boolean, parse_date, parse_decimal,
                                        parse_money, split_unit)


class NormalizationTests(unittest.TestCase):
    def test_decimal_precision_not_float(self):
        a = parse_decimal("0.1").value
        b = parse_decimal("0.2").value
        self.assertEqual(a + b, Decimal("0.3"))
        self.assertNotEqual(float(a) + float(b), 0.3)

    def test_money_parsing_and_no_conversion(self):
        r = parse_money("$1,234.56")
        self.assertEqual(r.value, Decimal("1234.56"))
        self.assertIsNone(r.currency)          # never assumed
        r2 = parse_money("1200.00 MXN")
        self.assertEqual((r2.value, r2.currency), (Decimal("1200.00"), "MXN"))

    def test_money_es_locale_opt_in(self):
        r = parse_money("1.234,56", es_locale=True)
        self.assertEqual(r.value, Decimal("1234.56"))
        r_default = parse_money("1.234,56")   # default locale: ambiguous → invalid
        self.assertEqual(r_default.status, "invalid")

    def test_grouping_comma_still_accepted(self):
        self.assertEqual(parse_decimal("1,234,567.89").value, Decimal("1234567.89"))
        self.assertEqual(parse_decimal("1,23,456").status, "invalid")  # bad group pos


    def test_zero_vs_empty_vs_null_vs_missing(self):
        self.assertEqual(parse_decimal("0").status, "zero")
        self.assertEqual(parse_decimal("").status, "empty")
        self.assertEqual(parse_decimal(None).status, "null")
        r = normalize_field("quantity", None, rules=load_rules())
        self.assertEqual(r.status, "null")
        # missing is represented by absence at record level; normalizer never invents
        self.assertNotEqual(parse_decimal("0").status, parse_decimal("").status)

    def test_invalid_money_flagged_not_swallowed(self):
        r = parse_money("not-a-number")
        self.assertEqual(r.status, "invalid")
        self.assertEqual(r.value, "not-a-number")   # preserved for inspection

    def test_dates_es_and_iso(self):
        self.assertEqual(parse_date("2025-01-06").value, "2025-01-06")
        self.assertEqual(parse_date("06/01/2025").value, "2025-01-06")
        self.assertEqual(parse_date("garbage").status, "invalid")

    def test_timezone_never_inferred(self):
        r = parse_date("2025-03-09T14:00:00")
        self.assertIsInstance(r.value, str)
        self.assertNotIn("+", r.value)   # no invented offset
        self.assertEqual(r.status, "value")

    def test_booleans_es_en(self):
        for t in ("sí", "Si", "true", "1", "ACTIVO"):
            self.assertIs(parse_boolean(t).value, True, t)
        for f in ("no", "FALSE", "0", "inactivo"):
            self.assertIs(parse_boolean(f).value, False, f)
        self.assertEqual(parse_boolean("maybe").status, "invalid")

    def test_unit_split_no_conversion(self):
        r = split_unit("5 J")
        self.assertEqual((r.value, r.unit), (Decimal("5"), "j"))
        r2 = split_unit("12 kg")
        self.assertEqual((r2.value, r2.unit), (Decimal("12"), "kg"))
        # no conversion: 1 kg stays 1 kg (unit 'kg'), never grams
        self.assertEqual(r2.unit, "kg")

    def test_column_synonyms_es_en_and_accents(self):
        rules = load_rules()
        self.assertEqual(canon_column("Cliente_ID", rules), "customer_id")
        self.assertEqual(canon_column("cantidad", rules), "quantity")
        self.assertEqual(canon_column("importe total", rules), "amount_total")
        self.assertEqual(canon_column("Último movimiento fecha", rules),
                         "last_movement_date")
        self.assertEqual(canon_column("unknown_col", rules), "unknown_col")

    def test_unicode_normalization(self):
        rules = load_rules()
        r = normalize_field("notes", "  Laura  Méndez \t " + "\uff21\uff22  ", rules=rules)
        self.assertEqual(r.value, "Laura Méndez AB")   # NFKC folds full-width to ASCII

    def test_identifier_case_normalized(self):
        r = normalize_field("customer_id", " syn-cli-1007 ", rules=load_rules())
        self.assertEqual(r.value, "SYN-CLI-1007")
        self.assertEqual(r.value_type, "identifier")


if __name__ == "__main__":
    unittest.main()
