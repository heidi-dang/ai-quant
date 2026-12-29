"""Actual bounded Linux child resource qualification, with fixed synthetic work."""

import json
from pathlib import Path
import signal
import subprocess
import sys
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_resource_containment.py"


@unittest.skipUnless(sys.platform == "linux", "Linux resource limits required")
class ResourceContainmentTests(unittest.TestCase):
    def test_fixed_workloads_are_contained_and_parent_monitor_remains_correct(self):
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT)], capture_output=True,
            text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["scope"], "local-synthetic-child-only")
        self.assertTrue(receipt["passed"])
        self.assertFalse(receipt["production_qualified"])
        cases = {row["case"]: row for row in receipt["cases"]}
        self.assertEqual(set(cases), {"normal", "memory", "cpu", "wall"})
        self.assertEqual(cases["normal"]["outcome"], "completed")
        self.assertEqual(cases["memory"]["outcome"], "memory-limit")
        self.assertEqual(cases["cpu"]["returncode"], -signal.SIGXCPU)
        self.assertEqual(cases["wall"]["outcome"], "wall-timeout")
        for case in cases.values():
            self.assertTrue(case["child_started"])
            self.assertTrue(case["reaped"])
            self.assertGreater(case["monitor_checks"], 0)
            self.assertEqual(case["monitor_failures"], 0)
            self.assertLess(case["elapsed_seconds"], 8)

    def test_unknown_workload_is_rejected_without_execution(self):
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "--fixture-child", "unknown"],
            capture_output=True, text=True, timeout=3,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
