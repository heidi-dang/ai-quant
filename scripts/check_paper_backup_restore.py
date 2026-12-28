"""Opt-in logical backup/restore and admission-fencing fixture (PostgreSQL 16)."""

import argparse
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
OWNER = "paper_backup_fixture"
ADMITTER = "paper_backup_admitter"
RECONCILED_ADMITTER = "paper_backup_reconciled_admitter"
GROUPS = ("ai_quant_paper_mandate_admin", "ai_quant_paper_authorizer",
          "ai_quant_paper_admitter", "ai_quant_paper_position_recorder",
          "ai_quant_paper_reconciler", "ai_quant_paper_risk_reader",
          "ai_quant_paper_recovery_recorder", "ai_quant_paper_reconciled_admitter",
          "ai_quant_paper_disposal_recorder")

# Explicit baseline, not a routine that silently applies later migrations.
MIGRATIONS = (
    "0001_paper_ledger.sql", "0002_paper_settlement.sql", "0003_paper_events.sql",
    "0004_paper_authority.sql", "0005_paper_event_replay_bound.sql",
    "0006_paper_position_acquisition.sql", "0007_paper_bound_admission.sql",
    "0008_paper_locked_risk.sql", "0009_paper_fill_identity.sql",
    "0010_paper_risk_snapshot.sql", "0011_paper_recovery_journal.sql",
    "0012_paper_reconciled_admission.sql", "0013_paper_disposal.sql",
)
REQUIRED = {
    "sleeves", "balances", "reservations", "settlements", "settlement_journal",
    "event_inbox", "mandates", "authority_state", "mandate_revocations",
    "authorizations", "authorization_consumptions", "authorization_receipts",
    "position_acquisitions", "position_balances", "bound_risk_receipts",
    "position_fill_identities", "risk_snapshots", "recovery_journal",
    "reconciled_admission_receipts",
    "hypothetical_disposals", "hypothetical_disposal_fills", "hypothetical_fifo_matches",
    "hypothetical_fifo_lots", "hypothetical_disposal_journal", "hypothetical_disposal_balances",
}


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def backup_receipt(path):
    """Hash a regular file in the private fixture directory; reject a leaf symlink."""
    path = Path(path)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise ValueError("Expected regular, non-symlink backup file") from exc
    with os.fdopen(descriptor, "rb") as stream:
        entry = os.fstat(stream.fileno())
        if not stat.S_ISREG(entry.st_mode):
            raise ValueError("Expected regular backup file")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        final = os.fstat(stream.fileno())
        if (entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns) != (
                final.st_size, final.st_mtime_ns, final.st_ctime_ns):
            raise ValueError("Backup changed while checking")
        return {"bytes": entry.st_size, "sha256": digest}


def verify_backup(path, receipt):
    try:
        observed = backup_receipt(path)
    except OSError as exc:
        raise ValueError("Backup file unavailable or unsafe") from exc
    if observed != receipt or observed["bytes"] <= 0:
        raise ValueError("Backup size or digest mismatch")


def reconciliation_gate(source, restored):
    if not source or source != restored:
        raise ValueError("Restore reconciliation mismatch; admission stays disabled")


