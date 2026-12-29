#!/usr/bin/env python3
"""Measure source-only line and branch coverage; nonzero until numeric gates pass."""
import argparse
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import secrets
import unittest

REPO = Path(__file__).resolve().parents[1]
CRITICAL = {"contracts.py", "domain.py", "event_wire.py", "recovery_wire.py",
            "risk.py", "market_admission.py", "professional_rules.py", "research_jobs.py", "research_job_store.py",
            "research_model_registry.py", "strategy_contract.py", "research_rate_budget.py",
            "research_indicators.py", "research_regimes.py", "research_depth_cost.py",
            "research_trial_control.py", "research_uncertainty.py", "research_worker_fixture.py",
            "research_adapter_contract.py", "research_surveillance.py", "research_knowledge.py",
            "research_resource_budget.py", "research_registry_store.py", "research_schedule.py",
            "research_release_contract.py", "research_dataset_store.py", "research_mcp_fixture.py", "research_drift.py",
            "research_counterfactual.py", "research_optimizer.py", "research_outcomes.py",
            "research_dossier.py", "research_independent_validation.py", "research_regime_adaptation.py",
            "research_discovery.py", "research_market_view.py", "research_learning_view.py",
            "research_acquisition_plan.py", "research_competition.py", "research_demo_isolation.py",
            "research_challenger_fixture.py", "research_simulator_parity.py", "research_dot_client.py",
            "research_instrument_stress.py", "research_okx_fixture.py", "research_model_lifecycle.py",
            "research_shadow_review.py", "research_static_view.py", "research_adaptive_pipeline.py",
            "research_soak_fixture.py", "research_demo_workspace.py",
            "research_local_view_server.py", "research_local_mcp_transport.py",
            "research_dataset_ingress.py", "research_wall_soak.py", "research_release_evidence.py"}


def critical(path):
    name = Path(path).name
    return name.startswith("paper_") or name in CRITICAL


def summarize(report, expected_files):
    files = report["files"]
    if set(files) != expected_files:
        raise ValueError("coverage report source inventory mismatch")

    def count(paths, total_key, covered_key):
        total = covered = 0
        for path in paths:
            item = files[path]["summary"]
            n, hit = item[total_key], item[covered_key]
            if type(n) is not int or type(hit) is not int or not 0 <= hit <= n:
                raise ValueError("invalid coverage counter")
            total += n
            covered += hit
        if total == 0:
            raise ValueError("empty coverage denominator")
        return {"covered": covered, "total": total, "percent": 100 * covered / total}

    lines = count(files, "num_statements", "covered_lines")
    branches = count((path for path in files if critical(path)), "num_branches",
                     "covered_branches")
    overall_branches = count(files, "num_branches", "covered_branches")
    return {"overall_lines": lines, "overall_branches": overall_branches,
            "critical_branches": branches,
            "thresholds_met": (lines["covered"] * 100 >= lines["total"] * 90
                               and branches["covered"] * 100 >= branches["total"] * 95)}


def private_root():
    # Migration guards intentionally accept an alphanumeric fixture suffix only.
    # tempfile's default random alphabet can include underscores, so allocate
    # exclusively using the same permitted path shape without changing guards.
    for _ in range(16):
        path = Path("/tmp") / ("ai-quant-driver." + secrets.token_hex(8))
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return path
    raise RuntimeError("unable to allocate a unique private coverage fixture")


