"""Matched-protocol synthetic competition and complete trial-ledger receipts.

The existing chronological trial registry supplies sample membership,
after-cost paired score assessment and predeclared multiple-test correction.
This layer makes the formerly opaque comparison protocol explicit and binds
every predeclared trial slot (including failed and no-trade outcomes) to an
immutable, ordered ledger. All comparison is development-validation only.
It does not run a strategy, access real market data, consume holdout outcomes,
authenticate declared data rights, guarantee performance or promote a model.
"""

from dataclasses import dataclass, field, fields, replace
from datetime import datetime
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal
from ai_quant.research_trial_control import (
    DevelopmentSelection, EvidencePartition, HypothesisStatus, SampleScore, ScoreEvidence, TrialControlError,
    TrialAssessment, TrialPlan, TrialRegistry, TrialResult, TrialStatus, complete_development,
)
from ai_quant.research_validation import SplitWindow


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_MAX_TRIALS = 1000


class CompetitionError(ValueError):
    """The matched protocol, precommitted roster or complete ledger is invalid."""


class CandidateRole(Enum):
    CHALLENGER = "challenger"
    INCUMBENT = "incumbent"


class TrialOutcomeReason(Enum):
    FIXTURE_FAILED = "fixture_failed"
    RESOURCE_BOUND = "resource_bound"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    NO_SIGNAL = "no_signal"
    NO_FILL = "no_fill"


_FAILURE_REASONS = frozenset((TrialOutcomeReason.FIXTURE_FAILED, TrialOutcomeReason.RESOURCE_BOUND,
                              TrialOutcomeReason.INSUFFICIENT_EVIDENCE))
_NO_TRADE_REASONS = frozenset((TrialOutcomeReason.NO_SIGNAL, TrialOutcomeReason.NO_FILL))


def _schema(value: int) -> None:
    if type(value) is not int or value != 1:
        raise ValueError("Unsupported synthetic competition schema version")


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit competition identity required")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _integer(value: int, minimum: int, maximum: int) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Integer outside bounded competition protocol")


def _scope(scope: Scope) -> None:
    if type(scope) is not Scope or scope.environment is not Environment.HISTORICAL:
        raise ValueError("Explicit historical synthetic research scope required")


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _pin(actual: str, expected: str, name: str) -> None:
    _digest(expected)
    if not hmac.compare_digest(actual, expected):
        raise CompetitionError(f"Independent {name} pin mismatch")


@dataclass(frozen=True, slots=True)
class CompetitionCosts:
    """Explicit matched cash-spot AUD fixture assumptions, not actual venue fees."""

    fee_bps: int
    slippage_bps: int
    fixed_fee_aud: Decimal
    funding_bps: int
    fx_rate_aud_per_quote: Decimal

    def __post_init__(self) -> None:
        _integer(self.fee_bps, 0, 10000)
        _integer(self.slippage_bps, 0, 9999)
        validate_decimal(self.fixed_fee_aud)
        _integer(self.funding_bps, 0, 0)
        validate_decimal(self.fx_rate_aud_per_quote, positive=True)
        if self.fx_rate_aud_per_quote != 1:
            raise ValueError("Only explicit AUD quote at unit FX and no funding is supported")

    def to_dict(self) -> dict[str, object]:
        return {item.name: getattr(self, item.name) for item in fields(self)}


@dataclass(frozen=True, slots=True)
class TrialSlot:
    """One predeclared attempt, including its immutable strategy, seed and role."""

    ordinal: int
    candidate_id: str
    strategy_sha256: str
    seed: int
    role: CandidateRole

    def __post_init__(self) -> None:
        _integer(self.ordinal, 1, _MAX_TRIALS)
        _identity(self.candidate_id)
        _digest(self.strategy_sha256)
        _integer(self.seed, 0, 2**64 - 1)
        if type(self.role) is not CandidateRole:
            raise TypeError("Explicit competition candidate role required")

    def to_dict(self) -> dict[str, object]:
        return {"ordinal": self.ordinal, "candidate_id": self.candidate_id,
                "strategy_sha256": self.strategy_sha256, "seed": str(self.seed),
                "role": self.role.value}


