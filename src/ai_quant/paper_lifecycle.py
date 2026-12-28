"""Pure synthetic long-spot paper order lifecycle.

This reference assumes a separately approved and reserved proposal. It does
not reserve actual funds, confer risk approval, authenticate reconciliation
evidence, persist events or communicate with any exchange. A future ledger
must enforce those boundaries and scope-wide unique identities atomically.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN, localcontext
from enum import Enum
import re

from ai_quant.domain import Environment, Scope, SpotProposal, utc_time, validate_decimal

_ZERO = Decimal(0)
_CONTEXT = Context(prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
                   capitals=1, clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow])
_MAX_SEQUENCE = 2**63 - 1
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_MAX_CASH_AUD = Decimal("1000000000001000000000000")


def _identity(value: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Invalid paper lifecycle identifier")


class OrderStatus(Enum):
    OPEN = "open"
    PARTIALLY_FILLED = "partially_filled"
    CANCEL_PENDING = "cancel_pending"
    CANCEL_ACKNOWLEDGED = "cancel_acknowledged"
    FILLED = "filled"
    CANCELLED = "cancelled"
    RECONCILED = "reconciled"


class CancelPhase(Enum):
    REQUESTED = "requested"
    ACKNOWLEDGED = "acknowledged"


@dataclass(frozen=True, slots=True)
class PaperOrderIntent:
    """An immutable synthetic buy intent with the proposal's price bound.

    The commitment is the maximum notional plus the proposal's entire cost
    buffer. In this fixture the latter also bounds cumulative AUD entry fees.
    The lifecycle neither consumes nor validates a real reservation.
    """

    order_id: str
    proposal: SpotProposal
    created_at: datetime

    def __post_init__(self) -> None:
        _identity(self.order_id)
        if type(self.proposal) is not SpotProposal:
            raise TypeError("A validated spot proposal is required")
        if self.proposal.scope.environment is not Environment.PAPER:
            raise ValueError("Only paper intents are supported")
        object.__setattr__(self, "created_at", utc_time(self.created_at))
        if (not timedelta(0) <= self.created_at - self.proposal.observed_at
                <= timedelta(seconds=60) or self.created_at >= self.proposal.expires_at):
            raise ValueError("Proposal is not fresh at intent creation")

    @property
    def scope(self) -> Scope:
        return self.proposal.scope

    @property
    def cash_commitment_aud(self) -> Decimal:
        with localcontext(_CONTEXT):
            return (self.proposal.quantity * self.proposal.entry_price_aud
                    + self.proposal.cost_buffer_aud)


@dataclass(frozen=True, slots=True)
class _Event:
    event_id: str
    scope: Scope
    order_id: str
    sequence: int
    occurred_at: datetime

    def __post_init__(self) -> None:
        _identity(self.event_id)
        _identity(self.order_id)
        if type(self.scope) is not Scope:
            raise TypeError("An explicit event scope is required")
        if type(self.sequence) is not int or not 1 <= self.sequence <= _MAX_SEQUENCE:
            raise ValueError("Event sequence must be a positive signed 64-bit integer")
        object.__setattr__(self, "occurred_at", utc_time(self.occurred_at))


@dataclass(frozen=True, slots=True)
class FillEvent(_Event):
    """Synthetic fill with explicit identity, sequence, quantity, price and AUD fee."""

    fill_id: str
    quantity: Decimal
    price_aud: Decimal
    fee_aud: Decimal

    def __post_init__(self) -> None:
        _Event.__post_init__(self)
        _identity(self.fill_id)
        validate_decimal(self.quantity, positive=True)
        validate_decimal(self.price_aud, positive=True)
        validate_decimal(self.fee_aud)


@dataclass(frozen=True, slots=True)
class CancelEvent(_Event):
    phase: CancelPhase

    def __post_init__(self) -> None:
        _Event.__post_init__(self)
        if type(self.phase) is not CancelPhase:
            raise TypeError("An explicit cancellation phase is required")


@dataclass(frozen=True, slots=True)
class FinalizeEvent(_Event):
    """Fixture evidence that all synthetic fills and costs have been observed.

    A cancel acknowledgement alone is insufficient. Finalization requires
    exact matching totals and an already fully filled or acknowledged order.
    """

    filled_quantity: Decimal
    fees_aud: Decimal
    cash_spent_aud: Decimal

    def __post_init__(self) -> None:
        _Event.__post_init__(self)
        validate_decimal(self.filled_quantity)
        validate_decimal(self.fees_aud)
        cash = self.cash_spent_aud
        if type(cash) is not Decimal:
            raise TypeError("Cash must be Decimal")
        # Quantity times price can have up to 16 decimal places and exceed
        # the original individual input bound.
        if (not cash.is_finite() or cash.is_signed() or cash > _MAX_CASH_AUD
                or not -16 <= cash.as_tuple().exponent <= 24):
            raise ValueError("Final cash is outside supported exact range")


PaperEvent = FillEvent | CancelEvent | FinalizeEvent


@dataclass(frozen=True, slots=True)
class _OrderState:
    """Internal derived state; construct and advance through the pure functions."""

    intent: PaperOrderIntent
    status: OrderStatus = OrderStatus.OPEN
    filled_quantity: Decimal = _ZERO
    fees_aud: Decimal = _ZERO
    cash_spent_aud: Decimal = _ZERO
    events: tuple[PaperEvent, ...] = ()

    @property
    def terminal(self) -> bool:
        return self.status in (OrderStatus.CANCELLED, OrderStatus.RECONCILED)

    @property
    def reserved_cash_aud(self) -> Decimal:
        with localcontext(_CONTEXT):
            return (_ZERO if self.terminal
                    else self.intent.cash_commitment_aud - self.cash_spent_aud)

    @property
    def released_cash_aud(self) -> Decimal:
        with localcontext(_CONTEXT):
            return (self.intent.cash_commitment_aud - self.cash_spent_aud
                    if self.terminal else _ZERO)


def open_order(intent: PaperOrderIntent) -> _OrderState:
    """Open a local synthetic order; no external side effect takes place."""
    if type(intent) is not PaperOrderIntent:
        raise TypeError("A validated paper order intent is required")
    return _OrderState(intent)


def apply_event(state: _OrderState, event: PaperEvent) -> _OrderState:
    """Return the next state; identical event replay is a no-op.

    Events must be in contiguous source sequence and chronological order.
    Any conflict or unknown event fails without changing the prior state.
    Cancellation retains all unspent cash until matching final evidence.
    This pure reducer requires trusted, serialized inputs and is not an
    authoritative transaction or an exchange reconciliation implementation.
    """
    if type(state) is not _OrderState or type(event) not in (
            FillEvent, CancelEvent, FinalizeEvent):
        raise TypeError("Unsupported paper lifecycle state or event")
    if event.scope != state.intent.scope or event.order_id != state.intent.order_id:
        raise ValueError("Event does not belong to the paper order")
    for previous in state.events:
        if previous.event_id == event.event_id:
            if previous == event:
                return state
            raise ValueError("Event identity was already used for different evidence")
        if (type(event) is FillEvent and type(previous) is FillEvent
                and previous.fill_id == event.fill_id):
            raise ValueError("Fill identity has already been applied")
    if state.terminal:
        raise ValueError("Order is finalized")
    last_time = state.events[-1].occurred_at if state.events else state.intent.created_at
    if event.sequence != len(state.events) + 1 or event.occurred_at < last_time:
        raise ValueError("Stale, out-of-order or missing event sequence")

    if type(event) is FillEvent:
        if state.status is OrderStatus.FILLED:
            raise ValueError("Order already fully filled")
        proposal = state.intent.proposal
        with localcontext(_CONTEXT):
            quantity = state.filled_quantity + event.quantity
            fees = state.fees_aud + event.fee_aud
            cash = state.cash_spent_aud + event.quantity * event.price_aud + event.fee_aud
            if quantity > proposal.quantity:
                raise ValueError("Fill exceeds intended quantity")
            if event.price_aud > proposal.entry_price_aud:
                raise ValueError("Fill exceeds intended price bound")
            if fees > proposal.cost_buffer_aud or cash > state.intent.cash_commitment_aud:
                raise ValueError("Fill exceeds reserved cash or fee bounds")
        if quantity == proposal.quantity:
            status = OrderStatus.FILLED
        elif state.status in (OrderStatus.CANCEL_PENDING, OrderStatus.CANCEL_ACKNOWLEDGED):
            status = state.status
        else:
            status = OrderStatus.PARTIALLY_FILLED
        return replace(state, status=status, filled_quantity=quantity, fees_aud=fees,
                       cash_spent_aud=cash, events=state.events + (event,))

    if type(event) is CancelEvent:
        if (event.phase is CancelPhase.REQUESTED
                and state.status in (OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED)):
            status = OrderStatus.CANCEL_PENDING
        elif (event.phase is CancelPhase.ACKNOWLEDGED
                and state.status is OrderStatus.CANCEL_PENDING):
            status = OrderStatus.CANCEL_ACKNOWLEDGED
        else:
            raise ValueError("Invalid cancellation transition")
        return replace(state, status=status, events=state.events + (event,))

    if state.status not in (OrderStatus.FILLED, OrderStatus.CANCEL_ACKNOWLEDGED):
        raise ValueError("Order lacks terminal execution or cancellation evidence")
    if (event.filled_quantity, event.fees_aud, event.cash_spent_aud) != (
            state.filled_quantity, state.fees_aud, state.cash_spent_aud):
        raise ValueError("Final evidence disagrees with observed fills")
    status = (OrderStatus.RECONCILED if state.status is OrderStatus.FILLED
              else OrderStatus.CANCELLED)
    return replace(state, status=status, events=state.events + (event,))
