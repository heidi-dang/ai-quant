"""Synthetic offline weighted sliding-window budget; no external operations.

All timestamps are explicit integer milliseconds from one monotonic fixture
clock. A single in-memory instance serializes accounting across pre-registered
synthetic venue, venue/account and venue/IP scopes. It does not authorize or
perform requests, persist state, coordinate processes, infer real venue rules,
or bypass throttling. Production policy and caller authentication are separate.
"""
from collections import deque
from dataclasses import dataclass
from enum import Enum
import re
from threading import Lock

_LABEL = re.compile(r"fixture-[a-z0-9][a-z0-9-]{0,47}")
_MAX_SCOPES = 64
_MAX_CAPACITY = 10_000
_MAX_WINDOW_MS = 3_600_000
_MAX_COOLDOWN_MS = 3_600_000
_MAX_TICK = 2**63 - 1 - _MAX_COOLDOWN_MS


def _integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Explicit bounded integer required")


@dataclass(frozen=True, slots=True)
class FixtureScope:
    venue: str
    account: str
    ip: str

    def __post_init__(self):
        for label in (self.venue, self.account, self.ip):
            if type(label) is not str or _LABEL.fullmatch(label) is None:
                raise ValueError("Only bounded synthetic fixture labels are accepted")

    def keys(self):
        return (("venue", self.venue), ("account", self.venue, self.account),
                ("ip", self.venue, self.ip))


@dataclass(frozen=True, slots=True)
class BudgetLimit:
    capacity: int
    reserved: int

    def __post_init__(self):
        _integer(self.capacity, 2, _MAX_CAPACITY)
        _integer(self.reserved, 1, self.capacity - 1)


@dataclass(frozen=True, slots=True)
class BudgetPolicy:
    scopes: tuple[FixtureScope, ...]
    window_ms: int
    max_cooldown_ms: int
    venue: BudgetLimit
    account: BudgetLimit
    ip: BudgetLimit

    def __post_init__(self):
        if (type(self.scopes) is not tuple or not 1 <= len(self.scopes) <= _MAX_SCOPES
                or any(type(scope) is not FixtureScope for scope in self.scopes)
                or len(set(self.scopes)) != len(self.scopes)):
            raise ValueError("Unique bounded fixture scope registry required")
        _integer(self.window_ms, 1, _MAX_WINDOW_MS)
        _integer(self.max_cooldown_ms, 1, _MAX_COOLDOWN_MS)
        if any(type(limit) is not BudgetLimit for limit in (self.venue, self.account, self.ip)):
            raise ValueError("Explicit venue/account/IP limits required")


class BudgetPurpose(Enum):
    PUBLIC_RESEARCH = "public_research"
    HEALTH = "health"
    RECONCILIATION = "reconciliation"


class BudgetReason(Enum):
    GRANTED = "granted"
    RESERVED = "reserved"
    CAPACITY = "capacity"
    COOLDOWN = "cooldown"
    QUARANTINED = "quarantined"
    CLOCK_REGRESSION = "clock_regression"
    UNKNOWN_SCOPE = "unknown_scope"
    WEIGHT_EXCEEDS_LIMIT = "weight_exceeds_limit"


@dataclass(frozen=True, slots=True)
class BudgetDecision:
    reason: BudgetReason
    retry_at_ms: int | None = None  # Earliest retry absent intervening activity.

    @property
    def allowed(self):
        return self.reason is BudgetReason.GRANTED


class _Bucket:
    __slots__ = ("limit", "events", "used")

    def __init__(self, limit):
        self.limit = limit
        self.events = deque()
        self.used = 0

    def expire(self, now, window):
        while self.events and self.events[0][0] + window <= now:
            _, weight = self.events.popleft()
            self.used -= weight

    def retry_at(self, threshold, weight, window):
        needed = self.used + weight - threshold
        released = 0
        for tick, cost in self.events:
            released += cost
            if released >= needed:
                return tick + window
        raise RuntimeError("Budget accounting invariant violated")

    def consume(self, now, weight):
        self.events.append((now, weight))
        self.used += weight


