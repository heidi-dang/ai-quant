"""Opt-in settlement integration tests for the private PostgreSQL 16 cluster."""
from concurrent.futures import ThreadPoolExecutor
import os
import selectors
import subprocess
from threading import Barrier
import time
import unittest
from uuid import uuid4

from tests.integration import test_paper_postgres as reservation_tests


@unittest.skipUnless(os.environ.get("AI_QUANT_PAPER_TEST_ROOT"),
                     "Requires the isolated PostgreSQL harness")
class PaperSettlementTests(unittest.TestCase):
    setUpClass = classmethod(reservation_tests.PaperPostgresTests.setUpClass.__func__)
    sql = classmethod(reservation_tests.PaperPostgresTests.sql.__func__)
    setUp = reservation_tests.PaperPostgresTests.setUp
    reservation = reservation_tests.PaperPostgresTests.reservation
    assert_rejected = reservation_tests.PaperPostgresTests.assert_rejected

    def settlement(self, reservation="id-01", settlement="terminal-01",
                   digest="b" * 64, status="filled", spend="25", fee="2",
                   *, environment="paper", sleeve=None):
        sleeve = self.sleeve if sleeve is None else sleeve
        return (f"SELECT paper_ledger.settle('{environment}', '{sleeve}', "
                f"'{reservation}', '{settlement}', '{digest}', '{status}', {spend}, {fee});")

    def state(self):
        return self.sql(f"""SELECT available_cash_aud, reserved_cash_aud,
                     consumed_cash_aud, remaining_capital_aud, reservation_count,
                     open_reservation_count, settlement_count, total_committed_capital_aud
                     FROM paper_ledger.balances WHERE sleeve_id = '{self.sleeve}';""").stdout.strip()

    def test_settlement_preserves_spent_capital_and_balances_journal(self):
        self.sql(self.reservation(amount="40"))
        self.assertEqual(self.sql(self.settlement()).stdout.strip(), "t")
        self.assertEqual(self.state(), "73|0|27|53|1|0|1|27")
        self.assertEqual(self.sql(self.settlement()).stdout.strip(), "f")
        self.assertEqual(self.state(), "73|0|27|53|1|0|1|27")
        self.assertEqual(self.sql(f"""SELECT account_code, debit_aud, credit_aud
            FROM paper_ledger.settlement_journal
            WHERE sleeve_id = '{self.sleeve}' ORDER BY account_code;""").stdout.splitlines(),
                         ["acquired_cost|25|0", "cash|0|27", "fee_expense|2|0"])
        self.assertEqual(self.sql(f"""SELECT sum(debit_aud), sum(credit_aud)
            FROM paper_ledger.settlement_journal
            WHERE sleeve_id = '{self.sleeve}';""").stdout.strip(), "27|27")
        self.assertEqual(self.sql(f"""SELECT commitment_aud, released_cash_aud
            FROM paper_ledger.settlements WHERE sleeve_id = '{self.sleeve}';""").stdout.strip(), "40|13")
        self.assert_rejected(self.reservation("second", "54"), "insufficient capital")
        self.sql(self.reservation("second", "53"))
        self.assertEqual(self.state(), "20|53|27|0|2|1|1|80")

    def test_exact_fractional_terminal_settlement(self):
        self.sql(self.reservation(amount="3.0000000000000000"))
        self.sql(self.settlement(spend="1.2345678901234567", fee="0.0000000000000001"))
        self.assertEqual(self.state(),
                         "98.7654321098765432|0.0000000000000000|1.2345678901234568|78.7654321098765432|1|0|1|1.2345678901234568")

    def test_confirmed_cancellation_and_rejection_release_only_unused(self):
        self.sql(self.reservation(amount="40"))
        self.sql(self.settlement(status="cancelled", spend="5", fee="1"))
        self.assertEqual(self.state(), "94|0|6|74|1|0|1|6")
        self.sql(self.reservation("second", "50"))
        self.sql(self.settlement("second", "terminal-02", "c" * 64,
                                 status="rejected", spend="0", fee="0"))
        self.assertEqual(self.state(), "94|0|6|74|2|0|2|6")
        self.assertEqual(self.sql(f"""SELECT count(*) FROM paper_ledger.settlement_journal
            WHERE sleeve_id = '{self.sleeve}' AND settlement_id = 'terminal-02';""").stdout.strip(), "0")

    def test_conflicting_identity_and_duplicate_evidence_rejected(self):
        self.sql(self.reservation())
        self.sql(self.settlement())
        self.assert_rejected(self.settlement(spend="26"), "conflicting settlement")
        self.assert_rejected(self.settlement(settlement="other"), "conflicting settlement")
        self.assert_rejected(self.settlement(digest="c" * 64), "conflicting settlement")
        self.sql(self.reservation("second", "20"))
        self.assert_rejected(self.settlement("second", "terminal-02", spend="10"),
                             "conflicting settlement evidence")
        self.assert_rejected(self.settlement("second", spend="10"), "conflicting settlement")
        self.assertEqual(self.state(), "53|20|27|33|2|1|1|47")

    def test_invalid_or_unknown_terminal_evidence_never_releases(self):
        self.sql(self.reservation())
        cases = [
            (dict(status="unknown"), "invalid terminal status"),
            (dict(status="open"), "invalid terminal status"),
            (dict(status="filled", spend="0"), "invalid terminal amounts"),
            (dict(status="rejected"), "invalid terminal amounts"),
            (dict(digest="missing"), "invalid terminal evidence digest"),
            (dict(spend="39", fee="2"), "settlement exceeds reservation"),
            (dict(spend="-1"), "invalid settlement amount"),
            (dict(fee="'NaN'::numeric"), "invalid settlement amount"),
            (dict(spend="1.00000000000000001"), "invalid settlement amount"),
            (dict(reservation="unknown"), "unknown paper reservation"),
            (dict(environment="demo"), "paper only"),
            (dict(sleeve="missing"), "unknown paper sleeve"),
        ]
        for kwargs, message in cases:
            with self.subTest(kwargs=kwargs):
                self.assert_rejected(self.settlement(**kwargs), message)
        self.assertEqual(self.state(), "60|40|0|40|1|1|0|40")

    def test_duplicate_original_reservation_after_settlement_never_reopens(self):
        self.sql(self.reservation())
        self.sql(self.settlement())
        self.assertEqual(self.sql(self.reservation()).stdout.strip(), "f")
        self.assertEqual(self.state(), "73|0|27|53|1|0|1|27")

    def test_concurrent_settlement_replay_is_atomic(self):
        self.sql(self.reservation())
        barrier = Barrier(2)
        def settle(_):
            barrier.wait(timeout=5)
            return self.sql(self.settlement())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(settle, range(2)))
        self.assertEqual(sorted(r.stdout.strip() for r in results), ["f", "t"])
        self.assertEqual(self.state(), "73|0|27|53|1|0|1|27")

    def test_concurrent_reserve_waits_for_terminal_release(self):
        self.sql(self.reservation(amount="70"))
        first = subprocess.Popen(self.psql, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, env=self.env)
        second = None
        appname = "settlement-contender-" + uuid4().hex
        try:
            first.stdin.write("BEGIN;" + self.settlement(spend="60", fee="5") + "\n")
            first.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(first.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(5))
                self.assertEqual(first.stdout.readline().strip(), "t")
            second = subprocess.Popen(self.psql, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True, env={**self.env, "PGAPPNAME": appname})
            second.stdin.write(self.reservation("second", "15") + "\n")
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
                self.fail("reservation never waited for settlement scope lock")
            first.stdin.write("COMMIT;\n")
            first.stdin.flush()
            _, err = first.communicate(timeout=10)
            self.assertEqual(first.returncode, 0, err)
            out, err = second.communicate(timeout=10)
            self.assertEqual(second.returncode, 0, err)
            self.assertEqual(out.strip(), "t")
            self.assertEqual(self.state(), "20|15|65|0|2|1|1|80")
        finally:
            for proc in (first, second):
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.communicate()

    def test_failed_settlement_journal_insert_rolls_back(self):
        self.sql(self.reservation())
        self.sql("""
            CREATE FUNCTION paper_ledger.fixture_fail_settlement() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'fixture settlement failure';
            END;
            $$;
            CREATE TRIGGER fixture_fail_settlement
            BEFORE INSERT ON paper_ledger.settlements
            FOR EACH ROW WHEN (NEW.settlement_id = 'fail-before-insert')
            EXECUTE FUNCTION paper_ledger.fixture_fail_settlement();
        """)
        self.assert_rejected(self.settlement(settlement="fail-before-insert"),
                             "fixture settlement failure")
        self.assertEqual(self.state(), "60|40|0|40|1|1|0|40")
        self.assertEqual(self.sql(self.settlement()).stdout.strip(), "t")

    def test_outer_transaction_failure_rolls_back(self):
        self.sql(self.reservation())
        result = self.sql("BEGIN;" + self.settlement() + "SELECT 1/0; COMMIT;", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.state(), "60|40|0|40|1|1|0|40")
        self.assertEqual(self.sql(self.settlement()).stdout.strip(), "t")

    def test_terminal_evidence_immutable_and_public_denied(self):
        self.sql(self.reservation())
        self.sql(self.settlement())
        for statement in (
            "UPDATE paper_ledger.settlements SET spend_aud=0;",
            "DELETE FROM paper_ledger.settlements;",
            "TRUNCATE paper_ledger.settlements;",
        ):
            self.assert_rejected(statement, "immutable settlement audit")
        identity = "research_" + uuid4().hex
        self.sql(f"CREATE ROLE {identity} NOLOGIN;")
        self.assert_rejected(f"SET ROLE {identity};" + self.settlement(), "permission denied")
        self.assertEqual(self.state(), "73|0|27|53|1|0|1|27")

    def test_reservation_audit_stays_immutable_after_migration(self):
        self.sql(self.reservation())
        self.assert_rejected("UPDATE paper_ledger.reservations SET commitment_aud=1;",
                             "immutable reservation audit")
        self.assert_rejected("DELETE FROM paper_ledger.reservations;",
                             "immutable reservation audit")
        self.assert_rejected("TRUNCATE paper_ledger.reservations;",
                             "cannot truncate a table referenced")
        self.assert_rejected("TRUNCATE paper_ledger.reservations CASCADE;",
                             "immutable reservation audit")
        self.assertEqual(self.state(), "60|40|0|40|1|1|0|40")

    def test_preexisting_reservation_survives_upgrade_and_can_settle(self):
        sleeve = "migration-existing"
        state = self.sql(f"""SELECT available_cash_aud, reserved_cash_aud,
                   consumed_cash_aud, remaining_capital_aud
                   FROM paper_ledger.balances WHERE sleeve_id='{sleeve}';""")
        self.assertEqual(state.stdout.strip(), "60|40|0|40")
        self.assertEqual(self.sql(self.reservation("before-upgrade", sleeve=sleeve)).stdout.strip(), "f")
        self.assertEqual(self.sql(self.settlement("before-upgrade", sleeve=sleeve)).stdout.strip(), "t")
        state = self.sql(f"""SELECT available_cash_aud, reserved_cash_aud,
                   consumed_cash_aud, remaining_capital_aud
                   FROM paper_ledger.balances WHERE sleeve_id='{sleeve}';""")
        self.assertEqual(state.stdout.strip(), "73|0|27|53")
