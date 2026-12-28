"""Offline synthetic lost-ack and interrupted lifecycle recovery reference.

The immutable control journal models one hypothetical submission attempt.
Recording an attempt is not permission or a dispatch operation. Unknown
outcomes retain the original reserved commitment until complete terminal
evidence and a matching independent receipt confirm reconciliation. Observed
spending is informational; no ledger debit is performed by this reference.
A checkpoint digest binds content, not storage durability or authenticity.
"""

from collections.abc import Iterable
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from hashlib import sha256
import re
from uuid import UUID

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import Scope, utc_time
from ai_quant.event_wire import parse_event_wire
from ai_quant.paper_event_replay import SettlementReceipt, replay_order
from ai_quant.paper_lifecycle import FillEvent, PaperOrderIntent, apply_event, open_order

_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_JOURNAL = 10000
_MAX_INPUT_RECORDS = 20000
_ZERO = Decimal(0)


def _uuid(value: str) -> None:
    if type(value) is not str or len(value) != 36:
        raise ValueError("Canonical non-nil recovery UUID required")
    parsed = UUID(value)
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("Canonical non-nil recovery UUID required")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Canonical recovery SHA-256 digest required")


@dataclass(frozen=True, slots=True)
class RecoveryIntent:
    paper_intent: PaperOrderIntent
    instrument: SpotInstrument
    attempt_id: str

    def __post_init__(self) -> None:
        if type(self.paper_intent) is not PaperOrderIntent:
            raise TypeError("Validated immutable paper intent required")
        _uuid(self.paper_intent.order_id)
        _uuid(self.attempt_id)
        if self.attempt_id == self.paper_intent.order_id:
            raise ValueError("Attempt and order identities must be distinct")
        if (type(self.instrument) is not SpotInstrument
                or self.instrument.symbol != self.paper_intent.proposal.symbol
                or not self.instrument.venue.startswith("synthetic-")
                or self.instrument.venue == "synthetic-"):
            raise ValueError("Explicit matching synthetic instrument required")
        self.instrument.validate_price_quantity(self.paper_intent.proposal.entry_price_aud,
                                                self.paper_intent.proposal.quantity)

    @property
    def intent_digest(self) -> str:
        initial = replay_order(self.paper_intent, (), instrument=self.instrument)
        return canonical_hash({
            "schema_version": 1, "kind": "synthetic_recovery_intent",
            "attempt_id": self.attempt_id, "paper_intent_hash": initial.replay_hash,
            "instrument": self.instrument.to_dict(),
        })


class RecoveryKind(Enum):
    ATTEMPT_RECORDED = "attempt_recorded"
    ACK_RECEIVED = "ack_received"
    ACK_LOST = "ack_lost"
    DISCONNECTED = "disconnected"
    RECONNECTED = "reconnected"
    RESTARTED = "restarted"
    WIRE_OBSERVED = "wire_observed"
    RECONCILIATION_CONFIRMED = "reconciliation_confirmed"


class RecoveryStatus(Enum):
    RESERVED = "reserved"
    UNKNOWN = "unknown"
    ACKNOWLEDGED = "acknowledged"
    RECONCILED = "reconciled"


@dataclass(frozen=True, slots=True)
class RecoveryEvent:
    event_id: str
    scope: Scope
    order_id: str
    intent_digest: str
    sequence: int
    observed_at: datetime
    kind: RecoveryKind
    wire_record: bytes | None = None
    terminal_proof: SettlementReceipt | None = None

    def __post_init__(self) -> None:
        _uuid(self.event_id)
        _uuid(self.order_id)
        _digest(self.intent_digest)
        if type(self.scope) is not Scope:
            raise TypeError("Explicit recovery event scope required")
        if type(self.sequence) is not int or not 1 <= self.sequence <= 2**63 - 1:
            raise ValueError("Explicit positive recovery event sequence required")
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))
        if type(self.kind) is not RecoveryKind:
            raise TypeError("Explicit recovery event kind required")
        if self.kind is RecoveryKind.WIRE_OBSERVED:
            if type(self.wire_record) is not bytes or self.terminal_proof is not None:
                raise ValueError("Wire observation requires immutable record only")
        elif self.kind is RecoveryKind.RECONCILIATION_CONFIRMED:
            if type(self.terminal_proof) is not SettlementReceipt or self.wire_record is not None:
                raise ValueError("Confirmation requires complete typed terminal proof only")
        elif self.wire_record is not None or self.terminal_proof is not None:
            raise ValueError("Unexpected evidence on recovery control event")


