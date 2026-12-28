"""WP83 bounded synthetic acquisition plan, no external worker."""
from dataclasses import FrozenInstanceError, replace
from datetime import timedelta
from hashlib import sha256
import unittest

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope
from ai_quant.research_knowledge import (
    KnowledgeRegistry, KnowledgePurpose, DispositionReason, revise_source, revoke_source, quarantine_source,
)
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, SourceScope, VerificationStatus,
)
from ai_quant.research_acquisition_plan import (
    AcquisitionPlan, SourceApproval, CurrentRights, Attempt, AttemptOutcome, PinnedAttempt,
    SlotStatus, PlanReason, project_acquisition,
)
from tests import test_research_knowledge as knowledge

T=knowledge.REGISTERED
SCOPE=knowledge.SCOPE
DUE=T+timedelta(seconds=10)
END=T+timedelta(seconds=40)
PURPOSES=(DataPurpose.COLLECTION,DataPurpose.RETENTION,DataPurpose.INTERNAL_RESEARCH)


def material(count=1):
    registry=KnowledgeRegistry()
    approvals=[]; rights=[]
    for n in range(count):
        content=f"opaque synthetic source-{n}".encode()
        item=knowledge.source(source_id=f"fixture-acquisition-{n}",content=content,
                              content_sha256=sha256(content).hexdigest())
        registry=knowledge.register(registry,**knowledge.material(item))
        scope=SourceScope(item.source_id,"fixture-publisher","AU",MarketProduct.SPOT,SourceOrigin.SYNTHETIC)
        requests=tuple(RightsRequest(scope,p,item.rights_revision,f"fixture-rights-{p.value}",
                           item.rights_evidence_sha256 if p is DataPurpose.COLLECTION else canonical_hash({"purpose":p.value}))
                       for p in PURPOSES)
        issued=tuple(RightsRecord(1,r.scope,r.purpose,VerificationStatus.VERIFIED,r.terms_revision,
            r.evidence_id,r.evidence_sha256,T-timedelta(seconds=1),T+timedelta(days=1)) for r in requests)
        approvals.append(SourceApproval(item.source_id,item.version,item.sha256,KnowledgePurpose.RESEARCH,requests,issued))
        rights.extend(issued)
    return registry,tuple(approvals),CurrentRights(tuple(rights))


def plan(approvals,**kwargs):
    return AcquisitionPlan(**({"plan_id":"fixture-plan","scope":SCOPE,"sources":approvals,
        "issued_at":T,"first_due_at":DUE,"cutoff":END,"interval_seconds":10,"max_due_per_check":2}|kwargs))


def project(p,registry,rights,attempts=(),now=DUE,slots=2,**overrides):
    args={"expected_plan_digest":p.digest,"expected_registry_digest":registry.sha256,
          "expected_rights_digest":rights.digest,"now":now,"available_slots":slots}
    return project_acquisition(p,registry,rights,tuple(PinnedAttempt(a,a.digest) for a in attempts),
                               **(args|overrides))


def attempt(p,a,due=DUE,*,status=AttemptOutcome.CONTENT_OBSERVED,content="c"*64,
            event_id="event-1",source_event_id="receipt-1"):
    return Attempt(p.digest,a.source_id,a.version,a.source_digest,due,due,event_id,source_event_id,
                   status,canonical_hash({"event":event_id}),content if status is AttemptOutcome.CONTENT_OBSERVED else None)


