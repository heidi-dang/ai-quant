"""Accelerated, bounded synthetic 72-hour scenario soak foundation (WP63).

One independent invented lifecycle per simulated hour; 72 hours of virtual
timestamps, not wall-clock uptime, a 72-hour service run, or a 30-day
qualification. No external data, database mutation, actual submission,
funding, or background service. The seed fixes the balanced fault schedule
and independent exact cent accounting oracles. Hashes bind fixture content,
not authenticity or authority.
"""

from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from hashlib import sha256
import re
from uuid import UUID

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import Environment, Scope, SpotProposal, utc_time
from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import (
    CancelEvent, CancelPhase, FillEvent, FinalizeEvent, OrderStatus, PaperOrderIntent,
)
from ai_quant.paper_recovery import (
    RecoveryEvent, RecoveryIntent, RecoveryKind, replay_recovery, restore_recovery,
)

_HOURS=72
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SCOPE=Scope("fixture-accelerated-soak",Environment.PAPER)


class SoakFault(Enum):
    NORMAL="normal"
    CANCEL="partial-cancel"
    DUPLICATE="duplicate-delivery"
    LOST_ACK="lost-ack"
    DISCONNECT="disconnect"
    RESTART="restart-with-terminal-wire"
    BAD_PROOF="mismatched-terminal-proof"
    GAP="missing-control-sequence"


def _random(seed,domain,index):
    return int.from_bytes(sha256(f"synthetic-soak-v1:{seed}:{domain}:{index}".encode()).digest(),"big")


def _parameters(seed,index):
    return (2+_random(seed,"quantity",index)%4,
            1000+_random(seed,"price",index)%1001,
            1+_random(seed,"fee",index)%5,10)


def _schedule(seed):
    # Every eight-hour block contains each scenario exactly once; order and
    # numeric parameters vary deterministically with the supplied seed.
    return tuple(kind for block in range(9) for kind in sorted(
        SoakFault,key=lambda fault: (_random(seed,fault.value,block),fault.value)))


@dataclass(frozen=True,slots=True)
class SoakPlan:
    seed: int
    started_at: datetime

    def __post_init__(self):
        if type(self.seed) is not int or not 0<=self.seed<2**63:
            raise ValueError("Explicit bounded synthetic seed required")
        start=utc_time(self.started_at)
        # Reject impossible virtual end-times up front.
        try:
            start+timedelta(hours=_HOURS)
        except OverflowError as error:
            raise ValueError("Synthetic timeline outside UTC range") from error
        object.__setattr__(self,"started_at",start)

    @property
    def sha256(self):
        return canonical_hash({"kind":"accelerated-synthetic-soak-plan-v1","seed":self.seed,
            "start":self.started_at,"hours":_HOURS,"fault_schedule":[kind.value for kind in _schedule(self.seed)],
            "scope":{"sleeve":_SCOPE.sleeve,"environment":_SCOPE.environment.value},
            "parameters":[_parameters(self.seed,i) for i in range(_HOURS)]})


def _money(cents):
    return Decimal((int(cents<0),tuple(map(int,str(abs(cents)))),-2))


def _cents(value):
    if type(value) is not Decimal or not value.is_finite() or value.is_signed():
        raise ValueError("Invalid synthetic adapter cash output")
    _,digits,exponent=value.as_tuple()
    magnitude=0
    for digit in digits:
        magnitude=magnitude*10+digit
    shift=exponent+2
    if shift>=0:
        return magnitude*10**shift
    result,remainder=divmod(magnitude,10**(-shift))
    if remainder:
        raise ValueError("Synthetic cash output outside oracle lattice")
    return result


@dataclass(frozen=True,slots=True)
class SoakSnapshot:
    status: str
    spent_cents: int
    retained_cents: int
    released_cents: int
    control_count: int
    wire_count: int
    connected: bool
    settlement: bool
    can_resubmit: bool


def _digest(value):
    return type(value) is str and _SHA256.fullmatch(value) is not None


def _body(value):
    return {field.name:getattr(value,field.name) for field in fields(value)}


