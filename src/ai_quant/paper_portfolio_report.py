"""Read-only exact synthetic portfolio and performance projection.

This module aggregates caller-pinned current paper evidence: a complete
reconciled risk snapshot (balance and open positions), supplemental exposure
evidence, and a segregated hypothetical disposal projection. Nothing here
reads a ledger, queries a venue, dispatches an order, values a mark, or
changes an account. Inputs are accepted only when their scope, revision,
observation time and independent digests agree and their exact totals
reconcile.

Actual paper balances, positions and exposure are reported separately from
the purely hypothetical disposal outcome. Hypothetical realized P&L never
enters actual cash, equity, cost basis or performance and is never inferred
from a mark, expected price or incomplete disposal basis. Unknown, stale or
incomplete evidence abstains as a whole with no numeric projection or
realized return.
"""

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import (
    Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN,
    localcontext,
)
from enum import Enum
from collections import defaultdict
import hmac
import re
from uuid import UUID

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.paper_disposal import (
    DisposalReceipt, DisposalReport, LotMatch, ROUNDING_POLICY, RemainingLot,
)
from ai_quant.paper_exposure import ExposureEvidence
from ai_quant.paper_risk_snapshot import PaperRiskSnapshotEvidence


_SCHEMA_VERSION = 1
_ZERO = Decimal(0)
_MAX_AGE = timedelta(seconds=60)
_MAX_AGGREGATE = Decimal("1000000000000000000000000000000")
_MAX_RECEIPTS = 1000
_MAX_FILLS = 10000
_CONTEXT = Context(
    prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999, capitals=1,
    clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow],
)
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/AUD")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class PortfolioStatus(Enum):
    COMPLETE = "complete"
    ABSTAINED = "abstained"


class PortfolioReason(Enum):
    SCOPE_MISMATCH = "scope_mismatch"
    REVISION_MISMATCH = "revision_mismatch"
    DIGEST_MISMATCH = "digest_mismatch"
    STALE_OR_FUTURE_EVIDENCE = "stale_or_future_evidence"
    UNKNOWN_OR_INCOMPLETE_EVIDENCE = "unknown_or_incomplete_evidence"
    INCONSISTENT_EVIDENCE = "inconsistent_evidence"


class EvidenceBasis(Enum):
    ACTUAL = "actual"
    HYPOTHETICAL = "hypothetical"


@dataclass(frozen=True, slots=True)
class PositionProjection:
    symbol: str
    quantity: Decimal
    principal_cost_aud: Decimal
    paid_fees_aud: Decimal
    cost_basis_aud: Decimal
    conservative_value_aud: Decimal
    planned_loss_aud: Decimal
    order_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ExposureProjection:
    gross_notional_aud: Decimal
    net_notional_aud: Decimal
    held_notional_aud: Decimal
    pending_notional_aud: Decimal
    planned_loss_aud: Decimal
    bucket_planned_loss_aud: tuple[tuple[str, Decimal], ...]

    @property
    def basis(self) -> EvidenceBasis:
        return EvidenceBasis.ACTUAL


@dataclass(frozen=True, slots=True)
class ActualPortfolio:
    """Exact current paper ledger and exposure observations; no P&L claims."""

    opening_cash_aud: Decimal
    cash_balance_aud: Decimal
    consumed_cash_aud: Decimal
    reserved_cash_aud: Decimal
    available_cash_before_liabilities_aud: Decimal
    available_cash_aud: Decimal
    outstanding_liabilities_aud: Decimal
    committed_capital_aud: Decimal
    equity_aud: Decimal
    principal_cost_aud: Decimal
    paid_fees_aud: Decimal
    total_cost_basis_aud: Decimal
    conservative_position_value_aud: Decimal
    planned_loss_aud: Decimal
    positions: tuple[PositionProjection, ...]
    pending_order_ids: tuple[str, ...]
    exposure: ExposureProjection

    @property
    def basis(self) -> EvidenceBasis:
        return EvidenceBasis.ACTUAL


@dataclass(frozen=True, slots=True)
class HypotheticalDisposalProjection:
    """Terminal hypothetical FIFO outcome, never an actual return or balance."""

    disposal_count: int
    remaining_lot_count: int
    gross_proceeds_aud: Decimal
    disposal_fees_aud: Decimal
    realized_pnl_aud: Decimal
    remaining_cost_basis_aud: Decimal

    @property
    def basis(self) -> EvidenceBasis:
        return EvidenceBasis.HYPOTHETICAL


