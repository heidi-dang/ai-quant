"""Bounded local synthetic research resource admission; no execution.

All work and memory values are abstract synthetic units on one explicit
integer millisecond fixture clock. This module makes logical admission,
priority, quota and bounded-queue decisions only. It never starts, schedules
or terminates a process, executes a command, accesses files or the network,
or touches any financial, risk or ledger path. OS enforcement, durable queues
and caller authentication require separate qualified integration.
"""

from dataclasses import dataclass
from enum import Enum
import hmac
import re
from threading import Lock

from ai_quant.contracts import canonical_hash

_LABEL = re.compile(r"fixture-[a-z0-9][a-z0-9-]{0,47}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_UNITS = 10_000
_MAX_SLEEVES = 64
_MAX_QUEUE = 256
_MAX_LEASE_MS = 3_600_000
_MAX_CALLS = 10_000
_MAX_TICK = 2**63 - 1 - _MAX_LEASE_MS


def _integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Explicit bounded integer required")


def _label(value):
    if type(value) is not str or _LABEL.fullmatch(value) is None:
        raise ValueError("Only bounded synthetic fixture labels are accepted")


def _digest(value):
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("Canonical lowercase SHA-256 digest required")


class WorkPriority(Enum):
    MONITORING = "monitoring"
    INTERACTIVE_RESEARCH = "interactive-research"
    BATCH_RESEARCH = "batch-research"


_RANK = {
    WorkPriority.MONITORING: 2,
    WorkPriority.INTERACTIVE_RESEARCH: 1,
    WorkPriority.BATCH_RESEARCH: 0,
}


@dataclass(frozen=True, slots=True)
class ResourceQuota:
    work_units: int
    memory_units: int

    def __post_init__(self):
        _integer(self.work_units, 1, _MAX_UNITS)
        _integer(self.memory_units, 1, _MAX_UNITS)


@dataclass(frozen=True, slots=True)
class ResourcePolicy:
    sleeves: tuple[str, ...]
    total_work_units: int
    total_memory_units: int
    monitoring_reserve_work_units: int
    monitoring_reserve_memory_units: int
    job_quota: ResourceQuota
    sleeve_quota: ResourceQuota
    queue_limit: int
    max_lease_ms: int

    def __post_init__(self):
        if (type(self.sleeves) is not tuple
                or not 1 <= len(self.sleeves) <= _MAX_SLEEVES
                or any(type(sleeve) is not str for sleeve in self.sleeves)
                or len(set(self.sleeves)) != len(self.sleeves)):
            raise ValueError("Unique bounded fixture sleeve registry required")
        for sleeve in self.sleeves:
            _label(sleeve)
        _integer(self.total_work_units, 2, _MAX_UNITS)
        _integer(self.total_memory_units, 2, _MAX_UNITS)
        _integer(self.monitoring_reserve_work_units, 1, self.total_work_units - 1)
        _integer(self.monitoring_reserve_memory_units, 1, self.total_memory_units - 1)
        if (type(self.job_quota) is not ResourceQuota
                or type(self.sleeve_quota) is not ResourceQuota):
            raise ValueError("Explicit job and sleeve quotas required")
        if (self.job_quota.work_units > self.sleeve_quota.work_units
                or self.job_quota.memory_units > self.sleeve_quota.memory_units
                or self.sleeve_quota.work_units > self.total_work_units
                or self.sleeve_quota.memory_units > self.total_memory_units):
            raise ValueError("Quotas must be ordered within total capacity")
        _integer(self.queue_limit, 0, _MAX_QUEUE)
        _integer(self.max_lease_ms, 1, _MAX_LEASE_MS)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": 1,
            "kind": "synthetic_research_resource_policy",
            "sleeves": list(self.sleeves),
            "total_work_units": self.total_work_units,
            "total_memory_units": self.total_memory_units,
            "monitoring_reserve_work_units": self.monitoring_reserve_work_units,
            "monitoring_reserve_memory_units": self.monitoring_reserve_memory_units,
            "job_quota": [self.job_quota.work_units, self.job_quota.memory_units],
            "sleeve_quota": [self.sleeve_quota.work_units, self.sleeve_quota.memory_units],
            "queue_limit": self.queue_limit,
            "max_lease_ms": self.max_lease_ms,
        })


