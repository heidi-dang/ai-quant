"""Pure bounded synthetic research job lifecycle and fencing reference.

Requests identify synthetic PAPER/HISTORICAL work by typed operation and
immutable dataset/protocol digests, never commands, executable paths or
external targets. Claims, leases and publication are logical evidence only.
No process, filesystem, network, database or financial mutation occurs.
Authenticating actors, qualifying synthetic dataset rights, enforcing a
single writer and atomically persisting actual artifact publication require
separate integration.
"""

from collections.abc import Iterable
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from enum import Enum
import re
from uuid import UUID

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_JOBS = 1000
_MAX_EVENTS = 10000
_MAX_ATTEMPTS = 10
_MAX_LEASE_SECONDS = 300
_MAX_JOB_AGE = timedelta(hours=24)


def _identifier(value: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Explicit bounded research identifier required")


def _uuid(value: str) -> None:
    if type(value) is not str or len(value) != 36:
        raise ValueError("Canonical non-nil research UUID required")
    parsed = UUID(value)
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("Canonical non-nil research UUID required")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Canonical SHA-256 research digest required")


class JobKind(Enum):
    BASELINE = "baseline"
    VALIDATION = "validation"
    METRICS = "metrics"


@dataclass(frozen=True, slots=True)
class ResearchRequest:
    job_id: str
    owner_id: str
    scope: Scope
    kind: JobKind
    dataset_digest: str
    protocol_digest: str
    idempotency_key: str
    created_at: datetime
    deadline_at: datetime
    lease_seconds: int
    max_attempts: int

    def __post_init__(self) -> None:
        _uuid(self.job_id)
        _identifier(self.owner_id)
        _identifier(self.idempotency_key)
        if type(self.scope) is not Scope or self.scope.environment not in (
                Environment.HISTORICAL, Environment.PAPER):
            raise ValueError("Explicit historical or paper research scope required")
        if type(self.kind) is not JobKind:
            raise TypeError("Explicit synthetic research operation required")
        _digest(self.dataset_digest)
        _digest(self.protocol_digest)
        object.__setattr__(self, "created_at", utc_time(self.created_at))
        object.__setattr__(self, "deadline_at", utc_time(self.deadline_at))
        if not timedelta(0) < self.deadline_at - self.created_at <= _MAX_JOB_AGE:
            raise ValueError("Research deadline exceeds supported fixture bounds")
        if type(self.lease_seconds) is not int or not 1 <= self.lease_seconds <= _MAX_LEASE_SECONDS:
            raise ValueError("Research leases require bounded positive integer seconds")
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= _MAX_ATTEMPTS:
            raise ValueError("Research attempt count exceeds supported bounds")

    @property
    def idempotency_digest(self) -> str:
        """Identity of one logical submission within its owner/scope namespace."""
        return canonical_hash({
            "schema_version": 1, "kind": "synthetic_research_idempotency",
            "owner_id": self.owner_id, "scope": _plain(self.scope),
            "idempotency_key": self.idempotency_key,
        })

    @property
    def request_digest(self) -> str:
        return canonical_hash({
            "schema_version": 1, "kind": "synthetic_research_request",
            "dataset_origin": "synthetic", "request": _plain(self),
            "idempotency_digest": self.idempotency_digest,
        })


def register_requests(requests: Iterable[ResearchRequest]) -> tuple[ResearchRequest, ...]:
    """Produce a unique immutable request registry without changing resources."""
    by_job = {}
    by_key = {}
    for index, request in enumerate(requests):
        if index >= _MAX_JOBS or type(request) is not ResearchRequest:
            raise ValueError("Unsupported or excessive research requests")
        prior = by_job.get(request.job_id)
        prior_key = by_key.get(request.idempotency_digest)
        if (prior is not None and prior != request) or (prior_key is not None and prior_key != request):
            raise ValueError("Research job or idempotency identity has conflicting evidence")
        by_job[request.job_id] = request
        by_key[request.idempotency_digest] = request
    return tuple(by_job[key] for key in sorted(by_job))


class JobStatus(Enum):
    QUEUED = "queued"
    RUNNING = "running"
    LEASE_EXPIRED = "lease_expired"
    TIMEOUT_DUE = "timeout_due"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class AttemptStatus(Enum):
    ACTIVE = "active"
    EXPIRED = "expired"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class JobEventKind(Enum):
    CLAIM = "claim"
    HEARTBEAT = "heartbeat"
    RECOVER_EXPIRED = "recover_expired"
    COMPLETE = "complete"
    FAIL = "fail"
    TIMEOUT = "timeout"
    CANCEL = "cancel"


class FailureCode(Enum):
    WORKER_ERROR = "worker_error"
    RESOURCE_LIMIT = "resource_limit"
    INVALID_INPUT = "invalid_input"
    INVALID_OUTPUT = "invalid_output"
    ATTEMPTS_EXHAUSTED = "attempts_exhausted"


@dataclass(frozen=True, slots=True)
class JobEvent:
    event_id: str
    job_id: str
    request_digest: str
    sequence: int
    observed_at: datetime
    kind: JobEventKind
    actor_id: str
    fence_epoch: int
    artifact_digest: str | None = None
    failure_code: FailureCode | None = None

    def __post_init__(self) -> None:
        _uuid(self.event_id)
        _uuid(self.job_id)
        _digest(self.request_digest)
        _identifier(self.actor_id)
        if type(self.sequence) is not int or not 1 <= self.sequence <= 2**63 - 1:
            raise ValueError("Explicit positive research event sequence required")
        if type(self.fence_epoch) is not int or not 0 <= self.fence_epoch <= _MAX_ATTEMPTS:
            raise ValueError("Explicit bounded fence epoch required")
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))
        if type(self.kind) is not JobEventKind:
            raise TypeError("Explicit research event kind required")
        if self.kind is JobEventKind.COMPLETE:
            _digest(self.artifact_digest)
            if self.failure_code is not None:
                raise ValueError("Completion cannot include failure evidence")
        elif self.kind is JobEventKind.FAIL:
            if (type(self.failure_code) is not FailureCode
                    or self.failure_code is FailureCode.ATTEMPTS_EXHAUSTED
                    or self.artifact_digest is not None):
                raise ValueError("Explicit worker failure code required")
        elif self.artifact_digest is not None or self.failure_code is not None:
            raise ValueError("Unexpected payload on research control event")