def write_json(path, content):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        stream.write(json.dumps(content, indent=2, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def literal(value):
    return "'" + str(value).replace("'", "''") + "'"


class Cluster:
    def __init__(self, bin_dir, client_dir, share, owner):
        self.bin = bin_dir
        self.client = client_dir
        self.share = share
        self.owner = owner
        self.root = Path(tempfile.mkdtemp(prefix="ai-quant-role-"))
        self.data = self.root / "data"
        self.socket = self.root / "socket"
        self.socket.mkdir(mode=0o700)
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.root), "LC_ALL": "C",
                    "PGCONNECT_TIMEOUT": "5"}
        self.stopped = False
        print(f"Private fixture evidence retained at {self.root}", flush=True)

    def run(self, command, *, input_text=None, check=True, timeout=30):
        result = subprocess.run([str(arg) for arg in command], cwd=self.root,
                                env=self.env, close_fds=True, capture_output=True,
                                text=True, input=input_text, timeout=timeout)
        if check and result.returncode != 0:
            raise RuntimeError(f"Fixture command failed: {Path(command[0]).name}: {result.stderr}")
        return result

    def start(self):
        args = [self.bin / "initdb", "-D", self.data, f"--username={self.owner}",
                "--auth-local=trust", "--auth-host=reject", "--no-locale", "--encoding=UTF8"]
        if self.share:
            args.extend(["-L", self.share])
        self.run(args)
        self.run([self.bin / "pg_ctl", "-D", self.data, "-l", self.root / "server.log",
                  "-o", f"-c listen_addresses='' -c unix_socket_directories={self.socket} "
                        "-c unix_socket_permissions=0700 -c port=5432 -c timezone=UTC",
                  "-w", "start"])
        require(self.sql("SELECT inet_server_addr() IS NULL AND "
                         "current_setting('listen_addresses')=''") == "t",
                "Unexpected TCP listener")

    def stop(self):
        if self.stopped:
            return
        if self.data.is_dir():
            status = self.run([self.bin / "pg_ctl", "-D", self.data, "status"], check=False)
            if status.returncode == 0:
                self.run([self.bin / "pg_ctl", "-D", self.data, "-m", "fast", "-w", "stop"])
            stopped = self.run([self.bin / "pg_ctl", "-D", self.data, "status"], check=False)
            require(stopped.returncode in (3, 4), "Fixture did not stop")
            require(not (self.data / "postmaster.pid").exists(), "Fixture PID file remains")
        self.stopped = True
        print("Private cluster stopped (evidence retained)", flush=True)

    def connection_args(self, login):
        return ["-h", self.socket, "-p", "5432", "-U", login, "-d", "postgres"]

    def query(self, statement, *, login=None, check=True):
        return self.run([self.client / "psql", "-X", "-w", "-qAt",
                         *self.connection_args(login or self.owner), "-v", "ON_ERROR_STOP=1",
                         "-v", "VERBOSITY=verbose", "-f", "-"],
                        input_text=statement.rstrip(";") + ";", check=check)

    def sql(self, statement, *, login=None):
        return self.query(statement, login=login).stdout.strip()

    def role_sql(self, role, statement):
        require(role in GROUPS, "Unexpected fixture role")
        return self.sql(f"SET ROLE {role}; {statement}")

    def admission_login(self, enabled):
        flag = "LOGIN" if enabled else "NOLOGIN"
        for login, capability in ((ADMITTER, GROUPS[2]), (RECONCILED_ADMITTER, GROUPS[7])):
            self.sql(f"CREATE ROLE {login} {flag} INHERIT NOSUPERUSER NOCREATEDB "
                     "NOCREATEROLE NOREPLICATION NOBYPASSRLS;"
                     f"GRANT {capability} TO {login} "
                     "WITH INHERIT TRUE, SET FALSE, ADMIN FALSE")

    def snapshot(self):
        relations = self.sql(
            "SELECT relname FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid "
            "WHERE n.nspname='paper_ledger' AND relkind IN ('r','v') ORDER BY relname"
        ).splitlines()
        require(REQUIRED <= set(relations), "Missing required ledger relations")
        values = {}
        for name in relations:
            require(re.fullmatch("[a-z_]+", name), "Unexpected fixture relation")
            count, digest = self.sql(
                "SELECT count(*),encode(sha256(convert_to(coalesce("
                "json_agg(row_to_json(t) ORDER BY row_to_json(t)::text)::text,'[]'),"
                f"'UTF8')),'hex') FROM paper_ledger.{name} t"
            ).split("|")
            values[name] = {"count": int(count), "sha256": digest}
        return values


