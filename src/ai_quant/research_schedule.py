"""Pure deterministic schedule planning for bounded synthetic research tasks.

This module plans periodic synthetic PAPER/HISTORICAL research work from an
explicit UTC anchor and fixed cadence. It only returns immutable logical
occurrences, deadlines, dedup keys and the next planning state. It never
starts a process or service, reads a clock, touches storage or performs any
external acquisition. Callers persist the returned plan and state together
and execute any permitted task through the separate research job contracts.

Slots are due at ``anchor_at + index * cadence_seconds`` with the cutoff
inclusive. An occurrence is valid strictly before its deadline. If planning
lags behind, at most ``max_catchup`` occurrences are emitted for the most
recent valid slots; older valid slots are coalesced into the first emitted
occurrence and expired slots are counted without enumeration. An active
occurrence blocks additional planning for that schedule until the caller
records an explicit completion, so one schedule cannot overlap work.
"""

from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.research_jobs import JobKind

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_CADENCE_SECONDS = 366 * 86400
_MAX_DEADLINE_SECONDS = 366 * 86400
_MAX_CATCHUP = 32
_MAX_CAPACITY = 64
_MAX_INDEX = 2**63 - 1
_UTC_MAX = datetime.max.replace(tzinfo=timezone.utc)


def _identifier(value: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Explicit bounded research schedule identifier required")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Canonical SHA-256 schedule digest required")


def _bounded_int(value, minimum: int, maximum: int) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Explicit bounded schedule integer required")


def _plain(value):
    if type(value) is Scope:
        return {"sleeve": value.sleeve, "environment": value.environment.value}
    if isinstance(value, Enum):
        return value.value
    if type(value) is tuple:
        return [_plain(item) for item in value]
    if is_dataclass(value):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    return value


def _occurrence_key(schedule_id: str, schedule_digest: str, cadence_key: str,
                    slot_index: int, cutoff_at: datetime) -> str:
    return canonical_hash({
        "schema_version": 1,
        "kind": "synthetic_research_occurrence_idempotency",
        "schedule_id": schedule_id,
        "schedule_digest": schedule_digest,
        "cadence_key": cadence_key,
        "slot_index": slot_index,
        "cutoff_at": cutoff_at,
    })


@dataclass(frozen=True, slots=True)
class ResearchSchedule:
    """Immutable cadence and task descriptor for one synthetic research stream."""

    schedule_id: str
    owner_id: str
    scope: Scope
    kind: JobKind
    dataset_digest: str
    protocol_digest: str
    cadence_seconds: int
    anchor_at: datetime
    deadline_seconds: int
    max_catchup: int

    def __post_init__(self) -> None:
        _identifier(self.schedule_id)
        _identifier(self.owner_id)
        if (type(self.scope) is not Scope or self.scope.environment not in
                (Environment.HISTORICAL, Environment.PAPER)):
            raise ValueError("Explicit historical or paper research scope required")
        if type(self.kind) is not JobKind:
            raise TypeError("Explicit synthetic research operation required")
        _digest(self.dataset_digest)
        _digest(self.protocol_digest)
        _bounded_int(self.cadence_seconds, 1, _MAX_CADENCE_SECONDS)
        object.__setattr__(self, "anchor_at", utc_time(self.anchor_at))
        _bounded_int(self.deadline_seconds, 1, _MAX_DEADLINE_SECONDS)
        _bounded_int(self.max_catchup, 1, _MAX_CATCHUP)

    @property
    def cadence_key(self) -> str:
        """Identity of the immutable UTC cadence and anchor."""
        return canonical_hash({
            "schema_version": 1,
            "kind": "synthetic_research_cadence",
            "cadence_seconds": self.cadence_seconds,
            "anchor_at": self.anchor_at,
        })

    @property
    def schedule_digest(self) -> str:
        """Identity binding task, cadence, deadline and catch-up policy."""
        return canonical_hash({
            "schema_version": 1,
            "kind": "synthetic_research_schedule",
            "schedule": _plain(self),
        })