@contextmanager
def driver_fixture(root, bindir, sharedir, *, env_key="AI_QUANT_DRIVER_TEST_ROOT"):
    """Start only a new private socket-only PG16 fixture, never an existing DB."""
    if not bindir:
        yield
        return
    if os.geteuid() == 0:
        raise ValueError("fixture needs a non-root user")
    bindir = Path(bindir).resolve(strict=True)
    import psycopg
    if psycopg.__version__ != "3.3.11" or psycopg.pq.__impl__ != "python":
        raise ValueError("fixture requires locked pure Python psycopg")
    env = {"PATH": os.defpath, "HOME": str(root / "home"), "LC_ALL": "C"}
    (root / "home").mkdir(mode=0o700)
    (root / "socket").mkdir(mode=0o700)

    def command(tool, *args, log):
        with (root / log).open("ab") as stream:
            subprocess.run([str(bindir / tool), *map(str, args)], env=env, check=True,
                           stdout=stream, stderr=subprocess.STDOUT, timeout=90)

    version = subprocess.check_output([str(bindir / "postgres"), "--version"],
                                      env=env, text=True, timeout=5)
    if not version.startswith("postgres (PostgreSQL) 16."):
        raise ValueError("PostgreSQL 16 required")
    data = root / "data"
    share = ["-L", str(Path(sharedir).resolve(strict=True))] if sharedir else []
    command("initdb", *share, "-D", data, "--username=paper_driver_fixture",
            "--auth-local=trust", "--auth-host=reject", "--no-locale", "--encoding=UTF8",
            log="initdb.log")
    try:
        command("pg_ctl", "-D", data, "-l", root / "server.log", "-o",
                f"-c listen_addresses='' -c unix_socket_directories={root / 'socket'}"
                " -c unix_socket_permissions=0700 -c port=5432 -c timezone=UTC",
                "-w", "start", log="start.log")
        os.environ[env_key] = str(root)
        yield
    finally:
        os.environ.pop(env_key, None)
        if (data / "postmaster.pid").exists():
            command("pg_ctl", "-D", data, "-m", "fast", "-w", "stop", log="stop.log")
        if (data / "postmaster.pid").exists():
            raise RuntimeError("private PostgreSQL did not stop")


def gate_exit(result, summary):
    # Skipped or expected-failure tests do not establish a complete test run.
    return 0 if (result.wasSuccessful() and result.testsRun > 0
                 and not result.skipped and not result.expectedFailures
                 and summary["thresholds_met"]) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bindir", help="optional trusted private PostgreSQL 16 binaries")
    parser.add_argument("--pg-sharedir", help="optional extracted PostgreSQL share directory")
    args = parser.parse_args()
    if args.pg_sharedir and not args.pg_bindir:
        parser.error("--pg-sharedir requires --pg-bindir")
    import coverage
    if coverage.__version__ != "7.10.7":
        raise ValueError("use pinned coverage==7.10.7")
    os.umask(0o077)
    os.chdir(REPO)
    sys.path.insert(0, str(REPO))
    sys.path.insert(0, str(REPO / "src"))
    # Do not inherit an existing fixture path or database connection parameters.
    for key in list(os.environ):
        if key.startswith(("AI_QUANT_", "PG", "COVERAGE_")):
            os.environ.pop(key)
    os.environ["PSYCOPG_IMPL"] = "python"
    os.environ["PYTHONPATH"] = str(REPO / "src")
    root = private_root()
    print(f"Private evidence directory: {root}", flush=True)
    cov = coverage.Coverage(branch=True, source=["ai_quant"], config_file=False, timid=True,
                            data_file=str(root / ".coverage"))
    with ExitStack() as stack:
        stack.enter_context(driver_fixture(root, args.pg_bindir, args.pg_sharedir))
        if args.pg_bindir:
            reconciled_root = private_root()
            print(f"Private reconciled driver evidence directory: {reconciled_root}", flush=True)
            stack.enter_context(driver_fixture(reconciled_root, args.pg_bindir, args.pg_sharedir,
                                               env_key="AI_QUANT_RECONCILED_DRIVER_ROOT"))
        cov.start()
        try:
            suite = unittest.defaultTestLoader.discover(str(REPO / "tests"),
                                                        top_level_dir=str(REPO))
            with (root / "tests.log").open("w") as log:
                result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
        finally:
            cov.stop()
            cov.save()
    cov.json_report(outfile=str(root / "coverage.json"), pretty_print=True)
    report = json.loads((root / "coverage.json").read_text())
    expected_files = {str(path.relative_to(REPO))
                      for path in (REPO / "src/ai_quant").rglob("*.py")}
    summary = summarize(report, expected_files)
    summary.update({"tests_run": result.testsRun, "failures": len(result.failures),
                    "errors": len(result.errors), "skips": len(result.skipped),
                    "test_success": result.wasSuccessful(),
                    "driver_fixture": bool(args.pg_bindir), "coverage": coverage.__version__})
    (root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    # Passing numeric thresholds alone is not full G20 qualification.
    return gate_exit(result, summary)


if __name__ == "__main__":
    sys.exit(main())
