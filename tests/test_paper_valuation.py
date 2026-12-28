"""Exact synthetic mark/FX valuation and conservative rounding oracles."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.paper_valuation import (
    FxDirection, FxEvidence, InstrumentForm, PaperMarkEvidence, ValuationMode,
    ValuationReason, ValuationRequest, ValuationVerificationError, assess_valuation,
)


D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
REQUEST = ValuationRequest(
    1, SCOPE, "fixture-venue", "BTC", "AUD", InstrumentForm.LINEAR_SPOT, D("0.12345678"),
    D("0.12345678"), T, "a" * 64,
)
MARK = PaperMarkEvidence(
    1, SCOPE, "fixture-venue", "BTC", "AUD", InstrumentForm.LINEAR_SPOT,
    D("10.12345678"), D("10.23456789"), D("5"), T, T + timedelta(seconds=120),
    "b" * 64, True,
)
USDT_REQUEST = replace(REQUEST, quote="USDT", quantity=D("0.25"),
                       unpaid_liability_quote=D("100"))
USDT_MARK = replace(MARK, quote="USDT", lower_price_quote=D("40000"),
                    upper_price_quote=D("41000"), haircut_pct=D("10"))
FX = FxEvidence(
    1, SCOPE, "fixture-fx", "USDT", FxDirection.AUD_PER_QUOTE, D("1.4"), D("1.6"),
    D("5"), T, T + timedelta(seconds=120), "c" * 64, True,
)


def assess(request=REQUEST, mark=MARK, fx=None, **overrides):
    values = dict(expected_mark_digest=mark.sha256, expected_fx_digest=fx.sha256 if fx else None,
                  now=T)
    values.update(overrides)
    return assess_valuation(request, mark, fx=fx, **values)


def outward(value, *, upward):
    # Independent integer division oracle; no Decimal context arithmetic.
    scaled = value * 100000000
    units, remainder = divmod(scaled.numerator, scaled.denominator)
    if upward and remainder:
        units += 1
    whole, fraction = divmod(units, 100000000)
    return D(f"{whole}.{fraction:08d}")


class MarkTests(unittest.TestCase):
    def test_direct_aud_mark_uses_explicit_prices_not_acquisition_cost(self):
        result = assess()
        qty = Fraction(REQUEST.quantity)
        expected_lower = outward(qty * Fraction(MARK.lower_price_quote) * Fraction(95, 100),
                                 upward=False)
        expected_upper = outward(qty * Fraction(MARK.upper_price_quote), upward=True)
        self.assertEqual(result.mode, ValuationMode.PAPER_AUD_ASSESSMENT)
        self.assertTrue(result.aud_assessed)
        self.assertEqual(result.conservative_asset_value_aud, expected_lower)
        self.assertEqual(result.gross_notional_aud, expected_upper)
        self.assertEqual(result.liability_aud_upper, REQUEST.unpaid_liability_quote)
        self.assertEqual(result.conservative_asset_value_quote, expected_lower)
        self.assertEqual(result.gross_notional_quote, expected_upper)
        self.assertEqual(result.quote_currency, "AUD")
        self.assertEqual(result, assess())
        with self.assertRaises(FrozenInstanceError):
            result.gross_notional_aud = D("0")

    def test_btcusdt_stays_research_only_without_explicit_verified_fx(self):
        for fx, reason in ((None, ValuationReason.FX_REQUIRED),
                           (replace(FX, verified=False), ValuationReason.FX_UNVERIFIED)):
            result = assess(USDT_REQUEST, USDT_MARK, fx)
            self.assertEqual(result.mode, ValuationMode.QUOTE_RESEARCH_ONLY)
            self.assertEqual(result.reason, reason)
            self.assertFalse(result.aud_assessed)
            self.assertEqual(result.quote_currency, "USDT")
            self.assertEqual(result.conservative_asset_value_quote, D("9000"))
            self.assertEqual(result.gross_notional_quote, D("10250"))
            self.assertIsNone(result.conservative_asset_value_aud)
            self.assertIsNone(result.gross_notional_aud)
            self.assertIsNone(result.liability_aud_upper)

    def test_direct_fx_asset_haircut_and_upper_liability_not_netted(self):
        result = assess(USDT_REQUEST, USDT_MARK, FX)
        self.assertTrue(result.aud_assessed)
        self.assertEqual(result.conservative_asset_value_aud, D("11970"))
        self.assertEqual(result.gross_notional_aud, D("16400"))
        self.assertEqual(result.liability_aud_upper, D("160"))
        self.assertEqual(result.unpaid_liability_quote, D("100"))
        higher_haircut = assess(USDT_REQUEST, USDT_MARK, replace(FX, haircut_pct=D("100")))
        self.assertEqual(higher_haircut.conservative_asset_value_aud, 0)
        self.assertEqual(higher_haircut.gross_notional_aud, result.gross_notional_aud)
        self.assertEqual(higher_haircut.liability_aud_upper, result.liability_aud_upper)

    def test_reverse_rate_direction_uses_exact_reciprocal_outward_rounding(self):
        reverse = replace(FX, direction=FxDirection.QUOTE_PER_AUD,
                          lower_rate=D("0.63"), upper_rate=D("0.71"))
        result = assess(USDT_REQUEST, USDT_MARK, reverse)
        self.assertEqual(result.conservative_asset_value_aud,
                         outward(Fraction(9000) / Fraction(71, 100) * Fraction(95, 100),
                                 upward=False))
        self.assertEqual(result.gross_notional_aud,
                         outward(Fraction(10250) / Fraction(63, 100), upward=True))
        self.assertEqual(result.liability_aud_upper,
                         outward(Fraction(100) / Fraction(63, 100), upward=True))

    def test_conversion_does_not_round_intermediate_quote_amount_and_ignores_context(self):
        request = replace(USDT_REQUEST, quantity=D("0.00000001"),
                          unpaid_liability_quote=D("0"))
        mark = replace(USDT_MARK, lower_price_quote=D("0.00000001"),
                       upper_price_quote=D("0.00000001"), haircut_pct=D("0"))
        fx = replace(FX, lower_rate=D("100000000"), upper_rate=D("100000000"),
                     haircut_pct=D("0"))
        normal = assess(request, mark, fx)
        with localcontext() as context:
            context.prec = 2
            result = assess(request, mark, fx)
        self.assertEqual(result, normal)
        self.assertEqual(result.conservative_asset_value_quote, D("0"))
        self.assertEqual(result.gross_notional_quote, D("0.00000001"))
        self.assertEqual(result.conservative_asset_value_aud, D("0.00000001"))
        self.assertEqual(result.gross_notional_aud, D("0.00000001"))

    def test_mismatched_fx_currency_never_assumes_usdt_equals_usd(self):
        for fx in (replace(FX, quote_currency="USD"), replace(
                FX, scope=Scope("other", Environment.PAPER))):
            with self.assertRaises(ValuationVerificationError):
                assess(USDT_REQUEST, USDT_MARK, fx)
        with self.assertRaises(ValuationVerificationError):
            assess(REQUEST, MARK, FX)
        for overrides in (dict(expected_fx_digest=None), dict(expected_fx_digest="f" * 64)):
            with self.assertRaises(ValuationVerificationError):
                assess(USDT_REQUEST, USDT_MARK, FX, **overrides)

    def test_unknown_liability_and_stale_liability_observation_deny(self):
        unknown = replace(REQUEST, unpaid_liability_quote=None, liability_observed_at=None,
                          liability_evidence_sha256=None)
        for request in (unknown, replace(REQUEST, liability_observed_at=T - timedelta(seconds=61)),
                        replace(REQUEST, liability_observed_at=T + timedelta(seconds=1))):
            with self.assertRaises(ValuationVerificationError):
                assess(request)

    def test_scope_venue_asset_quote_and_contract_form_must_match(self):
        for mark in (replace(MARK, scope=Scope("other", Environment.PAPER)),
                     replace(MARK, venue="fixture-other"), replace(MARK, base="ETH"),
                     replace(MARK, quote="USD")):
            with self.assertRaises(ValuationVerificationError):
                assess(mark=mark)
        for form in InstrumentForm:
            if form is not InstrumentForm.LINEAR_SPOT:
                with self.subTest(form=form), self.assertRaises(ValuationVerificationError):
                    assess(replace(REQUEST, form=form), replace(MARK, form=form))
        with self.assertRaises(ValuationVerificationError):
            assess(mark=replace(MARK, verified=False))
        with self.assertRaises(ValuationVerificationError):
            assess(expected_mark_digest="f" * 64)

    def test_mark_and_fx_freshness_and_expiry_are_independent(self):
        for mark in (replace(MARK, observed_at=T - timedelta(seconds=61)),
                     replace(MARK, observed_at=T + timedelta(seconds=1)),
                     replace(MARK, observed_at=T - timedelta(seconds=1), expires_at=T)):
            with self.assertRaises(ValuationVerificationError):
                assess(mark=mark)
        for fx in (replace(FX, observed_at=T - timedelta(seconds=61)),
                   replace(FX, observed_at=T + timedelta(seconds=1)),
                   replace(FX, observed_at=T - timedelta(seconds=1), expires_at=T)):
            with self.assertRaises(ValuationVerificationError):
                assess(USDT_REQUEST, USDT_MARK, fx)
        self.assertTrue(assess(now=T + timedelta(seconds=60)).aud_assessed)
        with self.assertRaises(ValuationVerificationError):
            assess(now=T + timedelta(seconds=61))

    def test_bounds_and_malformed_evidence_fail_closed(self):
        for obj, changes in (
            (REQUEST, dict(schema_version=True)), (REQUEST, dict(quantity=1.0)),
            (REQUEST, dict(quantity=D("0"))), (REQUEST, dict(venue="external")),
            (REQUEST, dict(scope=Scope("fixture", Environment.DEMO))),
            (REQUEST, dict(base="AUD")), (REQUEST, dict(unpaid_liability_quote=None)),
            (MARK, dict(upper_price_quote=D("1"))), (MARK, dict(lower_price_quote=D("-1"))),
            (MARK, dict(haircut_pct=D("100.00000001"))), (MARK, dict(verified=1)),
            (MARK, dict(expires_at=T)), (MARK, dict(observed_at=T.replace(tzinfo=None))),
            (FX, dict(lower_rate=D("0"))), (FX, dict(direction="AUD_PER_QUOTE")),
            (FX, dict(quote_currency="AUD")), (FX, dict(evidence_sha256="A" * 64)),
        ):
            with self.subTest(obj=obj, changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(obj, **changes)
        huge = replace(REQUEST, quantity=D("1000000000000"))
        with self.assertRaises(ValuationVerificationError):
            assess(huge)

    def test_receipt_preserves_oldest_observation_and_earliest_expiry(self):
        request = replace(USDT_REQUEST, liability_observed_at=T - timedelta(seconds=10))
        fx = replace(FX, observed_at=T - timedelta(seconds=30),
                     expires_at=T + timedelta(seconds=20))
        result = assess(request, USDT_MARK, fx)
        self.assertEqual(result.observed_at, fx.observed_at)
        self.assertEqual(result.expires_at, fx.expires_at)
        self.assertEqual(result.checked_at, T)
        quote_only = assess(request, USDT_MARK)
        self.assertEqual(quote_only.observed_at, request.liability_observed_at)
        self.assertEqual(quote_only.expires_at, USDT_MARK.expires_at)

    def test_receipt_digest_binds_all_mark_and_fx_context(self):
        first = assess(USDT_REQUEST, USDT_MARK, FX)
        for request, mark, fx in (
            (replace(USDT_REQUEST, liability_evidence_sha256="f" * 64), USDT_MARK, FX),
            (USDT_REQUEST, replace(USDT_MARK, evidence_sha256="f" * 64), FX),
            (USDT_REQUEST, USDT_MARK, replace(FX, source_id="fixture-other-fx")),
            (USDT_REQUEST, USDT_MARK, replace(FX, evidence_sha256="f" * 64)),
        ):
            self.assertNotEqual(assess(request, mark, fx).valuation_digest, first.valuation_digest)
        self.assertNotEqual(assess(USDT_REQUEST, USDT_MARK, FX,
                                   now=T + timedelta(seconds=1)).valuation_digest,
                            first.valuation_digest)
