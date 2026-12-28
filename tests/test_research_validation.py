"""Synthetic chronological experiment evidence; no training or model promotion."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.market_data import SyntheticStream
from ai_quant.research_validation import (
    ExperimentPlan,
    FeatureEvidence,
    LabelEvidence,
    Observation,
    Partition,
    PurgeReason,
    ResearchValidationError,
    SplitWindow,
    SyntheticDataset,
    ValidationStatus,
    qualify_experiment,
)


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
STREAM = SyntheticStream("cv-fixture", "synthetic-local", "TEST/AUD")
DIGEST = "a" * 64


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def sample(identity, decision, *, start=None, available=None, value="0.25", label=True):
    return Observation(
        identity, at(decision),
        (FeatureEvidence("signal", at(decision - 1 if start is None else start),
                         at(decision), at(decision), Decimal(value), DIGEST),),
        LabelEvidence("positive-net", at(decision + 1),
                      at(decision + 2 if available is None else available), label, DIGEST),
    )


def fixture():
    return SyntheticDataset(
        STREAM, at(40),
        (
            sample("train-a", 2),
            sample("train-overlap", 4, start=3),
            sample("train-b", 7),
            sample("train-late", 9, available=11),
            sample("embargo", 11),
            sample("val-history", 12, start=11),
            sample("val-a", 14),
            sample("val-b", 17),
            sample("hold-a", 25),
            sample("hold-b", 28),
        ),
    )


def plan(dataset=None):
    dataset = fixture() if dataset is None else dataset
    return ExperimentPlan(
        "experiment-a", dataset.sha256, ("signal",), "positive-net", 42, at(41),
        SplitWindow(at(0), at(10)), SplitWindow(at(12), at(22)),
        SplitWindow(at(24), at(34)), timedelta(minutes=2),
    )


def qualify(dataset=None, experiment=None, **kwargs):
    dataset = fixture() if dataset is None else dataset
    experiment = plan(dataset) if experiment is None else experiment
    return qualify_experiment(
        dataset, experiment, **{
            "expected_plan_sha256": experiment.sha256, "evaluated_at": at(42), **kwargs,
        },
    )


class ResearchValidationTests(unittest.TestCase):
    def test_split_and_purge_oracle(self):
        result = qualify()
        self.assertEqual(result.status, ValidationStatus.COMPLETE)
        self.assertEqual(result.train_ids, ("train-a", "train-b"))
        self.assertEqual(result.validation_ids, ("val-a", "val-b"))
        self.assertEqual(result.holdout_ids, ("hold-a", "hold-b"))
        self.assertEqual(
            [(row.sample_id, row.partition, row.reason) for row in result.purged],
            [
                ("train-overlap", Partition.TRAIN, PurgeReason.OVERLAP),
                ("train-late", Partition.TRAIN, PurgeReason.LABEL_NOT_AVAILABLE),
                ("embargo", None, PurgeReason.EMBARGO),
                ("val-history", Partition.VALIDATION, PurgeReason.FEATURE_HISTORY),
            ],
        )
        self.assertEqual(result, qualify())
        self.assertEqual(result.plan_sha256, plan().sha256)
        self.assertEqual(result.dataset_sha256, fixture().sha256)
        self.assertEqual(result.seed, 42)
        self.assertEqual(
            result.provenance_sha256,
            "13db40566c5854d7c720fd985851bd67c85f362d3211c854eddb6f21f3c34cf3",
        )
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(result, qualify())

    def test_label_availability_boundary_and_holdout_not_promoted(self):
        dataset = fixture()
        rows = tuple(replace(row, label=replace(row.label, observed_at=at(10)))
                     if row.sample_id == "train-b" else row for row in dataset.observations)
        changed = replace(dataset, observations=rows)
        result = qualify(changed)
        self.assertEqual(result.train_ids, ("train-a",))
        self.assertIn(PurgeReason.LABEL_NOT_AVAILABLE, [row.reason for row in result.purged])
        self.assertFalse(result.model_promoted)
        # Receipt exposes identifiers, not feature or outcome values.
        self.assertFalse(hasattr(result, "labels"))

    def test_future_or_unknown_observations_rejected(self):
        row = sample("row", 2)
        feature = row.features[0]
        with self.assertRaises(ValueError):
            replace(row, features=(replace(feature, observed_at=at(3)),))
        with self.assertRaises(ValueError):
            replace(row, features=())
        with self.assertRaises(ValueError):
            replace(feature, observed_at=at(1))
        with self.assertRaises((TypeError, ValueError)):
            replace(feature, value=None)
        with self.assertRaises((TypeError, ValueError)):
            replace(row.label, target=None)
        with self.assertRaises(ValueError):
            replace(row.label, observed_at=at(2))
        with self.assertRaises(ValueError):
            replace(fixture(), as_of=at(25))

    def test_order_duplicate_and_schema_validation(self):
        dataset = fixture()
        with self.assertRaises(ValueError):
            replace(dataset, observations=tuple(reversed(dataset.observations)))
        with self.assertRaises(ValueError):
            replace(dataset, observations=(dataset.observations[0],
                                            *dataset.observations))
        with self.assertRaises(ValueError):
            replace(dataset, observations=(
                dataset.observations[0],
                replace(dataset.observations[1], sample_id=dataset.observations[0].sample_id),
                *dataset.observations[2:],
            ))
        with self.assertRaises(ValueError):
            replace(dataset.observations[0], features=(dataset.observations[0].features[0],) * 2)
        with self.assertRaises(ResearchValidationError):
            qualify(dataset, replace(plan(dataset), feature_ids=("other",)))
        with self.assertRaises(ResearchValidationError):
            qualify(dataset, replace(plan(dataset), target_id="other"))

    def test_plan_hash_dataset_pin_and_seed(self):
        dataset, experiment = fixture(), plan()
        with self.assertRaises(ResearchValidationError):
            qualify(dataset, experiment, expected_plan_sha256="0" * 64)
        rows = tuple(replace(row, label=replace(row.label, target=False))
                     if row.sample_id == "hold-a" else row for row in dataset.observations)
        changed = replace(dataset, observations=rows)
        self.assertNotEqual(dataset.sha256, changed.sha256)
        with self.assertRaises(ResearchValidationError):
            qualify(changed, experiment)
        new_receipt = qualify(changed)
        self.assertEqual(new_receipt.train_ids, qualify().train_ids)
        self.assertEqual(new_receipt.holdout_ids, qualify().holdout_ids)
        self.assertNotEqual(new_receipt.provenance_sha256, qualify().provenance_sha256)
        seeded = qualify(dataset, replace(experiment, seed=43))
        self.assertEqual(seeded.train_ids, qualify().train_ids)
        self.assertNotEqual(seeded.provenance_sha256, qualify().provenance_sha256)

    def test_chronological_embargo_and_precommit_validation(self):
        original = plan()
        for changes in (
            {"embargo": timedelta(minutes=-1)}, {"embargo": timedelta(minutes=3)},
            {"validation": SplitWindow(at(9), at(20))},
            {"holdout": SplitWindow(at(21), at(23))},
            {"seed": True}, {"seed": -1},
            {"feature_ids": ("signal", "signal")},
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(original, **changes)
        with self.assertRaises(ResearchValidationError):
            qualify(evaluated_at=at(41))
        with self.assertRaises(ResearchValidationError):
            qualify(experiment=replace(original, registered_at=at(39)))
        with self.assertRaises(ResearchValidationError):
            qualify(experiment=replace(original, holdout=SplitWindow(at(24), at(45))))

    def test_insufficient_split_and_outside_range(self):
        dataset = fixture()
        rows = tuple(row for row in dataset.observations
                     if row.sample_id not in ("hold-a", "hold-b"))
        rows += (sample("outside", 35),)
        shortened = replace(dataset, observations=rows)
        result = qualify(shortened)
        self.assertEqual(result.status, ValidationStatus.INSUFFICIENT)
        self.assertEqual(result.holdout_ids, ())
        self.assertEqual(result.purged[-1].reason, PurgeReason.OUTSIDE_RANGE)

    def test_exact_signed_values_and_canonical_digest(self):
        dataset = fixture()
        row = dataset.observations[0]
        scaled = replace(row, features=(replace(row.features[0], value=Decimal("0.2500")),))
        equivalent = replace(dataset, observations=(scaled, *dataset.observations[1:]))
        self.assertEqual(dataset.sha256, equivalent.sha256)
        negative = replace(row, features=(replace(row.features[0], value=Decimal("-0.25")),))
        self.assertNotEqual(dataset.sha256, replace(
            dataset, observations=(negative, *dataset.observations[1:])
        ).sha256)
        with self.assertRaises(ValueError):
            replace(row.features[0], value=Decimal("NaN"))
        with self.assertRaises(ValueError):
            replace(row.features[0], value=Decimal("0.000000001"))
