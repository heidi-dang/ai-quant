"""Entirely fictional OKX-shaped normalization fixtures, not a provider API.

The field names are synthetic teaching shapes; they establish no actual OKX
wire behavior, regional entity mapping, contract specification, credentials,
licensing, endpoint or product eligibility. NORTH/SOUTH and ZZ are invented
fixture labels. Spot trade rows are validated with the existing offline
replay contract; perpetual contract and signed funding rows are inert
metadata, not order sizing, margin, funding payment or valuation inputs.
No request, exchange account or financial action is present.
The source and receipt digests bind fixture content and scope; they do not
authenticate a publisher or establish provider provenance.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
import hmac
import re

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import exact_decimal, utc_time, validate_decimal
from ai_quant.market_data import ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, SourceScope,
    evaluate_source_rights,
)

_SHA = re.compile(r"[a-f0-9]{64}")
_INTEGER = re.compile(r"(?:0|[1-9][0-9]{0,18})")
_MILLIS = re.compile(r"(?:0|[1-9][0-9]{0,14})")
_ASSET = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,15}")
_RATE = re.compile(r"-?(?:0|1)(?:\.[0-9]{1,16})?")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MAX_SEQUENCE = 2**63-1
_MAX_MILLIS = 253402300799999
_MAX_ROWS = 1000
_MAX_AGE = timedelta(days=1)
_ENVELOPE = {"code", "msg", "origin", "region", "source_id", "entity", "instrument", "data"}
_INSTRUMENT = {"instType", "instId", "baseCcy", "quoteCcy", "settleCcy", "ctType", "ctVal",
               "ctMult", "ctValCcy", "tickSz", "lotSz", "pxPrecision", "qtyPrecision",
               "minSz", "maxSz", "minNotional"}
_TRADE = {"seqId", "instId", "ts", "px", "sz"}
_FUNDING = {"seqId", "instId", "fundingTime", "nextFundingTime", "fundingRate"}


def _digest(value: str) -> None:
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 fixture pin required")


def _fields(value: object, expected: set[str]) -> None:
    if type(value) is not dict or set(value) != expected:
        raise ValueError("Unexpected fictional fixture wire schema")


def _sequence(value: int) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_SEQUENCE:
        raise ValueError("Explicit bounded integer sequence required")
    return value


def _wire_sequence(value: str) -> int:
    if type(value) is not str or _INTEGER.fullmatch(value) is None:
        raise ValueError("Canonical explicit fixture sequence string required")
    return _sequence(int(value))


def _timestamp(value: str) -> datetime:
    if type(value) is not str or _MILLIS.fullmatch(value) is None:
        raise ValueError("Canonical epoch millisecond string required")
    millis = int(value)
    if millis > _MAX_MILLIS:
        raise ValueError("Fixture timestamp outside finite UTC range")
    return _EPOCH + timedelta(milliseconds=millis)


def _positive(value: str) -> Decimal:
    return validate_decimal(exact_decimal(value), positive=True)


def _rate(value: str) -> Decimal:
    if type(value) is not str or _RATE.fullmatch(value) is None:
        raise ValueError("Exact signed fractional funding rate required")
    rate = Decimal(value)
    if not -1 <= rate <= 1 or (rate.is_zero() and rate.is_signed()):
        raise ValueError("Funding rate outside bounded fixture range or ambiguous signed zero")
    return rate


def _units(value: Decimal) -> int:
    """Whole 1e-8 units for already validated fixture lattice values."""
    _, digits, exponent = value.as_tuple()
    coefficient = 0
    for digit in digits:
        coefficient = coefficient*10+digit
    return coefficient*10**(8+exponent)


def _precision(value: int) -> int:
    if type(value) is not int or not 0 <= value <= 8:
        raise ValueError("Explicit exact fixture precision required")
    return value


def _micros(value: timedelta) -> int:
    return value // timedelta(microseconds=1)


class FixtureRegion(Enum):
    NORTH = "north"
    SOUTH = "south"


@dataclass(frozen=True, slots=True)
class FixtureContext:
    region: FixtureRegion
    source_scope: SourceScope
    instrument_id: str

    def __post_init__(self) -> None:
        if type(self.region) is not FixtureRegion or type(self.source_scope) is not SourceScope:
            raise TypeError("Explicit fictional region and source scope required")
        scope = self.source_scope
        prefix = "fixture-okx-"+self.region.value
        if (scope.origin is not SourceOrigin.SYNTHETIC or scope.jurisdiction != "ZZ"
                or scope.venue_entity != prefix or not scope.source_id.startswith(prefix+"-")
                or scope.source_id == prefix+"-"
                or scope.product not in (MarketProduct.SPOT, MarketProduct.PERPETUAL)):
            raise ValueError("Only an exact invented region/entity/product source scope is supported")
        suffix = "-AUD" if scope.product is MarketProduct.SPOT else "-AUD-SWAP"
        if (type(self.instrument_id) is not str or not self.instrument_id.endswith(suffix)
                or _ASSET.fullmatch(self.instrument_id[:-len(suffix)]) is None
                or self.instrument_id[:-len(suffix)] == "AUD"):
            raise ValueError("Explicit fictitious AUD-quoted instrument identity required")

    @property
    def synthetic_venue(self) -> str:
        return "synthetic-okx-"+self.region.value

    @property
    def base(self) -> str:
        return self.instrument_id[:-4] if self.source_scope.product is MarketProduct.SPOT else self.instrument_id[:-9]

    def to_dict(self) -> dict:
        return {"region": self.region.value, "source_scope": self.source_scope.to_dict(),
                "instrument_id": self.instrument_id}


@dataclass(frozen=True, slots=True)
class ContractMetadata:
    """Inert contract description; quantity lattice is in hypothetical contracts."""

    instrument_id: str
    contract_type: str
    base: str
    quote: str
    settlement: str
    contract_value_currency: str
    contract_value: Decimal
    multiplier: Decimal
    price_precision: int
    quantity_precision: int
    tick_size: Decimal
    lot_size: Decimal
    min_quantity: Decimal
    max_quantity: Decimal
    min_reference_notional: Decimal

    def __post_init__(self) -> None:
        if (type(self.base) is not str or _ASSET.fullmatch(self.base) is None or self.base=="AUD"
                or self.quote!="AUD" or self.instrument_id!=self.base+"-AUD-SWAP"):
            raise ValueError("Invalid inert contract identity")
        if self.contract_type=="linear":
            expected=("AUD",self.base)
        elif self.contract_type=="inverse":
            expected=(self.base,"AUD")
        else:
            raise ValueError("Explicit linear or inverse fixture metadata required")
        if (self.settlement,self.contract_value_currency)!=expected:
            raise ValueError("Contract settlement/value currency mismatch")
        for value in (self.contract_value,self.multiplier,self.tick_size,self.lot_size,
                      self.min_quantity,self.max_quantity,self.min_reference_notional):
            validate_decimal(value,positive=True)
        px_precision,qty_precision=_precision(self.price_precision),_precision(self.quantity_precision)
        if (_units(self.tick_size)%10**(8-px_precision) or _units(self.lot_size)%10**(8-qty_precision)
                or _units(self.min_quantity)%_units(self.lot_size)
                or _units(self.max_quantity)%_units(self.lot_size) or self.max_quantity<self.min_quantity):
            raise ValueError("Invalid inert contract tick, lot or quantity lattice")

    def to_dict(self) -> dict:
        return {"instrument_id": self.instrument_id, "contract_type": self.contract_type,
                "base": self.base, "quote": self.quote, "settlement": self.settlement,
                "contract_value_currency": self.contract_value_currency,
                "contract_value": format(self.contract_value,"f"), "multiplier": format(self.multiplier,"f"),
                "price_precision": self.price_precision, "quantity_precision": self.quantity_precision,
                "tick_size": format(self.tick_size,"f"), "lot_size": format(self.lot_size,"f"),
                "min_quantity": format(self.min_quantity,"f"), "max_quantity": format(self.max_quantity,"f"),
                "min_reference_notional": format(self.min_reference_notional,"f")}


def _instrument(context: FixtureContext, raw: dict) -> SpotInstrument | ContractMetadata:
    _fields(raw, _INSTRUMENT)
    spot = context.source_scope.product is MarketProduct.SPOT
    if (raw["instType"] != ("SPOT" if spot else "SWAP") or raw["instId"] != context.instrument_id
            or raw["baseCcy"] != context.base or raw["quoteCcy"] != "AUD"):
        raise ValueError("Fixture instrument identity and product mismatch")
    tick, lot, minimum, maximum, notional, value, multiplier = (
        _positive(raw[name]) for name in ("tickSz","lotSz","minSz","maxSz","minNotional","ctVal","ctMult"))
    px_precision, qty_precision = _precision(raw["pxPrecision"]), _precision(raw["qtyPrecision"])
    if spot:
        if (raw["ctType"] != "none" or raw["settleCcy"] != "AUD" or raw["ctValCcy"] != context.base
                or value != 1 or multiplier != 1):
            raise ValueError("Explicit spot unit metadata mismatch")
        return SpotInstrument(context.synthetic_venue,context.base,"AUD",px_precision,qty_precision,
                              tick,lot,minimum,maximum,notional)
    return ContractMetadata(context.instrument_id,raw["ctType"],context.base,"AUD",
        raw["settleCcy"],raw["ctValCcy"],value,multiplier,px_precision,qty_precision,
        tick,lot,minimum,maximum,notional)


@dataclass(frozen=True, slots=True)
class FundingMetadata:
    sequence: int
    funding_at: datetime
    next_funding_at: datetime
    rate: Decimal

    def __post_init__(self) -> None:
        _sequence(self.sequence)
        funding,next_funding=map(utc_time,(self.funding_at,self.next_funding_at))
        if not timedelta(0)<next_funding-funding<=_MAX_AGE:
            raise ValueError("Invalid inert funding interval")
        object.__setattr__(self,"funding_at",funding)
        object.__setattr__(self,"next_funding_at",next_funding)
        if type(self.rate) is not Decimal:
            raise TypeError("Exact funding rate Decimal required")
        # Bound the Decimal representation before formatting, including direct
        # typed construction with huge exponents or nonfinite values.
        if (not self.rate.is_finite() or not -16<=self.rate.as_tuple().exponent<=0
                or len(self.rate.as_tuple().digits)>17):
            raise ValueError("Invalid bounded inert funding rate")
        _rate(format(self.rate,"f"))

    def to_dict(self) -> dict:
        return {"sequence": self.sequence, "funding_at": self.funding_at,
                "next_funding_at": self.next_funding_at, "rate": format(self.rate,"f")}


@dataclass(frozen=True, slots=True, init=False)
class NormalizedFixture:
    context: FixtureContext
    spot_instrument: SpotInstrument | None
    contract: ContractMetadata | None
    trades: tuple[SyntheticTrade, ...]
    funding: tuple[FundingMetadata, ...]
    payload_digest: str
    rights_digest: str
    observed_at: datetime
    as_of: datetime
    checked_at: datetime
    first_sequence: int
    last_sequence: int
    max_source_age: timedelta
    max_observation_delay: timedelta
    spot_replay_digest: str | None
    _receipt_digest: str
    fixture_only: bool = field(default=True, init=False)
    execution_supported: bool = field(default=False, init=False)
    regional_qualification: bool = field(default=False, init=False)

    def __init__(self) -> None:
        raise TypeError("Normalized fixtures must be constructed by the pinned verifier")

    @property
    def digest(self) -> str:
        return self._receipt_digest


def _receipt_hash(context: FixtureContext, spot_instrument: SpotInstrument | None,
                  contract: ContractMetadata | None, trades: tuple[SyntheticTrade, ...],
                  funding: tuple[FundingMetadata, ...], payload_digest: str, rights_digest: str,
                  observed: datetime, cutoff: datetime, checked: datetime, first: int, last: int,
                  max_source_age: timedelta, max_observation_delay: timedelta,
                  replay_digest: str | None) -> str:
    return canonical_hash({"schema_version":1,"kind":"fictional-okx-shaped-fixture-receipt",
        "context":context.to_dict(), "payload_digest":payload_digest, "rights_digest":rights_digest,
        "observed_at":observed,"as_of":cutoff,"checked_at":checked,
        "first_sequence":first,"last_sequence":last,
        "max_source_age_us":_micros(max_source_age),"max_observation_delay_us":_micros(max_observation_delay),
        "spot_instrument":spot_instrument.to_dict() if spot_instrument is not None else None,
        "contract":contract.to_dict() if contract is not None else None,
        "spot_replay_digest":replay_digest,
        "trades":[[[t.stream.dataset_id,t.stream.venue,t.stream.instrument],
                   t.sequence,t.source_at,t.observed_at,format(t.price,"f"),format(t.quantity,"f")]
                  for t in trades],
        "funding":[row.to_dict() for row in funding],
        "fixture_only":True,"execution_supported":False,"regional_qualification":False})


def _prepare_fixture(payload: dict, *, context: FixtureContext, rights_request: RightsRequest,
                     current_rights: RightsRecord | None, expected_rights_digest: str,
                     expected_payload_digest: str, observed_at: datetime, as_of: datetime,
                     checked_at: datetime, first_sequence: int, last_sequence: int,
                     max_source_age: timedelta, max_observation_delay: timedelta):
    """Validate all source, rights, normalization and replay evidence."""
    if type(context) is not FixtureContext or type(rights_request) is not RightsRequest:
        raise TypeError("Explicit fixture context and research rights request required")
    _digest(expected_rights_digest)
    _digest(expected_payload_digest)
    observed, cutoff, checked = map(utc_time,(observed_at,as_of,checked_at))
    if not observed <= cutoff <= checked:
        raise ValueError("Fixture observation, cutoff and rights chronology disagree")
    if rights_request.scope != context.source_scope or rights_request.purpose is not DataPurpose.INTERNAL_RESEARCH:
        raise ValueError("Fixture does not match explicit internal research rights")
    decision = evaluate_source_rights(rights_request,current_rights,checked_at=checked)
    if not decision.allowed or not hmac.compare_digest(decision.record_sha256,expected_rights_digest):
        raise ValueError("Current independently pinned synthetic rights are unavailable")
    for limit in (max_source_age,max_observation_delay):
        if type(limit) is not timedelta or not timedelta(0)<limit<=_MAX_AGE:
            raise ValueError("Explicit positive bounded fixture freshness parameters required")
    first,last = _sequence(first_sequence),_sequence(last_sequence)
    if not 0<last-first+1<=_MAX_ROWS:
        raise ValueError("Invalid bounded inclusive sequence range")
    _fields(payload,_ENVELOPE)
    if (payload["code"] != "0" or payload["msg"] != "" or payload["origin"] != "synthetic"
            or payload["region"] != context.region.value
            or payload["source_id"] != context.source_scope.source_id
            or payload["entity"] != context.source_scope.venue_entity):
        raise ValueError("Fixture envelope warning, origin, source or regional mismatch")
    metadata = _instrument(context,payload["instrument"])
    rows = payload["data"]
    if type(rows) is not list or len(rows)!=last-first+1:
        raise ValueError("Fixture sequence range is incomplete or contains extras")
    spot = type(metadata) is SpotInstrument
    trades = []
    funding = []
    previous_funding = None
    for index,row in enumerate(rows):
        _fields(row,_TRADE if spot else _FUNDING)
        sequence = _wire_sequence(row["seqId"])
        if sequence!=first+index or row["instId"]!=context.instrument_id:
            raise ValueError("Fixture row identity or exact sequence mismatch")
        if spot:
            source = _timestamp(row["ts"])
            price,quantity = _positive(row["px"]),_positive(row["sz"])
            metadata.validate_fill_price_quantity(price,quantity)
            trades.append(SyntheticTrade(SyntheticStream(context.source_scope.source_id,context.synthetic_venue,
                metadata.symbol),sequence,source,observed,price,quantity))
        else:
            source,next_time = _timestamp(row["fundingTime"]),_timestamp(row["nextFundingTime"])
            if (not timedelta(0)<next_time-source<=_MAX_AGE or not source<=observed
                    or observed-source>max_observation_delay
                    or (previous_funding is not None and source!=previous_funding)):
                raise ValueError("Funding metadata interval, observation or chronology mismatch")
            previous_funding = next_time
            funding.append(FundingMetadata(sequence,source,next_time,_rate(row["fundingRate"])))
    replay_digest = None
    if spot:
        replay = replay_trades(trades[0].stream,tuple(trades),first_sequence=first,last_sequence=last,
            as_of=cutoff,policy=ReplayPolicy(max_observation_delay,max_source_age))
        replay_digest = replay.provenance_sha256
    elif cutoff-funding[-1].funding_at>max_source_age or cutoff>=funding[-1].next_funding_at:
        raise ValueError("Latest fixture funding metadata is stale")
    payload_digest = canonical_hash(payload)
    if not hmac.compare_digest(payload_digest,expected_payload_digest):
        raise ValueError("Fictional payload differs from its independent digest pin")
    return (metadata,tuple(trades),tuple(funding),payload_digest,expected_rights_digest,
            observed,cutoff,checked,first,last,max_source_age,max_observation_delay,replay_digest)


def fixture_receipt_digest(payload: dict, *, context: FixtureContext, rights_request: RightsRequest,
                           current_rights: RightsRecord | None, expected_rights_digest: str,
                           expected_payload_digest: str, observed_at: datetime, as_of: datetime,
                           checked_at: datetime, first_sequence: int, last_sequence: int,
                           max_source_age: timedelta, max_observation_delay: timedelta) -> str:
    """Compute the exact complete-receipt pin after validating all input evidence.

    observed_at is fictional local observation time, as_of is the
    historical cutoff, and checked_at is the separate current rights time.
    Funding next-time is a declared metadata interval, not a future payment.
    The digest binds content and scope, not source authenticity.
    """
    prepared = _prepare_fixture(payload,context=context,rights_request=rights_request,
        current_rights=current_rights,expected_rights_digest=expected_rights_digest,
        expected_payload_digest=expected_payload_digest,observed_at=observed_at,as_of=as_of,
        checked_at=checked_at,first_sequence=first_sequence,last_sequence=last_sequence,
        max_source_age=max_source_age,max_observation_delay=max_observation_delay)
    metadata,trades,funding,payload_pin,rights_pin,observed,cutoff,checked,first,last,age,delay,replay_digest=prepared
    return _receipt_hash(context,metadata if type(metadata) is SpotInstrument else None,
        None if type(metadata) is SpotInstrument else metadata,trades,funding,payload_pin,rights_pin,
        observed,cutoff,checked,first,last,age,delay,replay_digest)


def normalize_fixture(payload: dict, *, context: FixtureContext, rights_request: RightsRequest,
                      current_rights: RightsRecord | None, expected_rights_digest: str,
                      expected_payload_digest: str, expected_receipt_digest: str,
                      observed_at: datetime, as_of: datetime, checked_at: datetime,
                      first_sequence: int, last_sequence: int, max_source_age: timedelta,
                      max_observation_delay: timedelta) -> NormalizedFixture:
    """Normalize one complete, independently pinned, bounded synthetic page."""
    _digest(expected_receipt_digest)
    prepared = _prepare_fixture(payload,context=context,rights_request=rights_request,
        current_rights=current_rights,expected_rights_digest=expected_rights_digest,
        expected_payload_digest=expected_payload_digest,observed_at=observed_at,as_of=as_of,
        checked_at=checked_at,first_sequence=first_sequence,last_sequence=last_sequence,
        max_source_age=max_source_age,max_observation_delay=max_observation_delay)
    metadata,trades,funding,payload_pin,rights_pin,observed,cutoff,checked,first,last,age,delay,replay_digest=prepared
    spot_metadata = metadata if type(metadata) is SpotInstrument else None
    contract = None if type(metadata) is SpotInstrument else metadata
    receipt = _receipt_hash(context,spot_metadata,contract,trades,funding,payload_pin,rights_pin,
        observed,cutoff,checked,first,last,age,delay,replay_digest)
    if not hmac.compare_digest(receipt,expected_receipt_digest):
        raise ValueError("Normalized fixture differs from its exact expected receipt digest")
    result = object.__new__(NormalizedFixture)
    for name,value in (("context",context),("spot_instrument",spot_metadata),("contract",contract),
            ("trades",trades),("funding",funding),("payload_digest",payload_pin),
            ("rights_digest",rights_pin),("observed_at",observed),("as_of",cutoff),
            ("checked_at",checked),("first_sequence",first),("last_sequence",last),
            ("max_source_age",age),("max_observation_delay",delay),
            ("spot_replay_digest",replay_digest),("_receipt_digest",receipt),
            ("fixture_only",True),("execution_supported",False),("regional_qualification",False)):
        object.__setattr__(result,name,value)
    return result
