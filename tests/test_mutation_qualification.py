import unittest

from scripts.check_mutation_qualification import mutate, qualifies_failure, Mutation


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
