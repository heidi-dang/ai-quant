"""Pure bounded synthetic surveillance scheduler; no feed or execution.

The fixture accepts project-authored synthetic venue/instrument observations
and produces a deterministic coarse/focused work plan, stale/gapped book flags
and bounded fair admission. Stale or gapped books are never reported healthy,
and unknown evidence is lowest priority. This module opens no connection,
starts no timer or worker, consumes no real feed, does not alter risk state and
cannot execute or authorize any action. Caller authentication, real feed
qualification and durable scheduling remain outside this pure reference.
"""

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import utc_time

_VENUE = re.compile(r"synthetic-[a-z0-9][a-z0-9-]{0,47}")
_INSTRUMENT = re.compile(
    r"[A-Z0-9][A-Z0-9.-]{0,31}/[A-Z0-9][A-Z0-9.-]{0,31}"
)
_MAX_TARGETS = 128
_MAX_CAPACITY = 128
_MAX_SEQUENCE = 2**63 - 1
_MAX_AGE = timedelta(days=1)


def _integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Explicit bounded integer required")


def _micros(value: timedelta) -> int:
    return (value.days * 86400 + value.seconds) * 1_000_000 + value.microseconds


@dataclass(frozen=True, slots=True)
class SurveillanceTarget:
    """Synthetic venue and spot instrument only; never an external address."""

    venue: str
    instrument: str

    def __post_init__(self) -> None:
        if type(self.venue) is not str or _VENUE.fullmatch(self.venue) is None:
            raise ValueError("Only bounded synthetic surveillance venues are accepted")
        if (type(self.instrument) is not str
                or _INSTRUMENT.fullmatch(self.instrument) is None):
            raise ValueError("Explicit synthetic BASE/QUOTE surveillance instrument required")
        base, quote = self.instrument.split("/")
        if base == quote:
            raise ValueError("Base and quote must differ")

    @property
    def key(self) -> tuple[str, str]:
        return self.venue, self.instrument


class WorkloadTier(Enum):
    COARSE = "coarse-universe"
    FOCUSED = "focused-orderbook"

    @property
    def weight(self) -> int:
        """Focused order-book work consumes more bounded admission units."""
        return 1 if self is WorkloadTier.COARSE else 2


class BookFlag(Enum):
    STALE = "stale-book"
    GAPPED = "gapped-book"
    UNKNOWN = "unknown-book"


class AdmissionDecision(Enum):
    ADMITTED = "admitted"
    BURST_TIER_SHED = "burst-tier-shed"
    CAPACITY_SHED = "capacity-shed"
    VENUE_QUOTA_SHED = "venue-quota-shed"


@dataclass(frozen=True, slots=True)
class BookObservation:
    """Caller-supplied synthetic book evidence; not a live market feed.

    ``expected_sequence`` is the contiguous sequence expected from the invented
    fixture stream. A different observed ``sequence`` is flagged GAPPED.
    """

    target: SurveillanceTarget
    source_at: datetime
    observed_at: datetime
    sequence: int
    expected_sequence: int

    def __post_init__(self) -> None:
        if type(self.target) is not SurveillanceTarget:
            raise ValueError("Explicit synthetic surveillance target required")
        source = utc_time(self.source_at)
        observed = utc_time(self.observed_at)
        if source > observed:
            raise ValueError("Observation cannot precede the synthetic source event")
        _integer(self.sequence, 0, _MAX_SEQUENCE)
        _integer(self.expected_sequence, 0, _MAX_SEQUENCE)
        object.__setattr__(self, "source_at", source)
        object.__setattr__(self, "observed_at", observed)


@dataclass(frozen=True, slots=True)
class SurveillanceCandidate:
    target: SurveillanceTarget
    tier: WorkloadTier
    observation: BookObservation | None = None

    def __post_init__(self) -> None:
        if (type(self.target) is not SurveillanceTarget
                or type(self.tier) is not WorkloadTier):
            raise ValueError("Explicit synthetic surveillance target and workload tier required")
        if self.observation is not None:
            if type(self.observation) is not BookObservation:
                raise ValueError("Explicit typed synthetic book observation required")
            if self.observation.target != self.target:
                raise ValueError("Book observation belongs to a different surveillance target")


