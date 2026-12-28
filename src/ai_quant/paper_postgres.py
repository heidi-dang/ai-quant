"""Explicit PostgreSQL fixture adapter for the offline paper subledger.

This adapter neither opens a connection nor submits orders. A caller supplies
an isolated, local-only synthetic database connection. It is not the future
independent ledger authority or a production database configuration.
"""

from decimal import Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN, localcontext
import re

from ai_quant.domain import Environment, Scope

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_CONTEXT = Context(prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
                   capitals=1, clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow])
_MAX = Decimal("1000000000000")
_ZERO = Decimal(0)


def _identity(value: str) -> str:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Invalid fixture identity")
    return value


def _digest(value: str) -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Expected lowercase SHA-256 digest")
    return value


def _amount(value: Decimal, *, positive: bool = False) -> Decimal:
    if type(value) is not Decimal:
        raise TypeError("Paper ledger amounts require exact Decimal values")
    if (not value.is_finite() or value.is_signed() or value > _MAX
            or not -16 <= value.as_tuple().exponent <= 12 or (positive and value <= _ZERO)):
        raise ValueError("Unsupported paper ledger amount")
    return value


def _paper_sleeve(scope: Scope) -> str:
    if type(scope) is not Scope or scope.environment is not Environment.PAPER:
        raise ValueError("Only explicit paper fixture scopes are supported")
    return scope.sleeve


class PaperPostgresFixtureStore:
    """Use a caller-provided DB-API connection with explicit transactions.

    The named database and role are reserved for the disposable test harness.
    No network address, default database or caller-controlled DSN is accepted.
    The underlying SQL functions also enforce paper scope and cash limits.
    """

    def __init__(self, connection) -> None:
        info = connection.info
        if (type(info.host) is not str or not info.host.startswith("/")
                or getattr(info, "hostaddr", "") or info.dbname != "ai_quant_paper_fixture"
                or info.user != "paper_fixture" or connection.autocommit is not True):
            raise ValueError("Expected an isolated Unix-socket paper fixture connection")
        self._connection = connection

    def reserve(self, scope: Scope, reservation_id: str, proposal_digest: str,
                commitment_aud: Decimal) -> bool:
        sleeve = _paper_sleeve(scope)
        parameters = ("paper", sleeve, _identity(reservation_id), _digest(proposal_digest),
                      _amount(commitment_aud, positive=True))
        with self._connection.transaction():
            with self._connection.cursor() as cursor:
                cursor.execute("SELECT paper_ledger.reserve(%s,%s,%s,%s,%s)", parameters)
                row = cursor.fetchone()
                if row is None or len(row) != 1 or type(row[0]) is not bool:
                    raise ValueError("Unexpected reservation receipt")
                return row[0]

    def settle(self, scope: Scope, reservation_id: str, proposal_digest: str,
               original_commitment_aud: Decimal, settlement_id: str, evidence_digest: str,
               terminal_status: str, spend_aud: Decimal, fee_aud: Decimal) -> bool:
        sleeve = _paper_sleeve(scope)
        reservation_id = _identity(reservation_id)
        proposal_digest = _digest(proposal_digest)
        commitment = _amount(original_commitment_aud, positive=True)
        spend = _amount(spend_aud)
        fee = _amount(fee_aud)
        if type(terminal_status) is not str or terminal_status not in ("filled", "cancelled", "rejected"):
            raise ValueError("Unsupported confirmed paper terminal status")
        if terminal_status == "filled" and spend == _ZERO:
            raise ValueError("A filled order requires positive spend")
        if terminal_status == "rejected" and (spend != _ZERO or fee != _ZERO):
            raise ValueError("A rejected order cannot consume capital")
        with localcontext(_CONTEXT):
            if spend + fee > commitment:
                raise ValueError("Settlement cannot exceed its reservation")
        parameters = ("paper", sleeve, reservation_id, _identity(settlement_id),
                      _digest(evidence_digest), terminal_status, spend, fee)
        with self._connection.transaction():
            with self._connection.cursor() as cursor:
                cursor.execute(
                    "SELECT proposal_digest, commitment_aud FROM paper_ledger.reservations "
                    "WHERE environment=%s AND sleeve_id=%s AND reservation_id=%s",
                    ("paper", sleeve, reservation_id),
                )
                prior = cursor.fetchone()
                if prior is None or prior != (proposal_digest, commitment):
                    raise ValueError("Settlement does not match the recorded immutable reservation")
                cursor.execute("SELECT paper_ledger.settle(%s,%s,%s,%s,%s,%s,%s,%s)", parameters)
                row = cursor.fetchone()
                if row is None or len(row) != 1 or type(row[0]) is not bool:
                    raise ValueError("Unexpected settlement receipt")
                return row[0]