def seed(cluster):
    # The fixture uses the actual candidate, event and terminal replay contracts.
    sys.path.insert(0, str(ROOT / "src"))
    from ai_quant.contracts import SpotInstrument, canonical_hash, canonical_json
    from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
    from ai_quant.paper_event_replay import encode_event, replay_order
    from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent
    from ai_quant.paper_workflow import FixtureRequest, _admit, candidate_intent_wire
    from ai_quant.paper_recovery import RecoveryIntent, RecoveryEvent, RecoveryKind
    from ai_quant.recovery_wire import serialize_recovery_event
    from ai_quant.paper_disposal import SellFill, TerminalDisposal, _plain

    d = Decimal
    pending_statement = None
    unresolved_statement = None
    recovery_intent = None
    reconciled_pending = None
    reconciled_historical = None
    disposal_statement = None
    for suffix in ("settled", "reserved", "unconsumed", "reconciled", "reconciled-unconsumed"):
        sleeve = "backup-" + suffix
        scope = Scope(sleeve, Environment.PAPER)
        cluster.sql("INSERT INTO paper_ledger.sleeves(environment,sleeve_id,opening_cash_aud,"
                    f"capital_limit_aud) VALUES('paper',{literal(sleeve)},1000,1000)")
        now = datetime.fromisoformat(cluster.sql("SELECT clock_timestamp()")).astimezone(timezone.utc)
        proposal = SpotProposal("proposal", "group", scope, "TEST/AUD", d("2"), d("20"),
                                d("18"), d("1"), d("0.8"), now, now+timedelta(seconds=60))
        req = FixtureRequest(Mandate.from_strings("0.55", "1000", "10", "1"),
                             FinancialSnapshot(scope, d("1000"), d("1000"), d("0"), d("0"),
                                               now, True, False),
                             proposal, SpotInstrument("synthetic-test", "TEST", "AUD", 2, 2,
                                                      d("0.01"), d("0.01"), d("0.01"),
                                                      d("10"), d("1")),
                             "synthetic-test", now, str(uuid4()), now)
        decision = _admit(req)
        wire = candidate_intent_wire(req).decode()
        authorization = str(uuid4())
        digest = decision.intent_digest
        commitment = decision.risk.cash_commitment_aud
        expiry = literal(proposal.expires_at.isoformat())
        require(cluster.role_sql(GROUPS[0],
                f"SELECT paper_ledger.activate_mandate('paper',{literal(sleeve)},1,"
                f"{expiry},0.55,1000,10,1)") == "1", "Fixture mandate activation")
        binding = ",".join(map(literal, (sleeve, authorization, req.order_id, digest)))
        require(cluster.role_sql(GROUPS[1],
                f"SELECT paper_ledger.authorize_intent('paper',{binding},1,1,"
                f"{expiry},{commitment})") == "t", "Fixture authorization")
        consume = (f"SELECT paper_ledger.consume_bound_authorization('paper',{binding},"
                   f"1,1,{commitment},{literal(wire)})")
        if suffix.startswith("reconciled"):
            # The separately scoped 0012 path requires its own current snapshot
            # after grant issuance; retain the legacy 0011 fixtures as controls.
            state = json.loads(cluster.role_sql(GROUPS[4],
                f"SELECT row_to_json(s)::text FROM paper_ledger.read_risk_state('paper',{literal(sleeve)}) s"))
            require(state["complete"] is True, "Reconciled fixture ledger incomplete")
            observed = cluster.sql("SELECT clock_timestamp()")
            source_digest = canonical_hash({"kind": "backup-fixture-observation",
                "scope": {"environment": "paper", "sleeve": sleeve},
                "state_digest": state["state_digest"]})
            snapshot_args = ",".join(map(literal,
                (state["state_json"], state["state_digest"], source_digest)))
            require(cluster.role_sql(GROUPS[4],
                f"SELECT paper_ledger.record_risk_snapshot('paper',{literal(sleeve)},'backup-current',"
                f"1,{state['state_revision']},{literal(observed)}::timestamptz,"
                f"{literal(observed)}::timestamptz+interval '60 seconds',{snapshot_args},false,0)") == "t",
                "Independent reconciled admission snapshot")
            snapshot_digest = cluster.role_sql(GROUPS[5],
                f"SELECT snapshot_digest FROM paper_ledger.risk_snapshots WHERE environment='paper' "
                f"AND sleeve_id={literal(sleeve)} AND snapshot_id='backup-current'")
            reconciled_consume = (f"SELECT paper_ledger.consume_reconciled_authorization('paper',{binding},"
                f"1,1,{commitment},{literal(wire)},'backup-current',1,{state['state_revision']},"
                f"{literal(snapshot_digest)})")
            if suffix == "reconciled-unconsumed":
                reconciled_pending = reconciled_consume
            else:
                require(cluster.sql(reconciled_consume, login=RECONCILED_ADMITTER) == "t",
                        "Seeded actual reconciled admission")
                require(cluster.sql(reconciled_consume, login=RECONCILED_ADMITTER) == "f",
                        "Seeded reconciled historical replay")
                require(cluster.role_sql(GROUPS[0],
                    f"SELECT paper_ledger.revoke_mandate('paper',{literal(sleeve)},1,1)") == "t",
                    "Revoke historical reconciled mandate")
                reconciled_historical = reconciled_consume
            continue
        if suffix == "unconsumed":
            pending_statement = consume
            continue
        require(cluster.sql(consume, login=ADMITTER) == "t", "Fixture admission")
        if suffix != "settled":
            # A separate sleeve contains a committed unresolved hypothetical
            # recovery attempt; its cash and immutable journal must survive.
            recovery = RecoveryIntent(decision.intent, req.instrument, str(uuid4()))
            event = RecoveryEvent(str(uuid4()),scope,req.order_id,recovery.intent_digest,
                                  1,now+timedelta(seconds=1),RecoveryKind.ATTEMPT_RECORDED)
            raw = serialize_recovery_event(event).decode()
            args = ",".join(map(literal,(sleeve,req.order_id,digest)))
            require(cluster.role_sql(GROUPS[6],
                f"SELECT paper_ledger.append_recovery_record('paper',{args},{commitment},"
                f"{literal(recovery.intent_digest)},NULL,{literal(raw)})") == "t",
                "Fixture recovery event")
            recovery_intent = recovery
            later = replace(req,order_id=str(uuid4()),proposal=replace(req.proposal,
                    proposal_id="later",quantity=d("1")),snapshot=replace(req.snapshot,
                    available_cash_aud=d("959"),committed_capital_aud=d("41"),
                    open_planned_risk_aud=d("5")))
            next_decision = _admit(later)
            next_binding=",".join(map(literal,(sleeve,str(uuid4()),later.order_id,next_decision.intent_digest)))
            require(cluster.role_sql(GROUPS[1],
                f"SELECT paper_ledger.authorize_intent('paper',{next_binding},1,1,"
                f"{expiry},{next_decision.risk.cash_commitment_aud})")=="t","Fixture pending recovery grant")
            unresolved_statement=(f"SELECT paper_ledger.consume_bound_authorization('paper',{next_binding},"
                   f"1,1,{next_decision.risk.cash_commitment_aud},{literal(candidate_intent_wire(later).decode())})")
            continue
        fill = FillEvent(str(uuid4()), scope, req.order_id, 1, now+timedelta(seconds=1),
                         "fill", d("2"), d("19"), d("0.5"))
        final = FinalizeEvent(str(uuid4()), scope, req.order_id, 2, now+timedelta(seconds=2),
                             d("2"), d("0.5"), d("38.5"))
        evidence = tuple(encode_event(event, observed_at=event.occurred_at) for event in (fill, final))
        receipt = replay_order(decision.intent, evidence, instrument=req.instrument).settlement
        settlement_digest = canonical_hash({"kind": "paper-fixture-settlement", "schema_version": 1,
                                            "intent_digest": digest, "replay_hash": receipt.replay_hash,
                                            "settlement_event_id": receipt.settlement_event_id})
        for envelope, payload in evidence:
            args = ",".join(map(literal, (sleeve, req.order_id,
                           canonical_json(envelope.to_dict()).decode(),
                           canonical_hash(envelope.to_dict()), canonical_json(payload).decode())))
            require(cluster.sql(f"SELECT paper_ledger.append_event('paper',{args})") == "t",
                    "Fixture event append")
        args = ",".join(map(literal, (sleeve, req.order_id, receipt.settlement_event_id,
                                      settlement_digest, receipt.terminal_status)))
        require(cluster.sql(f"SELECT paper_ledger.settle('paper',{args},"
                            f"{receipt.spend_aud},{receipt.fee_aud})") == "t", "Fixture settlement")
        args = ",".join(map(literal, (sleeve, req.order_id, receipt.settlement_event_id, wire)))
        require(cluster.role_sql(GROUPS[3], f"SELECT paper_ledger.acquire_position('paper',{args})")
                == "t", "Fixture position")
        state=json.loads(cluster.role_sql(GROUPS[4],
            f"SELECT row_to_json(s)::text FROM paper_ledger.read_risk_state('paper',{literal(sleeve)}) s"))
        require(state["complete"] is True, "Settled ledger snapshot incomplete")
        observed=cluster.sql("SELECT clock_timestamp()")
        args=",".join(map(literal,(state["state_json"],state["state_digest"],"c"*64)))
        require(cluster.role_sql(GROUPS[4],
             f"SELECT paper_ledger.record_risk_snapshot('paper',{literal(sleeve)},'backup-snapshot',"
             f"1,{state['state_revision']},{literal(observed)}::timestamptz,"
             f"{literal(observed)}::timestamptz+interval '60 seconds',{args},false,0)")=="t",
             "Fixture risk snapshot")
        # The 0013 sale is hypothetical only: acquired cost remains committed.
        stamp = now+timedelta(seconds=3)
        sell = SellFill("backup-sell",1,stamp,d("0.75"),d("21"),d("0.05"))
        sale = TerminalDisposal(str(uuid4()),scope,req.instrument,d("0.75"),"filled",
            stamp,(sell,),d("0.75"),d("15.75"),d("0.05"))
        disposal_wire = canonical_json({"schema_version":1,"kind":"hypothetical_terminal_disposal",
                                        "evidence":_plain(sale)}).decode()
        disposal_statement = (f"SELECT paper_ledger.record_hypothetical_disposal('paper',{literal(sleeve)},"
                              f"{literal(disposal_wire)},{literal(sale.evidence_digest)})")
        cash_before=cluster.sql("SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud "
                               "FROM paper_ledger.balances WHERE sleeve_id='backup-settled'")
        require(cluster.role_sql(GROUPS[8],disposal_statement)=="t","Fixture FIFO disposal")
        require(cluster.role_sql(GROUPS[8],disposal_statement)=="f","Fixture historical FIFO replay")
        require(cluster.sql("SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud "
                           "FROM paper_ledger.balances WHERE sleeve_id='backup-settled'")==cash_before,
                "Hypothetical proceeds changed spendable cash")
    verify_disposal_projection(cluster)
    require(all(item is not None for item in (pending_statement, unresolved_statement,
            recovery_intent, reconciled_pending, reconciled_historical, disposal_statement)),
            "Missing legacy or reconciled pending/recovery fixture")
    return pending_statement, unresolved_statement, recovery_intent, reconciled_pending, reconciled_historical, disposal_statement


