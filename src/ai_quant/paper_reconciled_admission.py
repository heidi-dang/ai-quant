"""Explicit private-driver boundary for independent PAPER reconciliation/admission.

The caller supplies already-open, separate fixture connections and immutable
evidence. Nothing here opens connections, switches roles, invents marks,
issues an implicit grant, refreshes stale evidence, retries a write, or
submits orders. Source digests bind content, not external authenticity.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Context, Decimal, localcontext
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat

from ai_quant.contracts import canonical_json
from ai_quant.domain import Scope, utc_time
from ai_quant.paper_postgres import _amount, _digest, _identity, _paper_sleeve
from ai_quant.paper_workflow import FixtureRequest, _admit


_FIXTURE_DB = "ai_quant_paper_authority_fixture"
_ROLES = {
    "reader": ("paper_reconciled_risk_reader_fixture", "ai_quant_paper_risk_reader"),
    "reconciler": ("paper_reconciled_reconciler_fixture", "ai_quant_paper_reconciler"),
    "authorizer": ("paper_reconciled_authorizer_fixture", "ai_quant_paper_authorizer"),
    "admitter": ("paper_reconciled_admitter_fixture", "ai_quant_paper_reconciled_admitter"),
}
_SOCKET = re.compile(r"/tmp/ai-quant-driver\.[A-Za-z0-9]+/socket")
_MAX_STATE_BYTES = 4 * 1024 * 1024
_MAX_AGE = timedelta(seconds=60)
_MAX_INT = 2**63 - 1
_FIXED = re.compile(r"(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,16})?")
_STATE_KEYS = {
    "schema_version", "kind", "scope", "state_revision", "state_changed_at", "balance",
    "original_open_planned_risk_aud", "original_gross_notional_aud", "position_cost_aud",
    "authority", "orders", "recovery_journal", "complete", "incomplete_reasons",
    "valuation_status", "admission_ready",
}
_BALANCE_KEYS = {
    "opening_cash_aud", "cash_balance_aud", "reserved_cash_aud", "consumed_cash_aud",
    "available_cash_aud", "committed_capital_aud", "capital_limit_aud",
}


def _positive(value: int) -> int:
    if type(value) is not int or not 1 <= value <= _MAX_INT:
        raise ValueError("Explicit positive bounded fixture version/revision required")
    return value


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _wire_object(raw: bytes, digest: str, *, max_bytes: int = _MAX_STATE_BYTES) -> dict:
    _digest(digest)
    if type(raw) is not bytes or not 0 < len(raw) <= max_bytes:
        raise ValueError("Expected bounded immutable fixture wire bytes")
    if not hmac.compare_digest(_hash(raw), digest):
        raise ValueError("Fixture wire digest mismatch")
    try:
        body = json.loads(raw.decode("utf-8"))
        if type(body) is not dict or canonical_json(body) != raw:
            raise ValueError("Noncanonical fixture wire object")
    except (UnicodeError, TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid canonical fixture wire") from exc
    return body


def _money(value: object, *, aggregate: bool = False) -> Decimal:
    if type(value) is not str or _FIXED.fullmatch(value) is None:
        raise ValueError("Expected exact fixed-point fixture wire amount")
    amount = Decimal(value)
    if aggregate:
        if not _ZERO <= amount <= Decimal("1000000000000000"):
            raise ValueError("Fixture aggregate outside bounded wire range")
        return amount
    return _amount(amount)


_ZERO = Decimal(0)


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"environment": "paper", "sleeve": _paper_sleeve(scope)}


def _timestamp_wire(value: object) -> datetime:
    if type(value) is not str:
        raise ValueError("Expected canonical UTC timestamp")
    parsed = utc_time(datetime.fromisoformat(value))
    if json.loads(canonical_json(parsed)) != value:
        raise ValueError("Expected canonical UTC timestamp")
    return parsed


def _validate_state(scope: Scope, revision: int, raw: bytes, digest: str,
                    observed_at: datetime, complete: bool) -> dict:
    body = _wire_object(raw, digest)
    if (set(body) != _STATE_KEYS or body["schema_version"] != 1
            or type(body["schema_version"]) is not int
            or body["kind"] != "paper-ledger-risk-state" or body["scope"] != _scope_wire(scope)
            or type(body["state_revision"]) is not int or body["state_revision"] != revision
            or type(complete) is not bool or body["complete"] is not complete
            or body["admission_ready"] is not False
            or body["valuation_status"] not in ("not_applicable", "unvalued")
            or type(body["orders"]) is not list or len(body["orders"]) > 1000
            or type(body["incomplete_reasons"]) is not list
            or complete != (not body["incomplete_reasons"])
            or _timestamp_wire(body["state_changed_at"]) > observed_at):
        raise ValueError("Fixture risk state scope, revision or completeness mismatch")
    balance = body["balance"]
    if type(balance) is not dict or set(balance) != _BALANCE_KEYS:
        raise ValueError("Unexpected fixture balance schema")
    opening, gross, reserved, consumed, available, committed, limit = (
        _money(balance[key]) for key in ("opening_cash_aud", "cash_balance_aud",
            "reserved_cash_aud", "consumed_cash_aud", "available_cash_aud",
            "committed_capital_aud", "capital_limit_aud")
    )
    _money(body["original_open_planned_risk_aud"], aggregate=True)
    _money(body["original_gross_notional_aud"], aggregate=True)
    cost = _money(body["position_cost_aud"])
    if complete:
        with localcontext(Context(prec=80)):
            if (opening - consumed != gross or gross - reserved != available
                    or reserved + consumed != committed or committed > limit or cost != consumed
                    or (consumed > 0 and body["valuation_status"] != "unvalued")):
                raise ValueError("Complete fixture state contains inconsistent cash or position cost")
    return body


def _private_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("Expected owner-private fixture socket directory")


def _connection_guard(connection, capability: str) -> tuple[str, str]:
    login, role = _ROLES[capability]
    info = connection.info
    if (type(info.host) is not str or _SOCKET.fullmatch(info.host) is None
            or getattr(info, "hostaddr", "") or info.dbname != _FIXTURE_DB or info.user != login
            or info.port != 5432 or connection.autocommit is not True):
        raise ValueError("Expected the separate private Unix-socket paper fixture connection")
    try:
        socket = Path(info.host)
        _private_directory(socket.parent)
        _private_directory(socket)
        entry = (socket / ".s.PGSQL.5432").lstat()
        if not stat.S_ISSOCK(entry.st_mode) or entry.st_uid != os.getuid():
            raise ValueError("Expected owner-private PostgreSQL socket")
    except OSError as exc:
        raise ValueError("Private fixture socket unavailable") from exc
    return login, role


@contextmanager
def _actor_cursor(connection, capability: str):
    login, role = _connection_guard(connection, capability)
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SELECT session_user,current_user,current_database(),"
                           "inet_server_addr(),current_setting('listen_addresses')")
            if cursor.fetchone() != (login, role, _FIXTURE_DB, None, ""):
                raise ValueError("Expected the explicit independent restricted paper role")
            yield cursor


def _one_bool(cursor, context: str) -> bool:
    row = cursor.fetchone()
    if row is None or len(row) != 1 or type(row[0]) is not bool:
        raise ValueError(f"Unexpected {context} receipt")
    return row[0]


@dataclass(frozen=True, slots=True)
class LedgerObservation:
    scope: Scope
    revision: int
    state_wire: bytes
    state_digest: str
    observed_at: datetime
    complete: bool

    def __post_init__(self) -> None:
        _paper_sleeve(self.scope)
        _positive(self.revision)
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))
        _validate_state(self.scope, self.revision, self.state_wire, self.state_digest,
                        self.observed_at, self.complete)


@dataclass(frozen=True, slots=True)
class SnapshotPin:
    scope: Scope
    snapshot_id: str
    version: int
    state_revision: int
    snapshot_digest: str
    state_digest: str
    reconciliation_evidence_digest: str
    observed_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        _paper_sleeve(self.scope)
        _identity(self.snapshot_id)
        _positive(self.version)
        _positive(self.state_revision)
        for value in (self.snapshot_digest, self.state_digest, self.reconciliation_evidence_digest):
            _digest(value)
        observed = utc_time(self.observed_at)
        expires = utc_time(self.expires_at)
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "expires_at", expires)
        if not timedelta(0) < expires - observed <= _MAX_AGE:
            raise ValueError("Explicit bounded reconciliation expiration required")


@dataclass(frozen=True, slots=True)
class SnapshotReceipt:
    pin: SnapshotPin
    created: bool


@dataclass(frozen=True, slots=True)
class ReconciledAdmissionReceipt:
    scope: Scope
    authorization_id: str
    order_id: str
    intent_digest: str
    commitment_aud: Decimal
    mandate_version: int
    epoch: int
    snapshot_pin: SnapshotPin
    consumed_at: datetime
    recorded_at: datetime
    created: bool


def read_ledger_observation(connection, scope: Scope) -> LedgerObservation:
    """Read exact locked database state under the independent risk-reader role."""
    sleeve = _paper_sleeve(scope)
    with _actor_cursor(connection, "reader") as cursor:
        cursor.execute("SELECT state_revision,state_json,state_digest,complete "
                       "FROM paper_ledger.read_risk_state(%s,%s)", ("paper", sleeve))
        row = cursor.fetchone()
        if row is None or len(row) != 4 or type(row[1]) is not str:
            raise ValueError("Unexpected locked paper state receipt")
        cursor.execute("SELECT clock_timestamp()")
        observed, = cursor.fetchone()
        return LedgerObservation(scope, row[0], row[1].encode("utf-8"),
                                 row[2], utc_time(observed), row[3])


def authorize_fixture_candidate(connection, request: FixtureRequest, *, authorization_id: str,
                                mandate_version: int, epoch: int, expires_at: datetime) -> bool:
    """Explicit independently authorized fixture grant, never implicit admission."""
    authorization_id = _identity(authorization_id)
    _positive(mandate_version)
    _positive(epoch)
    expires_at = utc_time(expires_at)
    admission = _admit(request)
    if not request.admission_at < expires_at <= request.proposal.expires_at:
        raise ValueError("Grant expiry must be explicitly bounded by the candidate")
    with _actor_cursor(connection, "authorizer") as cursor:
        cursor.execute("SELECT paper_ledger.authorize_intent(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                       ("paper", _paper_sleeve(request.proposal.scope), authorization_id,
                        request.order_id, admission.intent_digest, mandate_version, epoch,
                        expires_at, admission.risk.cash_commitment_aud))
        created = _one_bool(cursor, "paper grant")
        if created:
            cursor.execute("SELECT clock_timestamp()")
            now, = cursor.fetchone()
            now = utc_time(now)
            evidence_times = (request.admission_at, request.snapshot.observed_at,
                              request.proposal.observed_at, request.instrument_observed_at)
            if (now >= expires_at or any(not timedelta(0) <= now - stamp <= _MAX_AGE
                                         for stamp in evidence_times)):
                raise ValueError("Candidate is no longer current for a new fixture grant")
        return created


def record_reconciliation(connection, observation: LedgerObservation, *, snapshot_id: str,
                          version: int, expires_at: datetime, reconciliation_evidence_digest: str,
                          unknown_liabilities: bool, outstanding_liabilities_aud: Decimal) -> SnapshotReceipt:
    """Persist an explicit independent reconciliation, not a valuation or grant.

    The caller must independently establish the source evidence digest and
    zero-known-liability status. A matching database state alone does not
    authenticate that source.
    """
    if type(observation) is not LedgerObservation or not observation.complete:
        raise ValueError("Complete independently supplied ledger observation required")
    _identity(snapshot_id)
    _positive(version)
    _digest(reconciliation_evidence_digest)
    expiry = utc_time(expires_at)
    if (not timedelta(0) < expiry - observation.observed_at <= _MAX_AGE
            or unknown_liabilities is not False
            or _amount(outstanding_liabilities_aud) != _ZERO):
        raise ValueError("Explicit bounded reconciliation and known zero liabilities required")
    sleeve = _paper_sleeve(observation.scope)
    with _actor_cursor(connection, "reconciler") as cursor:
        cursor.execute("SELECT paper_ledger.record_risk_snapshot(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                       ("paper", sleeve, snapshot_id, version, observation.revision,
                        observation.observed_at, expiry, observation.state_wire.decode("utf-8"),
                        observation.state_digest, reconciliation_evidence_digest, unknown_liabilities,
                        outstanding_liabilities_aud))
        created = _one_bool(cursor, "paper reconciliation")
        cursor.execute("SELECT state_revision,observed_at,expires_at,state_json,state_digest,"
                       "reconciliation_evidence_digest,snapshot_json,snapshot_digest,"
                       "unknown_liabilities,outstanding_liabilities_aud,ledger_reconciled,admission_ready "
                       "FROM paper_ledger.risk_snapshots WHERE environment=%s AND sleeve_id=%s "
                       "AND snapshot_id=%s AND version=%s", ("paper", sleeve, snapshot_id, version))
        row = cursor.fetchone()
        if (row is None or len(row) != 12
                or row[:6] != (observation.revision, observation.observed_at, expiry,
                               observation.state_wire.decode("utf-8"), observation.state_digest,
                               reconciliation_evidence_digest)
                or type(row[6]) is not str or row[8] is not False
                or type(row[9]) is not Decimal or row[9] != _ZERO
                or row[10] is not True or row[11] is not False):
            raise ValueError("Immutable paper reconciliation receipt differs from observation")
        header = _wire_object(row[6].encode("utf-8"), row[7], max_bytes=4096)
        expected = {"schema_version": 1, "kind": "paper-ledger-reconciliation",
            "scope": _scope_wire(observation.scope), "snapshot_id": snapshot_id, "version": version,
            "state_revision": observation.revision, "observed_at": observation.observed_at,
            "expires_at": expiry, "state_digest": observation.state_digest,
            "reconciliation_evidence_digest": reconciliation_evidence_digest, "unknown_liabilities": False,
            "outstanding_liabilities_aud": "0", "ledger_reconciled": True, "admission_ready": False}
        if canonical_json(expected) != canonical_json(header):
            raise ValueError("Immutable reconciliation header differs from exact pin")
        pin = SnapshotPin(observation.scope, snapshot_id, version, observation.revision, row[7],
                          observation.state_digest, reconciliation_evidence_digest,
                          observation.observed_at, expiry)
        if created:
            cursor.execute("SELECT clock_timestamp()")
            now, = cursor.fetchone()
            if not observation.observed_at <= utc_time(now) < expiry:
                raise ValueError("Reconciliation expired before driver transaction completion")
        return SnapshotReceipt(pin, created)


def verify_reconciliation(connection, pin: SnapshotPin) -> bytes:
    """Verify the current pinned snapshot under the independent risk-reader role."""
    if type(pin) is not SnapshotPin:
        raise TypeError("Explicit immutable snapshot pin required")
    sleeve = _paper_sleeve(pin.scope)
    with _actor_cursor(connection, "reader") as cursor:
        cursor.execute("SELECT paper_ledger.verify_risk_snapshot(%s,%s,%s,%s,%s,%s)",
                       ("paper", sleeve, pin.snapshot_id, pin.version, pin.state_revision, pin.snapshot_digest))
        row = cursor.fetchone()
        if row is None or len(row) != 1 or type(row[0]) is not str:
            raise ValueError("Unexpected verified reconciliation bytes")
        wire = row[0].encode("utf-8")
        _validate_state(pin.scope, pin.state_revision, wire, pin.state_digest, pin.observed_at, True)
        cursor.execute("SELECT state_digest,reconciliation_evidence_digest,observed_at,expires_at,snapshot_digest "
                       "FROM paper_ledger.risk_snapshots WHERE environment=%s AND sleeve_id=%s "
                       "AND snapshot_id=%s AND version=%s", ("paper", sleeve, pin.snapshot_id, pin.version))
        if cursor.fetchone() != (pin.state_digest, pin.reconciliation_evidence_digest,
                                 pin.observed_at, pin.expires_at, pin.snapshot_digest):
            raise ValueError("Verified database snapshot differs from the complete pin")
        cursor.execute("SELECT clock_timestamp()")
        now, = cursor.fetchone()
        if not pin.observed_at <= utc_time(now) < pin.expires_at:
            raise ValueError("Verified reconciliation is no longer current")
        return wire


def consume_reconciled_fixture(connection, request: FixtureRequest, *, authorization_id: str,
                               mandate_version: int, epoch: int, snapshot_pin: SnapshotPin) -> ReconciledAdmissionReceipt:
    """Consume only the explicitly pinned grant, then verify the exact receipt.

    A false created flag is historical acknowledgement only. No stale snapshot
    refresh, reauthorization, retry or alternate admission method is attempted.
    Independent valuation and production owner authentication remain outside
    this synthetic fixture contract.
    """
    _identity(authorization_id)
    _positive(mandate_version)
    _positive(epoch)
    if type(snapshot_pin) is not SnapshotPin:
        raise TypeError("Explicit immutable snapshot pin required")
    admission = _admit(request)
    scope = request.proposal.scope
    if scope != snapshot_pin.scope:
        raise ValueError("Snapshot pin does not belong to the candidate scope")
    sleeve = _paper_sleeve(scope)
    wire = admission.intent_wire.decode("utf-8")
    amount = admission.risk.cash_commitment_aud
    with _actor_cursor(connection, "admitter") as cursor:
        cursor.execute("SELECT paper_ledger.consume_reconciled_authorization("
                       "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                       ("paper", sleeve, authorization_id, request.order_id, admission.intent_digest,
                        mandate_version, epoch, amount, wire, snapshot_pin.snapshot_id, snapshot_pin.version,
                        snapshot_pin.state_revision, snapshot_pin.snapshot_digest))
        created = _one_bool(cursor, "reconciled paper admission")
        cursor.execute("SELECT reservation_id,intent_digest,candidate_json,commitment_aud,"
                       "mandate_version,epoch,snapshot_id,snapshot_version,snapshot_state_revision,"
                       "snapshot_digest,state_digest,reconciliation_evidence_digest,"
                       "snapshot_observed_at,snapshot_expires_at,consumed_at,recorded_at "
                       "FROM paper_ledger.reconciled_admission_receipts WHERE environment=%s AND sleeve_id=%s "
                       "AND authorization_id=%s", ("paper", sleeve, authorization_id))
        row = cursor.fetchone()
        expected = (request.order_id, admission.intent_digest, wire, amount, mandate_version, epoch,
                    snapshot_pin.snapshot_id, snapshot_pin.version, snapshot_pin.state_revision,
                    snapshot_pin.snapshot_digest, snapshot_pin.state_digest,
                    snapshot_pin.reconciliation_evidence_digest, snapshot_pin.observed_at,
                    snapshot_pin.expires_at)
        if row is None or len(row) != 16 or row[:14] != expected or type(row[3]) is not Decimal:
            raise ValueError("Persisted reconciled admission differs from exact grant and snapshot")
        consumed_at = utc_time(row[14])
        recorded_at = utc_time(row[15])
        deadline = min(snapshot_pin.expires_at, request.proposal.expires_at,
                       *(stamp + _MAX_AGE for stamp in (request.admission_at,
                           request.snapshot.observed_at, request.proposal.observed_at,
                           request.instrument_observed_at)))
        if not snapshot_pin.observed_at <= consumed_at <= recorded_at < deadline:
            raise ValueError("Persisted reconciled admission timestamp violates its bound")
        if created:
            cursor.execute("SELECT clock_timestamp()")
            now, = cursor.fetchone()
            if not recorded_at <= utc_time(now) < deadline:
                raise ValueError("Reconciled admission expired before driver transaction completion")
        return ReconciledAdmissionReceipt(scope, authorization_id, request.order_id,
            admission.intent_digest, amount, mandate_version, epoch, snapshot_pin,
            consumed_at, recorded_at, created)
