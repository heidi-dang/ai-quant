"""Meaningful negative adapter contracts using the existing disposable PG fixture.

No DB responses are fabricated. These tests run after the canonical workflow
fixture classes create their databases; the normal private coverage discovery
runs those integration modules first. Unsupported DB corruption/receipt shapes
remain untested rather than bypassing schema/role constraints.
"""
from datetime import timedelta
from decimal import Decimal
import os
from pathlib import Path
import re
import unittest
from uuid import uuid4

from ai_quant.domain import Environment, Scope
from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_postgres import PaperPostgresFixtureStore
from ai_quant.paper_recovery import RecoveryIntent, RecoveryEvent, RecoveryKind
from ai_quant.paper_recovery_store import PaperRecoveryFixtureStore
from ai_quant.paper_workflow import _admit, reserve_fixture
from ai_quant.paper_lifecycle import FillEvent
from ai_quant.paper_event_replay import encode_event
from tests.integration import test_paper_authorized as authorized
from tests.integration import test_paper_workflow as workflow

D = Decimal
ROOT = os.environ.get("AI_QUANT_DRIVER_TEST_ROOT")


@unittest.skipUnless(ROOT, "Requires the existing isolated driver fixture")
class PaperStoreEdges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Never use a caller-selected remote or existing local database. The
        # canonical driver harness creates both databases in its own socket dir.
        if (not re.fullmatch(r"/tmp/ai-quant-driver\.[A-Za-z0-9]+", ROOT)
                or Path(ROOT).resolve() != Path(ROOT)
                or not (Path(ROOT) / "data/postmaster.pid").is_file()
                or not (Path(ROOT) / "socket/.s.PGSQL.5432").is_socket()):
            raise ValueError("Expected the active disposable private fixture")

    def test_typed_settlement_input_and_lock_mismatch_leave_balances_unchanged(self):
        fixture = workflow.PaperWorkflowTests()
        request = fixture.fixture("edges-" + uuid4().hex, uuid4().int)
        admission = _admit(request)
        scope = request.proposal.scope
        with fixture.connect() as connection:
            store = PaperPostgresFixtureStore(connection)
            self.assertTrue(reserve_fixture(store, request).created)
            def settle(status, spend, fee):
                return store.settle(scope, request.order_id, admission.intent_digest,
                                    D("41"), str(uuid4()), "a" * 64, status, spend, fee)
            with self.assertRaisesRegex(TypeError, "exact Decimal"):
                store.reserve(scope, "float-invalid", "a" * 64, 1.0)
            for status, spend, fee, diagnostic in (
                ("unknown", D("1"), D("0"), "terminal status"),
                ("filled", D("0"), D("0"), "positive spend"),
                ("rejected", D("0"), D("1"), "cannot consume capital"),
            ):
                with self.subTest(status=status), self.assertRaisesRegex(ValueError, diagnostic):
                    settle(status, spend, fee)
            with self.assertRaisesRegex(ValueError, "Unknown paper sleeve"):
                with store.lock_reservation(Scope("missing-" + uuid4().hex, Environment.PAPER),
                                            request.order_id, admission.intent_digest, D("41")):
                    self.fail("Unknown sleeve acquired a lock")
            with self.assertRaisesRegex(ValueError, "recorded reservation"):
                with store.lock_reservation(scope, request.order_id, "b" * 64, D("41")):
                    self.fail("Mismatched digest acquired a lock")
            fill = FillEvent(str(uuid4()), scope, request.order_id, 1,
                             request.admission_at + timedelta(seconds=1),
                             "fill", D("1"), D("19"), D("0.5"))
            wire = serialize_event_wire(*encode_event(fill, observed_at=fill.occurred_at))
            with self.assertRaisesRegex(ValueError, "reservation scope and identity"):
                store.append_event(scope, str(uuid4()), wire)
            self.assertEqual(store.read_events(scope, request.order_id), ())
        self.assertEqual(fixture.balances(scope.sleeve), (D("959"), D("41"), D("0"), 0))

    def test_recovery_type_role_and_existing_intent_fence(self):
        fixture = authorized.PaperAuthorizedWorkflowTests()
        request = fixture.fixture()
        epoch = fixture.activate(request)
        auth = str(uuid4())
        self.assertTrue(fixture.authorize(request, auth, epoch))
        self.assertTrue(fixture.consume(request, auth, epoch).created)
        admission = _admit(request)
        intent = RecoveryIntent(admission.intent, request.instrument, str(uuid4()))
        scope = request.proposal.scope
        with fixture.connect() as connection:
            with self.assertRaisesRegex(ValueError, "isolated paper recovery fixture"):
                PaperRecoveryFixtureStore(connection)
        with fixture.connect("paper_authorized_recovery_fixture") as connection:
            store = PaperRecoveryFixtureStore(connection)
            with self.assertRaisesRegex(TypeError, "typed recovery intent"):
                store.recover(request, None)
            with self.assertRaisesRegex(ValueError, "restricted recovery recorder role"):
                store.recover(request, intent)
            connection.execute("SET ROLE ai_quant_paper_recovery_recorder")
            other = fixture.fixture()
            with self.assertRaisesRegex(ValueError, "differs from admitted fixture candidate"):
                store.recover(other, intent)
            event = RecoveryEvent(str(uuid4()), scope, request.order_id, intent.intent_digest,
                                  1, request.admission_at + timedelta(seconds=1),
                                  RecoveryKind.ATTEMPT_RECORDED)
            self.assertTrue(store.record(request, intent, event))
            # A different attempt ID can encode a valid typed intent with the
            # same admitted candidate, but cannot reinterpret the stored journal.
            alternate = RecoveryIntent(admission.intent, request.instrument, str(uuid4()))
            with self.assertRaisesRegex(ValueError, "scope or predecessor differs"):
                store.recover(request, alternate)
            state = store.recover(request, intent)
            self.assertEqual(state.retained_commitment_aud, D("41"))
            self.assertEqual(len(state.journal), 1)
        self.assertEqual(fixture.count(request), 1)
