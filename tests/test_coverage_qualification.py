"""Coverage gate calculations must never confuse combined coverage with branches."""
from pathlib import Path
import importlib.util
import unittest

spec = importlib.util.spec_from_file_location(
    "check_coverage", Path(__file__).resolve().parents[1] / "scripts/check_coverage.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CoverageQualificationTests(unittest.TestCase):
    def row(self, lines=100, hit_lines=90, branches=100, hit_branches=95):
        return {"summary": {"num_statements": lines, "covered_lines": hit_lines,
                            "num_branches": branches, "covered_branches": hit_branches}}

    def test_counts_are_exact_and_branches_separate(self):
        report = {"files": {"src/ai_quant/risk.py": self.row(hit_branches=94),
                            "src/ai_quant/research_metrics.py": self.row(hit_lines=100)}}
        result = module.summarize(report, set(report["files"]))
        self.assertEqual(result["overall_lines"]["percent"], 95)
        self.assertEqual(result["critical_branches"]["percent"], 94)
        self.assertFalse(result["thresholds_met"])

    def test_missing_file_and_empty_denominator_fail_closed(self):
        report = {"files": {"src/ai_quant/risk.py": self.row()}}
        with self.assertRaises(ValueError):
            module.summarize(report, set(report["files"]) | {"src/ai_quant/domain.py"})
        report["files"]["src/ai_quant/risk.py"] = self.row(branches=0, hit_branches=0)
        with self.assertRaises(ValueError):
            module.summarize(report, set(report["files"]))

    def test_exact_threshold_and_rounding(self):
        path = "src/ai_quant/risk.py"
        report = {"files": {path: self.row()}}
        self.assertTrue(module.summarize(report, {path})["thresholds_met"])
        report["files"][path] = self.row(branches=10000, hit_branches=9499)
        self.assertFalse(module.summarize(report, {path})["thresholds_met"])

    def test_bad_counter_rejected(self):
        path = "src/ai_quant/risk.py"
        with self.assertRaises(ValueError):
            module.summarize({"files": {path: self.row(hit_branches=101)}}, {path})

    def test_gate_rejects_skips_failed_or_empty_execution(self):
        result = unittest.TestResult()
        summary = {"thresholds_met": True}
        self.assertEqual(module.gate_exit(result, summary), 1)
        result.testsRun = 1
        self.assertEqual(module.gate_exit(result, summary), 0)
        self.assertEqual(module.gate_exit(result, {"thresholds_met": False}), 1)
        result.skipped.append(("fixture", "missing"))
        self.assertEqual(module.gate_exit(result, summary), 1)
        result.skipped.clear()
        result.expectedFailures.append(("known broken", "trace"))
        self.assertEqual(module.gate_exit(result, summary), 1)
        result.expectedFailures.clear()
        result.failures.append(("failed", "trace"))
        self.assertEqual(module.gate_exit(result, summary), 1)

    def test_new_risk_and_fencing_modules_are_critical(self):
        for name in ("professional_rules.py", "research_jobs.py", "paper_orderbook.py",
                     "research_job_store.py", "research_model_registry.py",
                     "strategy_contract.py", "research_rate_budget.py", "paper_reconciled_admission.py",
                     "research_indicators.py", "research_regimes.py", "research_depth_cost.py"):
            with self.subTest(name=name):
                self.assertTrue(module.critical("src/ai_quant/" + name))
        self.assertFalse(module.critical("src/ai_quant/research_metrics.py"))

    def test_private_fixture_directory_matches_migration_guard(self):
        root = module.private_root()
        self.addCleanup(root.rmdir)
        self.assertRegex(str(root / "socket"), r"^/tmp/ai-quant-driver\.[A-Za-z0-9]+/socket$")
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        second = module.private_root()
        self.addCleanup(second.rmdir)
        self.assertNotEqual(root, second)
