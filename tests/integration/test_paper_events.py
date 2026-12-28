"""Opt-in PostgreSQL inbox tests using the real v1 canonical wire codec."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import os
import selectors
import subprocess
from threading import Barrier
import time
import unittest
from uuid import uuid4

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.domain import Environment, Scope
from ai_quant.paper_event_replay import encode_event
from ai_quant.paper_lifecycle import FillEvent
from tests.integration import test_paper_postgres as reservation_tests


def quote(text):
    return "'" + text.replace("'", "''") + "'"


@unittest.skipUnless(os.environ.get("AI_QUANT_PAPER_TEST_ROOT"),
                     "Requires the isolated PostgreSQL harness")
class PaperEventInboxTests(unittest.TestCase):
    setUpClass = classmethod(reservation_tests.PaperPostgresTests.setUpClass.__func__)
    sql = classmethod(reservation_tests.PaperPostgresTests.sql.__func__)
    reservation = reservation_tests.PaperPostgresTests.reservation
    assert_rejected = reservation_tests.PaperPostgresTests.assert_rejected

    def setUp(self):
        reservation_tests.PaperPostgresTests.setUp(self)
        self.order = str(uuid4())
        self.scope = Scope(self.sleeve, Environment.PAPER)
        self.start = datetime(2025, 1, 1, tzinfo=timezone.utc)
        self.sql(self.reservation(self.order))

    def wire(self, sequence=1, *, identity=None, order=None, occurred=None,
             observed=None, scope=None):
        occurred = self.start + timedelta(seconds=sequence) if occurred is None else occurred
        observed = occurred if observed is None else observed
        event = FillEvent(identity or str(uuid4()), scope or self.scope, order or self.order,
                          sequence, occurred, str(uuid4()), Decimal("1"), Decimal("10"),
                          Decimal("0.1"))
        envelope, payload = encode_event(event, observed_at=observed)
        return envelope.to_dict(), payload

    def append(self, envelope, payload, *, order=None, environment="paper", envelope_text=None,
               payload_text=None, digest=None):
        envelope_text = canonical_json(envelope).decode() if envelope_text is None else envelope_text
        payload_text = canonical_json(payload).decode() if payload_text is None else payload_text
        digest = hashlib.sha256(envelope_text.encode()).hexdigest() if digest is None else digest
        args = (environment, self.sleeve, order or self.order, envelope_text, digest, payload_text)
        return f"SELECT paper_ledger.append_event({','.join(quote(arg) for arg in args)});"

    def state(self):
        return self.sql(f"""SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud,
                    remaining_capital_aud,reservation_count,settlement_count
                    FROM paper_ledger.balances WHERE sleeve_id='{self.sleeve}';""").stdout.strip()

    def inbox(self):
        return self.sql(f"""SELECT source_seq,event_id,envelope_digest,payload_digest,
                    envelope_json,payload_json FROM paper_ledger.event_inbox
                    WHERE sleeve_id='{self.sleeve}' AND reservation_id='{self.order}'
                    ORDER BY source_seq;""").stdout.splitlines()

    def revision(self):
        return self.sql(f"SELECT event_inbox_revision FROM paper_ledger.sleeves "
                        f"WHERE sleeve_id='{self.sleeve}';").stdout.strip()

    def test_ordered_wire_round_trip_and_retransmission(self):
        events = [self.wire(1), self.wire(2)]
        for envelope, payload in events:
            self.assertEqual(self.sql(self.append(envelope, payload)).stdout.strip(), "t")
        envelope, payload = events[0]
        self.assertEqual(self.sql(self.append(envelope, payload)).stdout.strip(), "f")
        expected = ["|".join((str(i), envelope["event_id"], canonical_hash(envelope),
                              canonical_hash(payload), canonical_json(envelope).decode(),
                              canonical_json(payload).decode()))
                    for i, (envelope, payload) in enumerate(events, 1)]
        self.assertEqual(self.inbox(), expected)
        self.assertEqual(self.revision(), "2")
        self.assertEqual(self.state(), "60|40|0|40|1|0")

    def test_conflicting_identity_sequence_gap_and_missing_reservation(self):
        envelope, payload = self.wire(1)
        self.sql(self.append(envelope, payload))
        self.assert_rejected(self.append(*self.wire(1, identity=envelope["event_id"])),
                             "conflicting event identity")
        self.assert_rejected(self.append(*self.wire(1)), "conflicting event sequence")
        self.assert_rejected(self.append(*self.wire(3)), "event sequence gap")
        other = str(uuid4())
        self.assert_rejected(self.append(*self.wire(1, order=other), order=other),
                             "unknown paper reservation")
        self.sql(self.reservation(other))
        self.assert_rejected(self.append(*self.wire(1, identity=envelope["event_id"], order=other),
                                        order=other), "conflicting event identity")
        self.assertEqual(len(self.inbox()), 1)
        self.assertEqual(self.revision(), "1")

    def test_hash_metadata_and_canonical_wire_requirements(self):
        envelope, payload = self.wire(1)
        self.assert_rejected(self.append(envelope, payload, digest="a" * 64), "envelope digest mismatch")
        changed = {**payload, "quantity": "2"}
        self.assert_rejected(self.append(envelope, changed), "payload digest mismatch")
        adapted = {**envelope, "payload_hash": canonical_hash({**payload, "sequence": 2})}
        self.assert_rejected(self.append(adapted, {**payload, "sequence": 2}), "payload metadata mismatch")
        self.assert_rejected(self.append(envelope, payload, envelope_text=canonical_json(envelope).decode()+" "),
                             "noncanonical event wire")
        duplicate = canonical_json(payload).decode()[:-1] + ',"sequence":1}'
        self.assert_rejected(self.append(envelope, payload, payload_text=duplicate),
                             "noncanonical event wire")
        self.assert_rejected(self.append({**envelope, "schema_version": 2}, payload), "invalid v1")
        self.assert_rejected(self.append(envelope, payload, environment="demo"), "paper only")
        self.assert_rejected(self.append(envelope, payload, order=str(uuid4())), "scope mismatch")
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.revision(), "0")
        self.assertEqual(self.state(), "60|40|0|40|1|0")

    def test_canonical_unicode_and_nested_payload_round_trip(self):
        envelope, payload = self.wire()
        # Inbox preserves opaque content, including supported nested metadata;
        # the reducer (not this storage layer) decides which fields it accepts.
        payload["opaque"] = {"é": ["a'\\b\n", True, None, -9223372036854775808],
                             "長": {"A": 9223372036854775807}}
        envelope["payload_hash"] = canonical_hash(payload)
        self.assertEqual(self.sql(self.append(envelope, payload)).stdout.strip(), "t")
        self.assertEqual(self.inbox()[0].split("|")[-1], canonical_json(payload).decode())

    def test_chronology_regression_and_zero_sequence(self):
        first = self.wire(1, observed=self.start + timedelta(seconds=5))
        self.sql(self.append(*first))
        self.assert_rejected(self.append(*self.wire(2, occurred=self.start,
                                  observed=self.start + timedelta(seconds=6))), "chronology regressed")
        self.assert_rejected(self.append(*self.wire(2)), "chronology regressed")
        envelope, payload = self.wire(2, observed=self.start + timedelta(seconds=6))
        bad_time = "2025-01-01T00:00:01.000000Z"
        changed = {**payload, "observed_at": bad_time}
        invalid = {**envelope, "observed_at": bad_time, "payload_hash": canonical_hash(changed)}
        self.assert_rejected(self.append(invalid, changed), "invalid event chronology")
        invalid = {**envelope, "source_seq": 0}
        self.assert_rejected(self.append(invalid, payload), "invalid event sequence")
        self.assertEqual(len(self.inbox()), 1)

    def test_duplicate_append_race(self):
        statement = self.append(*self.wire())
        barrier = Barrier(2)
        def append(_):
            barrier.wait(timeout=5)
            return self.sql(statement)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(append, range(2)))
        self.assertEqual(sorted(result.stdout.strip() for result in results), ["f", "t"])
        self.assertEqual(len(self.inbox()), 1)
        self.assertEqual(self.revision(), "1")

    def test_concurrent_contiguous_append_observes_lock(self):
        first = subprocess.Popen(self.psql, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, env=self.env)
        second = None
        appname = "event-contender-" + uuid4().hex
        try:
            first.stdin.write("BEGIN;" + self.append(*self.wire()) + "\n")
            first.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(first.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(5))
                self.assertEqual(first.stdout.readline().strip(), "t")
            second = subprocess.Popen(self.psql, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True,
                                      env={**self.env, "PGAPPNAME": appname})
            second.stdin.write(self.append(*self.wire(2)) + "\n")
            second.stdin.flush()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                waiting = self.sql(f"SELECT count(*) FROM pg_stat_activity WHERE "
                                   f"application_name='{appname}' AND wait_event_type='Lock';").stdout.strip()
                if waiting == "1":
                    break
                time.sleep(0.02)
            else:
                self.fail("second append did not wait on sleeve row")
            first.stdin.write("COMMIT;\n")
            first.stdin.flush()
            _, err = first.communicate(timeout=10)
            self.assertEqual(first.returncode, 0, err)
            out, err = second.communicate(timeout=10)
            self.assertEqual(second.returncode, 0, err)
            self.assertEqual(out.strip(), "t")
            self.assertEqual(self.revision(), "2")
            self.assertEqual(len(self.inbox()), 2)
        finally:
            for proc in (first, second):
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.communicate()

    def test_transaction_rollback_and_retrigger(self):
        statement = self.append(*self.wire())
        result = self.sql("BEGIN;" + statement + "SELECT 1/0; COMMIT;", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.revision(), "0")
        self.assertEqual(self.sql(statement).stdout.strip(), "t")
        self.assertEqual(self.revision(), "1")

    def test_event_insert_failure_rolls_back_revision(self):
        self.sql("""
            CREATE FUNCTION paper_ledger.fixture_fail_event_insert() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'fixture event insert failure';
            END;
            $$;
            CREATE TRIGGER fixture_fail_event_insert BEFORE INSERT ON paper_ledger.event_inbox
            FOR EACH ROW WHEN (NEW.event_id = '00000000-0000-0000-0000-000000000001')
            EXECUTE FUNCTION paper_ledger.fixture_fail_event_insert();
        """)
        statement = self.append(*self.wire(identity="00000000-0000-0000-0000-000000000001"))
        self.assert_rejected(statement, "fixture event insert failure")
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.revision(), "0")
        self.assertEqual(self.sql(self.append(*self.wire())).stdout.strip(), "t")

    def test_event_inbox_immutable_and_public_denied(self):
        statement = self.append(*self.wire())
        self.sql(statement)
        for command in ("UPDATE paper_ledger.event_inbox SET source_seq=2;",
                        "DELETE FROM paper_ledger.event_inbox;",
                        "TRUNCATE paper_ledger.event_inbox;"):
            self.assert_rejected(command, "immutable event inbox")
        identity = "research_" + uuid4().hex
        self.sql(f"CREATE ROLE {identity} NOLOGIN;")
        self.assert_rejected(f"SET ROLE {identity};" + statement, "permission denied")
        self.assertEqual(self.revision(), "1")

    def test_terminal_event_storage_does_not_release_then_replay_after_settlement(self):
        envelope, payload = self.wire()
        payload.update(kind="finalize", filled_quantity="1", fees_aud="0.1", cash_spent_aud="10.1")
        envelope["payload_hash"] = canonical_hash(payload)
        statement = self.append(envelope, payload)
        self.assertEqual(self.sql(statement).stdout.strip(), "t")
        self.assertEqual(self.state(), "60|40|0|40|1|0")
        self.sql(f"""SELECT paper_ledger.settle('paper','{self.sleeve}','{self.order}',
                    'settlement',repeat('b',64),'filled',10,0.1);""")
        self.assertEqual(self.sql(statement).stdout.strip(), "f")
        self.assert_rejected(self.append(*self.wire(2)), "already settled")
        self.assertEqual(self.revision(), "1")
        self.assertEqual(self.state(), "89.9|0|10.1|69.9|1|1")

    def test_competing_distinct_id_same_sequence_rejected(self):
        statements = [self.append(*self.wire()), self.append(*self.wire())]
        barrier = Barrier(2)
        def append(statement):
            barrier.wait(timeout=5)
            return self.sql(statement, check=False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(append, statements))
        self.assertEqual(sorted(r.returncode == 0 for r in results), [False, True])
        self.assertIn("conflicting event sequence", next(r.stderr for r in results if r.returncode))
        self.assertEqual(self.revision(), "1")

    def test_repeatable_read_append_stale_snapshot_fails_closed(self):
        proc = subprocess.Popen(self.psql, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=self.env)
        try:
            proc.stdin.write(f"BEGIN ISOLATION LEVEL REPEATABLE READ;"
                             f"SELECT event_inbox_revision FROM paper_ledger.sleeves "
                             f"WHERE sleeve_id='{self.sleeve}';\n")
            proc.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(5), "snapshot was not established")
                self.assertEqual(proc.stdout.readline().strip(), "0")
            self.sql(self.append(*self.wire()))
            proc.stdin.write(self.append(*self.wire(2)) + "COMMIT;\n")
            proc.stdin.flush()
            _, err = proc.communicate(timeout=10)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("could not serialize access", err)
            self.assertEqual(self.revision(), "1")
            self.assertEqual(len(self.inbox()), 1)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
