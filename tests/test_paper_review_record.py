"""Synthetic human review record contracts and one-use transition oracles."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.paper_review_record import (
    HumanReviewRecord, ReviewReason, ReviewReceipt, ReviewRegistry, ReviewResult,
    ReviewState, ReviewStatus, advance_review_state, assess_review, consume_review,
    initial_state,
)

T = datetime(2026, 2, 3, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
SUBJECT = "a" * 64
EVIDENCE = "b" * 64
EXPIRY = T + timedelta(minutes=20)


def make_record(**overrides):
    values = dict(
        schema_version=1, review_id="review-1", scope=SCOPE,
        reviewer_ref="fixture-reviewer", subject_digest=SUBJECT,
        evidence_digest=EVIDENCE, version=1, status=ReviewStatus.APPROVED,
        recorded_at=T, expires_at=EXPIRY,
    )
    values.update(overrides)
    return HumanReviewRecord(**values)


def pins(record):
    return dict(
        expected_scope=record.scope, expected_version=record.version,
        expected_digest=record.sha256,
        expected_evidence_digest=record.evidence_digest,
        expected_subject_digest=record.subject_digest,
    )


def state_for(*records, now=T):
    return initial_state(ReviewRegistry(tuple(records)), now=now)


def consult(state, record, **overrides):
    arguments = dict(pins(record), now=T + timedelta(seconds=1))
    arguments.update(overrides)
    return consume_review(state, record.review_id, **arguments)


class RecordContractTests(unittest.TestCase):
    def test_record_digest_matches_canonical_wire_oracle(self):
        body = {
            "kind": "synthetic-human-review-record-v1", "schema_version": 1,
            "review_id": "review-1",
            "scope": {"sleeve": "fixture", "environment": "paper"},
            "reviewer_ref": "fixture-reviewer",
            "subject_digest": SUBJECT, "evidence_digest": EVIDENCE,
            "version": 1, "status": "approved",
            "recorded_at": "2026-02-03T00:00:00.000000Z",
            "expires_at": "2026-02-03T00:20:00.000000Z",
        }
        expected = sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()
        record = make_record()
        self.assertEqual(record.sha256, expected)
        for changes in (
            dict(review_id="review-2"), dict(reviewer_ref="fixture-other"),
            dict(scope=Scope("other", Environment.PAPER)),
            dict(subject_digest="c" * 64), dict(evidence_digest="d" * 64),
            dict(version=2), dict(status=ReviewStatus.DECLINED),
            dict(recorded_at=T + timedelta(seconds=1)),
            dict(expires_at=EXPIRY + timedelta(seconds=1)),
        ):
            with self.subTest(changes=changes):
                self.assertNotEqual(make_record(**changes).sha256, expected)

    def test_record_is_frozen_and_rejects_malformed_fields(self):
        record = make_record()
        for field, value in (("version", 2), ("status", ReviewStatus.REVOKED),
                             ("expires_at", EXPIRY + timedelta(seconds=1))):
            with self.subTest(field=field), self.assertRaises(FrozenInstanceError):
                setattr(record, field, value)
        for changes in (
            dict(schema_version=True), dict(schema_version=2),
            dict(review_id=""), dict(review_id="bad id"),
            dict(reviewer_ref=""), dict(reviewer_ref="bad reviewer"),
            dict(scope="paper"), dict(scope=Scope("fixture", Environment.DEMO)),
            dict(scope=Scope("fixture", Environment.SUPERVISED_LIVE)),
            dict(scope=Scope("fixture", Environment.AUTONOMOUS_LIVE)),
            dict(subject_digest="bad"), dict(subject_digest="A" * 64),
            dict(evidence_digest="b" * 63), dict(evidence_digest="G" * 64),
            dict(version=0), dict(version=True), dict(version=2**63),
            dict(status="approved"), dict(recorded_at=T.replace(tzinfo=None)),
            dict(recorded_at=T.astimezone(timezone(timedelta(hours=1)))),
            dict(expires_at=T), dict(expires_at=T - timedelta(seconds=1)),
            dict(expires_at=T + timedelta(hours=24, microseconds=1)),
            dict(expires_at=EXPIRY.replace(tzinfo=None)),
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                make_record(**changes)

    def test_registry_revisions_require_consecutive_monotonic_history(self):
        first = make_record()
        second = replace(first, version=2, status=ReviewStatus.DECLINED,
                         recorded_at=T + timedelta(seconds=10))
        registry = ReviewRegistry((first, second))
        self.assertEqual(registry.current(SCOPE, "review-1"), second)
        self.assertIsNone(registry.current(SCOPE, "review-2"))
        historical = replace(first, scope=Scope("fixture", Environment.HISTORICAL))
        mixed = ReviewRegistry((first, historical, second))
        self.assertEqual(mixed.current(SCOPE, "review-1"), second)
        self.assertEqual(mixed.current(historical.scope, "review-1"), historical)
        for rows in (
            (second,), (first, replace(first, version=3)),
            (first, first), (first, replace(first, version=2, recorded_at=T)),
            (first, replace(first, version=2, recorded_at=T - timedelta(seconds=1))),
            ("not-a-record",),
        ):
            with self.subTest(rows=rows), self.assertRaises((ValueError, TypeError)):
                ReviewRegistry(rows)
        with self.assertRaises((ValueError, TypeError)):
            ReviewRegistry("not-a-tuple")
        with self.assertRaises((ValueError, TypeError)):
            registry.current("paper", "review-1")
        with self.assertRaises(ValueError):
            registry.current(SCOPE, "")

    def test_revoked_and_explicit_expired_are_terminal_identities(self):
        for terminal in (ReviewStatus.REVOKED, ReviewStatus.EXPIRED):
            first = make_record(status=terminal)
            later = replace(first, version=2, status=ReviewStatus.APPROVED,
                            recorded_at=T + timedelta(seconds=10))
            with self.subTest(terminal=terminal), self.assertRaises(ValueError):
                ReviewRegistry((first, later))


class ReviewTransitionTests(unittest.TestCase):
    def test_approved_record_is_consumed_once_then_idempotent_replay(self):
        record = make_record()
        original = state_for(record)
        consumed_state, result = consult(original, record)
        self.assertTrue(result.matched)
        self.assertTrue(result.newly_consumed)
        self.assertFalse(result.idempotent_replay)
        self.assertEqual(result.reasons, ())
        self.assertEqual(result.receipt.record, record)
        self.assertEqual(result.receipt.consumed_at, T + timedelta(seconds=1))
        self.assertFalse(result.actionable)
        self.assertEqual(original.receipts, ())
        self.assertEqual(len(consumed_state.receipts), 1)

        replay_state, replay = consult(consumed_state, record,
                                       now=T + timedelta(seconds=2))
        self.assertFalse(replay.newly_consumed)
        self.assertTrue(replay.idempotent_replay)
        self.assertEqual(replay.reasons, (ReviewReason.ALREADY_CONSUMED,))
        self.assertEqual(replay.receipt, result.receipt)
        self.assertFalse(replay.actionable)
        self.assertEqual(replay_state.registry, consumed_state.registry)
        self.assertEqual(replay_state.receipts, consumed_state.receipts)
        self.assertEqual(replay_state.last_checked_at, T + timedelta(seconds=2))
        self.assertEqual(len(replay_state.receipts), 1)

        query = assess_review(consumed_state, record.review_id,
                              **pins(record), now=T + timedelta(seconds=2))
        self.assertTrue(query.idempotent_replay)
        self.assertEqual(query.reasons, (ReviewReason.ALREADY_CONSUMED,))
        self.assertEqual(query.receipt, result.receipt)
        fresh_query = assess_review(original, record.review_id,
                                    **pins(record), now=T + timedelta(seconds=2))
        self.assertTrue(fresh_query.matched)
        self.assertIsNone(fresh_query.receipt)
        self.assertFalse(fresh_query.newly_consumed)
        self.assertFalse(fresh_query.actionable)

    def test_exact_current_pin_binds_scope_version_evidence_and_subject(self):
        record = make_record()
        state = state_for(record)
        for changes, reason in (
            (dict(expected_digest="c" * 64), ReviewReason.PIN_MISMATCH),
            (dict(expected_evidence_digest="c" * 64), ReviewReason.EVIDENCE_MISMATCH),
            (dict(expected_subject_digest="c" * 64), ReviewReason.SUBJECT_MISMATCH),
            (dict(expected_version=2), ReviewReason.VERSION_MISMATCH),
        ):
            with self.subTest(reason=reason), self.subTest(changes=changes):
                after, result = consult(state, record, **changes)
                self.assertEqual(after.registry, state.registry)
                self.assertFalse(result.matched)
                self.assertIn(reason, result.reasons)
                self.assertIsNone(result.receipt)
                self.assertEqual(after.receipts, ())

    def test_one_use_is_bound_to_exact_immutable_record_not_caller_retry(self):
        record = make_record()
        state, first = consult(state_for(record), record)
        self.assertTrue(first.newly_consumed)
        before = state
        for changes, reason in (
            (dict(expected_digest="c" * 64), ReviewReason.PIN_MISMATCH),
            (dict(expected_evidence_digest="c" * 64), ReviewReason.EVIDENCE_MISMATCH),
            (dict(expected_subject_digest="c" * 64), ReviewReason.SUBJECT_MISMATCH),
        ):
            with self.subTest(changes=changes):
                after, result = consult(state, record, **changes)
                self.assertEqual(after, before)
                self.assertFalse(result.newly_consumed)
                self.assertFalse(result.idempotent_replay)
                self.assertIsNone(result.receipt)
                self.assertIn(reason, result.reasons)

    def test_stale_version_revision_denied_and_new_review_is_separate_one_use(self):
        first = make_record()
        state, result = consult(state_for(first), first)
        receipt = result.receipt
        second = make_record(version=2, subject_digest="c" * 64,
                             evidence_digest="d" * 64,
                             recorded_at=T + timedelta(seconds=30),
                             expires_at=T + timedelta(hours=1))
        registry = ReviewRegistry((first, second))
        advanced = advance_review_state(state, registry, now=T + timedelta(seconds=31))
        self.assertEqual(advanced.receipts, (receipt,))
        old_state, stale = consult(advanced, first, now=T + timedelta(seconds=32))
        self.assertEqual(old_state.receipts, advanced.receipts)
        self.assertEqual(old_state.registry, advanced.registry)
        self.assertFalse(stale.matched)
        self.assertIn(ReviewReason.STALE_VERSION, stale.reasons)
        self.assertIn(ReviewReason.PIN_MISMATCH, stale.reasons)
        self.assertIsNone(stale.receipt)
        after, fresh = consult(advanced, second, now=T + timedelta(seconds=33))
        self.assertTrue(fresh.newly_consumed)
        self.assertEqual(fresh.reasons, ())
        self.assertEqual(len(after.receipts), 2)
        self.assertEqual(after.receipts[0], receipt)

    def test_declined_revoked_and_explicit_expired_fail_closed(self):
        cases = (
            (ReviewStatus.DECLINED, {ReviewReason.DECLINED}),
            (ReviewStatus.REVOKED, {ReviewReason.REVOKED}),
            (ReviewStatus.EXPIRED, {ReviewReason.EXPIRED, ReviewReason.STALE}),
        )
        for status, expected in cases:
            record = make_record(status=status)
            with self.subTest(status=status):
                after, result = consult(state_for(record), record)
                self.assertFalse(result.matched)
                self.assertTrue(expected.issubset(result.reasons))
                self.assertFalse(result.newly_consumed)
                self.assertIsNone(result.receipt)
                self.assertEqual(after.receipts, ())

    def test_expiry_and_not_before_boundaries(self):
        record = make_record()
        allowed, result = consult(state_for(record), record,
                                  now=record.expires_at - timedelta(microseconds=1))
        self.assertTrue(result.newly_consumed)
        self.assertEqual(len(allowed.receipts), 1)
        for now, expected in (
            (record.recorded_at, set()),
            (record.recorded_at - timedelta(microseconds=1), {ReviewReason.NOT_YET_VALID}),
            (record.expires_at, {ReviewReason.EXPIRED, ReviewReason.STALE}),
        ):
            with self.subTest(now=now):
                after, result = consult(state_for(record, now=now), record, now=now)
                if not expected:
                    self.assertTrue(result.newly_consumed)
                    self.assertEqual(len(after.receipts), 1)
                else:
                    self.assertTrue(expected.issubset(result.reasons))
                    self.assertFalse(result.matched)
                    self.assertIsNone(result.receipt)
                    self.assertEqual(after.receipts, ())

    def test_revoking_current_version_preserves_history_and_blocks_old_pin(self):
        original = make_record()
        state, result = consult(state_for(original), original)
        receipt = result.receipt
        revoked_at = T + timedelta(seconds=60)
        revoked = replace(original, version=2, status=ReviewStatus.REVOKED,
                          recorded_at=revoked_at, expires_at=EXPIRY)
        registry = ReviewRegistry((original, revoked))
        state = advance_review_state(state, registry, now=revoked_at)
        self.assertEqual(state.receipts, (receipt,))
        after, current = consult(state, revoked, now=revoked_at)
        self.assertEqual(after, state)
        self.assertIn(ReviewReason.REVOKED, current.reasons)
        self.assertIsNone(current.receipt)
        old_after, old_pin = consult(state, original, now=revoked_at)
        self.assertEqual(old_after, state)
        self.assertIn(ReviewReason.STALE_VERSION, old_pin.reasons)
        self.assertIn(ReviewReason.PIN_MISMATCH, old_pin.reasons)
        self.assertIsNone(old_pin.receipt)
        later, repeat = consult(state, revoked, now=revoked_at + timedelta(seconds=1))
        self.assertIn(ReviewReason.REVOKED, repeat.reasons)
        self.assertEqual(later.receipts, (receipt,))
        self.assertEqual(later.last_checked_at, revoked_at + timedelta(seconds=1))

    def test_missing_scope_and_unqualified_environment_fail_closed(self):
        record = make_record()
        empty = initial_state(ReviewRegistry(()), now=T)
        _, missing = consult(empty, record)
        self.assertEqual(missing.reasons, (ReviewReason.MISSING,))
        self.assertFalse(missing.matched)
        query = assess_review(empty, record.review_id, **pins(record),
                              now=T + timedelta(seconds=1))
        self.assertEqual(query.reasons, (ReviewReason.MISSING,))
        state = state_for(record)
        other_scope = Scope("fixture", Environment.HISTORICAL)
        _, mismatch = consult(state, record, expected_scope=other_scope)
        self.assertEqual(mismatch.reasons, (ReviewReason.SCOPE_MISMATCH,))
        self.assertIsNone(mismatch.receipt)
        for environment in (Environment.DEMO, Environment.SUPERVISED_LIVE,
                            Environment.AUTONOMOUS_LIVE):
            with self.subTest(environment=environment):
                after, denied = consult(
                    state, record,
                    expected_scope=Scope("fixture", environment))
                self.assertEqual(after.registry, state.registry)
                self.assertEqual(after.receipts, state.receipts)
                self.assertEqual(denied.reasons,
                                 (ReviewReason.ENVIRONMENT_UNQUALIFIED,))
                self.assertFalse(denied.matched)

    def test_clock_regression_latches_all_future_transitions_closed(self):
        record = make_record()
        state = initial_state(ReviewRegistry((record,)), now=T + timedelta(seconds=5))
        latched, refused = consult(state, record, now=T + timedelta(seconds=4))
        self.assertTrue(latched.clock_compromised)
        self.assertEqual(refused.reasons, (ReviewReason.CLOCK_REGRESSION,))
        self.assertIsNone(refused.receipt)
        self.assertEqual(latched.receipts, ())
        later, still_refused = consult(latched, record, now=T + timedelta(seconds=6))
        self.assertTrue(later.clock_compromised)
        self.assertEqual(still_refused.reasons, (ReviewReason.CLOCK_REGRESSION,))
        self.assertEqual(later.receipts, ())
        query = assess_review(latched, record.review_id, **pins(record),
                              now=T + timedelta(seconds=6))
        self.assertEqual(query.reasons, (ReviewReason.CLOCK_REGRESSION,))
        with self.assertRaises(ValueError):
            advance_review_state(latched, latched.registry, now=T + timedelta(seconds=7))

    def test_advance_preserves_append_only_history_and_monotonic_clock(self):
        first = make_record()
        state = state_for(first)
        second = replace(first, version=2, status=ReviewStatus.DECLINED,
                         recorded_at=T + timedelta(seconds=10))
        extended = ReviewRegistry((first, second))
        advanced = advance_review_state(state, extended, now=T + timedelta(seconds=11))
        self.assertEqual(advanced.registry, extended)
        self.assertEqual(advanced.last_checked_at, T + timedelta(seconds=11))
        with self.assertRaises(ValueError):
            advance_review_state(advanced, state.registry, now=T + timedelta(seconds=12))
        reordered = ReviewRegistry((first, second))
        with self.assertRaises(ValueError):
            advance_review_state(state, ReviewRegistry((second, first)),
                                 now=T + timedelta(seconds=12))
        with self.assertRaises(ValueError):
            advance_review_state(state, reordered, now=T - timedelta(seconds=1))
        with self.assertRaises(TypeError):
            advance_review_state("state", extended, now=T)

    def test_inconsistent_receipt_history_and_result_contract_rejected(self):
        record = make_record()
        state, result = consult(state_for(record), record)
        receipt = result.receipt
        for changes in (
            dict(receipts=(receipt, receipt)),
            dict(receipts=(receipt,), last_checked_at=T),
            dict(receipts="not-a-tuple"),
            dict(clock_compromised=1),
            dict(last_checked_at=T.replace(tzinfo=None)),
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(state, **changes)
        other = replace(record, review_id="review-other")
        foreign = ReviewReceipt(other, T + timedelta(seconds=1))
        with self.assertRaises(ValueError):
            replace(state, receipts=(foreign,))
        declined = make_record(status=ReviewStatus.DECLINED)
        with self.assertRaises(ValueError):
            ReviewReceipt(declined, T + timedelta(seconds=1))
        with self.assertRaises(ValueError):
            ReviewReceipt(record, record.expires_at)
        for arguments in (
            dict(reasons=("bad",)), dict(reasons=(ReviewReason.MISSING,
                                                  ReviewReason.MISSING)),
            dict(newly_consumed=True), dict(idempotent_replay=True),
            dict(reasons=(), receipt=receipt, newly_consumed=True,
                 idempotent_replay=True),
        ):
            with self.subTest(arguments=arguments), self.assertRaises((ValueError, TypeError)):
                ReviewResult(**arguments)

    def test_malformed_transition_arguments_rejected(self):
        record = make_record()
        state = state_for(record)
        for changes in (
            dict(expected_version=0), dict(expected_version=True),
            dict(expected_digest="bad"), dict(expected_evidence_digest="A" * 64),
            dict(expected_subject_digest="short"),
            dict(expected_scope=None), dict(now=T.replace(tzinfo=None)),
        ):
            arguments = dict(pins(record), now=T + timedelta(seconds=1))
            arguments.update(changes)
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                consume_review(state, record.review_id, **arguments)
        for call in (
            lambda: consume_review("state", record.review_id, **pins(record),
                                   now=T + timedelta(seconds=1)),
            lambda: consume_review(state, "", **pins(record),
                                   now=T + timedelta(seconds=1)),
            lambda: assess_review(None, record.review_id, **pins(record),
                                  now=T + timedelta(seconds=1)),
        ):
            with self.assertRaises((ValueError, TypeError)):
                call()


class ReviewAdditionalEdgeTests(unittest.TestCase):
    def test_registry_count_boundary_before_lineage_processing(self):
        record = make_record()
        records = tuple(replace(record, review_id=f"review-{i}") for i in range(10001))
        self.assertEqual(len(ReviewRegistry(records[:10000]).records), 10000)
        with self.assertRaisesRegex(ValueError, "bounded record count"):
            ReviewRegistry(records)

    def test_typed_receipts_and_completed_result_cannot_be_detached(self):
        record = make_record()
        receipt = ReviewReceipt(record, T + timedelta(seconds=1))
        with self.assertRaisesRegex(TypeError, "Validated human review"):
            ReviewReceipt("record", T)
        for args, diagnostic in (
            ({"receipt": "receipt"}, "Validated review receipt"),
            ({"newly_consumed": 1}, "Explicit review transition flags"),
            ({"idempotent_replay": 0}, "Explicit review transition flags"),
        ):
            with self.subTest(args=args), self.assertRaisesRegex(TypeError, diagnostic):
                ReviewResult(**args)
        with self.assertRaisesRegex(ValueError, "completed transition"):
            ReviewResult(receipt=receipt)
        self.assertTrue(ReviewResult(receipt=receipt, newly_consumed=True).matched)

    def test_receipt_ledger_requires_typed_chronological_lineage(self):
        first, second = make_record(), make_record(review_id="review-second")
        registry = ReviewRegistry((first, second))
        earlier = ReviewReceipt(first, T + timedelta(seconds=1))
        later = ReviewReceipt(second, T + timedelta(seconds=2))
        checked = T + timedelta(seconds=3)
        with self.assertRaisesRegex(TypeError, "Validated review registry"):
            ReviewState("registry", checked)
        with self.assertRaisesRegex(TypeError, "Validated review receipts"):
            ReviewState(registry, checked, ("receipt",))
        with self.assertRaisesRegex(ValueError, "chronological"):
            ReviewState(registry, checked, (later, earlier))
        self.assertEqual(ReviewState(registry, checked, (earlier, later)).receipts,
                         (earlier, later))


if __name__ == "__main__":
    unittest.main()
