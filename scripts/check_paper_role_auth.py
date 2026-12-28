"""Opt-in, private SCRAM-authenticated PostgreSQL authority fixture."""

import argparse
import base64
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import tempfile
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID


ROOT = Path(__file__).resolve().parents[1]
OWNER = "paper_auth_fixture_owner"
RESEARCH = "paper_auth_fixture_research"
ADMIN = "paper_auth_fixture_admin"
AUTHORIZER = "paper_auth_fixture_authorizer"
ADMITTER = "paper_auth_fixture_admitter"
MEMBERSHIP = {
    ADMIN: "ai_quant_paper_mandate_admin",
    AUTHORIZER: "ai_quant_paper_authorizer",
    ADMITTER: "ai_quant_paper_admitter",
}
ROLES = (OWNER, RESEARCH, ADMIN, AUTHORIZER, ADMITTER)
CONSUME = (
    "SELECT paper_ledger.consume_authorization('paper','auth-fixture','grant-01','order-01',"
    "repeat('a',64),1,1,40)"
)
REVOKE = "SELECT paper_ledger.revoke_mandate('paper','auth-fixture',1,1)"


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def scram_verifier(password, salt):
    """Construct a test-only SCRAM verifier; plaintext never enters SQL."""
    def encode(raw):
        return base64.b64encode(raw).decode("ascii")

    salted = hashlib.pbkdf2_hmac("sha256", password.encode("ascii"), salt, 4096)
    client = hmac.digest(salted, b"Client Key", "sha256")
    stored = hashlib.sha256(client).digest()
    server = hmac.digest(salted, b"Server Key", "sha256")
    return f"SCRAM-SHA-256$4096:{encode(salt)}${encode(stored)}:{encode(server)}"


def private_file(path, content):
    # Exclusively create private temporary files; never put credentials in argv or env.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        stream.write(content)
    return path


