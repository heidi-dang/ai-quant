"""Connect the immutable synthetic control journal to a disposable database.

The supplied connection already belongs to a restricted fixture role. Raw
database rows are replayed and verified rather than trusted as state. Neither
this adapter nor its SQL entry point can authorize a trade or release cash.
"""
from hashlib import sha256

from ai_quant.paper_recovery import RecoveryIntent, RecoveryEvent, replay_recovery
from ai_quant.paper_workflow import FixtureRequest, _admit
from ai_quant.recovery_wire import parse_recovery_event, serialize_recovery_event


class PaperRecoveryFixtureStore:
    def __init__(self, connection) -> None:
        info = connection.info
        if (type(info.host) is not str or not info.host.startswith("/")
                or getattr(info, "hostaddr", "") or info.dbname != "ai_quant_paper_authority_fixture"
                or info.user != "paper_authorized_recovery_fixture"
                or connection.autocommit is not True):
            raise ValueError("Expected an isolated paper recovery fixture")
        self._connection = connection

    def _admission(self, request: FixtureRequest, intent: RecoveryIntent):
        if type(intent) is not RecoveryIntent:
            raise TypeError("A typed recovery intent is required")
        admission = _admit(request)
        if admission.intent != intent.paper_intent or request.instrument != intent.instrument:
            raise ValueError("Recovery intent differs from admitted fixture candidate")
        return admission

    def _role(self, cursor):
        cursor.execute("SELECT current_user")
        if cursor.fetchone() != ("ai_quant_paper_recovery_recorder",):
            raise ValueError("Expected restricted recovery recorder role")

    def _records(self, cursor, request: FixtureRequest, intent: RecoveryIntent, admission):
        cursor.execute(
            "SELECT sequence,record_json,record_digest,previous_digest,recovery_intent_digest,"
            "candidate_digest,commitment_aud FROM paper_ledger.recovery_journal "
            "WHERE environment=%s AND sleeve_id=%s AND reservation_id=%s ORDER BY sequence LIMIT 10001",
            ("paper", intent.paper_intent.scope.sleeve, request.order_id))
        rows = cursor.fetchall()
        if len(rows) > 10000:
            raise ValueError("Recovery journal exceeds fixture bound")
        events, digests = [], []
        prior = None
        for index, (seq, text, digest, previous, recovery_digest, candidate_digest, commitment) in enumerate(rows, 1):
            if (type(text) is not str or seq != index or previous != prior
                    or recovery_digest != intent.intent_digest or candidate_digest != admission.intent_digest
                    or commitment != admission.risk.cash_commitment_aud):
                raise ValueError("Stored recovery record scope or predecessor differs")
            raw = text.encode("utf-8")
            if sha256(raw).hexdigest() != digest:
                raise ValueError("Stored recovery record digest differs")
            event = parse_recovery_event(raw)
            if event.sequence != seq:
                raise ValueError("Stored recovery sequence differs")
            events.append(event)
            digests.append(digest)
            prior = digest
        return tuple(events), tuple(digests)

    def recover(self, request: FixtureRequest, intent: RecoveryIntent):
        admission = self._admission(request, intent)
        with self._connection.transaction():
            with self._connection.cursor() as cursor:
                self._role(cursor)
                events, _ = self._records(cursor, request, intent, admission)
                return replay_recovery(intent, events)

    def record(self, request: FixtureRequest, intent: RecoveryIntent, event: RecoveryEvent) -> bool:
        admission = self._admission(request, intent)
        raw = serialize_recovery_event(event)
        with self._connection.transaction():
            with self._connection.cursor() as cursor:
                self._role(cursor)
                events, digests = self._records(cursor, request, intent, admission)
                # Rebuild the old state and verify the proposed transition before
                # appending. A concurrent writer cannot replace the expected
                # predecessor; the database checks it under the sleeve lock.
                replay_recovery(intent, events + (event,))
                if event.sequence <= len(events):
                    predecessor = None if event.sequence == 1 else digests[event.sequence-2]
                else:
                    predecessor = digests[-1] if digests else None
                cursor.execute(
                    "SELECT paper_ledger.append_recovery_record(%s,%s,%s,%s,%s,%s,%s,%s)",
                    ("paper", intent.paper_intent.scope.sleeve, request.order_id, admission.intent_digest,
                     admission.risk.cash_commitment_aud, intent.intent_digest, predecessor, raw.decode("utf-8")))
                result = cursor.fetchone()
                if result is None or len(result) != 1 or type(result[0]) is not bool:
                    raise ValueError("Unexpected recovery record receipt")
                return result[0]