@dataclass(frozen=True, slots=True)
class BookAssessment:
    target: SurveillanceTarget
    tier: WorkloadTier
    flags: tuple[BookFlag, ...]
    source_at: datetime | None
    observed_at: datetime | None
    age: timedelta | None

    @property
    def known(self) -> bool:
        return BookFlag.UNKNOWN not in self.flags

    @property
    def healthy(self) -> bool:
        return self.known and not self.flags

    @property
    def stale(self) -> bool:
        return BookFlag.STALE in self.flags

    @property
    def gapped(self) -> bool:
        return BookFlag.GAPPED in self.flags


def assess_book(candidate: SurveillanceCandidate, *, now: datetime,
                max_source_age: timedelta) -> BookAssessment:
    """Return deterministic stale/gapped/unknown flags for one synthetic item.

    Missing evidence is UNKNOWN, never healthy. A known book is STALE when the
    age of its source timestamp strictly exceeds the bounded policy limit, and
    GAPPED when the observed sequence differs from the expected contiguous one.
    A book observed after the explicit cutoff is rejected as future evidence.
    """
    if type(candidate) is not SurveillanceCandidate:
        raise ValueError("Explicit synthetic surveillance candidate required")
    if type(max_source_age) is not timedelta or not (
            timedelta(0) < max_source_age <= _MAX_AGE):
        raise ValueError("Explicit positive bounded source freshness required")
    cutoff = utc_time(now)
    observation = candidate.observation
    if observation is None:
        return BookAssessment(candidate.target, candidate.tier,
                              (BookFlag.UNKNOWN,), None, None, None)
    if observation.observed_at > cutoff:
        raise ValueError("Book observation was not yet observed at the cutoff")
    age = cutoff - observation.source_at
    flags = []
    if age > max_source_age:
        flags.append(BookFlag.STALE)
    if observation.sequence != observation.expected_sequence:
        flags.append(BookFlag.GAPPED)
    return BookAssessment(candidate.target, candidate.tier, tuple(flags),
                          observation.source_at, observation.observed_at, age)


@dataclass(frozen=True, slots=True)
class SurveillancePolicy:
    max_source_age: timedelta
    capacity: int
    burst_capacity: int
    per_venue_capacity: int

    def __post_init__(self) -> None:
        if type(self.max_source_age) is not timedelta or not (
                timedelta(0) < self.max_source_age <= _MAX_AGE):
            raise ValueError("Explicit positive bounded source freshness required")
        _integer(self.capacity, 1, _MAX_CAPACITY)
        _integer(self.burst_capacity, 1, self.capacity)
        _integer(self.per_venue_capacity, 1, self.capacity)


@dataclass(frozen=True, slots=True)
class ScheduledWork:
    target: SurveillanceTarget
    tier: WorkloadTier
    flags: tuple[BookFlag, ...]
    priority: int
    weight: int
    decision: AdmissionDecision

    @property
    def admitted(self) -> bool:
        return self.decision is AdmissionDecision.ADMITTED


@dataclass(frozen=True, slots=True)
class SurveillancePlan:
    as_of: datetime
    burst: bool
    effective_capacity: int
    assessments: tuple[BookAssessment, ...]
    admitted: tuple[ScheduledWork, ...]
    shed: tuple[ScheduledWork, ...]
    used_capacity: int
    admitted_by_venue: tuple[tuple[str, int], ...]
    plan_digest: str

    @property
    def research_only(self) -> bool:
        return True

    @property
    def executable(self) -> bool:
        return False


def _priority(assessment: BookAssessment) -> int:
    """Order known invalid, known healthy, then unknown evidence.

    0 focused stale/gapped, 1 focused healthy, 2 coarse stale/gapped,
    3 coarse healthy, 4 unknown. Stale/gapped are known invalid states, not
    healthy; unknown never displaces known evidence.
    """
    if not assessment.known:
        return 4
    invalid = bool(assessment.flags)
    if assessment.tier is WorkloadTier.FOCUSED:
        return 0 if invalid else 1
    return 2 if invalid else 3


def _ordered(work):
    return tuple(sorted(work, key=lambda item: (
        item.priority, item.target.venue, item.target.instrument, item.tier.value
    )))


