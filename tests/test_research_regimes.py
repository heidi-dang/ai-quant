"""Invented causal regime and two-window out-of-sample stability fixtures."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
import unittest

from ai_quant.research_indicators import IndicatorStatus
from ai_quant.research_regimes import (
    Regime, RegimeConfidence, RegimeConfig, RegimeError, StabilityPlan, StabilityStatus,
    assess_stability, classify_regime,
)
from tests.test_research_indicators import CONFIG, INTERVAL, STREAM, T0, evidence


REGIME_CONFIG = RegimeConfig(Decimal("0.03"), Decimal("0.5"))


def classify(closes=(10, 12, 14, 16, 18), *, regime_config=REGIME_CONFIG, **kwargs):
    series, replay = evidence(closes, **kwargs)
    return classify_regime(series, replay, CONFIG, regime_config, decision_at=series.as_of)


def stability_fixture(holdout_closes=(10, 12, 14, 16, 18), **kwargs):
    calibration = evidence()
    holdout = evidence(holdout_closes, start=T0 + timedelta(seconds=60),
                       seq_start=100, **kwargs)
    plan = StabilityPlan(
        STREAM, CONFIG, REGIME_CONFIG, INTERVAL,
        calibration[0].start, calibration[0].end, calibration[0].as_of,
        T0 + timedelta(seconds=55), holdout[0].start, holdout[0].end, holdout[0].as_of,
    )
    return calibration, holdout, plan


def compare(data=None, **kwargs):
    calibration, holdout, plan = stability_fixture() if data is None else data
    return assess_stability(*calibration, *holdout, plan,
                            **{"expected_plan_sha256": plan.sha256, **kwargs})


class RegimeTests(unittest.TestCase):
    def test_independent_regime_oracles(self):
        up = classify()
        self.assertEqual(up.regime, Regime.TREND_UP)
        self.assertEqual(up.confidence, RegimeConfidence.SYNTHETIC_RULE_EVIDENCE)
        self.assertEqual(classify((18, 16, 14, 12, 10)).regime, Regime.TREND_DOWN)
        self.assertEqual(classify((10, 10, 10, 10, 10)).regime, Regime.RANGE)
        self.assertEqual(classify(regime_config=replace(
            REGIME_CONFIG, volatility_threshold=Decimal("0.1")
        )).regime, Regime.HIGH_VOLATILITY)
        self.assertFalse(up.model_promoted)
        self.assertEqual(up, classify())
        self.assertEqual(
            up.provenance_sha256,
            "06b505387b9d32f1ae0e58887906253076de768e4b0c4e2a86e93d9387f572fe",
        )
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(up, classify())
        self.assertEqual(
            up.provenance_sha256,
            "06b505387b9d32f1ae0e58887906253076de768e4b0c4e2a86e93d9387f572fe",
        )

    def test_exact_boundary_and_high_volatility_priority(self):
        config = replace(REGIME_CONFIG, trend_threshold=Decimal("0.0625"))
        self.assertEqual(classify(regime_config=config).regime, Regime.TREND_UP)
        config = replace(config, trend_threshold=Decimal("0.06250001"))
        self.assertEqual(classify(regime_config=config).regime, Regime.RANGE)
        config = replace(REGIME_CONFIG, volatility_threshold=Decimal("0.3"))
        result = classify((18, 16, 14, 12, 10), regime_config=config)
        self.assertEqual(result.regime, Regime.HIGH_VOLATILITY)

    def test_abstain_missing_and_insufficient_evidence(self):
        missing = classify(missing=(2,))
        self.assertEqual(missing.regime, Regime.ABSTAIN)
        self.assertEqual(missing.confidence, RegimeConfidence.INSUFFICIENT_EVIDENCE)
        self.assertEqual(missing.indicators.status, IndicatorStatus.MISSING)
        self.assertEqual(classify((10, 12, 14)).regime, Regime.ABSTAIN)
        series, replay = evidence()
        stale = classify_regime(series, replay, CONFIG, REGIME_CONFIG,
                                decision_at=series.end + timedelta(seconds=6))
        self.assertEqual(stale.regime, Regime.ABSTAIN)
        self.assertEqual(stale.indicators.status, IndicatorStatus.STALE)
        with self.assertRaises(RegimeError):
            classify_regime(series, replay, CONFIG, REGIME_CONFIG, decision_at=series.end)
        with self.assertRaises(ValueError):
            RegimeConfig(Decimal("0"), Decimal("0.1"))
        with self.assertRaises(ValueError):
            RegimeConfig(Decimal("0.1"), Decimal("1.1"))

    def test_synthetic_out_of_sample_stability_and_prehash(self):
        matched = compare()
        self.assertEqual(matched.status, StabilityStatus.SAME_LABEL)
        self.assertEqual(matched.calibration.regime, Regime.TREND_UP)
        self.assertEqual(matched.holdout.regime, Regime.TREND_UP)
        self.assertEqual(matched, compare())
        self.assertEqual(
            matched.provenance_sha256,
            "e939b7e270f0aaa3536047809d6614f2ea7376a26d0795acfc0a03a69b5cce79",
        )
        changed = compare(stability_fixture((18, 16, 14, 12, 10)))
        self.assertEqual(changed.status, StabilityStatus.CHANGED_LABEL)
        self.assertEqual(changed.calibration, matched.calibration)
        self.assertNotEqual(changed.provenance_sha256, matched.provenance_sha256)
        self.assertFalse(changed.model_promoted)
        abstained = compare(stability_fixture(missing=(1,)))
        self.assertEqual(abstained.status, StabilityStatus.ABSTAIN)
        with self.assertRaises(RegimeError):
            compare(expected_plan_sha256="0" * 64)

    def test_stability_rejects_overlapping_or_unregistered_windows(self):
        calibration, holdout, plan = stability_fixture()
        for changed in (
            {"registered_at": plan.holdout_start},
            {"holdout_start": plan.calibration_end - timedelta(seconds=1)},
            {"calibration_decision_at": plan.calibration_end - timedelta(seconds=1)},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                replace(plan, **changed)
        with self.assertRaises(RegimeError):
            assess_stability(*calibration, *calibration, plan, expected_plan_sha256=plan.sha256)
        overlapping_sequence = evidence(start=holdout[0].start, seq_start=1)
        with self.assertRaises(RegimeError):
            assess_stability(*calibration, *overlapping_sequence, plan,
                             expected_plan_sha256=plan.sha256)

    def test_missing_regime_configuration_or_stability_plan(self):
        calibration, holdout, plan = stability_fixture()
        with self.assertRaises(RegimeError):
            classify_regime(*calibration, CONFIG, None, decision_at=calibration[0].as_of)
        with self.assertRaises(RegimeError):
            assess_stability(*calibration, *holdout, None, expected_plan_sha256=plan.sha256)
        with self.assertRaises(TypeError):
            replace(plan, indicator_config=None)
        with self.assertRaises(ValueError):
            replace(plan, interval=timedelta(0))
        with self.assertRaises(ValueError):
            replace(plan, interval=timedelta(seconds=11))
