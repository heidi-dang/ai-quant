#!/usr/bin/env python3
"""Bounded local synthetic microbenchmarks; no external ingress or MCP."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import platform
import resource
import sqlite3
import subprocess
import sys
import tempfile
import time
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ai_quant.contracts import SpotInstrument
from ai_quant.domain import Environment, Scope
from ai_quant.market_data import ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades
from ai_quant.paper_bars import aggregate_bars
from ai_quant.paper_orderbook import (
    BookDelta, BookLevel, BookPolicy, BookRecovery, BookSide, BookSnapshot, LevelChange,
)
from ai_quant.research_depth_cost import DepthCostPlan, estimate_buy_depth
from ai_quant.research_indicators import IndicatorConfig, compute_indicators
from ai_quant.research_job_store import ResearchJobStore
from ai_quant.research_jobs import JobEvent, JobEventKind, JobKind, ResearchRequest
from ai_quant.research_rate_budget import (
    BudgetLimit, BudgetPolicy, BudgetPurpose, FixtureScope, ResearchRateBudget,
)

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
MAX_SAMPLES = 100


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


@contextmanager
def indicator_factory():
    stream = SyntheticStream("benchmark", "synthetic-local", "TEST/AUD")
    interval = timedelta(seconds=10)
    rows = []

    def trade(when, price):
        rows.append(SyntheticTrade(stream, len(rows) + 1, when, when + timedelta(seconds=1),
                                   D(price), D(1)))

    trade(T0 - timedelta(seconds=1), 10)
    for i in range(32):
        close = 10 + i * 2
        left = T0 + i * interval
        trade(left, close - 1)
        trade(left + timedelta(seconds=2), close + 1)
        trade(left + timedelta(seconds=8), close)
    end = T0 + 32 * interval
    trade(end, 999)  # Witness closes the last bar; must not become a feature.
    replay = replay_trades(stream, tuple(rows), first_sequence=1, last_sequence=len(rows),
                           as_of=end + timedelta(seconds=2),
                           policy=ReplayPolicy(timedelta(seconds=2), interval))
    bars = aggregate_bars(replay, start=T0, end=end, interval=interval)
    config = IndicatorConfig(2, 3, 32, timedelta(seconds=5))

    def operation(_):
        receipt = compute_indicators(bars, replay, config, decision_at=bars.as_of)
        values = receipt.values
        if values is None:
            raise RuntimeError("Indicator abstained on valid fixture")
        return (receipt.status.value, receipt.used_bars, values.latest_close, values.fast_sma,
                values.slow_sma, values.slow_ema, values.mean_true_range,
                values.mean_base_volume, values.relative_true_range, values.relative_sma_spread)

    yield operation


@contextmanager
def depth_factory():
    instr = SpotInstrument("synthetic-benchmark", "TEST", "AUD", 2, 3,
                           D(".01"), D(".001"), D(".01"), D("100"), D("1"))
    engine = BookRecovery(instr, BookPolicy(16, 8, 3, timedelta(seconds=2),
                                           timedelta(seconds=5)), epoch=1, started_at=T0)
    asks = tuple(BookLevel(D(1001+i)/100, D(1)) for i in range(16))
    engine.apply(BookSnapshot(instr, 1, 100, T0, T0+timedelta(seconds=1),
                              (BookLevel(D(10), D(1)),), asks),
                 as_of=T0+timedelta(seconds=1))
    cutoff = T0+timedelta(seconds=2)
    view = engine.apply(BookDelta(instr, 1, 101, T0+timedelta(seconds=1), cutoff,
                                  (LevelChange(BookSide.BID, D(10), D(2)),)), as_of=cutoff)
    plan = DepthCostPlan(instr, D(8), D(100), 100, 100, timedelta(seconds=5))

    def operation(_):
        receipt = estimate_buy_depth(engine, view, plan, cutoff=cutoff)
        return (receipt.status.value, receipt.filled_base, receipt.unfilled_base,
                receipt.gross_notional_aud, receipt.fees_aud, receipt.total_cost_aud,
                receipt.cash_remaining_aud, len(receipt.slices), receipt.research_only)

    yield operation


@contextmanager
def rate_factory():
    first = FixtureScope("fixture-bench", "fixture-account-a", "fixture-ip-a")
    second = FixtureScope("fixture-bench", "fixture-account-b", "fixture-ip-a")
    limit = BudgetLimit(64, 16)
    policy = BudgetPolicy((first, second), 1000, 2000, limit, limit, limit)

    def operation(_):
        budget = ResearchRateBudget(policy)  # Fresh accounting state per sample.
        public = tuple(budget.reserve(first if i % 2 else second,
                                      BudgetPurpose.PUBLIC_RESEARCH, 1, 0).reason.value
                       for i in range(56))
        critical = tuple(budget.reserve(first, BudgetPurpose.RECONCILIATION, 1, 0).reason.value
                         for _ in range(20))
        throttle = budget.record_throttle(second, 1, 1000)
        denied = budget.reserve(first, BudgetPurpose.HEALTH, 1, 1000)
        resumed = budget.reserve(first, BudgetPurpose.HEALTH, 1, 1001)
        return public, critical, throttle.retry_at_ms, denied.reason.value, resumed.allowed

    yield operation


@contextmanager
def journal_factory():
    # No user database. Store's own path/permission checks remain active.
    with tempfile.TemporaryDirectory(prefix="ai-quant-benchmark.") as root:
        with ResearchJobStore.create(Path(root).resolve()) as store:
            def operation(i):
                request = ResearchRequest(str(UUID(int=1000+i*3)), "fixture-owner",
                    Scope("bench", Environment.HISTORICAL), JobKind.BASELINE,
                    "a"*64, "b"*64, f"benchmark-{i}", T0, T0+timedelta(seconds=60), 30, 1)
                claim = JobEvent(str(UUID(int=1001+i*3)), request.job_id, request.request_digest,
                    1, T0+timedelta(seconds=1), JobEventKind.CLAIM, "fixture-worker", 1)
                complete = JobEvent(str(UUID(int=1002+i*3)), request.job_id, request.request_digest,
                    2, T0+timedelta(seconds=2), JobEventKind.COMPLETE, "fixture-worker", 1, "c"*64)
                submitted = store.submit(request, now=T0)
                claimed = store.append(claim, now=claim.observed_at)
                completed = store.append(complete, now=complete.observed_at)
                read = store.read(request.job_id, now=complete.observed_at)
                return (submitted.created, submitted.state.status.value,
                        claimed.created, claimed.state.status.value,
                        completed.created, completed.state.status.value,
                        read.status.value, read.fence_epoch, len(read.journal),
                        read.publication.artifact_digest, read.state_digest == completed.state.state_digest)
            yield operation


@dataclass(frozen=True)
class Case:
    name: str
    factory: object
    expected: tuple
    workload: str


CASES = (
    Case("causal_indicator", indicator_factory,
         ("complete-synthetic-indicators", 32, D(72), D(71), D(70), D(70), D(3),
          D(3), D("0.041666666667"), D("0.014285714286")),
         "32 closed bars, 98 synthetic trades, fast 2 slow 3, witness excluded"),
    Case("book_depth", depth_factory,
         ("full-hypothetical-depth", D(8), D(0), D("80.36"), D(".8036"), D("81.1636"),
          D("18.8364"), 8, True),
         "16 asks + one bid, snapshot and delta, eight hypothetical units, 100 bps fee"),
    Case("shared_rate_window", rate_factory,
         (("granted",)*48+("reserved",)*8, ("granted",)*16+("capacity",)*4,
          1001, "cooldown", True),
         "56 public + 20 reconcile charges, 429 feedback, blocked and resumed health"),
    Case("sqlite_research_journal", journal_factory,
         (True, "queued", True, "running", True, "succeeded", "succeeded", 1, 2, "c"*64, True),
         "distinct synthetic job submit, claim, complete, read and logical artifact receipt"),
)


def summarize(samples):
    if not samples or any(type(sample) is not int or sample <= 0 for sample in samples):
        raise ValueError("Nonempty positive integer monotonic timings required")
    ordered = sorted(samples)
    def rank(p):
        return ordered[(len(ordered)*p+99)//100-1]
    return {"samples_ns": samples, "count": len(samples), "min_ns": ordered[0],
            "p50_ns": rank(50), "p95_ns": rank(95), "p99_ns": rank(99),
            "max_ns": ordered[-1]}


def run_case(case, cold_samples, warm_samples):
    for count in (cold_samples, warm_samples):
        if type(count) is not int or not 1 <= count <= MAX_SAMPLES:
            raise ValueError("Bounded positive sample count required")

    def verify(result):
        require(result == case.expected, f"Independent oracle mismatch: {case.name} {result!r}")

    # Before/after untimed verification and per-sample correctness checks.
    with case.factory() as operation:
        verify(operation(0))
    cold = []
    for _ in range(cold_samples):
        start = time.perf_counter_ns()
        with case.factory() as operation:
            result = operation(0)
        cold.append(time.perf_counter_ns()-start)
        verify(result)
    warm = []
    with case.factory() as operation:
        verify(operation(0))  # One untimed warmup.
        for i in range(1, warm_samples+1):
            start = time.perf_counter_ns()
            result = operation(i)
            warm.append(time.perf_counter_ns()-start)
            verify(result)
    with case.factory() as operation:
        verify(operation(0))
    return {"name": case.name, "workload": case.workload, "oracle_verified": True,
            "oracle": repr(case.expected), "cold": summarize(cold), "warm": summarize(warm)}


def host():
    memory = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith(("MemTotal:", "MemAvailable:", "SwapTotal:", "SwapFree:")):
            key, value = line.split(":", 1)
            memory[key+"_kib"] = int(value.split()[0])
    model = next((line.split(":",1)[1].strip() for line in
                  Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name")), "unknown")
    return {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
            "machine": platform.machine(), "kernel": platform.release(), "cpu_model": model,
            "logical_cpus": os.cpu_count(), "memory": memory, "load_1_5_15": os.getloadavg(),
            "process_max_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cold", type=int, default=20)
    parser.add_argument("--warm", type=int, default=100)
    args = parser.parse_args()
    os.umask(0o077)
    before = host()
    start = time.perf_counter_ns()
    results = [run_case(case, args.cold, args.warm) for case in CASES]
    receipt = {"schema": "local-synthetic-benchmark-v1",
               "commit": subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip(),
               "clock": "perf_counter_ns; nearest-rank quantiles; no wall-clock or external latency",
               "cold": "new in-process fixture construction + operation + teardown per sample; OS cache not flushed",
               "warm": "one untimed warmup; reuse fixture, operation only; rate accounting recreated each sample",
               "host_before": before, "host_after": host(), "elapsed_ns": time.perf_counter_ns()-start,
               "results": results, "g21_qualified": False}
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