@dataclass(frozen=True, slots=True)
class PlannedOccurrence:
    """One deterministic slot claim, possibly coalescing older missed slots."""

    schedule_id: str
    schedule_digest: str
    cadence_key: str
    dedup_key: str
    slot_index: int
    first_slot_index: int
    covered_slots: int
    cutoff_at: datetime
    deadline_at: datetime

    def __post_init__(self) -> None:
        _identifier(self.schedule_id)
        _digest(self.schedule_digest)
        _digest(self.cadence_key)
        _digest(self.dedup_key)
        _bounded_int(self.slot_index, 0, _MAX_INDEX)
        _bounded_int(self.first_slot_index, 0, _MAX_INDEX)
        _bounded_int(self.covered_slots, 1, _MAX_INDEX)
        if (self.first_slot_index > self.slot_index
                or self.covered_slots != self.slot_index - self.first_slot_index + 1):
            raise ValueError("Occurrence coverage does not match its slot range")
        cutoff = utc_time(self.cutoff_at)
        deadline = utc_time(self.deadline_at)
        object.__setattr__(self, "cutoff_at", cutoff)
        object.__setattr__(self, "deadline_at", deadline)
        if deadline <= cutoff:
            raise ValueError("Occurrence deadline must follow its cutoff")
        expected = _occurrence_key(self.schedule_id, self.schedule_digest, self.cadence_key,
                                   self.slot_index, cutoff)
        if self.dedup_key != expected:
            raise ValueError("Occurrence dedup key does not bind immutable cadence and slot")

    @property
    def is_coalesced(self) -> bool:
        return self.covered_slots > 1


@dataclass(frozen=True, slots=True)
class ActiveJob:
    """Explicitly started occurrence; blocks overlapping schedules until finished."""

    occurrence: PlannedOccurrence
    started_at: datetime

    def __post_init__(self) -> None:
        if type(self.occurrence) is not PlannedOccurrence:
            raise TypeError("Explicit planned occurrence required")
        started = utc_time(self.started_at)
        object.__setattr__(self, "started_at", started)
        if started < self.occurrence.cutoff_at:
            raise ValueError("Active occurrence cannot start before its cutoff")
        if not started < self.occurrence.deadline_at:
            raise ValueError("Expired occurrence cannot become active")


@dataclass(frozen=True, slots=True)
class ScheduleState:
    """Immutable planner checkpoint; safe to persist and replay verbatim."""

    schedule_digest: str
    last_checked_at: datetime | None = None
    last_decided_index: int | None = None
    active: ActiveJob | None = None

    def __post_init__(self) -> None:
        _digest(self.schedule_digest)
        if self.last_checked_at is not None:
            object.__setattr__(self, "last_checked_at", utc_time(self.last_checked_at))
        if self.last_decided_index is not None:
            _bounded_int(self.last_decided_index, 0, _MAX_INDEX)
        if self.last_checked_at is None and self.last_decided_index is not None:
            raise ValueError("Schedule watermark requires an observation time")
        if self.active is not None:
            if type(self.active) is not ActiveJob:
                raise TypeError("Explicit active occurrence evidence required")
            if self.last_checked_at is None or self.last_decided_index is None:
                raise ValueError("Active occurrence requires a decided schedule state")
            occurrence = self.active.occurrence
            if (occurrence.schedule_digest != self.schedule_digest
                    or occurrence.slot_index > self.last_decided_index):
                raise ValueError("Active occurrence does not belong to decided state")
            if self.active.started_at > self.last_checked_at:
                raise ValueError("Active start lies beyond stored observation time")

    @property
    def state_digest(self) -> str:
        return canonical_hash({
            "schema_version": 1,
            "kind": "synthetic_research_schedule_state",
            "state": _plain(self),
        })


class ScheduleReason(Enum):
    PLANNED = "planned"
    NO_DUE = "no_due"
    ACTIVE_JOB = "active_job"
    BACKPRESSURE = "backpressure"
    DEADLINE_EXPIRED = "deadline_expired"
    CLOCK_REGRESSION = "clock_regression"


