from dataclasses import replace
import unittest

from scripts.check_host_benchmark import summarize, run_case, CASES


class HostBenchmarkTests(unittest.TestCase):
    def test_nearest_rank_quantiles_and_nonempty_samples(self):
        result = summarize([100, 200, 300, 400, 500])
        self.assertEqual((result["p50_ns"], result["p95_ns"], result["p99_ns"]), (300, 500, 500))
        self.assertEqual(result["samples_ns"], [100, 200, 300, 400, 500])
        for bad in ([], [0], [-1], [True]):
            with self.assertRaises(ValueError):
                summarize(bad)

    def test_each_actual_case_checks_expected_results(self):
        for case in CASES:
            with self.subTest(case=case.name):
                result = run_case(case, 1, 2)
                self.assertEqual(len(result["cold"]["samples_ns"]), 1)
                self.assertEqual(len(result["warm"]["samples_ns"]), 2)
                self.assertTrue(result["oracle_verified"])

    def test_false_oracle_and_invalid_sample_count_fail_closed(self):
        with self.assertRaisesRegex(RuntimeError, "Independent oracle mismatch"):
            run_case(replace(CASES[0], expected=("wrong",)), 1, 1)
        for count in (0, 101, True):
            with self.assertRaises(ValueError):
                run_case(CASES[0], count, 1)
