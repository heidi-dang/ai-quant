"""Pure fixture mandate and digest-bound approval transition oracles."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import unittest

from ai_quant.domain import Environment, Mandate, Scope
from ai_quant.paper_mandate import (
    ApprovalDecision, ApprovalEvidence, ApprovalReason, ApprovalReceipt, MandateStatus,
    PaperMandate, advance_mandate, consume_approval, initial_state,
)


D = Decimal
T = datetime(2026, 1, 2, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
SETTINGS = Mandate(D("0.6"), D("10000"), D("10"), D("1"))
MANDATE = PaperMandate(1, "mandate-1", SCOPE, 1, 1, SETTINGS, T,
                       T + timedelta(hours=1), MandateStatus.ACTIVE)
INTENT = sha256(b"synthetic immutable candidate").hexdigest()
EXPIRY = T + timedelta(seconds=30)


def evidence(mandate=MANDATE, **overrides):
    values = dict(schema_version=1, approval_id="approval-1", scope=mandate.scope,
                  mandate_id=mandate.mandate_id, mandate_version=mandate.version,
                  mandate_epoch=mandate.epoch, mandate_digest=mandate.sha256,
                  intent_digest=INTENT, approved_at=T, expires_at=EXPIRY,
                  decision=ApprovalDecision.APPROVE)
    values.update(overrides)
    return ApprovalEvidence(**values)


def consume(state=None, approval=None, **overrides):
    values = dict(expected_scope=SCOPE, expected_intent_digest=INTENT,
                  expected_intent_expires_at=EXPIRY, now=T)
    values.update(overrides)
    return consume_approval(
        initial_state(MANDATE, now=T) if state is None else state,
        evidence() if approval is None else approval, **values)


class MandateTests(unittest.TestCase):
    def test_digest_and_exact_four_setting_wire_oracle(self):
        body = {
            "schema_version": 1, "mandate_id": "mandate-1", "version": 1, "epoch": 1,
            "scope": {"sleeve": "fixture", "environment": "paper"},
            "settings": {"min_win_probability": "0.6", "capital_aud": "10000",
                         "max_notional_pct": "10", "max_loss_pct": "1"},
            "activated_at": "2026-01-02T00:00:00.000000Z",
            "expires_at": "2026-01-02T01:00:00.000000Z", "status": "active",
        }
        expected = sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()
        self.assertEqual(MANDATE.sha256, expected)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(MANDATE.sha256, expected)
        for overrides in (
            dict(settings=replace(SETTINGS, min_win_probability=D("0.61"))),
            dict(settings=replace(SETTINGS, capital_aud=D("9999"))),
            dict(settings=replace(SETTINGS, max_notional_pct=D("9.9"))),
            dict(settings=replace(SETTINGS, max_loss_pct=D("0.95"))),
            dict(version=2), dict(epoch=2), dict(mandate_id="mandate-2"),
            dict(scope=Scope("other", Environment.PAPER)), dict(status=MandateStatus.PAUSED),
            dict(activated_at=T + timedelta(seconds=1)),
            dict(expires_at=T + timedelta(hours=2)),
        ):
            self.assertNotEqual(replace(MANDATE, **overrides).sha256, expected)

    def test_malformed_and_unbounded_mandates_denied(self):
        for changes in (
            dict(schema_version=True), dict(schema_version=2), dict(mandate_id=""),
            dict(version=0), dict(version=True), dict(epoch=2**63), dict(epoch=-1),
            dict(scope="paper"), dict(status="active"), dict(settings=object()),
            dict(settings=replace(SETTINGS, max_notional_pct=D("10.00000001"))),
            dict(settings=replace(SETTINGS, max_loss_pct=D("1.00000001"))),
            dict(activated_at=T.replace(tzinfo=None)), dict(expires_at=T),
            dict(expires_at=T.astimezone(timezone(timedelta(hours=1)))),
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(MANDATE, **changes)
        for env in Environment:
            if env is not Environment.PAPER:
                with self.subTest(env=env), self.assertRaises(ValueError):
                    replace(MANDATE, scope=Scope("fixture", env))
        with self.assertRaises(FrozenInstanceError):
            MANDATE.epoch = 2

    def test_mandate_edit_invalidates_unconsumed_approval(self):
        state = initial_state(MANDATE, now=T)
        changed = replace(MANDATE, version=2, epoch=2, activated_at=T + timedelta(seconds=1),
                          settings=replace(SETTINGS, max_notional_pct=D("9")))
        next_state = advance_mandate(state, changed, now=changed.activated_at)
        denied_state, result = consume(next_state, now=changed.activated_at)
        self.assertFalse(result.newly_consumed)
        self.assertIn(ApprovalReason.MANDATE_MISMATCH, result.reasons)
        self.assertEqual(denied_state.mandate, changed)
        new_evidence = evidence(changed, approved_at=changed.activated_at)
        _, result = consume(next_state, new_evidence, now=changed.activated_at)
        self.assertTrue(result.newly_consumed)

    def test_pause_revoke_and_monotonic_transition(self):
        state = initial_state(MANDATE, now=T)
        pause_at = T + timedelta(seconds=1)
        paused = replace(MANDATE, version=2, epoch=2, status=MandateStatus.PAUSED,
                         activated_at=pause_at)
        state = advance_mandate(state, paused, now=pause_at)
        _, result = consume(state, evidence(paused, approved_at=pause_at), now=pause_at)
        self.assertIn(ApprovalReason.MANDATE_INACTIVE, result.reasons)
        next_at = pause_at + timedelta(seconds=1)
        revoked = replace(paused, version=3, epoch=3, status=MandateStatus.REVOKED,
                          activated_at=next_at)
        state = advance_mandate(state, revoked, now=next_at)
        _, result = consume(state, evidence(revoked, approved_at=next_at), now=next_at)
        self.assertIn(ApprovalReason.MANDATE_INACTIVE, result.reasons)
        with self.assertRaises(ValueError):
            advance_mandate(state, replace(revoked, version=4, epoch=4,
                                         status=MandateStatus.ACTIVE), now=next_at)
        for changes in (dict(version=3, epoch=2), dict(version=2, epoch=3),
                        dict(version=1, epoch=1), dict(version=2, epoch=2, mandate_id="other"),
                        dict(version=2, epoch=2, scope=Scope("other", Environment.PAPER))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                advance_mandate(initial_state(MANDATE, now=T),
                                replace(MANDATE, **changes), now=T)


class ApprovalTests(unittest.TestCase):
    def test_single_consumption_and_idempotent_historical_receipt(self):
        original = initial_state(MANDATE, now=T)
        state, result = consume(original)
        self.assertTrue(result.newly_consumed)
        self.assertEqual(result.reasons, ())
        self.assertEqual(result.receipt.evidence, evidence())
        self.assertEqual(len(original.receipts), 0)
        self.assertEqual(len(state.receipts), 1)
        after, duplicate = consume(state, now=T + timedelta(seconds=31))
        self.assertFalse(duplicate.newly_consumed)
        self.assertEqual(duplicate.receipt, result.receipt)
        self.assertIn(ApprovalReason.DUPLICATE_APPROVAL, duplicate.reasons)
        self.assertEqual(after.receipts, state.receipts)

    def test_digest_context_and_duplicate_intent_veto(self):
        state, result = consume()
        self.assertTrue(result.newly_consumed)
        _, result = consume(state, evidence(approval_id="approval-2"))
        self.assertFalse(result.newly_consumed)
        self.assertIn(ApprovalReason.INTENT_ALREADY_CONSUMED, result.reasons)
        _, result = consume(state, evidence(intent_digest="b" * 64),
                            expected_intent_digest="b" * 64)
        self.assertFalse(result.newly_consumed)
        self.assertIn(ApprovalReason.CONFLICTING_APPROVAL_ID, result.reasons)
        for kwargs, reason in (
            (dict(expected_scope=Scope("other", Environment.PAPER)), ApprovalReason.SCOPE_MISMATCH),
            (dict(expected_scope=Scope("fixture", Environment.DEMO)), ApprovalReason.SCOPE_MISMATCH),
            (dict(expected_intent_digest="b" * 64), ApprovalReason.INTENT_MISMATCH),
        ):
            _, result = consume(**kwargs)
            self.assertFalse(result.newly_consumed)
            self.assertIn(reason, result.reasons)
            self.assertIsNone(result.receipt)

    def test_decline_never_consumes_and_binds_identity(self):
        approval = evidence(decision=ApprovalDecision.DECLINE)
        state, result = consume(approval=approval)
        self.assertFalse(result.newly_consumed)
        self.assertIn(ApprovalReason.DECLINED, result.reasons)
        self.assertEqual(result.receipt.evidence, approval)
        _, result = consume(state, evidence())
        self.assertFalse(result.newly_consumed)
        self.assertIn(ApprovalReason.CONFLICTING_APPROVAL_ID, result.reasons)
        _, result = consume(state, evidence(approval_id="approval-2"))
        self.assertTrue(result.newly_consumed)

    def test_freshness_and_expiry_boundaries(self):
        cases = (
            (evidence(approved_at=T + timedelta(seconds=1)), {}, ApprovalReason.APPROVAL_NOT_YET_VALID),
            (evidence(approved_at=T - timedelta(seconds=1)), {}, ApprovalReason.APPROVAL_PREDATES_MANDATE),
            (evidence(), dict(now=EXPIRY), ApprovalReason.APPROVAL_EXPIRED),
            (evidence(), dict(expected_intent_expires_at=T), ApprovalReason.INTENT_EXPIRED),
            (evidence(), dict(expected_intent_expires_at=EXPIRY - timedelta(seconds=1)),
             ApprovalReason.APPROVAL_OUTLIVES_CONTEXT),
            (evidence(), dict(now=MANDATE.expires_at), ApprovalReason.MANDATE_EXPIRED),
        )
        for approval, args, reason in cases:
            with self.subTest(approval=approval, args=args):
                _, result = consume(approval=approval, **args)
                self.assertFalse(result.newly_consumed)
                self.assertIn(reason, result.reasons)
        _, result = consume(now=EXPIRY - timedelta(microseconds=1))
        self.assertTrue(result.newly_consumed)

    def test_mandate_epoch_version_and_digest_each_match(self):
        for changes in (
            dict(mandate_id="other"), dict(mandate_version=2), dict(mandate_epoch=2),
            dict(mandate_digest="b" * 64),
        ):
            _, result = consume(approval=evidence(**changes))
            self.assertFalse(result.newly_consumed)
            self.assertIn(ApprovalReason.MANDATE_MISMATCH, result.reasons)

    def test_clock_regression_latches_new_admission_closed(self):
        state = initial_state(MANDATE, now=T + timedelta(seconds=2))
        state, result = consume(state, now=T + timedelta(seconds=1))
        self.assertFalse(result.newly_consumed)
        self.assertIn(ApprovalReason.CLOCK_REGRESSION, result.reasons)
        state, result = consume(state, now=T + timedelta(seconds=3))
        self.assertFalse(result.newly_consumed)
        self.assertIn(ApprovalReason.CLOCK_REGRESSION, result.reasons)

    def test_evidence_digest_binds_decision_and_context(self):
        approval = evidence()
        expected = sha256(json.dumps({
            "schema_version": 1, "approval_id": "approval-1",
            "scope": {"sleeve": "fixture", "environment": "paper"},
            "mandate_id": "mandate-1", "mandate_version": 1, "mandate_epoch": 1,
            "mandate_digest": MANDATE.sha256, "intent_digest": INTENT,
            "approved_at": "2026-01-02T00:00:00.000000Z",
            "expires_at": "2026-01-02T00:00:30.000000Z", "decision": "approve",
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(approval.sha256, expected)
        for changes in (dict(approval_id="approval-2"), dict(decision=ApprovalDecision.DECLINE),
                        dict(mandate_version=2), dict(mandate_epoch=2),
                        dict(mandate_digest="b" * 64), dict(intent_digest="b" * 64),
                        dict(approved_at=T + timedelta(seconds=1)),
                        dict(expires_at=EXPIRY - timedelta(seconds=1))):
            self.assertNotEqual(evidence(**changes).sha256, expected)

    def test_approval_cannot_outlive_mandate_or_precede_activation(self):
        short = replace(MANDATE, expires_at=T + timedelta(seconds=20))
        state = initial_state(short, now=T)
        _, result = consume(state, evidence(short))
        self.assertIn(ApprovalReason.APPROVAL_OUTLIVES_CONTEXT, result.reasons)
        scheduled = replace(MANDATE, activated_at=T + timedelta(seconds=1))
        state = initial_state(scheduled, now=T)
        _, result = consume(state, evidence(scheduled))
        self.assertIn(ApprovalReason.MANDATE_NOT_YET_ACTIVE, result.reasons)
        self.assertIn(ApprovalReason.APPROVAL_PREDATES_MANDATE, result.reasons)

    def test_inconsistent_receipt_history_rejected(self):
        state = initial_state(MANDATE, now=T)
        receipt = ApprovalReceipt(evidence(mandate_digest="b" * 64), T)
        with self.assertRaises(ValueError):
            replace(state, receipts=(receipt,))
        state, result = consume(state)
        with self.assertRaises(ValueError):
            replace(state, receipts=(result.receipt, result.receipt))
        with self.assertRaises(ValueError):
            replace(state, receipts=state.receipts + (ApprovalReceipt(
                evidence(approval_id="approval-2"), T),))

    def test_invalid_approval_fields_fail_closed(self):
        for changes in (
            dict(schema_version=True), dict(schema_version=2), dict(approval_id=""),
            dict(scope=Scope("fixture", Environment.SUPERVISED_LIVE)),
            dict(scope=None), dict(mandate_id=""), dict(mandate_version=True),
            dict(mandate_epoch=0), dict(mandate_digest="bad"), dict(intent_digest="A" * 64),
            dict(approved_at=T.replace(tzinfo=None)), dict(expires_at=T),
            dict(expires_at=T + timedelta(seconds=61)), dict(decision="approve"),
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                evidence(**changes)
        for changes in (
            dict(expected_scope=None), dict(expected_intent_digest="bad"),
            dict(expected_intent_expires_at=EXPIRY.replace(tzinfo=None)),
            dict(now=T.replace(tzinfo=None)),
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                consume(**changes)

    def test_revocation_preserves_history_but_never_consumes_again(self):
        state, consumed = consume()
        revoked = replace(MANDATE, version=2, epoch=2, status=MandateStatus.REVOKED,
                          activated_at=T + timedelta(seconds=1))
        state = advance_mandate(state, revoked, now=revoked.activated_at)
        state, result = consume(state, now=revoked.activated_at)
        self.assertFalse(result.newly_consumed)
        self.assertEqual(result.receipt, consumed.receipt)
        self.assertEqual(len(state.receipts), 1)
        _, result = consume(state, evidence(revoked, approval_id="approval-2",
                                            approved_at=revoked.activated_at),
                            now=revoked.activated_at)
        self.assertFalse(result.newly_consumed)
        self.assertIn(ApprovalReason.MANDATE_INACTIVE, result.reasons)