def roster_sha256(roster: tuple[TrialSlot, ...]) -> str:
    """Hash the entire bounded ordinal roster; no trial identity is optional."""
    if (type(roster) is not tuple or not 0 < len(roster) <= _MAX_TRIALS
            or any(type(slot) is not TrialSlot for slot in roster)):
        raise CompetitionError("Explicit bounded immutable trial roster required")
    if (tuple(slot.ordinal for slot in roster) != tuple(range(1, len(roster) + 1))
            or len({slot.candidate_id for slot in roster}) != len(roster)
            or len({(slot.strategy_sha256, slot.seed) for slot in roster}) != len(roster)):
        raise CompetitionError("Trial slots must be complete, consecutive and unique")
    if (sum(slot.role is CandidateRole.INCUMBENT for slot in roster) > 1
            or not any(slot.role is CandidateRole.CHALLENGER for slot in roster)):
        raise CompetitionError("Require challengers and at most one explicit incumbent")
    return canonical_hash({"kind": "synthetic_competition_roster_v1",
                           "slots": [slot.to_dict() for slot in roster]})


@dataclass(frozen=True, slots=True)
class CompetitionProtocol:
    """Frozen common evaluation assumptions, explicitly excluding holdout access.

    Rights, universe and execution-model digests identify caller-pinned
    synthetic evidence. Their presence is not independent source permission,
    venue qualification or proof of execution fidelity.
    """

    schema_version: int
    scope: Scope
    dataset_sha256: str
    experiment_sha256: str
    split_sha256: str
    evaluation_window: SplitWindow
    partition: EvidencePartition
    capital_aud: Decimal
    costs: CompetitionCosts
    universe_sha256: str
    rights_sha256: str
    execution_model_sha256: str
    trial_budget: int
    roster_sha256: str
    registered_at: datetime

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _scope(self.scope)
        for digest in (self.dataset_sha256, self.experiment_sha256, self.split_sha256,
                       self.universe_sha256, self.rights_sha256, self.execution_model_sha256,
                       self.roster_sha256):
            _digest(digest)
        if type(self.evaluation_window) is not SplitWindow:
            raise TypeError("Exact half-open validation date window required")
        if self.partition is not EvidencePartition.DEVELOPMENT:
            raise ValueError("Competition may compare development evidence only")
        validate_decimal(self.capital_aud, positive=True)
        if type(self.costs) is not CompetitionCosts:
            raise TypeError("Explicit synthetic competition costs required")
        _integer(self.trial_budget, 1, _MAX_TRIALS)
        object.__setattr__(self, "registered_at", utc_time(self.registered_at))

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version, "kind": "synthetic_competition_protocol",
            "scope": _scope_wire(self.scope), "dataset_sha256": self.dataset_sha256,
            "experiment_sha256": self.experiment_sha256, "split_sha256": self.split_sha256,
            "evaluation_window": {"start": self.evaluation_window.start,
                                  "end": self.evaluation_window.end},
            "partition": self.partition.value, "capital_aud": self.capital_aud,
            "costs": self.costs.to_dict(), "universe_sha256": self.universe_sha256,
            "rights_sha256": self.rights_sha256, "execution_model_sha256": self.execution_model_sha256,
            "trial_budget": self.trial_budget, "roster_sha256": self.roster_sha256,
            "registered_at": self.registered_at,
        })


@dataclass(frozen=True, slots=True)
class CompetitionPlan:
    schema_version: int
    competition_id: str
    protocol: CompetitionProtocol
    trial_plan: TrialPlan
    roster: tuple[TrialSlot, ...]

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _identity(self.competition_id)
        if type(self.protocol) is not CompetitionProtocol or type(self.trial_plan) is not TrialPlan:
            raise TypeError("Validated competition protocol and chronological trial plan required")
        actual_roster = roster_sha256(self.roster)
        protocol, plan = self.protocol, self.trial_plan
        if (actual_roster != protocol.roster_sha256 or len(self.roster) != protocol.trial_budget
                or {slot.candidate_id: slot.strategy_sha256 for slot in self.roster}
                != {candidate.candidate_id: candidate.strategy_sha256 for candidate in plan.candidates}):
            raise CompetitionError("Precommitted trial roster or attempt budget differs from trial plan")
        if (protocol.scope != plan.scope or protocol.dataset_sha256 != plan.dataset.sha256
                or protocol.experiment_sha256 != plan.experiment.sha256
                or protocol.split_sha256 != plan.split.provenance_sha256
                or protocol.evaluation_window != plan.experiment.validation
                or protocol.registered_at != plan.registered_at
                or protocol.sha256 != plan.protocol_sha256
                or not plan.dataset.stream.instrument.endswith("/AUD")):
            raise CompetitionError("Competition protocol differs from frozen trial scope, dates or data")

    @property
    def sha256(self) -> str:
        return _plan_digest(self.competition_id, self.protocol.sha256,
                            self.trial_plan.sha256, roster_sha256(self.roster))