@dataclass(frozen=True, slots=True)
class ResourceRequest:
    job_id: str
    sleeve: str
    priority: WorkPriority
    work_units: int
    memory_units: int
    lease_ms: int

    def __post_init__(self):
        _label(self.job_id)
        _label(self.sleeve)
        if type(self.priority) is not WorkPriority:
            raise ValueError("Explicit synthetic work priority required")
        _integer(self.work_units, 1, _MAX_UNITS)
        _integer(self.memory_units, 1, _MAX_UNITS)
        _integer(self.lease_ms, 1, _MAX_LEASE_MS)


@dataclass(frozen=True, slots=True)
class Allocation:
    request: ResourceRequest
    admitted_at_ms: int
    expires_at_ms: int

    def __post_init__(self):
        if type(self.request) is not ResourceRequest:
            raise ValueError("Explicit immutable resource request required")
        _integer(self.admitted_at_ms, 0, _MAX_TICK)
        _integer(self.expires_at_ms, 1, 2**63 - 1)
        if self.expires_at_ms <= self.admitted_at_ms:
            raise ValueError("Allocation expiry must follow admission")


@dataclass(frozen=True, slots=True)
class QueuedWork:
    request: ResourceRequest
    queued_at_ms: int
    sequence: int

    def __post_init__(self):
        if type(self.request) is not ResourceRequest:
            raise ValueError("Explicit immutable queued request required")
        _integer(self.queued_at_ms, 0, _MAX_TICK)
        _integer(self.sequence, 1, _MAX_CALLS)


class AdmissionOutcome(Enum):
    ADMITTED = "admitted"
    QUEUED = "queued"
    SHED = "shed"
    REJECTED = "rejected"


class AdmissionReason(Enum):
    ADMITTED = "admitted"
    QUEUED = "queued"
    CAPACITY = "capacity"
    MONITORING_RESERVE = "monitoring-reserve"
    SLEEVE_QUOTA = "sleeve-quota"
    QUEUE_FULL = "queue-full"
    JOB_QUOTA = "job-quota"
    LEASE_LIMIT = "lease-limit"
    DUPLICATE = "duplicate"
    UNKNOWN_SLEEVE = "unknown-sleeve"
    CLOCK_REGRESSION = "clock-regression"


@dataclass(frozen=True, slots=True)
class AdmissionDecision:
    outcome: AdmissionOutcome
    reason: AdmissionReason
    job_id: str
    activated: tuple[str, ...] = ()
    evicted_job_id: str | None = None

    def __post_init__(self):
        if type(self.outcome) is not AdmissionOutcome or type(self.reason) is not AdmissionReason:
            raise ValueError("Explicit admission outcome and reason required")
        _label(self.job_id)
        if (type(self.activated) is not tuple
                or any(type(job_id) is not str for job_id in self.activated)):
            raise ValueError("Explicit immutable activated job tuple required")
        for job_id in self.activated:
            _label(job_id)
        if self.evicted_job_id is not None:
            _label(self.evicted_job_id)

    @property
    def admitted(self) -> bool:
        return self.outcome is AdmissionOutcome.ADMITTED

    @property
    def queued(self) -> bool:
        return self.outcome is AdmissionOutcome.QUEUED

    @property
    def shed(self) -> bool:
        return self.outcome is AdmissionOutcome.SHED

    @property
    def rejected(self) -> bool:
        return self.outcome is AdmissionOutcome.REJECTED


class ReleaseOutcome(Enum):
    RELEASED = "released"
    CANCELLED = "cancelled"
    UNKNOWN_JOB = "unknown-job"
    CLOCK_REGRESSION = "clock-regression"


@dataclass(frozen=True, slots=True)
class ReleaseDecision:
    job_id: str
    outcome: ReleaseOutcome
    activated: tuple[str, ...] = ()

    def __post_init__(self):
        _label(self.job_id)
        if type(self.outcome) is not ReleaseOutcome:
            raise ValueError("Explicit release outcome required")
        if (type(self.activated) is not tuple
                or any(type(job_id) is not str for job_id in self.activated)):
            raise ValueError("Explicit immutable activated job tuple required")
        for job_id in self.activated:
            _label(job_id)


@dataclass(frozen=True, slots=True)
class ResourceSnapshot:
    as_of_ms: int | None
    active: tuple[Allocation, ...]
    queued: tuple[QueuedWork, ...]
    seen_job_ids: tuple[str, ...]
    used_work_units: int
    used_memory_units: int
    digest: str

    def __post_init__(self):
        _digest(self.digest)
        if self.as_of_ms is not None:
            _integer(self.as_of_ms, 0, _MAX_TICK)


