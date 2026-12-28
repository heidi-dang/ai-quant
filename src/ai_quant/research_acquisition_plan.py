"""Finite synthetic acquisition-check planning and immutable attempt receipts.

This pure fixture neither retrieves source locators nor schedules workers. It
accepts only an explicit historical synthetic scope and pinned source versions,
knowledge registry and current purpose-specific rights assertions. Rights
records are caller-supplied, not authenticated or looked up here. A planned
slot is a descriptive due-check receipt, never permission to fetch, train,
export, or act. Source content is represented by digests only.

A pinned historical attempt asserts a hypothetical observation, not proof it
was authorized at its original timestamp. Re-evaluation retains its evidence
while independently indicating whether the exact source is still eligible now.
Changed content needs new independent review; no version is created here.
Content hashes are deduplicated across the finite allowlist, while every
source-specific receipt is retained for provenance.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
import hmac
import re
from typing import Iterable

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.research_knowledge import (
    KnowledgePurpose, KnowledgeReason, KnowledgeRegistry, assess_source,
)
from ai_quant.source_policy import (
    DataPurpose, RightsRecord, RightsRequest, SourceOrigin, SourceReason, evaluate_source_rights,
)

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA = re.compile(r"[a-f0-9]{64}")
_PURPOSES = (DataPurpose.COLLECTION, DataPurpose.RETENTION, DataPurpose.INTERNAL_RESEARCH)
_MAX_SOURCES = 128
_MAX_SLOTS = 10000
_MAX_DUE = 128
_MAX_RIGHTS = 4096
_MAX_WINDOW = timedelta(days=366)


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded acquisition fixture identity required")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 acquisition pin required")


def _version(value: int) -> None:
    if type(value) is not int or not 1 <= value <= 2**63-1:
        raise ValueError("Explicit bounded source version required")


def _request_wire(request: RightsRequest) -> dict:
    return {"schema_version":request.schema_version,"scope":request.scope.to_dict(),
            "purpose":request.purpose.value,"terms_revision":request.terms_revision,
            "evidence_id":request.evidence_id,"evidence_sha256":request.evidence_sha256}


def _scope_wire(scope: Scope) -> dict:
    return {"environment":scope.environment.value,"sleeve":scope.sleeve}


@dataclass(frozen=True, slots=True)
class SourceApproval:
    source_id: str
    version: int
    source_digest: str
    purpose: KnowledgePurpose
    requests: tuple[RightsRequest, ...]
    issuance_records: tuple[RightsRecord, ...]

    def __post_init__(self) -> None:
        _identity(self.source_id)
        _version(self.version)
        _digest(self.source_digest)
        if (type(self.purpose) is not KnowledgePurpose or self.purpose not in (
                KnowledgePurpose.RESEARCH, KnowledgePurpose.EDUCATION, KnowledgePurpose.RISK_REVIEW)):
            raise ValueError("Only qualified synthetic knowledge purposes may be planned")
        if (type(self.requests) is not tuple or len(self.requests)!=len(_PURPOSES)
                or any(type(request) is not RightsRequest for request in self.requests)
                or tuple(request.purpose for request in self.requests)!=_PURPOSES):
            raise ValueError("Exact collection, retention and internal research requests required")
        first=self.requests[0]
        if (first.scope.origin is not SourceOrigin.SYNTHETIC or first.scope.source_id!=self.source_id
                or any(request.scope!=first.scope or request.terms_revision!=first.terms_revision
                       for request in self.requests)):
            raise ValueError("Exact shared synthetic source rights scope and terms required")
        if (type(self.issuance_records) is not tuple or len(self.issuance_records)!=len(_PURPOSES)
                or any(type(record) is not RightsRecord for record in self.issuance_records)):
            raise ValueError("Exact immutable issuance rights records required")
        for request,record in zip(self.requests,self.issuance_records,strict=True):
            if not evaluate_source_rights(request,record,checked_at=record.verified_at).allowed:
                raise ValueError("Issuance rights record does not match its approved request")

    def to_dict(self) -> dict:
        return {"source_id":self.source_id,"version":self.version,"source_digest":self.source_digest,
                "knowledge_purpose":self.purpose.value,"requests":[_request_wire(r) for r in self.requests],
                "issuance_record_sha256s":[record.sha256 for record in self.issuance_records]}


@dataclass(frozen=True, slots=True)
class CurrentRights:
    """Caller-pinned unique latest assertion for each exact scope and purpose."""

    records: tuple[RightsRecord, ...]

    def __post_init__(self) -> None:
        if (type(self.records) is not tuple or len(self.records)>_MAX_RIGHTS
                or any(type(record) is not RightsRecord for record in self.records)):
            raise ValueError("Bounded immutable current rights records required")
        keys={(record.scope,record.purpose) for record in self.records}
        if len(keys)!=len(self.records):
            raise ValueError("Ambiguous current rights snapshots are rejected")

    @property
    def digest(self) -> str:
        return canonical_hash({"schema_version":1,"kind":"synthetic-acquisition-rights-snapshot",
                              "records":sorted(record.sha256 for record in self.records)})


@dataclass(frozen=True, slots=True)
class AcquisitionPlan:
    plan_id: str
    scope: Scope
    sources: tuple[SourceApproval, ...]
    issued_at: datetime
    first_due_at: datetime
    cutoff: datetime
    interval_seconds: int
    max_due_per_check: int

    def __post_init__(self) -> None:
        _identity(self.plan_id)
        if type(self.scope) is not Scope or self.scope.environment is not Environment.HISTORICAL:
            raise ValueError("Explicit historical synthetic acquisition scope required")
        if (type(self.sources) is not tuple or not 0<len(self.sources)<=_MAX_SOURCES
                or any(type(source) is not SourceApproval for source in self.sources)):
            raise ValueError("Bounded immutable source allowlist required")
        identities=tuple(source.source_id for source in self.sources)
        if identities!=tuple(sorted(set(identities))):
            raise ValueError("Unique sorted source allowlist required")
        issued,first,cutoff=map(utc_time,(self.issued_at,self.first_due_at,self.cutoff))
        if not issued<=first<cutoff or cutoff-issued>_MAX_WINDOW:
            raise ValueError("Bounded UTC acquisition due window required")
        if type(self.interval_seconds) is not int or not 1<=self.interval_seconds<=86400*366:
            raise ValueError("Explicit positive bounded interval seconds required")
        if type(self.max_due_per_check) is not int or not 1<=self.max_due_per_check<=_MAX_DUE:
            raise ValueError("Explicit bounded per-check work budget required")
        object.__setattr__(self,"issued_at",issued)
        object.__setattr__(self,"first_due_at",first)
        object.__setattr__(self,"cutoff",cutoff)
        for source in self.sources:
            for request,record in zip(source.requests,source.issuance_records,strict=True):
                if not evaluate_source_rights(request,record,checked_at=issued).allowed:
                    raise ValueError("Issuance rights unavailable at plan issuance")
        if self.interval_count*len(self.sources)>_MAX_SLOTS:
            raise ValueError("Finite acquisition slot budget exceeded")

    @property
    def interval_count(self) -> int:
        return 1+(self.cutoff-self.first_due_at-timedelta(microseconds=1))//timedelta(seconds=self.interval_seconds)

    @property
    def digest(self) -> str:
        return canonical_hash({"schema_version":1,"kind":"synthetic-acquisition-plan",
            "plan_id":self.plan_id,"scope":_scope_wire(self.scope),"sources":[s.to_dict() for s in self.sources],
            "issued_at":self.issued_at,"first_due_at":self.first_due_at,"cutoff":self.cutoff,
            "interval_seconds":self.interval_seconds,"max_due_per_check":self.max_due_per_check})


class AttemptOutcome(Enum):
    CONTENT_OBSERVED = "hypothetical-content-digest-observed"
    FAILED = "hypothetical-check-failed"
    DENIED = "hypothetical-check-denied"


@dataclass(frozen=True, slots=True)
class Attempt:
    plan_digest: str
    source_id: str
    version: int
    source_digest: str
    due_at: datetime
    observed_at: datetime
    event_id: str
    source_event_id: str
    outcome: AttemptOutcome
    evidence_digest: str
    content_digest: str | None

    def __post_init__(self) -> None:
        for value in (self.plan_digest,self.source_digest,self.evidence_digest):
            _digest(value)
        for identity in (self.source_id,self.event_id,self.source_event_id):
            _identity(identity)
        _version(self.version)
        due,observed=map(utc_time,(self.due_at,self.observed_at))
        if observed<due:
            raise ValueError("Hypothetical attempt observation precedes due slot")
        object.__setattr__(self,"due_at",due)
        object.__setattr__(self,"observed_at",observed)
        if type(self.outcome) is not AttemptOutcome:
            raise TypeError("Explicit hypothetical attempt outcome required")
        if self.outcome is AttemptOutcome.CONTENT_OBSERVED:
            _digest(self.content_digest)
            if self.content_digest==self.evidence_digest:
                raise ValueError("Observation evidence must be distinct from opaque content digest")
        elif self.content_digest is not None:
            raise ValueError("Failed/denied attempt cannot assert acquired content")

    @property
    def digest(self) -> str:
        return canonical_hash({"schema_version":1,"kind":"synthetic-acquisition-attempt",
            "plan_digest":self.plan_digest,"source_id":self.source_id,"version":self.version,
            "source_digest":self.source_digest,"due_at":self.due_at,"observed_at":self.observed_at,
            "event_id":self.event_id,"source_event_id":self.source_event_id,"outcome":self.outcome.value,
            "evidence_digest":self.evidence_digest,"content_digest":self.content_digest})


@dataclass(frozen=True, slots=True)
class PinnedAttempt:
    attempt: Attempt
    expected_digest: str

    def __post_init__(self) -> None:
        if type(self.attempt) is not Attempt:
            raise TypeError("Explicit immutable synthetic attempt required")
        _digest(self.expected_digest)


class SlotStatus(Enum):
    NOT_DUE = "not-due"
    DUE = "due-research-plan-only"
    DEFERRED = "deferred"
    EXPIRED = "cutoff-elapsed"
    DENIED = "denied"
    FAILED = "failed"
    DUPLICATE = "duplicate-content"
    REVIEW_REQUIRED = "changed-content-review-required"


class PlanReason(Enum):
    KNOWLEDGE_DENIED = "knowledge-denied"
    RIGHTS_DENIED = "rights-denied"
    APPROVAL_MISMATCH = "approval-mismatch"
    CUT_OFF = "cutoff"
    BACKPRESSURE = "backpressure"
    OBSERVED_FAILED = "observed-failure"
    OBSERVED_DENIED = "observed-denial"
    HISTORICAL_DUPLICATE_REVIEW = "historical-duplicate-current-review"


@dataclass(frozen=True, slots=True)
class SlotReceipt:
    source_id: str
    version: int
    source_digest: str
    due_at: datetime
    status: SlotStatus
    current_eligible: bool
    reasons: tuple[PlanReason, ...]
    knowledge_reasons: tuple[KnowledgeReason, ...]
    rights_reasons: tuple[tuple[DataPurpose, tuple[SourceReason,...]], ...]
    attempt_digest: str | None
    observed_at: datetime | None
    evidence_digest: str | None
    content_digest: str | None
    review_eligible: bool


@dataclass(frozen=True, slots=True)
class AcquisitionReceipt:
    scope: Scope
    plan_digest: str
    registry_digest: str
    rights_digest: str
    checked_at: datetime
    available_slots: int
    slots: tuple[SlotReceipt, ...]
    observed_count: int
    new_review_count: int
    eligible_review_count: int
    digest: str
    execution_allowed: bool = field(default=False,init=False)
    scheduling_allowed: bool = field(default=False,init=False)
    training_allowed: bool = field(default=False,init=False)


def _slot_wire(slot: SlotReceipt) -> dict:
    return {"source_id":slot.source_id,"version":slot.version,"source_digest":slot.source_digest,
            "due_at":slot.due_at,"status":slot.status.value,"current_eligible":slot.current_eligible,
            "reasons":[r.value for r in slot.reasons],"knowledge_reasons":[r.value for r in slot.knowledge_reasons],
            "rights_reasons":[[purpose.value,[reason.value for reason in reasons]] for purpose,reasons in slot.rights_reasons],
            "attempt_digest":slot.attempt_digest,"observed_at":slot.observed_at,
            "evidence_digest":slot.evidence_digest,"content_digest":slot.content_digest,
            "review_eligible":slot.review_eligible}


def project_acquisition(plan: AcquisitionPlan,registry: KnowledgeRegistry,rights: CurrentRights,
                        attempts: Iterable[PinnedAttempt],*,expected_plan_digest: str,
                        expected_registry_digest: str,expected_rights_digest: str,
                        now: datetime,available_slots: int) -> AcquisitionReceipt:
    """Deterministically reconcile the whole finite synthetic plan at a UTC cutoff.

    One independent current rights assertion per exact scope/purpose is
    required. Historical receipts are not retrospectively authorized by current
    evidence. Changed source versions, revocations and rights expiries block
    future due checks and review eligibility without erasing history.
    """
    if type(plan) is not AcquisitionPlan or type(registry) is not KnowledgeRegistry or type(rights) is not CurrentRights:
        raise TypeError("Explicit acquisition plan, knowledge registry and rights snapshot required")
    for pin,actual in ((expected_plan_digest,plan.digest),(expected_registry_digest,registry.sha256),
                       (expected_rights_digest,rights.digest)):
        _digest(pin)
        if not hmac.compare_digest(pin,actual):
            raise ValueError("Independent acquisition context pin mismatch")
    checked=utc_time(now)
    if checked<plan.issued_at:
        raise ValueError("Acquisition check cannot precede plan issuance")
    if type(available_slots) is not int or not 0<=available_slots<=_MAX_DUE:
        raise ValueError("Explicit bounded available-slot budget required")
    step=timedelta(seconds=plan.interval_seconds)
    approvals={source.source_id:source for source in plan.sources}
    due_times=tuple(plan.first_due_at+i*step for i in range(plan.interval_count))
    due_set=set(due_times)
    event_ids={}
    seen_sources=set()
    evidence_ids=set()
    by_slot={}
    for index,pinned in enumerate(attempts):
        if index>=2*_MAX_SLOTS or type(pinned) is not PinnedAttempt:
            raise ValueError("Bounded pinned acquisition attempts required")
        item=pinned.attempt
        approved=approvals.get(item.source_id)
        if (approved is None or item.plan_digest!=expected_plan_digest
                or item.version!=approved.version or item.source_digest!=approved.source_digest
                or item.due_at not in due_set or not item.observed_at<=checked
                or item.observed_at>=plan.cutoff
                or not hmac.compare_digest(item.digest,pinned.expected_digest)):
            raise ValueError("Attempt plan, slot, scope, cutoff or digest mismatch")
        prior=event_ids.get(item.event_id)
        if prior is not None:
            if prior.digest!=item.digest:
                raise ValueError("Conflicting immutable acquisition event")
            continue
        key=(item.source_id,item.due_at)
        if key in by_slot or item.source_event_id in seen_sources or item.evidence_digest in evidence_ids:
            raise ValueError("Conflicting acquisition slot or source evidence identity")
        event_ids[item.event_id]=item
        seen_sources.add(item.source_event_id)
        evidence_ids.add(item.evidence_digest)
        by_slot[key]=item
    # Evidence and opaque content identities must remain disjoint across all
    # attempts, not just within an individual record. Reviewed content may
    # legitimately repeat as content, never masquerade as attempt evidence.
    observed_content={item.content_digest for item in by_slot.values() if item.content_digest is not None}
    registered_content={entry.source.content_sha256 for entry in registry.entries}
    reserved_evidence={expected_plan_digest,expected_registry_digest,expected_rights_digest}
    for entry in registry.entries:
        reserved_evidence.update((entry.source.sha256,entry.source.rights_evidence_sha256,
                                  entry.source.review_evidence_sha256))
    for source in plan.sources:
        reserved_evidence.add(source.source_digest)
        reserved_evidence.update(record.sha256 for record in source.issuance_records)
        reserved_evidence.update(record.evidence_sha256 for record in source.issuance_records)
    for record in rights.records:
        reserved_evidence.update((record.sha256,record.evidence_sha256))
    if (evidence_ids.intersection(observed_content | registered_content | reserved_evidence)
            or observed_content.intersection(reserved_evidence)):
        raise ValueError("Acquisition evidence/content digest roles conflict")
    entries={(entry.source.source_id,entry.source.version):entry for entry in registry.entries}
    current={(record.scope,record.purpose):record for record in rights.records}
    eligibility={}
    content_seen=set()
    eligible_content_seen=set()
    for source in plan.sources:
        entry=entries.get((source.source_id,source.version))
        reasons=set()
        assessment=assess_source(registry,source_id=source.source_id,version=source.version,
            purpose=source.purpose,expected_source_sha256=source.source_digest,now=checked)
        if not assessment.research_usable:
            reasons.add(PlanReason.KNOWLEDGE_DENIED)
        if (entry is None or entry.source.scope!=plan.scope or entry.registered_at>plan.issued_at
                or entry.source.provenance.organization!=source.requests[0].scope.venue_entity
                or entry.source.rights_revision!=source.requests[0].terms_revision
                or entry.source.rights_evidence_sha256!=source.requests[0].evidence_sha256):
            reasons.add(PlanReason.APPROVAL_MISMATCH)
        decisions=[]
        for request,issued_record in zip(source.requests,source.issuance_records,strict=True):
            record=current.get((request.scope,request.purpose))
            decision=evaluate_source_rights(request,record,checked_at=checked)
            if not decision.allowed:
                reasons.add(PlanReason.RIGHTS_DENIED)
            # Match the complete originally approved record, including its
            # expiry. An altered lifetime or refreshed assertion must never
            # silently extend a plan; a new independently pinned plan is needed.
            if record is not None and not hmac.compare_digest(record.sha256,issued_record.sha256):
                reasons.add(PlanReason.APPROVAL_MISMATCH)
            decisions.append((request.purpose,decision.reasons))
        eligibility[source.source_id]=(not reasons,reasons,assessment.reasons,tuple(decisions))
        # Seed historical dedup only from registered versions that predate
        # plan issuance; later corrections must not change historical status.
        if entry is not None and entry.source.sha256==source.source_digest:
            if not reasons:
                eligible_content_seen.add(entry.source.content_sha256)
            content_seen.update(item.source.content_sha256 for item in registry.entries
                if item.source.source_id==source.source_id and item.source.scope==plan.scope
                   and item.source.version<=source.version and item.registered_at<=plan.issued_at)

    # Classify novel content by actual hypothetical observation chronology,
    # rather than by due-slot ordering (a later due source may be observed
    # first under backpressure). Stable tie-breakers preserve replay identity.
    novel_events=set()
    eligible_review_events=set()
    for item in sorted(by_slot.values(),key=lambda row:(row.observed_at,row.due_at,row.source_id,row.event_id)):
        if item.outcome is AttemptOutcome.CONTENT_OBSERVED and item.content_digest not in content_seen:
            content_seen.add(item.content_digest)
            novel_events.add(item.event_id)
        # Historic novelty and current review are independent. If the first
        # observation or a historic approved source is now denied, another
        # currently eligible source may support one review of the same digest.
        if (item.outcome is AttemptOutcome.CONTENT_OBSERVED
                and eligibility[item.source_id][0] and item.content_digest not in eligible_content_seen):
            eligible_content_seen.add(item.content_digest)
            eligible_review_events.add(item.event_id)
    receipts=[]
    budget=min(available_slots,plan.max_due_per_check)
    observed_count=new_review_count=eligible_review_count=0
    last_observed={}
    for due in due_times:
        for source in plan.sources:
            eligible,source_reasons,knowledge_reasons,rights_reasons=eligibility[source.source_id]
            reasons=set(source_reasons)
            item=by_slot.get((source.source_id,due))
            review_eligible=False
            if item is not None:
                if source.source_id in last_observed and item.observed_at<last_observed[source.source_id]:
                    raise ValueError("Acquisition observation chronology regressed across due slots")
                last_observed[source.source_id]=item.observed_at
                observed_count+=1
                if item.outcome is AttemptOutcome.FAILED:
                    status=SlotStatus.FAILED
                    reasons.add(PlanReason.OBSERVED_FAILED)
                elif item.outcome is AttemptOutcome.DENIED:
                    status=SlotStatus.DENIED
                    reasons.add(PlanReason.OBSERVED_DENIED)
                elif item.event_id not in novel_events:
                    status=SlotStatus.DUPLICATE
                else:
                    status=SlotStatus.REVIEW_REQUIRED
                    new_review_count+=1
                review_eligible=item.event_id in eligible_review_events
                eligible_review_count+=int(review_eligible)
                if review_eligible and status is SlotStatus.DUPLICATE:
                    reasons.add(PlanReason.HISTORICAL_DUPLICATE_REVIEW)
            elif checked>=plan.cutoff:
                status=SlotStatus.EXPIRED
                reasons.add(PlanReason.CUT_OFF)
            elif due>checked:
                status=SlotStatus.NOT_DUE
            elif not eligible:
                status=SlotStatus.DENIED
            elif budget==0:
                status=SlotStatus.DEFERRED
                reasons.add(PlanReason.BACKPRESSURE)
            else:
                status=SlotStatus.DUE
                budget-=1
            receipts.append(SlotReceipt(source.source_id,source.version,source.source_digest,due,status,eligible,
                tuple(reason for reason in PlanReason if reason in reasons),knowledge_reasons,rights_reasons,
                item.digest if item is not None else None,item.observed_at if item is not None else None,
                item.evidence_digest if item is not None else None,item.content_digest if item is not None else None,
                review_eligible))
    digest=canonical_hash({"schema_version":1,"kind":"synthetic-acquisition-receipt","scope":_scope_wire(plan.scope),
        "plan_digest":expected_plan_digest,"registry_digest":expected_registry_digest,
        "rights_digest":expected_rights_digest,"checked_at":checked,"available_slots":available_slots,
        "slots":[_slot_wire(slot) for slot in receipts],"observed_count":observed_count,
        "new_review_count":new_review_count,"eligible_review_count":eligible_review_count,
        "execution_allowed":False,"scheduling_allowed":False,"training_allowed":False})
    return AcquisitionReceipt(plan.scope,expected_plan_digest,expected_registry_digest,expected_rights_digest,
        checked,available_slots,tuple(receipts),observed_count,new_review_count,eligible_review_count,digest)
