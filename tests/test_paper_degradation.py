"""Synthetic per-capability degradation and reduction-review fixtures."""
from dataclasses import replace
from datetime import timedelta, datetime, timezone
import unittest

from ai_quant.paper_eligibility import EligibilityRegistry, assess_eligibility
from ai_quant.paper_degradation import (CapabilityHealth, ProtectionStatus, HealthEvidence,
                                      CapabilityReason, assess_capabilities)
from tests.test_paper_eligibility import S, R, T

NOW=T+timedelta(seconds=10)
REG=EligibilityRegistry((R,))
GOOD=CapabilityHealth.HEALTHY
BAD=CapabilityHealth.UNAVAILABLE
UNKNOWN=CapabilityHealth.UNKNOWN
E=HealthEvidence(S,NOW,NOW+timedelta(seconds=30),R.sha256,GOOD,GOOD,GOOD,GOOD,GOOD,
                 GOOD,True,ProtectionStatus.QUALIFIED_REDUCTION,"d"*64)


def evaluate(evidence=E,registry=REG,now=NOW,**kwargs):
    return assess_capabilities(evidence,registry,requested_scope=kwargs.get("scope",S),
        expected_evidence_digest=kwargs.get("pin",evidence.sha256),terms_revision=R.terms_revision,
        expected_eligibility_version=R.version,expected_eligibility_digest=R.sha256,now=now)


class DegradationTests(unittest.TestCase):
    def test_healthy_fixture_separates_no_actual_authority(self):
        d=evaluate()
        self.assertTrue(d.local_monitoring)
        self.assertTrue(d.research_ready)
        self.assertTrue(d.entry_review_ready)
        self.assertTrue(d.reduction_review_ready)
        self.assertFalse(d.actionable)
        self.assertFalse(d.cancel_protection)

    def test_f18_dot_unavailable_does_not_stop_local_monitoring_or_reduction_review(self):
        d=evaluate(replace(E,dot=BAD))
        self.assertTrue(d.local_monitoring)
        self.assertTrue(d.research_ready)
        self.assertFalse(d.entry_review_ready)
        self.assertTrue(d.reduction_review_ready)
        self.assertFalse(d.cancel_protection)

    def test_f22_unknown_protection_pauses_entry_keeps_protection(self):
        d=evaluate(replace(E,protection=ProtectionStatus.UNKNOWN))
        self.assertFalse(d.entry_review_ready)
        self.assertFalse(d.reduction_review_ready)
        self.assertFalse(d.cancel_protection)
        self.assertIn(CapabilityReason.PROTECTION_UNKNOWN,d.reasons)

    def test_market_and_model_unavailable_does_not_claim_reduce_unconditionally(self):
        for changes in ({"market":BAD},{"risk":BAD},{"rights":UNKNOWN}):
            d=evaluate(replace(E,**changes))
            self.assertFalse(d.entry_review_ready)
            self.assertTrue(d.reduction_review_ready)
        for changes in ({"ledger":UNKNOWN},{"venue":BAD},{"known_position":False}):
            d=evaluate(replace(E,**changes))
            self.assertFalse(d.entry_review_ready)
            self.assertFalse(d.reduction_review_ready)
        self.assertFalse(evaluate(replace(E,venue=BAD)).cancel_protection)

    def test_f20_unknown_eligibility_never_allows_entry(self):
        d=evaluate(registry=EligibilityRegistry(()))
        self.assertFalse(d.entry_review_ready)
        self.assertIn(CapabilityReason.ELIGIBILITY_UNQUALIFIED,d.reasons)
        self.assertTrue(d.local_monitoring)
        self.assertFalse(d.actionable)

    def test_scope_pins_and_freshness(self):
        for d in (evaluate(pin="a"*64),evaluate(now=E.expires_at),evaluate(now=NOW-timedelta(seconds=1)),
                  evaluate(scope=replace(S,account_id="fixture-other"))):
            self.assertFalse(d.research_ready)
            self.assertFalse(d.entry_review_ready)
            self.assertFalse(d.reduction_review_ready)
            self.assertFalse(d.cancel_protection)

    def test_other_venue_status_not_inherited(self):
        d=evaluate(replace(E,scope=replace(S,entity="fixture-other")))
        self.assertFalse(d.entry_review_ready)
        self.assertFalse(d.reduction_review_ready)

    def test_malformed_flags_and_unbounded_freshness_reject(self):
        for changes in ({"risk":True},{"known_position":1},{"protection":"qualified"},
                        {"expires_at":NOW},{"expires_at":NOW+timedelta(days=1)},
                        {"eligibility_digest":"bad"}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(E,**changes)

    def test_typed_context_and_external_mode_never_qualified(self):
        from ai_quant.domain import Environment
        with self.assertRaises(TypeError):
            evaluate(registry=None)
        for environment in (Environment.DEMO,Environment.SUPERVISED_LIVE):
            scope=replace(S,environment=environment)
            evidence=replace(E,scope=scope)
            result=evaluate(evidence,scope=scope)
            self.assertEqual(result.reasons,(CapabilityReason.EXTERNAL_UNQUALIFIED,))
            self.assertFalse(result.local_monitoring)
            self.assertFalse(result.reduction_review_ready)
            self.assertFalse(result.actionable)
            self.assertFalse(result.cancel_protection)

    def test_full_health_matrix_independent_expected_review_flags(self):
        from itertools import product
        fields=("dot","market","risk","rights","ledger","venue")
        for states in product((GOOD,BAD,UNKNOWN),repeat=len(fields)):
            evidence=replace(E,**dict(zip(fields,states)))
            result=evaluate(evidence)
            self.assertTrue(result.local_monitoring)
            self.assertEqual(result.entry_review_ready,all(s is GOOD for s in states))
            self.assertEqual(result.research_ready,states[1] is GOOD and states[3] is GOOD)
            self.assertEqual(result.reduction_review_ready,states[4] is GOOD and states[5] is GOOD)
            self.assertFalse(result.actionable)
            self.assertFalse(result.cancel_protection)
