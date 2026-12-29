"""Invented, nontrade collateral and maintenance scenario fixtures."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D, localcontext
from fractions import Fraction as F
import random
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.research_instrument_stress import (
    ContractKind, Eligibility, InstrumentStressError, MarginTier, MarginMode,
    StressCategory, StressMetadata, StressScenario, StressReason,
    review_instrument_stress, verify_instrument_stress,
)

NOW = datetime(2024, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture-instrument-stress", Environment.HISTORICAL)


def material():
    metadata = StressMetadata(SCOPE, "fixture-contract-a", ContractKind.INVENTED_LINEAR,
                              Eligibility.FIXTURE_ONLY, MarginMode.ISOLATED,
                              D("1"), D("10"), (MarginTier(D("100"), D("5")),
                                               MarginTier(D("200"), D("12"))),
                              NOW, "a"*64)
    scenario = StressScenario(SCOPE, metadata.sha256, D("100"), D("100"), D("0"),
                              D("0"), D("10"), D("6"), D("0"), D("1"),
                              D("100"), D("10"), NOW+timedelta(seconds=1), "b"*64)
    return metadata, scenario


def review(meta, scenario, **kwargs):
    args = dict(expected_metadata_sha256=meta.sha256, expected_scenario_sha256=scenario.sha256,
                checked_at=NOW+timedelta(seconds=2))
    args.update(kwargs)
    return review_instrument_stress(meta, scenario, **args)


def revise(meta, scenario, **kwargs):
    changed = replace(meta, **kwargs)
    return changed, replace(scenario, metadata_sha256=changed.sha256)


class InstrumentStressTests(unittest.TestCase):
    def test_f04_injected_headroom_below_maintenance(self):
        meta, scenario = material()
        receipt = review(meta, scenario)
        self.assertEqual(receipt.category, StressCategory.MAINTENANCE_BREACH)
        self.assertEqual(receipt.stressed_equity_aud, F(4))
        self.assertEqual(receipt.maintenance_aud, F(5))
        self.assertEqual(receipt.maintenance_headroom_aud, F(-1))
        self.assertIn(StressReason.MAINTENANCE_BREACH, receipt.reasons)
        self.assertFalse(receipt.actionable)
        self.assertFalse(receipt.eligible_for_exposure)

    def test_f28_no_double_counted_collateral(self):
        meta, scenario = material()
        scenario = replace(scenario, haircut_pct=D("30"), liabilities_aud=D("40"),
                           posted_margin_aud=D("40"), mark_loss_aud=D("0"),
                           declared_leverage=D("2.5"))
        receipt = review(meta, scenario)
        self.assertEqual(receipt.available_collateral_aud, F(30))
        self.assertEqual(receipt.stressed_equity_aud, F(30))
        self.assertIn(StressReason.COLLATERAL_SHORTFALL, receipt.reasons)
        self.assertFalse(receipt.eligible_for_exposure)

    def test_f56_unknown_contract_tier_margin_and_eligibility_block_arithmetic(self):
        meta, scenario = material()
        for changes, reason in (
            ({"kind": ContractKind.UNKNOWN}, StressReason.CONTRACT_UNKNOWN),
            ({"kind": ContractKind.UNSUPPORTED_INVERSE}, StressReason.CONTRACT_UNKNOWN),
            ({"multiplier": None}, StressReason.CONTRACT_UNKNOWN),
            ({"tiers": ()}, StressReason.TIER_UNKNOWN),
            ({"max_fixture_leverage": None}, StressReason.LEVERAGE_UNKNOWN),
            ({"margin_mode": MarginMode.UNKNOWN}, StressReason.ISOLATION_UNKNOWN),
            ({"margin_mode": MarginMode.CROSS}, StressReason.ISOLATION_UNKNOWN),
            ({"eligibility": Eligibility.UNKNOWN}, StressReason.ELIGIBILITY_UNKNOWN),
            ({"eligibility": Eligibility.DENIED}, StressReason.ELIGIBILITY_UNKNOWN),
        ):
            with self.subTest(changes=changes):
                m, s = revise(meta, scenario, **changes)
                report = review(m, s)
                self.assertEqual(report.category, StressCategory.PREREQUISITE_DENIED)
                self.assertIn(reason, report.reasons)
                self.assertIsNone(report.stressed_equity_aud)
                self.assertFalse(report.eligible_for_exposure)
        for changes in ({"declared_leverage": None}, {"liabilities_aud": None},
                        {"full_notional_aud": D("201")}, {"declared_leverage": D("5")}):
            self.assertEqual(review(meta, replace(scenario, **changes)).category,
                             StressCategory.PREREQUISITE_DENIED)

    def test_buffer_and_full_notional_caps_independent_of_margin(self):
        meta, scenario = material()
        for mark_loss, category in (("0", StressCategory.BUFFER_RETAINED),
                                    ("4", StressCategory.BUFFER_RETAINED),
                                    ("4.00000001", StressCategory.BUFFER_BREACH),
                                    ("5", StressCategory.BUFFER_BREACH),
                                    ("5.00000001", StressCategory.MAINTENANCE_BREACH)):
            report = review(meta, replace(scenario, mark_loss_aud=D(mark_loss)))
            self.assertEqual(report.category, category)
            self.assertFalse(report.actionable)
        report = review(meta, replace(scenario, notional_ceiling_aud=D("99.99999999"),
                                      mark_loss_aud=D("0")))
        self.assertIn(StressReason.FULL_NOTIONAL_LIMIT, report.reasons)
        self.assertFalse(report.eligible_for_exposure)

    def test_exact_numeric_independent_integer_oracle(self):
        meta, scenario = material()
        rng = random.Random(239)
        for _ in range(100):
            haircut = rng.randint(0, 100)
            liabilities = rng.randint(0, 10000)
            loss = rng.randint(0, 1200)
            cost = rng.randint(0, 200)
            s = replace(scenario, haircut_pct=D(haircut),
                        liabilities_aud=D(liabilities)/100,
                        mark_loss_aud=D(loss)/100, stress_cost_aud=D(cost)/100)
            with localcontext() as context:
                context.prec = 2
                report = review(meta, s)
            available = 10000-100*haircut-liabilities
            equity = min(1000, max(0, available))-loss-cost
            self.assertEqual(report.available_collateral_aud, F(available,100))
            self.assertEqual(report.stressed_equity_aud, F(equity,100))
            self.assertEqual(report.maintenance_headroom_aud, F(equity-500,100))

    def test_pins_scope_availability_and_receipt(self):
        meta, scenario = material()
        report = review(meta, scenario)
        self.assertTrue(verify_instrument_stress(report, expected_receipt_sha256=report.sha256,
                                               expected_metadata_sha256=meta.sha256,
                                               expected_scenario_sha256=scenario.sha256))
        for key in ("expected_metadata_sha256", "expected_scenario_sha256"):
            with self.assertRaises(InstrumentStressError):
                review(meta, scenario, **{key:"c"*64})
        self.assertFalse(verify_instrument_stress(report, expected_receipt_sha256="c"*64,
                                               expected_metadata_sha256=meta.sha256,
                                               expected_scenario_sha256=scenario.sha256))
        for s in (replace(scenario, metadata_sha256="c"*64),
                  replace(scenario, scope=Scope("fixture-other", Environment.HISTORICAL)),
                  replace(scenario, observed_at=NOW-timedelta(seconds=1))):
            with self.assertRaises(InstrumentStressError):
                review(meta, s)
        for stamp in (NOW, NOW+timedelta(seconds=61)):
            with self.assertRaises(InstrumentStressError):
                review(meta, scenario, checked_at=stamp)

    def test_tier_boundary_and_exact_nontrade_buffer(self):
        meta, scenario = material()
        second = replace(scenario, full_notional_aud=D("100.00000001"),
                         posted_margin_aud=D("100.00000001"), declared_leverage=D("1"),
                         collateral_aud=D("200"), notional_ceiling_aud=D("200"))
        report = review(meta, second)
        self.assertEqual(report.maintenance_aud, F(12))
        self.assertEqual(report.category, StressCategory.BUFFER_RETAINED)
        self.assertFalse(report.eligible_for_exposure)
        self.assertEqual(review(meta, replace(second, full_notional_aud=D("200"),
                              posted_margin_aud=D("200"))).maintenance_aud, F(12))
        short = replace(scenario, collateral_aud=D("9"), mark_loss_aud=D("0"))
        self.assertEqual(review(meta, short).category, StressCategory.COLLATERAL_BREACH)
        over = replace(scenario, notional_ceiling_aud=D("99"), mark_loss_aud=D("0"))
        self.assertEqual(review(meta, over).category, StressCategory.FULL_NOTIONAL_BREACH)

    def test_malformed_context_amounts_and_metadata_rejected(self):
        meta, scenario = material()
        tier = meta.tiers[0]
        for obj, changes in (
            (meta, {"scope": Scope("fixture-paper", Environment.PAPER)}),
            (meta, {"scope": Scope("ordinary", Environment.HISTORICAL)}),
            (meta, {"contract_id": "BTC-AUD"}),
            (meta, {"eligibility": "fixture-only"}),
            (meta, {"tiers": [tier]}), (meta, {"tiers": (object(),)}),
            (meta, {"tiers": (tier, tier)}),
            (meta, {"tiers": (tier, MarginTier(D("200"), D("1")))}),
            (meta, {"tiers": (tier,)*33}),
            (tier, {"maintenance_aud": D("101")}),
            (tier, {"upper_notional_aud": D("0")}),
            (scenario, {"evidence_sha256": "invalid"}),
            (scenario, {"posted_margin_aud": D("0")}),
            (scenario, {"haircut_pct": D("100.00000001")}),
            (scenario, {"stress_cost_aud": D("-1")}),
            (scenario, {"mark_loss_aud": 0.5}),
            (scenario, {"mark_loss_aud": D("NaN")}),
            (scenario, {"collateral_aud": D("0.000000001")}),
            (scenario, {"observed_at": NOW.replace(tzinfo=None)}),
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(obj, **changes)
        with self.assertRaises(TypeError):
            review_instrument_stress(object(), scenario, expected_metadata_sha256=meta.sha256,
                                     expected_scenario_sha256=scenario.sha256, checked_at=NOW)
        with self.assertRaises(TypeError):
            verify_instrument_stress(object(), expected_receipt_sha256="a"*64,
                                     expected_metadata_sha256=meta.sha256,
                                     expected_scenario_sha256=scenario.sha256)

    def test_rehashed_receipt_cannot_change_derived_cash_or_reuse_source(self):
        meta, scenario = material()
        report = review(meta, scenario)
        before, equity = report.sha256, report.stressed_equity_aud
        with self.assertRaisesRegex((TypeError, ValueError), "init=False"):
            replace(report, stressed_equity_aud=F(999))
        self.assertEqual(report.sha256, before)
        self.assertEqual(report.stressed_equity_aud, equity)
        with self.assertRaises(TypeError):
            replace(report, metadata=object())
        with self.assertRaises(InstrumentStressError):
            review(meta, replace(scenario, evidence_sha256=meta.evidence_sha256))
        altered = replace(report, scenario=replace(scenario, mark_loss_aud=D("0")))
        self.assertNotEqual(altered.sha256, report.sha256)
        self.assertFalse(verify_instrument_stress(altered, expected_receipt_sha256=altered.sha256,
                                                expected_metadata_sha256=meta.sha256,
                                                expected_scenario_sha256=scenario.sha256))
        for field in ("collateral_aud", "haircut_pct", "liabilities_aud"):
            denied = review(meta, replace(scenario, **{field: None}))
            self.assertIn(StressReason.COLLATERAL_UNKNOWN, denied.reasons)
            self.assertIsNone(denied.available_collateral_aud)
        for changes, reason in (
            ({"multiplier":D("2")}, StressReason.CONTRACT_UNKNOWN),
            ({"max_fixture_leverage":D("9")}, StressReason.LEVERAGE_UNKNOWN),
        ):
            m,s = revise(meta, scenario, **changes)
            self.assertIn(reason, review(m,s).reasons)

    def test_distinct_metadata_scenario_content_and_evidence_roles(self):
        meta,scenario=material()
        report=review(meta,scenario)
        for pin in (meta.evidence_sha256,meta.sha256):
            same=replace(scenario,evidence_sha256=pin)
            with self.subTest(pin=pin,entry="review"),self.assertRaises(InstrumentStressError):
                review(meta,same)
            with self.subTest(pin=pin,entry="reconstruction"),self.assertRaises(InstrumentStressError):
                replace(report,scenario=same)
        m,s=revise(meta,scenario,evidence_sha256=scenario.evidence_sha256)
        with self.assertRaises(InstrumentStressError):
            review(m,s)
        self.assertTrue(verify_instrument_stress(report,expected_receipt_sha256=report.sha256,
            expected_metadata_sha256=meta.sha256,expected_scenario_sha256=scenario.sha256))
        self.assertFalse(report.actionable)
