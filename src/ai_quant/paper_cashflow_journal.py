"""Exact synthetic AUD cashflow accounting; never a funding or admission API.

A supplied opening baseline and separately pinned hypothetical events produce
a fresh immutable projection. Positive signed amounts are inflows; negative
amounts are outflows or newly accrued expenses. A liability settlement clears
the original payable, never charges the expense again. There is no source
authentication, venue access, DB mutation, actual transfer, or authorization.
"""
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
import hmac
import re
from typing import Iterable

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time

_SCALE=16
_MAX_UNITS=10**28
_MAX_TOTAL_UNITS=10**32
_MAX_EVENTS=10000
_IDENTIFIER=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST=re.compile(r"[0-9a-f]{64}")


def _units(value: Decimal) -> int:
    if type(value) is not Decimal:
        raise TypeError("Exact signed Decimal AUD amount required")
    if not value.is_finite() or not -_SCALE <= value.as_tuple().exponent <= 12:
        raise ValueError("AUD amount must be finite and have at most sixteen decimal places")
    sign,digits,exponent=value.as_tuple()
    if len(digits)>29:
        raise ValueError("AUD coefficient exceeds exact bounds")
    magnitude=0
    for digit in digits:
        magnitude=magnitude*10+digit
    units=magnitude*10**(exponent+_SCALE)
    if units>_MAX_UNITS or (sign and not units):
        raise ValueError("AUD amount outside exact bounds or negative zero")
    return -units if sign else units


def _decimal(units: int) -> Decimal:
    if abs(units)>_MAX_TOTAL_UNITS:
        raise ValueError("Projected AUD total exceeds supported bounds")
    return Decimal((int(units<0),tuple(map(int,str(abs(units)))),-_SCALE))


def _scope(value: Scope) -> None:
    if type(value) is not Scope or value.environment is not Environment.PAPER:
        raise ValueError("Explicit synthetic paper sleeve required")


def _identity(value: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Bounded fixture identity required")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA256 digest required")


def _scope_wire(scope: Scope) -> dict:
    return {"environment":"paper","sleeve":scope.sleeve}


def _amount_wire(value: Decimal) -> str:
    return format(_decimal(_units(value)),"f")


class CashflowKind(Enum):
    DEPOSIT="deposit"
    WITHDRAWAL="withdrawal"
    FEE_ACCRUAL="fee_accrual"
    FUNDING_ACCRUAL="funding_accrual"
    FEE_SETTLEMENT="fee_settlement"
    FUNDING_SETTLEMENT="funding_settlement"
    FEE_REBATE="fee_rebate"
    FUNDING_RECEIPT="funding_receipt"


class Account(Enum):
    CASH="projected_cash"
    OWNER_CAPITAL="hypothetical_owner_capital"
    FEE_EXPENSE="fee_expense"
    FUNDING_EXPENSE="funding_expense"
    FEE_PAYABLE="fee_payable"
    FUNDING_PAYABLE="funding_payable"


_POSITIVE={CashflowKind.DEPOSIT,CashflowKind.FEE_REBATE,CashflowKind.FUNDING_RECEIPT}
_SETTLEMENT={CashflowKind.FEE_SETTLEMENT,CashflowKind.FUNDING_SETTLEMENT}
_ACCRUAL={CashflowKind.FEE_ACCRUAL,CashflowKind.FUNDING_ACCRUAL}


@dataclass(frozen=True,slots=True)
class CashflowOpening:
    """Caller-supplied opening scenario, with no pre-existing payables."""
    scope: Scope
    observed_at: datetime
    opening_cash_aud: Decimal
    baseline_spendable_cash_aud: Decimal
    evidence_digest: str
    opening_liabilities_known_zero: bool

    def __post_init__(self) -> None:
        _scope(self.scope)
        if self.opening_liabilities_known_zero is not True:
            raise ValueError("Explicit known-zero opening liabilities required for this fixture")
        object.__setattr__(self,"observed_at",utc_time(self.observed_at))
        _digest(self.evidence_digest)
        if not 0<=_units(self.baseline_spendable_cash_aud)<=_units(self.opening_cash_aud):
            raise ValueError("Opening spendable baseline must be bounded by opening cash")

    @property
    def digest(self) -> str:
        return canonical_hash({"schema_version":1,"kind":"hypothetical_cashflow_opening",
            "scope":_scope_wire(self.scope),"observed_at":self.observed_at,
            "opening_cash_aud":_amount_wire(self.opening_cash_aud),
            "baseline_spendable_cash_aud":_amount_wire(self.baseline_spendable_cash_aud),
            "evidence_digest":self.evidence_digest,"opening_liabilities_known_zero":True})