class ResearchRateBudget:
    """Single in-process fixture authority. Budget charge is atomic, not refunded.

    A public request cannot consume any of the reserved capacity. Health and
    reconciliation may consume the reserve (and unused ordinary capacity), but
    never exceed total limits. Any venue throttle applies conservatively to
    all its accounts/IPs, including priority traffic. Malformed/out-of-bound
    feedback quarantines that fixture venue until the experiment is replaced;
    guessing an earlier retry would not be fail-closed.
    """

    def __init__(self, policy: BudgetPolicy):
        if type(policy) is not BudgetPolicy:
            raise ValueError("Explicit immutable fixture policy required")
        self._policy = policy
        self._scopes = frozenset(policy.scopes)
        self._buckets = {}
        for scope in self._scopes:
            for key, limit in zip(scope.keys(), (policy.venue, policy.account, policy.ip)):
                self._buckets.setdefault(key, _Bucket(limit))
        self._cooldowns = {}
        self._quarantined = set()
        self._last_tick = None
        self._lock = Lock()

    def _check_scope_clock(self, scope, now):
        if type(scope) is not FixtureScope or scope not in self._scopes:
            return BudgetDecision(BudgetReason.UNKNOWN_SCOPE)
        if self._last_tick is not None and now < self._last_tick:
            return BudgetDecision(BudgetReason.CLOCK_REGRESSION)
        self._last_tick = now
        return None

    def reserve(self, scope: FixtureScope, purpose: BudgetPurpose,
                weight: int, now_ms: int) -> BudgetDecision:
        _integer(now_ms, 0, _MAX_TICK)
        _integer(weight, 1, _MAX_CAPACITY)
        if type(purpose) is not BudgetPurpose:
            raise ValueError("Explicit fixture request purpose required")
        with self._lock:
            denial = self._check_scope_clock(scope, now_ms)
            if denial is not None:
                return denial
            if scope.venue in self._quarantined:
                return BudgetDecision(BudgetReason.QUARANTINED)
            cooldown = self._cooldowns.get(scope.venue, 0)
            if now_ms < cooldown:
                return BudgetDecision(BudgetReason.COOLDOWN, cooldown)
            buckets = [self._buckets[key] for key in scope.keys()]
            public = purpose is BudgetPurpose.PUBLIC_RESEARCH
            thresholds = [bucket.limit.capacity - (bucket.limit.reserved if public else 0)
                          for bucket in buckets]
            if any(weight > threshold for threshold in thresholds):
                return BudgetDecision(BudgetReason.WEIGHT_EXCEEDS_LIMIT)
            retry = []
            full = False
            for bucket, threshold in zip(buckets, thresholds):
                bucket.expire(now_ms, self._policy.window_ms)
                if bucket.used + weight > threshold:
                    retry.append(bucket.retry_at(threshold, weight, self._policy.window_ms))
                    full |= bucket.used + weight > bucket.limit.capacity
            if retry:
                return BudgetDecision(BudgetReason.CAPACITY if full else BudgetReason.RESERVED,
                                      max(retry))
            for bucket in buckets:
                bucket.consume(now_ms, weight)
            return BudgetDecision(BudgetReason.GRANTED)

    def record_throttle(self, scope: FixtureScope, now_ms: int,
                        retry_after_ms: int | None) -> BudgetDecision:
        """Apply synthetic 429 feedback; never use an unvalidated retry delay."""
        _integer(now_ms, 0, _MAX_TICK)
        with self._lock:
            denial = self._check_scope_clock(scope, now_ms)
            if denial is not None:
                # A stale throttle is still adverse evidence: refuse it and
                # quarantine its already-known venue rather than ignore it.
                if denial.reason is BudgetReason.CLOCK_REGRESSION:
                    self._quarantined.add(scope.venue)
                return denial
            if (type(retry_after_ms) is not int
                    or not 1 <= retry_after_ms <= self._policy.max_cooldown_ms):
                self._quarantined.add(scope.venue)
            if scope.venue in self._quarantined:
                return BudgetDecision(BudgetReason.QUARANTINED)
            until = max(self._cooldowns.get(scope.venue, 0), now_ms + retry_after_ms)
            self._cooldowns[scope.venue] = until
            return BudgetDecision(BudgetReason.COOLDOWN, until)
