"""Fixed synthetic parity qualification for the paper simulation adapter.

An independent integer accounting oracle and a scripted state table are
compared at every prefix against the canonical paper event codec/reducer and
lost-ack recovery. The fixture is bounded and has no caller-supplied orders,
market data, execution, or database effects. This is a foundation for later
external adapter parity, not evidence of Nautilus or venue parity.
"""

from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import re
from uuid import UUID

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import Environment, Scope, SpotProposal
from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_event_replay import SettlementReceipt, encode_event, replay_order
from ai_quant.paper_lifecycle import (
    CancelEvent, CancelPhase, FillEvent, FinalizeEvent, OrderStatus, PaperOrderIntent,
)
from ai_quant.paper_recovery import (
    RecoveryEvent, RecoveryIntent, RecoveryKind, replay_recovery, restore_recovery,
)

# Integer quantity/price/fee units use eight decimal places; all accumulated
# cash uses sixteen. The independent oracle never performs Decimal arithmetic.
_SHA256 = re.compile(r"[0-9a-f]{64}")
_UNIT = 100_000_000
_QTY = 312_500_000
_PRICE = 2_012_000_000
_BUFFER = 125_000_000
_COMMITMENT = _QTY * _PRICE + _BUFFER * _UNIT
_T = datetime(2026, 1, 1, tzinfo=timezone.utc)
_SCOPE = Scope("fixture-simulator-parity", Environment.PAPER)


def _decimal(units: int, places: int) -> Decimal:
    return Decimal((int(units < 0), tuple(int(ch) for ch in str(abs(units))), -places))


def _units(value: Decimal, places: int) -> int:
    if type(value) is not Decimal or not value.is_finite() or value.is_signed():
        raise ValueError("Adapter output must be finite unsigned Decimal")
    _, digits, exponent = value.as_tuple()
    integer = 0
    for digit in digits:
        integer = integer * 10 + digit
    shift = exponent + places
    if shift >= 0:
        return integer * 10**shift
    result, remainder = divmod(integer, 10**(-shift))
    if remainder:
        raise ValueError("Adapter output outside exact integer lattice")
    return result


@dataclass(frozen=True, slots=True)
class ParitySnapshot:
    status: str
    quantity_units: int
    principal_units: int
    fee_units: int
    spent_units: int
    retained_units: int
    released_units: int
    unique_events: int
    settlement: bool
    rejected: bool = False


@dataclass(frozen=True, slots=True)
class ParityStep:
    expected: ParitySnapshot
    observed: ParitySnapshot
    adapter_digest: str | None
    evidence_digest: str
    settlement_digest: str | None = None

    @property
    def matched(self) -> bool:
        return _snapshot_exact(self.expected,self.observed)


@dataclass(frozen=True, slots=True)
class ParityCase:
    case_id: str
    steps: tuple[ParityStep, ...]