@dataclass(frozen=True, slots=True)
class SchedulePlan:
    """Pure planning decision, next state and deterministic audit digest."""

    schedule_id: str
    schedule_digest: str
    checked_at: datetime
    reason: ScheduleReason
    occurrences: tuple[PlannedOccurrence, ...]
    skipped_expired: int
    coalesced_slots: int
    next_cutoff_at: datetime | None
    state_before_digest: str
    state_after: ScheduleState
    plan_digest: str

    def __post_init__(self) -> None:
        _identifier(self.schedule_id)
        _digest(self.schedule_digest)
        object.__setattr__(self, "checked_at", utc_time(self.checked_at))
        if type(self.reason) is not ScheduleReason:
            raise TypeError("Explicit schedule planning reason required")
        if type(self.occurrences) is not tuple or any(
                type(item) is not PlannedOccurrence for item in self.occurrences):
            raise ValueError("Immutable bounded occurrence tuple required")
        _bounded_int(self.skipped_expired, 0, _MAX_INDEX)
        _bounded_int(self.coalesced_slots, 0, _MAX_INDEX)
        if self.next_cutoff_at is not None:
            object.__setattr__(self, "next_cutoff_at", utc_time(self.next_cutoff_at))
        _digest(self.state_before_digest)
        if type(self.state_after) is not ScheduleState:
            raise TypeError("Explicit schedule state required")
        if self.state_after.schedule_digest != self.schedule_digest:
            raise ValueError("Schedule plan state binds a different schedule")
        seen = set()
        previous = -1
        for item in self.occurrences:
            if (item.schedule_id != self.schedule_id
                    or item.schedule_digest != self.schedule_digest
                    or item.dedup_key in seen or item.slot_index <= previous):
                raise ValueError("Schedule occurrences are inconsistent or unordered")
            seen.add(item.dedup_key)
            previous = item.slot_index
        if self.reason is ScheduleReason.PLANNED:
            if not self.occurrences:
                raise ValueError("Planned decision requires at least one occurrence")
            coalesced = sum(item.covered_slots - 1 for item in self.occurrences)
            if coalesced != self.coalesced_slots:
                raise ValueError("Coalesced slot count does not match occurrence coverage")
        elif self.occurrences or self.coalesced_slots:
            raise ValueError("Non-planned decision cannot contain occurrences")
        _digest(self.plan_digest)
        body = {field.name: _plain(getattr(self, field.name))
                for field in fields(self) if field.name != "plan_digest"}
        expected = canonical_hash({
            "schema_version": 1,
            "kind": "synthetic_research_schedule_plan",
            "plan": body,
        })
        if self.plan_digest != expected:
            raise ValueError("Schedule plan digest does not match its content")


def _cutoff(spec: ResearchSchedule, index: int) -> datetime:
    _bounded_int(index, 0, _MAX_INDEX)
    try:
        return spec.anchor_at + timedelta(seconds=index * spec.cadence_seconds)
    except (OverflowError, ValueError) as exc:
        raise ValueError("Schedule cutoff exceeds supported UTC range") from exc


def _deadline(spec: ResearchSchedule, cutoff: datetime) -> datetime:
    try:
        return cutoff + timedelta(seconds=spec.deadline_seconds)
    except OverflowError:
        return _UTC_MAX


def _safe_cutoff(spec: ResearchSchedule, index: int) -> datetime | None:
    try:
        return _cutoff(spec, index)
    except ValueError:
        return None


def _validate_binding(spec: ResearchSchedule, state: ScheduleState) -> None:
    if type(spec) is not ResearchSchedule:
        raise TypeError("Validated immutable research schedule required")
    if type(state) is not ScheduleState:
        raise TypeError("Validated immutable schedule state required")
    if state.schedule_digest != spec.schedule_digest:
        raise ValueError("Schedule state binds a different immutable schedule")
    if state.last_decided_index is None:
        return
    cutoff = _cutoff(spec, state.last_decided_index)
    if cutoff > state.last_checked_at:
        raise ValueError("Schedule watermark lies beyond its observation time")
    if state.active is not None:
        occurrence = state.active.occurrence
        if (occurrence.schedule_id != spec.schedule_id
                or occurrence.cadence_key != spec.cadence_key):
            raise ValueError("Active occurrence does not match the schedule cadence")
        expected_cutoff = _cutoff(spec, occurrence.slot_index)
        if (occurrence.cutoff_at != expected_cutoff
                or occurrence.deadline_at != _deadline(spec, expected_cutoff)):
            raise ValueError("Active occurrence does not match schedule timing")


