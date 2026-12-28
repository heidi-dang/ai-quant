"""Bounded offline fixture steps over the durable synthetic research journal.

Only three existing typed synthetic computations are available. No commands,
processes, worker service, network, external data, execution or financial
mutation are supported. The SQLite store atomically persists one logical
artifact digest receipt, not artifact bytes. Returned immutable artifact
bytes are caller-owned; after close/reopen they can be rederived from the
same pinned fixture and verified against the historical publication receipt.
Fixture evaluation timestamps are frozen historical inputs, not live clocks.
Actor identity, source authenticity, execution scheduling and actual long
outage qualification remain external to this reference.
"""

from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from hashlib import sha256
import re

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.domain import utc_time
from ai_quant.market_data import TradeReplay
from ai_quant.paper_bars import aggregate_bars
from ai_quant.research_baseline import BaselinePlan, evaluate_baselines
from ai_quant.research_job_store import ResearchJobStore, ResearchMutation
from ai_quant.research_jobs import (
    JobEvent, JobEventKind, JobKind, JobSnapshot, JobStatus, ResearchRequest,
)
from ai_quant.research_metrics import MetricPlan, OutcomeDataset, evaluate_training_prior
from ai_quant.research_validation import ExperimentPlan, SplitReceipt, SyntheticDataset, qualify_experiment

_MAX_TRADES = 1024
_MAX_BARS = 256
_MAX_OBSERVATIONS = 256
_MAX_ARTIFACT_BYTES = 131072
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _digest(value: str) -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Explicit fixture SHA-256 digest required")
    return value


def _dataset(dataset: SyntheticDataset) -> None:
    if type(dataset) is not SyntheticDataset or not 0 < len(dataset.observations) <= _MAX_OBSERVATIONS:
        raise ValueError("Bounded immutable synthetic dataset required")


@dataclass(frozen=True, slots=True)
class BaselineFixture:
    replay: TradeReplay
    plan: BaselinePlan

    def __post_init__(self) -> None:
        if (type(self.replay) is not TradeReplay or type(self.plan) is not BaselinePlan
                or type(self.replay.trades) is not tuple
                or not 0 < len(self.replay.trades) <= _MAX_TRADES):
            raise ValueError("Bounded immutable baseline replay and plan required")
        if (self.plan.end - self.plan.start) // self.plan.interval > _MAX_BARS:
            raise ValueError("Baseline worker interval count exceeds fixture bound")
        utc_time(self.replay.as_of)
        _digest(self.replay.provenance_sha256)

    @property
    def kind(self) -> JobKind:
        return JobKind.BASELINE

    @property
    def evidence_at(self) -> datetime:
        return utc_time(self.replay.as_of)

    @property
    def dataset_digest(self) -> str:
        return self.replay.provenance_sha256

    @property
    def protocol_digest(self) -> str:
        return canonical_hash({"kind": "baseline_worker_fixture_v1", "plan_sha256": self.plan.sha256})


@dataclass(frozen=True, slots=True)
class ValidationFixture:
    dataset: SyntheticDataset
    plan: ExperimentPlan
    evaluated_at: datetime

    def __post_init__(self) -> None:
        _dataset(self.dataset)
        if type(self.plan) is not ExperimentPlan:
            raise TypeError("Explicit immutable experiment plan required")
        object.__setattr__(self, "evaluated_at", utc_time(self.evaluated_at))

    @property
    def kind(self) -> JobKind:
        return JobKind.VALIDATION

    @property
    def evidence_at(self) -> datetime:
        return max(self.dataset.as_of, self.evaluated_at)

    @property
    def dataset_digest(self) -> str:
        return self.dataset.sha256

    @property
    def protocol_digest(self) -> str:
        return canonical_hash({"kind": "validation_worker_fixture_v1",
                               "plan_sha256": self.plan.sha256,
                               "evaluated_at": self.evaluated_at})


@dataclass(frozen=True, slots=True)
class MetricsFixture:
    dataset: SyntheticDataset
    experiment: ExperimentPlan
    split: SplitReceipt
    outcomes: OutcomeDataset
    plan: MetricPlan
    evaluated_at: datetime

    def __post_init__(self) -> None:
        _dataset(self.dataset)
        if (type(self.experiment) is not ExperimentPlan or type(self.split) is not SplitReceipt
                or type(self.outcomes) is not OutcomeDataset or type(self.plan) is not MetricPlan
                or not 0 < len(self.outcomes.records) <= _MAX_OBSERVATIONS):
            raise ValueError("Bounded immutable synthetic calibration evidence required")
        object.__setattr__(self, "evaluated_at", utc_time(self.evaluated_at))
        _digest(self.split.provenance_sha256)

    @property
    def kind(self) -> JobKind:
        return JobKind.METRICS

    @property
    def evidence_at(self) -> datetime:
        return max(self.dataset.as_of, self.evaluated_at)

    @property
    def dataset_digest(self) -> str:
        return canonical_hash({"kind": "metrics_worker_dataset_v1",
                               "dataset_sha256": self.dataset.sha256,
                               "outcomes_sha256": self.outcomes.sha256})

    @property
    def protocol_digest(self) -> str:
        return canonical_hash({"kind": "metrics_worker_fixture_v1",
                               "experiment_sha256": self.experiment.sha256,
                               "split_sha256": self.split.provenance_sha256,
                               "plan_sha256": self.plan.sha256,
                               "evaluated_at": self.evaluated_at})