@dataclass(frozen=True,slots=True)
class SoakCheckpoint:
    at: datetime
    control: str
    expected: SoakSnapshot
    observed: SoakSnapshot | None
    expected_rejected: bool
    actual_rejected: bool
    wire_exact: bool
    restore_exact: bool
    settlement_exact: bool
    journal_digest: str | None
    settlement_digest: str | None
    input_digest: str

    @property
    def invariants(self):
        # Nine explicit snapshot fields plus independently checked wire,
        # restoration, receipt and fault rejection outcomes.
        snapshot=tuple(type(self.observed) is SoakSnapshot
            and type(getattr(self.expected,f.name)) is type(getattr(self.observed,f.name))
            and getattr(self.expected,f.name)==getattr(self.observed,f.name)
            for f in fields(SoakSnapshot))
        return (*snapshot,type(self.expected_rejected) is bool and self.expected_rejected is self.actual_rejected,
                self.wire_exact is True,self.restore_exact is True,self.settlement_exact is True)

    @property
    def passed(self):
        return all(self.invariants)


@dataclass(frozen=True,slots=True)
class SoakScenario:
    index: int
    started_at: datetime
    fault: SoakFault
    commitment_cents: int
    checkpoints: tuple[SoakCheckpoint,...]

    @property
    def passed(self):
        return bool(self.checkpoints) and all(row.passed for row in self.checkpoints)


@dataclass(frozen=True,slots=True)
class SoakReceipt:
    plan: SoakPlan
    plan_sha256: str
    simulated_until: datetime
    scenarios: tuple[SoakScenario,...]
    digest: str

    def verify_digest(self):
        """Verify content and reproduce the deterministic fixture evidence.

        The receipt hash alone cannot establish that its producer ran, or that
        a caller-supplied boolean or digest represents a real checkpoint.
        Re-exercise the bounded local fixture from the retained plan; require
        the same complete checkpoint records, including rejected inputs,
        recovery journals and terminal settlement receipts. This establishes
        reproducibility only, not authenticated provenance or actual uptime.
        """
        if (type(self.plan) is not SoakPlan or self.plan_sha256!=self.plan.sha256
                or not _digest(self.digest)
                or self.simulated_until!=self.plan.started_at+timedelta(hours=_HOURS)
                or type(self.scenarios) is not tuple or len(self.scenarios)!=_HOURS):
            return False
        for i,(row,kind) in enumerate(zip(self.scenarios,_schedule(self.plan.seed))):
            if (type(row) is not SoakScenario or row.index!=i or row.fault is not kind
                    or row.started_at!=self.plan.started_at+timedelta(hours=i)
                    or type(row.checkpoints) is not tuple or len(row.checkpoints)!=_CHECKPOINT_COUNTS[kind]
                    or any(type(checkpoint) is not SoakCheckpoint for checkpoint in row.checkpoints)):
                return False
            quantity,price,_,budget=_parameters(self.plan.seed,i)
            if type(row.commitment_cents) is not int or row.commitment_cents!=quantity*price+budget:
                return False
            for offset,(checkpoint,(control,expected,rejected)) in enumerate(
                    zip(row.checkpoints,_expected_steps(self.plan.seed,i,kind)),1):
                if (checkpoint.at!=row.started_at+timedelta(seconds=offset)
                        or checkpoint.control!=control or checkpoint.expected_rejected is not rejected
                        or not _digest(checkpoint.input_digest)
                        or any(type(flag) is not bool for flag in (
                            checkpoint.actual_rejected, checkpoint.wire_exact,
                            checkpoint.restore_exact, checkpoint.settlement_exact))
                        or type(checkpoint.expected) is not SoakSnapshot
                        or any(type(getattr(checkpoint.expected,f.name)) is not type(getattr(expected,f.name))
                               or getattr(checkpoint.expected,f.name)!=getattr(expected,f.name)
                               for f in fields(expected))):
                    return False
                observed = checkpoint.observed
                if observed is None:
                    if checkpoint.journal_digest is not None or checkpoint.settlement_digest is not None:
                        return False
                elif (type(observed) is not SoakSnapshot
                      or any(type(getattr(observed,f.name)) is not type(getattr(expected,f.name))
                             for f in fields(expected))
                      or not _digest(checkpoint.journal_digest)
                      or (not _digest(checkpoint.settlement_digest) if observed.settlement
                          else checkpoint.settlement_digest is not None)):
                    return False
        try:
            if self.digest != _receipt_hash(self.plan_sha256,self.simulated_until,self.scenarios):
                return False
            reproduced = run_soak_fixture(self.plan, expected_plan_sha256=self.plan_sha256)
            return self.digest == reproduced.digest and self.scenarios == reproduced.scenarios
        except (TypeError,ValueError,ArithmeticError):
            return False

    @property
    def passed(self):
        return self.verify_digest() and all(row.passed for row in self.scenarios)

    @property
    def invariant_checks(self):
        return sum(len(checkpoint.invariants) for row in self.scenarios for checkpoint in row.checkpoints)

    @property
    def invariant_failures(self):
        return sum(sum(not flag for flag in checkpoint.invariants)
                   for row in self.scenarios for checkpoint in row.checkpoints)

    @property
    def rejected_faults(self):
        return sum(checkpoint.expected_rejected and checkpoint.actual_rejected
                   for row in self.scenarios for checkpoint in row.checkpoints)

    @property
    def unknown_scenarios(self):
        return sum(bool(row.checkpoints) and row.checkpoints[-1].observed is not None
                   and row.checkpoints[-1].observed.status=="unknown" for row in self.scenarios)

    @property
    def actual_soak_qualified(self):
        return False

    @property
    def actionable(self):
        return False