def _plan_digest(competition_id: str, protocol_digest: str, trial_plan_digest: str,
                 roster_digest: str) -> str:
    return canonical_hash({
        "schema_version": 1, "kind": "synthetic_competition_plan",
        "competition_id": competition_id, "protocol_sha256": protocol_digest,
        "trial_plan_sha256": trial_plan_digest, "roster_sha256": roster_digest,
    })


def _score_protocol(protocol: CompetitionProtocol, scores: ScoreEvidence) -> None:
    if (scores.dataset_sha256 != protocol.dataset_sha256
            or scores.protocol_sha256 != protocol.sha256
            or scores.partition is not EvidencePartition.DEVELOPMENT
            or scores.observed_at < protocol.registered_at):
        raise CompetitionError("Score evidence differs from declared synthetic comparison protocol")


@dataclass(frozen=True, slots=True)
class CompetitionBaseline:
    schema_version: int
    protocol: CompetitionProtocol
    scores: ScoreEvidence
    recorded_at: datetime
    evidence_sha256: str

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        if type(self.protocol) is not CompetitionProtocol or type(self.scores) is not ScoreEvidence:
            raise TypeError("Typed matched baseline protocol and scores required")
        _score_protocol(self.protocol, self.scores)
        recorded = utc_time(self.recorded_at)
        if recorded < self.scores.observed_at:
            raise CompetitionError("Baseline cannot precede its observed score evidence")
        object.__setattr__(self, "recorded_at", recorded)
        _digest(self.evidence_sha256)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version, "kind": "synthetic_competition_baseline",
            "protocol_sha256": self.protocol.sha256, "scores_sha256": self.scores.sha256,
            "recorded_at": self.recorded_at, "evidence_sha256": self.evidence_sha256,
        })


def slot_score_source_sha256(slot: TrialSlot, protocol: CompetitionProtocol,
                             result_evidence_sha256: str) -> str:
    """Bind caller-pinned fixture outcome identity to the exact protocol and slot.

    This is a content binding, not authentication of the underlying observation.
    Independent evidence identities must be retained; rehashing a claim does not
    prove the source existed.
    """
    if type(slot) is not TrialSlot or type(protocol) is not CompetitionProtocol:
        raise TypeError("Exact slot and protocol required for score binding")
    _digest(result_evidence_sha256)
    return canonical_hash({"kind": "synthetic-competition-slot-score-v1",
                           "slot": slot.to_dict(), "protocol_sha256": protocol.sha256,
                           "result_evidence_sha256": result_evidence_sha256})


@dataclass(frozen=True, slots=True)
class CompetitionTrial:
    """An append-sequenced result with its exact matched protocol and disposition."""

    schema_version: int
    sequence: int
    slot: TrialSlot
    protocol: CompetitionProtocol
    result: TrialResult
    outcome_reason: TrialOutcomeReason | None
    recorded_at: datetime
    evidence_sha256: str

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _integer(self.sequence, 1, _MAX_TRIALS)
        if (type(self.slot) is not TrialSlot or type(self.protocol) is not CompetitionProtocol
                or type(self.result) is not TrialResult):
            raise TypeError("Typed trial slot, protocol and result required")
        if (self.result.candidate_id != self.slot.candidate_id
                or self.result.strategy_sha256 != self.slot.strategy_sha256
                or self.result.partition is not EvidencePartition.DEVELOPMENT
                or self.result.observed_at < self.protocol.registered_at):
            raise CompetitionError("Trial result differs from its declared slot or partition")
        if self.result.scores is not None:
            _score_protocol(self.protocol, self.result.scores)
            if self.result.scores.source_sha256 != slot_score_source_sha256(
                    self.slot, self.protocol, self.result.evidence_sha256):
                raise CompetitionError("Score source differs from exact trial slot binding")
        _check_disposition(self.result.status, self.outcome_reason)
        recorded = utc_time(self.recorded_at)
        if recorded < self.result.observed_at:
            raise CompetitionError("Trial recording cannot precede observed outcome evidence")
        object.__setattr__(self, "recorded_at", recorded)
        _digest(self.evidence_sha256)

    @property
    def sha256(self) -> str:
        return _entry_digest(self.sequence, self.slot, self.protocol.sha256, self.result.sha256,
                             self.outcome_reason, self.recorded_at, self.evidence_sha256)


