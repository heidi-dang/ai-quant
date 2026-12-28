"""Precommitted, synthetic no-trade and long-only research comparisons.

This is a deterministic price-proxy benchmark, not a recommended strategy,
venue fill model, qualified research result, or financially effective order.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from hashlib import sha256
import json

from ai_quant.domain import utc_time, validate_decimal
from ai_quant.market_data import SyntheticTrade, TradeReplay
from ai_quant.paper_bars import BarSeries, MissingBar, aggregate_bars


_SCALE = 8
_UNIT = 10 ** _SCALE
_BPS = 10_000


class BaselineError(ValueError):
    """The synthetic benchmark plan or evidence cannot be reproduced."""


class BaselineStatus(Enum):
    COMPLETE = "complete-synthetic-fixture"
    MISSING_EVIDENCE = "missing-interval-unqualified"
    INSUFFICIENT_CASH = "entry-not-filled-insufficient-cash"
    INSUFFICIENT_ENTRY_SIZE = "entry-not-filled-insufficient-print-size"
    EXIT_UNQUALIFIED = "exit-unqualified"


def _units(value: Decimal) -> int:
    """Exact fixed-point integer conversion, independent of Decimal context."""
    sign, digits, exponent = value.as_tuple()
    coefficient = 0
    for digit in digits:
        coefficient = coefficient * 10 + digit
    integer = coefficient * 10 ** (exponent + _SCALE)
    return -integer if sign else integer


def _decimal(units: int) -> Decimal:
    return Decimal((int(units < 0), tuple(int(digit) for digit in str(abs(units))), -_SCALE))


def _ceil(numerator: int, denominator: int) -> int:
    return (numerator + denominator - 1) // denominator


def _time(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")


def _hash(value: dict) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")
    return sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class BaselinePlan:
    """Fixed quantity and scheduled entry/exit registered before the window.

    The registration timestamp describes the caller-supplied fixture assumption;
    it is not proof of durable pre-registration. A separate research registry
    is needed to independently attest precommitment and holdout integrity.
    """

    decision_at: datetime
    start: datetime
    end: datetime
    interval: timedelta
    initial_cash_aud: Decimal
    quantity_base: Decimal
    fee_bps: int
    slippage_bps: int

    def __post_init__(self) -> None:
        for field in ("decision_at", "start", "end"):
            object.__setattr__(self, field, utc_time(getattr(self, field)))
        if self.decision_at >= self.start:
            raise ValueError("Benchmark must be precommitted before the first interval")
        if type(self.interval) is not timedelta or self.interval <= timedelta(0):
            raise ValueError("A positive interval is required")
        duration = self.end - self.start
        if duration <= timedelta(0) or duration % self.interval or duration // self.interval < 2:
            raise ValueError("Benchmark requires at least two complete intervals")
        validate_decimal(self.initial_cash_aud, positive=True)
        validate_decimal(self.quantity_base, positive=True)
        if type(self.fee_bps) is not int or not 0 <= self.fee_bps <= _BPS:
            raise ValueError("Fee must be a nonnegative whole number of basis points")
        if type(self.slippage_bps) is not int or not 0 <= self.slippage_bps < _BPS:
            raise ValueError("Slippage must be a whole number of basis points below 10000")

    @property
    def sha256(self) -> str:
        return _hash({
            "schema": "synthetic-precommitted-benchmark-v1",
            "decision_at": _time(self.decision_at),
            "start": _time(self.start),
            "end": _time(self.end),
            "interval_us": self.interval // timedelta(microseconds=1),
            "initial_cash_units": _units(self.initial_cash_aud),
            "quantity_units": _units(self.quantity_base),
            "fee_bps": self.fee_bps,
            "slippage_bps": self.slippage_bps,
        })


@dataclass(frozen=True, slots=True)
class BaselineFill:
    """Hypothetical fixed-size fill at a pre-scheduled first-trade proxy."""

    side: str
    scheduled_at: datetime
    source_sequence: int
    source_at: datetime
    observed_at: datetime
    quantity_base: Decimal
    market_price_aud: Decimal
    execution_price_aud: Decimal
    notional_aud: Decimal
    fee_aud: Decimal


@dataclass(frozen=True, slots=True)
class BaselineResult:
    status: BaselineStatus
    plan_sha256: str
    bar_series_sha256: str
    as_of: datetime
    no_trade_terminal_cash_aud: Decimal
    no_trade_net_pnl_aud: Decimal
    long_terminal_cash_aud: Decimal | None
    long_net_pnl_aud: Decimal | None
    long_total_fees_aud: Decimal | None
    fills: tuple[BaselineFill, ...]
    provenance_sha256: str


def _fill(trade: SyntheticTrade, plan: BaselinePlan, side: str,
          scheduled: datetime) -> BaselineFill | None:
    market = _units(trade.price)
    quantity = _units(plan.quantity_base)
    if side == "buy":
        price = _ceil(market * (_BPS + plan.slippage_bps), _BPS)
        notional = _ceil(price * quantity, _UNIT)
    else:
        price = market * (_BPS - plan.slippage_bps) // _BPS
        notional = price * quantity // _UNIT
    if price <= 0 or notional <= 0:
        return None
    fee = _ceil(notional * plan.fee_bps, _BPS)
    return BaselineFill(
        side, scheduled, trade.sequence, trade.source_at, trade.observed_at,
        plan.quantity_base, trade.price, _decimal(price), _decimal(notional), _decimal(fee),
    )


def evaluate_baselines(
    series: BarSeries,
    replay: TradeReplay,
    plan: BaselinePlan,
) -> BaselineResult:
    """Compare cash with a fixed scheduled long position on the same window.

    The series is rederived from the replay, not trusted as a detached public
    dataclass. Its complete result is only known at the replay cutoff. The
    hypothetical orders are scheduled for the first interval's start and the
    final interval's start, with quantity precommitted before both. The first
    source trade in each scheduled interval is a price proxy for an already
    scheduled order, not an observation used to make a new decision or promise
    a fill. No signal uses OHLC highs, lows, closes or later trades.

    Print size is a conservative necessary bound, not liquidity proof. All
    missing intervals invalidate the long result rather than retroactively
    reporting an apparently successful cash-only investment. If a scheduled
    entry cannot be afforded, no fill is modeled. An unsupported exit leaves
    the terminal long result unknown. Buy prices/notional and all fees round
    upward to 8 places; sell prices/notional round downward. No annualization,
    risk qualification or real-market execution claim is made.
    """
    if type(series) is not BarSeries or type(replay) is not TradeReplay:
        raise BaselineError("Verified synthetic bar series and its replay required")
    if type(plan) is not BaselinePlan:
        raise BaselineError("Precommitted benchmark plan required")
    try:
        verified = aggregate_bars(
            replay, start=plan.start, end=plan.end, interval=plan.interval
        )
    except (ValueError, TypeError) as error:
        raise BaselineError("Unable to verify bar evidence") from error
    if not verified.stream.instrument.endswith("/AUD"):
        raise BaselineError("Only AUD-quoted synthetic spot benchmarks are supported")
    if series != verified:
        raise BaselineError("Bar series does not reproduce from the requested replay and plan")

    initial = _units(plan.initial_cash_aud)
    status = BaselineStatus.COMPLETE
    terminal = None
    fees = None
    fills: tuple[BaselineFill, ...] = ()
    if any(type(bar) is MissingBar for bar in verified.bars):
        status = BaselineStatus.MISSING_EVIDENCE
    else:
        first, last = verified.bars[0], verified.bars[-1]
        indexed = {trade.sequence: trade for trade in replay.trades}
        entry_trade, exit_trade = indexed[first.first_sequence], indexed[last.first_sequence]
        entry = _fill(entry_trade, plan, "buy", first.start)
        if entry is None or _units(entry_trade.quantity) < _units(plan.quantity_base):
            status = BaselineStatus.INSUFFICIENT_ENTRY_SIZE
            terminal, fees = initial, 0
        elif _units(entry.notional_aud) + _units(entry.fee_aud) > initial:
            status = BaselineStatus.INSUFFICIENT_CASH
            terminal, fees = initial, 0
        else:
            fills = (entry,)
            exit_fill = _fill(exit_trade, plan, "sell", last.start)
            if exit_fill is None or _units(exit_trade.quantity) < _units(plan.quantity_base):
                status = BaselineStatus.EXIT_UNQUALIFIED
            else:
                fills = (entry, exit_fill)
                fees = _units(entry.fee_aud) + _units(exit_fill.fee_aud)
                terminal = (
                    initial - _units(entry.notional_aud) + _units(exit_fill.notional_aud) - fees
                )
    pnl = None if terminal is None else terminal - initial
    receipt = _hash({
        "schema": "synthetic-research-baseline-v1",
        "plan_sha256": plan.sha256,
        "bar_series_sha256": verified.provenance_sha256,
        "as_of": _time(verified.as_of),
        "status": status.value,
        "no_trade_terminal_units": initial,
        "long_terminal_units": terminal,
        "long_pnl_units": pnl,
        "long_fee_units": fees,
        "fills": [
            [fill.side, _time(fill.scheduled_at), fill.source_sequence, _time(fill.source_at),
             _time(fill.observed_at), _units(fill.quantity_base), _units(fill.market_price_aud),
             _units(fill.execution_price_aud), _units(fill.notional_aud), _units(fill.fee_aud)]
            for fill in fills
        ],
    })
    return BaselineResult(
        status, plan.sha256, verified.provenance_sha256, verified.as_of,
        _decimal(initial), _decimal(0),
        None if terminal is None else _decimal(terminal),
        None if pnl is None else _decimal(pnl),
        None if fees is None else _decimal(fees),
        fills, receipt,
    )