def _settlement_body(receipt):
    if receipt is None:
        return None
    return {"order_id":receipt.order_id,"scope":{"sleeve":receipt.scope.sleeve,
            "environment":receipt.scope.environment.value},"status":receipt.status.value,
            "terminal":receipt.terminal_status,"settlement_event_id":receipt.settlement_event_id,
            "replay_hash":receipt.replay_hash,"reserved":_cents(receipt.reservation_aud),
            "principal":_cents(receipt.spend_aud),"fee":_cents(receipt.fee_aud),
            "spent":_cents(receipt.spent_aud),"released":_cents(receipt.releasable_aud)}


def _hash_or_none(value):
    return None if value is None else canonical_hash(value)


def _receipt_hash(pin,end,scenarios):
    return canonical_hash({"kind":"accelerated-synthetic-soak-receipt-v1","plan_sha256":pin,
        "simulated_until":end,"actual_soak_qualified":False,"actionable":False,
        "scenarios":[{"index":row.index,"start":row.started_at,"fault":row.fault.value,
            "commitment_cents":row.commitment_cents,"checkpoints":[{
            **{field.name:getattr(c,field.name) for field in fields(c)
               if field.name not in ("expected","observed")},
            "expected":_body(c.expected),"observed":None if c.observed is None else _body(c.observed),
            } for c in row.checkpoints]} for row in scenarios]})


# Controls are counted independently of the adapter, including one additional
# rejected attempt for gap and bad proof, and an exact retransmission.
_CHECKPOINT_COUNTS={
    SoakFault.NORMAL:5,SoakFault.CANCEL:7,SoakFault.DUPLICATE:6,SoakFault.LOST_ACK:2,
    SoakFault.DISCONNECT:4,SoakFault.RESTART:6,SoakFault.BAD_PROOF:6,SoakFault.GAP:4,
}


def _expected_steps(seed,index,kind):
    """Independent, immutable state table for the eight scripted scenarios.

    Values use integer cents; no replay, wire codec or external results enter.
    """
    quantity,price,fee,budget=_parameters(seed,index)
    commitment=quantity*price+budget
    full=quantity*price+fee
    partial=price+fee
    def row(control,status,spent,count,wires,connected=True,settled=False,rejected=False):
        return (control,SoakSnapshot(status,spent,0 if settled else commitment,
                   commitment-spent if settled else 0,count,wires,connected,settled,False),rejected)
    first=row("attempt_recorded","unknown",0,1,0)
    ack=row("ack_received","acknowledged",0,2,0)
    lost=row("ack_lost","unknown",0,2,0)
    def wire(status,spent,count,wires):
        return row("wire_observed",status,spent,count,wires)
    if kind is SoakFault.LOST_ACK:
        return (first,lost)
    if kind is SoakFault.DISCONNECT:
        return (first,ack,wire("acknowledged",partial,3,1),
                row("disconnected","unknown",partial,4,1,False))
    if kind is SoakFault.GAP:
        return (first,lost,wire("unknown",partial,3,1),
                row("disconnected","unknown",partial,3,1,rejected=True))
    if kind is SoakFault.RESTART:
        return (first,lost,wire("unknown",full,3,1),wire("unknown",full,4,2),
                row("restarted","unknown",full,5,2,False),
                row("reconnected","unknown",full,6,2))
    if kind is SoakFault.BAD_PROOF:
        return (first,lost,wire("unknown",full,3,1),wire("unknown",full,4,2),
                row("ack_received","unknown",full,5,2),
                row("reconciliation_confirmed","unknown",full,5,2,rejected=True))
    if kind is SoakFault.CANCEL:
        return (first,ack,wire("acknowledged",partial,3,1),wire("acknowledged",partial,4,2),
                wire("acknowledged",partial,5,3),wire("acknowledged",partial,6,4),
                row("reconciliation_confirmed","reconciled",partial,7,4,settled=True))
    prefix=(first,ack,wire("acknowledged",full,3,1))
    if kind is SoakFault.DUPLICATE:
        prefix+=(prefix[-1],)
    return (*prefix,wire("acknowledged",full,4,2),
            row("reconciliation_confirmed","reconciled",full,5,2,settled=True))