@dataclass(frozen=True, slots=True)
class PaperPortfolioProjection:
    schema_version: int
    scope: Scope
    revision: int
    observed_at: datetime
    checked_at: datetime
    status: PortfolioStatus
    reasons: tuple[PortfolioReason, ...]
    snapshot_sha256: str
    exposure_sha256: str
    disposal_sha256: str
    actual: ActualPortfolio | None
    hypothetical: HypotheticalDisposalProjection | None
    projection_digest: str

    @property
    def available(self) -> bool:
        return (self.status is PortfolioStatus.COMPLETE and self.actual is not None
                and self.hypothetical is not None)

    @property
    def abstained(self) -> bool:
        return self.status is PortfolioStatus.ABSTAINED


@dataclass(frozen=True, slots=True)
class _SnapshotFacts:
    opening_cash_aud: Decimal
    cash_balance_aud: Decimal
    consumed_cash_aud: Decimal
    reserved_cash_aud: Decimal
    available_cash_before_liabilities_aud: Decimal
    available_cash_aud: Decimal
    outstanding_liabilities_aud: Decimal
    committed_capital_aud: Decimal
    equity_aud: Decimal
    principal_cost_aud: Decimal
    paid_fees_aud: Decimal
    total_cost_basis_aud: Decimal
    conservative_position_value_aud: Decimal
    planned_loss_aud: Decimal
    positions: tuple[PositionProjection, ...]
    pending_order_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ExposureFacts:
    gross_notional_aud: Decimal
    net_notional_aud: Decimal
    held_notional_aud: Decimal
    pending_notional_aud: Decimal
    planned_loss_aud: Decimal
    bucket_planned_loss_aud: tuple[tuple[str, Decimal], ...]


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("An exact lowercase SHA-256 digest is required")


def _is_digest(value: object) -> bool:
    return type(value) is str and _SHA256.fullmatch(value) is not None


def _is_identifier(value: object) -> bool:
    return type(value) is str and _IDENTIFIER.fullmatch(value) is not None


def _is_symbol(value: object) -> bool:
    return (type(value) is str and _SYMBOL.fullmatch(value) is not None
            and value != "AUD/AUD")


def _is_fixture_venue(value: object) -> bool:
    return (_is_identifier(value) and value.startswith("synthetic-")
            and value != "synthetic-")


def _is_utc(value: object) -> bool:
    if type(value) is not datetime:
        return False
    try:
        utc_time(value)
    except ValueError:
        return False
    return True


def _is_uuid(value: object) -> bool:
    if type(value) is not str or len(value) != 36:
        return False
    try:
        parsed = UUID(value)
    except ValueError:
        return False
    return parsed.int != 0 and str(parsed) == value


def _decimal_ok(value: object, *, scale: int, signed: bool = False,
                positive: bool = False) -> bool:
    if type(value) is not Decimal:
        return False
    if not value.is_finite() or not -_MAX_AGGREGATE <= value <= _MAX_AGGREGATE:
        return False
    if value.is_signed() and (not signed or value.is_zero()):
        return False
    if positive and value <= _ZERO:
        return False
    exponent = value.as_tuple().exponent
    return isinstance(exponent, int) and -scale <= exponent <= 30


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _plain(value: object) -> object:
    if type(value) is Decimal:
        return format(value, "f")
    if type(value) is Scope:
        return _scope_wire(value)
    if type(value) is tuple:
        return [_plain(item) for item in value]
    if type(value) in (PositionProjection, ExposureProjection, ActualPortfolio,
                       HypotheticalDisposalProjection, DisposalReceipt, LotMatch, RemainingLot):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    return value