@dataclass(frozen=True,slots=True)
class CashflowEvent:
    scope: Scope
    event_id: str
    source_id: str
    sequence: int
    occurred_at: datetime
    kind: CashflowKind
    amount_aud: Decimal
    evidence_digest: str
    liability_id: str | None = None

    def __post_init__(self) -> None:
        _scope(self.scope)
        _identity(self.event_id)
        _identity(self.source_id)
        _digest(self.evidence_digest)
        object.__setattr__(self,"occurred_at",utc_time(self.occurred_at))
        if type(self.sequence) is not int or not 1<=self.sequence<=_MAX_EVENTS:
            raise ValueError("Explicit bounded event sequence required")
        if type(self.kind) is not CashflowKind:
            raise TypeError("Explicit synthetic cashflow kind required")
        units=_units(self.amount_aud)
        if units==0 or (units>0)!=(self.kind in _POSITIVE):
            raise ValueError("Signed AUD amount does not match cashflow kind")
        if self.kind in _SETTLEMENT:
            _identity(self.liability_id)
            if self.liability_id==self.event_id:
                raise ValueError("Settlement cannot reference itself")
        elif self.liability_id is not None:
            raise ValueError("Only liability settlement references an original accrual")

    @property
    def digest(self) -> str:
        return canonical_hash({"schema_version":1,"kind":"hypothetical_cashflow_event",
            "scope":_scope_wire(self.scope),"event_id":self.event_id,"source_id":self.source_id,
            "sequence":self.sequence,"occurred_at":self.occurred_at,"cashflow_kind":self.kind.value,
            "amount_aud":_amount_wire(self.amount_aud),"evidence_digest":self.evidence_digest,
            "liability_id":self.liability_id})


@dataclass(frozen=True,slots=True)
class PinnedCashflow:
    event: CashflowEvent
    expected_digest: str

    def __post_init__(self) -> None:
        if type(self.event) is not CashflowEvent:
            raise TypeError("Explicit immutable cashflow event required")
        _digest(self.expected_digest)


@dataclass(frozen=True,slots=True)
class JournalLine:
    account: Account
    debit_aud: Decimal
    credit_aud: Decimal

    def __post_init__(self) -> None:
        if type(self.account) is not Account:
            raise TypeError("Explicit journal account required")
        debit,credit=_units(self.debit_aud),_units(self.credit_aud)
        if not ((debit>0 and credit==0) or (credit>0 and debit==0)):
            raise ValueError("Journal line must have exactly one positive debit or credit")


@dataclass(frozen=True,slots=True)
class CashflowJournal:
    event_id: str
    event_digest: str
    sequence: int
    lines: tuple[JournalLine,...]

    def __post_init__(self) -> None:
        _identity(self.event_id)
        _digest(self.event_digest)
        if type(self.sequence) is not int or not 1<=self.sequence<=_MAX_EVENTS:
            raise ValueError("Explicit bounded journal sequence required")
        if (type(self.lines) is not tuple or len(self.lines)!=2
            or any(type(line) is not JournalLine for line in self.lines)
            or self.lines[0].account is self.lines[1].account
            or _units(self.lines[0].debit_aud)<=0 or
            _units(self.lines[0].debit_aud)!=_units(self.lines[1].credit_aud)):
            raise ValueError("Journal must have an exact balanced debit and credit")


@dataclass(frozen=True,slots=True)
class OutstandingLiability:
    accrual_event_id: str
    kind: CashflowKind
    outstanding_aud: Decimal


@dataclass(frozen=True,slots=True)
class CashflowReport:
    scope: Scope
    opening_digest: str
    journals: tuple[CashflowJournal,...]
    liabilities: tuple[OutstandingLiability,...]
    projected_cash_aud: Decimal
    projected_net_cash_aud: Decimal
    baseline_spendable_cash_aud: Decimal
    outstanding_fees_aud: Decimal
    outstanding_funding_aud: Decimal
    external_cashflow_aud: Decimal
    net_cost_aud: Decimal
    projected_deficit: bool
    evidence_digest: str
    admission_ready: bool = field(default=False,init=False)


def _post(event: CashflowEvent,debit: Account,credit: Account,amount: int) -> CashflowJournal:
    return CashflowJournal(event.event_id,event.digest,event.sequence,(
        JournalLine(debit,_decimal(amount),_decimal(0)),
        JournalLine(credit,_decimal(0),_decimal(amount))))