@dataclass(frozen=True, slots=True)
class ResearchAttempt:
    fence_epoch: int
    worker_id: str
    claimed_at: datetime
    lease_expires_at: datetime
    last_heartbeat_at: datetime
    status: AttemptStatus
    ended_at: datetime | None = None
    failure_code: FailureCode | None = None


@dataclass(frozen=True, slots=True)
class ArtifactPublication:
    job_id: str
    request_digest: str
    fence_epoch: int
    worker_id: str
    artifact_digest: str
    publication_event_id: str
    published_at: datetime


@dataclass(frozen=True, slots=True)
class JobSnapshot:
    request: ResearchRequest
    status: JobStatus
    checked_at: datetime
    fence_epoch: int
    attempts: tuple[ResearchAttempt, ...]
    journal: tuple[JobEvent, ...]
    publication: ArtifactPublication | None
    failure_code: FailureCode | None
    journal_digest: str
    state_digest: str


def _plain(value):
    if type(value) is Scope:
        return {"sleeve": value.sleeve, "environment": value.environment.value}
    if isinstance(value, Enum):
        return value.value
    if type(value) is tuple:
        return [_plain(item) for item in value]
    if type(value) in (ResearchRequest, JobEvent, ResearchAttempt, ArtifactPublication):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    return value