def _check_snapshot(snapshot: PaperRiskSnapshotEvidence, scope: Scope, revision: int,
                    expected_digest: str, checked: datetime
                    ) -> tuple[set[PortfolioReason], _SnapshotFacts | None]:
    issues: set[PortfolioReason] = set()
    if snapshot.scope != scope:
        issues.add(PortfolioReason.SCOPE_MISMATCH)
    if snapshot.revision != revision:
        issues.add(PortfolioReason.REVISION_MISMATCH)
    if not hmac.compare_digest(snapshot.sha256, expected_digest):
        issues.add(PortfolioReason.DIGEST_MISMATCH)
    if not timedelta(0) <= checked - snapshot.observed_at <= _MAX_AGE:
        issues.add(PortfolioReason.STALE_OR_FUTURE_EVIDENCE)
    if not snapshot.reconciled or snapshot.unknown_commitments or snapshot.unknown_liabilities:
        issues.add(PortfolioReason.UNKNOWN_OR_INCOMPLETE_EVIDENCE)

    rows = (snapshot.balance,) + snapshot.commitments + snapshot.positions
    if any(row.scope != snapshot.scope or row.revision != snapshot.revision
           or row.observed_at != snapshot.observed_at for row in rows):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    pending_ids = tuple(row.order_id for row in snapshot.commitments)
    symbols = tuple(row.symbol for row in snapshot.positions)
    if pending_ids != tuple(sorted(set(pending_ids))):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    if symbols != tuple(sorted(set(symbols))):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    seen_orders = set(pending_ids)
    for position in snapshot.positions:
        if seen_orders.intersection(position.order_ids):
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        seen_orders.update(position.order_ids)
        if not (position.valuation_observed_at <= snapshot.observed_at
                and timedelta(0) <= checked - position.valuation_observed_at <= _MAX_AGE):
            issues.add(PortfolioReason.STALE_OR_FUTURE_EVIDENCE)

    balance = snapshot.balance
    with localcontext(_CONTEXT):
        acquired = sum((row.principal_cost_aud + row.paid_fees_aud
                        for row in snapshot.positions), _ZERO)
        pending = sum((row.remaining_cash_aud for row in snapshot.commitments), _ZERO)
        principal = sum((row.principal_cost_aud for row in snapshot.positions), _ZERO)
        fees = sum((row.paid_fees_aud for row in snapshot.positions), _ZERO)
        value = sum((row.conservative_value_aud for row in snapshot.positions), _ZERO)
        planned_loss = (sum((row.planned_loss_aud for row in snapshot.positions), _ZERO)
                        + sum((row.planned_loss_aud for row in snapshot.commitments), _ZERO))
        if (balance.opening_cash_aud - balance.consumed_cash_aud != balance.cash_balance_aud
                or balance.cash_balance_aud - balance.reserved_cash_aud
                != balance.available_cash_before_liabilities_aud
                or acquired != balance.consumed_cash_aud
                or pending != balance.reserved_cash_aud
                or balance.outstanding_liabilities_aud
                > balance.available_cash_before_liabilities_aud):
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        available_after = (balance.available_cash_before_liabilities_aud
                           - balance.outstanding_liabilities_aud)
        committed_capital = balance.consumed_cash_aud + balance.reserved_cash_aud
        total_cost_basis = principal + fees
        equity = (balance.cash_balance_aud + value
                  - balance.outstanding_liabilities_aud)
        positions = tuple(PositionProjection(
            row.symbol, row.quantity, row.principal_cost_aud, row.paid_fees_aud,
            row.principal_cost_aud + row.paid_fees_aud, row.conservative_value_aud,
            row.planned_loss_aud, tuple(row.order_ids),
        ) for row in snapshot.positions)
    facts = _SnapshotFacts(
        balance.opening_cash_aud, balance.cash_balance_aud, balance.consumed_cash_aud,
        balance.reserved_cash_aud, balance.available_cash_before_liabilities_aud,
        available_after, balance.outstanding_liabilities_aud, committed_capital, equity,
        principal, fees, total_cost_basis, value, planned_loss, positions, pending_ids,
    )
    return issues, facts


