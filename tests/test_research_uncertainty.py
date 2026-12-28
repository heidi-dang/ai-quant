"""Invented chronological block-bootstrap support and percentile oracles."""

from dataclasses import replace
from decimal import Decimal, localcontext
import unittest
from unittest.mock import patch

from ai_quant.research_validation import qualify_experiment
from ai_quant.research_uncertainty import (
    BootstrapPlan, BootstrapStatus, UncertaintyError, evaluate_uncertainty,
)
from tests.test_research_metrics import at, fixture as metrics_fixture


def fixture(train=(1, 1, 0, 0), validation=(1, 1, 0, 0), holdout=(1, 1, 0, 0), **kwargs):
    dataset, experiment, split, outcomes, _ = metrics_fixture(train, validation, holdout)
    params = {
        "split_sha256": split.provenance_sha256, "outcomes_sha256": outcomes.sha256,
        "registered_at": at(68), "seed": 73, "block_length": 2, "replicates": 512,
        "confidence_level": Decimal("0.5"), "min_train_support": 2, "min_eval_support": 2,
        **kwargs,
    }
    return dataset, experiment, split, outcomes, BootstrapPlan(**params)


def evaluate(data=None, **kwargs):
    dataset, experiment, split, outcomes, plan = fixture() if data is None else data
    return evaluate_uncertainty(
        dataset, experiment, split, outcomes, plan,
        **{"expected_plan_sha256": plan.sha256, "evaluated_at": at(69), **kwargs},
    )


