"""Exact, bounded domain values for the first paper-only milestone."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
import re

_ZERO = Decimal(0)
_MAX_VALUE = Decimal("1000000000000")
_MAX_SCALE = 8
_VALUE = re.compile(r"(?:0|[1-9][0-9]{0,12})(?:\.[0-9]{1,8})?")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_AUD_SPOT = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/AUD")


def validate_decimal(value: Decimal, *, positive: bool = False) -> Decimal:
    if type(value) is not Decimal:
        raise TypeError("Financial values must be Decimal instances")
    if not value.is_finite() or value.is_signed() or value > _MAX_VALUE:
        raise ValueError("Financial value is outside the supported nonnegative range")
    if not -_MAX_SCALE <= value.as_tuple().exponent <= 12:
        raise ValueError("Financial inputs support at most eight decimal places")
    if positive and value <= _ZERO:
        raise ValueError("Financial value must be positive")
    return value


def exact_decimal(value: str) -> Decimal:
    """Parse a bounded fixed-point string without a binary float conversion."""
    if type(value) is not str:
        raise TypeError("Supply financial values as fixed-point strings")
    if _VALUE.fullmatch(value) is None:
        raise ValueError("Invalid fixed-point financial value")
    return validate_decimal(Decimal(value))


def utc_time(value: datetime) -> datetime:
    if type(value) is not datetime or value.utcoffset() != timedelta(0):
        raise ValueError("An aware UTC timestamp is required")
    return value.replace(tzinfo=timezone.utc, fold=0)


class Environment(Enum):
    HISTORICAL = "historical"
    PAPER = "paper"
    DEMO = "demo"
    SUPERVISED_LIVE = "supervised_live"
    AUTONOMOUS_LIVE = "autonomous_live"


@dataclass(frozen=True, slots=True)
class Scope:
    sleeve: str
    environment: Environment

    def __post_init__(self) -> None:
        if type(self.sleeve) is not str or _IDENTIFIER.fullmatch(self.sleeve) is None:
            raise ValueError("Invalid sleeve identifier")
        if type(self.environment) is not Environment:
            raise TypeError("An explicit Environment is required")


@dataclass(frozen=True, slots=True)
class Mandate:
    min_win_probability: Decimal
    capital_aud: Decimal
    max_notional_pct: Decimal
    max_loss_pct: Decimal

    def __post_init__(self) -> None:
        validate_decimal(self.min_win_probability)
        validate_decimal(self.capital_aud, positive=True)
        for value in (self.max_notional_pct, self.max_loss_pct):
            validate_decimal(value, positive=True)
            if value > 100:
                raise ValueError("Percentage cannot exceed 100")
        if self.min_win_probability > 1:
            raise ValueError("Probability must be in the range [0, 1]")

    @classmethod
    def from_strings(cls, probability: str, capital: str, notional_pct: str,
                     loss_pct: str) -> "Mandate":
        return cls(*(exact_decimal(v) for v in (probability, capital, notional_pct, loss_pct)))


@dataclass(frozen=True, slots=True)
class FinancialSnapshot:
    scope: Scope
    equity_aud: Decimal
    available_cash_aud: Decimal
    committed_capital_aud: Decimal
    open_planned_risk_aud: Decimal
    observed_at: datetime
    reconciled: bool
    unknown_commitments: bool

    def __post_init__(self) -> None:
        if type(self.scope) is not Scope:
            raise TypeError("Invalid scope")
        for value in (self.equity_aud, self.available_cash_aud,
                      self.committed_capital_aud, self.open_planned_risk_aud):
            validate_decimal(value)
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))
        if type(self.reconciled) is not bool or type(self.unknown_commitments) is not bool:
            raise TypeError("Reconciliation flags must be boolean")


@dataclass(frozen=True, slots=True)
class SpotProposal:
    """A synthetic, AUD-quoted long spot candidate, not an exchange order."""

    proposal_id: str
    position_group_id: str
    scope: Scope
    symbol: str
    quantity: Decimal
    entry_price_aud: Decimal
    stop_price_aud: Decimal
    cost_buffer_aud: Decimal
    win_probability: Decimal
    observed_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        for identity in (self.proposal_id, self.position_group_id):
            if type(identity) is not str or _IDENTIFIER.fullmatch(identity) is None:
                raise ValueError("Invalid proposal or position identifier")
        if type(self.scope) is not Scope:
            raise TypeError("Invalid proposal scope")
        if type(self.symbol) is not str or _AUD_SPOT.fullmatch(self.symbol) is None:
            raise ValueError("Only AUD-quoted synthetic spot instruments are supported")
        if self.symbol.split("/")[0] == "AUD":
            raise ValueError("Base and quote must differ")
        for value in (self.quantity, self.entry_price_aud, self.stop_price_aud):
            validate_decimal(value, positive=True)
        validate_decimal(self.cost_buffer_aud)
        validate_decimal(self.win_probability)
        if self.win_probability > 1:
            raise ValueError("Probability must be in the range [0, 1]")
        if self.stop_price_aud >= self.entry_price_aud:
            raise ValueError("A long spot stop must be below the entry price")
        if self.cost_buffer_aud == 0:
            raise ValueError("An explicit positive cost buffer is required")
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))
        object.__setattr__(self, "expires_at", utc_time(self.expires_at))
        if self.expires_at <= self.observed_at:
            raise ValueError("Proposal expiration must follow observation")