def _check_exposure(exposure: ExposureEvidence, snapshot: PaperRiskSnapshotEvidence,
                    scope: Scope, revision: int, expected_digest: str, checked: datetime
                    ) -> tuple[set[PortfolioReason], _ExposureFacts | None]:
    issues: set[PortfolioReason] = set()
    if exposure.scope != scope:
        issues.add(PortfolioReason.SCOPE_MISMATCH)
    if exposure.revision != revision:
        issues.add(PortfolioReason.REVISION_MISMATCH)
    if not hmac.compare_digest(exposure.sha256, expected_digest):
        issues.add(PortfolioReason.DIGEST_MISMATCH)
    if exposure.observed_at != snapshot.observed_at:
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    if not hmac.compare_digest(exposure.snapshot_sha256, snapshot.sha256):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)

    pending_rows = exposure.pending
    held_rows = exposure.held
    pending_ids = tuple(row.order_id for row in pending_rows)
    held_ids = tuple(row.order_id for row in held_rows)
    ordered = (pending_ids == tuple(sorted(set(pending_ids)))
               and held_ids == tuple(sorted(set(held_ids)))
               and not set(pending_ids).intersection(held_ids))
    if not ordered:
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    for row in pending_rows + held_rows:
        if (row.scope != scope or row.revision != revision
                or row.observed_at != snapshot.observed_at):
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    expected_pending = {row.order_id for row in snapshot.commitments}
    expected_held = {order_id for position in snapshot.positions
                     for order_id in position.order_ids}
    if set(pending_ids) != expected_pending or set(held_ids) != expected_held:
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        ordered = False

    correlation_ids = tuple(row.symbol for row in exposure.correlations)
    if correlation_ids != tuple(sorted(set(correlation_ids))):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    row_symbols = {row.symbol for row in pending_rows + held_rows}
    correlation_symbols = set(correlation_ids)
    if correlation_symbols - row_symbols:
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    if row_symbols - correlation_symbols:
        issues.add(PortfolioReason.UNKNOWN_OR_INCOMPLETE_EVIDENCE)
    symbol_bucket: dict[str, str] = {}
    for assignment in exposure.correlations:
        if assignment.scope != scope or assignment.revision != revision:
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        if not assignment.verified:
            issues.add(PortfolioReason.UNKNOWN_OR_INCOMPLETE_EVIDENCE)
        if not (assignment.observed_at <= exposure.observed_at
                and timedelta(0) <= checked - assignment.observed_at <= _MAX_AGE):
            issues.add(PortfolioReason.STALE_OR_FUTURE_EVIDENCE)
        symbol_bucket[assignment.symbol] = assignment.bucket_id

    if not ordered:
        return issues, None
    pending_map = {row.order_id: row for row in pending_rows}
    held_map = {row.order_id: row for row in held_rows}
    pending_notional = held_notional = pending_loss = held_loss = _ZERO
    buckets: dict[str, Decimal] = {}
    with localcontext(_CONTEXT):
        for commitment in snapshot.commitments:
            row = pending_map[commitment.order_id]
            if (row.symbol != commitment.symbol
                    or row.position_group_id != commitment.position_group_id
                    or row.evidence_sha256 != commitment.evidence_sha256):
                issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
            notional = row.quantity * row.max_fill_price_aud
            loss = (row.quantity * (row.max_fill_price_aud - row.stop_price_aud)
                    + row.cost_buffer_aud)
            if (notional + row.cost_buffer_aud != commitment.remaining_cash_aud
                    or loss != commitment.planned_loss_aud):
                issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
            pending_notional += notional
            pending_loss += loss
            bucket = symbol_bucket.get(row.symbol)
            if bucket is not None:
                buckets[bucket] = buckets.get(bucket, _ZERO) + loss
        for position in snapshot.positions:
            quantity = principal = marked = loss = _ZERO
            for order_id in position.order_ids:
                row = held_map[order_id]
                if (row.symbol != position.symbol
                        or row.position_evidence_sha256 != position.position_evidence_sha256):
                    issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
                if not (row.mark_observed_at <= snapshot.observed_at
                        and timedelta(0) <= checked - row.mark_observed_at <= _MAX_AGE):
                    issues.add(PortfolioReason.STALE_OR_FUTURE_EVIDENCE)
                upper = row.quantity * row.upper_mark_price_aud
                quantity += row.quantity
                principal += row.acquisition_principal_aud
                marked += upper
                loss += row.planned_loss_aud
                held_notional += max(upper, row.acquisition_principal_aud)
                held_loss += row.planned_loss_aud
                bucket = symbol_bucket.get(row.symbol)
                if bucket is not None:
                    buckets[bucket] = buckets.get(bucket, _ZERO) + row.planned_loss_aud
            if (quantity != position.quantity or principal != position.principal_cost_aud
                    or marked < position.conservative_value_aud
                    or loss != position.planned_loss_aud):
                issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        snapshot_risk = (sum((row.planned_loss_aud for row in snapshot.positions), _ZERO)
                         + sum((row.planned_loss_aud for row in snapshot.commitments), _ZERO))
        gross = pending_notional + held_notional
        planned_total = pending_loss + held_loss
        if planned_total != snapshot_risk:
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    facts = _ExposureFacts(
        gross, gross, held_notional, pending_notional, planned_total,
        tuple(sorted(buckets.items())),
    )
    return issues, facts


