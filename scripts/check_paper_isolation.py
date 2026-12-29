"""Bounded, offline qualification fixtures; not a deployed research sandbox."""

import argparse
import ast
import ctypes
import ctypes.util
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import errno
import importlib
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
RESEARCH = (
    "__init__", "domain", "contracts", "source_policy", "dataset_manifest",
    "market_data", "market_admission", "kraken_public", "paper_bars", "research_baseline",
    "research_validation", "research_metrics", "source_lineage", "binance_archive",
    "tool_policy", "paper_orderbook", "research_jobs",
    "research_indicators", "research_regimes", "research_model_registry", "research_rate_budget",
    "strategy_contract", "research_depth_cost", "research_trial_control", "research_uncertainty",
    "paper_eligibility", "paper_degradation", "research_adapter_contract", "research_surveillance",
    "research_knowledge", "research_resource_budget", "research_schedule", "research_release_contract",
    "research_mcp_fixture", "research_drift", "research_counterfactual", "research_optimizer",
    "research_outcomes", "research_dossier", "research_independent_validation",
    "research_regime_adaptation", "research_discovery", "research_market_view", "research_learning_view",
    "research_acquisition_plan", "research_competition", "research_demo_isolation",
    "research_challenger_fixture", "research_dot_client", "research_instrument_stress", "research_okx_fixture",
    "research_model_lifecycle", "research_adaptive_pipeline",
)
AUTHORITY = (
    "risk", "paper_candidate", "paper_lifecycle", "paper_postgres", "paper_workflow",
    "paper_durable", "paper_authorized", "paper_mandate", "paper_positions",
    "paper_risk_snapshot", "paper_reconciliation", "paper_exposure", "paper_disposal",
    "paper_valuation", "paper_recovery", "recovery_wire", "paper_recovery_store",
    "paper_event_replay", "event_wire", "professional_rules", "paper_reconciled_admission",
    "research_job_store", "research_worker_fixture", "paper_breakers", "paper_review_record",
    "paper_opportunity_report", "paper_portfolio_report", "research_registry_store", "paper_stress",
    "paper_protection", "paper_cashflow_journal", "research_dataset_store", "paper_risk_sizing", "paper_admin_view", "paper_signal_review", "research_simulator_parity", "research_shadow_review", "research_static_view", "research_soak_fixture", "research_demo_workspace",
    "research_local_view_server", "research_local_mcp_transport", "research_dataset_ingress",
    "research_wall_soak", "research_release_evidence",
)
STANDARD = {
    "bisect", "collections", "dataclasses", "datetime", "decimal", "enum", "fractions", "hashlib", "hmac", "json",
    "io", "math", "os", "pathlib", "re", "stat", "threading", "typing", "uuid", "zipfile", "zlib",
}


def dependency_check(source):
    for name in RESEARCH:
        tree = ast.parse((source / f"{name}.py").read_text())
        for node in ast.walk(tree):
            modules = ([a.name for a in node.names] if isinstance(node, ast.Import)
                       else [node.module] if isinstance(node, ast.ImportFrom) else [])
            if isinstance(node, ast.ImportFrom) and node.module == "ai_quant" and any(
                    item.name not in {"LIVE_TRADING_ENABLED", "RELEASE_QUALIFIED"} for item in node.names):
                raise RuntimeError(f"Unapproved root-package fixture import: {name}")
            for module in modules:
                if module is None or (
                    module.split(".")[0] not in STANDARD
                    and module not in ({"ai_quant"} | {f"ai_quant.{item}" for item in RESEARCH})
                ):
                    raise RuntimeError(f"Unapproved fixture dependency: {name}: {module}")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def kernel_filter():
    """Apply Linux libseccomp to this disposable child only, never the host."""
    name = ctypes.util.find_library("seccomp")
    require(sys.platform == "linux" and name, "libseccomp host prerequisite missing")
    lib = ctypes.CDLL(name, use_errno=True)
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_syscall_resolve_name.restype = ctypes.c_int
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int,
                                    ctypes.c_uint]
    lib.seccomp_rule_add.restype = ctypes.c_int
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_load.restype = ctypes.c_int
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    ctx = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    require(ctx, "seccomp_init failed")
    try:
        for name in ("socket", "socketpair", "connect", "bind", "listen", "accept",
                     "accept4", "sendto", "sendmsg", "sendmmsg", "io_uring_setup"):
            number = lib.seccomp_syscall_resolve_name(name.encode("ascii"))
            require(number >= 0, f"Unknown syscall: {name}")
            result = lib.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, number, 0)
            require(result == 0, f"Unable to deny {name}: {result}")
        require(lib.seccomp_load(ctx) == 0, "Could not load child-only seccomp filter")
    finally:
        lib.seccomp_release(ctx)
    # No connect or actual traffic: socket creation itself must fail.
    for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
        try:
            with socket.socket(family):
                raise RuntimeError(f"Kernel socket creation unexpectedly allowed: {family}")
        except OSError as exc:
            require(exc.errno == errno.EPERM, f"Unexpected kernel denial: {exc}")
    print("Kernel seccomp socket creation blocked: IPv4, IPv6 and Unix")