class SurveillanceScheduler:
    """Pure deterministic scheduler over one immutable synthetic candidate set.

    Coarse universe discovery costs one admission unit per item; focused
    order-book monitoring costs two. Capacity and per-venue quota bound total
    and per-venue admitted weight. Within a priority level, venues are served
    in deterministic round-robin order so a large venue cannot starve another
    with the same priority. Under burst, all coarse work is shed and only the
    smaller burst capacity remains. The caller supplies synthetic candidates
    and the observation clock; no work is launched and no state is persisted.
    """

    def __init__(self, policy: SurveillancePolicy):
        if type(policy) is not SurveillancePolicy:
            raise ValueError("Explicit immutable surveillance policy required")
        self._policy = policy

    def schedule(self, candidates: tuple[SurveillanceCandidate, ...], *,
                 now: datetime, burst: bool = False) -> SurveillancePlan:
        if type(candidates) is not tuple:
            raise ValueError("Immutable tuple of synthetic surveillance candidates required")
        if len(candidates) > _MAX_TARGETS:
            raise ValueError("Surveillance candidate bound exceeded")
        if type(burst) is not bool:
            raise ValueError("Explicit boolean burst signal required")
        cutoff = utc_time(now)
        policy = self._policy
        seen = set()
        for candidate in candidates:
            if type(candidate) is not SurveillanceCandidate:
                raise ValueError("Explicit synthetic surveillance candidate required")
            if candidate.target.key in seen:
                raise ValueError("Duplicate synthetic surveillance target")
            seen.add(candidate.target.key)

        ordered_candidates = sorted(candidates, key=lambda item: item.target.key)
        assessments = tuple(
            assess_book(candidate, now=cutoff, max_source_age=policy.max_source_age)
            for candidate in ordered_candidates
        )
        effective_capacity = (
            policy.burst_capacity if burst else policy.capacity
        )

        admitted = []
        shed = []
        used_capacity = 0
        venue_used: dict[str, int] = {}
        classes: dict[int, dict[str, deque]] = {}
        for assessment in assessments:
            priority = _priority(assessment)
            weight = assessment.tier.weight
            if burst and assessment.tier is WorkloadTier.COARSE:
                shed.append(ScheduledWork(
                    assessment.target, assessment.tier, assessment.flags,
                    priority, weight, AdmissionDecision.BURST_TIER_SHED,
                ))
                continue
            classes.setdefault(priority, {}).setdefault(
                assessment.target.venue, deque()
            ).append((assessment, priority, weight))

        for priority in sorted(classes):
            queues = classes[priority]
            venues = sorted(queues)
            while any(queues[venue] for venue in venues):
                for venue in venues:
                    queue = queues[venue]
                    if not queue:
                        continue
                    assessment, rank, weight = queue.popleft()
                    if used_capacity + weight > effective_capacity:
                        shed.append(ScheduledWork(
                            assessment.target, assessment.tier, assessment.flags,
                            rank, weight, AdmissionDecision.CAPACITY_SHED,
                        ))
                    elif venue_used.get(venue, 0) + weight > policy.per_venue_capacity:
                        shed.append(ScheduledWork(
                            assessment.target, assessment.tier, assessment.flags,
                            rank, weight, AdmissionDecision.VENUE_QUOTA_SHED,
                        ))
                    else:
                        used_capacity += weight
                        venue_used[venue] = venue_used.get(venue, 0) + weight
                        admitted.append(ScheduledWork(
                            assessment.target, assessment.tier, assessment.flags,
                            rank, weight, AdmissionDecision.ADMITTED,
                        ))

        admitted = _ordered(admitted)
        shed = _ordered(shed)
        admitted_by_venue = tuple(
            sorted((venue, units) for venue, units in venue_used.items() if units)
        )
        digest = canonical_hash({
            "schema": "synthetic-surveillance-plan-v1",
            "as_of": cutoff,
            "burst": burst,
            "effective_capacity": effective_capacity,
            "policy": {
                "max_source_age_us": _micros(policy.max_source_age),
                "capacity": policy.capacity,
                "burst_capacity": policy.burst_capacity,
                "per_venue_capacity": policy.per_venue_capacity,
            },
            "assessments": [
                {
                    "venue": item.target.venue,
                    "instrument": item.target.instrument,
                    "tier": item.tier.value,
                    "flags": [flag.value for flag in item.flags],
                    "age_us": None if item.age is None else _micros(item.age),
                }
                for item in assessments
            ],
            "admitted": [
                [item.target.venue, item.target.instrument, item.tier.value,
                 [flag.value for flag in item.flags], item.priority, item.weight]
                for item in admitted
            ],
            "shed": [
                [item.target.venue, item.target.instrument, item.tier.value,
                 [flag.value for flag in item.flags], item.priority, item.weight,
                 item.decision.value]
                for item in shed
            ],
            "used_capacity": used_capacity,
            "admitted_by_venue": [list(row) for row in admitted_by_venue],
        })
        return SurveillancePlan(
            cutoff, burst, effective_capacity, assessments, admitted, shed,
            used_capacity, admitted_by_venue, digest,
        )