def _check_disposition(status: TrialStatus, reason: TrialOutcomeReason | None) -> None:
    if (status is TrialStatus.COMPLETE and reason is not None
            or status is TrialStatus.FAILED and (
                type(reason) is not TrialOutcomeReason or reason not in _FAILURE_REASONS)
            or status is TrialStatus.NO_TRADE and (
                type(reason) is not TrialOutcomeReason or reason not in _NO_TRADE_REASONS)):
        raise CompetitionError("Explicit outcome reason must match complete, failed or no-trade status")


def _entry_digest(sequence: int, slot: TrialSlot, protocol_digest: str, result_digest: str,
                  reason: TrialOutcomeReason | None, recorded_at: datetime,
                  evidence_digest: str) -> str:
    return canonical_hash({
        "schema_version": 1, "kind": "synthetic_competition_trial",
        "sequence": sequence, "slot": slot.to_dict(), "protocol_sha256": protocol_digest,
        "result_sha256": result_digest, "outcome_reason": reason.value if reason is not None else None,
        "recorded_at": recorded_at, "evidence_sha256": evidence_digest,
    })


def _ledger_digest(plan_digest: str, baseline_digest: str, entries: tuple[str, ...]) -> str:
    return canonical_hash({
        "schema_version": 1, "kind": "synthetic_competition_ledger",
        "plan_sha256": plan_digest, "baseline_sha256": baseline_digest, "entry_sha256": entries,
    })


@dataclass(frozen=True, slots=True)
class CompetitionLedger:
    """Immutable partial history with a derived, validated existing trial registry.

    A caller must preserve the latest independently pinned ledger state. This
    pure contract cannot detect hidden experiments outside its predeclared
    roster or guarantee persistence, authentication or holdout isolation.
    """

    schema_version: int
    plan: CompetitionPlan
    baseline: CompetitionBaseline
    entries: tuple[CompetitionTrial, ...] = ()
    _registry: TrialRegistry = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        if type(self.plan) is not CompetitionPlan or type(self.baseline) is not CompetitionBaseline:
            raise TypeError("Validated competition plan and baseline required")
        protocol = self.plan.protocol
        if (self.baseline.protocol.sha256 != protocol.sha256
                or self.baseline.scores.sha256 != self.plan.trial_plan.development_baseline_sha256):
            raise CompetitionError("Baseline protocol or score precommitment differs from plan")
        if (type(self.entries) is not tuple or len(self.entries) > protocol.trial_budget
                or any(type(entry) is not CompetitionTrial for entry in self.entries)):
            raise CompetitionError("Bounded immutable trial ledger required")
        slots = {slot.ordinal: slot for slot in self.plan.roster}
        seen: set[int] = set()
        previous = self.baseline.recorded_at
        evidence_ids = {self.baseline.evidence_sha256, self.baseline.scores.source_sha256}
        trial_plan_digest = self.plan.trial_plan.sha256
        protocol_digest = protocol.sha256
        for sequence, entry in enumerate(self.entries, 1):
            if (entry.sequence != sequence or entry.slot.ordinal in seen
                    or slots.get(entry.slot.ordinal) != entry.slot):
                raise CompetitionError("Duplicate, missing sequence or undeclared trial slot")
            if (entry.protocol.sha256 != protocol_digest
                    or entry.result.plan_sha256 != trial_plan_digest):
                raise CompetitionError("Trial comparison protocol or precommitment differs from plan")
            scores = entry.result.scores
            if (entry.result.observed_at <= self.baseline.recorded_at
                    or scores is not None and scores.observed_at <= self.baseline.recorded_at):
                raise CompetitionError("Trial observation must follow baseline recording")
            identities = {entry.evidence_sha256, entry.result.evidence_sha256}
            if scores is not None:
                identities.add(scores.source_sha256)
            if evidence_ids.intersection(identities):
                raise CompetitionError("Trial evidence identity already retained")
            evidence_ids.update(identities)
            if entry.recorded_at < previous:
                raise CompetitionError("Trial ledger recording chronology regressed")
            seen.add(entry.slot.ordinal)
            previous = entry.recorded_at

        # Reuse the existing independently tested chronological sample and
        # score validation rather than implementing a second ranking model.
        try:
            registry = TrialRegistry(self.plan.trial_plan, self.baseline.scores,
                                     tuple(entry.result for entry in self.entries))
        except TrialControlError as error:
            raise CompetitionError("Underlying trial registry rejected competition evidence") from error
        object.__setattr__(self, "_registry", registry)

    @property
    def sha256(self) -> str:
        return _ledger_digest(self.plan.sha256, self.baseline.sha256,
                              tuple(entry.sha256 for entry in self.entries))