def verify_disposal_projection(cluster):
    row = cluster.role_sql(GROUPS[8],
        "SELECT actual_available_cash_aud,actual_consumed_cash_aud,hypothetical_net_proceeds_aud,"
        "hypothetical_available_cash_aud,hypothetical_remaining_basis_aud,hypothetical_realized_pnl_aud "
        "FROM paper_ledger.hypothetical_disposal_balances WHERE sleeve_id='backup-settled'")
    require(tuple(map(Decimal,row.split("|"))) == tuple(map(Decimal,
        ("961.5", "38.5", "15.7", "977.2", "24.0625", "1.2625"))),
        "Unexpected hypothetical disposal balance or spendable cash")
    require(cluster.role_sql(GROUPS[8],
        "SELECT count(*)=3 AND sum(debit_aud-credit_aud)=0 FROM paper_ledger.hypothetical_disposal_journal "
        "WHERE sleeve_id='backup-settled'")=="t","Unbalanced hypothetical disposal journal")
    require(cluster.role_sql(GROUPS[8],
        "SELECT count(*)=1 AND sum(quantity)=0.75 AND sum(allocated_principal_aud)=14.25 "
        "AND sum(allocated_fees_aud)=0.1875 FROM paper_ledger.hypothetical_fifo_matches "
        "WHERE sleeve_id='backup-settled'")=="t","Restored exact FIFO basis differs")
    require(cluster.role_sql(GROUPS[8],
        "SELECT NOT basis_complete AND hypothetical_available_cash_aud IS NULL "
        "AND hypothetical_remaining_basis_aud IS NULL FROM paper_ledger.hypothetical_disposal_balances "
        "WHERE sleeve_id='backup-reserved'")=="t","Unknown recovery exposure became usable")


