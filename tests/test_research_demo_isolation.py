"""WP42 synthetic isolation tuple checks; no transport or credentials."""
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.research_demo_isolation import (
    CredentialClass, RouteKind, FixtureBinding, IsolationManifest, ObservedBinding,
    IsolationReason, assess_isolation,
)

T=datetime(2026,1,1,tzinfo=timezone.utc)
PAPER=Scope("fixture-sleeve",Environment.PAPER)
DEMO=Scope("fixture-sleeve",Environment.DEMO)


def binding(scope=DEMO,route=RouteKind.DEMO_SHARED_HOST):
    prefix=f"fixture-{scope.environment.value}"
    return FixtureBinding(scope,scope,f"{prefix}-account-a",scope,f"{prefix}-db-a",
        scope,f"{prefix}-route-a",route,scope,f"{prefix}-mock-a",
        CredentialClass.PAPER_MOCK if scope.environment is Environment.PAPER else CredentialClass.DEMO_MOCK,True)


def manifest(demo=None):
    return IsolationManifest(1,"fixture-isolation-policy",1,T,T+timedelta(minutes=10),
        binding(PAPER,RouteKind.PAPER_LOCAL),demo or binding(),"a"*64)


def observed(policy,b=None,at=T+timedelta(seconds=1)):
    return ObservedBinding(policy.digest,b or policy.demo,at,"b"*64)


def assess(policy,observation,expected_scope=DEMO,**kwargs):
    args=dict(expected_scope=expected_scope,expected_manifest_digest=policy.digest,
              expected_observation_digest=observation.digest,now=T+timedelta(seconds=2))
    return assess_isolation(policy,observation,**(args|kwargs))