@dataclass(frozen=True, slots=True)
class RecoveryState:
    intent: RecoveryIntent
    status: RecoveryStatus
    journal: tuple[RecoveryEvent, ...]
    wire_records: tuple[bytes, ...]
    acknowledged: bool
    connected: bool
    retained_commitment_aud: Decimal
    observed_spent_aud: Decimal
    releasable_aud: Decimal
    settlement: SettlementReceipt | None
    checkpoint_digest: str

    @property
    def can_resubmit(self) -> bool:
        """The reference never authorizes a repeated or initial dispatch."""
        return False


def _scope(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _receipt_equal(expected: SettlementReceipt, actual: SettlementReceipt) -> bool:
    return all(type(getattr(expected, field.name)) is type(getattr(actual, field.name))
               and getattr(expected, field.name) == getattr(actual, field.name)
               for field in fields(SettlementReceipt))


def _proof_body(proof: SettlementReceipt | None) -> dict[str, object] | None:
    if proof is None:
        return None
    body = {}
    for field in fields(proof):
        value = getattr(proof, field.name)
        if type(value) is Decimal:
            value = format(value, "f")
        elif type(value) is Scope:
            value = _scope(value)
        elif isinstance(value, Enum):
            value = value.value
        body[field.name] = value
    return body


def _event_body(event: RecoveryEvent) -> dict[str, object]:
    return {
        "event_id": event.event_id, "scope": _scope(event.scope), "order_id": event.order_id,
        "intent_digest": event.intent_digest, "sequence": event.sequence,
        "observed_at": event.observed_at, "kind": event.kind.value,
        "wire_digest": None if event.wire_record is None else sha256(event.wire_record).hexdigest(),
        "terminal_proof": _proof_body(event.terminal_proof),
    }


def replay_recovery(intent: RecoveryIntent, events: Iterable[RecoveryEvent]) -> RecoveryState:
    """Replay a complete ordered control journal with no external effects.

    An attempt starts uncertain. A prompt ACK can establish acknowledged
    state, but an explicit lost ACK, disconnected or restarted process makes
    uncertainty sticky; reconnect and late ACK cannot clear it. None of
    these states releases reservation cash. Only a complete matching
    terminal proof can reconcile it.
    """
    if type(intent) is not RecoveryIntent:
        raise TypeError("Verified immutable recovery intent required")
    paper = intent.paper_intent
    intent_digest = intent.intent_digest
    state = open_order(paper)
    status = RecoveryStatus.RESERVED
    attempted = acknowledged = ambiguous = False
    connected = True
    journal = []
    seen_controls: dict[str, RecoveryEvent] = {}
    records = []
    pairs = []
    seen_wire: dict[str, bytes] = {}
    last_wire_observed = None
    settlement = None
    last_time = paper.created_at
    attempt_at = None

    for index, event in enumerate(events):
        if index >= _MAX_INPUT_RECORDS or type(event) is not RecoveryEvent:
            raise ValueError("Unsupported or excessive recovery journal evidence")
        if (event.scope != paper.scope or event.order_id != paper.order_id
                or event.intent_digest != intent_digest):
            raise ValueError("Recovery event does not match its immutable intent")
        previous = seen_controls.get(event.event_id)
        if previous is not None:
            # Confirm exact typed proof content on retransmission too.
            if previous != event or (
                previous.terminal_proof is not None and
                not _receipt_equal(previous.terminal_proof, event.terminal_proof)
            ) or _event_body(previous) != _event_body(event):
                raise ValueError("Recovery event identity conflicts")
            continue
        if len(journal) >= _MAX_JOURNAL:
            raise ValueError("Recovery journal distinct record bound exceeded")
        if (event.event_id in seen_wire or event.event_id in (paper.order_id, intent.attempt_id)
                or event.sequence != len(journal) + 1 or event.observed_at < last_time
                or status is RecoveryStatus.RECONCILED):
            raise ValueError("Stale, conflicting or post-reconciliation recovery event")

        kind = event.kind
        if kind is RecoveryKind.ATTEMPT_RECORDED:
            if (attempted or not connected or event.observed_at >= paper.proposal.expires_at
                    or event.observed_at - paper.proposal.observed_at
                    > timedelta(seconds=60)):
                raise ValueError("A second, stale or disconnected synthetic attempt is prohibited")
            attempted = True
            attempt_at = event.observed_at
            status = RecoveryStatus.UNKNOWN
        elif kind is RecoveryKind.RESTARTED:
            connected = False
            if attempted:
                ambiguous = True
                status = RecoveryStatus.UNKNOWN
        elif kind is RecoveryKind.DISCONNECTED:
            if not connected:
                raise ValueError("An existing disconnection must be reconciled")
            connected = False
            if attempted:
                ambiguous = True
                status = RecoveryStatus.UNKNOWN
        elif kind is RecoveryKind.RECONNECTED:
            if connected:
                raise ValueError("Reconnect requires a disconnected state")
            connected = True
        else:
            if not attempted:
                raise ValueError("Submission evidence requires a recorded hypothetical attempt")
            if kind is RecoveryKind.ACK_RECEIVED:
                if not connected:
                    raise ValueError("A disconnected acknowledgement is not authoritative")
                acknowledged = True
                if not ambiguous:
                    status = RecoveryStatus.ACKNOWLEDGED
            elif kind is RecoveryKind.ACK_LOST:
                ambiguous = True
                status = RecoveryStatus.UNKNOWN
            elif kind is RecoveryKind.WIRE_OBSERVED:
                record = parse_event_wire(event.wire_record)
                envelope = record.envelope
                if (envelope.scope != paper.scope or envelope.correlation_id != paper.order_id
                        or envelope.observed_at > event.observed_at
                        or envelope.occurred_at < attempt_at
                        or envelope.event_id in seen_controls
                        or envelope.event_id in (event.event_id, paper.order_id, intent.attempt_id)):
                    raise ValueError("Wire evidence does not match recovery observation")
                previous_wire = seen_wire.get(envelope.event_id)
                if previous_wire is not None:
                    if previous_wire != record.wire_bytes:
                        raise ValueError("Conflicting wire evidence identity")
                else:
                    if last_wire_observed is not None and envelope.observed_at < last_wire_observed:
                        raise ValueError("Out-of-order wire observation")
                    if type(record.event) is FillEvent:
                        intent.instrument.validate_fill_price_quantity(
                            record.event.price_aud, record.event.quantity)
                    state = apply_event(state, record.event)
                    seen_wire[envelope.event_id] = record.wire_bytes
                    records.append(record.wire_bytes)
                    pairs.append(record.to_pair())
                    last_wire_observed = envelope.observed_at
            elif kind is RecoveryKind.RECONCILIATION_CONFIRMED:
                if not connected:
                    raise ValueError("Disconnected recovery cannot confirm reconciliation")
                result = replay_order(paper, pairs, instrument=intent.instrument)
                if (result.settlement is None
                        or not _receipt_equal(event.terminal_proof, result.settlement)):
                    raise ValueError("Complete ordered terminal evidence and matching proof required")
                settlement = result.settlement
                status = RecoveryStatus.RECONCILED

        last_time = event.observed_at
        journal.append(event)
        seen_controls[event.event_id] = event

    checkpoint_digest = canonical_hash({
        "schema_version": 1, "kind": "synthetic_recovery_checkpoint",
        "intent_digest": intent_digest, "events": [_event_body(event) for event in journal],
    })
    return RecoveryState(intent, status, tuple(journal), tuple(records), acknowledged, connected,
                         paper.cash_commitment_aud if settlement is None else _ZERO,
                         state.cash_spent_aud, _ZERO if settlement is None else settlement.releasable_aud,
                         settlement, checkpoint_digest)


def restore_recovery(intent: RecoveryIntent, journal: tuple[RecoveryEvent, ...],
                     expected_checkpoint_digest: str) -> RecoveryState:
    """Recompute a pinned immutable journal, never restore caller-derived balances.

    Persisted bytes and a separately trusted checkpoint digest are external
    prerequisites. A caller models a real process interruption by appending a
    RESTARTED and RECONNECTED events before further confirmation; the pure restore cannot infer
    process state or authenticate the expected digest.
    """
    _digest(expected_checkpoint_digest)
    if type(journal) is not tuple:
        raise TypeError("Restore requires an immutable recovery journal")
    state = replay_recovery(intent, journal)
    if state.checkpoint_digest != expected_checkpoint_digest:
        raise ValueError("Recovery checkpoint content does not match the pinned digest")
    return state