def child(package, use_kernel):
    sys.path.insert(0, str(package))
    if use_kernel:
        kernel_filter()

    def audit(event, _args):
        if event.startswith("socket.") or event in {
            "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn",
        }:
            raise PermissionError("fixture Python audit hook denies socket/process access")

    sys.addaudithook(audit)
    try:
        with socket.socket(socket.AF_INET):
            raise RuntimeError("Socket creation unexpectedly allowed")
    except PermissionError as exc:
        require("audit hook" in str(exc), "Expected Python audit-hook denial")
    print("Socket creation blocked by Python audit hook")

    for name in RESEARCH:
        importlib.import_module("ai_quant" if name == "__init__" else f"ai_quant.{name}")
    for name in AUTHORITY:
        full = f"ai_quant.{name}"
        try:
            importlib.import_module(full)
        except ModuleNotFoundError as exc:
            require(exc.name == full, f"Unexpected missing dependency: {exc}")
        else:
            raise RuntimeError(f"Authority module available in research package: {full}")
    print(f"Authoritative mutation imports denied: {len(AUTHORITY)}")

    from ai_quant import LIVE_TRADING_ENABLED, RELEASE_QUALIFIED
    from ai_quant.market_data import ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades
    from ai_quant.paper_bars import aggregate_bars
    from ai_quant.research_baseline import BaselinePlan, BaselineStatus, evaluate_baselines
    from ai_quant.contracts import SpotInstrument
    from ai_quant.domain import Environment, Scope
    from ai_quant.paper_orderbook import (
        BookDelta, BookLevel, BookPolicy, BookRecovery, BookSide, BookSnapshot, LevelChange,
    )
    from ai_quant.research_jobs import (
        JobEvent, JobEventKind, JobKind, JobStatus, ResearchRequest, replay_job,
    )

    require(not LIVE_TRADING_ENABLED and not RELEASE_QUALIFIED, "Unsafe release flags")
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stream = SyntheticStream("isolation-fixture", "synthetic-local", "COIN/AUD")
    trades = tuple(SyntheticTrade(stream, i + 1, t0 + timedelta(seconds=sec),
                                  t0 + timedelta(seconds=sec + 1), Decimal(price),
                                  Decimal("0.1"))
                   for i, (sec, price) in enumerate(((-1, "10"), (0, "12"), (10, "13"), (20, "14"))))
    replay = replay_trades(stream, trades, first_sequence=1, last_sequence=4,
                           as_of=t0 + timedelta(seconds=23),
                           policy=ReplayPolicy(timedelta(seconds=2), timedelta(seconds=10)))
    bars = aggregate_bars(replay, start=t0, end=t0 + timedelta(seconds=20),
                          interval=timedelta(seconds=10))
    require(len(bars.bars) == 2 and bars.bars[0].close == Decimal("12"),
            "Research fixture replay failed")
    print("Research fixture replay verified")
    plan = BaselinePlan(t0 - timedelta(seconds=1), t0, t0 + timedelta(seconds=20),
                        timedelta(seconds=10), Decimal("100"), Decimal("0.1"), 0, 0)
    result = evaluate_baselines(bars, replay, plan)
    require(result.status is BaselineStatus.COMPLETE and result.long_net_pnl_aud == Decimal("0.1"),
            "Isolated synthetic research baseline failed")
    print("Isolated synthetic research baseline verified")

    instrument = SpotInstrument("synthetic-isolation", "COIN", "AUD", 2, 3,
                                Decimal("0.01"), Decimal("0.001"), Decimal("0.01"),
                                Decimal("100"), Decimal("1"))
    policy = BookPolicy(4, 8, 3, timedelta(seconds=2), timedelta(seconds=5))
    book = BookRecovery(instrument, policy, epoch=1, started_at=t0)
    snap = BookSnapshot(instrument, 1, 100, t0, t0 + timedelta(seconds=1),
                        (BookLevel(Decimal("10"), Decimal("2")),),
                        (BookLevel(Decimal("10.02"), Decimal("1")),))
    require(not book.apply(snap, as_of=t0 + timedelta(seconds=1)).usable,
            "Snapshot without contiguous delta unexpectedly usable")
    delta = BookDelta(instrument, 1, 101, t0 + timedelta(seconds=1),
                      t0 + timedelta(seconds=2),
                      (LevelChange(BookSide.BID, Decimal("10"), Decimal("1.5")),))
    view = book.apply(delta, as_of=t0 + timedelta(seconds=2))
    require(view.usable and view.bids[0].quantity_base == Decimal("1.5"),
            "Isolated synthetic book recovery failed")
    print("Isolated synthetic snapshot-plus-delta verified")

    request = ResearchRequest(
        "00000000-0000-0000-0000-000000000064", "fixture-owner",
        Scope("isolation", Environment.HISTORICAL), JobKind.BASELINE,
        result.bar_series_sha256, result.plan_sha256, "isolation-baseline",
        t0, t0 + timedelta(seconds=30), 10, 2,
    )
    claim = JobEvent(
        "00000000-0000-0000-0000-000000000065", request.job_id,
        request.request_digest, 1, t0 + timedelta(seconds=1), JobEventKind.CLAIM,
        "fixture-worker", 1,
    )
    complete = JobEvent(
        "00000000-0000-0000-0000-000000000066", request.job_id,
        request.request_digest, 2, t0 + timedelta(seconds=2), JobEventKind.COMPLETE,
        "fixture-worker", 1, result.provenance_sha256,
    )
    job = replay_job(request, (claim, complete, complete), now=t0 + timedelta(seconds=3))
    require(job.status is JobStatus.SUCCEEDED and len(job.journal) == 2
            and job.publication is not None
            and job.publication.artifact_digest == result.provenance_sha256,
            "Isolated synthetic research job replay failed")
    print("Isolated synthetic fenced research job verified")