@dataclass(frozen=True, slots=True)
class AdmissionCall:
    now_ms: int
    request: ResourceRequest

    def __post_init__(self):
        _integer(self.now_ms, 0, _MAX_TICK)
        if type(self.request) is not ResourceRequest:
            raise ValueError("Explicit immutable admission request required")


@dataclass(frozen=True, slots=True)
class ReleaseCall:
    now_ms: int
    job_id: str

    def __post_init__(self):
        _integer(self.now_ms, 0, _MAX_TICK)
        _label(self.job_id)


@dataclass(frozen=True, slots=True)
class ReplayReceipt:
    decisions: tuple[AdmissionDecision | ReleaseDecision, ...]
    snapshot: ResourceSnapshot
    digest: str

    def __post_init__(self):
        _digest(self.digest)


def _request_body(request):
    return {
        "job_id": request.job_id,
        "sleeve": request.sleeve,
        "priority": request.priority.value,
        "work_units": request.work_units,
        "memory_units": request.memory_units,
        "lease_ms": request.lease_ms,
    }


def _allocation_body(allocation):
    body = _request_body(allocation.request)
    body["admitted_at_ms"] = allocation.admitted_at_ms
    body["expires_at_ms"] = allocation.expires_at_ms
    return body


def _queued_body(queued):
    return {
        "request": _request_body(queued.request),
        "queued_at_ms": queued.queued_at_ms,
        "sequence": queued.sequence,
    }


def _call_body(call):
    if type(call) is AdmissionCall:
        return {
            "kind": "admit",
            "now_ms": call.now_ms,
            "request": _request_body(call.request),
        }
    return {"kind": "release", "now_ms": call.now_ms, "job_id": call.job_id}


def _decision_body(decision):
    if type(decision) is AdmissionDecision:
        return {
            "kind": "admission",
            "outcome": decision.outcome.value,
            "reason": decision.reason.value,
            "job_id": decision.job_id,
            "activated": list(decision.activated),
            "evicted_job_id": decision.evicted_job_id,
        }
    return {
        "kind": "release",
        "outcome": decision.outcome.value,
        "job_id": decision.job_id,
        "activated": list(decision.activated),
    }