WorkerFixture = BaselineFixture | ValidationFixture | MetricsFixture


@dataclass(frozen=True, slots=True)
class FixtureArtifact:
    request_digest: str
    data: bytes
    artifact_digest: str

    def __post_init__(self) -> None:
        _digest(self.request_digest)
        _digest(self.artifact_digest)
        if type(self.data) is not bytes or not 0 < len(self.data) <= _MAX_ARTIFACT_BYTES:
            raise ValueError("Bounded immutable artifact bytes required")
        if sha256(self.data).hexdigest() != self.artifact_digest:
            raise ValueError("Artifact content digest mismatch")


@dataclass(frozen=True, slots=True)
class FixtureCompletion:
    created: bool
    state: JobSnapshot
    artifact: FixtureArtifact


def _match(request: ResearchRequest, fixture: WorkerFixture) -> None:
    if type(request) is not ResearchRequest or type(fixture) not in (
            BaselineFixture, ValidationFixture, MetricsFixture):
        raise TypeError("Explicit research request and allowed typed fixture required")
    if (request.kind is not fixture.kind or request.dataset_digest != fixture.dataset_digest
            or request.protocol_digest != fixture.protocol_digest
            or fixture.evidence_at > request.created_at):
        raise ValueError("Worker fixture does not match immutable request or evidence cutoff")


def _result_body(value):
    """Convert known algorithm result values to exact canonical JSON leaves."""
    if type(value) is Decimal:
        if not value.is_finite():
            raise ValueError("Nonfinite fixture result")
        return format(value, "f")
    if isinstance(value, Enum):
        return value.value
    if type(value) is tuple:
        return [_result_body(item) for item in value]
    if is_dataclass(value):
        result = {}
        for field in fields(value):
            item = getattr(value, field.name)
            # Experiment seeds are unsigned 64-bit; canonical JSON supports
            # signed 64-bit integers. Preserve the full seed as a string.
            result[field.name] = str(item) if field.name == "seed" else _result_body(item)
        return result
    if value is None or type(value) in (str, bool, int, datetime):
        return value
    raise TypeError("Unsupported typed fixture result")


def build_artifact(request: ResearchRequest, fixture: WorkerFixture) -> FixtureArtifact:
    """Execute exactly one bounded synthetic calculation and encode its result."""
    _match(request, fixture)
    if type(fixture) is BaselineFixture:
        plan = fixture.plan
        series = aggregate_bars(fixture.replay, start=plan.start, end=plan.end,
                                interval=plan.interval)
        result = evaluate_baselines(series, fixture.replay, plan)
    elif type(fixture) is ValidationFixture:
        result = qualify_experiment(fixture.dataset, fixture.plan,
                                    expected_plan_sha256=fixture.plan.sha256,
                                    evaluated_at=fixture.evaluated_at)
    else:
        result = evaluate_training_prior(
            fixture.dataset, fixture.experiment, fixture.split, fixture.outcomes, fixture.plan,
            expected_plan_sha256=fixture.plan.sha256, evaluated_at=fixture.evaluated_at,
        )
    data = canonical_json({
        "schema_version": 1, "kind": "synthetic_research_worker_artifact",
        "job_id": request.job_id, "request_digest": request.request_digest,
        "operation": request.kind.value, "dataset_digest": request.dataset_digest,
        "protocol_digest": request.protocol_digest, "result": _result_body(result),
    })
    return FixtureArtifact(request.request_digest, data, sha256(data).hexdigest())


def verify_artifact(request: ResearchRequest, fixture: WorkerFixture,
                    artifact: FixtureArtifact) -> FixtureArtifact:
    """Recompute exact artifact bytes rather than trusting a supplied digest."""
    if type(artifact) is not FixtureArtifact:
        raise TypeError("Explicit immutable fixture artifact required")
    expected = build_artifact(request, fixture)
    if artifact != expected:
        raise ValueError("Artifact bytes do not reproduce from the pinned synthetic fixture")
    return expected


def _read(store: ResearchJobStore, job_id: str, now: datetime) -> JobSnapshot:
    if type(store) is not ResearchJobStore:
        raise TypeError("Explicit private research fixture store required")
    return store.read(job_id, now=now)


