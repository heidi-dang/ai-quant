"""Synthetic spot mark and FX evidence with conservative outward rounding.

No price is obtained from acquisition cost, a live source, or a model.
Explicit lower/upper marks and FX rates are caller-supplied fixture evidence,
not licensed market data or authenticated valuation authority. A verified
matching FX record is required before a non-AUD quote has any AUD assessment.
Liabilities are reported separately from asset values so accounting can
deduct them exactly once. This is not approval, risk certification or advice.
"""

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_ASSET = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}")
_CURRENCY = re.compile(r"[A-Z][A-Z0-9]{1,15}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_FIXTURE_PREFIX = "fixture-"
_MAX_AGE = timedelta(seconds=60)
_SCALE = 8
_FACTOR = 10**_SCALE
_MAX_UNITS = 10**12 * _FACTOR


class ValuationVerificationError(ValueError):
    """Current matching synthetic valuation evidence is unavailable."""


class InstrumentForm(Enum):
    LINEAR_SPOT = "linear_spot"
    LINEAR_DERIVATIVE = "linear_derivative"
    INVERSE = "inverse"
    QUANTO = "quanto"


class FxDirection(Enum):
    AUD_PER_QUOTE = "aud_per_quote"
    QUOTE_PER_AUD = "quote_per_aud"


class ValuationMode(Enum):
    QUOTE_RESEARCH_ONLY = "quote_research_only"
    PAPER_AUD_ASSESSMENT = "paper_aud_assessment"


class ValuationReason(Enum):
    FX_REQUIRED = "fx_required"
    FX_UNVERIFIED = "fx_unverified"


def _schema(value: int) -> None:
    if type(value) is not int or value != 1:
        raise ValueError("Unsupported valuation schema version")


def _scope(scope: Scope) -> None:
    if type(scope) is not Scope or scope.environment is not Environment.PAPER:
        raise ValueError("Only explicit paper fixture scope is supported")


def _fixture_identity(value: str) -> None:
    if (type(value) is not str or _IDENTIFIER.fullmatch(value) is None
            or not value.startswith(_FIXTURE_PREFIX) or value == _FIXTURE_PREFIX):
        raise ValueError("Expected an explicit synthetic fixture identity")


def _currency(value: str) -> None:
    if type(value) is not str or _CURRENCY.fullmatch(value) is None:
        raise ValueError("An explicit uppercase quote currency unit is required")


def _market(venue: str, base: str, quote: str, form: InstrumentForm) -> None:
    _fixture_identity(venue)
    _currency(quote)
    if type(base) is not str or _ASSET.fullmatch(base) is None or base == quote:
        raise ValueError("Distinct base asset and quote currency required")
    if type(form) is not InstrumentForm:
        raise TypeError("Explicit instrument form required")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("A lowercase SHA-256 digest is required")


def _haircut(value: Decimal) -> None:
    validate_decimal(value)
    if value > 100:
        raise ValueError("Haircut percentage must be between zero and 100")


def _window(observed_at: datetime, expires_at: datetime) -> tuple[datetime, datetime]:
    observed, expiry = utc_time(observed_at), utc_time(expires_at)
    if expiry <= observed:
        raise ValueError("Valuation evidence expiry must follow observation")
    return observed, expiry


def _fresh(observed_at: datetime, checked: datetime) -> bool:
    return timedelta(0) <= checked - observed_at <= _MAX_AGE


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _record_hash(kind: str, record: object) -> str:
    body = {"kind": kind}
    for field in fields(record):
        value = getattr(record, field.name)
        if type(value) is Scope:
            value = _scope_wire(value)
        elif type(value) in (InstrumentForm, FxDirection):
            value = value.value
        body[field.name] = value
    return canonical_hash(body)


@dataclass(frozen=True, slots=True)
class ValuationRequest:
    """Quantity and separately observed unpaid liabilities in the quote unit.

    All liability fields are absent together when unknown. A known zero
    liability still needs an explicit observation and evidence identity.
    No acquisition-cost or inferred collateral value is accepted.
    """

    schema_version: int
    scope: Scope
    venue: str
    base: str
    quote: str
    form: InstrumentForm
    quantity: Decimal
    unpaid_liability_quote: Decimal | None
    liability_observed_at: datetime | None
    liability_evidence_sha256: str | None

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _scope(self.scope)
        _market(self.venue, self.base, self.quote, self.form)
        validate_decimal(self.quantity, positive=True)
        if self.unpaid_liability_quote is None:
            if self.liability_observed_at is not None or self.liability_evidence_sha256 is not None:
                raise ValueError("Unknown liability must not carry contradictory evidence")
        else:
            validate_decimal(self.unpaid_liability_quote)
            _digest(self.liability_evidence_sha256)
            object.__setattr__(self, "liability_observed_at", utc_time(self.liability_observed_at))

    @property
    def sha256(self) -> str:
        return _record_hash("paper_valuation_request", self)


@dataclass(frozen=True, slots=True)
class PaperMarkEvidence:
    """Lower and upper quote units per base unit, with an asset-value haircut."""

    schema_version: int
    scope: Scope
    venue: str
    base: str
    quote: str
    form: InstrumentForm
    lower_price_quote: Decimal
    upper_price_quote: Decimal
    haircut_pct: Decimal
    observed_at: datetime
    expires_at: datetime
    evidence_sha256: str
    verified: bool

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _scope(self.scope)
        _market(self.venue, self.base, self.quote, self.form)
        validate_decimal(self.lower_price_quote)
        validate_decimal(self.upper_price_quote, positive=True)
        if self.lower_price_quote > self.upper_price_quote:
            raise ValueError("Conservative mark interval is reversed")
        _haircut(self.haircut_pct)
        observed, expiry = _window(self.observed_at, self.expires_at)
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "expires_at", expiry)
        _digest(self.evidence_sha256)
        if type(self.verified) is not bool:
            raise TypeError("Explicit synthetic mark verification status required")

    @property
    def sha256(self) -> str:
        return _record_hash("paper_mark_evidence", self)