class ResearchResourceBudget:
    """Single in-process research-only admission authority.

    Research work cannot consume the configured monitoring reserve; monitoring
    work can use both the reserve and unused ordinary capacity. Work is held
    until explicit release or exact millisecond lease expiry. Overload is
    handled through a bounded priority queue; a higher-priority arrival may
    replace the worst queued work, otherwise it is deterministically shed.
    """

    def __init__(self, policy: ResourcePolicy):
        if type(policy) is not ResourcePolicy:
            raise ValueError("Explicit immutable resource policy required")
        self._policy = policy
        self._sleeves = frozenset(policy.sleeves)
        self._allocations = {}
        self._queue = []
        self._seen = set()
        self._sleeve_work = {sleeve: 0 for sleeve in policy.sleeves}
        self._sleeve_memory = {sleeve: 0 for sleeve in policy.sleeves}
        self._used_work = 0
        self._used_memory = 0
        self._last_tick = None
        self._next_sequence = 1
        self._journal = []
        self._lock = Lock()

    @property
    def policy(self) -> ResourcePolicy:
        return self._policy

    @property
    def journal(self):
        with self._lock:
            return tuple(self._journal)

    def _add_allocation(self, request, now_ms):
        allocation = Allocation(request, now_ms, now_ms + request.lease_ms)
        self._allocations[request.job_id] = allocation
        self._sleeve_work[request.sleeve] += request.work_units
        self._sleeve_memory[request.sleeve] += request.memory_units
        self._used_work += request.work_units
        self._used_memory += request.memory_units

    def _remove_allocation(self, allocation):
        request = allocation.request
        del self._allocations[request.job_id]
        self._sleeve_work[request.sleeve] -= request.work_units
        self._sleeve_memory[request.sleeve] -= request.memory_units
        self._used_work -= request.work_units
        self._used_memory -= request.memory_units

    def _expire(self, now_ms):
        expired = sorted(
            (allocation for allocation in self._allocations.values()
             if allocation.expires_at_ms <= now_ms),
            key=lambda allocation: allocation.request.job_id,
        )
        for allocation in expired:
            self._remove_allocation(allocation)

    def _block_reason(self, request):
        policy = self._policy
        if (self._sleeve_work[request.sleeve] + request.work_units
                > policy.sleeve_quota.work_units
                or self._sleeve_memory[request.sleeve] + request.memory_units
                > policy.sleeve_quota.memory_units):
            return AdmissionReason.SLEEVE_QUOTA
        total_work = self._used_work + request.work_units
        total_memory = self._used_memory + request.memory_units
        if total_work > policy.total_work_units or total_memory > policy.total_memory_units:
            return AdmissionReason.CAPACITY
        if request.priority is not WorkPriority.MONITORING:
            if (total_work > policy.total_work_units - policy.monitoring_reserve_work_units
                    or total_memory
                    > policy.total_memory_units - policy.monitoring_reserve_memory_units):
                return AdmissionReason.MONITORING_RESERVE
        return None

    @staticmethod
    def _queue_key(queued):
        return (-_RANK[queued.request.priority], queued.sequence)

    def _insert_queue(self, request, now_ms):
        queued = QueuedWork(request, now_ms, self._next_sequence)
        self._next_sequence += 1
        self._queue.append(queued)
        self._queue.sort(key=self._queue_key)

    def _drain(self, now_ms):
        activated = []
        remaining = []
        for queued in self._queue:
            if self._block_reason(queued.request) is None:
                self._add_allocation(queued.request, now_ms)
                activated.append(queued.request.job_id)
            else:
                remaining.append(queued)
        self._queue = remaining
        return tuple(activated)

    def _tick(self, now_ms):
        self._last_tick = now_ms
        self._expire(now_ms)
        return self._drain(now_ms)

    def _snapshot_locked(self):
        active = tuple(
            self._allocations[job_id] for job_id in sorted(self._allocations)
        )
        queued = tuple(self._queue)
        seen = tuple(sorted(self._seen))
        digest = canonical_hash({
            "schema_version": 1,
            "kind": "synthetic_research_resource_snapshot",
            "as_of_ms": self._last_tick,
            "active": [_allocation_body(item) for item in active],
            "queued": [_queued_body(item) for item in queued],
            "seen_job_ids": list(seen),
            "used_work_units": self._used_work,
            "used_memory_units": self._used_memory,
        })
        return ResourceSnapshot(
            self._last_tick, active, queued, seen,
            self._used_work, self._used_memory, digest,
        )

    def snapshot(self) -> ResourceSnapshot:
        with self._lock:
            return self._snapshot_locked()

    def admit(self, request: ResourceRequest, now_ms: int) -> AdmissionDecision:
        if type(request) is not ResourceRequest:
            raise ValueError("Explicit immutable synthetic resource request required")
        _integer(now_ms, 0, _MAX_TICK)
        with self._lock:
            if len(self._journal) >= _MAX_CALLS:
                raise ValueError("Resource admission journal bound exceeded")
            call = AdmissionCall(now_ms, request)
            if request.sleeve not in self._sleeves:
                decision = AdmissionDecision(
                    AdmissionOutcome.REJECTED, AdmissionReason.UNKNOWN_SLEEVE,
                    request.job_id,
                )
                self._journal.append(call)
                return decision
            if self._last_tick is not None and now_ms < self._last_tick:
                decision = AdmissionDecision(
                    AdmissionOutcome.REJECTED, AdmissionReason.CLOCK_REGRESSION,
                    request.job_id,
                )
                self._journal.append(call)
                return decision
            activated = self._tick(now_ms)
            if request.job_id in self._seen:
                decision = AdmissionDecision(
                    AdmissionOutcome.REJECTED, AdmissionReason.DUPLICATE,
                    request.job_id, activated,
                )
                self._journal.append(call)
                return decision
            self._seen.add(request.job_id)
            if (request.work_units > self._policy.job_quota.work_units
                    or request.memory_units > self._policy.job_quota.memory_units):
                decision = AdmissionDecision(
                    AdmissionOutcome.REJECTED, AdmissionReason.JOB_QUOTA,
                    request.job_id, activated,
                )
            elif request.lease_ms > self._policy.max_lease_ms:
                decision = AdmissionDecision(
                    AdmissionOutcome.REJECTED, AdmissionReason.LEASE_LIMIT,
                    request.job_id, activated,
                )
            else:
                reason = self._block_reason(request)
                if reason is None:
                    self._add_allocation(request, now_ms)
                    decision = AdmissionDecision(
                        AdmissionOutcome.ADMITTED, AdmissionReason.ADMITTED,
                        request.job_id, activated,
                    )
                elif self._policy.queue_limit == 0:
                    decision = AdmissionDecision(
                        AdmissionOutcome.SHED, reason, request.job_id, activated,
                    )
                elif len(self._queue) < self._policy.queue_limit:
                    self._insert_queue(request, now_ms)
                    decision = AdmissionDecision(
                        AdmissionOutcome.QUEUED, AdmissionReason.QUEUED,
                        request.job_id, activated,
                    )
                else:
                    worst = self._queue[-1]
                    if _RANK[request.priority] > _RANK[worst.request.priority]:
                        self._queue.pop()
                        self._insert_queue(request, now_ms)
                        decision = AdmissionDecision(
                            AdmissionOutcome.QUEUED, AdmissionReason.QUEUED,
                            request.job_id, activated, worst.request.job_id,
                        )
                    else:
                        decision = AdmissionDecision(
                            AdmissionOutcome.SHED, AdmissionReason.QUEUE_FULL,
                            request.job_id, activated,
                        )
            self._journal.append(call)
            return decision

    def release(self, job_id: str, now_ms: int) -> ReleaseDecision:
        _label(job_id)
        _integer(now_ms, 0, _MAX_TICK)
        with self._lock:
            if len(self._journal) >= _MAX_CALLS:
                raise ValueError("Resource admission journal bound exceeded")
            call = ReleaseCall(now_ms, job_id)
            if self._last_tick is not None and now_ms < self._last_tick:
                decision = ReleaseDecision(job_id, ReleaseOutcome.CLOCK_REGRESSION)
                self._journal.append(call)
                return decision
            self._last_tick = now_ms
            self._expire(now_ms)
            if job_id in self._allocations:
                self._remove_allocation(self._allocations[job_id])
                outcome = ReleaseOutcome.RELEASED
            else:
                index = next(
                    (index for index, queued in enumerate(self._queue)
                     if queued.request.job_id == job_id),
                    None,
                )
                if index is None:
                    outcome = ReleaseOutcome.UNKNOWN_JOB
                else:
                    del self._queue[index]
                    outcome = ReleaseOutcome.CANCELLED
            activated = self._drain(now_ms)
            decision = ReleaseDecision(job_id, outcome, activated)
            self._journal.append(call)
            return decision

    def replay(self) -> ReplayReceipt:
        with self._lock:
            receipt = replay_resource_budget(self._policy, tuple(self._journal))
            if receipt.snapshot.digest != self._snapshot_locked().digest:
                raise RuntimeError("Resource admission replay state mismatch")
            return receipt