def _valid_match(match: object) -> bool:
    return (type(match) is LotMatch
            and all(_is_identifier(value) for value in (
                match.acquisition_order_id, match.acquisition_fill_id,
                match.disposal_fill_id))
            and _decimal_ok(match.quantity, scale=8, positive=True)
            and _decimal_ok(match.allocated_principal_aud, scale=16)
            and _decimal_ok(match.allocated_fees_aud, scale=16))


def _valid_receipt(receipt: object) -> bool:
    if type(receipt) is not DisposalReceipt:
        return False
    if not (_is_uuid(receipt.disposal_id) and _is_digest(receipt.evidence_digest)
            and _is_fixture_venue(receipt.venue) and _is_symbol(receipt.symbol)
            and _is_digest(receipt.instrument_digest)
            and receipt.terminal_status in ("filled", "cancelled")
            and _is_utc(receipt.terminal_at)
            and _decimal_ok(receipt.quantity, scale=8)
            and _decimal_ok(receipt.gross_proceeds_aud, scale=16)
            and _decimal_ok(receipt.disposal_fees_aud, scale=16)
            and _decimal_ok(receipt.net_proceeds_aud, scale=16, signed=True)
            and _decimal_ok(receipt.cost_basis_aud, scale=16)
            and _decimal_ok(receipt.realized_pnl_aud, scale=16, signed=True)):
        return False
    if receipt.terminal_status == "filled" and receipt.quantity <= _ZERO:
        return False
    if (type(receipt.matches) is not tuple or len(receipt.matches) > _MAX_FILLS
            or any(not _valid_match(match) for match in receipt.matches)):
        return False
    with localcontext(_CONTEXT):
        if receipt.net_proceeds_aud != receipt.gross_proceeds_aud - receipt.disposal_fees_aud:
            return False
        if receipt.realized_pnl_aud != receipt.net_proceeds_aud - receipt.cost_basis_aud:
            return False
        if sum((match.quantity for match in receipt.matches), _ZERO) != receipt.quantity:
            return False
        allocated = sum((match.allocated_principal_aud + match.allocated_fees_aud
                         for match in receipt.matches), _ZERO)
        if allocated != receipt.cost_basis_aud:
            return False
    return True


def _valid_remaining_lot(lot: object, scope: Scope) -> bool:
    if type(lot) is not RemainingLot:
        return False
    if not (_is_identifier(lot.acquisition_order_id)
            and _is_identifier(lot.acquisition_fill_id)
            and lot.scope == scope and _is_fixture_venue(lot.venue)
            and _is_symbol(lot.symbol) and _is_digest(lot.instrument_digest)
            and _is_utc(lot.acquired_at) and _is_utc(lot.confirmed_at)
            and _decimal_ok(lot.original_quantity, scale=8, positive=True)
            and _decimal_ok(lot.original_principal_aud, scale=16)
            and _decimal_ok(lot.original_fees_aud, scale=16)
            and _decimal_ok(lot.remaining_quantity, scale=8, positive=True)
            and _decimal_ok(lot.remaining_principal_aud, scale=16)
            and _decimal_ok(lot.remaining_fees_aud, scale=16)):
        return False
    return (lot.confirmed_at >= lot.acquired_at
            and lot.remaining_quantity <= lot.original_quantity
            and lot.remaining_principal_aud <= lot.original_principal_aud
            and lot.remaining_fees_aud <= lot.original_fees_aud)