def check_fixture():
    require(os.getuid() != 0, "Run a non-root isolated fixture")
    bin_dir = Path(os.environ.get("PG_BINDIR", "/usr/lib/postgresql/16/bin"))
    client = Path(os.environ.get("PG_CLIENT_BINDIR", "/usr/lib/postgresql/16/bin"))
    share = os.environ.get("PG_SHAREDIR")
    for path in [bin_dir / x for x in ("postgres", "initdb", "pg_ctl")] + [
            client / x for x in ("psql", "pg_dump", "pg_restore")]:
        require(path.is_file(), f"Missing existing fixture executable: {path.name}")
        version = subprocess.run([str(path), "--version"], capture_output=True,
                                 text=True, check=True, timeout=5).stdout
        require("PostgreSQL) 16." in version, f"Expected PostgreSQL 16: {path.name}")

    source = Cluster(bin_dir, client, share, OWNER)
    dest = None
    try:
        source.start()
        migration_dir = ROOT / "database" / "migrations"
        migration_hashes = {}
        for name in MIGRATIONS:
            path = migration_dir / name
            raw = path.read_bytes()
            migration_hashes[name] = hashlib.sha256(raw).hexdigest()
            source.sql(raw.decode())
        source.admission_login(True)
        pending, unresolved, recovery_intent, reconciled_pending, reconciled_historical, disposal_replay = seed(source)
        cutoff = source.sql("SELECT clock_timestamp()")
        expected = source.snapshot()
        for name in ("bound_risk_receipts", "settlements", "event_inbox", "position_acquisitions",
                     "position_fill_identities", "authorization_consumptions", "risk_snapshots", "recovery_journal",
                     "reconciled_admission_receipts", "hypothetical_disposals", "hypothetical_disposal_fills",
                     "hypothetical_fifo_matches", "hypothetical_fifo_lots", "hypothetical_disposal_journal",
                     "hypothetical_disposal_balances"):
            require(expected[name]["count"] > 0, f"Empty required seeded relation: {name}")
        require(expected["reconciled_admission_receipts"]["count"] == 1,
                "Expected one committed reconciled receipt before backup")
        before = source.sql("SELECT sleeve_id,available_cash_aud,reserved_cash_aud,"
                            "consumed_cash_aud,reservation_count FROM paper_ledger.balances ORDER BY sleeve_id")
        backup = source.root / "paper-archive.dump"
        t_dump = time.monotonic()
        source.run([client / "pg_dump", *source.connection_args(OWNER), "--format=custom",
                    "--schema=paper_ledger", "--file", backup])
        backup_elapsed = time.monotonic() - t_dump
        receipt = backup_receipt(backup)
        verify_backup(backup, receipt)
        require(source.snapshot() == expected, "Source changed during quiescent backup")
        manifest = {"migration_sha256": migration_hashes, "archive": receipt,
                    "source_cutoff": cutoff, "snapshots": expected, "balances": before}
        write_json(source.root / "backup-manifest.json", manifest)
        source.run([client / "pg_restore", "--list", backup])
        # Deliberately corrupt separate copies; both must be rejected before restore.
        raw = backup.read_bytes()
        require(len(raw) > 1, "Invalid dump size")
        for name, bad in (("tampered", bytes([raw[0] ^ 1]) + raw[1:]),
                          ("truncated", raw[:len(raw)//2])):
            path = source.root / f"{name}.dump"
            path.write_bytes(bad)
            try:
                verify_backup(path, receipt)
            except ValueError:
                print(f"{name.capitalize()} backup refused before pg_restore")
            else:
                raise RuntimeError(f"{name} backup accepted")
        # No commits after the verified cutoff. Simulate loss by stopping source.
        source.stop()
        start = time.monotonic()
        dest = Cluster(bin_dir, client, share, OWNER)
        dest.start()
        for role in GROUPS:
            dest.sql(f"CREATE ROLE {role} NOLOGIN NOINHERIT")
        dest.admission_login(False)
        verify_backup(backup, receipt)
        # Archive ACLs reference the explicit NOLOGIN capability roles above.
        dest.run([client / "pg_restore", *dest.connection_args(OWNER),
                  "--exit-on-error", "--single-transaction", backup])
        for login, statement in ((ADMITTER, pending), (RECONCILED_ADMITTER, reconciled_pending),
                                 (RECONCILED_ADMITTER, reconciled_historical)):
            denied = dest.query(statement, login=login, check=False)
            require(denied.returncode != 0 and "not permitted to log in" in denied.stderr,
                    "Restored admission login unexpectedly enabled")
        actual = dest.snapshot()
        for relation in ("balances", "reconciled_admission_receipts", "hypothetical_fifo_matches"):
            differing = dict(actual)
            differing[relation] = {"count": -1, "sha256": "0" * 64}
            try:
                reconciliation_gate(expected, differing)
            except ValueError:
                pass
            else:
                raise RuntimeError(f"Mismatched {relation} reconciliation unexpectedly accepted")
        for login, statement in ((ADMITTER, pending), (RECONCILED_ADMITTER, reconciled_pending)):
            denied = dest.query(statement, login=login, check=False)
            require(denied.returncode != 0 and "not permitted to log in" in denied.stderr,
                    "Mismatched reconciliation did not leave both admission paths fenced")
        reconciliation_gate(expected, actual)
        verify_disposal_projection(dest)
        from ai_quant.paper_recovery import RecoveryStatus, replay_recovery
        from ai_quant.recovery_wire import parse_recovery_event
        recovery_rows = dest.role_sql(GROUPS[6],
            "SELECT record_json FROM paper_ledger.recovery_journal "
            "WHERE sleeve_id='backup-reserved' ORDER BY sequence").splitlines()
        restored_recovery=replay_recovery(recovery_intent,
            (parse_recovery_event(row.encode()) for row in recovery_rows))
        require(restored_recovery.status is RecoveryStatus.UNKNOWN and
            restored_recovery.retained_commitment_aud == Decimal("41") and not restored_recovery.can_resubmit,
            "Restored unresolved recovery state differs")
        recovery_state = json.loads(dest.role_sql(GROUPS[4],
            "SELECT row_to_json(s)::text FROM paper_ledger.read_risk_state('paper','backup-reserved') s"))
        require(recovery_state["complete"] is False and
            json.loads(recovery_state["state_json"])["recovery_journal"]["unresolved"] is True,
            "Restored recovery journal must also block current ledger reconciliation")
        require(dest.sql("SELECT sleeve_id,available_cash_aud,reserved_cash_aud,"
                         "consumed_cash_aud,reservation_count FROM paper_ledger.balances ORDER BY sleeve_id")
                == before, "Restored balances mismatch")
        require({name: hashlib.sha256((migration_dir / name).read_bytes()).hexdigest()
                 for name in MIGRATIONS} == migration_hashes, "Migration changed during fixture")
        # Persist exact reconciliation evidence before opening the fixture login.
        restore_evidence = {
            "archive": receipt, "migration_sha256": migration_hashes,
            "snapshots": actual, "balances": before, "source_cutoff": cutoff,
            "rpo_lost_committed_transactions": 0, "dump_seconds": backup_elapsed,
        }
        write_json(dest.root / "reconciliation-evidence.json", restore_evidence)
        # The gate is a test orchestration boundary, not a production recovery interlock.
        dest.sql(f"ALTER ROLE {ADMITTER} LOGIN; ALTER ROLE {RECONCILED_ADMITTER} LOGIN")
        gate_elapsed = time.monotonic() - start
        denied = dest.query(unresolved, login=ADMITTER, check=False)
        require(denied.returncode != 0 and "unresolved recovery journal" in denied.stderr,
                "Reconciled restore must preserve unknown-sleeve admission fence")
        for login, statement in ((ADMITTER, reconciled_pending), (RECONCILED_ADMITTER, pending)):
            denied = dest.query(statement, login=login, check=False)
            require(denied.returncode != 0 and "permission denied" in denied.stderr,
                    "Restored legacy/reconciled admission ACL separation differs")
        require(dest.sql(reconciled_historical, login=RECONCILED_ADMITTER) == "f",
                "Restored historical reconciled receipt must replay without reauthorization")
        for login in (ADMITTER,RECONCILED_ADMITTER):
            denied=dest.query(disposal_replay,login=login,check=False)
            require(denied.returncode != 0 and "permission denied" in denied.stderr,
                    "Restored admission login can access disposal recording")
        denied=dest.query(f"SET ROLE {GROUPS[8]}; {pending}",check=False)
        require(denied.returncode != 0 and "permission denied" in denied.stderr,
                "Restored disposal role can access admission")
        require(dest.role_sql(GROUPS[8],disposal_replay)=="f",
                "Restored hypothetical disposal must replay without new effects")
        verify_disposal_projection(dest)
        require(dest.snapshot() == actual,
                "Historical reconciled/disposal replay or denied admission changed restored evidence")
        require(dest.sql(pending, login=ADMITTER) == "t", "Post-reconciliation legacy admission")
        require(dest.sql(pending, login=ADMITTER) == "f", "Post-restore legacy idempotency")
        require(dest.sql(reconciled_pending, login=RECONCILED_ADMITTER) == "t",
                "Post-reconciliation restricted 0012 admission")
        require(dest.sql(reconciled_pending, login=RECONCILED_ADMITTER) == "f",
                "Post-restore reconciled admission idempotency")
        rto = time.monotonic() - start
        expected_count = actual["reconciled_admission_receipts"]["count"] + 1
        require(dest.snapshot()["reconciled_admission_receipts"]["count"] == expected_count,
                "Post-restore reconciled receipt count differs")
        write_json(dest.root / "restore-manifest.json", {
            **restore_evidence, "rto_seconds": rto, "gate_ready_seconds": gate_elapsed,
            "restored_legacy_admission_fenced": True, "restored_reconciled_admission_fenced": True,
            "restored_recovery_scope_unresolved": True, "restored_admission_acl_separation": True,
            "historical_reconciled_replay_unchanged": True,
            "historical_hypothetical_disposal_replay_unchanged": True,
            "restored_hypothetical_disposal_acl_separation": True,
            "restored_hypothetical_disposal_cash_and_basis_exact": True,
            "post_restore_reconciled_admission_exactly_once": True,
            "post_restore_reconciled_receipt_count": expected_count,
        })
        print(f"Reconciled {len(actual)} relations; exact balance/risk/position receipts match")
        print(f"Backup bytes={receipt['bytes']} sha256={receipt['sha256']}")
        print(f"Dump seconds={backup_elapsed:.6f}; gate-ready seconds={gate_elapsed:.6f}; "
              f"fixture RTO seconds={rto:.6f}; quiescent RPO lost committed transactions=0")
        print("Unknown recovery journal restored and still fenced; independent legacy and 0012 sleeves admitted once")
        print("Historical reconciled and hypothetical disposal replay preserved all restored relation hashes")
        print("Both admission logins fenced until exact reconciliation; role ACL separation preserved")
    finally:
        try:
            if dest is not None:
                dest.stop()
        finally:
            source.stop()
    print("Production backup, recovery and release qualification remain pending")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres", action="store_true", help="run private fixture")
    args = parser.parse_args()
    if not args.postgres:
        parser.error("explicit --postgres required")
    def interrupt(signum, _frame):
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    check_fixture()


if __name__ == "__main__":
    main()