class ResearchUncertaintyTests(unittest.TestCase):
    def test_independent_moving_block_percentile_oracle(self):
        result = evaluate()
        # [1,1,0,0], length-2 moving blocks: [11,10,00].
        # Two blocks yield rates 0,.25,.5,.75,1 with multiplicities 1,2,3,2,1.
        # With 512 fixed-seed samples the central 50% endpoints are .25 and .75.
        self.assertEqual(result.training.effective_support_proxy, 2)
        for report in (result.validation, result.holdout):
            self.assertEqual(report.status, BootstrapStatus.COMPLETE)
            self.assertEqual(report.support.effective_support_proxy, 2)
            self.assertEqual(report.point_rate, Decimal("0.5"))
            self.assertEqual(report.lower, Decimal("0.25"))
            self.assertEqual(report.upper, Decimal("0.75"))
            self.assertEqual(report.one_sided_lower, Decimal("0.5"))
            self.assertEqual(report.completed_resamples, 512)
            self.assertEqual(report.zero_fill_resamples, 0)
        self.assertEqual(result, evaluate())
        self.assertEqual(
            result.provenance_sha256,
            "f2cc256db9130bd76192b8d19f28e1a1843a821f93fbf446b35890242b283401",
        )
        self.assertFalse(result.model_promoted)
        with localcontext() as context:
            context.prec = 2
            context.Emin = -2
            context.Emax = 2
            self.assertEqual(result, evaluate())
        self.assertEqual(
            result.provenance_sha256,
            "f2cc256db9130bd76192b8d19f28e1a1843a821f93fbf446b35890242b283401",
        )

    def test_exact_outward_rounding_of_fractional_endpoints(self):
        result = evaluate(fixture(
            validation=(1, 0, 0), holdout=(1, 0, 0), block_length=1,
            min_eval_support=1, confidence_level=Decimal("0.8"),
        ))
        # For three independent length-one draws from [1,0,0], rates 0,
        # 1/3, 2/3, 1 occur with probabilities 8/27, 12/27, 6/27, 1/27.
        self.assertEqual(result.validation.point_rate, Decimal("0.333333333333"))
        self.assertEqual(result.validation.lower, Decimal("0"))
        self.assertEqual(result.validation.upper, Decimal("0.666666666667"))

    def test_degenerate_all_win_and_all_loss(self):
        result = evaluate(fixture(validation=(1, 1, 1, 1), holdout=(0, 0, 0, 0)))
        self.assertEqual((result.validation.lower, result.validation.upper),
                         (Decimal("1"), Decimal("1")))
        self.assertEqual((result.holdout.lower, result.holdout.upper),
                         (Decimal("0"), Decimal("0")))
        self.assertEqual(result.holdout.one_sided_lower, Decimal("0"))

    def test_block_support_and_short_or_empty_partition_abstention(self):
        result = evaluate(fixture(min_train_support=3))
        self.assertEqual(result.validation.status, BootstrapStatus.ABSTAIN_TRAIN_SUPPORT)
        self.assertIsNone(result.validation.lower)
        result = evaluate(fixture(min_eval_support=3))
        self.assertEqual(result.holdout.status, BootstrapStatus.ABSTAIN_SUPPORT)
        result = evaluate(fixture(validation=(1,), holdout=()))
        self.assertEqual(result.validation.status, BootstrapStatus.ABSTAIN_SHORT_BLOCK)
        self.assertEqual(result.holdout.status, BootstrapStatus.ABSTAIN_EMPTY)
        self.assertIsNone(result.holdout.point_rate)

    def test_no_fill_and_undefined_resample_abstain(self):
        result = evaluate(fixture(validation=(None, None, None, None),
                                  holdout=(1, None, None, None),
                                  block_length=1, min_eval_support=1))
        self.assertEqual(result.validation.status, BootstrapStatus.ABSTAIN_NO_FILLS)
        self.assertEqual(result.validation.support.no_fill, 4)
        self.assertEqual(result.holdout.status, BootstrapStatus.ABSTAIN_UNDEFINED_RESAMPLE)
        self.assertGreater(result.holdout.zero_fill_resamples, 0)
        self.assertIsNone(result.holdout.lower)

    def test_no_holdout_fit_and_purged_training_excluded(self):
        original = evaluate()
        changed = evaluate(fixture(holdout=(1, 1, 1, 1)))
        self.assertEqual(original.training, changed.training)
        self.assertEqual(original.validation, changed.validation)
        self.assertNotEqual(original.holdout, changed.holdout)
        purged = evaluate(fixture(train=(1, 1, 0, 0, 99)))
        self.assertEqual(original.training, purged.training)
        self.assertEqual(original.validation, purged.validation)

    def test_overlapping_evidence_is_purged_before_bootstrap(self):
        dataset, experiment, split, outcomes, plan = fixture()
        row = dataset.observations[1]
        overlapping = replace(
            row, features=(replace(row.features[0], source_start=at(3)),)
        )
        dataset = replace(dataset, observations=(
            dataset.observations[0], overlapping, *dataset.observations[2:]
        ))
        experiment = replace(experiment, dataset_sha256=dataset.sha256)
        split = qualify_experiment(dataset, experiment, expected_plan_sha256=experiment.sha256,
                                   evaluated_at=at(67))
        outcomes = replace(outcomes, dataset_sha256=dataset.sha256)
        plan = replace(plan, split_sha256=split.provenance_sha256, outcomes_sha256=outcomes.sha256)
        result = evaluate((dataset, experiment, split, outcomes, plan))
        self.assertEqual(result.training.observations, 3)
        self.assertEqual(result.training.effective_support_proxy, 1)
        self.assertEqual(result.holdout.status, BootstrapStatus.ABSTAIN_TRAIN_SUPPORT)

    def test_bounded_work_and_incomplete_records(self):
        # A lowered fixture work ceiling exercises the same pre-resample check
        # without manufacturing a vast dataset or running excess work.
        with patch("ai_quant.research_uncertainty._MAX_DRAWS", 1023):
            self.assertEqual(evaluate().validation.status, BootstrapStatus.ABSTAIN_WORK_LIMIT)
        dataset, experiment, split, outcomes, plan = fixture()
        incomplete = replace(outcomes, records=outcomes.records[:-1])
        with self.assertRaises(UncertaintyError):
            evaluate((dataset, experiment, split, incomplete,
                      replace(plan, outcomes_sha256=incomplete.sha256)))

    def test_explicit_seed_and_pinned_evidence(self):
        dataset, experiment, split, outcomes, plan = fixture()
        changed = evaluate((dataset, experiment, split, outcomes, replace(plan, seed=74)))
        self.assertNotEqual(changed.provenance_sha256, evaluate().provenance_sha256)
        with self.assertRaises(UncertaintyError):
            evaluate(expected_plan_sha256="0" * 64)
        with self.assertRaises(UncertaintyError):
            evaluate((dataset, experiment, replace(split, holdout_ids=split.train_ids),
                      outcomes, plan))
        changed_outcomes = replace(outcomes, records=(
            replace(outcomes.records[0], net_pnl_aud=Decimal("-1")), *outcomes.records[1:]
        ))
        with self.assertRaises(UncertaintyError):
            evaluate((dataset, experiment, split, changed_outcomes,
                      replace(plan, outcomes_sha256=changed_outcomes.sha256)))
        with self.assertRaises(UncertaintyError):
            evaluate((replace(dataset, as_of=at(66)), experiment, split, outcomes, plan))
        with self.assertRaises(UncertaintyError):
            evaluate((dataset, experiment, split, outcomes, replace(plan, registered_at=at(66))))

    def test_nonfinite_invalid_and_immature_evidence(self):
        dataset, experiment, split, outcomes, plan = fixture()
        for kwargs in (
            {"seed": True}, {"block_length": 0}, {"replicates": 0},
            {"confidence_level": Decimal("NaN")}, {"confidence_level": Decimal("1")},
            {"min_train_support": 0}, {"min_eval_support": True},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                replace(plan, **kwargs)
        with self.assertRaises(ValueError):
            replace(outcomes.records[0], net_pnl_aud=Decimal("Infinity"))
        with self.assertRaises(ValueError):
            replace(dataset, as_of=at(20))
        later = replace(outcomes, records=(
            replace(outcomes.records[0], observed_at=at(70)), *outcomes.records[1:]
        ))
        with self.assertRaises(UncertaintyError):
            evaluate((dataset, experiment, split, later,
                      replace(plan, outcomes_sha256=later.sha256)))
        with self.assertRaises(UncertaintyError):
            evaluate(evaluated_at=at(68))

    def test_alternate_valid_receipts_require_matching_pins(self):
        dataset, experiment, split, outcomes, plan = fixture()
        with self.assertRaises(ValueError):
            replace(plan, split_sha256="not-a-digest")
        with self.assertRaises(UncertaintyError):
            evaluate((None, experiment, split, outcomes, plan))
        modified = replace(outcomes, records=(
            replace(outcomes.records[0], net_pnl_aud=Decimal("2")), *outcomes.records[1:]
        ))
        with self.assertRaises(UncertaintyError):
            evaluate((dataset, experiment, split, modified, plan))
        another_experiment = replace(experiment, seed=experiment.seed + 1)
        another_split = qualify_experiment(
            dataset, another_experiment, expected_plan_sha256=another_experiment.sha256,
            evaluated_at=split.evaluated_at,
        )
        with self.assertRaises(UncertaintyError):
            evaluate((dataset, another_experiment, another_split, outcomes, plan))
        with self.assertRaises(UncertaintyError):
            evaluate((dataset, another_experiment, split, outcomes, plan))

    def test_exact_half_even_rounding_at_ties(self):
        from fractions import Fraction
        from ai_quant.research_uncertainty import _rounded

        # 1/8192 = 0.0001220703125, 3/8192 = 0.0003662109375.
        self.assertEqual(_rounded(Fraction(1, 8192)), Decimal("0.000122070312"))
        self.assertEqual(_rounded(Fraction(3, 8192)), Decimal("0.000366210938"))