def _scenario(plan,index,kind):
    start=plan.started_at+timedelta(hours=index)
    qty,price,fee,budget=_parameters(plan.seed,index)
    commitment=qty*price+budget
    base=(index+1)*1000
    instrument=SpotInstrument("synthetic-soak","TEST","AUD",2,0,Decimal("0.01"),
                             Decimal("1"),Decimal("1"),Decimal("10"),Decimal("0.01"))
    proposal=SpotProposal(f"fixture-proposal-{index}",f"fixture-group-{index}",_SCOPE,"TEST/AUD",
                         Decimal(qty),_money(price),_money(price-100),_money(budget),Decimal("0.8"),
                         start,start+timedelta(seconds=30))
    paper=PaperOrderIntent(str(UUID(int=base)),proposal,start)
    intent=RecoveryIntent(paper,instrument,str(UUID(int=base+1)))
    controls=[];pairs=[];wires=[];rows=[]
    spent=principal=fees=filled=0
    expected_steps=_expected_steps(plan.seed,index,kind)
    def observe(control_kind,*,event=None,reject=False,duplicate=False,proof=None):
        seq=len(controls)+1
        stamp=start+timedelta(seconds=len(rows)+1)
        wire=None
        if event is not None:
            pair=encode_event(event,observed_at=event.occurred_at)
            wire=serialize_event_wire(*pair)
            pairs.append(pair);wires.append(wire)
        if duplicate:
            control=controls[-1]
            wire=control.wire_record
        else:
            control=RecoveryEvent(str(UUID(int=base+100+seq)),paper.scope,paper.order_id,intent.intent_digest,
                seq+int(kind is SoakFault.GAP and reject),stamp,control_kind,wire,proof)
        label,expected,expected_rejected=expected_steps[len(rows)]
        if label!=control_kind.value or expected_rejected is not reject:
            raise ValueError("Internal fixture script disagrees with independent oracle")
        confirmed=expected.settlement
        attempted=(*controls,control)
        rejected=False
        state=None
        try:
            state=replay_recovery(intent,attempted)
        except (ValueError,TypeError):
            rejected=True
        if reject and rejected:
            # Explicitly re-run accepted immutable prefix. A denied fault
            # cannot authorize release, nor alter the prior journal identity.
            try:
                state=replay_recovery(intent,controls)
            except (ValueError,TypeError):
                state=None
        if not reject and not duplicate:
            # Each next checkpoint is an independent full-prefix replay of
            # intended input, even when an earlier adapter call failed.
            controls.append(control)
        observed=None;wire_exact=restore_exact=settlement_exact=False
        digest=settlement_digest=None
        if state is not None:
            observed=SoakSnapshot(state.status.value,_cents(state.observed_spent_aud),
                _cents(state.retained_commitment_aud),_cents(state.releasable_aud),len(state.journal),
                len(state.wire_records),state.connected,state.settlement is not None,state.can_resubmit)
            digest=state.checkpoint_digest
            wire_exact=state.wire_records==tuple(wires)
            try:
                restore_exact=restore_recovery(intent,state.journal,digest)==state
            except (ValueError,TypeError):
                restore_exact=False
            if reject and rejected and rows:
                restore_exact=restore_exact and digest==rows[-1].journal_digest
            if duplicate and rows:
                restore_exact=restore_exact and digest==rows[-1].journal_digest
            settlement_body=_settlement_body(state.settlement)
            settlement_digest=_hash_or_none(settlement_body)
            expected_settlement=None
            if confirmed:
                expected_settlement={"order_id":paper.order_id,
                    "scope":{"sleeve":_SCOPE.sleeve,"environment":_SCOPE.environment.value},
                    "status":OrderStatus.RECONCILED.value if filled==qty else OrderStatus.CANCELLED.value,
                    "terminal":"filled" if filled==qty else "cancelled",
                    "settlement_event_id":pairs[-1][0].event_id,"replay_hash":proof.replay_hash,
                    "reserved":commitment,"principal":principal,"fee":fees,
                    "spent":spent,"released":commitment-spent}
            settlement_exact=settlement_body==expected_settlement
        rows.append(SoakCheckpoint(stamp,control_kind.value,expected,observed,reject,rejected,
                    wire_exact,restore_exact,settlement_exact,digest,settlement_digest,
                    canonical_hash({"intent":intent.intent_digest,"event":control.event_id,
                       "sequence":control.sequence,"observed_at":control.observed_at,
                       "kind":control.kind.value,"wire":None if wire is None else sha256(wire).hexdigest(),
                       "proof":_settlement_body(proof)})))
    def wire_event(event_type,*args):
        sequence=len(pairs)+1
        stamp=start+timedelta(seconds=len(rows)+1)
        return event_type(str(UUID(int=base+200+sequence)),paper.scope,paper.order_id,sequence,stamp,*args)
    def fill(q):
        nonlocal filled,principal,fees,spent
        filled+=q;principal+=q*price;fees+=fee;spent=principal+fees
        observe(RecoveryKind.WIRE_OBSERVED,event=wire_event(FillEvent,"fixture-fill",Decimal(q),
                                                              _money(price),_money(fee)))
    def final():
        observe(RecoveryKind.WIRE_OBSERVED,event=wire_event(FinalizeEvent,Decimal(filled),
                                                            _money(fees),_money(spent)))
    def confirm(reject=False):
        proof=replay_order(paper,pairs,instrument=instrument).settlement
        if reject:
            proof=replace(proof,fee_aud=_money(fees+1))
        observe(RecoveryKind.RECONCILIATION_CONFIRMED,proof=proof,reject=reject)
    observe(RecoveryKind.ATTEMPT_RECORDED)
    if kind is SoakFault.LOST_ACK:
        observe(RecoveryKind.ACK_LOST)
    elif kind in (SoakFault.RESTART,SoakFault.BAD_PROOF):
        observe(RecoveryKind.ACK_LOST)
        fill(qty);final()
        if kind is SoakFault.RESTART:
            observe(RecoveryKind.RESTARTED);observe(RecoveryKind.RECONNECTED)
        else:
            observe(RecoveryKind.ACK_RECEIVED)
            # The late ACK cannot erase uncertainty following lost ACK.
            confirm(reject=True)
    else:
        observe(RecoveryKind.ACK_LOST if kind is SoakFault.GAP else RecoveryKind.ACK_RECEIVED)
        fill(1 if kind in (SoakFault.CANCEL,SoakFault.DISCONNECT,SoakFault.GAP) else qty)
        if kind is SoakFault.DISCONNECT:
            observe(RecoveryKind.DISCONNECTED)
        elif kind is SoakFault.GAP:
            observe(RecoveryKind.DISCONNECTED,reject=True)
        else:
            if kind is SoakFault.CANCEL:
                observe(RecoveryKind.WIRE_OBSERVED,event=wire_event(CancelEvent,CancelPhase.REQUESTED))
                observe(RecoveryKind.WIRE_OBSERVED,event=wire_event(CancelEvent,CancelPhase.ACKNOWLEDGED))
            if kind is SoakFault.DUPLICATE:
                observe(RecoveryKind.WIRE_OBSERVED,duplicate=True)
            final();confirm()
    return SoakScenario(index,start,kind,commitment,tuple(rows))


def run_soak_fixture(plan:SoakPlan,*,expected_plan_sha256:str)->SoakReceipt:
    """Exercise exactly 72 independent local fixtures with virtual timestamps."""
    if type(plan) is not SoakPlan or type(expected_plan_sha256) is not str or plan.sha256!=expected_plan_sha256:
        raise ValueError("Exact independent synthetic soak plan pin required")
    rows=tuple(_scenario(plan,i,kind) for i,kind in enumerate(_schedule(plan.seed)))
    end=plan.started_at+timedelta(hours=_HOURS)
    return SoakReceipt(plan,plan.sha256,end,rows,_receipt_hash(plan.sha256,end,rows))