def _check_disposal(disposal: DisposalReport, snapshot: PaperRiskSnapshotEvidence,
                    exposure: ExposureEvidence, scope: Scope, expected_digest: str, checked: datetime
                    ) -> tuple[set[PortfolioReason], HypotheticalDisposalProjection | None, str]:
    issues: set[PortfolioReason] = set()
    raw_digest = disposal.evidence_digest
    if type(raw_digest) is str:
        digest = raw_digest
        if not _is_digest(raw_digest):
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        elif not hmac.compare_digest(raw_digest, expected_digest):
            issues.add(PortfolioReason.DIGEST_MISMATCH)
    else:
        digest = ""
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    if type(disposal.scope) is not Scope or disposal.scope != scope:
        issues.add(PortfolioReason.SCOPE_MISMATCH)
    if type(disposal.known) is not bool:
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    if disposal.known is not True:
        issues.add(PortfolioReason.UNKNOWN_OR_INCOMPLETE_EVIDENCE)
        return issues, None, digest

    if disposal.unknown_reason is not None:
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    if disposal.rounding_policy != ROUNDING_POLICY:
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    if not _is_digest(disposal.acquisition_evidence_digest):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    if not _decimal_ok(disposal.remaining_cost_basis_aud, scale=16):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    if not _decimal_ok(disposal.realized_pnl_aud, scale=16, signed=True):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    # These fields enter the canonical producer hash below; avoid hashing
    # malformed report payloads or claiming a numeric result from them.
    if issues.intersection({PortfolioReason.SCOPE_MISMATCH, PortfolioReason.INCONSISTENT_EVIDENCE}):
        return issues, None, digest
    if (type(disposal.disposals) is not tuple or len(disposal.disposals) > _MAX_RECEIPTS
            or type(disposal.remaining_lots) is not tuple
            or len(disposal.remaining_lots) > _MAX_RECEIPTS):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        return issues, None, digest
    receipts = disposal.disposals
    lots = disposal.remaining_lots
    if any(not _valid_receipt(row) for row in receipts):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        return issues, None, digest
    if any(not _valid_remaining_lot(row, scope) for row in lots):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        return issues, None, digest
    # A DisposalReport is a frozen aggregate, not a self-authenticating proof.
    # Recompute the exact producer's canonical content digest before comparing
    # the independent pin. An externally reissued pin is not source identity.
    recomputed = canonical_hash({
        "schema_version": 1, "kind": "hypothetical_disposal_accounting",
        "scope": _scope_wire(disposal.scope),
        "acquisition_evidence_digest": disposal.acquisition_evidence_digest,
        "rounding_policy": disposal.rounding_policy,
        "disposals": _plain(receipts), "remaining_lots": _plain(lots),
        "remaining_cost_basis_aud": format(disposal.remaining_cost_basis_aud, "f"),
        "realized_pnl_aud": format(disposal.realized_pnl_aud, "f"),
    })
    if not hmac.compare_digest(recomputed, digest) or not hmac.compare_digest(recomputed, expected_digest):
        issues.add(PortfolioReason.DIGEST_MISMATCH)
    if any(position.position_evidence_sha256 != disposal.acquisition_evidence_digest
           for position in snapshot.positions):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    receipt_ids = tuple(row.disposal_id for row in receipts)
    if receipt_ids != tuple(sorted(set(receipt_ids))):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    lot_ids = [(row.acquisition_order_id, row.acquisition_fill_id) for row in lots]
    if len(lot_ids) != len(set(lot_ids)):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)

    with localcontext(_CONTEXT):
        remaining_total = sum((row.remaining_principal_aud + row.remaining_fees_aud
                               for row in lots), _ZERO)
        realized_total = sum((row.realized_pnl_aud for row in receipts), _ZERO)
        gross_total = sum((row.gross_proceeds_aud for row in receipts), _ZERO)
        fees_total = sum((row.disposal_fees_aud for row in receipts), _ZERO)
        if remaining_total != disposal.remaining_cost_basis_aud:
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        if realized_total != disposal.realized_pnl_aud:
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        if any(row.terminal_at > checked for row in receipts):
            issues.add(PortfolioReason.STALE_OR_FUTURE_EVIDENCE)
        if any(row.confirmed_at > checked for row in lots):
            issues.add(PortfolioReason.STALE_OR_FUTURE_EVIDENCE)

        # Reconcile the independently pinned acquisition order quantities and
        # principal, not merely pooled per-symbol totals. Paid acquisition
        # fees are verified at snapshot position level (the held rows do not
        # carry per-order fee evidence). Full FIFO authenticity still requires
        # the original acquisition and sell event replay, not this projection.
        held = {row.order_id: row for row in exposure.held}
        orders = {order_id: position for position in snapshot.positions
                  for order_id in position.order_ids}
        pending_ids = {row.order_id for row in snapshot.commitments}
        if set(receipt_ids).intersection(set(orders) | pending_ids):
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        remaining_lots = {(lot.acquisition_order_id, lot.acquisition_fill_id): lot
                          for lot in lots}
        original_by_order = defaultdict(lambda: [_ZERO, _ZERO, _ZERO])
        matched_by_lot = defaultdict(lambda: [_ZERO, _ZERO, _ZERO])
        lot_market = {}
        fill_owners = {}
        sell_owners = {}
        distinct_matches = set()
        for lot in lots:
            order = held.get(lot.acquisition_order_id)
            if (lot.acquisition_order_id not in orders or order is None
                    or (lot.venue, lot.symbol) != (order.venue, order.symbol)):
                issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
                continue
            key = (lot.acquisition_order_id, lot.acquisition_fill_id)
            lot_market[key] = (lot.venue, lot.symbol, lot.instrument_digest)
            original_by_order[lot.acquisition_order_id][0] += lot.original_quantity
            original_by_order[lot.acquisition_order_id][1] += lot.original_principal_aud
            original_by_order[lot.acquisition_order_id][2] += lot.original_fees_aud
            if fill_owners.setdefault(lot.acquisition_fill_id, lot.acquisition_order_id) != lot.acquisition_order_id:
                issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)

        for receipt in receipts:
            market = (receipt.venue, receipt.symbol, receipt.instrument_digest)
            for match in receipt.matches:
                order_id = match.acquisition_order_id
                order = held.get(order_id)
                key = (order_id, match.acquisition_fill_id)
                match_id = (receipt.disposal_id, match.disposal_fill_id, key)
                if (order_id not in orders or order is None
                        or (receipt.venue, receipt.symbol) != (order.venue, order.symbol)
                        or lot_market.setdefault(key, market) != market
                        or fill_owners.setdefault(match.acquisition_fill_id, order_id) != order_id
                        or sell_owners.setdefault(match.disposal_fill_id, receipt.disposal_id) != receipt.disposal_id
                        or match_id in distinct_matches):
                    issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
                    continue
                distinct_matches.add(match_id)
                allocated = (match.quantity, match.allocated_principal_aud, match.allocated_fees_aud)
                for index, value in enumerate(allocated):
                    matched_by_lot[key][index] += value
                if key not in remaining_lots:
                    # Exhausted lots have no remaining record; their allocated
                    # totals reconstruct the original amounts.
                    for index, value in enumerate(allocated):
                        original_by_order[order_id][index] += value
                elif remaining_lots[key].confirmed_at > receipt.terminal_at:
                    issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        if set(fill_owners).intersection(sell_owners):
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)

        for key, lot in remaining_lots.items():
            quantity, principal, fees = matched_by_lot[key]
            if (quantity + lot.remaining_quantity != lot.original_quantity
                    or principal + lot.remaining_principal_aud != lot.original_principal_aud
                    or fees + lot.remaining_fees_aud != lot.original_fees_aud):
                issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
            # Cumulative floor at 1e-16 AUD: compute integer units rather than
            # rounding a recurring decimal division. Original and allocated
            # principal/fees must follow the same policy as the FIFO producer.
            numerator = int(quantity * 10**8)
            denominator = int(lot.original_quantity * 10**8)
            if (int(principal * 10**16) != int(lot.original_principal_aud * 10**16) * numerator // denominator
                    or int(fees * 10**16) != int(lot.original_fees_aud * 10**16) * numerator // denominator):
                issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        if set(original_by_order) != set(orders):
            issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        for order_id, position in orders.items():
            row = held.get(order_id)
            original_quantity, original_principal, _ = original_by_order[order_id]
            if row is None or (original_quantity, original_principal) != (
                    row.quantity, row.acquisition_principal_aud):
                issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
        for position in snapshot.positions:
            totals = tuple(sum((original_by_order[identity][index]
                                for identity in position.order_ids), _ZERO) for index in range(3))
            if totals != (position.quantity, position.principal_cost_aud, position.paid_fees_aud):
                issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)
    hypothetical = HypotheticalDisposalProjection(
        len(receipts), len(lots), gross_total, fees_total,
        disposal.realized_pnl_aud, disposal.remaining_cost_basis_aud,
    )
    return issues, hypothetical, digest