def check_fixture():
    require(os.getuid() != 0, "Run as a non-root fixture user")
    bin_dir = Path(os.environ.get("PG_BINDIR", "/usr/lib/postgresql/16/bin"))
    psql = Path(os.environ.get("PG_TEST_PSQL", "/usr/lib/postgresql/16/bin/psql"))
    share = os.environ.get("PG_SHAREDIR")
    for tool in ("postgres", "initdb", "pg_ctl"):
        require((bin_dir / tool).is_file(), f"Missing PostgreSQL fixture prerequisite: {tool}")
    require(psql.is_file(), "Missing PostgreSQL fixture client")
    root = Path(tempfile.mkdtemp(prefix="ai-quant-role-"))
    data = root / "data"
    socket = root / "socket"
    socket.mkdir(mode=0o700)
    passwords = {role: secrets.token_urlsafe(32) for role in ROLES}
    require(len(set(passwords.values())) == len(ROLES), "Fixture password collision")
    credential_files = []
    env = {"PATH": "/usr/bin:/bin", "HOME": str(root), "LC_ALL": "C",
           "PGCONNECT_TIMEOUT": "5", "PGREQUIREAUTH": "scram-sha-256"}

    def run(args, *, input_text=None, passfile=None, timeout=30):
        child_env = dict(env)
        if passfile is not None:
            child_env["PGPASSFILE"] = str(passfile)
        return subprocess.run([str(arg) for arg in args], cwd=root, env=child_env,
                              input=input_text, text=True, capture_output=True,
                              timeout=timeout, close_fds=True)

    def need_success(result, context):
        # Never print server/psql output from provisioning SQL or auth failures.
        require(result.returncode == 0, f"{context} failed (exit {result.returncode})")
        return result.stdout.strip()

    def passfile(login, password, suffix):
        path = private_file(root / f"pgpass-{suffix}", f"*:5432:postgres:{login}:{password}\n")
        credential_files.append(path)
        return path

    def query(statement, login, file):
        return run([psql, "-X", "-w", "-qAt", "-h", socket, "-p", "5432", "-U", login,
                    "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose",
                    "-f", "-"], input_text=statement, passfile=file)

    def denied(result, state, context):
        require(result.returncode != 0 and state in result.stderr,
                f"{context}: expected {state} denial")

    try:
        require(need_success(run([bin_dir / "postgres", "--version"]), "Version check")
                .startswith("postgres (PostgreSQL) 16."), "Expected PostgreSQL 16")
        owner_pw = private_file(root / "init-password", passwords[OWNER] + "\n")
        credential_files.append(owner_pw)
        args = [bin_dir / "initdb", "-D", data, f"--username={OWNER}",
                "--auth-local=scram-sha-256", "--auth-host=reject",
                "--no-locale", "--encoding=UTF8", f"--pwfile={owner_pw}"]
        if share:
            args.extend(["-L", share])
        need_success(run(args), "Private cluster initialization")
        owner_pw.unlink()
        owner_file = passfile(OWNER, passwords[OWNER], OWNER)
        # Logs live only inside the fixture, and never include provisioning statements.
        need_success(run([bin_dir / "pg_ctl", "-D", data, "-l", root / "server.log",
                          "-o", f"-c listen_addresses='' -c unix_socket_directories={socket} "
                                "-c unix_socket_permissions=0700 -c port=5432 -c timezone=UTC "
                                "-c password_encryption=scram-sha-256 -c log_statement=none "
                                "-c log_min_error_statement=panic -c log_error_verbosity=terse",
                          "-w", "start"]), "Private cluster start")
        require(need_success(query("SELECT inet_server_addr() IS NULL AND "
                                   "current_setting('listen_addresses')='';", OWNER,
                                   owner_file), "Socket check") == "t", "Unexpected TCP exposure")
        require(need_success(query("SELECT bool_and(auth_method='scram-sha-256') "
                                   "FROM pg_hba_file_rules WHERE type='local';", OWNER,
                                   owner_file), "HBA check") == "t", "Unexpected local HBA rule")
        for filename in ("0001_paper_ledger.sql", "0002_paper_settlement.sql",
                         "0003_paper_events.sql", "0004_paper_authority.sql",
                         "0005_paper_event_replay_bound.sql", "0006_paper_position_acquisition.sql",
                         "0007_paper_bound_admission.sql", "0008_paper_locked_risk.sql",
                         "0009_paper_fill_identity.sql", "0010_paper_risk_snapshot.sql",
                         "0011_paper_recovery_journal.sql"):
            sql = (ROOT / "database" / "migrations" / filename).read_text()
            need_success(query(sql, OWNER, owner_file), f"Migration {filename}")
        # Separate test-only logins inherit exactly one group role, no SET/admin option.
        files = {OWNER: owner_file}
        for login in ROLES[1:]:
            verifier = scram_verifier(passwords[login], secrets.token_bytes(16))
            statement = (f"CREATE ROLE {login} LOGIN INHERIT NOSUPERUSER NOCREATEDB "
                         f"NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{verifier}';")
            if login in MEMBERSHIP:
                statement += (f" GRANT {MEMBERSHIP[login]} TO {login} "
                              "WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;")
            need_success(query(statement, OWNER, owner_file), "Fixture role provisioning")
            files[login] = passfile(login, passwords[login], login)

        for login in ROLES:
            ident = need_success(query("SELECT session_user,current_user;", login, files[login]),
                                 "Independent role login")
            require(ident == f"{login}|{login}", "Unexpected session identity")
        for login, group in MEMBERSHIP.items():
            membership = need_success(query(
                "SELECT inherit_option,set_option,admin_option FROM pg_auth_members "
                f"WHERE member=(SELECT oid FROM pg_roles WHERE rolname='{login}') "
                f"AND roleid=(SELECT oid FROM pg_roles WHERE rolname='{group}');",
                OWNER, owner_file), "Membership flags")
            require(membership == "t|f|f", "Unexpected authority membership options")
            can_login = need_success(query(
                f"SELECT rolcanlogin FROM pg_roles WHERE rolname='{group}';",
                OWNER, owner_file), "NOLOGIN flag")
            require(can_login == "f", "Capability group unexpectedly accepts login")
        print("Five independent SCRAM-authenticated fixture identities verified")

        # Wrong actor secrets must not authenticate as elevated identities.
        failures = 0
        missing = private_file(root / "pgpass-empty", "")
        credential_files.append(missing)
        for login in ROLES:
            denied(query("SELECT 1;", login, missing), "no password supplied", "No password")
            failures += 1
        for actor in (RESEARCH, ADMITTER):
            for target in (OWNER, ADMIN, AUTHORIZER):
                wrong = passfile(target, passwords[actor], f"{actor}-as-{target}")
                denied(query("SELECT 1;", target, wrong), "password authentication failed",
                       "Wrong-account authentication")
                failures += 1
        for group in MEMBERSHIP.values():
            wrong = passfile(group, passwords[ADMITTER], f"group-{group}")
            denied(query("SELECT 1;", group, wrong), "password authentication failed",
                   "NOLOGIN group authentication")
            failures += 1
        print(f"Authentication denial cases verified: {failures}")

        need_success(query("INSERT INTO paper_ledger.sleeves(environment,sleeve_id,"
                           "opening_cash_aud,capital_limit_aud) "
                           "VALUES('paper','auth-fixture',1000,1000);", OWNER, owner_file), "Seed")
        before = need_success(query("SELECT reserved_cash_aud,reservation_count "
                                    "FROM paper_ledger.balances;", OWNER, owner_file), "Balance")
        # Generate real project candidate evidence, not a fabricated digest.
        sys.path.insert(0, str(ROOT / "src"))
        from ai_quant.contracts import SpotInstrument
        from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
        from ai_quant.paper_workflow import FixtureRequest, _admit
        D = Decimal
        now = datetime.now(timezone.utc)
        scope = Scope("auth-fixture", Environment.PAPER)
        order = str(UUID(int=500))
        expiry = now + timedelta(seconds=60)
        req = FixtureRequest(
            Mandate.from_strings("0.6", "1000", "10", "1"),
            FinancialSnapshot(scope, D("1000"), D("1000"), D("0"), D("0"), now, True, False),
            SpotProposal("proposal", "group", scope, "TEST/AUD", D("2"), D("20"), D("18"),
                         D("1"), D("0.8"), now, expiry),
            SpotInstrument("synthetic-auth", "TEST", "AUD", 2, 2, D("0.01"), D("0.01"),
                           D("0.01"), D("10"), D("1")), "synthetic-auth", now, order, now)
        admitted = _admit(req)
        wire = admitted.intent_wire.decode("utf-8").replace("'", "''")
        digest = admitted.intent_digest
        actual_activate = ("SELECT paper_ledger.activate_mandate('paper','auth-fixture',1,"
                           "clock_timestamp()+interval '1 hour',0.6,1000,10,1)")
        actual_authorize = ("SELECT paper_ledger.authorize_intent('paper','auth-fixture','grant-01',"
                            f"'{order}','{digest}',1,1,clock_timestamp()+interval '30 minutes',41)")
        actual_consume = ("SELECT paper_ledger.consume_bound_authorization('paper','auth-fixture','grant-01',"
                          f"'{order}','{digest}',1,1,41,'{wire}')")
        attempts = (
            (RESEARCH, actual_activate), (RESEARCH, actual_authorize), (RESEARCH, actual_consume),
            (ADMITTER, actual_activate), (ADMITTER, actual_authorize), (ADMITTER, REVOKE),
            (ADMIN, actual_authorize), (ADMIN, actual_consume), (AUTHORIZER, actual_activate),
            (AUTHORIZER, actual_consume), (ADMITTER, CONSUME),
            (ADMITTER, actual_consume.replace("consume_bound_authorization(", "consume_bound_authorization_pre_risk(")),
            (ADMITTER, "SELECT * FROM paper_ledger.bound_risk_receipts"),
            (ADMITTER, actual_consume.replace("consume_bound_authorization(", "consume_bound_authorization_pre_recovery(")),
            (ADMITTER, "SELECT * FROM paper_ledger.recovery_journal"),
            (ADMITTER, "SELECT * FROM paper_ledger.risk_snapshots"),
            (ADMITTER, "SELECT paper_ledger.reserve('paper','auth-fixture','bypass',repeat('b',64),1)"),
            (ADMITTER, "UPDATE paper_ledger.sleeves SET reserved_cash_aud=0"),
            (RESEARCH, "SELECT * FROM paper_ledger.authorization_receipts"),
            (RESEARCH, f"SET ROLE {OWNER}"),
            (ADMITTER, f"SET ROLE {OWNER}"),
            (ADMITTER, f"SET ROLE {ADMIN}"),
            (ADMITTER, f"SET ROLE {MEMBERSHIP[ADMIN]}"),
            (ADMITTER, f"SET ROLE {MEMBERSHIP[AUTHORIZER]}"),
            (ADMITTER, f"SET ROLE {MEMBERSHIP[ADMITTER]}"),
            (ADMITTER, f"SET SESSION AUTHORIZATION {OWNER}"),
            (ADMITTER, f"GRANT {MEMBERSHIP[ADMIN]} TO {ADMITTER}"),
        )
        for login, statement in attempts:
            denied(query(statement + ";", login, files[login]), "42501", "Privilege check")
        require(need_success(query("SELECT reserved_cash_aud,reservation_count "
                                   "FROM paper_ledger.balances;", OWNER, owner_file),
                             "Balance check") == before == "0|0", "Denied attempts changed balances")
        require(need_success(query(
            "SELECT (SELECT count(*) FROM paper_ledger.mandates),"
            "(SELECT count(*) FROM paper_ledger.authorizations),"
            "(SELECT count(*) FROM paper_ledger.authorization_consumptions),"
            "(SELECT count(*) FROM paper_ledger.reservations);",
            OWNER, owner_file), "Empty authority check") == "0|0|0|0",
            "Denied attempts changed authority records")
        print(f"Privilege and escalation denials verified: {len(attempts)}")
        require(need_success(query(actual_activate + ";", ADMIN, files[ADMIN]), "Activation") == "1",
                "Mandate epoch mismatch")
        require(need_success(query(actual_authorize + ";", AUTHORIZER, files[AUTHORIZER]),
                             "Authorization") == "t", "Grant missing")
        require(need_success(query(actual_consume + ";", ADMITTER, files[ADMITTER]),
                             "Consumption") == "t", "Reservation missing")
        require(need_success(query(actual_consume + ";", ADMITTER, files[ADMITTER]),
                             "Exact retry") == "f", "Duplicate consumed")
        require(need_success(query("SELECT authorization_id,reservation_id,commitment_aud "
                                   "FROM paper_ledger.authorization_receipts;", ADMITTER,
                                   files[ADMITTER]), "Receipt") == f"grant-01|{order}|41",
                "Receipt mismatch")
        require(need_success(query("SELECT reserved_cash_aud,reservation_count "
                                   "FROM paper_ledger.balances;", OWNER, owner_file),
                             "Final balance") == "41|1", "Financial state mismatch")
        require(need_success(query(REVOKE + ";", ADMIN, files[ADMIN]), "Revocation") == "t",
                "Revocation missing")
        print("Authenticated mandate, grant, consumption, receipt, idempotency and revocation verified")
    finally:
        # Always remove plaintext fixture files, even if cluster shutdown fails.
        for path in credential_files:
            path.unlink(missing_ok=True)
        stopped = True
        if data.is_dir():
            status = run([bin_dir / "pg_ctl", "-D", data, "status"])
            if status.returncode == 0:
                stop = run([bin_dir / "pg_ctl", "-D", data, "-m", "fast", "-w", "stop"])
                stopped = stop.returncode == 0
            elif status.returncode not in (3, 4):
                stopped = False
        if stopped:
            shutil.rmtree(root)
        require(stopped, "Private fixture shutdown failed; data directory retained")
    print("Private cluster stopped; temporary fixture credentials removed")
    print("Production authentication and isolation remain unqualified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres", action="store_true",
                        help="explicitly run an isolated SCRAM PostgreSQL fixture")
    args = parser.parse_args()
    if not args.postgres:
        parser.error("explicit --postgres required")
    def interrupt(signum, _frame):
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    check_fixture()


if __name__ == "__main__":
    main()
