#!/usr/bin/env python3
"""Measure resource limits on fixed, inert local children, not user workloads."""

import argparse
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import time


CASES = ("normal", "memory", "cpu", "wall")
MEMORY_LIMIT = 64 * 1024 * 1024
MONITOR_EXPECTED = 499500


def fixture_child(case):
    """Only these fixed test workloads exist; no arbitrary commands or input."""
    os.nice(5)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    resource.setrlimit(resource.RLIMIT_CPU, (1, 2))
    signal.signal(signal.SIGXCPU, signal.SIG_DFL)
    print("limits-active", flush=True)
    if case == "normal":
        print(f"normal:{sum(range(1000))}")
    elif case == "memory":
        try:
            bytearray(2 * MEMORY_LIMIT)
        except MemoryError:
            print("memory-limit")
        else:
            return 1
    elif case == "cpu":
        # Hard bounded even if the CPU fixture does not behave as expected.
        for _ in range(1_000_000_000):
            pass
        return 1
    elif case == "wall":
        time.sleep(3)
        return 1
    return 0


def measure(case):
    deadline_seconds = 0.35 if case == "wall" else 6
    start = time.monotonic()
    monitor_checks = monitor_failures = 0
    maximum_monitor_seconds = 0.0
    timed_out = False
    # Fixed entry point, no inherited credentials or arbitrary executable input.
    command = [sys.executable, "-I", str(Path(__file__).resolve()),
               "--fixture-child", case]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env={"PATH": os.defpath, "LC_ALL": "C"}) as child:
        try:
            while True:
                before = time.monotonic()
                observed = sum(range(1000))
                maximum_monitor_seconds = max(maximum_monitor_seconds,
                                              time.monotonic() - before)
                monitor_checks += 1
                monitor_failures += observed != MONITOR_EXPECTED
                if child.poll() is not None:
                    break
                remaining = deadline_seconds - (time.monotonic() - start)
                if remaining <= 0:
                    timed_out = True
                    child.terminate()
                    try:
                        child.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                    break
                time.sleep(min(0.02, remaining))
        finally:
            if child.poll() is None:
                child.kill()
            stdout, stderr = child.communicate(timeout=1)
        returncode = child.returncode
    elapsed = time.monotonic() - start
    prefix = b"limits-active\n"
    child_started = stdout.startswith(prefix)
    stdout = stdout[len(prefix):] if child_started else stdout
    outcomes = {
        "normal": (not timed_out and returncode == 0
                   and stdout == b"normal:499500\n", "completed"),
        "memory": (not timed_out and returncode == 0
                   and stdout == b"memory-limit\n", "memory-limit"),
        "cpu": (not timed_out and returncode == -signal.SIGXCPU
                and not stdout, "cpu-limit"),
        "wall": (timed_out and returncode in (-signal.SIGTERM, -signal.SIGKILL)
                 and not stdout, "wall-timeout"),
    }
    expected, outcome = outcomes[case]
    passed = bool(expected and child_started and not stderr and monitor_checks
                  and monitor_failures == 0 and elapsed < 8)
    return {
        "case": case,
        "outcome": outcome if passed else "unexpected",
        "passed": passed,
        "returncode": returncode,
        "child_started": child_started,
        "reaped": returncode is not None,
        "elapsed_seconds": round(elapsed, 6),
        "monitor_checks": monitor_checks,
        "monitor_failures": monitor_failures,
        "maximum_monitor_seconds": round(maximum_monitor_seconds, 6),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-child", choices=CASES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Linux resource limits required")
    if args.fixture_child is not None:
        return fixture_child(args.fixture_child)
    cases = [measure(case) for case in CASES]
    passed = all(case["passed"] for case in cases)
    print(json.dumps({
        "scope": "local-synthetic-child-only",
        "production_qualified": False,
        "passed": passed,
        "limits": {"address_space_bytes": MEMORY_LIMIT,
                   "cpu_soft_seconds": 1, "cpu_hard_seconds": 2,
                   "wall_probe_seconds": 0.35},
        "cases": cases,
    }, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