def append_competition_trial(
    ledger: CompetitionLedger, entry: CompetitionTrial, *, expected_plan_sha256: str,
    expected_ledger_sha256: str, expected_entry_sha256: str,
) -> CompetitionLedger:
    """Append against an independently pinned immutable prefix; exact replay no-op."""
    if type(ledger) is not CompetitionLedger or type(entry) is not CompetitionTrial:
        raise TypeError("Validated competition ledger and trial entry required")
    _pin(ledger.plan.sha256, expected_plan_sha256, "competition plan")
    _pin(ledger.sha256, expected_ledger_sha256, "current trial ledger")
    _pin(entry.sha256, expected_entry_sha256, "trial entry")
    for prior in ledger.entries:
        if prior.slot.ordinal == entry.slot.ordinal:
            if prior.sha256 != entry.sha256:
                raise CompetitionError("Conflicting duplicate immutable trial slot")
            return ledger
    return replace(ledger, entries=ledger.entries + (entry,))


@dataclass(frozen=True, slots=True)
class RetainedTrial:
    """Recoverable exact development result and original ledger-entry identity."""

    sequence: int
    slot: TrialSlot
    protocol_sha256: str
    result: TrialResult
    outcome_reason: TrialOutcomeReason | None
    entry_sha256: str
    recorded_at: datetime
    evidence_sha256: str

    def __post_init__(self) -> None:
        _integer(self.sequence, 1, _MAX_TRIALS)
        if type(self.slot) is not TrialSlot or type(self.result) is not TrialResult:
            raise TypeError("Exact retained trial slot and terminal result required")
        for digest in (self.protocol_sha256, self.entry_sha256, self.evidence_sha256):
            _digest(digest)
        recorded = utc_time(self.recorded_at)
        object.__setattr__(self, "recorded_at", recorded)
        if (self.result.candidate_id != self.slot.candidate_id
                or self.result.strategy_sha256 != self.slot.strategy_sha256
                or self.result.partition is not EvidencePartition.DEVELOPMENT
                or recorded < self.result.observed_at):
            raise CompetitionError("Retained result differs from its development slot")
        _check_disposition(self.result.status, self.outcome_reason)
        if self.entry_sha256 != _entry_digest(self.sequence, self.slot, self.protocol_sha256,
                                               self.result.sha256, self.outcome_reason,
                                               recorded, self.evidence_sha256):
            raise CompetitionError("Retained exact result differs from its ledger entry digest")

    @property
    def status(self) -> TrialStatus:
        return self.result.status

    @property
    def scores(self) -> tuple[SampleScore, ...] | None:
        return self.result.scores.scores if self.result.scores is not None else None

    @property
    def trial_sha256(self) -> str:
        return self.result.sha256

    @property
    def scores_sha256(self) -> str | None:
        return self.result.scores.sha256 if self.result.scores is not None else None

    @property
    def observed_at(self) -> datetime:
        return self.result.observed_at

    def to_dict(self) -> dict[str, object]:
        score = self.result.scores
        score_wire = None if score is None else {
            "dataset_sha256": score.dataset_sha256, "protocol_sha256": score.protocol_sha256,
            "partition": score.partition.value,
            "scores": [[item.sample_id, format(item.net_aud, "f")] for item in score.scores],
            "observed_at": score.observed_at, "source_sha256": score.source_sha256,
            "sha256": score.sha256,
        }
        return {
            "sequence": self.sequence, "slot": self.slot.to_dict(),
            "protocol_sha256": self.protocol_sha256, "status": self.status.value,
            "outcome_reason": self.outcome_reason.value if self.outcome_reason is not None else None,
            "trial_sha256": self.trial_sha256, "entry_sha256": self.entry_sha256,
            "trial_plan_sha256": self.result.plan_sha256, "partition": self.result.partition.value,
            "result_evidence_sha256": self.result.evidence_sha256,
            "scores": score_wire, "observed_at": self.observed_at,
            "recorded_at": self.recorded_at, "entry_evidence_sha256": self.evidence_sha256,
        }