def replay_job(request: ResearchRequest, events: Iterable[JobEvent], *,
               now: datetime) -> JobSnapshot:
    """Rebuild one logical job from its immutable ordered event journal.

    Claim/recovery fences are monotonically increasing, and worker effects
    require a matching non-expired lease. Recovery and timeout/cancel events
    are explicit owner controls. A clock-only expiry returns LEASE_EXPIRED
    or TIMEOUT_DUE without inventing a persisted transition: the journal's
    active attempt remains historical evidence but cannot publish. Worker
    errors and resource limits may consume another bounded attempt; invalid
    inputs/outputs fail terminally. Publication is one logical receipt only.
    """
    if type(request) is not ResearchRequest:
        raise TypeError("Validated immutable research request required")
    now = utc_time(now)
    if now < request.created_at:
        raise ValueError("Research observation precedes creation")
    status = JobStatus.QUEUED
    epoch = 0
    attempts: list[ResearchAttempt] = []
    journal: list[JobEvent] = []
    seen: dict[str, JobEvent] = {}
    publication = None
    failure = None
    last_time = request.created_at
    request_digest = request.request_digest
    terminal = (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.TIMED_OUT, JobStatus.CANCELLED)

    def lease_expiry(when: datetime) -> datetime:
        return when + min(timedelta(seconds=request.lease_seconds), request.deadline_at - when)

    def end_attempt(kind: AttemptStatus, when: datetime, code: FailureCode | None = None):
        if status is JobStatus.RUNNING:
            attempts[-1] = replace(attempts[-1], status=kind, ended_at=when, failure_code=code)

    for index, event in enumerate(events):
        if index >= _MAX_EVENTS or type(event) is not JobEvent:
            raise ValueError("Unsupported or excessive research journal evidence")
        if event.job_id != request.job_id or event.request_digest != request_digest:
            raise ValueError("Research event does not match its immutable request")
        previous = seen.get(event.event_id)
        if previous is not None:
            if previous != event:
                raise ValueError("Research event identity conflicts")
            continue
        when = event.observed_at
        if (event.event_id == request.job_id or event.sequence != len(journal) + 1
                or not last_time <= when <= now or status in terminal):
            raise ValueError("Stale, conflicting or post-terminal research event")
        kind = event.kind
        if when >= request.deadline_at and kind is not JobEventKind.TIMEOUT:
            raise ValueError("Research deadline has expired")

        if kind is JobEventKind.CLAIM:
            if (status is not JobStatus.QUEUED or len(attempts) >= request.max_attempts
                    or event.fence_epoch != epoch + 1):
                raise ValueError("Claim requires queued job and next fence epoch")
            epoch += 1
            expires = lease_expiry(when)
            attempts.append(ResearchAttempt(epoch, event.actor_id, when, expires, when,
                                            AttemptStatus.ACTIVE))
            status = JobStatus.RUNNING
            failure = None
        elif kind in (JobEventKind.CANCEL, JobEventKind.TIMEOUT, JobEventKind.RECOVER_EXPIRED):
            if event.actor_id != request.owner_id or event.fence_epoch != epoch:
                raise ValueError("Current owner and fence required for research control")
            if kind is JobEventKind.CANCEL:
                end_attempt(AttemptStatus.CANCELLED, when)
                status = JobStatus.CANCELLED
                failure = None
            elif kind is JobEventKind.TIMEOUT:
                if when < request.deadline_at:
                    raise ValueError("Research deadline has not expired")
                end_attempt(AttemptStatus.TIMED_OUT, when)
                status = JobStatus.TIMED_OUT
                failure = None
            else:
                if status is not JobStatus.RUNNING or when < attempts[-1].lease_expires_at:
                    raise ValueError("Recovery requires an expired active lease")
                end_attempt(AttemptStatus.EXPIRED, when)
                if len(attempts) >= request.max_attempts:
                    status = JobStatus.FAILED
                    failure = FailureCode.ATTEMPTS_EXHAUSTED
                else:
                    status = JobStatus.QUEUED
                    failure = None
        else:
            if (status is not JobStatus.RUNNING or event.fence_epoch != epoch
                    or event.actor_id != attempts[-1].worker_id
                    or when >= attempts[-1].lease_expires_at):
                raise ValueError("Worker effect requires the current non-expired fenced lease")
            if kind is JobEventKind.HEARTBEAT:
                expires = lease_expiry(when)
                attempts[-1] = replace(attempts[-1], lease_expires_at=expires,
                                       last_heartbeat_at=when)
            elif kind is JobEventKind.COMPLETE:
                end_attempt(AttemptStatus.SUCCEEDED, when)
                status = JobStatus.SUCCEEDED
                publication = ArtifactPublication(request.job_id, request_digest, epoch,
                                                  event.actor_id, event.artifact_digest,
                                                  event.event_id, when)
            elif kind is JobEventKind.FAIL:
                failure = event.failure_code
                end_attempt(AttemptStatus.FAILED, when, failure)
                retry = failure in (FailureCode.WORKER_ERROR, FailureCode.RESOURCE_LIMIT)
                if retry and len(attempts) < request.max_attempts:
                    status = JobStatus.QUEUED
                else:
                    status = JobStatus.FAILED
                    if retry:
                        failure = FailureCode.ATTEMPTS_EXHAUSTED

        journal.append(event)
        seen[event.event_id] = event
        last_time = when

    if status not in terminal:
        if now >= request.deadline_at:
            status = JobStatus.TIMEOUT_DUE
        elif status is JobStatus.RUNNING and now >= attempts[-1].lease_expires_at:
            status = JobStatus.LEASE_EXPIRED

    journal_digest = canonical_hash({
        "schema_version": 1, "kind": "synthetic_research_journal",
        "request_digest": request_digest, "events": [_plain(item) for item in journal],
    })
    state_digest = canonical_hash({
        "schema_version": 1, "kind": "synthetic_research_state",
        "journal_digest": journal_digest, "checked_at": now, "status": status.value,
        "fence_epoch": epoch, "attempts": _plain(tuple(attempts)),
        "publication": _plain(publication), "failure_code": _plain(failure),
    })
    return JobSnapshot(request, status, now, epoch, tuple(attempts), tuple(journal),
                       publication, failure, journal_digest, state_digest)


def restore_job(request: ResearchRequest, journal: tuple[JobEvent, ...],
                expected_journal_digest: str, *, now: datetime) -> JobSnapshot:
    """Recompute a pinned journal at a new observation time.

    The resulting clock-only expiry can differ from the original state, but
    journal identity cannot. Durability and origin of the expected digest
    are outside this pure reference.
    """
    _digest(expected_journal_digest)
    if type(journal) is not tuple:
        raise TypeError("Restore requires an immutable research journal")
    state = replay_job(request, journal, now=now)
    if state.journal_digest != expected_journal_digest:
        raise ValueError("Research journal does not match the pinned digest")
    return state
