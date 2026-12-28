"""Compose validated synthetic proposals, durable reservations and terminal replay.

This workflow is limited to disposable local paper fixtures. The simulation
caller provides historical evidence, not an authenticated market feed, and
the current database can record reservations, immutable events and terminal
settlement. There is no order dispatch.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable
from uuid import UUID

from ai_quant.contracts import EventEnvelope, SpotInstrument, canonical_hash
from ai_quant.domain import FinancialSnapshot, Mandate, SpotProposal, utc_time
from ai_quant.paper_candidate import CandidateAssessment, evaluate_candidate
from ai_quant.paper_event_replay import SettlementReceipt, replay_order
from ai_quant.paper_postgres import PaperPostgresFixtureStore


@dataclass(frozen=True, slots=True)
class FixtureRequest:
    mandate: Mandate
    snapshot: FinancialSnapshot
    proposal: SpotProposal
    instrument: SpotInstrument
    expected_venue: str
    instrument_observed_at: datetime
    order_id: str
    admission_at: datetime

    def __post_init__(self) -> None:
        if (type(self.expected_venue) is not str
                or not self.expected_venue.startswith("synthetic-")
                or self.expected_venue == "synthetic-"):
            raise ValueError("Only a synthetic fixture venue is supported")
        if type(self.order_id) is not str:
            raise TypeError("Explicit order UUID required")
        parsed = UUID(self.order_id)
        if parsed.int == 0 or str(parsed) != self.order_id:
            raise ValueError("Canonical non-nil order UUID required")
        object.__setattr__(self, "instrument_observed_at", utc_time(self.instrument_observed_at))
        object.__setattr__(self, "admission_at", utc_time(self.admission_at))


class PaperAdmissionDenied(ValueError):
    def __init__(self, assessment: CandidateAssessment) -> None:
        super().__init__("Synthetic paper candidate did not pass admission")
        self.assessment = assessment


@dataclass(frozen=True, slots=True)
class ReservationReceipt:
    order_id: str
    proposal_digest: str
    created: bool


@dataclass(frozen=True, slots=True)
class SettlementResult:
    receipt: SettlementReceipt
    evidence_digest: str
    created: bool


def _admit(request: FixtureRequest) -> CandidateAssessment:
    if type(request) is not FixtureRequest:
        raise TypeError("Explicit fixture request required")
    decision = evaluate_candidate(
        request.mandate, request.snapshot, request.proposal, request.instrument,
        expected_venue=request.expected_venue,
        instrument_observed_at=request.instrument_observed_at,
        order_id=request.order_id, now=request.admission_at,
    )
    if not decision.allowed or decision.intent is None or decision.intent_digest is None:
        raise PaperAdmissionDenied(decision)
    return decision


def candidate_intent_wire(request: FixtureRequest) -> bytes:
    """Return the exact immutable preimage of a validated fixture intent digest."""
    assessment = _admit(request)
    assert assessment.intent_wire is not None
    return assessment.intent_wire


def reserve_fixture(store: PaperPostgresFixtureStore, request: FixtureRequest) -> ReservationReceipt:
    """Commit a reservation for an admitted synthetic candidate.

    The timestamp is part of the historical fixture, not a live clock.
    A duplicate receipt is historical evidence, not fresh authorization.
    """
    admission = _admit(request)
    assert admission.intent is not None and admission.intent_digest is not None
    created = store.reserve(admission.intent.scope, admission.intent.order_id,
                            admission.intent_digest, admission.risk.cash_commitment_aud)
    return ReservationReceipt(admission.intent.order_id, admission.intent_digest, created)


def settle_fixture(store: PaperPostgresFixtureStore, request: FixtureRequest,
                   evidence: Iterable[tuple[EventEnvelope, dict[str, object]]]) -> SettlementResult:
    """Replay the original request and settle durable capital only on terminal evidence.

    Retry uses the same request and evidence without issuing another order.
    The adapter compares the original immutable reservation and makes repeated
    identical settlement idempotent. An unfinished or invalid replay leaves the
    durable reservation untouched.
    """
    admission = _admit(request)
    assert admission.intent is not None and admission.intent_digest is not None
    replay = replay_order(admission.intent, evidence, instrument=request.instrument)
    receipt = replay.settlement
    if receipt is None:
        raise ValueError("Cannot release an unconfirmed paper reservation")
    if (receipt.scope != admission.intent.scope or receipt.order_id != admission.intent.order_id
            or receipt.reservation_aud != admission.risk.cash_commitment_aud):
        raise ValueError("Terminal receipt does not match the admitted intent")
    evidence_digest = canonical_hash({
        "kind": "paper-fixture-settlement",
        "schema_version": 1,
        "intent_digest": admission.intent_digest,
        "replay_hash": receipt.replay_hash,
        "settlement_event_id": receipt.settlement_event_id,
    })
    # Once a durable inbox exists, supplied evidence cannot replace it. Hold
    # the same scope lock across comparison and settlement to exclude a racing
    # append. Legacy in-memory replay is only possible for an empty inbox.
    with store.lock_reservation(receipt.scope, receipt.order_id, admission.intent_digest,
                                receipt.reservation_aud):
        records = store.read_events(receipt.scope, receipt.order_id)
        if records:
            recorded = replay_order(admission.intent, (record.to_pair() for record in records),
                                    instrument=request.instrument)
            if recorded.settlement != receipt:
                raise ValueError("Settlement does not match the complete durable event inbox")
        created = store.settle(receipt.scope, receipt.order_id, admission.intent_digest,
                               receipt.reservation_aud, receipt.settlement_event_id, evidence_digest,
                               receipt.terminal_status, receipt.spend_aud, receipt.fee_aud)
    return SettlementResult(receipt, evidence_digest, created)