def _retain(entry: CompetitionTrial) -> RetainedTrial:
    return RetainedTrial(entry.sequence, entry.slot, entry.protocol.sha256, entry.result,
                         entry.outcome_reason, entry.sha256, entry.recorded_at, entry.evidence_sha256)


def _ratio(value: Fraction | None) -> list[str] | None:
    return None if value is None else [str(value.numerator), str(value.denominator)]


def _selection_wire(selection: DevelopmentSelection) -> dict[str, object]:
    return {
        "status": selection.status.value, "winner_id": selection.winner_id,
        "checked_at": selection.checked_at, "evidence_sha256": selection.evidence_sha256,
        "assessments": [{
            "candidate_id": row.candidate_id, "status": row.status.value,
            "mean_advantage_aud": _ratio(row.mean_advantage_aud), "mean_net_aud": _ratio(row.mean_net_aud),
            "wins": row.wins, "nonzero_pairs": row.nonzero_pairs, "raw_p": _ratio(row.raw_p),
            "adjusted_p": _ratio(row.adjusted_p), "eligible": row.eligible,
        } for row in selection.assessments],
    }


def _verify_selection_content(
    selection: DevelopmentSelection, checked_at: datetime, trial_plan_digest: str,
    baseline_score_digest: str, retained: tuple[RetainedTrial, ...],
) -> None:
    """Reconstruct the existing selection's content digest without accessing holdout.

    This is evidence-integrity checking, not a second probability estimator or
    an independent qualification of claimed outcomes and source authority.
    """
    if (type(selection) is not DevelopmentSelection or selection.checked_at != checked_at
            or type(selection.status) is not HypothesisStatus
            or type(selection.assessments) is not tuple
            or any(type(row) is not TrialAssessment for row in selection.assessments)):
        raise CompetitionError("Malformed development selection receipt")
    _digest(selection.evidence_sha256)
    indexed = {row.slot.candidate_id: row for row in retained}
    names = tuple(sorted(indexed))
    if tuple(row.candidate_id for row in selection.assessments) != names:
        raise CompetitionError("Selection receipt differs from complete retained outcomes")
    for row in selection.assessments:
        if (row.status is not indexed[row.candidate_id].status or type(row.eligible) is not bool
                or type(row.wins) is not int or type(row.nonzero_pairs) is not int
                or not 0 <= row.wins <= row.nonzero_pairs <= 256
                or type(row.raw_p) is not Fraction or type(row.adjusted_p) is not Fraction
                or not 0 <= row.raw_p <= row.adjusted_p <= 1):
            raise CompetitionError("Malformed or mismatched exact trial assessment")
        if row.status is TrialStatus.COMPLETE:
            if type(row.mean_advantage_aud) is not Fraction or type(row.mean_net_aud) is not Fraction:
                raise CompetitionError("Complete trial assessment must retain exact means")
        elif (row.mean_advantage_aud is not None or row.mean_net_aud is not None
              or row.eligible or row.wins or row.nonzero_pairs or row.raw_p != 1 or row.adjusted_p != 1):
            raise CompetitionError("Failed or no-trade assessment cannot invent a score")
    eligible = [row for row in selection.assessments if row.eligible]
    winner = (min(eligible, key=lambda row: (-row.mean_advantage_aud, row.adjusted_p,
                                           row.candidate_id)).candidate_id if eligible else None)
    status = HypothesisStatus.RESEARCH_HYPOTHESIS if winner is not None else HypothesisStatus.ABSTAIN
    if selection.status is not status or selection.winner_id != winner:
        raise CompetitionError("Selection status contradicts the retained hypothesis assessment")

    # Match the existing public DevelopmentSelection content contract; no
    # additional model fitting, ranking criteria or statistical claims.
    expected = canonical_hash({
        "kind": "synthetic-development-selection-v1", "plan_sha256": trial_plan_digest,
        "baseline_sha256": baseline_score_digest,
        "trial_hashes": [indexed[name].trial_sha256 for name in names],
        "assessments": [[row.candidate_id, row.status.value, _ratio(row.mean_advantage_aud),
                         _ratio(row.mean_net_aud), row.wins, row.nonzero_pairs, _ratio(row.raw_p),
                         _ratio(row.adjusted_p), row.eligible] for row in selection.assessments],
        "winner_id": winner, "checked_at": checked_at, "status": status.value,
    })
    if not hmac.compare_digest(selection.evidence_sha256, expected):
        raise CompetitionError("Selection evidence digest differs from retained comparison content")