@dataclass(frozen=True, slots=True)
class FxEvidence:
    """Explicit rate interval and direction for one non-AUD quote unit.

    AUD_PER_QUOTE means AUD units per quote unit. QUOTE_PER_AUD means
    quote units per AUD; inversion swaps the interval's lower/upper endpoints.
    A quote token such as USDT is never equated to a different unit such as USD.
    """

    schema_version: int
    scope: Scope
    source_id: str
    quote_currency: str
    direction: FxDirection
    lower_rate: Decimal
    upper_rate: Decimal
    haircut_pct: Decimal
    observed_at: datetime
    expires_at: datetime
    evidence_sha256: str
    verified: bool

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _scope(self.scope)
        _fixture_identity(self.source_id)
        _currency(self.quote_currency)
        if self.quote_currency == "AUD":
            raise ValueError("AUD does not require synthetic FX conversion")
        if type(self.direction) is not FxDirection:
            raise TypeError("Explicit FX rate direction required")
        validate_decimal(self.lower_rate, positive=True)
        validate_decimal(self.upper_rate, positive=True)
        if self.lower_rate > self.upper_rate:
            raise ValueError("FX rate interval is reversed")
        _haircut(self.haircut_pct)
        observed, expiry = _window(self.observed_at, self.expires_at)
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "expires_at", expiry)
        _digest(self.evidence_sha256)
        if type(self.verified) is not bool:
            raise TypeError("Explicit synthetic FX verification status required")

    @property
    def sha256(self) -> str:
        return _record_hash("paper_fx_evidence", self)


@dataclass(frozen=True, slots=True)
class ValuationAssessment:
    """A non-binding synthetic mark; no approval or portfolio equity is inferred.

    observed_at preserves the oldest contributing observation; checked_at is
    never a refreshed market timestamp. Reuse also requires the sixty-second
    observation bound and the earliest explicit expiry to remain valid.
    """

    scope: Scope
    mode: ValuationMode
    reason: ValuationReason | None
    quote_currency: str
    conservative_asset_value_quote: Decimal
    gross_notional_quote: Decimal
    unpaid_liability_quote: Decimal
    conservative_asset_value_aud: Decimal | None
    gross_notional_aud: Decimal | None
    liability_aud_upper: Decimal | None
    observed_at: datetime
    expires_at: datetime
    checked_at: datetime
    valuation_digest: str

    @property
    def aud_assessed(self) -> bool:
        return self.mode is ValuationMode.PAPER_AUD_ASSESSMENT


def _retained_fraction(haircut_pct: Decimal) -> Fraction:
    return (Fraction(100) - Fraction(haircut_pct)) / 100


def _outward(value: Fraction, *, upward: bool) -> Decimal:
    """Round once, at the eight-place output boundary, in the safe direction."""
    scaled = value * _FACTOR
    units, remainder = divmod(scaled.numerator, scaled.denominator)
    if upward and remainder:
        units += 1
    if units < 0 or units > _MAX_UNITS:
        raise ValuationVerificationError("Valuation exceeds bounded paper amount")
    whole, fractional = divmod(units, _FACTOR)
    return Decimal(f"{whole}.{fractional:08d}")


def _aud_per_quote(fx: FxEvidence) -> tuple[Fraction, Fraction]:
    lower, upper = Fraction(fx.lower_rate), Fraction(fx.upper_rate)
    if fx.direction is FxDirection.QUOTE_PER_AUD:
        return 1 / upper, 1 / lower
    return lower, upper