class AcquisitionPlanTests(unittest.TestCase):
    def test_finite_due_intervals_cutoff_and_backpressure(self):
        registry,approvals,rights=material(2)
        p=plan(approvals)
        before=project(p,registry,rights,now=DUE-timedelta(seconds=1))
        self.assertEqual([row.status for row in before.slots],[SlotStatus.NOT_DUE]*6)
        first=project(p,registry,rights,slots=1)
        self.assertEqual([row.status for row in first.slots],[
            SlotStatus.DUE,SlotStatus.DEFERRED,SlotStatus.NOT_DUE,SlotStatus.NOT_DUE,
            SlotStatus.NOT_DUE,SlotStatus.NOT_DUE])
        self.assertFalse(first.execution_allowed)
        self.assertFalse(first.scheduling_allowed)
        self.assertEqual(first,project(p,registry,rights,slots=1))
        at_cutoff=project(p,registry,rights,now=END)
        self.assertEqual([row.status for row in at_cutoff.slots],[SlotStatus.EXPIRED]*6)
        with self.assertRaises(FrozenInstanceError):
            first.execution_allowed=True

    def test_dedup_changed_content_review_and_retained_failures(self):
        registry,approvals,rights=material()
        p=plan(approvals)
        a=approvals[0]
        initial=attempt(p,a,content=registry.entries[0].source.content_sha256)
        changed=attempt(p,a,DUE+timedelta(seconds=10),event_id="event-2",source_event_id="receipt-2")
        repeat=attempt(p,a,DUE+timedelta(seconds=20),event_id="event-3",source_event_id="receipt-3")
        r=project(p,registry,rights,(repeat,changed,initial,changed),now=END)
        self.assertEqual([s.status for s in r.slots],[SlotStatus.DUPLICATE,SlotStatus.REVIEW_REQUIRED,SlotStatus.DUPLICATE])
        self.assertEqual(r.observed_count,3)
        self.assertEqual(r.new_review_count,1)
        self.assertEqual(r,project(p,registry,rights,(initial,changed,repeat),now=END))
        failed=attempt(p,a,status=AttemptOutcome.FAILED)
        denied=attempt(p,a,DUE+timedelta(seconds=10),status=AttemptOutcome.DENIED,
                       event_id="event-2",source_event_id="receipt-2")
        result=project(p,registry,rights,(failed,denied),now=DUE+timedelta(seconds=10))
        self.assertEqual([s.status for s in result.slots],[SlotStatus.FAILED,SlotStatus.DENIED,SlotStatus.NOT_DUE])
        self.assertEqual(result.observed_count,2)
        self.assertEqual(result.new_review_count,0)
        self.assertEqual(registry.entries[0].source.version,1)

    def test_revocation_propagates_without_erasing_historical_attempt(self):
        registry,approvals,rights=material()
        p=plan(approvals)
        a=approvals[0]
        seen=attempt(p,a)
        later=DUE+timedelta(seconds=10)
        revoked=CurrentRights(tuple(replace(r,status=VerificationStatus.REVOKED,verified_at=later)
                              if r.purpose is DataPurpose.COLLECTION else r for r in rights.records))
        result=project(p,registry,revoked,(seen,),now=later)
        self.assertEqual(result.slots[0].status,SlotStatus.REVIEW_REQUIRED)
        self.assertFalse(result.slots[0].current_eligible)
        self.assertEqual(result.slots[0].attempt_digest,seen.digest)
        self.assertEqual(result.slots[1].status,SlotStatus.DENIED)
        self.assertIn(PlanReason.RIGHTS_DENIED,result.slots[1].reasons)
        retracted=revoke_source(registry,source_id=a.source_id,version=a.version,
             expected_source_sha256=a.source_digest,reason=DispositionReason.RETRACTED,now=later)
        result=project(p,retracted,rights,(seen,),now=later)
        self.assertEqual(result.slots[0].attempt_digest,seen.digest)
        self.assertFalse(result.slots[0].current_eligible)
        self.assertIn(PlanReason.KNOWLEDGE_DENIED,result.slots[1].reasons)

    def test_supersession_and_missing_purpose_fail_closed(self):
        registry,approvals,rights=material()
        p=plan(approvals)
        a=approvals[0]
        old=registry.entries[0].source
        new=replace(old,version=2,predecessor_sha256=old.sha256)
        revised=revise_source(registry,source=new,expected_source_sha256=new.sha256,now=DUE)
        for reg,r in ((revised,rights),(registry,CurrentRights(rights.records[:-1]))):
            report=project(p,reg,r)
            self.assertEqual(report.slots[0].status,SlotStatus.DENIED)
            self.assertFalse(report.slots[0].current_eligible)

    def test_independent_pins_and_attempt_identity_conflict(self):
        registry,approvals,rights=material()
        p=plan(approvals); a=approvals[0]
        for field in ("expected_plan_digest","expected_registry_digest","expected_rights_digest"):
            with self.subTest(field=field),self.assertRaises(ValueError):
                project(p,registry,rights,**{field:"0"*64})
        initial=attempt(p,a)
        for other in (replace(initial,content_digest="d"*64),
                      replace(initial,event_id="other"),
                      replace(initial,due_at=DUE+timedelta(seconds=1),observed_at=DUE+timedelta(seconds=1)),
                      replace(initial,plan_digest="0"*64),
                      replace(initial,source_digest="0"*64),
                      replace(initial,observed_at=END)):
            with self.subTest(other=other),self.assertRaises(ValueError):
                project(p,registry,rights,(initial,other),now=END)
        with self.assertRaises(ValueError):
            project_acquisition(p,registry,rights,(PinnedAttempt(initial,"0"*64),),
                expected_plan_digest=p.digest,expected_registry_digest=registry.sha256,
                expected_rights_digest=rights.digest,now=DUE,available_slots=1)

    def test_plan_scope_bounds_and_no_external_source(self):
        registry,approvals,rights=material()
        p=plan(approvals)
        for fields in ({"scope":Scope("research",Environment.PAPER)},{"sources":approvals*2},
                       {"interval_seconds":False},{"interval_seconds":0},{"cutoff":DUE},
                       {"first_due_at":T-timedelta(seconds=1)},{"max_due_per_check":0},
                       {"cutoff":T+timedelta(days=1000)}):
            with self.subTest(fields=fields),self.assertRaises((ValueError,TypeError)):
                replace(p,**fields)
        external=replace(approvals[0].requests[0].scope,origin=SourceOrigin.EXTERNAL)
        with self.assertRaises(ValueError):
            replace(approvals[0],requests=tuple(replace(r,scope=external) for r in approvals[0].requests))
        with self.assertRaises(ValueError):
            replace(approvals[0],requests=approvals[0].requests[:-1])
        with self.assertRaises(ValueError):
            CurrentRights(rights.records*2)
        for slots in (True,-1,10000):
            with self.assertRaises(ValueError):
                project(p,registry,rights,slots=slots)

    def test_rights_scope_entity_and_lifetime_independent_of_same_source_id(self):
        registry,approvals,rights=material()
        p=plan(approvals)
        a=approvals[0]
        # A different synthetic issuer must not borrow matching source id,
        # terms and evidence digest from the reviewed knowledge source.
        wrong_scope=replace(a.requests[0].scope,venue_entity="fixture-other")
        wrong_rights=CurrentRights(tuple(replace(r,scope=wrong_scope) for r in rights.records))
        wrong_approval=replace(a,requests=tuple(replace(r,scope=wrong_scope) for r in a.requests),
                               issuance_records=wrong_rights.records)
        denied=project(plan((wrong_approval,)),registry,wrong_rights)
        self.assertIn(PlanReason.APPROVAL_MISMATCH,denied.slots[0].reasons)
        self.assertEqual(denied.slots[0].status,SlotStatus.DENIED)
        for record in (replace(rights.records[0],expires_at=DUE),
                       replace(rights.records[0],status=VerificationStatus.UNKNOWN),
                       replace(rights.records[0],verified_at=DUE),
                       replace(rights.records[0],evidence_sha256="0"*64)):
            updated=CurrentRights((record,)+rights.records[1:])
            self.assertEqual(project(p,registry,updated).slots[0].status,SlotStatus.DENIED)

    def test_cross_source_duplicate_content_keeps_provenance_without_duplicate_review(self):
        registry,approvals,rights=material(2)
        p=plan(approvals)
        first=attempt(p,approvals[0])
        second=attempt(p,approvals[1],event_id="event-2",source_event_id="receipt-2")
        report=project(p,registry,rights,(second,first))
        self.assertEqual(report.slots[0].status,SlotStatus.REVIEW_REQUIRED)
        self.assertEqual(report.slots[1].status,SlotStatus.DUPLICATE)
        self.assertEqual(report.observed_count,2)
        self.assertEqual(report.new_review_count,1)
        self.assertEqual(report.slots[1].attempt_digest,second.digest)
        self.assertEqual(report,project(p,registry,CurrentRights(tuple(reversed(rights.records))),(first,second)))

    def test_retraction_quarantine_and_supersession_keep_changed_receipt(self):
        registry,approvals,rights=material()
        p=plan(approvals); a=approvals[0]
        item=attempt(p,a)
        old=registry.entries[0].source
        content=b"new independently reviewed synthetic version"
        current=replace(old,version=2,predecessor_sha256=old.sha256,content=content,
                        content_sha256=sha256(content).hexdigest())
        item=replace(item,content_digest=current.content_sha256)
        later=DUE+timedelta(seconds=10)
        revised=revise_source(registry,source=current,expected_source_sha256=current.sha256,now=later)
        quarantined=quarantine_source(registry,source_id=a.source_id,version=a.version,
            expected_source_sha256=a.source_digest,reason=DispositionReason.CONTRADICTED,now=later)
        for reg in (revised,quarantined):
            report=project(p,reg,rights,(item,),now=later)
            self.assertEqual(report.slots[0].status,SlotStatus.REVIEW_REQUIRED)
            self.assertEqual(report.slots[0].attempt_digest,item.digest)
            self.assertFalse(report.slots[0].review_eligible)
            self.assertEqual((report.new_review_count,report.eligible_review_count),(1,0))
            self.assertEqual(report.slots[1].status,SlotStatus.DENIED)

    def test_attempt_chronology_and_evidence_identity(self):
        registry,approvals,rights=material()
        p=plan(approvals); a=approvals[0]
        initial=attempt(p,a)
        later=attempt(p,a,DUE+timedelta(seconds=10),event_id="event-2",source_event_id="receipt-2")
        for changes in ({"observed_at":DUE-timedelta(seconds=1)},{"version":True},
                        {"content_digest":None},{"evidence_digest":initial.content_digest},
                        {"outcome":"real-fetch"},{"event_id":""}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(initial,**changes)
        with self.assertRaises(ValueError):
            replace(attempt(p,a,status=AttemptOutcome.FAILED),content_digest="c"*64)
        for changed in (replace(later,source_event_id=initial.source_event_id),
                        replace(later,evidence_digest=initial.evidence_digest)):
            with self.assertRaises(ValueError):
                project(p,registry,rights,(initial,changed),now=END)
        with self.assertRaises(ValueError):
            project(p,registry,rights,(replace(initial,observed_at=later.observed_at+timedelta(seconds=1)),later),now=END)
        with self.assertRaises(ValueError):
            project(p,registry,rights,(later,),now=DUE)
        with self.assertRaises(ValueError):
            project(p,registry,rights,now=T-timedelta(seconds=1))

    def test_exact_microsecond_boundary_and_bounded_queue(self):
        registry,approvals,rights=material()
        p=plan(approvals,cutoff=DUE+timedelta(seconds=10,microseconds=1),max_due_per_check=1)
        self.assertEqual(p.interval_count,2)
        now=DUE+timedelta(seconds=10)
        self.assertEqual([s.status for s in project(p,registry,rights,now=now,slots=0).slots],
                         [SlotStatus.DEFERRED,SlotStatus.DEFERRED])
        self.assertEqual([s.status for s in project(p,registry,rights,now=now,slots=2).slots],
                         [SlotStatus.DUE,SlotStatus.DEFERRED])
        self.assertEqual([s.status for s in project(p,registry,rights,now=p.cutoff).slots],
                         [SlotStatus.EXPIRED,SlotStatus.EXPIRED])
        with self.assertRaises(ValueError):
            replace(p,interval_seconds=1,cutoff=DUE+timedelta(seconds=10001))

    def test_earliest_actual_observation_owns_duplicate_review(self):
        registry,approvals,rights=material(2)
        p=plan(approvals)
        slow=replace(attempt(p,approvals[0]),observed_at=DUE+timedelta(seconds=2))
        fast=attempt(p,approvals[1],event_id="event-2",source_event_id="receipt-2")
        receipt=project(p,registry,rights,(slow,fast),now=slow.observed_at)
        self.assertEqual([s.status for s in receipt.slots[:2]],
                         [SlotStatus.DUPLICATE,SlotStatus.REVIEW_REQUIRED])
        self.assertEqual(receipt.new_review_count,1)

    def test_missing_approved_version_and_malformed_public_boundaries(self):
        registry,approvals,rights=material()
        p=plan(approvals)
        with self.assertRaises(ValueError):
            replace(approvals[0],purpose=KnowledgePurpose.TRAINING)
        for records in ([],(None,)):
            with self.assertRaises(ValueError):
                CurrentRights(records)
        with self.assertRaises(ValueError):
            replace(p,sources=())
        with self.assertRaises(TypeError):
            PinnedAttempt(None,"a"*64)
        with self.assertRaises(TypeError):
            project_acquisition(None,registry,rights,(),expected_plan_digest=p.digest,
                expected_registry_digest=registry.sha256,expected_rights_digest=rights.digest,
                now=DUE,available_slots=1)
        with self.assertRaises(ValueError):
            project_acquisition(p,registry,rights,(None,),expected_plan_digest=p.digest,
                expected_registry_digest=registry.sha256,expected_rights_digest=rights.digest,
                now=DUE,available_slots=1)
        unknown=project(p,KnowledgeRegistry(),rights)
        self.assertEqual(unknown.slots[0].status,SlotStatus.DENIED)
        self.assertIn(PlanReason.KNOWLEDGE_DENIED,unknown.slots[0].reasons)
        self.assertIn(PlanReason.APPROVAL_MISMATCH,unknown.slots[0].reasons)

    def test_denied_first_novel_observation_does_not_steal_eligible_review(self):
        registry,approvals,rights=material(2)
        p=plan(approvals)
        first=attempt(p,approvals[0])
        second=attempt(p,approvals[1],event_id="event-2",source_event_id="receipt-2")
        revoked=CurrentRights(tuple(replace(r,status=VerificationStatus.REVOKED,verified_at=DUE)
            if r.scope.source_id==approvals[0].source_id and r.purpose is DataPurpose.COLLECTION
            else r for r in rights.records))
        result=project(p,registry,revoked,(first,second))
        self.assertEqual([s.status for s in result.slots[:2]],[SlotStatus.REVIEW_REQUIRED,SlotStatus.DUPLICATE])
        self.assertEqual([s.review_eligible for s in result.slots[:2]],[False,True])
        self.assertEqual((result.new_review_count,result.eligible_review_count),(1,1))

    def test_revoked_known_registry_content_does_not_poison_eligible_duplicate(self):
        registry,approvals,rights=material(2)
        p=plan(approvals)
        known=registry.entries[0].source.content_sha256
        second=attempt(p,approvals[1],content=known)
        revoked=CurrentRights(tuple(replace(r,status=VerificationStatus.REVOKED,verified_at=DUE)
            if r.scope.source_id==approvals[0].source_id and r.purpose is DataPurpose.COLLECTION
            else r for r in rights.records))
        result=project(p,registry,revoked,(second,))
        self.assertEqual(result.slots[1].status,SlotStatus.DUPLICATE)
        self.assertTrue(result.slots[1].review_eligible)
        self.assertEqual((result.new_review_count,result.eligible_review_count),(0,1))

    def test_extended_rights_lifetime_requires_new_plan(self):
        registry,approvals,rights=material()
        p=plan(approvals)
        modified=CurrentRights((replace(rights.records[0],expires_at=rights.records[0].expires_at+timedelta(days=1)),)
                               +rights.records[1:])
        result=project(p,registry,modified)
        self.assertEqual(result.slots[0].status,SlotStatus.DENIED)
        self.assertIn(PlanReason.APPROVAL_MISMATCH,result.slots[0].reasons)

    def test_cross_attempt_evidence_content_role_aliases_reject(self):
        registry,approvals,rights=material()
        p=plan(approvals); a=approvals[0]
        first=attempt(p,a)
        second=attempt(p,a,DUE+timedelta(seconds=10),content="d"*64,event_id="event-2",source_event_id="receipt-2")
        for changed in (replace(second,content_digest=first.evidence_digest),
                        replace(second,evidence_digest=first.content_digest),
                        replace(second,evidence_digest=registry.entries[0].source.content_sha256)):
            with self.subTest(changed=changed),self.assertRaises(ValueError):
                project(p,registry,rights,(first,changed),now=END)

    def test_exact_issuance_expiry_and_explicit_new_approval(self):
        registry,approvals,rights=material()
        a=approvals[0]
        short=replace(rights.records[0],expires_at=DUE+timedelta(seconds=1))
        records=(short,)+rights.records[1:]
        initial=replace(a,issuance_records=records)
        p=plan((initial,))
        self.assertEqual(project(p,registry,CurrentRights(records)).slots[0].status,SlotStatus.DUE)
        later=DUE+timedelta(seconds=10)
        self.assertEqual(project(p,registry,CurrentRights(records),now=later).slots[1].status,SlotStatus.DENIED)
        # The same request and verification time with a longer expiry does
        # not refresh an existing plan, but a separately pinned new plan may.
        self.assertEqual(project(p,registry,rights,now=later).slots[1].status,SlotStatus.DENIED)
        revised=plan((a,),plan_id="fixture-revised-plan",issued_at=later,first_due_at=later)
        self.assertNotEqual(p.digest,revised.digest)
        self.assertEqual(project(revised,registry,rights,now=later).slots[0].status,SlotStatus.DUE)
        for issued in ((),(None,)*3,(replace(records[0],status=VerificationStatus.REVOKED),)+records[1:],
                       (replace(records[0],evidence_sha256="0"*64),)+records[1:]):
            with self.subTest(issued=issued),self.assertRaises(ValueError):
                replace(a,issuance_records=issued)
        future=replace(a,issuance_records=(replace(rights.records[0],verified_at=DUE),)+rights.records[1:])
        with self.assertRaises(ValueError):
            plan((future,))
        expired=replace(a,issuance_records=(replace(rights.records[0],expires_at=T),)+rights.records[1:])
        with self.assertRaises(ValueError):
            plan((expired,))

    def test_review_reassignment_is_unique_and_preserves_original_attempt_hashes(self):
        registry,approvals,rights=material(2)
        p=plan(approvals)
        first=attempt(p,approvals[0])
        second=attempt(p,approvals[1],event_id="event-2",source_event_id="receipt-2")
        third=attempt(p,approvals[1],DUE+timedelta(seconds=10),event_id="event-3",source_event_id="receipt-3")
        later=third.due_at
        historical=project(p,registry,rights,(first,second,third),now=later)
        revoked=CurrentRights(tuple(replace(r,status=VerificationStatus.REVOKED,verified_at=later)
            if r.scope.source_id==approvals[0].source_id and r.purpose is DataPurpose.COLLECTION else r
            for r in rights.records))
        reassigned=project(p,registry,revoked,(third,first,second,second),now=later)
        self.assertEqual([(s.status,s.attempt_digest) for s in historical.slots if s.attempt_digest],
                         [(s.status,s.attempt_digest) for s in reassigned.slots if s.attempt_digest])
        self.assertEqual([s.attempt_digest for s in reassigned.slots if s.review_eligible],[second.digest])
        self.assertIn(PlanReason.HISTORICAL_DUPLICATE_REVIEW,reassigned.slots[1].reasons)
        self.assertEqual(reassigned.eligible_review_count,1)