@dataclass(frozen=True, slots=True)
class CompetitionReceipt:
    """Complete comparison evidence only; selection is a research hypothesis."""

    schema_version: int
    scope: Scope
    competition_id: str
    plan_sha256: str
    trial_plan_sha256: str
    protocol_sha256: str
    roster_sha256: str
    ledger_sha256: str
    baseline_sha256: str
    baseline: CompetitionBaseline
    trial_plan: TrialPlan
    checked_at: datetime
    retained_trials: tuple[RetainedTrial, ...]
    selection: DevelopmentSelection

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _scope(self.scope)
        _identity(self.competition_id)
        for digest in (self.plan_sha256, self.trial_plan_sha256, self.protocol_sha256,
                       self.roster_sha256, self.ledger_sha256, self.baseline_sha256):
            _digest(digest)
        checked = utc_time(self.checked_at)
        object.__setattr__(self, "checked_at", checked)
        if (type(self.retained_trials) is not tuple or not 0 < len(self.retained_trials) <= _MAX_TRIALS
                or any(type(row) is not RetainedTrial for row in self.retained_trials)):
            raise CompetitionError("Complete immutable retained trial receipt required")
        if type(self.baseline) is not CompetitionBaseline:
            raise TypeError("Exact matched development baseline receipt required")
        if type(self.trial_plan) is not TrialPlan:
            raise TypeError("Exact typed trial plan required for receipt replay")
        protocol = self.baseline.protocol
        if (self.trial_plan.sha256 != self.trial_plan_sha256
                or self.baseline.sha256 != self.baseline_sha256 or protocol.sha256 != self.protocol_sha256
                or protocol.scope != self.scope or protocol.roster_sha256 != self.roster_sha256
                or self.baseline.recorded_at > checked
                or self.plan_sha256 != _plan_digest(self.competition_id, self.protocol_sha256,
                                                     self.trial_plan_sha256, self.roster_sha256)):
            raise CompetitionError("Receipt baseline or comparison context differs from its pins")
        slots = tuple(sorted((row.slot for row in self.retained_trials), key=lambda slot: slot.ordinal))
        if (len(slots) != protocol.trial_budget or roster_sha256(slots) != self.roster_sha256
                or tuple(row.sequence for row in self.retained_trials) != tuple(range(1, len(slots) + 1))
                or any(row.recorded_at > checked for row in self.retained_trials)):
            raise CompetitionError("Receipt omits or reorders retained trial evidence")
        ids = tuple(row.sample_id for row in self.baseline.scores.scores)
        previous = self.baseline.recorded_at
        for retained in self.retained_trials:
            if (retained.protocol_sha256 != self.protocol_sha256
                    or retained.result.plan_sha256 != self.trial_plan_sha256
                    or retained.observed_at < protocol.registered_at
                    or retained.recorded_at < previous):
                raise CompetitionError("Retained trial comparison context or chronology differs")
            if retained.result.scores is not None:
                _score_protocol(protocol, retained.result.scores)
                if tuple(score.sample_id for score in retained.result.scores.scores) != ids:
                    raise CompetitionError("Retained trial sample membership differs from baseline")
            previous = retained.recorded_at
        if self.ledger_sha256 != _ledger_digest(self.plan_sha256, self.baseline_sha256,
                tuple(row.entry_sha256 for row in self.retained_trials)):
            raise CompetitionError("Retained exact trial evidence differs from complete ledger digest")
        _verify_selection_content(self.selection, checked, self.trial_plan_sha256,
                                  self.baseline.scores.sha256, self.retained_trials)
        # Reconstruct the same typed ledger, including chronology, evidence
        # identities and slot bindings, rather than trust self-rehashed metrics.
        plan = CompetitionPlan(1, self.competition_id, protocol, self.trial_plan, slots)
        ledger = CompetitionLedger(1, plan, self.baseline, tuple(
            CompetitionTrial(1, row.sequence, row.slot, protocol, row.result,
                             row.outcome_reason, row.recorded_at, row.evidence_sha256)
            for row in self.retained_trials))
        _pin(ledger.sha256, self.ledger_sha256, "reconstructed complete ledger")
        try:
            replay = complete_development(ledger._registry,
                expected_plan_sha256=self.trial_plan_sha256, now=checked)
        except TrialControlError as error:
            raise CompetitionError("Retained exact trial selection replay rejected") from error
        if replay.selection != self.selection:
            raise CompetitionError("Selection differs from recomputed exact trial outcomes")

    @property
    def trial_count(self) -> int:
        return len(self.retained_trials)

    @property
    def complete_count(self) -> int:
        return sum(row.status is TrialStatus.COMPLETE for row in self.retained_trials)

    @property
    def failed_count(self) -> int:
        return sum(row.status is TrialStatus.FAILED for row in self.retained_trials)

    @property
    def no_trade_count(self) -> int:
        return sum(row.status is TrialStatus.NO_TRADE for row in self.retained_trials)

    @property
    def actionable(self) -> bool:
        return False

    @property
    def model_promoted(self) -> bool:
        return False

    @property
    def holdout_consumed(self) -> bool:
        return False

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version, "kind": "synthetic_competition_receipt",
            "scope": _scope_wire(self.scope), "competition_id": self.competition_id,
            "plan_sha256": self.plan_sha256, "trial_plan_sha256": self.trial_plan_sha256,
            "protocol_sha256": self.protocol_sha256, "roster_sha256": self.roster_sha256,
            "ledger_sha256": self.ledger_sha256, "baseline_sha256": self.baseline_sha256,
            "checked_at": self.checked_at,
            "trial_count": self.trial_count, "complete_count": self.complete_count,
            "failed_count": self.failed_count, "no_trade_count": self.no_trade_count,
            "retained_trials": [row.to_dict() for row in self.retained_trials],
            "selection": _selection_wire(self.selection), "disposition": "research_only",
        })


