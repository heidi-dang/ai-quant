"""Independent synthetic conditional-outcome calibration oracles."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.market_data import SyntheticStream
from ai_quant.research_validation import (
    ExperimentPlan, FeatureEvidence, LabelEvidence, Observation, SplitWindow,
    SyntheticDataset, qualify_experiment,
)
from ai_quant.research_metrics import (
    MetricPlan,
    MetricStatus,
    OutcomeDataset,
    OutcomeRecord,
    ResearchMetricsError,
    evaluate_training_prior,
)


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
STREAM = SyntheticStream("calibration-a", "synthetic-local", "TEST/AUD")
DIGEST = "a" * 64
EDGES = tuple(Decimal(value) for value in ("0", "0.25", "0.5", "0.75", "1"))


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def fixture(train=(1, 2, -1, None), validation=(1, -1, None), holdout=(1, 0, None)):
    rows = []
    records = []
    for name, start, outcomes in (("train", 0, train), ("val", 22, validation),
                                  ("hold", 44, holdout)):
        for index, outcome in enumerate(outcomes):
            identity = f"{name}-{index}"
            decision = start + 2 + index * 4
            target = outcome is not None and outcome > 0
            rows.append(Observation(
                identity, at(decision),
                (FeatureEvidence("signal", at(decision - 1), at(decision), at(decision),
                                 Decimal("1"), DIGEST),),
                LabelEvidence("positive-net", at(decision + 1), at(decision + 2),
                              target, DIGEST),
            ))
            records.append(OutcomeRecord(
                identity, outcome is not None, None if outcome is None else Decimal(outcome),
                at(decision + 2), DIGEST,
            ))
    dataset = SyntheticDataset(STREAM, at(65), tuple(rows))
    experiment = ExperimentPlan(
        "calibration", dataset.sha256, ("signal",), "positive-net", 42, at(66),
        SplitWindow(at(0), at(20)), SplitWindow(at(22), at(42)),
        SplitWindow(at(44), at(64)), timedelta(minutes=2),
    )
    split = qualify_experiment(dataset, experiment, expected_plan_sha256=experiment.sha256,
                               evaluated_at=at(67))
    outcomes = OutcomeDataset(dataset.sha256, tuple(records))
    plan = MetricPlan(split.provenance_sha256, outcomes.sha256, at(68), EDGES, 2, 2, 2)
    return dataset, experiment, split, outcomes, plan


def evaluate(data=None, **kwargs):
    dataset, experiment, split, outcomes, plan = fixture() if data is None else data
    return evaluate_training_prior(
        dataset, experiment, split, outcomes, plan,
        **{"expected_plan_sha256": plan.sha256, "evaluated_at": at(69), **kwargs},
    )


class ResearchMetricsTests(unittest.TestCase):
    def test_independent_numeric_oracle(self):
        receipt = evaluate()
        self.assertEqual(receipt.training_probability, Decimal("0.666666666667"))
        self.assertEqual(receipt.training.filled, 3)
        self.assertEqual(receipt.training.no_fill, 1)
        self.assertEqual(receipt.training.wins, 2)
        self.assertEqual(receipt.training.fill_rate, Decimal("0.75"))
        self.assertEqual(receipt.training.unconditional_win_rate, Decimal("0.5"))
        for report in (receipt.validation, receipt.holdout):
            self.assertEqual(report.status, MetricStatus.COMPLETE)
            self.assertEqual((report.counts.total, report.counts.filled, report.counts.wins),
                             (3, 2, 1))
            self.assertEqual(report.counts.no_fill, 1)
            self.assertEqual(report.brier_score, Decimal("0.277777777778"))  # 5/18
            self.assertEqual(report.log_loss, Decimal("0.752038698388"))
            self.assertEqual(report.counts.fill_rate, Decimal("0.666666666667"))
            self.assertEqual(report.counts.unconditional_win_rate, Decimal("0.333333333333"))
            active = report.reliability_bins[2]
            self.assertEqual((active.count, active.wins, active.supported), (2, 1, True))
            self.assertEqual(active.observed_win_rate, Decimal("0.5"))
            self.assertEqual(active.forecast_mean, receipt.training_probability)
            self.assertTrue(all(bin.count == 0 for bin in (
                report.reliability_bins[0], report.reliability_bins[1], report.reliability_bins[3]
            )))
        self.assertEqual(receipt, evaluate())
        self.assertEqual(
            receipt.provenance_sha256,
            "b5680bc3c266b6c49fc878ac5076fe829751b9421bb8ae03338c1d7a7540d08e",
        )
        self.assertFalse(receipt.model_promoted)

    def test_exact_zero_net_is_not_a_win(self):
        tied = OutcomeRecord("tie", True, Decimal("0"), at(1), DIGEST)
        self.assertFalse(tied.won)

    def test_zero_one_probabilities_without_silent_clipping(self):
        one = evaluate(fixture(train=(1, 1), validation=(1, 2), holdout=(1, -1)))
        self.assertEqual(one.training_probability, Decimal("1"))
        self.assertEqual(one.validation.brier_score, Decimal("0"))
        self.assertEqual(one.validation.log_loss, Decimal("0"))
        self.assertEqual(one.holdout.status, MetricStatus.UNBOUNDED_LOG_LOSS)
        self.assertEqual(one.holdout.brier_score, Decimal("0.5"))
        self.assertIsNone(one.holdout.log_loss)
        self.assertEqual(one.holdout.reliability_bins[-1].count, 2)
        zero = evaluate(fixture(train=(0, -1), validation=(0, -1), holdout=(1, -1)))
        self.assertEqual(zero.training_probability, Decimal("0"))
        self.assertEqual(zero.validation.brier_score, Decimal("0"))
        self.assertEqual(zero.validation.log_loss, Decimal("0"))
        self.assertEqual(zero.holdout.status, MetricStatus.UNBOUNDED_LOG_LOSS)
        self.assertEqual(zero.holdout.reliability_bins[0].count, 2)

    def test_support_and_abstention(self):
        sparse = evaluate(fixture(train=(1, None), validation=(1, -1), holdout=(1, -1)))
        self.assertIsNone(sparse.training_probability)
        self.assertEqual(sparse.validation.status, MetricStatus.ABSTAIN_TRAINING_SUPPORT)
        self.assertIsNone(sparse.validation.brier_score)
        sparse = evaluate(fixture(validation=(None, None), holdout=(1, None)))
        self.assertEqual(sparse.validation.status, MetricStatus.ABSTAIN_EVALUATION_SUPPORT)
        self.assertEqual(sparse.validation.counts.fill_rate, Decimal("0"))
        self.assertEqual(sparse.holdout.status, MetricStatus.ABSTAIN_EVALUATION_SUPPORT)
        dataset, experiment, split, outcomes, plan = fixture()
        low_bins = evaluate((dataset, experiment, split, outcomes, replace(plan, min_bin_fills=3)))
        self.assertEqual(low_bins.holdout.status, MetricStatus.ABSTAIN_BIN_SUPPORT)
        self.assertIsNone(low_bins.holdout.reliability_bins[2].observed_win_rate)

    def test_purged_training_outcome_does_not_enter_prior(self):
        data = fixture(train=(1, 2, -1, None, 999))
        result = evaluate(data)
        self.assertEqual(result.training_probability, Decimal("0.666666666667"))
        self.assertEqual(result.training.total, 4)
        self.assertEqual(data[2].purged[0].sample_id, "train-4")

    def test_training_prior_does_not_fit_on_holdout(self):
        before = evaluate()
        altered = evaluate(fixture(validation=(1, 1, 1), holdout=(1, 1, 1)))
        self.assertEqual(before.training_probability, altered.training_probability)
        self.assertNotEqual(before.holdout.brier_score, altered.holdout.brier_score)
        self.assertEqual(altered.holdout.brier_score, Decimal("0.111111111111"))
        self.assertNotEqual(before.provenance_sha256, altered.provenance_sha256)

    def test_reliability_boundary_exact_and_context_independent(self):
        data = fixture(train=(1, -1), validation=(1, -1), holdout=(1, -1))
        normal = evaluate(data)
        self.assertEqual(normal.holdout.brier_score, Decimal("0.25"))
        self.assertEqual(normal.holdout.log_loss, Decimal("0.693147180560"))  # ln(2)
        self.assertEqual(normal.holdout.reliability_bins[2].count, 2)  # .5 starts bin
        with localcontext() as context:
            context.prec = 2
            context.Emin = -2
            context.Emax = 2
            self.assertEqual(normal, evaluate(data))

    def test_tampered_receipts_outcomes_and_dataset_denied(self):
        dataset, experiment, split, outcomes, plan = fixture()
        with self.assertRaises(ResearchMetricsError):
            evaluate((dataset, experiment, replace(split, train_ids=split.holdout_ids),
                      outcomes, plan))
        with self.assertRaises(ResearchMetricsError):
            evaluate(expected_plan_sha256="0" * 64)
        with self.assertRaises(ResearchMetricsError):
            evaluate((replace(dataset, as_of=at(66)), experiment, split, outcomes, plan))
        changed = replace(
            outcomes, records=(replace(outcomes.records[0], net_pnl_aud=Decimal("-1")),
                               *outcomes.records[1:])
        )
        with self.assertRaises(ResearchMetricsError):
            evaluate((dataset, experiment, split, changed, plan))
        # Even a newly pinned digest cannot contradict the dataset's binary labels.
        with self.assertRaises(ResearchMetricsError):
            evaluate((dataset, experiment, split, changed,
                      replace(plan, outcomes_sha256=changed.sha256)))
        changed = replace(outcomes, records=(replace(outcomes.records[0], observed_at=at(9)),
                                             *outcomes.records[1:]))
        with self.assertRaises(ResearchMetricsError):
            evaluate((dataset, experiment, split, changed,
                      replace(plan, outcomes_sha256=changed.sha256)))

    def test_invalid_definition_and_registration(self):
        dataset, experiment, split, outcomes, plan = fixture()
        with self.assertRaises(ValueError):
            replace(outcomes.records[0], filled=False)
        with self.assertRaises(ValueError):
            replace(outcomes.records[0], net_pnl_aud=None)
        for kwargs in (
            {"bins": (Decimal("0.1"), Decimal("1"))},
            {"bins": (Decimal("0"), Decimal("0.5"), Decimal("0.5"), Decimal("1"))},
            {"min_train_fills": 0}, {"min_eval_fills": True},
        ):
            with self.assertRaises((TypeError, ValueError)):
                replace(plan, **kwargs)
        with self.assertRaises(ResearchMetricsError):
            evaluate(evaluated_at=at(68))
        with self.assertRaises(ResearchMetricsError):
            evaluate((dataset, experiment, split, outcomes, replace(plan, registered_at=at(66))))
