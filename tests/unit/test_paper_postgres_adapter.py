from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.paper_postgres import PaperPostgresFixtureStore

D = Decimal
SCOPE = Scope("fixture", Environment.PAPER)
PROPOSAL = "a" * 64
EVIDENCE = "b" * 64


def connection():
    connection = MagicMock()
    connection.info = SimpleNamespace(host="/tmp/private-socket", hostaddr="",
                                      dbname="ai_quant_paper_fixture", user="paper_fixture")
    connection.autocommit = True
    cursor = connection.cursor.return_value.__enter__.return_value
    return connection, cursor


class PaperPostgresAdapterTests(unittest.TestCase):
    def test_connection_must_be_explicit_fixture_only(self):
        for attribute, value in (("host", "127.0.0.1"), ("hostaddr", "127.0.0.1"),
                                 ("dbname", "real_account"), ("user", "postgres")):
            conn, _ = connection()
            setattr(conn.info, attribute, value)
            with self.subTest(attribute=attribute), self.assertRaises(ValueError):
                PaperPostgresFixtureStore(conn)
        conn, _ = connection()
        conn.autocommit = False
        with self.assertRaises(ValueError):
            PaperPostgresFixtureStore(conn)

    def test_reserve_uses_explicit_transaction_and_bound_parameters(self):
        conn, cursor = connection()
        cursor.fetchone.return_value = (True,)
        self.assertTrue(PaperPostgresFixtureStore(conn).reserve(SCOPE, "id", PROPOSAL, D("100")))
        conn.transaction.assert_called_once()
        cursor.execute.assert_called_once_with(
            "SELECT paper_ledger.reserve(%s,%s,%s,%s,%s)",
            ("paper", "fixture", "id", PROPOSAL, D("100")),
        )

    def test_nonpaper_and_malformed_parameters_never_execute(self):
        conn, cursor = connection()
        store = PaperPostgresFixtureStore(conn)
        for scope, identifier, digest, amount in (
            (Scope("fixture", Environment.DEMO), "id", PROPOSAL, D("1")),
            (SCOPE, "bad;DROP", PROPOSAL, D("1")),
            (SCOPE, "id", "invalid", D("1")),
            (SCOPE, "id", PROPOSAL, D("NaN")),
            (SCOPE, "id", PROPOSAL, D("0")),
        ):
            with self.subTest(identifier=identifier, amount=amount), self.assertRaises(ValueError):
                store.reserve(scope, identifier, digest, amount)
        cursor.execute.assert_not_called()

    def test_settlement_requires_matching_immutable_reservation(self):
        conn, cursor = connection()
        cursor.fetchone.side_effect = [(PROPOSAL, D("100")), (False,)]
        store = PaperPostgresFixtureStore(conn)
        self.assertFalse(store.settle(SCOPE, "id", PROPOSAL, D("100"), "settled", EVIDENCE,
                                      "cancelled", D("50.1234567890123456"), D("1")))
        conn.transaction.assert_called_once()
        self.assertEqual(cursor.execute.call_count, 2)
        self.assertEqual(cursor.execute.call_args.args[1],
                         ("paper", "fixture", "id", "settled", EVIDENCE, "cancelled",
                          D("50.1234567890123456"), D("1")))

    def test_wrong_reservation_and_overspend_are_denied(self):
        conn, cursor = connection()
        cursor.fetchone.return_value = ("c" * 64, D("100"))
        store = PaperPostgresFixtureStore(conn)
        with self.assertRaises(ValueError):
            store.settle(SCOPE, "id", PROPOSAL, D("100"), "settled", EVIDENCE,
                         "filled", D("50"), D("1"))
        self.assertEqual(cursor.execute.call_count, 1)
        cursor.reset_mock()
        with self.assertRaises(ValueError):
            store.settle(SCOPE, "id", PROPOSAL, D("100"), "settled", EVIDENCE,
                         "filled", D("100"), D("0.01"))
        cursor.execute.assert_not_called()