def clean_env(root):
    return {"PATH": "/usr/bin:/bin", "HOME": str(root), "LC_ALL": "C"}


def research_fixture(use_kernel):
    source = ROOT / "src" / "ai_quant"
    dependency_check(source)
    with tempfile.TemporaryDirectory(prefix="ai-quant-isolation-") as directory:
        root = Path(directory)
        package = root / "ai_quant"
        package.mkdir()
        for name in RESEARCH:
            shutil.copyfile(source / f"{name}.py", package / f"{name}.py")
        # Isolated interpreter excludes current directory, PYTHONPATH and site packages.
        cmd = [sys.executable, "-I", "-S", str(Path(__file__).resolve()),
               "--child", str(root)]
        if use_kernel:
            cmd.append("--require-kernel")
        subprocess.run(cmd, cwd=root, env=clean_env(root), close_fds=True, check=True,
                       timeout=20)


def postgres_fixture():
    require(os.getuid() != 0, "PostgreSQL fixture must run non-root")
    bin_dir = Path(os.environ.get("PG_BINDIR", "/usr/lib/postgresql/16/bin"))
    psql = Path(os.environ.get("PG_TEST_PSQL", "/usr/lib/postgresql/16/bin/psql"))
    share = os.environ.get("PG_SHAREDIR")
    for tool in ("postgres", "initdb", "pg_ctl"):
        require((bin_dir / tool).is_file(), f"PostgreSQL fixture prerequisite: {tool}")
    require(psql.is_file(), "PostgreSQL client prerequisite")

    directory = tempfile.mkdtemp(prefix="ai-quant-role-")
    root = Path(directory)
    print(f"Private PostgreSQL fixture logs retained at {root}")
    data = root / "data"
    sock = root / "socket"
    sock.mkdir(mode=0o700)

    def run(command, check=True):
        return subprocess.run([str(arg) for arg in command], cwd=root,
                              env=clean_env(root), capture_output=True,
                              text=True, check=check, timeout=30)

    require(run([bin_dir / "postgres", "--version"]).stdout.startswith(
        "postgres (PostgreSQL) 16."), "Expected PostgreSQL 16")
    args = [bin_dir / "initdb", "-D", data, "--username=paper_isolation_fixture",
            "--auth-local=trust", "--auth-host=reject", "--no-locale", "--encoding=UTF8"]
    if share:
        args.extend(["-L", share])
    run(args)

    def sql(statement, role="paper_isolation_fixture", check=True):
        return run([psql, "-X", "-w", "-qAt", "-h", sock, "-p", "5432", "-U", role,
                    "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose",
                    "-c", statement], check=check)

    try:
        run([bin_dir / "pg_ctl", "-D", data, "-l", root / "server.log",
             "-o", f"-c listen_addresses='' -c unix_socket_directories={sock} "
                   "-c unix_socket_permissions=0700 -c port=5432 -c timezone=UTC",
             "-w", "start"])
        for filename in ("0001_paper_ledger.sql", "0002_paper_settlement.sql",
                         "0003_paper_events.sql", "0004_paper_authority.sql",
                         "0005_paper_event_replay_bound.sql", "0006_paper_position_acquisition.sql",
                         "0007_paper_bound_admission.sql", "0008_paper_locked_risk.sql",
                         "0009_paper_fill_identity.sql", "0010_paper_risk_snapshot.sql",
                         "0011_paper_recovery_journal.sql", "0012_paper_reconciled_admission.sql",
                         "0013_paper_disposal.sql"):
            migration = ROOT / "database" / "migrations" / filename
            run([psql, "-X", "-w", "-qAt", "-h", sock, "-p", "5432",
                 "-U", "paper_isolation_fixture", "-d", "postgres",
                 "-v", "ON_ERROR_STOP=1", "-f", migration])
        require(sql("SELECT inet_server_addr() IS NULL AND "
                    "current_setting('listen_addresses') = ''").stdout.strip() == "t",
                "Unexpected SQL network exposure")
        sql("CREATE ROLE paper_research_fixture LOGIN NOSUPERUSER NOCREATEDB "
            "NOCREATEROLE NOINHERIT; "
            "GRANT USAGE ON SCHEMA paper_ledger TO paper_research_fixture; "
            "INSERT INTO paper_ledger.sleeves(environment,sleeve_id,opening_cash_aud,"
            "capital_limit_aud) VALUES('paper','isolation',100,80)")
        role = "paper_research_fixture"
        require(sql("SELECT current_user", role).stdout.strip() == role,
                "Research privilege test used wrong role")
        require(sql("SELECT has_schema_privilege(current_user,'paper_ledger','USAGE')",
                    role).stdout.strip() == "t", "Expected fixture schema usage")
        snapshot = "SELECT row_to_json(b) FROM paper_ledger.balances b ORDER BY sleeve_id"
        before = sql(snapshot).stdout
        attempts = (
            "SELECT * FROM paper_ledger.balances",
            "INSERT INTO paper_ledger.sleeves(environment,sleeve_id,opening_cash_aud,"
            "capital_limit_aud) VALUES('paper','unauthorized',100,80)",
            "UPDATE paper_ledger.sleeves SET capital_limit_aud=99",
            "DELETE FROM paper_ledger.reservations",
            "TRUNCATE paper_ledger.event_inbox",
            "SET ROLE paper_isolation_fixture",
            "SELECT paper_ledger.reserve('paper','isolation','unauthorized',repeat('a',64),1)",
            "SELECT paper_ledger.settle('paper','isolation','unauthorized','s',"
            "repeat('a',64),'FILLED',1,0)",
            "SELECT paper_ledger.append_event('paper','isolation','unauthorized',"
            "'{}',repeat('a',64),'{}')",
            "SELECT paper_ledger.activate_mandate('paper','isolation',1,clock_timestamp()+interval '1 min',0.5,80,10,1)",
            "SELECT paper_ledger.authorize_intent('paper','isolation','auth','intent',repeat('a',64),1,1,clock_timestamp()+interval '1 min',1)",
            "SELECT paper_ledger.consume_authorization('paper','isolation','auth','intent',repeat('a',64),1,1,1)",
            "SET ROLE ai_quant_paper_admitter",
            "SELECT paper_ledger.consume_bound_authorization('paper','isolation','auth','intent',repeat('a',64),1,1,1,'{}')",
            "SELECT paper_ledger.acquire_position('paper','isolation','intent','settlement','{}')",
            "SELECT * FROM paper_ledger.position_balances",
            "SET ROLE ai_quant_paper_position_recorder",
            "SELECT * FROM paper_ledger.bound_risk_receipts",
            "SELECT * FROM paper_ledger.position_fill_identities",
            "SELECT * FROM paper_ledger.risk_snapshots",
            "SELECT * FROM paper_ledger.recovery_journal",
            "SELECT * FROM paper_ledger.read_risk_state('paper','isolation')",
            "SET ROLE ai_quant_paper_recovery_recorder",
            "SELECT * FROM paper_ledger.reconciled_admission_receipts",
            "UPDATE paper_ledger.reconciled_admission_receipts SET commitment_aud=0",
            "DELETE FROM paper_ledger.reconciled_admission_receipts",
            "TRUNCATE paper_ledger.reconciled_admission_receipts",
            "SET ROLE ai_quant_paper_reconciled_admitter",
            "SET ROLE ai_quant_paper_disposal_recorder",
            "SELECT * FROM paper_ledger.hypothetical_disposals",
            "SELECT * FROM paper_ledger.hypothetical_disposal_balances",
            "SELECT paper_ledger.record_hypothetical_disposal('paper','isolation','{}',repeat('a',64))",
            "SELECT paper_ledger.consume_reconciled_authorization("
            "'paper','isolation','auth','intent',repeat('a',64),1,1,1,'{}',"
            "'snapshot',1,1,repeat('b',64))",
        )
        for attempt in attempts:
            result = sql(attempt, role, check=False)
            require(result.returncode != 0 and "42501" in result.stderr,
                    f"Expected insufficient privilege: {attempt}: {result.stderr}")
        require(sql(snapshot).stdout == before, "Unauthorized attempts changed balances")
        require(sql("SELECT count(*) FROM paper_ledger.reservations").stdout.strip() == "0",
                "Unauthorized attempt created a reservation")
        require(sql("SELECT count(*) FROM paper_ledger.settlements").stdout.strip() == "0",
                "Unauthorized attempt created a settlement")
        require(sql("SELECT count(*) FROM paper_ledger.event_inbox").stdout.strip() == "0",
                "Unauthorized attempt appended an event")
        require(sql("SELECT count(*) FROM paper_ledger.reconciled_admission_receipts")
                .stdout.strip() == "0",
                "Unauthorized attempt created a reconciled admission receipt")
        require(sql("SELECT count(*) FROM paper_ledger.hypothetical_disposals").stdout.strip() == "0",
                "Unauthorized attempt created a hypothetical disposal")
        print(f"PostgreSQL private socket fixture: {len(attempts)} SQL privilege denials (42501)")
        print("Fixture balance, reservations, settlements, events and reconciled admission receipts unchanged")
    finally:
        status = run([bin_dir / "pg_ctl", "-D", data, "status"], check=False)
        if status.returncode == 0:
            run([bin_dir / "pg_ctl", "-D", data, "-m", "fast", "-w", "stop"])
        require(run([bin_dir / "pg_ctl", "-D", data, "status"], check=False).returncode != 0,
                "Private PostgreSQL fixture still running")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-kernel", action="store_true")
    parser.add_argument("--postgres", action="store_true")
    parser.add_argument("--child", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        child(args.child, args.require_kernel)
        return
    research_fixture(args.require_kernel)
    if args.postgres:
        postgres_fixture()
    print("Production isolation remains unqualified")


if __name__ == "__main__":
    main()
