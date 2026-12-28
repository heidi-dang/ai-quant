"""Pure data-only declarations for bounded synthetic historical experiments.

This module describes a finite roster and checks trial receipts from the
existing research trial contract. It does not interpret strategy templates,
evaluate candidates, start workers, read external data, or perform actions.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
import hmac
import json
import re

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.research_trial_control import (
    CandidateSpec,
    EvidencePartition,
    TrialPlan,
    TrialResult,
    _trial_matches,
)

_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_WIRE_BYTES = 16384
MAX_CANDIDATES = 12
_MAX_EVIDENCE_AGE = timedelta(days=30)
_MAX_TRIAL_AGE = timedelta(days=1)
_WINDOWS = (5, 10, 20)
_THRESHOLDS_BPS = (25, 50)


class TemplateFamily(Enum):
    """Names of inert, project-defined hypothesis categories."""

    MEAN_REVERSION = "mean_reversion"
    MOMENTUM = "momentum"


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("An explicit lowercase SHA-256 pin is required")


def _timestamp(value: object) -> datetime:
    if type(value) is not str:
        raise TypeError("Canonical UTC timestamp string required")
    try:
        parsed = utc_time(datetime.fromisoformat(value))
    except (TypeError, ValueError) as error:
        raise ValueError("Malformed UTC timestamp") from error
    if json.loads(canonical_json(parsed)) != value:
        raise ValueError("Timestamp must use canonical UTC microseconds")
    return parsed


@dataclass(frozen=True, slots=True)
class CandidateTemplate:
    """One allowlisted data-only strategy hypothesis descriptor."""

    family: TemplateFamily
    lookback_bars: int
    threshold_bps: int

    def __post_init__(self) -> None:
        if type(self.family) is not TemplateFamily:
            raise TypeError("Explicit allowlisted template family required")
        if type(self.lookback_bars) is not int or self.lookback_bars not in _WINDOWS:
            raise ValueError("Lookback must use a finite allowlisted value")
        if type(self.threshold_bps) is not int or self.threshold_bps not in _THRESHOLDS_BPS:
            raise ValueError("Threshold must use a finite allowlisted value")

    @property
    def candidate_id(self) -> str:
        return f"{self.family.value}-lb{self.lookback_bars}-t{self.threshold_bps}"

    def to_dict(self) -> dict[str, str | int]:
        return {
            "family": self.family.value,
            "lookback_bars": self.lookback_bars,
            "threshold_bps": self.threshold_bps,
        }


def build_candidate_roster(families: tuple[TemplateFamily, ...]) -> tuple[CandidateTemplate, ...]:
    """Expand selected families into the complete finite, sorted variant roster."""
    if (type(families) is not tuple or not families
            or any(type(family) is not TemplateFamily for family in families)
            or len(set(families)) != len(families)):
        raise ValueError("A nonempty immutable set of unique allowlisted families is required")
    roster = tuple(sorted(
        (CandidateTemplate(family, window, threshold)
         for family in families
         for window in _WINDOWS
         for threshold in _THRESHOLDS_BPS),
        key=lambda item: item.candidate_id,
    ))
    if not 0 < len(roster) <= MAX_CANDIDATES:
        raise ValueError("Candidate roster exceeds the fixed bound")
    return roster


@dataclass(frozen=True, slots=True)
class DiscoveryDeclaration:
    """Immutable historical precommitment; content identity is not provenance."""

    scope: Scope
    dataset_sha256: str
    protocol_sha256: str
    registered_at: datetime
    evidence_as_of: datetime
    candidates: tuple[CandidateTemplate, ...]

    def __post_init__(self) -> None:
        if type(self.scope) is not Scope or self.scope.environment is not Environment.HISTORICAL:
            raise ValueError("Explicit historical synthetic scope required")
        _digest(self.dataset_sha256)
        _digest(self.protocol_sha256)
        registered = utc_time(self.registered_at)
        evidence = utc_time(self.evidence_as_of)
        if evidence > registered:
            raise ValueError("Historical evidence cannot postdate pre-registration")
        if registered - evidence > _MAX_EVIDENCE_AGE:
            raise ValueError("Historical evidence is stale at declaration time")
        object.__setattr__(self, "registered_at", registered)
        object.__setattr__(self, "evidence_as_of", evidence)
        if (type(self.candidates) is not tuple or not 0 < len(self.candidates) <= MAX_CANDIDATES
                or any(type(item) is not CandidateTemplate for item in self.candidates)):
            raise ValueError("A bounded immutable candidate roster is required")
        ids = tuple(item.candidate_id for item in self.candidates)
        if ids != tuple(sorted(set(ids))):
            raise ValueError("Candidate roster must be sorted and unique")
        families = tuple(sorted({item.family for item in self.candidates},
                                key=lambda family: family.value))
        if self.candidates != build_candidate_roster(families):
            raise ValueError("Declaration must retain every variant in each selected template family")

    def to_dict(self) -> dict:
        return {
            "schema_version": 1,
            "kind": "synthetic_research_discovery_declaration",
            "scope": {
                "sleeve": self.scope.sleeve,
                "environment": self.scope.environment.value,
            },
            "dataset_sha256": self.dataset_sha256,
            "protocol_sha256": self.protocol_sha256,
            "registered_at": self.registered_at,
            "evidence_as_of": self.evidence_as_of,
            "candidates": [
                {"candidate_id": item.candidate_id, **item.to_dict()}
                for item in self.candidates
            ],
        }

    def canonical_bytes(self) -> bytes:
        return canonical_json(self.to_dict())

    @property
    def sha256(self) -> str:
        # Always hash the complete preimage; a supplied digest is never trusted.
        return canonical_hash(self.to_dict())

    @property
    def actionable(self) -> bool:
        return False

    @property
    def candidate_specs(self) -> tuple[CandidateSpec, ...]:
        """Adapt data-only rows to the existing trial roster pin contract."""
        return tuple(
            CandidateSpec(item.candidate_id, canonical_hash({
                "kind": "synthetic-discovery-candidate-v1",
                "declaration_sha256": self.sha256,
                "candidate": item.to_dict(),
            }))
            for item in self.candidates
        )


def create_declaration(*, scope: Scope, dataset_sha256: str, protocol_sha256: str,
                       registered_at: datetime, evidence_as_of: datetime,
                       families: tuple[TemplateFamily, ...]) -> DiscoveryDeclaration:
    """Create the full allowlisted roster for the declared template families."""
    return DiscoveryDeclaration(
        scope, dataset_sha256, protocol_sha256, registered_at, evidence_as_of,
        build_candidate_roster(families),
    )


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate declaration wire field")
        result[key] = value
    return result


def _reject_json_number(_value: str) -> None:
    raise ValueError("Declaration wire permits only exact integer values")


def parse_declaration(raw: bytes, *, expected_sha256: str,
                      expected_scope: Scope) -> DiscoveryDeclaration:
    """Parse strict bounded canonical JSON and verify scope and content pins."""
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_WIRE_BYTES:
        raise ValueError("Declaration wire exceeds the supported size bound")
    _digest(expected_sha256)
    if type(expected_scope) is not Scope or expected_scope.environment is not Environment.HISTORICAL:
        raise ValueError("Explicit historical scope pin required")
    try:
        text = raw.decode("utf-8")
        value = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_float=_reject_json_number,
            parse_constant=_reject_json_number,
        )
    except (UnicodeError, RecursionError, json.JSONDecodeError) as error:
        raise ValueError("Malformed declaration JSON") from error
    fields = {
        "schema_version", "kind", "scope", "dataset_sha256", "protocol_sha256",
        "registered_at", "evidence_as_of", "candidates",
    }
    if type(value) is not dict or set(value) != fields:
        raise ValueError("Missing or unexpected declaration wire fields")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("Unsupported declaration schema version")
    if value["kind"] != "synthetic_research_discovery_declaration":
        raise ValueError("Unsupported declaration kind")
    scope_wire = value["scope"]
    if (type(scope_wire) is not dict or set(scope_wire) != {"sleeve", "environment"}
            or type(scope_wire["sleeve"]) is not str
            or type(scope_wire["environment"]) is not str):
        raise ValueError("Malformed declaration scope")
    scope = Scope(scope_wire["sleeve"], Environment(scope_wire["environment"]))
    if scope != expected_scope:
        raise ValueError("Declaration scope differs from its independent scope pin")
    if type(value["candidates"]) is not list:
        raise ValueError("Candidate roster must be a JSON array")
    candidates = []
    for row in value["candidates"]:
        if (type(row) is not dict
                or set(row) != {"candidate_id", "family", "lookback_bars", "threshold_bps"}):
            raise ValueError("Missing or unexpected candidate template fields")
        if type(row["candidate_id"]) is not str:
            raise TypeError("Candidate identity must be a string")
        if type(row["lookback_bars"]) is not int or type(row["threshold_bps"]) is not int:
            raise TypeError("Candidate template parameters must be exact integers")
        candidate = CandidateTemplate(
            TemplateFamily(row["family"]), row["lookback_bars"], row["threshold_bps"]
        )
        if row["candidate_id"] != candidate.candidate_id:
            raise ValueError("Candidate identity does not match its data-only template")
        candidates.append(candidate)
    declaration = DiscoveryDeclaration(
        scope,
        value["dataset_sha256"],
        value["protocol_sha256"],
        _timestamp(value["registered_at"]),
        _timestamp(value["evidence_as_of"]),
        tuple(candidates),
    )
    if declaration.canonical_bytes() != raw:
        raise ValueError("Declaration wire is not canonical")
    if not hmac.compare_digest(declaration.sha256, expected_sha256):
        raise ValueError("Declaration digest differs from its recomputed preimage")
    return declaration


def _check_trial_plan(declaration: DiscoveryDeclaration, plan: TrialPlan, expected_sha256: str,
                      checked: datetime) -> None:
    if type(plan) is not TrialPlan:
        raise TypeError("Validated trial plan preimage required")
    _digest(expected_sha256)
    if (not hmac.compare_digest(plan.sha256, expected_sha256)
            or plan.scope != declaration.scope
            or plan.dataset.sha256 != declaration.dataset_sha256
            or plan.dataset.as_of != declaration.evidence_as_of
            or plan.protocol_sha256 != declaration.protocol_sha256
            or plan.candidates != declaration.candidate_specs
            or not declaration.registered_at <= plan.registered_at <= checked):
        raise ValueError("Trial plan does not bind the declared scope, dataset, protocol, roster and chronology")


def _index_trials(plan: TrialPlan, trials: tuple[TrialResult, ...], checked: datetime) -> dict[str, TrialResult]:
    if type(trials) is not tuple or len(trials) != len(plan.candidates):
        raise ValueError("Every declared candidate must have exactly one retained trial")
    indexed = {}
    evidence_owners = {}
    for trial in trials:
        # Reuse the established chronological trial contract: complete score
        # evidence must match exact validation membership, protocol and plan
        # clock, not merely the outer candidate/plan digest strings.
        _trial_matches(plan, trial, EvidencePartition.DEVELOPMENT)
        if trial.candidate_id in indexed:
            raise ValueError("Duplicate trial candidate identity")
        if trial.observed_at > checked:
            raise ValueError("Trial evidence is future-dated")
        if checked - trial.observed_at > _MAX_TRIAL_AGE:
            raise ValueError("Trial evidence is stale")
        pins = [trial.evidence_sha256]
        if trial.scores is not None:
            pins.extend((trial.scores.sha256, trial.scores.source_sha256))
        if set(pins).intersection((plan.sha256, plan.development_baseline_sha256, plan.holdout_baseline_sha256)):
            raise ValueError("Candidate evidence aliases its precommitment or baseline")
        for pin in pins:
            if evidence_owners.setdefault(pin, trial.candidate_id) != trial.candidate_id:
                raise ValueError("Candidate trial evidence is aliased across roster members")
        indexed[trial.candidate_id] = trial
    return indexed


@dataclass(frozen=True, slots=True)
class TrialCompleteness:
    """Non-actionable receipt that every declared candidate has an outcome.

    Completeness means the exact supplied synthetic evidence is internally
    reconciled, not that an independent source authenticated a real experiment.
    """

    declaration: DiscoveryDeclaration
    trial_plan: TrialPlan
    scope: Scope
    declaration_sha256: str
    plan_sha256: str
    candidate_ids: tuple[str, ...]
    trial_sha256s: tuple[str, ...]
    trial_results: tuple[TrialResult, ...]
    checked_at: datetime

    def __post_init__(self) -> None:
        if type(self.declaration) is not DiscoveryDeclaration:
            raise TypeError("Validated declaration preimage required")
        if type(self.scope) is not Scope or self.scope != self.declaration.scope:
            raise ValueError("Completeness scope differs from its declaration")
        _digest(self.declaration_sha256)
        object.__setattr__(self, "checked_at", utc_time(self.checked_at))
        if not hmac.compare_digest(self.declaration.sha256, self.declaration_sha256):
            raise ValueError("Completeness declaration digest does not match its preimage")
        if (self.checked_at < self.declaration.registered_at
                or self.checked_at - self.declaration.evidence_as_of > _MAX_EVIDENCE_AGE):
            raise ValueError("Completeness declaration evidence is future-dated or stale")
        _check_trial_plan(self.declaration, self.trial_plan, self.plan_sha256, self.checked_at)
        indexed = _index_trials(self.trial_plan, self.trial_results, self.checked_at)
        expected_ids = tuple(item.candidate_id for item in self.trial_plan.candidates)
        if (type(self.candidate_ids) is not tuple or type(self.trial_sha256s) is not tuple
                or self.candidate_ids != expected_ids
                or tuple(trial.candidate_id for trial in self.trial_results) != expected_ids
                or self.trial_sha256s != tuple(indexed[item].sha256 for item in expected_ids)):
            raise ValueError("Trial receipt digests do not match complete declaration preimage")

    @property
    def complete(self) -> bool:
        return True

    @property
    def actionable(self) -> bool:
        return False

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-discovery-trial-completeness-v1",
            "scope": {
                "sleeve": self.scope.sleeve,
                "environment": self.scope.environment.value,
            },
            "declaration_sha256": self.declaration_sha256,
            "plan_sha256": self.plan_sha256,
            "candidate_ids": list(self.candidate_ids),
            "trial_sha256s": list(self.trial_sha256s),
            "checked_at": self.checked_at,
            "disposition": "research_only",
        })


def check_trial_completeness(
    declaration: DiscoveryDeclaration,
    trials: tuple[TrialResult, ...],
    *,
    trial_plan: TrialPlan,
    expected_declaration_sha256: str,
    expected_plan_sha256: str,
    expected_scope: Scope,
    checked_at: datetime,
) -> TrialCompleteness:
    """Verify all candidate outcomes against actual declaration and plan preimages.

    Failed and no-trade outcomes count as retained trials only with distinct
    receipt identities. Equal numerical scores may be legitimate, but a
    candidate must not reuse another candidate's or baseline's score evidence.
    This is a pure check; it does not create or execute missing trials.
    """
    if type(declaration) is not DiscoveryDeclaration:
        raise TypeError("Validated discovery declaration required")
    _digest(expected_declaration_sha256)
    if type(expected_scope) is not Scope or expected_scope != declaration.scope:
        raise ValueError("Declaration scope differs from the independent expected scope")
    actual_declaration_sha256 = declaration.sha256
    if not hmac.compare_digest(actual_declaration_sha256, expected_declaration_sha256):
        raise ValueError("Declaration digest differs from its recomputed preimage")
    checked = utc_time(checked_at)
    if checked < declaration.registered_at or checked - declaration.evidence_as_of > _MAX_EVIDENCE_AGE:
        raise ValueError("Declaration evidence is future-dated or stale at completeness check")
    _check_trial_plan(declaration, trial_plan, expected_plan_sha256, checked)
    indexed = _index_trials(trial_plan, trials, checked)
    candidate_ids = tuple(item.candidate_id for item in trial_plan.candidates)
    return TrialCompleteness(
        declaration,
        trial_plan,
        expected_scope,
        actual_declaration_sha256,
        expected_plan_sha256,
        candidate_ids,
        tuple(indexed[candidate_id].sha256 for candidate_id in candidate_ids),
        tuple(indexed[candidate_id] for candidate_id in candidate_ids),
        checked,
    )
