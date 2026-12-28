"""Causal trial roster and canonical discovery integrity regressions."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
import unittest

from ai_quant.research_discovery import check_trial_completeness, parse_declaration, TemplateFamily
from ai_quant.research_trial_control import EvidencePartition, SampleScore, ScoreEvidence, TrialStatus
from tests import test_research_discovery as fixture


class DiscoveryIntegrityTests(unittest.TestCase):
    def test_mismatched_and_pre_registration_scores_cannot_complete_roster(self):
        d=fixture.declaration()
        trials=tuple(fixture.result(s) for s in d.candidate_specs)
        bogus=ScoreEvidence("f"*64,"e"*64,EvidencePartition.DEVELOPMENT,
            (SampleScore("undeclared",Decimal("1")),),fixture.T-timedelta(seconds=1),"9"*64)
        changed=replace(trials[0],status=TrialStatus.COMPLETE,scores=bogus)
        with self.assertRaises(ValueError):
            check_trial_completeness(d,(changed,*trials[1:]),trial_plan=fixture.trial_plan(d),expected_declaration_sha256=d.sha256,
                expected_plan_sha256=fixture.PLAN,expected_scope=fixture.SCOPE,checked_at=fixture.T+timedelta(hours=1))

    def test_aliased_evidence_cannot_complete_independent_candidates(self):
        d=fixture.declaration()
        trials=tuple(fixture.result(s) for s in d.candidate_specs)
        trials=tuple(replace(t,evidence_sha256=trials[0].evidence_sha256) for t in trials)
        self.assertEqual(len({t.evidence_sha256 for t in trials}),1)
        with self.assertRaises(ValueError):
            check_trial_completeness(d,trials,trial_plan=fixture.trial_plan(d),expected_declaration_sha256=d.sha256,
                expected_plan_sha256=fixture.PLAN,expected_scope=fixture.SCOPE,checked_at=fixture.T+timedelta(hours=1))

    def check(self,d,plan,trials,**options):
        args={"trial_plan":plan,"expected_declaration_sha256":d.sha256,"expected_plan_sha256":plan.sha256,
              "expected_scope":d.scope,"checked_at":fixture.T+timedelta(hours=1)}
        return check_trial_completeness(d,trials,**(args|options))

    def material(self):
        d=fixture.declaration()
        p=fixture.trial_plan(d)
        trials=tuple(fixture.result(s) for s in d.candidate_specs)
        return d,p,trials

    def complete_trial(self,plan,trial,source,**overrides):
        params=dict(dataset_sha256=plan.dataset.sha256,protocol_sha256=plan.protocol_sha256,
                    partition=EvidencePartition.DEVELOPMENT,scores=tuple(
                      SampleScore(identity,Decimal("1")) for identity in plan.split.validation_ids),
                    observed_at=trial.observed_at,source_sha256=source)
        return replace(trial,status=TrialStatus.COMPLETE,scores=ScoreEvidence(**(params|overrides)))

    def test_exact_plan_preimage_and_sample_membership(self):
        d,p,trials=self.material()
        for changed in (replace(p,scope=fixture.Scope("other",fixture.Environment.HISTORICAL)),
                        replace(p,protocol_sha256="9"*64),
                        replace(p,candidates=p.candidates[:-1]),
                        replace(p,registered_at=fixture.T+timedelta(minutes=10))):
            with self.subTest(changed=changed),self.assertRaises(ValueError):
                self.check(d,changed,trials)
        valid=self.complete_trial(p,trials[0],"9"*64)
        for bad in (replace(valid.scores,dataset_sha256="0"*64),
                    replace(valid.scores,protocol_sha256="0"*64),
                    replace(valid.scores,scores=tuple(reversed(valid.scores.scores))),
                    replace(valid.scores,observed_at=p.registered_at-timedelta(seconds=1))):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                self.check(d,p,(replace(valid,scores=bad),*trials[1:]))
        other_d=replace(d,evidence_as_of=d.evidence_as_of+timedelta(microseconds=1))
        revised=fixture.trial_plan(other_d)
        with self.assertRaises(ValueError):
            self.check(other_d,revised,tuple(fixture.result(s,plan_sha256=revised.sha256) for s in other_d.candidate_specs))
        with self.assertRaises(TypeError):
            self.check(d,p,trials,trial_plan=None)
        with self.assertRaises(ValueError):
            self.check(d,p,trials,expected_plan_sha256="0"*64)

    def test_equal_scores_distinct_evidence_and_alias_rejection(self):
        d,p,trials=self.material()
        first=self.complete_trial(p,trials[0],"9"*64)
        second=self.complete_trial(p,trials[1],"8"*64)
        valid=self.check(d,p,(first,second,*trials[2:]))
        self.assertTrue(valid.complete)
        self.assertEqual(first.scores.scores,second.scores.scores)
        with self.assertRaises(ValueError):
            self.check(d,p,(first,replace(second,scores=first.scores),*trials[2:]))
        # Baseline must not masquerade as a candidate evidence receipt.
        revised=replace(p,development_baseline_sha256=first.scores.sha256)
        relabelled=tuple(replace(t,plan_sha256=revised.sha256) for t in (first,second,*trials[2:]))
        with self.assertRaisesRegex(ValueError,"baseline"):
            self.check(d,revised,relabelled)

    def test_receipt_constructor_checks_independent_preimages(self):
        d,p,trials=self.material()
        receipt=self.check(d,p,trials)
        for changes in ({"declaration":None},{"scope":fixture.Scope("other",fixture.Environment.HISTORICAL)},
                        {"declaration_sha256":"0"*64},{"checked_at":fixture.T-timedelta(seconds=1)},
                        {"candidate_ids":receipt.candidate_ids[:-1]},
                        {"trial_sha256s":receipt.trial_sha256s[:-1]},
                        {"trial_results":trials[:-1]},{"trial_plan":None}):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(receipt,**changes)
        self.assertEqual(receipt,self.check(d,p,tuple(reversed(trials))))

    def test_strict_parser_rejects_malformed_canonical_inputs(self):
        d=fixture.declaration()
        body=json.loads(d.canonical_bytes())
        variants=(
            body|{"schema_version":True},body|{"kind":"unknown"},
            body|{"scope":[]},body|{"candidates":{}},
            body|{"registered_at":1},body|{"registered_at":"bad"},
            body|{"registered_at":body["registered_at"].replace("Z","+00:00")},
            body|{"candidates":[{}]},
            body|{"candidates":[body["candidates"][0]|{"candidate_id":1},*body["candidates"][1:]]},
            body|{"candidates":[body["candidates"][0]|{"lookback_bars":True},*body["candidates"][1:]]},
            body|{"candidates":[body["candidates"][0]|{"candidate_id":"alias"},*body["candidates"][1:]]},
            body|{"candidates":list(reversed(body["candidates"]))},
        )
        for variant in variants:
            with self.subTest(variant=variant),self.assertRaises((TypeError,ValueError)):
                parse_declaration(json.dumps(variant,sort_keys=True,separators=(",",":")).encode(),
                    expected_sha256=d.sha256,expected_scope=d.scope)
        for wire in (b"\xff",b"{",b'{"number":1.2}',b'{"number":NaN}'):
            with self.assertRaises(ValueError):
                parse_declaration(wire,expected_sha256=d.sha256,expected_scope=d.scope)
        with self.assertRaises(ValueError):
            parse_declaration(d.canonical_bytes(),expected_sha256=d.sha256,
                expected_scope=fixture.Scope("other",fixture.Environment.PAPER))

    def test_one_family_finite_complete_roster_and_trial_status(self):
        d=fixture.declaration(families=(TemplateFamily.MOMENTUM,))
        p=fixture.trial_plan(d)
        trials=tuple(fixture.result(s,plan_sha256=p.sha256) for s in d.candidate_specs)
        trials=(replace(trials[0],status=TrialStatus.FAILED),*trials[1:])
        self.assertTrue(self.check(d,p,trials).complete)
        with self.assertRaises(ValueError):
            self.check(d,p,(replace(trials[0],partition=EvidencePartition.HOLDOUT),*trials[1:]))
        with self.assertRaises(TypeError):
            self.check(d,p,(None,*trials[1:]))
        with self.assertRaises(ValueError):
            self.check(d,p,trials,checked_at=fixture.T+timedelta(days=31))

    def test_public_roster_and_duplicate_trial_identity_boundaries(self):
        d,p,trials=self.material()
        for candidates in ([],(),(None,),d.candidates*2):
            with self.assertRaises(ValueError):
                replace(d,candidates=candidates)
        with self.assertRaises(TypeError):
            check_trial_completeness(None,trials,trial_plan=p,expected_declaration_sha256=d.sha256,
                expected_plan_sha256=p.sha256,expected_scope=d.scope,checked_at=fixture.T)
        with self.assertRaises(ValueError):
            self.check(d,p,(trials[0],trials[0],*trials[2:]))

    def test_trial_receipt_cannot_alias_baseline_or_declaration_plan(self):
        d,p,trials=self.material()
        for pin in (p.development_baseline_sha256,p.holdout_baseline_sha256,p.sha256):
            with self.subTest(pin=pin),self.assertRaises(ValueError):
                self.check(d,p,(replace(trials[0],evidence_sha256=pin),*trials[1:]))

    def test_constructor_rejects_noncanonical_trial_preimage_order(self):
        d,p,trials=self.material()
        receipt=self.check(d,p,trials)
        with self.assertRaises(ValueError):
            replace(receipt,trial_results=tuple(reversed(receipt.trial_results)))
