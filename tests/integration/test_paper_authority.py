"""Opt-in private PostgreSQL tests for immutable paper authorization."""
from concurrent.futures import ThreadPoolExecutor
import os
import selectors
import subprocess
from threading import Barrier
import time
import unittest
from uuid import uuid4

from tests.integration import test_paper_postgres as reservation_tests


ADMIN = "ai_quant_paper_mandate_admin"
AUTHORIZER = "ai_quant_paper_authorizer"
ADMITTER = "ai_quant_paper_admitter"


@unittest.skipUnless(os.environ.get("AI_QUANT_PAPER_TEST_ROOT"),
                     "Requires the isolated PostgreSQL harness")
class PaperAuthorityTests(unittest.TestCase):
    setUpClass = classmethod(reservation_tests.PaperPostgresTests.setUpClass.__func__)
    sql = classmethod(reservation_tests.PaperPostgresTests.sql.__func__)
    reservation = reservation_tests.PaperPostgresTests.reservation
    assert_rejected = reservation_tests.PaperPostgresTests.assert_rejected

    def setUp(self):
        reservation_tests.PaperPostgresTests.setUp(self)
        self.expiry = self.sql("SELECT clock_timestamp()+interval '1 hour';").stdout.strip()
        self.grant_expiry = self.sql("SELECT clock_timestamp()+interval '30 minutes';").stdout.strip()

    def activate(self, version=1, capital="60", p_min="0.6", notional="10", loss="1",
                 expiry=None, *, environment="paper", role=ADMIN):
        return (f"SET ROLE {role}; SELECT paper_ledger.activate_mandate('{environment}',"
                f"'{self.sleeve}',{version},'{expiry or self.expiry}',{p_min},{capital},{notional},{loss});")

    def authorize(self, identity="auth-01", reservation="order-01", digest="a"*64,
                  version=1, epoch=1, amount="40", expiry=None, *, role=AUTHORIZER):
        expiry_arg = f"'{expiry or self.grant_expiry}'"
        return (f"SET ROLE {role}; SELECT paper_ledger.authorize_intent('paper','{self.sleeve}',"
                f"'{identity}','{reservation}','{digest}',{version},{epoch},{expiry_arg},{amount});")

    def consume(self, identity="auth-01", reservation="order-01", digest="a"*64,
                version=1, epoch=1, amount="40", *, role=ADMITTER):
        return (f"SET ROLE {role}; SELECT paper_ledger.consume_authorization('paper','{self.sleeve}',"
                f"'{identity}','{reservation}','{digest}',{version},{epoch},{amount});")

    def revoke(self, version=1, epoch=1, *, role=ADMIN):
        return (f"SET ROLE {role}; SELECT paper_ledger.revoke_mandate('paper','{self.sleeve}',"
                f"{version},{epoch});")

    def state(self):
        return self.sql(f"""SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud,
                    remaining_capital_aud,reservation_count
                    FROM paper_ledger.balances WHERE sleeve_id='{self.sleeve}';""").stdout.strip()

    def authority(self):
        return self.sql(f"SELECT version,epoch,active FROM paper_ledger.authority_state "
                        f"WHERE sleeve_id='{self.sleeve}';").stdout.strip()

    def receipts(self):
        return self.sql(f"""SET ROLE {ADMITTER}; SELECT authorization_id,reservation_id,intent_digest,
                    mandate_version,epoch,commitment_aud
                    FROM paper_ledger.authorization_receipts WHERE sleeve_id='{self.sleeve}'
                    ORDER BY authorization_id;""").stdout.splitlines()

    def revision(self):
        return self.sql(f"SELECT authority_revision FROM paper_ledger.sleeves "
                        f"WHERE sleeve_id='{self.sleeve}';").stdout.strip()

    def prepare(self):
        self.assertEqual(self.sql(self.activate()).stdout.strip(), "1")
        self.assertEqual(self.sql(self.authorize()).stdout.strip(), "t")

    def test_binding_and_exact_historical_receipt(self):
        self.prepare()
        self.assertEqual(self.sql(self.activate()).stdout.strip(), "1")
        self.assertEqual(self.sql(self.authorize()).stdout.strip(), "f")
        for params in (dict(reservation="other"), dict(digest="b"*64), dict(amount="39"),
                       dict(version=2), dict(epoch=2)):
            with self.subTest(params=params):
                self.assert_rejected(self.consume(**params), "conflicting authorization binding")
        self.assertEqual(self.state(), "100|0|0|80|0")
        self.assertEqual(self.sql(self.consume()).stdout.strip(), "t")
        self.assertEqual(self.receipts(), [f"auth-01|order-01|{'a'*64}|1|1|40"])
        self.assertEqual(self.state(), "60|40|0|40|1")
        self.assertEqual(self.sql(self.consume()).stdout.strip(), "f")
        self.assertEqual(self.revision(), "3")
        self.assertEqual(self.sql(self.revoke()).stdout.strip(), "t")
        self.assertEqual(self.sql(self.consume()).stdout.strip(), "f")
        self.assertEqual(self.state(), "60|40|0|40|1")

    def test_revocation_and_new_version_never_reactivate_stale_grant(self):
        self.prepare()
        self.assertEqual(self.sql(self.revoke()).stdout.strip(), "t")
        self.assertEqual(self.sql(self.revoke()).stdout.strip(), "f")
        self.assertEqual(self.authority(), "1|2|f")
        self.assertEqual(self.sql(self.activate()).stdout.strip(), "1")
        self.assertEqual(self.authority(), "1|2|f")
        self.assert_rejected(self.consume(), "stale or inactive")
        self.assert_rejected(self.authorize(identity="new"), "stale or inactive")
        self.assertEqual(self.sql(self.activate(version=2)).stdout.strip(), "3")
        self.assertEqual(self.authority(), "2|3|t")
        self.assertEqual(self.sql(self.revoke()).stdout.strip(), "f")
        self.assertEqual(self.authority(), "2|3|t")
        self.assert_rejected(self.consume(), "stale or inactive")
        self.sql(self.authorize(identity="new", version=2, epoch=3))
        self.assertEqual(self.sql(self.consume(identity="new", version=2, epoch=3)).stdout.strip(), "t")

    def test_activation_replacement_invalidates_old_grant(self):
        self.prepare()
        self.assertEqual(self.sql(self.activate(version=2)).stdout.strip(), "2")
        self.assert_rejected(self.consume(), "stale or inactive")
        self.assertEqual(self.authority(), "2|2|t")
        self.assertEqual(self.state(), "100|0|0|80|0")

    def test_mandate_bounds_conflicting_versions_and_role_permissions(self):
        for params in (dict(p_min="1.1"), dict(p_min="'NaN'"), dict(p_min="0.000000001"),
                       dict(capital="81"), dict(capital="'Infinity'"), dict(capital="0"),
                       dict(notional="101"), dict(loss="0"), dict(loss="0.000000001")):
            with self.subTest(params=params):
                self.assert_rejected(self.activate(**params), "invalid paper mandate")
        self.assert_rejected(self.activate(environment="demo"), "paper only")
        self.assert_rejected(self.activate(version=2), "mandate version gap")
        self.assert_rejected(self.activate(role=AUTHORIZER), "permission denied")
        self.sql(self.activate())
        self.assert_rejected(self.activate(capital="50"), "conflicting mandate version")
        self.assert_rejected(self.authorize(role=ADMITTER), "permission denied")
        self.assert_rejected(self.consume(role=AUTHORIZER), "permission denied")
        self.assert_rejected(self.revoke(role=ADMITTER), "permission denied")
        for role in (ADMIN, AUTHORIZER, ADMITTER):
            with self.subTest(role=role):
                self.assert_rejected(f"SET ROLE {role};" + self.reservation(), "permission denied")
                self.assert_rejected(f"SET ROLE {role}; UPDATE paper_ledger.sleeves SET reserved_cash_aud=0;",
                                     "permission denied")
                self.assert_rejected(f"SET ROLE {role}; SELECT paper_ledger.current_mandate('paper',"
                                     f"'{self.sleeve}',1,1);", "permission denied")

    def test_expired_or_outside_mandate_expiry_rejected(self):
        self.sql(self.activate())
        self.assert_rejected(self.authorize(expiry=self.sql(
            "SELECT clock_timestamp()-interval '1 second';").stdout.strip()), "invalid authorization expiry")
        self.assert_rejected(self.authorize(expiry=self.sql(
            "SELECT clock_timestamp()+interval '2 hours';").stdout.strip()), "invalid authorization expiry")
        # Single session issues a short grant, waits on the database clock, then
        # verifies consumption fails. The data remains synthetic and local.
        statement = (f"SET ROLE {AUTHORIZER}; SELECT paper_ledger.authorize_intent('paper',"
                     f"'{self.sleeve}','short','order-01','{'a'*64}',1,1,"
                     "clock_timestamp()+interval '0.5 seconds',40); SELECT pg_sleep(0.6);")
        self.sql(statement)
        self.assert_rejected(self.consume(identity="short"), "paper authorization expired")
        self.assertEqual(self.state(), "100|0|0|80|0")

    def test_expired_mandate_rejected(self):
        self.sql(f"SET ROLE {ADMIN}; SELECT paper_ledger.activate_mandate('paper','{self.sleeve}',1,"
                 "clock_timestamp()+interval '0.5 seconds',0.6,60,10,1); SELECT pg_sleep(0.6);")
        self.assert_rejected(self.authorize(), "paper mandate expired")
        self.assertEqual(self.state(), "100|0|0|80|0")

    def test_grant_conflict_and_capital_after_prior_settlement(self):
        self.prepare()
        self.assert_rejected(self.authorize(amount="39"), "conflicting authorization identity")
        self.assert_rejected(self.authorize(identity="over", amount="61"), "exceeds mandate capital")
        self.sql(self.consume())
        self.sql(f"SELECT paper_ledger.settle('paper','{self.sleeve}','order-01',"
                 "'terminal',repeat('b',64),'filled',25,2);")
        self.sql(self.authorize(identity="auth-02", reservation="order-02", amount="34", digest="b"*64))
        self.assert_rejected(self.consume(identity="auth-02", reservation="order-02", amount="34", digest="b"*64),
                             "insufficient mandate capital")
        self.sql(self.authorize(identity="auth-03", reservation="order-03", amount="33", digest="c"*64))
        self.sql(self.consume(identity="auth-03", reservation="order-03", amount="33", digest="c"*64))
        self.assertEqual(self.state(), "40|33|27|20|2")

    def test_legacy_reservation_cannot_be_laundered_as_authorized_receipt(self):
        self.sql(self.activate(capital="80"))
        self.sql(self.authorize())
        self.sql(self.reservation("order-01", "40"))
        self.assert_rejected(self.consume(), "reservation already exists without matching consumption")
        self.assertEqual(self.receipts(), [])
        self.assert_rejected(self.authorize(identity="second"), "reservation already exists")
        self.assertEqual(self.state(), "60|40|0|40|1")

    def test_competing_consumptions_cannot_spend_twice(self):
        self.prepare()
        barrier = Barrier(2)
        def consume(_):
            barrier.wait(timeout=5)
            return self.sql(self.consume())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(consume, range(2)))
        self.assertEqual(sorted(result.stdout.strip() for result in results), ["f", "t"])
        self.assertEqual(len(self.receipts()), 1)
        self.assertEqual(self.state(), "60|40|0|40|1")

    def test_competing_authorizations_respect_aggregate_capital(self):
        self.prepare()
        self.sql(self.authorize(identity="auth-02", reservation="order-02", digest="b"*64))
        barrier = Barrier(2)
        def consume(statement):
            barrier.wait(timeout=5)
            return self.sql(statement, check=False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(consume, (self.consume(),
                    self.consume(identity="auth-02", reservation="order-02", digest="b"*64))))
        self.assertEqual(sorted(r.returncode == 0 for r in results), [False, True])
        self.assertIn("insufficient mandate capital", next(r.stderr for r in results if r.returncode))
        self.assertEqual(len(self.receipts()), 1)
        self.assertEqual(self.state(), "60|40|0|40|1")

    def race_with_lock(self, first_statement, second_statement):
        first = subprocess.Popen(self.psql, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, env=self.env)
        second = None
        appname = "authority-contender-" + uuid4().hex
        try:
            first.stdin.write("BEGIN;" + first_statement + "\n")
            first.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(first.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(5))
                self.assertEqual(first.stdout.readline().strip(), "t")
            second = subprocess.Popen(self.psql, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True,
                                      env={**self.env, "PGAPPNAME": appname})
            second.stdin.write(second_statement + "\n")
            second.stdin.flush()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                waiting = self.sql(f"SELECT count(*) FROM pg_stat_activity WHERE "
                                   f"application_name='{appname}' AND wait_event_type='Lock';").stdout.strip()
                if waiting == "1":
                    break
                time.sleep(0.02)
            else:
                self.fail("second authority operation did not wait on sleeve lock")
            first.stdin.write("COMMIT;\n")
            first.stdin.flush()
            _, err = first.communicate(timeout=10)
            self.assertEqual(first.returncode, 0, err)
            out, err = second.communicate(timeout=10)
            return second.returncode,out.strip(),err
        finally:
            for proc in (first, second):
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.communicate()

    def test_revoke_wins_before_waiting_consumption(self):
        self.prepare()
        code, _, err = self.race_with_lock(self.revoke(), self.consume())
        self.assertNotEqual(code, 0)
        self.assertIn("stale or inactive paper mandate", err)
        self.assertEqual(self.state(), "100|0|0|80|0")
        self.assertEqual(self.receipts(), [])

    def test_consumption_wins_then_waiting_revocation(self):
        self.prepare()
        self.sql(self.authorize(identity="second", reservation="order-02", amount="10", digest="b"*64))
        code, out, err = self.race_with_lock(self.consume(), self.revoke())
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "t")
        self.assertEqual(self.state(), "60|40|0|40|1")
        self.assertEqual(self.authority(), "1|2|f")
        self.assert_rejected(self.consume(identity="second", reservation="order-02", amount="10", digest="b"*64),
                             "stale or inactive")

    def test_receipt_insert_failure_and_outer_rollback(self):
        self.prepare()
        result = self.sql("BEGIN;" + self.consume() + "SELECT 1/0; COMMIT;", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.state(), "100|0|0|80|0")
        self.assertEqual(self.revision(), "2")
        self.sql("""
            CREATE FUNCTION paper_ledger.fixture_fail_consumption() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'fixture consumption insert failure';
            END;
            $$;
            CREATE TRIGGER fixture_fail_consumption
            BEFORE INSERT ON paper_ledger.authorization_consumptions
            FOR EACH ROW WHEN (NEW.authorization_id = 'bad')
            EXECUTE FUNCTION paper_ledger.fixture_fail_consumption();
        """)
        self.sql(self.authorize(identity="bad", reservation="bad-order"))
        self.assert_rejected(self.consume(identity="bad", reservation="bad-order"),
                             "fixture consumption insert failure")
        self.assertEqual(self.state(), "100|0|0|80|0")
        self.assertEqual(self.receipts(), [])
        self.assertEqual(self.sql(self.consume()).stdout.strip(), "t")

    def test_immutable_authority_audit(self):
        self.prepare()
        self.sql(self.consume())
        self.sql(self.revoke())
        for table in ("mandates", "authorizations", "authorization_consumptions", "mandate_revocations"):
            self.assert_rejected(f"DELETE FROM paper_ledger.{table};", "immutable paper authority audit")
            self.assert_rejected(f"UPDATE paper_ledger.{table} SET sleeve_id='other';",
                                 "immutable paper authority audit")
        self.assert_rejected("TRUNCATE paper_ledger.authorization_consumptions;",
                             "immutable paper authority audit")
        self.assertEqual(len(self.receipts()), 1)

    def test_expiry_during_reservation_write_rolls_back(self):
        self.sql(self.activate())
        self.sql("""
            CREATE FUNCTION paper_ledger.fixture_delay_authorized_reservation() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM pg_sleep(0.7);
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER fixture_delay_authorized_reservation
            BEFORE INSERT ON paper_ledger.reservations
            FOR EACH ROW WHEN (NEW.reservation_id = 'slow-authorized')
            EXECUTE FUNCTION paper_ledger.fixture_delay_authorized_reservation();
        """)
        self.sql(f"SET ROLE {AUTHORIZER}; SELECT paper_ledger.authorize_intent('paper',"
                 f"'{self.sleeve}','slow','slow-authorized','{'a'*64}',1,1,"
                 "clock_timestamp()+interval '0.5 seconds',40);")
        self.assert_rejected(self.consume(identity="slow",reservation="slow-authorized"),
                             "paper authorization expired during admission")
        self.assertEqual(self.state(), "100|0|0|80|0")
        self.assertEqual(self.receipts(), [])

    def test_distinct_authorizations_cannot_consume_same_reservation(self):
        self.sql(self.activate(capital="80"))
        self.sql(self.authorize())
        self.sql(self.authorize(identity="second"))
        self.sql(self.consume())
        self.assert_rejected(self.consume(identity="second"), "paper intent digest already consumed")
        self.assertEqual(len(self.receipts()), 1)
        self.assertEqual(self.state(), "60|40|0|40|1")

    def test_consumed_digest_cannot_be_rebound_to_another_reservation(self):
        self.sql(self.activate(capital="80"))
        self.sql(self.authorize())
        self.sql(self.authorize(identity="alias",reservation="order-alias"))
        self.assertEqual(self.sql(self.consume()).stdout.strip(), "t")
        self.assert_rejected(self.consume(identity="alias",reservation="order-alias"),
                             "paper intent digest already consumed")
        self.assert_rejected(self.authorize(identity="late-alias",reservation="order-late"),
                             "paper intent digest already consumed")
        self.assertEqual(self.sql(self.consume()).stdout.strip(), "f")
        self.assertEqual(len(self.receipts()), 1)
        self.assertEqual(self.state(), "60|40|0|40|1")