class DemoIsolationTests(unittest.TestCase):
    def test_complete_pinned_paper_demo_tuples_and_no_authority(self):
        p=manifest()
        for expected,b in ((PAPER,p.paper),(DEMO,p.demo)):
            o=observed(p,b)
            result=assess(p,o,expected)
            self.assertTrue(result.fixture_matches)
            self.assertFalse(result.incident)
            self.assertEqual(result.reasons,())
            self.assertEqual(result.manifest_digest,p.digest)
            self.assertEqual(result.observation_digest,o.digest)
            self.assertFalse(result.transport_attempted)
            self.assertFalse(result.submit_authorized)
            self.assertFalse(result.deployed_isolation_qualified)
            self.assertEqual(result,assess(p,o,expected))
            with self.assertRaises(FrozenInstanceError):
                result.submit_authorized=True
        self.assertNotEqual(p.paper.digest,p.demo.digest)

    def test_f21_wrong_route_key_flag_separately_deny(self):
        p=manifest()
        cases=(
            (replace(p.demo,credential_class=CredentialClass.PAPER_MOCK),IsolationReason.CREDENTIAL_MISMATCH),
            (replace(p.demo,credential_id=p.paper.credential_id),IsolationReason.CREDENTIAL_MISMATCH),
            (replace(p.demo,route_kind=RouteKind.PAPER_LOCAL),IsolationReason.ROUTE_MISMATCH),
            (replace(p.demo,route_id=p.paper.route_id),IsolationReason.ROUTE_MISMATCH),
            (replace(p.demo,simulated=False),IsolationReason.SIMULATION_FLAG_MISMATCH),
        )
        for b,reason in cases:
            with self.subTest(reason=reason,b=b):
                result=assess(p,observed(p,b))
                self.assertFalse(result.fixture_matches)
                self.assertTrue(result.incident)
                self.assertIn(reason,result.reasons)
                self.assertFalse(result.transport_attempted)

    def test_f55_same_symbolic_host_missing_flag_fails_closed(self):
        p=manifest(binding(route=RouteKind.DEMO_SHARED_HOST))
        self.assertTrue(assess(p,observed(p)).fixture_matches)
        missing=observed(p,replace(p.demo,simulated=None))
        result=assess(p,missing)
        self.assertIn(IsolationReason.SIMULATION_FLAG_MISMATCH,result.reasons)
        self.assertFalse(result.fixture_matches)
        self.assertFalse(result.transport_attempted)
        other=manifest(binding(route=RouteKind.DEMO_SEPARATE))
        self.assertTrue(assess(other,observed(other)).fixture_matches)
        self.assertFalse(assess(other,observed(other,p.demo)).fixture_matches)

    def test_cross_sleeve_and_resource_namespace_mismatch(self):
        p=manifest()
        other=Scope("fixture-other-sleeve",Environment.DEMO)
        for field,value,reason in (
            ("account_scope",PAPER,IsolationReason.ACCOUNT_MISMATCH),
            ("database_scope",other,IsolationReason.DATABASE_MISMATCH),
            ("route_scope",PAPER,IsolationReason.ROUTE_MISMATCH),
            ("credential_scope",other,IsolationReason.CREDENTIAL_MISMATCH),
            ("account_id",p.paper.account_id,IsolationReason.ACCOUNT_MISMATCH),
            ("database_namespace",p.paper.database_namespace,IsolationReason.DATABASE_MISMATCH),
            ("scope",Scope(DEMO.sleeve,Environment.SUPERVISED_LIVE),IsolationReason.SCOPE_MISMATCH),
        ):
            with self.subTest(field=field):
                result=assess(p,observed(p,replace(p.demo,**{field:value})))
                self.assertIn(reason,result.reasons)
                self.assertFalse(result.fixture_matches)
        self.assertFalse(assess(p,observed(p,p.paper)).fixture_matches)

    def test_independent_digest_binding_and_explicit_freshness(self):
        p=manifest(); o=observed(p)
        for overrides,reason in (
            ({"expected_manifest_digest":"0"*64},IsolationReason.PIN_MISMATCH),
            ({"expected_observation_digest":"0"*64},IsolationReason.PIN_MISMATCH),
            ({"now":T+timedelta(seconds=62)},IsolationReason.STALE_OR_FUTURE),
            ({"now":T},IsolationReason.STALE_OR_FUTURE),
            ({"now":p.expires_at},IsolationReason.STALE_OR_FUTURE),
        ):
            with self.subTest(overrides=overrides):
                result=assess(p,o,**overrides)
                self.assertIn(reason,result.reasons)
                self.assertFalse(result.fixture_matches)
        self.assertTrue(assess(p,o,now=T+timedelta(seconds=61)).fixture_matches)
        changed=replace(o,binding=replace(o.binding,simulated=False))
        result=assess(p,changed,expected_observation_digest=o.digest)
        self.assertIn(IsolationReason.PIN_MISMATCH,result.reasons)
        self.assertIn(IsolationReason.SIMULATION_FLAG_MISMATCH,result.reasons)
        wrong=replace(o,manifest_digest="c"*64)
        self.assertIn(IsolationReason.PIN_MISMATCH,assess(p,wrong).reasons)

    def test_policy_approval_rejects_mixed_or_aliased_resources(self):
        p=manifest()
        for replacement in (replace(p.demo,credential_id=p.paper.credential_id),
                            replace(p.demo,database_scope=PAPER),
                            replace(p.demo,route_kind=RouteKind.PAPER_LOCAL),
                            replace(p.demo,simulated=False),
                            replace(p.demo,account_id=p.demo.database_namespace),
                            replace(p.demo,scope=PAPER)):
            with self.subTest(replacement=replacement),self.assertRaises(ValueError):
                replace(p,demo=replacement)
        for changes in ({"schema_version":True},{"revision":0},{"expires_at":T},
                        {"expires_at":T+timedelta(days=2)},{"evidence_digest":"bad"}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                replace(p,**changes)

    def test_fixture_identifiers_only_and_no_implicit_defaults(self):
        p=manifest()
        for changes in ({"account_id":"real-account"},{"route_id":"https://invalid.local"},
                        {"credential_id":"not-fixture"},{"database_namespace":"postgres://invalid"},
                        {"simulated":1},{"route_kind":"demo"},{"credential_class":"mock"},
                        {"account_scope":None}):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(p.demo,**changes)
        with self.assertRaises(ValueError):
            assess(p,observed(p),expected_scope=Scope("fixture-sleeve",Environment.HISTORICAL))
        with self.assertRaises(ValueError):
            assess(p,observed(p),expected_observation_digest="bad")
        with self.assertRaises(ValueError):
            replace(observed(p),observed_at=datetime(2026,1,1))

    def test_independent_evidence_cannot_alias_other_environment_or_manifest(self):
        p=manifest(); o=observed(p)
        for pin in (p.evidence_digest,p.digest,p.paper.digest,p.demo.digest):
            with self.subTest(pin=pin):
                result=assess(p,replace(o,evidence_digest=pin))
                self.assertIn(IsolationReason.EVIDENCE_ALIAS,result.reasons)
                self.assertFalse(result.fixture_matches)
        for pin in (p.paper.digest,p.demo.digest):
            with self.assertRaises(ValueError):
                replace(p,evidence_digest=pin)

    def test_exact_single_and_combined_mixed_environment_oracles(self):
        from itertools import product
        p=manifest()
        # Exhaust all independent combinations of six wrong fixture dimensions;
        # not just the first mismatch: every affected tuple component is visible.
        mutations=(
            ("account_id",p.paper.account_id,IsolationReason.ACCOUNT_MISMATCH),
            ("database_namespace",p.paper.database_namespace,IsolationReason.DATABASE_MISMATCH),
            ("route_id",p.paper.route_id,IsolationReason.ROUTE_MISMATCH),
            ("credential_id",p.paper.credential_id,IsolationReason.CREDENTIAL_MISMATCH),
            ("simulated",None,IsolationReason.SIMULATION_FLAG_MISMATCH),
            ("scope",PAPER,IsolationReason.SCOPE_MISMATCH),
        )
        for bits in product((False,True),repeat=len(mutations)):
            altered={field:value for flag,(field,value,_) in zip(bits,mutations) if flag}
            oracle={reason for flag,(_,_,reason) in zip(bits,mutations) if flag}
            result=assess(p,observed(p,replace(p.demo,**altered)))
            self.assertEqual(set(result.reasons),oracle)
            self.assertEqual(result.fixture_matches,not oracle)
            self.assertFalse(result.submit_authorized or result.transport_attempted)

    def test_manifest_boundary_and_wrong_types(self):
        p=manifest(); o=observed(p)
        for changed in ({"paper":None},{"demo":None},
                        {"demo":replace(p.demo,account_id="fixture-demo-account-")},
                        {"demo":replace(p.demo,route_kind=RouteKind.UNQUALIFIED)},
                        {"demo":replace(p.demo,credential_class=CredentialClass.UNQUALIFIED)}):
            with self.assertRaises(ValueError):
                replace(p,**changed)
        for bad in (None,object()):
            with self.assertRaises(TypeError):
                assess_isolation(p,bad,expected_scope=DEMO,expected_manifest_digest=p.digest,
                                 expected_observation_digest=o.digest,now=T)
            with self.assertRaises(TypeError):
                replace(o,binding=bad)
        other=Scope("fixture-other",Environment.DEMO)
        self.assertIn(IsolationReason.SCOPE_MISMATCH,assess(p,o,other).reasons)
        with self.assertRaises(TypeError):
            assess(p,o,None)
        with self.assertRaises(ValueError):
            replace(p.demo,scope=Scope("not-fixture",Environment.DEMO))
        stale=observed(p,at=T-timedelta(microseconds=1))
        self.assertIn(IsolationReason.STALE_OR_FUTURE,assess(p,stale).reasons)
        self.assertNotEqual(p.digest,replace(p,revision=2).digest)

    def test_receipt_digest_binds_pins_exact_flag_and_disposition(self):
        p=manifest(); o=observed(p)
        matched=assess(p,o)
        self.assertEqual(len(matched.digest),64)
        self.assertEqual(matched.digest,assess(p,o).digest)
        denied_false=assess(p,observed(p,replace(p.demo,simulated=False)))
        denied_missing=assess(p,observed(p,replace(p.demo,simulated=None)))
        self.assertEqual(denied_false.reasons,denied_missing.reasons)
        self.assertNotEqual(denied_false.digest,denied_missing.digest)
        wrong_pin=assess(p,o,expected_manifest_digest="0"*64)
        self.assertNotEqual(matched.digest,wrong_pin.digest)
        self.assertNotEqual(denied_false.digest,replace(denied_false,reasons=()).digest)
        before=matched.digest
        with self.assertRaisesRegex((TypeError,ValueError), "init=False"):
            replace(matched,submit_authorized=True)
        self.assertFalse(matched.submit_authorized)
        self.assertEqual(matched.digest,before)

    def test_detached_receipt_pin_mismatch_cannot_report_fixture_match(self):
        p=manifest(); o=observed(p)
        result=assess(p,o)
        for changed in (replace(result,expected_manifest_digest="f"*64),
                        replace(result,expected_observation_digest="f"*64)):
            self.assertFalse(changed.fixture_matches)
            self.assertTrue(changed.incident)
            self.assertFalse(changed.submit_authorized)
            self.assertNotEqual(changed.digest,result.digest)

    def test_detached_receipt_verification_recomputes_from_independent_inputs(self):
        from ai_quant.research_demo_isolation import verify_isolation_receipt
        p=manifest(); o=observed(p)
        result=assess(p,o)
        def verify(receipt,observation=o,**changes):
            args=dict(expected_scope=DEMO,expected_manifest_digest=p.digest,
                expected_observation_digest=observation.digest,now=T+timedelta(seconds=2),
                expected_receipt_digest=receipt.digest)
            return verify_isolation_receipt(receipt,p,observation,**(args|changes))
        self.assertTrue(verify(result))
        self.assertFalse(verify(result,expected_receipt_digest="f"*64))
        self.assertFalse(verify(replace(result,expected_manifest_digest="f"*64)))
        changed=observed(p,replace(p.demo,simulated=False))
        denied=assess(p,changed)
        self.assertTrue(verify(denied,changed))
        self.assertFalse(verify(replace(denied,reasons=()),changed))
        self.assertFalse(verify(result,changed))
        self.assertFalse(verify(result,now=T+timedelta(seconds=3)))

    def test_detached_verifier_rejects_wrong_type_and_noncanonical_clock(self):
        from ai_quant.research_demo_isolation import verify_isolation_receipt
        p=manifest(); o=observed(p); result=assess(p,o)
        args=dict(expected_scope=DEMO,expected_manifest_digest=p.digest,
            expected_observation_digest=o.digest,expected_receipt_digest=result.digest,
            now=T+timedelta(seconds=2))
        self.assertFalse(verify_isolation_receipt(None,p,o,**args))
        shifted=replace(result,checked_at=result.checked_at.astimezone(timezone(timedelta(hours=1))))
        self.assertEqual(shifted,result)
        self.assertFalse(verify_isolation_receipt(shifted,p,o,**args))
        with self.assertRaises(ValueError):
            verify_isolation_receipt(result,p,o,**(args|{"expected_receipt_digest":"bad"}))