def complete_competition(
    ledger: CompetitionLedger, *, expected_plan_sha256: str, expected_ledger_sha256: str,
    expected_protocol_sha256: str, expected_roster_sha256: str, now: datetime,
) -> CompetitionReceipt:
    """Compare only after every precommitted slot has a retained terminal record."""
    if type(ledger) is not CompetitionLedger:
        raise TypeError("Validated complete competition ledger required")
    checked = utc_time(now)
    plan, protocol = ledger.plan, ledger.plan.protocol
    _pin(plan.sha256, expected_plan_sha256, "competition plan")
    _pin(ledger.sha256, expected_ledger_sha256, "complete trial ledger")
    _pin(protocol.sha256, expected_protocol_sha256, "comparison protocol")
    _pin(protocol.roster_sha256, expected_roster_sha256, "trial roster")
    if len(ledger.entries) != protocol.trial_budget:
        raise CompetitionError("Every declared trial slot must retain a terminal outcome")
    if (ledger.baseline.recorded_at > checked
            or any(entry.recorded_at > checked for entry in ledger.entries)):
        raise CompetitionError("Complete comparison evidence is not yet available")
    try:
        registry = complete_development(ledger._registry,
            expected_plan_sha256=plan.trial_plan.sha256, now=checked)
    except TrialControlError as error:
        raise CompetitionError("Underlying independent trial selection rejected completion") from error
    if registry.selection is None:  # defended by complete_development
        raise CompetitionError("No complete development selection receipt")
    return CompetitionReceipt(
        1, protocol.scope, plan.competition_id, plan.sha256, plan.trial_plan.sha256,
        protocol.sha256, protocol.roster_sha256, ledger.sha256, ledger.baseline.sha256,
        ledger.baseline, plan.trial_plan, checked, tuple(_retain(entry) for entry in ledger.entries), registry.selection,
    )


def verify_competition_receipt(receipt: CompetitionReceipt, *, expected_receipt_sha256: str,
                               expected_ledger_sha256: str) -> bool:
    """Check independently pinned receipt content; not independent authority."""
    if type(receipt) is not CompetitionReceipt:
        raise TypeError("Validated competition receipt required")
    _digest(expected_receipt_sha256)
    _digest(expected_ledger_sha256)
    return (hmac.compare_digest(receipt.sha256, expected_receipt_sha256)
            and hmac.compare_digest(receipt.ledger_sha256, expected_ledger_sha256))