def replay_resource_budget(policy: ResourcePolicy, calls, *,
                           expected_digest: str | None = None) -> ReplayReceipt:
    """Re-execute recorded logical calls on an isolated fresh authority."""
    if type(policy) is not ResourcePolicy:
        raise ValueError("Explicit immutable resource policy required")
    if expected_digest is not None:
        _digest(expected_digest)
    budget = ResearchResourceBudget(policy)
    recorded_calls = []
    decisions = []
    for index, call in enumerate(calls):
        if index >= _MAX_CALLS:
            raise ValueError("Resource admission journal bound exceeded")
        if type(call) is AdmissionCall:
            decisions.append(budget.admit(call.request, call.now_ms))
        elif type(call) is ReleaseCall:
            decisions.append(budget.release(call.job_id, call.now_ms))
        else:
            raise ValueError("Unsupported resource admission call")
        recorded_calls.append(call)
    snapshot = budget.snapshot()
    digest = canonical_hash({
        "schema_version": 1,
        "kind": "synthetic_research_resource_replay",
        "policy_sha256": policy.sha256,
        "calls": [_call_body(call) for call in recorded_calls],
        "decisions": [_decision_body(decision) for decision in decisions],
        "snapshot_digest": snapshot.digest,
    })
    if expected_digest is not None and not hmac.compare_digest(digest, expected_digest):
        raise ValueError("Resource admission replay digest mismatch")
    return ReplayReceipt(tuple(decisions), snapshot, digest)
