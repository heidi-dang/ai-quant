"""Regression oracles for exact nested result types in synthetic trial histories."""
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
import unittest

from ai_quant.research_trial_control import TrialStatus
from tests.test_research_independent_validation import assess, material


class TrialIntegrityTests(unittest.TestCase):
    def test_malformed_holdout_cannot_qualify_a_valid_independent_reproduction(self):
        values, _ = material()
        trials = values["trials"]
        holdout = trials.holdout
        self.assertTrue(assess(values).research_ready)
        # bool and int compare equal in Python, but only the exact typed
        # eligibility boolean is allowable in the retained assessment.
        with self.assertRaises((TypeError, ValueError)):
            malformed = replace(trials, holdout=replace(holdout,
                assessment=replace(holdout.assessment, eligible=1)))
            self.assertFalse(assess(values, trials=malformed).research_ready)

    def test_equal_valued_wrong_types_rejected_in_nested_selection_and_holdout(self):
        values, _ = material()
        trials = values["trials"]
        for key, malformed in (
            ("wins", Decimal("2")), ("nonzero_pairs", Fraction(2)),
            ("raw_p", Decimal("0.25")), ("adjusted_p", Decimal("0.25")),
            ("mean_net_aud", Decimal("3.5")), ("eligible", 1),
        ):
            for location in ("selection", "holdout"):
                with self.subTest(key=key, location=location):
                    with self.assertRaises((TypeError, ValueError)):
                        if location == "holdout":
                            row = replace(trials.holdout.assessment, **{key: malformed})
                            replace(trials, holdout=replace(trials.holdout, assessment=row))
                        else:
                            row = trials.selection.assessments[0]
                            original_value = getattr(row, key)
                            if key == "mean_net_aud":
                                malformed = Decimal(original_value.numerator) / Decimal(original_value.denominator)
                            row = replace(row, **{key: malformed})
                            replace(trials, selection=replace(trials.selection, assessments=(row,)))

    def test_wrong_type_split_seed_cannot_reproduce_equal_complete_plan(self):
        values, _ = material()
        plan = values["trials"].plan
        with self.assertRaises((TypeError, ValueError)):
            replace(plan, split=replace(plan.split, seed=Decimal(plan.split.seed)))

    def test_result_shape_and_bounds_remain_enforced(self):
        values, _ = material()
        trials = values["trials"]
        assessment = trials.holdout.assessment
        for changes in (
            {"status": "complete"}, {"wins": 3}, {"nonzero_pairs": 257},
            {"raw_p": Fraction(-1, 4)}, {"adjusted_p": Fraction(1, 8)},
            {"mean_advantage_aud": None}, {"status": TrialStatus.FAILED},
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(assessment, **changes)
        for changes in (
            {"assessments": list(trials.selection.assessments)},
            {"assessments": ()}, {"winner_id": "unrelated"},
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(trials, selection=replace(trials.selection, **changes))

    def test_valid_equal_independent_reproduction_and_real_negative_are_unchanged(self):
        valid, _ = material()
        self.assertTrue(assess(valid, reproduced_trials=replace(valid["trials"])).research_ready)
        negative, _ = material(("-2", "-1"))
        self.assertFalse(assess(negative).research_ready)


if __name__ == "__main__":
    unittest.main()
