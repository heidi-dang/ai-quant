"""Offline rights contract and fail-closed source admission fixtures."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import unittest

from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin,
    SourceReason, SourceScope, VerificationStatus, evaluate_source_rights,
)


T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = SourceScope("fixture-source", "fixture-venue", "AU", MarketProduct.SPOT,
                    SourceOrigin.SYNTHETIC)
EVIDENCE = hashlib.sha256(b"synthetic fixture terms").hexdigest()
RECORD = RightsRecord(
    schema_version=1, scope=SCOPE, purpose=DataPurpose.INTERNAL_RESEARCH,
    status=VerificationStatus.VERIFIED, terms_revision="fixture-v1",
    evidence_id="fixture-evidence", evidence_sha256=EVIDENCE, verified_at=T,
    expires_at=T + timedelta(days=1),
)
REQUEST = RightsRequest(SCOPE, DataPurpose.INTERNAL_RESEARCH, "fixture-v1",
                        "fixture-evidence", EVIDENCE)


def evaluate(request=REQUEST, record=RECORD, checked_at=T):
    return evaluate_source_rights(request, record, checked_at=checked_at)


class SourcePolicyTests(unittest.TestCase):
    def test_exact_synthetic_right_is_allowed_and_immutable(self):
        decision = evaluate()
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(decision.record_sha256, RECORD.sha256)
        self.assertEqual(decision, evaluate())
        self.assertEqual(decision.request, REQUEST)
        with self.assertRaises(FrozenInstanceError):
            decision.reasons = (SourceReason.MISSING_RECORD,)
        with self.assertRaises(FrozenInstanceError):
            RECORD.status = VerificationStatus.REVOKED

    def test_purposes_never_imply_other_purposes(self):
        for purpose in DataPurpose:
            with self.subTest(purpose=purpose):
                request = replace(REQUEST, purpose=purpose)
                decision = evaluate(request=request)
                self.assertEqual(decision.allowed, purpose is REQUEST.purpose)
                if purpose is not REQUEST.purpose:
                    self.assertIn(SourceReason.PURPOSE_MISMATCH, decision.reasons)
                self.assertTrue(evaluate(request=request, record=replace(
                    RECORD, purpose=purpose)).allowed)

    def test_every_scope_component_must_match(self):
        for changes in (
            dict(source_id="fixture-other-source"), dict(venue_entity="fixture-other-venue"),
            dict(jurisdiction="NZ"), dict(product=MarketProduct.FUTURE),
        ):
            with self.subTest(changes=changes):
                decision = evaluate(request=replace(REQUEST, scope=replace(SCOPE, **changes)))
                self.assertFalse(decision.allowed)
                self.assertIn(SourceReason.SCOPE_MISMATCH, decision.reasons)

    def test_exact_evidence_and_terms_revision_must_match(self):
        for changes, reason in (
            (dict(terms_revision="fixture-v2"), SourceReason.TERMS_MISMATCH),
            (dict(evidence_id="fixture-other-evidence"), SourceReason.EVIDENCE_MISMATCH),
            (dict(evidence_sha256="b" * 64), SourceReason.EVIDENCE_MISMATCH),
        ):
            decision = evaluate(request=replace(REQUEST, **changes))
            self.assertFalse(decision.allowed)
            self.assertIn(reason, decision.reasons)

    def test_missing_unknown_revoked_future_and_expired_denied(self):
        cases = (
            (None, T, SourceReason.MISSING_RECORD),
            (replace(RECORD, status=VerificationStatus.UNKNOWN, expires_at=None),
             T, SourceReason.UNKNOWN_RIGHTS),
            (replace(RECORD, status=VerificationStatus.REVOKED, expires_at=None),
             T, SourceReason.REVOKED_RIGHTS),
            (RECORD, T - timedelta(microseconds=1), SourceReason.NOT_YET_VERIFIED),
            (RECORD, RECORD.expires_at, SourceReason.EXPIRED),
            (RECORD, RECORD.expires_at + timedelta(microseconds=1), SourceReason.EXPIRED),
        )
        for record, checked_at, reason in cases:
            with self.subTest(record=record, checked_at=checked_at):
                decision = evaluate(record=record, checked_at=checked_at)
                self.assertFalse(decision.allowed)
                self.assertIn(reason, decision.reasons)
        self.assertTrue(evaluate(checked_at=RECORD.expires_at - timedelta(microseconds=1)).allowed)

    def test_external_claims_never_qualify_even_when_verified(self):
        scope = SourceScope("external-public-feed", "external-venue", "AU",
                            MarketProduct.SPOT, SourceOrigin.EXTERNAL)
        request = replace(REQUEST, scope=scope)
        record = replace(RECORD, scope=scope)
        for purpose in DataPurpose:
            for status in VerificationStatus:
                with self.subTest(purpose=purpose, status=status):
                    decision = evaluate(request=replace(request, purpose=purpose),
                                        record=replace(record, purpose=purpose, status=status))
                    self.assertFalse(decision.allowed)
                    self.assertIn(SourceReason.EXTERNAL_UNQUALIFIED, decision.reasons)

    def test_scope_rejects_implicit_wildcard_or_untyped_values(self):
        for changes in (
            dict(source_id=""), dict(source_id="fixture-*"), dict(source_id="external-feed"),
            dict(venue_entity="external-venue"), dict(jurisdiction="*"),
            dict(jurisdiction="au"), dict(jurisdiction="AUS"), dict(jurisdiction="ZZZ"),
            dict(product="spot"), dict(origin="synthetic"), dict(origin=None),
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(SCOPE, **changes)

    def test_malformed_record_and_request_fail_before_decision(self):
        for changes in (
            dict(schema_version=True), dict(schema_version=2), dict(scope="AU"),
            dict(purpose="collection"), dict(status="verified"), dict(terms_revision=""),
            dict(evidence_id=""), dict(evidence_sha256="A" * 64),
            dict(evidence_sha256="bad"), dict(verified_at=T.replace(tzinfo=None)),
            dict(expires_at=T), dict(expires_at=None),
            dict(expires_at=T.astimezone(timezone(timedelta(hours=1)))),
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(RECORD, **changes)
        for changes in (dict(scope=None), dict(purpose="training"), dict(evidence_id=None),
                        dict(evidence_sha256="b"), dict(terms_revision="*")):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(REQUEST, **changes)
        for kwargs in (dict(request=object()), dict(record=object()),
                       dict(checked_at=T.replace(tzinfo=None))):
            with self.subTest(kwargs=kwargs), self.assertRaises((TypeError, ValueError)):
                evaluate(**kwargs)

    def test_record_digest_independent_oracle_and_mutations(self):
        body = {
            "schema_version": 1,
            "scope": {"source_id": "fixture-source", "venue_entity": "fixture-venue",
                      "jurisdiction": "AU", "product": "spot", "origin": "synthetic"},
            "purpose": "internal_research", "status": "verified",
            "terms_revision": "fixture-v1", "evidence_id": "fixture-evidence",
            "evidence_sha256": EVIDENCE, "verified_at": "2026-01-01T00:00:00.000000Z",
            "expires_at": "2026-01-02T00:00:00.000000Z",
        }
        expected = hashlib.sha256(json.dumps(
            body, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")).hexdigest()
        self.assertEqual(RECORD.sha256, expected)
        for changes in (
            dict(scope=replace(SCOPE, jurisdiction="NZ")), dict(purpose=DataPurpose.TRAINING),
            dict(status=VerificationStatus.REVOKED), dict(terms_revision="fixture-v2"),
            dict(evidence_id="fixture-other"), dict(evidence_sha256="b" * 64),
            dict(verified_at=T + timedelta(seconds=1)),
            dict(expires_at=RECORD.expires_at + timedelta(seconds=1)),
        ):
            with self.subTest(changes=changes):
                self.assertNotEqual(replace(RECORD, **changes).sha256, expected)

    def test_utc_normalization_and_deterministic_multiple_denials(self):
        named_utc = timezone(timedelta(0), "named-utc")
        record = replace(RECORD, verified_at=T.astimezone(named_utc),
                         expires_at=RECORD.expires_at.astimezone(named_utc))
        self.assertIs(record.verified_at.tzinfo, timezone.utc)
        self.assertEqual(record.sha256, RECORD.sha256)
        self.assertEqual(evaluate(checked_at=T.astimezone(named_utc)), evaluate())
        denied = evaluate(request=replace(REQUEST, purpose=DataPurpose.TRAINING,
                                           evidence_id="other"), record=replace(
                    RECORD, status=VerificationStatus.REVOKED), checked_at=RECORD.expires_at)
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reasons, (
            SourceReason.PURPOSE_MISMATCH, SourceReason.EVIDENCE_MISMATCH,
            SourceReason.REVOKED_RIGHTS, SourceReason.EXPIRED,
        ))
