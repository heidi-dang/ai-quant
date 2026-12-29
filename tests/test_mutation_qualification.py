import unittest

from scripts.check_mutation_qualification import (ALLOWED_MUTATIONS, MATRIX, TEST_FILES,
                                                   mutate, qualifies_failure, Mutation)


class MutationQualificationTests(unittest.TestCase):
    def test_exact_single_replacement_only(self):
        self.assertEqual(mutate(b"a + b", b"+", b"-"), b"a - b")
        for source in (b"ab", b"a + b + c"):
            with self.assertRaises(ValueError):
                mutate(source, b"+", b"-")

    def test_only_specific_assertion_failure_can_kill_mutant(self):
        item = Mutation("demo", "research_demo.py", b"a", b"b",
                        "tests.test_demo.Class.test_value", "self.assertEqual(value, 2)", "2")
        good = {"run": 1, "failures": 1, "errors": 0, "skips": 0,
                "failure_type": "AssertionError", "failure_message": "1 != 2",
                "assertions": ["self.assertEqual(value, 2)"]}
        self.assertTrue(qualifies_failure(item, good))
        for change in ({"errors": 1}, {"failures": 0}, {"skips": 1},
                       {"failure_type": "ImportError"}, {"failure_message": "unrelated"},
                       {"assertions": ["self.assertEqual(other, 2)"]}):
            self.assertFalse(qualifies_failure(item, dict(good, **change)))

    def test_curated_matrix_has_unique_synthetic_targets_and_matching_tests(self):
        self.assertEqual(len({case.name for case in MATRIX}), len(MATRIX))
        self.assertEqual(len(MATRIX), 14)
        self.assertEqual({case.module for case in MATRIX}, ALLOWED_MUTATIONS)
        for case in MATRIX:
            self.assertIn("/".join(case.regression.split(".")[:2]) + ".py", TEST_FILES)

    def test_revision_mutations_cover_expiry_and_exact_quantity(self):
        revisions = {case.name: case for case in MATRIX
                     if case.module == "research_adapter_contract.py"}
        self.assertEqual(set(revisions), {
            "instrument-revision-expiry-boundary",
            "instrument-revision-use-minimum-instead-of-request",
        })
        self.assertIn("tests/test_instrument_revision.py", TEST_FILES)
        self.assertIn("tests/test_research_adapter_contract.py", TEST_FILES)
        self.assertIn("test_revision_expires_at_exact_deadline",
                      revisions["instrument-revision-expiry-boundary"].regression)
        self.assertIn("test_f32_changed_lot_refuses_old_pin_and_never_rounds_quantity",
                      revisions["instrument-revision-use-minimum-instead-of-request"].regression)
