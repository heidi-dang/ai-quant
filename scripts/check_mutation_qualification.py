#!/usr/bin/env python3
"""Exact-commit mutation checks of pure synthetic arithmetic/causality only."""
import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Mutation:
    name: str
    module: str
    before: bytes
    after: bytes
    regression: str
    assertion: str
    message: str


MATRIX = (
    Mutation("baseline-fee-sign", "research_baseline.py",
        b"initial - _units(entry.notional_aud) + _units(exit_fill.notional_aud) - fees",
        b"initial - _units(entry.notional_aud) + _units(exit_fill.notional_aud) + fees",
        "tests.test_research_baseline.ResearchBaselineTests.test_exact_after_cost_benchmark_and_no_trade",
        'self.assertEqual(result.long_terminal_cash_aud, Decimal("1033.402"))', "1033.402"),
    Mutation("depth-fee-round-down", "research_depth_cost.py",
        b"fee = _ceil(gross * fee_bps, _BPS)", b"fee = gross * fee_bps // _BPS",
        "tests.test_research_depth_cost.ResearchDepthCostTests.test_eight_place_conservative_rounding_and_cash_search",
        'self.assertEqual(full.fees_aud, Decimal("0.00003334"))', "0.00003334"),
    Mutation("depth-reject-exact-cash", "research_depth_cost.py",
        b"if sum(_cost(price, middle * lot, fee_bps)) <= cash:",
        b"if sum(_cost(price, middle * lot, fee_bps)) < cash:",
        "tests.test_research_depth_cost.ResearchDepthCostTests.test_exact_cash_budget_and_lot_rounding",
        "self.assertEqual(boundary.status, DepthStatus.FULL)", "FULL"),
    Mutation("indicator-use-before-observation", "research_indicators.py",
        b"if decision < verified.as_of:", b"if decision < verified.end:",
        "tests.test_research_indicators.IndicatorTests.test_no_future_or_current_bar_prices_in_features",
        "with self.assertRaises(IndicatorError):", "IndicatorError not raised"),
    Mutation("indicator-wrong-range-denominator", "research_indicators.py",
        b"mean_range = sum(ranges) / slow", b"mean_range = sum(ranges) / fast",
        "tests.test_research_indicators.IndicatorTests.test_independent_numeric_oracle",
        'self.assertEqual(values.mean_true_range, Decimal("3"))', "Decimal('3')"),
    Mutation("metrics-tie-as-win", "research_metrics.py",
        b"self.net_pnl_aud > 0", b"self.net_pnl_aud >= 0",
        "tests.test_research_metrics.ResearchMetricsTests.test_exact_zero_net_is_not_a_win",
        'self.assertFalse(tied.won)', "True is not false"),
)

# Only these synthetic test modules and their pure fixture helper are copied.
TEST_FILES = {"tests/__init__.py", "tests/test_research_baseline.py",
              "tests/test_research_depth_cost.py", "tests/test_research_indicators.py",
              "tests/test_research_metrics.py", "tests/test_paper_orderbook.py"}
