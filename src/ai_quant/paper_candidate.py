"""Non-binding admission of a synthetic paper candidate.

This composite check neither reserves capital nor authorizes execution. The
probability is supplied by the proposal, not estimated or validated here.
Instrument metadata and snapshots are caller-supplied offline evidence; a
digest binds their values but does not verify their authenticity.
"""

from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
import re

from ai_quant.contracts import SpotInstrument, canonical_json
from hashlib import sha256
from ai_quant.domain import FinancialSnapshot, Mandate, Scope, SpotProposal, utc_time
from ai_quant.paper_lifecycle import PaperOrderIntent
from ai_quant.risk import PaperDecision, evaluate_paper


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_INSTRUMENT_MAX_AGE = timedelta(seconds=60)


class CandidateReason(Enum):
    SYMBOL_MISMATCH = "symbol_mismatch"
    VENUE_MISMATCH = "venue_mismatch"
    STALE_INSTRUMENT = "stale_instrument"
    INVALID_ENTRY = "invalid_entry"
    INVALID_STOP = "invalid_stop"


@dataclass(frozen=True, slots=True)
class CandidateAssessment:
    """Composite receipt, with separate financial and instrument decisions.

    The intent and digest are only available after all checks pass. Even an
    allowed receipt is not a reservation, certificate, or authority to act.
    """

    risk: PaperDecision
    reasons: tuple[CandidateReason, ...]
    intent: PaperOrderIntent | None
    intent_digest: str | None
    intent_wire: bytes | None

    @property
    def allowed(self) -> bool:
        return (self.risk.allowed and not self.reasons
                and self.intent is not None and self.intent_digest is not None and self.intent_wire is not None)


def _identifier(value: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Invalid order or venue identifier")


def _utc(value: datetime) -> datetime:
    # Stabilize immutable domain timestamps before checking freshness and
    # hashing rather than retaining a caller-supplied mutable tzinfo object.
    return utc_time(value).replace(tzinfo=timezone.utc, fold=0)


def _domain_wire(value: Mandate | FinancialSnapshot | SpotProposal) -> dict[str, object]:
    """Include every field of these validated domain objects in the digest."""
    wire = {}
    for field in fields(value):
        item = getattr(value, field.name)
        if type(item) is Scope:
            item = {"sleeve": item.sleeve, "environment": item.environment.value}
        wire[field.name] = item
    return wire


def _intent_body(intent: PaperOrderIntent, mandate: Mandate,
                   snapshot: FinancialSnapshot, instrument: SpotInstrument,
                   expected_venue: str, instrument_observed_at: datetime,
                   decision: PaperDecision) -> dict[str, object]:
    return {
        "contract": "paper-candidate",
        "schema_version": 1,
        "risk_policy": "paper-fixture-v1",
        "order": {"order_id": intent.order_id, "created_at": intent.created_at,
                  "proposal": _domain_wire(intent.proposal)},
        "mandate": _domain_wire(mandate),
        "snapshot": _domain_wire(snapshot),
        "instrument": instrument.to_dict(),
        "expected_venue": expected_venue,
        "instrument_observed_at": instrument_observed_at,
        # Derived financial amounts can have more than eight decimal places;
        # preserve their exact fixed-point representation without rounding.
        "risk": {"notional_aud": format(decision.notional_aud, "f"),
                 "planned_loss_aud": format(decision.planned_loss_aud, "f"),
                 "cash_commitment_aud": format(decision.cash_commitment_aud, "f")},
    }


def evaluate_candidate(mandate: Mandate, snapshot: FinancialSnapshot,
                       proposal: SpotProposal, instrument: SpotInstrument, *,
                       expected_venue: str, instrument_observed_at: datetime,
                       order_id: str, now: datetime) -> CandidateAssessment:
    """Evaluate one offline candidate against exact instrument and risk bounds.

    The selected venue is explicit because SpotProposal does not carry a venue.
    Both entry and stop must be valid at the proposed quantity. The sixty-second
    instrument freshness window is a fixture policy, not external qualification.
    No existing reservation, approval, or real order is created.
    """
    if (type(mandate) is not Mandate or type(snapshot) is not FinancialSnapshot
            or type(proposal) is not SpotProposal or type(instrument) is not SpotInstrument):
        raise TypeError("Validated candidate domain objects are required")
    _identifier(order_id)
    _identifier(expected_venue)
    now = _utc(now)
    instrument_observed_at = _utc(instrument_observed_at)
    snapshot = replace(snapshot, observed_at=_utc(snapshot.observed_at))
    proposal = replace(proposal, observed_at=_utc(proposal.observed_at),
                       expires_at=_utc(proposal.expires_at))
    decision = evaluate_paper(mandate, snapshot, proposal, now)
    reasons: list[CandidateReason] = []
    if instrument.symbol != proposal.symbol:
        reasons.append(CandidateReason.SYMBOL_MISMATCH)
    if instrument.venue != expected_venue:
        reasons.append(CandidateReason.VENUE_MISMATCH)
    if not timedelta(0) <= now - instrument_observed_at <= _INSTRUMENT_MAX_AGE:
        reasons.append(CandidateReason.STALE_INSTRUMENT)
    for price, reason in ((proposal.entry_price_aud, CandidateReason.INVALID_ENTRY),
                          (proposal.stop_price_aud, CandidateReason.INVALID_STOP)):
        try:
            instrument.validate_price_quantity(price, proposal.quantity)
        except ValueError:
            reasons.append(reason)
    if not decision.allowed or reasons:
        return CandidateAssessment(decision, tuple(reasons), None, None, None)
    intent = PaperOrderIntent(order_id, proposal, now)
    wire = canonical_json(_intent_body(intent, mandate, snapshot, instrument, expected_venue,
                                       instrument_observed_at, decision))
    return CandidateAssessment(decision, (), intent, sha256(wire).hexdigest(), wire)