def _previous(state: JobSnapshot, event_id: str) -> JobEvent | None:
    return next((event for event in state.journal if event.event_id == event_id), None)


def _new_control(state: JobSnapshot, event_id: str, now: datetime, kind: JobEventKind,
                 actor: str, fence: int, artifact: str | None = None) -> JobEvent:
    return JobEvent(event_id, state.request.job_id, state.request.request_digest,
                    len(state.journal) + 1, now, kind, actor, fence, artifact)


def claim_fixture(store: ResearchJobStore, job_id: str, fixture: WorkerFixture, *,
                  worker_id: str, event_id: str, now: datetime) -> ResearchMutation:
    """Record one logical claim; an exact retry acknowledges historical evidence only."""
    now = utc_time(now)
    state = _read(store, job_id, now)
    _match(state.request, fixture)
    previous = _previous(state, event_id)
    if previous is not None:
        if previous.kind is not JobEventKind.CLAIM or type(worker_id) is not str or previous.actor_id != worker_id:
            raise ValueError("Conflicting synthetic claim identity")
        return store.append(previous, now=now)
    if state.status is not JobStatus.QUEUED:
        raise ValueError("A fresh logical claim requires a queued research job")
    event = _new_control(state, event_id, now, JobEventKind.CLAIM, worker_id, state.fence_epoch + 1)
    return store.append(event, now=now)


def recover_fixture(store: ResearchJobStore, job_id: str, *, owner_id: str,
                    event_id: str, now: datetime) -> ResearchMutation:
    """Record one expired-lease recovery or deadline timeout; never launch work."""
    now = utc_time(now)
    state = _read(store, job_id, now)
    if type(owner_id) is not str or owner_id != state.request.owner_id:
        raise ValueError("Explicit research owner required for fixture recovery")
    previous = _previous(state, event_id)
    if previous is not None:
        if previous.kind not in (JobEventKind.RECOVER_EXPIRED, JobEventKind.TIMEOUT) or previous.actor_id != owner_id:
            raise ValueError("Conflicting synthetic recovery identity")
        return store.append(previous, now=now)
    if state.status is JobStatus.LEASE_EXPIRED:
        kind = JobEventKind.RECOVER_EXPIRED
    elif state.status is JobStatus.TIMEOUT_DUE:
        kind = JobEventKind.TIMEOUT
    else:
        raise ValueError("Fixture recovery requires an expired lease or deadline")
    event = _new_control(state, event_id, now, kind, owner_id, state.fence_epoch)
    return store.append(event, now=now)


def complete_fixture(store: ResearchJobStore, job_id: str, fixture: WorkerFixture, *,
                     worker_id: str, fence_epoch: int, event_id: str, now: datetime,
                     candidate: FixtureArtifact | None = None) -> FixtureCompletion:
    """Compute and verify one artifact, then publish its logical digest atomically.

    A stale worker never publishes through a lost or expired claim. The
    SQLite append independently rechecks the current lease, sequence and
    fence after computation. If another session already published the exact
    event, the immutable bytes are rederived and checked against that receipt.
    No artifact file is persisted; failed verification leaves the journal
    untouched and the existing lease can expire or be recovered explicitly.
    """
    now = utc_time(now)
    if type(worker_id) is not str or type(fence_epoch) is not int or fence_epoch <= 0:
        raise ValueError("Explicit worker and positive fence required")
    state = _read(store, job_id, now)
    _match(state.request, fixture)
    previous = _previous(state, event_id)
    if previous is not None:
        if (previous.kind is not JobEventKind.COMPLETE or previous.actor_id != worker_id
                or previous.fence_epoch != fence_epoch or state.publication is None
                or state.publication.publication_event_id != event_id):
            raise ValueError("Conflicting fixture completion identity")
    elif (state.status is not JobStatus.RUNNING or state.fence_epoch != fence_epoch
          or state.attempts[-1].worker_id != worker_id):
        raise ValueError("Fixture completion requires the current unexpired fenced claim")

    artifact = (build_artifact(state.request, fixture) if candidate is None
                else verify_artifact(state.request, fixture, candidate))
    if previous is not None:
        if previous.artifact_digest != artifact.artifact_digest:
            raise ValueError("Recomputed artifact does not match the durable publication")
        event = previous
    else:
        event = _new_control(state, event_id, now, JobEventKind.COMPLETE, worker_id,
                             fence_epoch, artifact.artifact_digest)
    mutation = store.append(event, now=now)
    receipt = mutation.state.publication
    if (receipt is None or receipt.publication_event_id != event_id
            or receipt.artifact_digest != artifact.artifact_digest):
        raise ValueError("Durable logical publication does not match verified fixture bytes")
    return FixtureCompletion(mutation.created, mutation.state, artifact)
