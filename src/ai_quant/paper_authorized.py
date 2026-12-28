"""Narrow admission boundary for the disposable paper authorization fixture.

Only a pre-existing grant from the independently held database authorizer
can be consumed. A research candidate alone grants no permission. There is
no external order submission or general-purpose role/connection management.
"""

from datetime import timedelta, timezone

from ai_quant.paper_postgres import _identity
from ai_quant.paper_workflow import FixtureRequest, ReservationReceipt, _admit


def consume_authorized_fixture(connection, request: FixtureRequest, *,
                               authorization_id: str, mandate_version: int,
                               epoch: int) -> ReservationReceipt:
    """Validate the candidate and atomically consume a matching fixture grant.

    The database verifies the current mandate epoch and expiry using its own
    clock. A false created flag refers only to an existing historical receipt.
    The supplied connection must already descend from the private test role.
    Independent owner identity and actual policy authentication remain open.
    """
    if (type(mandate_version) is not int or type(epoch) is not int
            or not 1 <= mandate_version <= 2**63 - 1 or not 1 <= epoch <= 2**63 - 1):
        raise ValueError("Explicit positive mandate version and epoch required")
    authorization_id = _identity(authorization_id)
    info = connection.info
    if (type(info.host) is not str or not info.host.startswith("/")
            or getattr(info, "hostaddr", "") or info.dbname != "ai_quant_paper_authority_fixture"
            or info.user != "paper_authorized_admitter_fixture" or connection.autocommit is not True):
        raise ValueError("Expected a private Unix-socket paper admission fixture")
    admission = _admit(request)
    assert admission.intent is not None and admission.intent_digest is not None and admission.intent_wire is not None
    intent = admission.intent
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user, clock_timestamp()")
            identity, current_time = cursor.fetchone()
            if identity != "ai_quant_paper_admitter":
                raise ValueError("Expected the restricted paper admission role")
            # The grant is independently bounded by the database clock. Also
            # refuse a new consumption attempt with historical candidate data.
            current_time = current_time.astimezone(timezone.utc)
            evidence_times = (request.admission_at, request.snapshot.observed_at,
                              request.proposal.observed_at, request.instrument_observed_at)
            if (any(not timedelta(0) <= current_time - stamp <= timedelta(seconds=60)
                    for stamp in evidence_times) or current_time >= request.proposal.expires_at):
                raise ValueError("Paper admission candidate is no longer current")
            cursor.execute(
                "SELECT paper_ledger.consume_bound_authorization(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                ("paper", intent.scope.sleeve, authorization_id, intent.order_id,
                 admission.intent_digest, mandate_version, epoch, admission.risk.cash_commitment_aud,
                 admission.intent_wire.decode("utf-8")),
            )
            row = cursor.fetchone()
            if row is None or len(row) != 1 or type(row[0]) is not bool:
                raise ValueError("Unexpected paper authorization receipt")
            return ReservationReceipt(intent.order_id, admission.intent_digest, row[0])