@dataclass(frozen=True, slots=True)
class SimulatorParityReceipt:
    suite_sha256: str
    cases: tuple[ParityCase, ...]
    digest: str

    def verify_digest(self) -> bool:
        """Verify the exact ordered fixed case/step roster and content digest.

        This is a content consistency check, not authentication or authority.
        """
        roster=tuple((name,len(script)) for name,script in _CASES)+(("unknown-recovery",10),)
        if (type(self.suite_sha256) is not str or self.suite_sha256 != fixture_suite_digest()
                or type(self.cases) is not tuple or len(self.cases) != len(roster)
                or not _valid_digest(self.digest)):
            return False
        for case,(name,count) in zip(self.cases,roster):
            if (type(case) is not ParityCase or type(case.case_id) is not str or case.case_id != name
                    or type(case.steps) is not tuple or len(case.steps) != count
                    or any(type(step) is not ParityStep or type(step.expected) is not ParitySnapshot
                           or type(step.observed) is not ParitySnapshot for step in case.steps)):
                return False
            for step in case.steps:
                if not _step_evidence_valid(step):
                    return False
            if name == "duplicate" and case.steps[0].adapter_digest != case.steps[1].adapter_digest:
                return False
        try:
            return self.digest == _receipt_digest(self.suite_sha256,self.cases)
        except (TypeError,ValueError):
            return False

    @property
    def parity_matched(self) -> bool:
        return (self.verify_digest()
                and all(_snapshot_exact(expected,step.expected) and step.matched
                        for case,script in zip(self.cases,_oracle_roster())
                        for step,expected in zip(case.steps,script)))

    @property
    def actionable(self) -> bool:
        return False

    @property
    def external_adapter_qualified(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class _Step:
    # Independent script: (kind, event sequence, unique fill ID, integer
    # quantity, integer price, integer fee; final uses cash in price slot).
    event: tuple
    status: str
    accept: bool = True


# Intentionally separate cash arithmetic from canonical lifecycle. Valid
# transitions are explicitly enumerated per event, rather than using the
# production reducer or recreating its state-transition conditions.
_A = ("fill", 1, "a", _UNIT, _PRICE, 10_000_000)
_B = ("fill", 2, "b", 212_500_000, 1_980_000_000, 20_000_000)
_C = ("fill", 4, "c", 12_500_000, _PRICE, 10_000_000)
_REQUEST = ("request", 2)
_ACK = ("ack", 3)
_CANCEL_FINAL = ("final", 5, "", 112_500_000, 228_350_000_000_000_000, 20_000_000)
_FULL_FINAL = ("final", 3, "", _QTY, 624_950_000_000_000_000, 30_000_000)
_PARTIAL = _Step(_A, "partially_filled")
_FILLED = _Step(_B, "filled")
_CANCEL = (_PARTIAL, _Step(_REQUEST,"cancel_pending"), _Step(_ACK,"cancel_acknowledged"),
           _Step(_C,"cancel_acknowledged"), _Step(_CANCEL_FINAL,"cancelled"))
_FULL = (_PARTIAL, _FILLED, _Step(_FULL_FINAL,"reconciled"))
_CASES = (
    ("full", _FULL), ("cancel-late-fill", _CANCEL),
    ("duplicate", (_PARTIAL, _PARTIAL, _FILLED, _Step(_FULL_FINAL,"reconciled"))),
    ("overfill", (_PARTIAL, _Step(("fill",2,"b",_QTY,_PRICE,0),"partially_filled",False))),
    ("price-overrun", (_Step(("fill",1,"a",_UNIT,_PRICE+1,0),"open",False),)),
    ("fee-overrun", (_Step(("fill",1,"a",_UNIT,_PRICE,_BUFFER+1),"open",False),)),
    ("stale-sequence", (_Step(_B,"open",False),)),
    ("duplicate-fill", (_PARTIAL, _Step(("fill",2,"a",_UNIT,_PRICE,0),"partially_filled",False))),
    ("premature-final", (_Step(("final",1,"",0,0,0),"open",False),)),
    ("wrong-final", (_PARTIAL,_FILLED,_Step(("final",3,"",_QTY,0,30_000_000),"filled",False))),
    ("post-terminal", (*_FULL,_Step(("request",4),"reconciled",False))),
    ("conflicting-event", (_PARTIAL,_Step(("fill",1,"a",_UNIT,_PRICE,0),"partially_filled",False))),
)


def _body(value):
    return {field.name:getattr(value,field.name) for field in fields(value)}


def _intent():
    instrument = SpotInstrument("synthetic-parity","TEST","AUD",8,8,
                                Decimal("0.00000001"),Decimal("0.00000001"),
                                Decimal("0.00000001"),Decimal("1000"),Decimal("0.00000001"))
    proposal = SpotProposal("fixture-proposal","fixture-group",_SCOPE,"TEST/AUD",
        _decimal(_QTY,8), _decimal(_PRICE,8), Decimal("19"), _decimal(_BUFFER,8),
        Decimal("0.8"), _T, _T+timedelta(seconds=30))
    return PaperOrderIntent(str(UUID(int=100)),proposal,_T), instrument


def fixture_suite_digest() -> str:
    """Pin the complete v1 fixed script and synthetic parameter preimage."""
    intent,instrument = _intent()
    return canonical_hash({"kind":"synthetic-simulator-parity-suite-v1",
        "scope": {"sleeve":_SCOPE.sleeve,"environment":_SCOPE.environment.value},
        "intent": {"order":intent.order_id,"proposal":intent.proposal.proposal_id,
                   "group":intent.proposal.position_group_id,"symbol":intent.proposal.symbol,
                   "created":_T,"expires":intent.proposal.expires_at,
                   "quantity":_QTY,"price":_PRICE,"fee_buffer":_BUFFER,
                   "stop":intent.proposal.stop_price_aud,"probability":intent.proposal.win_probability},
        "instrument":instrument.to_dict(),
        "cases":[[name,[[step.event,step.status,step.accept] for step in script]]
                 for name,script in _CASES],
        "recovery":{"attempt_id":str(UUID(int=500)),
                    "controls":["attempt_recorded","ack_lost","restarted","reconnected",
                                "wire_observed:cancel-late-fill","reconciliation_confirmed"]}})


def _event(intent, data):
    kind, sequence, *numbers = data
    common=(str(UUID(int=2000+sequence)),intent.scope,intent.order_id,
            sequence,_T+timedelta(seconds=sequence))
    if kind == "fill":
        identity,qty,price,fee=numbers
        return FillEvent(*common,identity,_decimal(qty,8),_decimal(price,8),_decimal(fee,8))
    if kind in ("request","ack"):
        return CancelEvent(*common,CancelPhase.REQUESTED if kind=="request" else CancelPhase.ACKNOWLEDGED)
    _,qty,cash,fee=numbers
    return FinalizeEvent(*common,_decimal(qty,8),_decimal(fee,8),_decimal(cash,16))


def _oracle(prior, step, seen):
    quantity,principal,fee=(prior.quantity_units,prior.principal_units,prior.fee_units)
    count=prior.unique_events
    if step.accept and step.event not in seen:
        seen.add(step.event)
        count+=1
        if step.event[0]=="fill":
            _,_,_,qty,price,fee8=step.event
            quantity+=qty
            principal+=qty*price
            fee+=fee8*_UNIT
    spent=principal+fee
    terminal=step.status in ("reconciled","cancelled")
    return ParitySnapshot(step.status,quantity,principal,fee,spent,
                          0 if terminal else _COMMITMENT-spent,
                          _COMMITMENT-spent if terminal else 0,count,terminal,not step.accept)


def _valid_digest(value):
    return type(value) is str and _SHA256.fullmatch(value) is not None


def _step_evidence_valid(step):
    if (not _valid_digest(step.evidence_digest)
            or type(step.observed.rejected) is not bool
            or type(step.observed.settlement) is not bool):
        return False
    # Rejected attempts preserve the preceding state for diagnosis, but
    # have no successful adapter replay or new terminal settlement receipt.
    if step.observed.rejected:
        return step.adapter_digest is None and step.settlement_digest is None
    if not _valid_digest(step.adapter_digest):
        return False
    return (_valid_digest(step.settlement_digest) if step.observed.settlement
            else step.settlement_digest is None)


def _exact_preimage(expected,observed):
    """Compare actual immutable recovery types throughout the trusted preimage."""
    kind=type(expected)
    if type(observed) is not kind:
        return False
    if kind is tuple:
        return len(expected)==len(observed) and all(
            _exact_preimage(left,right) for left,right in zip(expected,observed))
    if kind is datetime:
        return observed.tzinfo is timezone.utc and observed.fold==0 and expected==observed
    if kind is Decimal:
        return expected.as_tuple()==observed.as_tuple()
    if is_dataclass(expected):
        return all(_exact_preimage(getattr(expected,field.name),getattr(observed,field.name))
                   for field in fields(expected))
    return expected==observed


def _snapshot_exact(left,right):
    return type(left) is ParitySnapshot and type(right) is ParitySnapshot and all(
        type(getattr(left,field.name)) is type(getattr(right,field.name))
        and getattr(left,field.name)==getattr(right,field.name)
        for field in fields(ParitySnapshot)
    )


def _oracle_roster():
    """Reconstruct every expected row from the immutable independent script."""
    initial=ParitySnapshot("open",0,0,0,0,_COMMITMENT,0,0,False)
    for _,script in _CASES:
        seen=set()
        current=initial
        rows=[]
        for step in script:
            current=_oracle(current,step,seen)
            rows.append(current)
        yield tuple(rows)
    rows=[ParitySnapshot("unknown",0,0,0,0,_COMMITMENT,0,i,False)
          for i in range(1,5)]
    current=initial
    seen=set()
    for i,step in enumerate(_CANCEL,5):
        current=_oracle(current,step,seen)
        rows.append(ParitySnapshot("unknown",current.quantity_units,current.principal_units,
                    current.fee_units,current.spent_units,_COMMITMENT,0,i,False))
    rows.append(ParitySnapshot("reconciled",current.quantity_units,current.principal_units,
                current.fee_units,current.spent_units,0,_COMMITMENT-current.spent_units,10,True))
    yield tuple(rows)


def _settlement_digest(receipt):
    if receipt is None:
        return None
    if type(receipt) is not SettlementReceipt:
        raise ValueError("Typed adapter settlement receipt required")
    return canonical_hash({"kind":"synthetic-simulator-settlement-v1",
        "order_id":receipt.order_id,"scope":{"sleeve":receipt.scope.sleeve,
            "environment":receipt.scope.environment.value},
        "status":receipt.status.value,"terminal_status":receipt.terminal_status,
        "event_id":receipt.settlement_event_id,"replay_hash":receipt.replay_hash,
        "reservation":_units(receipt.reservation_aud,16),"principal":_units(receipt.spend_aud,16),
        "fee":_units(receipt.fee_aud,16),"spent":_units(receipt.spent_aud,16),
        "releasable":_units(receipt.releasable_aud,16)})


def _snapshot(result):
    state=result.state
    fee=_units(state.fees_aud,16)
    spent=_units(state.cash_spent_aud,16)
    snapshot=ParitySnapshot(state.status.value,_units(state.filled_quantity,8),spent-fee,fee,spent,
        _units(state.reserved_cash_aud,16),_units(state.released_cash_aud,16),
        len(state.events),result.settlement is not None)
    if result.settlement is not None:
        receipt=result.settlement
        # The settlement is a second, independently checked adapter output;
        # mismatch is surfaced as a distinct failed snapshot status.
        if (receipt.order_id != state.intent.order_id or receipt.scope != state.intent.scope
                or receipt.status is not state.status
                or receipt.terminal_status != ("filled" if snapshot.status=="reconciled" else "cancelled")
                or receipt.replay_hash != result.replay_hash
                or receipt.settlement_event_id != state.events[-1].event_id
                or (_units(receipt.reservation_aud,16),_units(receipt.spend_aud,16),
                    _units(receipt.fee_aud,16),_units(receipt.spent_aud,16),
                    _units(receipt.releasable_aud,16)) !=
                   (_COMMITMENT,spent-fee,fee,spent,snapshot.released_units)):
            return ParitySnapshot("settlement-mismatch",snapshot.quantity_units,snapshot.principal_units,
                fee,spent,snapshot.retained_units,snapshot.released_units,snapshot.unique_events,True)
    return snapshot


def _case(intent,instrument,name,script):
    initial=ParitySnapshot("open",0,0,0,0,_COMMITMENT,0,0,False)
    expected=observed=initial
    pairs=[]; seen=set(); rows=[]
    for step in script:
        event=_event(intent,step.event)
        pairs.append(encode_event(event,observed_at=event.occurred_at))
        duplicate=step.accept and step.event in seen
        expected=_oracle(expected,step,seen)
        settlement_digest=None
        try:
            result=replay_order(intent,pairs,instrument=instrument)
        except (ValueError,TypeError):
            observed=ParitySnapshot(**{**_body(observed),"rejected":True})
            adapter_digest=None
        else:
            observed=_snapshot(result)
            adapter_digest=result.replay_hash
            settlement_digest=_settlement_digest(result.settlement)
            if duplicate and adapter_digest != rows[-1].adapter_digest:
                observed=ParitySnapshot(**{**_body(observed),"status":"duplicate-hash-mismatch"})
        rows.append(ParityStep(expected,observed,adapter_digest,
                    canonical_hash([pair[0].to_dict() for pair in pairs]),settlement_digest))
    return ParityCase(name,tuple(rows))


def _recovery(intent,instrument):
    """Use loss/restart and real canonical wire evidence; oracle retains all."""
    recovery=RecoveryIntent(intent,instrument,str(UUID(int=500)))
    controls=[]; rows=[]; pairs=[]; seen=set()
    initial=ParitySnapshot("open",0,0,0,0,_COMMITMENT,0,0,False)
    lifecycle=initial
    def record(kind,wire=None,proof=None):
        seq=len(controls)+1
        control=RecoveryEvent(str(UUID(int=1000+seq)),intent.scope,intent.order_id,
                              recovery.intent_digest,seq,_T+timedelta(seconds=seq),kind,wire,proof)
        controls.append(control)
        state=replay_recovery(recovery,controls)
        terminal=kind is RecoveryKind.RECONCILIATION_CONFIRMED
        expected=ParitySnapshot("reconciled" if terminal else "unknown",
                    lifecycle.quantity_units,lifecycle.principal_units,lifecycle.fee_units,lifecycle.spent_units,
                    0 if terminal else _COMMITMENT,
                    _COMMITMENT-lifecycle.spent_units if terminal else 0,
                    len(controls),terminal)
        # Recovery exposes cash spent, not separate fill quantity or fee.
        # Use independently replayed canonical wire prefix for those fields.
        replay=replay_order(intent,pairs,instrument=instrument)
        actual=_snapshot(replay)
        observed=ParitySnapshot(state.status.value,actual.quantity_units,actual.principal_units,
                    actual.fee_units,_units(state.observed_spent_aud,16),
                    _units(state.retained_commitment_aud,16),_units(state.releasable_aud,16),
                    len(state.journal),state.settlement is not None)
        # Verify recovery's actual observed wire records, rather than silently
        # substituting the supplied input history for its reported quantities.
        expected_wires=tuple(serialize_event_wire(*pair) for pair in pairs)
        if not _exact_preimage(tuple(controls),state.journal) or not _exact_preimage(recovery,state.intent):
            observed=ParitySnapshot(**{**_body(observed),"status":"recovery-journal-mismatch"})
        elif not _exact_preimage(expected_wires,state.wire_records):
            observed=ParitySnapshot(**{**_body(observed),"status":"recovery-wire-mismatch"})
        else:
            # Independently reconstruct the expected checkpoint from the full
            # typed controls and verify every actual immutable state field.
            try:
                restored=restore_recovery(recovery,tuple(controls),state.checkpoint_digest)
                checkpoint_exact=_exact_preimage(restored,state)
            except (TypeError,ValueError):
                checkpoint_exact=False
            if not checkpoint_exact:
                observed=ParitySnapshot(**{**_body(observed),"status":"recovery-checkpoint-mismatch"})
        if terminal and state.settlement is not None:
            receipt=state.settlement
            # Quantity is carried by the exact wire evidence and independently
            # checked above; the settlement itself contains only AUD terms.
            if (receipt.order_id != intent.order_id or receipt.scope != intent.scope
                    or receipt.status is not OrderStatus.CANCELLED
                    or receipt.terminal_status != "cancelled"
                    or receipt.replay_hash != replay.replay_hash
                    or receipt.settlement_event_id != pairs[-1][0].event_id
                    or (_units(receipt.reservation_aud,16),_units(receipt.spend_aud,16),
                        _units(receipt.fee_aud,16),_units(receipt.spent_aud,16),
                        _units(receipt.releasable_aud,16)) !=
                       (_COMMITMENT,lifecycle.principal_units,lifecycle.fee_units,
                        lifecycle.spent_units,expected.released_units)):
                observed=ParitySnapshot(**{**_body(observed),"status":"recovery-settlement-mismatch"})
        if state.can_resubmit:
            observed=ParitySnapshot(**{**_body(observed),"status":"unexpected-resubmit"})
        rows.append(ParityStep(expected,observed,state.checkpoint_digest,
                    canonical_hash([{"id":item.event_id,"sequence":item.sequence,
                        "observed_at":item.observed_at,"kind":item.kind.value,
                        "wire":None if item.wire_record is None else sha256(item.wire_record).hexdigest(),
                        "proof":_settlement_digest(item.terminal_proof)}
                        for item in controls]),_settlement_digest(state.settlement)))
    for kind in (RecoveryKind.ATTEMPT_RECORDED,RecoveryKind.ACK_LOST,RecoveryKind.RESTARTED,
                 RecoveryKind.RECONNECTED):
        record(kind)
    for step in _CANCEL:
        event=_event(intent,step.event)
        pair=encode_event(event,observed_at=event.occurred_at)
        pairs.append(pair)
        lifecycle=_oracle(lifecycle,step,seen)
        record(RecoveryKind.WIRE_OBSERVED,wire=serialize_event_wire(*pair))
    proof=replay_order(intent,pairs,instrument=instrument).settlement
    record(RecoveryKind.RECONCILIATION_CONFIRMED,proof=proof)
    return ParityCase("unknown-recovery",tuple(rows))


def qualify_simulator_parity(*,expected_suite_sha256: str) -> SimulatorParityReceipt:
    """Run the exact independently pinned fixed suite, with no real execution."""
    pin=fixture_suite_digest()
    if type(expected_suite_sha256) is not str or expected_suite_sha256 != pin:
        raise ValueError("Independent simulator suite pin mismatch")
    intent,instrument=_intent()
    cases=tuple(_case(intent,instrument,name,script) for name,script in _CASES)
    cases+=(_recovery(intent,instrument),)
    return SimulatorParityReceipt(pin,cases,_receipt_digest(pin,cases))


def _receipt_digest(pin,cases):
    return canonical_hash({"kind":"synthetic-simulator-parity-receipt-v2","suite":pin,
        "cases":[[case.case_id,[{"expected":_body(step.expected),"observed":_body(step.observed),
                "adapter_digest":step.adapter_digest,"evidence_digest":step.evidence_digest,
                "settlement_digest":step.settlement_digest}
                for step in case.steps]] for case in cases],
        "actionable":False,"external_adapter_qualified":False})