def replay_cashflow(opening: CashflowOpening, inputs: Iterable[PinnedCashflow]) -> CashflowReport:
    """Recompute a whole bounded scenario; conflicts fail atomically.

    Inputs may arrive out of order. Exact duplicate event identities replay
    once; conflicting event, source, or sequence identities reject the whole
    report. No unknown opening payable can be settled without matching accrual.
    """
    if type(opening) is not CashflowOpening:
        raise TypeError("Explicit opening cashflow fixture required")
    by_id={}
    sources=set()
    sequences=set()
    for index,item in enumerate(inputs):
        if index>=2*_MAX_EVENTS or type(item) is not PinnedCashflow:
            raise ValueError("Bounded pinned fixture evidence required")
        e=item.event
        if e.scope!=opening.scope or not hmac.compare_digest(item.expected_digest,e.digest):
            raise ValueError("Cashflow scope or digest mismatch")
        if e.event_id in by_id:
            if by_id[e.event_id].digest!=e.digest:
                raise ValueError("Conflicting cashflow event identity")
            continue
        if e.source_id in sources or e.sequence in sequences:
            raise ValueError("Conflicting cashflow source or sequence identity")
        sources.add(e.source_id)
        sequences.add(e.sequence)
        by_id[e.event_id]=e

    # Opening cash and supplied spendable balance are separate, immutable inputs.
    cash=_units(opening.opening_cash_aud)
    external=cost=0
    previous=opening.observed_at
    pending: dict[str,tuple[CashflowKind,int]]={}
    journals=[]
    balances={account:0 for account in Account}
    balances[Account.CASH]=cash
    balances[Account.OWNER_CAPITAL]=-cash
    events=sorted(by_id.values(),key=lambda e:e.sequence)
    for seq,e in enumerate(events,1):
        if e.sequence!=seq or e.occurred_at<previous:
            raise ValueError("Cashflow chronology or sequence gap")
        previous=e.occurred_at
        amount=_units(e.amount_aud)
        n=abs(amount)
        if e.kind is CashflowKind.DEPOSIT:
            debit,credit=Account.CASH,Account.OWNER_CAPITAL
            cash+=n; external+=n
        elif e.kind is CashflowKind.WITHDRAWAL:
            debit,credit=Account.OWNER_CAPITAL,Account.CASH
            cash-=n; external-=n
        elif e.kind in _ACCRUAL:
            fee=e.kind is CashflowKind.FEE_ACCRUAL
            debit,credit=(Account.FEE_EXPENSE,Account.FEE_PAYABLE) if fee else (
                Account.FUNDING_EXPENSE,Account.FUNDING_PAYABLE)
            pending[e.event_id]=(e.kind,n)
            cost+=n
        elif e.kind in _SETTLEMENT:
            fee=e.kind is CashflowKind.FEE_SETTLEMENT
            expected=CashflowKind.FEE_ACCRUAL if fee else CashflowKind.FUNDING_ACCRUAL
            original=pending.get(e.liability_id)
            if original is None or original[0] is not expected or n>original[1]:
                raise ValueError("Settlement lacks sufficient matching accrued liability")
            pending[e.liability_id]=(expected,original[1]-n)
            debit,credit=(Account.FEE_PAYABLE if fee else Account.FUNDING_PAYABLE),Account.CASH
            cash-=n
        else:  # Explicit positive rebate or positive funding receipt.
            debit,credit=Account.CASH,(Account.FEE_EXPENSE if e.kind is CashflowKind.FEE_REBATE
                                       else Account.FUNDING_EXPENSE)
            cash+=n; cost-=n
        journals.append(_post(e,debit,credit,n))
        balances[debit]+=n
        balances[credit]-=n
        for value in balances.values():
            _decimal(value)  # Bound all running projected accounts, not just the final net.
    liabilities=tuple(OutstandingLiability(identity,kind,_decimal(n))
        for identity,(kind,n) in sorted(pending.items()) if n)
    fees=sum(n for kind,n in pending.values() if kind is CashflowKind.FEE_ACCRUAL)
    funding=sum(n for kind,n in pending.values() if kind is CashflowKind.FUNDING_ACCRUAL)
    net=cash-fees-funding
    # Independent account and cashflow conservation checks are integer-exact.
    if (sum(balances.values())!=0 or balances[Account.CASH]!=cash
        or balances[Account.FEE_PAYABLE]!=-fees or balances[Account.FUNDING_PAYABLE]!=-funding
        or balances[Account.FEE_EXPENSE]+balances[Account.FUNDING_EXPENSE]!=cost
        or net!=_units(opening.opening_cash_aud)+external-cost):
        raise RuntimeError("Hypothetical journal conservation failure")
    digest=canonical_hash({"schema_version":1,"kind":"hypothetical_cashflow_report",
        "opening_digest":opening.digest,"event_digests":[e.digest for e in events],
        "journals":[{"event_id":j.event_id,"event_digest":j.event_digest,"sequence":j.sequence,
            "lines":[{"account":line.account.value,"debit_aud":_amount_wire(line.debit_aud),
                       "credit_aud":_amount_wire(line.credit_aud)} for line in j.lines]} for j in journals],
        "liabilities":[{"accrual_event_id":liability.accrual_event_id,"kind":liability.kind.value,
            "outstanding_aud":_amount_wire(liability.outstanding_aud)} for liability in liabilities],
        "projected_cash_aud":format(_decimal(cash),"f"),"projected_net_cash_aud":format(_decimal(net),"f"),
        "outstanding_fees_aud":format(_decimal(fees),"f"),"outstanding_funding_aud":format(_decimal(funding),"f"),
        "external_cashflow_aud":format(_decimal(external),"f"),"net_cost_aud":format(_decimal(cost),"f"),
        "baseline_spendable_cash_aud":_amount_wire(opening.baseline_spendable_cash_aud),
        "projected_deficit":net<0,"admission_ready":False})
    return CashflowReport(opening.scope,opening.digest,tuple(journals),liabilities,_decimal(cash),
        _decimal(net),_decimal(_units(opening.baseline_spendable_cash_aud)),_decimal(fees),_decimal(funding),
        _decimal(external),_decimal(cost),net<0,digest)