def assess_valuation(request: ValuationRequest, mark: PaperMarkEvidence, *,
                     expected_mark_digest: str, now: datetime,
                     fx: FxEvidence | None = None,
                     expected_fx_digest: str | None = None) -> ValuationAssessment:
    """Verify and assess one held-quantity synthetic long-spot mark.

    Lower asset valuation applies both independent haircuts and rounds down.
    Gross upper exposure and unpaid liabilities use upper prices/rates and
    round up. The exact rational inputs are converted without intermediate
    quote rounding or reliance on ambient decimal precision. The consumer
    must independently authenticate evidence, verify scope completeness, and
    deduct unpaid liabilities once rather than reuse a net asset mark.
    """
    if type(request) is not ValuationRequest or type(mark) is not PaperMarkEvidence:
        raise TypeError("Validated synthetic valuation request and mark required")
    if fx is not None and type(fx) is not FxEvidence:
        raise TypeError("Validated synthetic FX evidence required")
    checked = utc_time(now)
    _digest(expected_mark_digest)
    if (request.form is not InstrumentForm.LINEAR_SPOT
            or mark.form is not InstrumentForm.LINEAR_SPOT):
        raise ValuationVerificationError("Inverse, quanto and derivative valuations are unsupported")
    if ((request.scope, request.venue, request.base, request.quote, request.form)
            != (mark.scope, mark.venue, mark.base, mark.quote, mark.form)
            or not hmac.compare_digest(mark.sha256, expected_mark_digest)):
        raise ValuationVerificationError("Mark scope, venue, units, product or digest mismatch")
    if (not mark.verified or not _fresh(mark.observed_at, checked) or checked >= mark.expires_at):
        raise ValuationVerificationError("Synthetic mark is unknown, stale or expired")
    if (request.unpaid_liability_quote is None or request.liability_observed_at is None
            or not _fresh(request.liability_observed_at, checked)):
        raise ValuationVerificationError("Unpaid liability evidence is unknown or stale")

    qty = Fraction(request.quantity)
    lower_quote = qty * Fraction(mark.lower_price_quote) * _retained_fraction(mark.haircut_pct)
    upper_quote = qty * Fraction(mark.upper_price_quote)
    liability_quote = Fraction(request.unpaid_liability_quote)
    quote_lower = _outward(lower_quote, upward=False)
    quote_upper = _outward(upper_quote, upward=True)

    mode = ValuationMode.QUOTE_RESEARCH_ONLY
    reason = None
    lower_aud = upper_aud = liability_aud = None
    if request.quote == "AUD":
        if fx is not None or expected_fx_digest is not None:
            raise ValuationVerificationError("Unexpected FX supplied for AUD quote")
        mode = ValuationMode.PAPER_AUD_ASSESSMENT
        lower_aud, upper_aud = quote_lower, quote_upper
        liability_aud = _outward(liability_quote, upward=True)
    elif fx is None:
        if expected_fx_digest is not None:
            raise ValuationVerificationError("Expected FX record is unavailable")
        reason = ValuationReason.FX_REQUIRED
    else:
        if expected_fx_digest is None:
            raise ValuationVerificationError("An independently pinned FX digest is required")
        _digest(expected_fx_digest)
        if (fx.scope != request.scope or fx.quote_currency != request.quote
                or not hmac.compare_digest(fx.sha256, expected_fx_digest)):
            raise ValuationVerificationError("FX scope, quote unit or evidence digest mismatch")
        if not _fresh(fx.observed_at, checked) or checked >= fx.expires_at:
            raise ValuationVerificationError("FX evidence is stale or expired")
        if not fx.verified:
            reason = ValuationReason.FX_UNVERIFIED
        else:
            rate_lower, rate_upper = _aud_per_quote(fx)
            lower_aud = _outward(lower_quote * rate_lower * _retained_fraction(fx.haircut_pct),
                                 upward=False)
            upper_aud = _outward(upper_quote * rate_upper, upward=True)
            liability_aud = _outward(liability_quote * rate_upper, upward=True)
            mode = ValuationMode.PAPER_AUD_ASSESSMENT

    observations = (mark.observed_at, request.liability_observed_at)
    expiries = (mark.expires_at,)
    if fx is not None:
        observations += (fx.observed_at,)
        expiries += (fx.expires_at,)
    observed, expiry = min(observations), min(expiries)
    digest = canonical_hash({
        "schema_version": 1, "kind": "paper_valuation_assessment",
        "request_sha256": request.sha256, "mark_sha256": mark.sha256,
        "fx_sha256": fx.sha256 if fx is not None else None, "checked_at": checked,
        "observed_at": observed, "expires_at": expiry,
        "mode": mode.value, "reason": reason.value if reason is not None else None,
        "rounding_scale": _SCALE, "quote_currency": request.quote,
        "conservative_asset_value_quote": quote_lower, "gross_notional_quote": quote_upper,
        "unpaid_liability_quote": request.unpaid_liability_quote,
        "conservative_asset_value_aud": lower_aud, "gross_notional_aud": upper_aud,
        "liability_aud_upper": liability_aud,
    })
    return ValuationAssessment(request.scope, mode, reason, request.quote, quote_lower, quote_upper,
                               request.unpaid_liability_quote, lower_aud, upper_aud,
                               liability_aud, observed, expiry, checked, digest)
