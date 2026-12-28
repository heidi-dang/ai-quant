"""Exact synthetic entity/account/product eligibility fixtures, not real entitlements."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from ai_quant.domain import Environment
from ai_quant.source_policy import MarketProduct, SourceOrigin, VerificationStatus
from ai_quant.paper_eligibility import (
    AccountClass, EligibilityScope, EligibilityRecord, EligibilityRegistry,
    EligibilityReason, assess_eligibility,
)

T = datetime(2026, 1, 1, tzinfo=timezone.utc)
S = EligibilityScope("AU", "fixture-venue", "fixture-account", AccountClass.RETAIL,
                     MarketProduct.SPOT, Environment.PAPER, SourceOrigin.SYNTHETIC)
R = EligibilityRecord(S, 1, "fixture-terms", VerificationStatus.VERIFIED, T,
                      T+timedelta(minutes=10), "a"*64, frozenset({AccountClass.RETAIL}))


def assess(registry, scope=S, record=R, at=T+timedelta(minutes=1)):
    return assess_eligibility(registry, scope, terms_revision=record.terms_revision,
                              expected_version=record.version, expected_digest=record.sha256, now=at)


class EligibilityTests(unittest.TestCase):
    def test_synthetic_current_record_only(self):
        registry=EligibilityRegistry((R,))
        result=assess(registry)
        self.assertTrue(result.fixture_eligible)
        self.assertFalse(result.actionable)
        self.assertEqual(result.reason,EligibilityReason.FIXTURE_ONLY)
        self.assertEqual(result.record_digest,R.sha256)
        self.assertEqual(assess(registry),result)

    def test_exact_scope_product_country_account_entity_and_mode(self):
        for scope in (replace(S,jurisdiction="NZ"),replace(S,entity="fixture-other"),
                      replace(S,account_id="fixture-other"),replace(S,account_class=AccountClass.WHOLESALE),
                      replace(S,product=MarketProduct.PERPETUAL),replace(S,environment=Environment.HISTORICAL)):
            with self.subTest(scope=scope):
                self.assertIs(assess(EligibilityRegistry((R,)),scope).reason,EligibilityReason.MISSING)

    def test_f20_retail_wholesale_only_product_rejected(self):
        scope=replace(S,product=MarketProduct.PERPETUAL)
        record=replace(R,scope=scope,allowed_account_classes=frozenset({AccountClass.WHOLESALE}))
        result=assess(EligibilityRegistry((record,)),scope,record)
        self.assertIs(result.reason,EligibilityReason.ACCOUNT_CLASS)
        self.assertFalse(result.fixture_eligible)

    def test_expiry_future_unknown_and_revoked(self):
        self.assertIs(assess(EligibilityRegistry((R,)),at=R.expires_at).reason,EligibilityReason.EXPIRED)
        self.assertIs(assess(EligibilityRegistry((R,)),at=T-timedelta(seconds=1)).reason,EligibilityReason.FUTURE)
        for status,reason in ((VerificationStatus.UNKNOWN,EligibilityReason.UNKNOWN),(VerificationStatus.REVOKED,EligibilityReason.REVOKED)):
            record=replace(R,status=status)
            self.assertIs(assess(EligibilityRegistry((record,)),record=record).reason,reason)

    def test_current_revision_cannot_fall_back_after_revocation(self):
        revoked=replace(R,version=2,terms_revision="fixture-new-terms",status=VerificationStatus.REVOKED,
                        verified_at=T+timedelta(seconds=5))
        registry=EligibilityRegistry((R,revoked))
        self.assertIs(assess(registry).reason,EligibilityReason.PIN_MISMATCH)
        self.assertIs(assess(registry,record=revoked).reason,EligibilityReason.REVOKED)
        self.assertEqual(registry,EligibilityRegistry((R,revoked)))

    def test_external_demo_live_denied_even_if_asserted_verified(self):
        for scope in (replace(S,origin=SourceOrigin.EXTERNAL),replace(S,environment=Environment.DEMO),
                      replace(S,environment=Environment.SUPERVISED_LIVE),replace(S,environment=Environment.AUTONOMOUS_LIVE)):
            record=replace(R,scope=scope)
            self.assertIs(assess(EligibilityRegistry((record,)),scope,record).reason,EligibilityReason.EXTERNAL_UNQUALIFIED)

    def test_duplicate_gap_and_clock_reversal_rejected(self):
        for rows in ((R,R),(R,replace(R,version=3)),(R,replace(R,version=2,verified_at=T-timedelta(seconds=1)))):
            with self.assertRaises(ValueError): EligibilityRegistry(rows)
        with self.assertRaises(ValueError): EligibilityRegistry((replace(R,version=2),))

    def test_invalid_types_fail_closed(self):
        for obj,changes in ((S,{"jurisdiction":"au"}),(S,{"entity":"real-venue"}),
                            (S,{"account_class":"retail"}),(R,{"version":True}),
                            (R,{"evidence_sha256":"bad"}),(R,{"expires_at":T}),
                            (R,{"allowed_account_classes":{AccountClass.RETAIL}})):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(obj,**changes)
        with self.assertRaises(ValueError): assess_eligibility(EligibilityRegistry((R,)),S,terms_revision=R.terms_revision,expected_version=1,expected_digest="bad",now=T)

    def test_record_and_registry_explicit_types_and_bounds(self):
        for obj,changes in ((S,{"entity":""}),(S,{"account_id":"x"*65}),
                            (R,{"scope":None}),(R,{"status":"verified"}),
                            (R,{"version":10001}),(R,{"terms_revision":""}),
                            (R,{"expires_at":T+timedelta(days=367)})):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(obj,**changes)
        for rows in ([R],(R,)*10001,(None,)):
            with self.subTest(length=len(rows)),self.assertRaises((ValueError,TypeError)):
                EligibilityRegistry(rows)
        with self.assertRaises(TypeError):
            assess(None)