def initial_state(spec: ResearchSchedule) -> ScheduleState:
    """Create the empty watermark checkpoint for a validated schedule."""
    if type(spec) is not ResearchSchedule:
        raise TypeError("Validated immutable research schedule required")
    return ScheduleState(spec.schedule_digest)


def _plan(spec: ResearchSchedule, state: ScheduleState, now: datetime,
          reason: ScheduleReason, occurrences: tuple[PlannedOccurrence, ...],
          skipped: int, coalesced: int, next_cutoff: datetime | None,
          after: ScheduleState) -> SchedulePlan:
    body = {
        "schedule_id": spec.schedule_id,
        "schedule_digest": spec.schedule_digest,
        "checked_at": now,
        "reason": reason.value,
        "occurrences": _plain(occurrences),
        "skipped_expired": skipped,
        "coalesced_slots": coalesced,
        "next_cutoff_at": next_cutoff,
        "state_before_digest": state.state_digest,
        "state_after": _plain(after),
    }
    digest = canonical_hash({
        "schema_version": 1,
        "kind": "synthetic_research_schedule_plan",
        "plan": body,
    })
    return SchedulePlan(spec.schedule_id, spec.schedule_digest, now, reason,
                        occurrences, skipped, coalesced, next_cutoff,
                        state.state_digest, after, digest)


