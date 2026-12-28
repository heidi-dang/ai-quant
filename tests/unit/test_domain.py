from datetime import datetime, timezone
from decimal import Decimal
import unittest

from ai_quant.domain import Environment, Mandate, Scope, exact_decimal, utc_time, validate_decimal


class DomainTests(unittest.TestCase):
    def test_exact_values_are_parsed_without_float_conversion(self):
        self.assertEqual(exact_decimal("0.00000001"), Decimal("0.00000001"))
        self.assertEqual(exact_decimal("1000.25"), Decimal("1000.25"))

    def test_invalid_or_unbounded_values_are_rejected(self):
        for value in (True, 1, 1.1, "NaN", "Infinity", "1e3", " 1", "-1",
                      "0.000000001", "1000000000001", ""):
            with self.subTest(value=value), self.assertRaises((ValueError, TypeError)):
                exact_decimal(value)

    def test_mandate_requires_four_valid_decimal_values(self):
        mandate = Mandate.from_strings("0.55", "10000", "8", "0.5")
        self.assertEqual(mandate.capital_aud, Decimal("10000"))
        for values in (("1.01", "100", "8", "1"), ("0.5", "0", "8", "1"),
                       ("0.5", "100", "101", "1"), ("0.5", "100", "8", "0")):
            with self.subTest(values=values), self.assertRaises(ValueError):
                Mandate.from_strings(*values)

    def test_scope_never_defaults_to_live(self):
        with self.assertRaises(TypeError):
            Scope("workspace", "paper")
        with self.assertRaises(ValueError):
            Scope("", Environment.PAPER)
        self.assertIs(Scope("research-1", Environment.PAPER).environment, Environment.PAPER)

    def test_time_must_be_timezone_aware_utc(self):
        t = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.assertEqual(utc_time(t), t)
        with self.assertRaises(ValueError):
            utc_time(datetime(2026, 1, 1))

    def test_bounded_decimal_exponents_and_nonfinite_values(self):
        for value in (Decimal("0E+99999"), Decimal("NaN"), Decimal("Infinity"),
                      Decimal("1E-99"), Decimal("-0")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_decimal(value)