ALLOWED_MUTATIONS = {"research_baseline.py", "research_depth_cost.py",
                     "research_indicators.py", "research_metrics.py"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def mutate(source, before, after):
    if not before or before == after or source.count(before) != 1:
        raise ValueError("Mutation must replace one exact reviewed source occurrence")
    altered = source.replace(before, after, 1)
    compile(altered, "<synthetic-mutant>", "exec")
    return altered


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def committed_files(revision):
    if revision != "HEAD" and re.fullmatch(r"[0-9a-f]{40}", revision) is None:
        raise ValueError("Select HEAD or an exact full commit")
    commit = git("rev-parse", "--verify", revision + "^{commit}").decode().strip()
    data = {}
    raw = git("ls-tree", "-r", "-z", commit, "--", "src/ai_quant", *sorted(TEST_FILES))
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        fields, path = entry.split(b"\t", 1)
        mode, kind, oid = fields.decode().split()
        path = path.decode()
        if not (re.fullmatch(r"src/ai_quant/[a-z_][a-z_0-9]*\.py", path) or path in TEST_FILES):
            raise ValueError("Unreviewed path in mutation copy")
        if kind != "blob" or mode not in ("100644", "100755"):
            raise ValueError("Mutation copy accepts regular committed Python source only")
        blob = git("cat-file", "blob", oid)
        if hashlib.sha1(f"blob {len(blob)}\0".encode()+blob).hexdigest() != oid:
            raise ValueError("Committed blob identity mismatch")
        data[path] = blob
    if not TEST_FILES <= set(data) or not {f"src/ai_quant/{name}" for name in ALLOWED_MUTATIONS} <= set(data):
        raise ValueError("Incomplete exact candidate copy")
    return commit, data


RUNNER = r"""
import hashlib, json, pathlib, sys, traceback, unittest
root = pathlib.Path(sys.argv[1]).resolve()
target, module = sys.argv[2:4]
sys.path[:0] = [str(root/"src"), str(root)]
sys.dont_write_bytecode = True
class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.evidence = {}
    def addFailure(self, test, err):
        super().addFailure(test, err)
        testcase = root / (target.split(".")[0] + "/" + target.split(".")[1] + ".py")
        frames = [frame.line for frame in traceback.extract_tb(err[2])
                  if pathlib.Path(frame.filename).resolve() == testcase and frame.line]
        self.evidence = {"failure_type": err[0].__name__, "failure_message": str(err[1]),
                         "assertions": frames}
suite = unittest.defaultTestLoader.loadTestsFromName(target)
result = Result()
suite.run(result)
loaded = sys.modules.get("ai_quant."+module.removesuffix(".py"))
expected = root/"src"/"ai_quant"/module
loaded_hash = None
if loaded is not None and pathlib.Path(loaded.__file__).resolve() == expected:
    loaded_hash = hashlib.sha256(expected.read_bytes()).hexdigest()
print(json.dumps({"run":result.testsRun,"failures":len(result.failures),
                  "errors":len(result.errors),"skips":len(result.skipped),
                  "expected_failures":len(result.expectedFailures),
                  "unexpected_successes":len(result.unexpectedSuccesses),
                  "loaded_sha256":loaded_hash, **result.evidence}))
"""


def run_regression(root, item, source_sha):
    env = {"PATH": os.defpath, "HOME": str(root), "LC_ALL": "C"}
    try:
        result = subprocess.run([sys.executable, "-I", "-c", RUNNER, str(root),
                                 item.regression, item.module],
                                cwd=root, env=env, text=True, capture_output=True, timeout=20)
        if result.returncode != 0:
            return {"runner_failure": True, "exit_code": result.returncode}
        receipt = json.loads(result.stdout)
        if receipt.get("loaded_sha256") != source_sha:
            return {"runner_failure": True, "reason": "wrong or absent target import"}
        return receipt
    except (subprocess.TimeoutExpired, json.JSONDecodeError):
        return {"runner_failure": True}


def clean_pass(result):
    return (result.get("run") == 1 and result.get("failures") == 0
            and result.get("errors") == 0 and result.get("skips") == 0
            and not result.get("expected_failures") and not result.get("unexpected_successes")
            and not result.get("runner_failure"))


def qualifies_failure(item, result):
    return (result.get("run") == 1 and result.get("failures") == 1
            and result.get("errors") == 0 and result.get("skips") == 0
            and not result.get("expected_failures") and not result.get("unexpected_successes")
            and not result.get("runner_failure")
            and result.get("failure_type") == "AssertionError"
            and item.assertion in result.get("assertions", [])
            and item.message in result.get("failure_message", ""))


def qualify(item, files):
    if item.module not in ALLOWED_MUTATIONS:
        raise ValueError("Only reviewed pure synthetic modules may be mutated")
    path = f"src/ai_quant/{item.module}"
    original = files[path]
    altered = mutate(original, item.before, item.after)
    with tempfile.TemporaryDirectory(prefix="ai-quant-mutation.") as directory:
        root = Path(directory)
        for name, blob in files.items():
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob)
            if digest(dest.read_bytes()) != digest(blob):
                raise RuntimeError("Private copy hash mismatch")
        baseline = run_regression(root, item, digest(original))
        if not clean_pass(baseline):
            return {"name": item.name, "status": "INVALID_BASELINE", "baseline": baseline}
        (root / path).write_bytes(altered)
        mutant = run_regression(root, item, digest(altered))
        if qualifies_failure(item, mutant):
            status = "KILLED_ASSERTION"
        elif clean_pass(mutant):
            status = "SURVIVED"
        else:
            status = "INVALID_FAILURE"
        return {"name": item.name, "status": status, "module": item.module,
                "regression": item.regression, "expected_assertion": item.assertion,
                "source_before_sha256": digest(original), "source_after_sha256": digest(altered),
                "source_line": original[:original.index(item.before)].count(b"\n")+1,
                "baseline": baseline, "mutant": mutant}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD")
    args = parser.parse_args()
    os.umask(0o077)
    start = time.perf_counter_ns()
    commit, files = committed_files(args.revision)
    target_paths = [ROOT / f"src/ai_quant/{item.module}" for item in MATRIX]
    original = {path: digest(path.read_bytes()) for path in target_paths}
    status_before = git("status", "--porcelain", "-z")
    results = [qualify(item, files) for item in MATRIX]
    unchanged = (all(digest(path.read_bytes()) == sha for path, sha in original.items())
                 and git("status", "--porcelain", "-z") == status_before)
    receipt = {"schema": "synthetic-mutation-qualification-v1", "commit": commit,
               "copied_files": {path: digest(blob) for path, blob in sorted(files.items())},
               "results": results, "original_unchanged": unchanged,
               "elapsed_ns": time.perf_counter_ns()-start, "g20_qualified": False}
    print(json.dumps(receipt, indent=2))
    return 0 if unchanged and all(row["status"] == "KILLED_ASSERTION" for row in results) else 1


if __name__ == "__main__":
    sys.exit(main())