def plan_schedule(spec: ResearchSchedule, state: ScheduleState, now: datetime, *,
                  capacity: int = 1) -> SchedulePlan:
    """Plan bounded due occurrences at an explicit UTC observation time.

    ``capacity`` is the caller's currently available execution slots. Zero
    applies backpressure without advancing the watermark, so later planning
    coalesces the resulting missed intervals. An active occurrence blocks all
    new planning. Deadline expiry is terminal for affected slots and advances
    the watermark past them without emitting stale work.
    """
    _validate_binding(spec, state)
    _bounded_int(capacity, 0, _MAX_CAPACITY)
    now = utc_time(now)
    if state.last_checked_at is not None and now < state.last_checked_at:
        next_cutoff = _safe_cutoff(
            spec, 0 if state.last_decided_index is None else state.last_decided_index + 1)
        return _plan(spec, state, now, ScheduleReason.CLOCK_REGRESSION, (),
                     0, 0, next_cutoff, state)
    if state.active is not None:
        after = ScheduleState(spec.schedule_digest, now, state.last_decided_index,
                              state.active)
        next_cutoff = _safe_cutoff(spec, state.last_decided_index + 1)
        return _plan(spec, state, now, ScheduleReason.ACTIVE_JOB, (),
                     0, 0, next_cutoff, after)
    if now < spec.anchor_at:
        after = ScheduleState(spec.schedule_digest, now, None, None)
        return _plan(spec, state, now, ScheduleReason.NO_DUE, (),
                     0, 0, spec.anchor_at, after)

    elapsed = now - spec.anchor_at
    latest_index = elapsed // timedelta(seconds=spec.cadence_seconds)
    first_index = 0 if state.last_decided_index is None else state.last_decided_index + 1
    if first_index > latest_index:
        after = ScheduleState(spec.schedule_digest, now, state.last_decided_index,
                              None)
        return _plan(spec, state, now, ScheduleReason.NO_DUE, (),
                     0, 0, _safe_cutoff(spec, first_index), after)

    threshold = now - timedelta(seconds=spec.deadline_seconds)
    if threshold < spec.anchor_at:
        minimum_valid = 0
    else:
        minimum_valid = ((threshold - spec.anchor_at)
                         // timedelta(seconds=spec.cadence_seconds)) + 1
    skipped = 0
    if minimum_valid > first_index:
        expired_last = min(latest_index, minimum_valid - 1)
        if expired_last >= first_index:
            skipped = expired_last - first_index + 1
    if now == _UTC_MAX:
        # No representable strictly-future deadline exists at the maximum UTC
        # instant, so every due slot is conservatively expired.
        skipped = latest_index - first_index + 1
        minimum_valid = latest_index + 1
    first_valid = max(first_index, minimum_valid)
    if first_valid > latest_index:
        after = ScheduleState(spec.schedule_digest, now, latest_index, None)
        return _plan(spec, state, now, ScheduleReason.DEADLINE_EXPIRED, (),
                     skipped, 0, _safe_cutoff(spec, latest_index + 1), after)
    if capacity == 0:
        after = ScheduleState(spec.schedule_digest, now, state.last_decided_index,
                              None)
        return _plan(spec, state, now, ScheduleReason.BACKPRESSURE, (),
                     0, 0, _safe_cutoff(spec, first_index), after)

    limit = min(spec.max_catchup, capacity)
    due_count = latest_index - first_valid + 1
    if due_count <= limit:
        ranges = [(index, index) for index in range(first_valid, latest_index + 1)]
    else:
        retained_start = latest_index - limit + 1
        ranges = [(first_valid, retained_start)]
        ranges.extend((index, index)
                      for index in range(retained_start + 1, latest_index + 1))
    occurrences = []
    for first_slot, slot in ranges:
        cutoff = _cutoff(spec, slot)
        deadline = _deadline(spec, cutoff)
        dedup = _occurrence_key(spec.schedule_id, spec.schedule_digest,
                                spec.cadence_key, slot, cutoff)
        occurrences.append(PlannedOccurrence(
            spec.schedule_id, spec.schedule_digest, spec.cadence_key, dedup,
            slot, first_slot, slot - first_slot + 1, cutoff, deadline))
    occurrences_tuple = tuple(occurrences)
    after = ScheduleState(spec.schedule_digest, now, latest_index, None)
    coalesced = sum(item.covered_slots - 1 for item in occurrences_tuple)
    return _plan(spec, state, now, ScheduleReason.PLANNED, occurrences_tuple,
                 skipped, coalesced, _safe_cutoff(spec, latest_index + 1), after)


def start_occurrence(spec: ResearchSchedule, state: ScheduleState,
                     occurrence: PlannedOccurrence, *, now: datetime) -> ScheduleState:
    """Record one explicit start; rejects overlap, expiry and unresolved clocks."""
    _validate_binding(spec, state)
    if type(occurrence) is not PlannedOccurrence:
        raise TypeError("Explicit planned occurrence required")
    now = utc_time(now)
    if (occurrence.schedule_id != spec.schedule_id
            or occurrence.schedule_digest != spec.schedule_digest
            or occurrence.cadence_key != spec.cadence_key):
        raise ValueError("Occurrence does not bind this immutable schedule")
    cutoff = _cutoff(spec, occurrence.slot_index)
    if (occurrence.cutoff_at != cutoff
            or occurrence.deadline_at != _deadline(spec, cutoff)):
        raise ValueError("Occurrence does not match immutable schedule timing")
    if state.active is not None:
        if state.active.occurrence == occurrence and state.active.started_at == now:
            return state
        raise ValueError("Schedule already has an active occurrence")
    if state.last_checked_at is None or state.last_decided_index is None:
        raise ValueError("Occurrence has not been decided by the planner")
    if now < state.last_checked_at:
        raise ValueError("Schedule start observation regresses")
    if occurrence.slot_index > state.last_decided_index:
        raise ValueError("Occurrence slot has not been decided")
    if not now < occurrence.deadline_at:
        raise ValueError("Occurrence deadline has expired")
    active = ActiveJob(occurrence, now)
    return ScheduleState(spec.schedule_digest, now, state.last_decided_index, active)


def finish_occurrence(spec: ResearchSchedule, state: ScheduleState, *,
                      dedup_key: str, now: datetime) -> ScheduleState:
    """Record explicit completion evidence for the one active occurrence."""
    _validate_binding(spec, state)
    _digest(dedup_key)
    now = utc_time(now)
    if state.active is None:
        raise ValueError("Schedule has no active occurrence")
    if state.active.occurrence.dedup_key != dedup_key:
        raise ValueError("Active occurrence identity mismatch")
    if now < state.active.started_at:
        raise ValueError("Schedule completion precedes its start")
    if state.last_checked_at is not None and now < state.last_checked_at:
        raise ValueError("Schedule completion observation regresses")
    return ScheduleState(spec.schedule_digest, now, state.last_decided_index, None)
