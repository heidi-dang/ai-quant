"""Opt-in PostgreSQL 16 integration tests; run via scripts/test_paper_postgres.sh."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import selectors
import stat
import subprocess
from threading import Barrier
import time
import unittest
from uuid import uuid4


@unittest.skipUnless(os.environ.get("AI_QUANT_PAPER_TEST_ROOT"),
                     "Requires the isolated PostgreSQL harness")
class PaperPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(os.environ["AI_QUANT_PAPER_TEST_ROOT"])
        if (not root.is_absolute() or not root.name.startswith("ai-quant-pg.")
                or root.stat().st_uid != os.getuid()
                or stat.S_IMODE(root.stat().st_mode) != 0o700
                or not (root / "data" / "PG_VERSION").is_file()
                or not (root / "socket" / ".s.PGSQL.5432").is_socket()):
            raise RuntimeError("Expected a private PostgreSQL test cluster")
        cls.psql = [os.environ["AI_QUANT_TEST_PSQL"], "-X", "-qAt",
                    "-v", "ON_ERROR_STOP=1", "-h", str(root / "socket"),
                    "-p", "5432", "-U", "paper_fixture", "-d", "postgres"]
        cls.env = {"PATH": os.defpath, "LC_ALL": "C"}

    @classmethod
    def sql(cls, statement, *, check=True):
        result = subprocess.run(cls.psql, input=statement, text=True,
                                capture_output=True, env=cls.env, timeout=20)
        if check and result.returncode:
            raise AssertionError(result.stderr)
        return result

    def setUp(self):
        self.sleeve = "fixture-" + uuid4().hex
        self.sql(f"""INSERT INTO paper_ledger.sleeves
                     (environment, sleeve_id, opening_cash_aud, capital_limit_aud)
                     VALUES ('paper', '{self.sleeve}', 100, 80);""")

    def reservation(self, identity="id-01", amount="40", *, environment="paper",
                    digest="a" * 64, sleeve=None):
        sleeve = self.sleeve if sleeve is None else sleeve
        return (f"SELECT paper_ledger.reserve('{environment}', '{sleeve}', "
                f"'{identity}', '{digest}', {amount});")

    def state(self, sleeve=None):
        sleeve = self.sleeve if sleeve is None else sleeve
        return self.sql(f"""SELECT available_cash_aud, reserved_cash_aud,
                            remaining_capital_aud, reservation_count
                     FROM paper_ledger.balances
                     WHERE sleeve_id = '{sleeve}' AND environment = 'paper';""").stdout.strip()

    def assert_rejected(self, statement, message):
        result = self.sql(statement, check=False)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(message, result.stderr)

    def test_exact_reservation_and_idempotent_replay(self):
        self.assertEqual(self.sql(self.reservation(amount="12.3456789012345678")).stdout.strip(),
                         "t")
        self.assertEqual(self.sql(self.reservation(amount="12.3456789012345678")).stdout.strip(),
                         "f")
        self.assertEqual(self.state(),
                         "87.6543210987654322|12.3456789012345678|67.6543210987654322|1")

    def test_conflicting_identity_rejected(self):
        self.sql(self.reservation())
        self.assert_rejected(self.reservation(amount="41"), "conflicting reservation")
        self.assert_rejected(self.reservation(digest="b" * 64), "conflicting reservation")
        self.assertEqual(self.state(), "60|40|40|1")

    def test_scope_and_environment(self):
        missing = self.reservation(sleeve="missing")
        self.assert_rejected(missing, "unknown paper sleeve")
        for environment in ("demo", "historical", "supervised_live", "autonomous_live", ""):
            with self.subTest(environment=environment):
                self.assert_rejected(self.reservation(environment=environment), "paper only")
        other = self.sleeve + "-other"
        self.sql(f"""INSERT INTO paper_ledger.sleeves
                     (environment, sleeve_id, opening_cash_aud, capital_limit_aud)
                     VALUES ('paper', '{other}', 22, 30);""")
        self.sql(self.reservation(amount="40"))
        self.sql(self.reservation(sleeve=other, amount="20"))
        self.assertEqual(self.state(), "60|40|40|1")
        self.assertEqual(self.state(other), "2|20|10|1")
        self.assert_rejected(self.reservation("second", "3", sleeve=other), "insufficient cash")

    def test_capital_and_cash_independent_limits(self):
        self.assert_rejected(self.reservation(amount="81"), "insufficient capital")
        self.sql(self.reservation(amount="80"))
        self.assert_rejected(self.reservation("second", "0.0000000000000001"),
                             "insufficient capital")
        self.assertEqual(self.state(), "20|80|0|1")

    def test_invalid_inputs(self):
        for amount in ("-1", "0", "'NaN'::numeric", "'Infinity'::numeric",
                       "'-Infinity'::numeric", "1.00000000000000001", "NULL", "1000000000001"):
            with self.subTest(amount=amount):
                self.assert_rejected(self.reservation(amount=amount), "invalid commitment")
        self.assert_rejected(self.reservation(identity=""), "invalid reservation identity")
        self.assert_rejected(self.reservation(digest="bad"), "invalid proposal digest")
        self.assertEqual(self.state(), "100|0|80|0")

    def test_transaction_rolls_back_on_error(self):
        result = self.sql("BEGIN;" + self.reservation() + "SELECT 1/0; COMMIT;", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("division by zero", result.stderr)
        self.assertEqual(self.state(), "100|0|80|0")
        self.assertEqual(self.sql(self.reservation()).stdout.strip(), "t")
        self.assertEqual(self.state(), "60|40|40|1")

    def test_concurrent_overspend(self):
        barrier = Barrier(2)
        def reserve(identity):
            barrier.wait(timeout=5)
            return self.sql(self.reservation(identity, "50"), check=False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, ("first", "second")))
        self.assertEqual(sorted(r.returncode == 0 for r in results), [False, True])
        self.assertIn("insufficient capital", next(r.stderr for r in results if r.returncode))
        self.assertEqual(self.state(), "50|50|30|1")

    def test_concurrent_identical_replay(self):
        barrier = Barrier(2)
        def reserve(_):
            barrier.wait(timeout=5)
            return self.sql(self.reservation())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, range(2)))
        self.assertEqual(sorted(r.stdout.strip() for r in results), ["f", "t"])
        self.assertEqual(self.state(), "60|40|40|1")

    def test_audit_immutable(self):
        self.sql(self.reservation())
        for command in (
            "UPDATE paper_ledger.reservations SET commitment_aud=1",
            "DELETE FROM paper_ledger.reservations",
            "TRUNCATE paper_ledger.reservations",
        ):
            self.assert_rejected(command + ";", "immutable reservation audit")
        self.assertEqual(self.state(), "60|40|40|1")

    def test_repeatable_read_stale_scope_fails_closed(self):
        # Hold an actual database snapshot, commit another session's reservation,
        # and attempt the stale admission. No scheduling assumption is needed.
        proc = subprocess.Popen(self.psql, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=self.env)
        try:
            proc.stdin.write(f"BEGIN ISOLATION LEVEL REPEATABLE READ;"
                             f"SELECT reserved_cash_aud FROM paper_ledger.balances "
                             f"WHERE sleeve_id = '{self.sleeve}';\n")
            proc.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(5), "snapshot was not established")
                self.assertEqual(proc.stdout.readline().strip(), "0")
            self.sql(self.reservation("winner", "50"))
            proc.stdin.write(self.reservation("stale", "50") + "COMMIT;\n")
            proc.stdin.flush()
            _, err = proc.communicate(timeout=10)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("could not serialize access", err)
            self.assertEqual(self.state(), "50|50|30|1")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_waiting_concurrent_reservation_uses_committed_balance(self):
        first = subprocess.Popen(self.psql, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, env=self.env)
        second = None
        appname = "contender-" + uuid4().hex
        try:
            first.stdin.write("BEGIN;" + self.reservation("first", "50") + "\n")
            first.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(first.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(5), "first reservation did not obtain lock")
                self.assertEqual(first.stdout.readline().strip(), "t")
            second = subprocess.Popen(self.psql, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True, env={**self.env, "PGAPPNAME": appname})
            second.stdin.write(self.reservation("second", "50") + "\n")
            second.stdin.flush()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                waiting = self.sql(f"SELECT count(*) FROM pg_stat_activity "
                                   f"WHERE application_name = '{appname}' "
                                   f"AND wait_event_type = 'Lock';").stdout.strip()
                if waiting == "1":
                    break
                time.sleep(0.02)
            else:
                self.fail("second session never waited on the scope lock")
            first.stdin.write("COMMIT;\n")
            first.stdin.flush()
            _, err = first.communicate(timeout=10)
            self.assertEqual(first.returncode, 0, err)
            _, err = second.communicate(timeout=10)
            self.assertNotEqual(second.returncode, 0)
            self.assertIn("insufficient capital", err)
            self.assertEqual(self.state(), "50|50|30|1")
        finally:
            for proc in (first, second):
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.communicate()

    def test_unprivileged_role_has_no_mutation_capability(self):
        identity = "research_" + uuid4().hex
        self.sql(f"CREATE ROLE {identity} NOLOGIN;")
        self.assert_rejected(f"SET ROLE {identity};" + self.reservation(),
                             "permission denied")
        self.assert_rejected(f"SET ROLE {identity}; UPDATE paper_ledger.sleeves "
                             "SET reserved_cash_aud=0;", "permission denied")
        self.assertEqual(self.state(), "100|0|80|0")

    def test_audit_insert_failure_rolls_back_cash_debit(self):
        self.sql("""
            CREATE FUNCTION paper_ledger.fixture_fail_insert() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'fixture insert failure';
            END;
            $$;
            CREATE TRIGGER fixture_fail_insert
            BEFORE INSERT ON paper_ledger.reservations
            FOR EACH ROW WHEN (NEW.reservation_id = 'fail-before-insert')
            EXECUTE FUNCTION paper_ledger.fixture_fail_insert();
        """)
        self.assert_rejected(self.reservation("fail-before-insert"),
                             "fixture insert failure")
        self.assertEqual(self.state(), "100|0|80|0")
        self.sql(self.reservation())
        self.assertEqual(self.state(), "60|40|40|1")
