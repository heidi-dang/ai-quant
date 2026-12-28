"""Exact synthetic depth-cost estimates; no executable order or venue client."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import utc_time, validate_decimal
from ai_quant.paper_orderbook import BookFault, BookRecovery, BookView


_SCALE = 8
_UNIT = 10**_SCALE
_BPS = 10_000


class DepthCostError(ValueError):
    """The declared synthetic depth estimate cannot be verified."""


class DepthStatus(Enum):
    FULL = "full-hypothetical-depth"
    PARTIAL = "partial-hypothetical-depth"
    NO_FILL = "no-hypothetical-depth-fill"
    ABSTAIN = "abstain-unavailable-book"


class DepthReason(Enum):
    TARGET_FILLED = "target-quantity-covered"
    CASH_LIMIT = "cash-budget-limit"
    SLIPPAGE_LIMIT = "maximum-relative-price-limit"
    DEPTH_LIMIT = "available-depth-exhausted"
    STALE = "stale-book"
    BOOK_UNAVAILABLE = "book-unavailable"


def _units(value: Decimal) -> int:
    _, digits, exponent = value.as_tuple()
    coefficient = 0
    for digit in digits:
        coefficient = coefficient * 10 + digit
    return coefficient * 10 ** (exponent + _SCALE)


def _decimal(units: int) -> Decimal:
    return Decimal((0, tuple(int(digit) for digit in str(units)), -_SCALE))


def _ceil(numerator: int, denominator: int) -> int:
    return (numerator + denominator - 1) // denominator


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


@dataclass(frozen=True, slots=True)
class DepthCostPlan:
    """Research-only fixed cash, quantity, fee and relative ask-price limits."""

    instrument: SpotInstrument
    target_base: Decimal
    cash_aud: Decimal
    fee_bps: int
    max_slippage_bps: int
    max_source_age: timedelta

    def __post_init__(self) -> None:
        if (type(self.instrument) is not SpotInstrument
                or not self.instrument.venue.startswith("synthetic-")):
            raise ValueError("Explicit synthetic spot instrument required")
        validate_decimal(self.cash_aud, positive=True)
        self.instrument.validate_fill_price_quantity(self.instrument.tick_size, self.target_base)
        for value in (self.fee_bps, self.max_slippage_bps):
            if type(value) is not int or not 0 <= value <= _BPS:
                raise ValueError("Whole nonnegative bounded basis points required")
        if type(self.max_source_age) is not timedelta or not (
            timedelta(0) < self.max_source_age <= timedelta(days=1)
        ):
            raise ValueError("Explicit positive bounded source freshness required")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-depth-cost-plan-v1",
            "instrument": self.instrument.to_dict(),
            "target_base": self.target_base, "cash_aud": self.cash_aud,
            "fee_bps": self.fee_bps, "maximum_slippage_bps": self.max_slippage_bps,
            "max_source_age_us": self.max_source_age // timedelta(microseconds=1),
            "reference": "best-visible-ask",
            "rounding": "ceiling-per-level-notional-and-fee-at-eight-places",
        })


@dataclass(frozen=True, slots=True)
class DepthSlice:
    """Hypothetical cost for a portion of displayed depth, not an order or fill."""

    price_aud: Decimal
    quantity_base: Decimal
    notional_aud: Decimal
    fee_aud: Decimal


@dataclass(frozen=True, slots=True)
class DepthCostReceipt:
    status: DepthStatus
    reason: DepthReason
    cutoff: datetime
    view_sha256: str
    plan_sha256: str
    requested_base: Decimal
    filled_base: Decimal | None
    unfilled_base: Decimal | None
    gross_notional_aud: Decimal | None
    fees_aud: Decimal | None
    total_cost_aud: Decimal | None
    cash_remaining_aud: Decimal | None
    reference_ask_aud: Decimal | None
    worst_price_aud: Decimal | None
    average_price_aud: Decimal | None
    worst_slippage_bps: Decimal | None
    slices: tuple[DepthSlice, ...]
    provenance_sha256: str

    @property
    def research_only(self) -> bool:
        return True


def depth_receipt_digest(receipt: DepthCostReceipt) -> str:
    """Reconstruct the original v1 receipt content hash, not its stored stamp."""
    if type(receipt) is not DepthCostReceipt:
        raise TypeError("Typed depth-cost receipt required")
    values = (
        receipt.filled_base, receipt.unfilled_base, receipt.gross_notional_aud,
        receipt.fees_aud, receipt.total_cost_aud, receipt.cash_remaining_aud,
        receipt.reference_ask_aud, receipt.worst_price_aud, receipt.average_price_aud,
        receipt.worst_slippage_bps,
    )
    return canonical_hash({
        "schema": "synthetic-depth-cost-receipt-v1",
        "status": receipt.status.value, "reason": receipt.reason.value,
        "cutoff": receipt.cutoff, "view_sha256": receipt.view_sha256,
        "plan_sha256": receipt.plan_sha256, "requested_base": receipt.requested_base,
        "values": [_text(value) for value in values],
        "slices": [[_text(row.price_aud), _text(row.quantity_base), _text(row.notional_aud),
                    _text(row.fee_aud)] for row in receipt.slices],
    })


def _cost(price: int, quantity: int, fee_bps: int) -> tuple[int, int]:
    gross = _ceil(price * quantity, _UNIT)
    fee = _ceil(gross * fee_bps, _BPS)
    return gross, fee


def _affordable_lots(price: int, lot: int, count: int, cash: int, fee_bps: int) -> int:
    """Largest fixed-point lot count within cash, including exact fee rounding."""
    low, high = 0, count
    while low < high:
        middle = (low + high + 1) // 2
        if sum(_cost(price, middle * lot, fee_bps)) <= cash:
            low = middle
        else:
            high = middle - 1
    return low


def _receipt(
    view: BookView,
    plan: DepthCostPlan,
    cutoff: datetime,
    status: DepthStatus,
    reason: DepthReason,
    *,
    slices: tuple[DepthSlice, ...] = (),
    filled: int | None = None,
    gross: int | None = None,
    fees: int | None = None,
    cash: int | None = None,
    reference: int | None = None,
    weighted: int | None = None,
    worst: int | None = None,
) -> DepthCostReceipt:
    unfilled = None if filled is None else _units(plan.target_base) - filled
    total = None if gross is None or fees is None else gross + fees
    average = _ceil(weighted, filled) if weighted is not None and filled else None
    slippage = (
        _ceil((worst - reference) * _BPS * _UNIT, reference)
        if worst is not None and reference is not None else None
    )
    values = tuple(None if value is None else _decimal(value) for value in (
        filled, unfilled, gross, fees, total, cash, reference, worst, average, slippage
    ))
    digest = canonical_hash({
        "schema": "synthetic-depth-cost-receipt-v1",
        "status": status.value, "reason": reason.value,
        "cutoff": cutoff, "view_sha256": view.provenance_sha256, "plan_sha256": plan.sha256,
        "requested_base": plan.target_base, "values": [_text(value) for value in values],
        "slices": [[_text(row.price_aud), _text(row.quantity_base), _text(row.notional_aud),
                    _text(row.fee_aud)] for row in slices],
    })
    return DepthCostReceipt(
        status, reason, cutoff, view.provenance_sha256, plan.sha256, plan.target_base,
        *values, slices, digest,
    )


def _estimate(view: BookView, plan: DepthCostPlan, cutoff: datetime) -> DepthCostReceipt:
    target = _units(plan.target_base)
    remaining = target
    cash = _units(plan.cash_aud)
    lot = _units(plan.instrument.lot_size)
    reference = _units(view.asks[0].price_aud)
    gross_total = fee_total = weighted = 0
    slices = []
    worst = None
    reason = DepthReason.DEPTH_LIMIT
    for level in view.asks:
        price = _units(level.price_aud)
        # Do not round or compute a floating percentage at the limit.
        if price * _BPS > reference * (_BPS + plan.max_slippage_bps):
            reason = DepthReason.SLIPPAGE_LIMIT
            break
        desired = min(remaining, _units(level.quantity_base)) // lot
        affordable = _affordable_lots(price, lot, desired, cash, plan.fee_bps)
        if not affordable:
            reason = DepthReason.CASH_LIMIT
            break
        quantity = affordable * lot
        gross, fee = _cost(price, quantity, plan.fee_bps)
        cash -= gross + fee
        remaining -= quantity
        gross_total += gross
        fee_total += fee
        weighted += price * quantity
        worst = price
        slices.append(DepthSlice(
            level.price_aud, _decimal(quantity), _decimal(gross), _decimal(fee)
        ))
        if remaining == 0:
            reason = DepthReason.TARGET_FILLED
            break
        if affordable < desired:
            reason = DepthReason.CASH_LIMIT
            break
    filled = target - remaining
    status = (
        DepthStatus.FULL if filled == target
        else DepthStatus.PARTIAL if filled
        else DepthStatus.NO_FILL
    )
    return _receipt(
        view, plan, cutoff, status, reason, slices=tuple(slices), filled=filled,
        gross=gross_total, fees=fee_total, cash=cash, reference=reference,
        weighted=weighted, worst=worst,
    )


def estimate_buy_depth(
    recovery: BookRecovery,
    view: BookView,
    plan: DepthCostPlan,
    *,
    cutoff: datetime,
) -> DepthCostReceipt:
    """Estimate hypothetical cash-funded depth consumption on a verified book.

    The provided view is compared with a fresh view from the same local
    recovery instance at the explicit cutoff. That freshness assessment may
    invalidate the synthetic book; the numerical estimator is otherwise pure,
    does not consume actual depth, and has no order, risk, ledger or broker
    effects. Detached public dataclasses and historical READY views are not
    accepted as current evidence. A stale/gapped/unready book abstains and
    reports unknown amounts rather than a fabricated zero-cost no-fill.

    Walk asks in price order, in the instrument's lot lattice, charging
    per-level rounded-up notional and fee. The maximum relative price is based
    on the best visible ask, not a market-impact prediction. Report upward
    rounded average price and worst relative slippage; no inferred liquidity
    beyond the visible depth. A real order's minimum notional, actual fill
    likelihood, queue behavior and market eligibility are not established.
    """
    if type(recovery) is not BookRecovery or type(view) is not BookView:
        raise DepthCostError("Explicit synthetic recovery and its current view required")
    if type(plan) is not DepthCostPlan:
        raise DepthCostError("Explicit synthetic cost plan required")
    decision = utc_time(cutoff)
    if decision < view.assessed_at:
        raise DepthCostError("View was not yet available at the requested cutoff")
    if view.instrument != plan.instrument:
        raise DepthCostError("View and declared instrument differ")
    verified = recovery.view(as_of=decision)
    if verified.instrument != plan.instrument:
        raise DepthCostError("Recovery instrument does not match the cost plan")
    if not verified.usable:
        reason = (
            DepthReason.STALE if verified.fault is BookFault.STALE else DepthReason.BOOK_UNAVAILABLE
        )
        return _receipt(verified, plan, decision, DepthStatus.ABSTAIN, reason)
    if view != verified:
        raise DepthCostError("Book view is detached, altered, or not assessed at the cutoff")
    if verified.source_at is None or verified.observed_at is None or not verified.asks:
        raise DepthCostError("Ready book lacks verified source evidence")
    if decision - verified.source_at > plan.max_source_age:
        return _receipt(verified, plan, decision, DepthStatus.ABSTAIN, DepthReason.STALE)
    return _estimate(verified, plan, decision)