def project_portfolio(snapshot: PaperRiskSnapshotEvidence, exposure: ExposureEvidence,
                      disposal: DisposalReport, *, expected_scope: Scope,
                      expected_revision: int, expected_snapshot_digest: str,
                      expected_exposure_digest: str, expected_disposal_digest: str,
                      now: datetime) -> PaperPortfolioProjection:
    """Aggregate pinned current paper evidence without inference or mutation.

    The snapshot supplies exact current balance, position and pending-order
    evidence. Supplemental exposure rows must reconcile to that snapshot and
    cover every active symbol with a fresh verified correlation assignment.
    The supplied FIFO disposal report must reconcile back to the same
    acquisition quantities and cost basis, but its realized P&L remains in
    the separate hypothetical section. Any mismatch, stale observation,
    unknown flag or incomplete disposal basis returns an abstained projection
    with no actual or hypothetical figures.
    """
    if (type(snapshot) is not PaperRiskSnapshotEvidence
            or type(exposure) is not ExposureEvidence
            or type(disposal) is not DisposalReport):
        raise TypeError("Validated synthetic snapshot, exposure and disposal evidence required")
    if type(expected_scope) is not Scope or expected_scope.environment is not Environment.PAPER:
        raise ValueError("An explicit paper portfolio scope is required")
    if type(expected_revision) is not int or not 1 <= expected_revision <= 2**63 - 1:
        raise ValueError("A positive bounded portfolio revision is required")
    _digest(expected_snapshot_digest)
    _digest(expected_exposure_digest)
    _digest(expected_disposal_digest)
    checked = utc_time(now)

    issues: set[PortfolioReason] = set()
    snapshot_issues, snapshot_facts = _check_snapshot(
        snapshot, expected_scope, expected_revision, expected_snapshot_digest, checked)
    issues.update(snapshot_issues)
    exposure_issues, exposure_facts = _check_exposure(
        exposure, snapshot, expected_scope, expected_revision, expected_exposure_digest,
        checked)
    issues.update(exposure_issues)
    disposal_issues, hypothetical, disposal_digest = _check_disposal(
        disposal, snapshot, exposure, expected_scope, expected_disposal_digest, checked)
    issues.update(disposal_issues)
    if not issues and (snapshot_facts is None or exposure_facts is None
                       or hypothetical is None):
        issues.add(PortfolioReason.INCONSISTENT_EVIDENCE)

    actual = None
    if not issues:
        assert snapshot_facts is not None and exposure_facts is not None
        exposure_projection = ExposureProjection(
            exposure_facts.gross_notional_aud, exposure_facts.net_notional_aud,
            exposure_facts.held_notional_aud, exposure_facts.pending_notional_aud,
            exposure_facts.planned_loss_aud, exposure_facts.bucket_planned_loss_aud,
        )
        actual = ActualPortfolio(
            snapshot_facts.opening_cash_aud, snapshot_facts.cash_balance_aud,
            snapshot_facts.consumed_cash_aud, snapshot_facts.reserved_cash_aud,
            snapshot_facts.available_cash_before_liabilities_aud,
            snapshot_facts.available_cash_aud, snapshot_facts.outstanding_liabilities_aud,
            snapshot_facts.committed_capital_aud, snapshot_facts.equity_aud,
            snapshot_facts.principal_cost_aud, snapshot_facts.paid_fees_aud,
            snapshot_facts.total_cost_basis_aud,
            snapshot_facts.conservative_position_value_aud,
            snapshot_facts.planned_loss_aud, snapshot_facts.positions,
            snapshot_facts.pending_order_ids, exposure_projection,
        )
    else:
        hypothetical = None
    status = PortfolioStatus.ABSTAINED if issues else PortfolioStatus.COMPLETE
    reasons = tuple(reason for reason in PortfolioReason if reason in issues)
    snapshot_digest = snapshot.sha256
    exposure_digest = exposure.sha256
    digest = canonical_hash({
        "schema_version": _SCHEMA_VERSION,
        "kind": "paper_portfolio_projection",
        "scope": _scope_wire(expected_scope),
        "revision": expected_revision,
        "observed_at": snapshot.observed_at,
        "checked_at": checked,
        "status": status.value,
        "reasons": [reason.value for reason in reasons],
        "snapshot_sha256": snapshot_digest,
        "expected_snapshot_sha256": expected_snapshot_digest,
        "exposure_sha256": exposure_digest,
        "expected_exposure_sha256": expected_exposure_digest,
        "disposal_sha256": disposal_digest,
        "expected_disposal_sha256": expected_disposal_digest,
        "actual": _plain(actual) if actual is not None else None,
        "hypothetical": _plain(hypothetical) if hypothetical is not None else None,
    })
    return PaperPortfolioProjection(
        _SCHEMA_VERSION, expected_scope, expected_revision, snapshot.observed_at, checked,
        status, reasons, snapshot_digest, exposure_digest, disposal_digest, actual,
        hypothetical, digest,
    )
