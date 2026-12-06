"""EVA-015: deterministic calculation engine tests (EVA-008)."""
import unittest
from decimal import Decimal

from eva.calc.engine import (CalcError, average, count,
                             order_value_total_from_lines, percent_change,
                             sum_order_totals, min_max, distinct_products)


class CountTests(unittest.TestCase):
    def test_count(self):
        self.assertEqual(count([1, 2, 3])["value"], 3)
        self.assertEqual(count([])["value"], 0)


class SumTests(unittest.TestCase):
    def test_decimal_not_float(self):
        orders = [{"sales_order_no": "A", "amount_total": "0.1"},
                  {"sales_order_no": "B", "amount_total": "0.2"}]
        r = sum_order_totals(orders)
        self.assertEqual(Decimal(r["value"]), Decimal("0.3"))

    def test_duplicate_order_not_double_counted(self):
        orders = [{"sales_order_no": "A", "amount_total": "100"},
                  {"sales_order_no": "A", "amount_total": "100"}]
        r = sum_order_totals(orders)
        self.assertEqual(Decimal(r["value"]), Decimal("100"))
        self.assertEqual(r["order_count"], 1)

    def test_currency_mismatch_refused(self):
        orders = [{"sales_order_no": "A", "amount_total": "10",
                   "currency": "MXN"},
                  {"sales_order_no": "B", "amount_total": "10",
                   "currency": "USD"}]
        with self.assertRaises(CalcError):
            sum_order_totals(orders)

    def test_no_currency_recorded_disclosed(self):
        r = sum_order_totals([{"sales_order_no": "A",
                               "amount_total": "5"}])
        self.assertTrue(any("currency" in l for l in r["limitations"]))

    def test_unusable_amount_skipped_not_zero_filled(self):
        r = sum_order_totals([{"sales_order_no": "A", "amount_total": "5"},
                              {"sales_order_no": "B",
                               "amount_total": None}])
        self.assertEqual(Decimal(r["value"]), Decimal("5"))
        self.assertTrue(any("skipped" in l for l in r["limitations"]))

    def test_anonymous_orders_dedup_impossible_is_disclosed(self):
        # CD: orders without any identifier cannot be deduplicated; the
        # inflation risk must be disclosed, not silently summed.
        r = sum_order_totals([{"amount_total": "7"}, {"amount_total": "7"}])
        self.assertEqual(Decimal(r["value"]), Decimal("14"))
        self.assertTrue(any("deduplicated" in l for l in r["limitations"]))


class LineTotalTests(unittest.TestCase):
    def test_lines_sum(self):
        o = {"lines": [{"amount_total": "10.5"}, {"amount_total": "2.25"}]}
        r = order_value_total_from_lines(o)
        self.assertEqual(Decimal(r["value"]), Decimal("12.75"))


class AggTests(unittest.TestCase):
    def test_average_and_minmax(self):
        self.assertEqual(Decimal(average(["2", "4"])["value"]),
                         Decimal("3"))
        self.assertEqual(min_max(["3", "1", "9"])["max"], "9")

    def test_empty_refused(self):
        with self.assertRaises(CalcError):
            average([])
        with self.assertRaises(CalcError):
            min_max([])

    def test_percent_change_zero_baseline_refused(self):
        with self.assertRaises(CalcError):
            percent_change("0", "5")

    def test_percent_change_value(self):
        r = percent_change("200", "250")
        self.assertEqual(Decimal(r["value"]), Decimal("25"))


class DistinctProductsTests(unittest.TestCase):
    def test_distinct_products(self):
        orders = [{"lines": [{"product": "X"}, {"product": "Y"}]},
                  {"lines": [{"product": "X"}]}]
        r = distinct_products(orders)
        self.assertEqual(sorted(r["value"]), ["X", "Y"])


if __name__ == "__main__":
    unittest.main()
