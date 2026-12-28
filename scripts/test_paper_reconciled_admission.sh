#!/usr/bin/env bash
# Creates a non-listening throwaway cluster and retains its logs and files.
set -euo pipefail
umask 077
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
bin=${PG_BINDIR:-/usr/lib/postgresql/16/bin}
psql=${PG_TEST_PSQL:-/usr/lib/postgresql/16/bin/psql}
share_args=()
if [[ -n ${PG_SHAREDIR:-} ]]; then
    share_args=(-L "$PG_SHAREDIR")
fi
for tool in initdb postgres pg_ctl; do
    if [[ ! -x "$bin/$tool" ]]; then
        printf 'PostgreSQL 16 server test prerequisite missing: %s\n' "$bin/$tool" >&2
        exit 77
    fi
done
if [[ ! -x "$psql" ]]; then
    printf 'PostgreSQL client prerequisite missing: %s\n' "$psql" >&2
    exit 77
fi
if [[ $("$bin/postgres" --version) != "postgres (PostgreSQL) 16."* ]]; then
    echo "Expected PostgreSQL 16" >&2
    exit 77
fi
if [[ $(id -u) == 0 ]]; then
    echo "Run this isolated test as a non-root user" >&2
    exit 77
fi
root=$(mktemp -d /tmp/ai-quant-pg.XXXXXXXX)
mkdir "$root/socket"
printf 'Private PostgreSQL fixture and evidence retained at %s\n' "$root"
started=0
cleanup() {
    if [[ $started == 1 ]] || { [[ -d "$root/data" ]] && "$bin/pg_ctl" -D "$root/data" status >/dev/null 2>&1; }; then
        "$bin/pg_ctl" -D "$root/data" -m fast -w stop >>"$root/stop.log" 2>&1
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# Avoid inheriting connection options or credentials from the user's shell.
unset PGHOST PGHOSTADDR PGPORT PGDATABASE PGUSER PGPASSWORD PGPASSFILE PGSERVICE PGSERVICEFILE PGOPTIONS PGREQUIREAUTH
export LC_ALL=C
"$bin/initdb" "${share_args[@]}" -D "$root/data" --username=paper_fixture --auth-local=trust \
    --auth-host=reject --no-locale --encoding=UTF8 >"$root/initdb.log" 2>&1
"$bin/pg_ctl" -D "$root/data" -l "$root/server.log" \
    -o "-c listen_addresses='' -c unix_socket_directories=$root/socket -c unix_socket_permissions=0700 -c port=5432 -c timezone=UTC" \
    -w start >"$root/start.log" 2>&1
started=1
"$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -f "$repo/database/migrations/0001_paper_ledger.sql" >"$root/migration.log" 2>&1
cd "$repo"
# Verify the original migration first. The terminal audit FK adds another layer
# of TRUNCATE protection, so its original exact-error test belongs to schema v1.
AI_QUANT_PAPER_TEST_ROOT="$root" AI_QUANT_TEST_PSQL="$psql" \
    PYTHONPATH=src python3 -m unittest tests.integration.test_paper_postgres -v 2>&1 | tee "$root/reservation-tests.log"

query() {
    "$psql" -X -qAt -h "$root/socket" -p 5432 -U paper_fixture -d postgres -v ON_ERROR_STOP=1 -c "$1"
}
query "INSERT INTO paper_ledger.sleeves (environment,sleeve_id,opening_cash_aud,capital_limit_aud) VALUES ('paper','migration-existing',100,80); SELECT paper_ledger.reserve('paper','migration-existing','before-upgrade',repeat('a',64),40);" >"$root/upgrade-seed.log"
legacy_snapshot() {
    query "SELECT environment,sleeve_id,available_cash_aud,reserved_cash_aud,remaining_capital_aud,reservation_count FROM paper_ledger.balances ORDER BY environment,sleeve_id;"
}
legacy_snapshot >"$root/before-migration.txt"
"$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -f "$repo/database/migrations/0002_paper_settlement.sql" >>"$root/migration.log" 2>&1
legacy_snapshot >"$root/after-migration.txt"
cmp "$root/before-migration.txt" "$root/after-migration.txt"
echo "Existing reservation accounting preserved by migration 0002."
AI_QUANT_PAPER_TEST_ROOT="$root" AI_QUANT_TEST_PSQL="$psql" \
    PYTHONPATH=src python3 -m unittest tests.integration.test_paper_settlement -v 2>&1 | tee "$root/tests.log"

# Migration 0003 must leave existing reservation/settlement records unchanged.
legacy_snapshot >"$root/before-events-migration.txt"
"$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -f "$repo/database/migrations/0003_paper_events.sql" >>"$root/migration.log" 2>&1
legacy_snapshot >"$root/after-events-migration.txt"
cmp "$root/before-events-migration.txt" "$root/after-events-migration.txt"
echo "Existing financial balances preserved by migration 0003."
AI_QUANT_PAPER_TEST_ROOT="$root" AI_QUANT_TEST_PSQL="$psql" \
    PYTHONPATH=src python3 -m unittest tests.integration.test_paper_events -v 2>&1 | tee "$root/events-tests.log"

# Migration 0004 must leave legacy financial records intact.
legacy_snapshot >"$root/before-authority-migration.txt"
"$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -f "$repo/database/migrations/0004_paper_authority.sql" >>"$root/migration.log" 2>&1
legacy_snapshot >"$root/after-authority-migration.txt"
cmp "$root/before-authority-migration.txt" "$root/after-authority-migration.txt"
echo "Existing financial balances preserved by migration 0004."
AI_QUANT_PAPER_TEST_ROOT="$root" AI_QUANT_TEST_PSQL="$psql" \
    PYTHONPATH=src python3 -m unittest tests.integration.test_paper_authority -v 2>&1 | tee "$root/authority-tests.log"

# Apply the reader bound without rewriting historical records.
legacy_snapshot >"$root/before-event-bound-migration.txt"
"$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -f "$repo/database/migrations/0005_paper_event_replay_bound.sql" >>"$root/migration.log" 2>&1
legacy_snapshot >"$root/after-event-bound-migration.txt"
cmp "$root/before-event-bound-migration.txt" "$root/after-event-bound-migration.txt"
AI_QUANT_PAPER_TEST_ROOT="$root" AI_QUANT_TEST_PSQL="$psql" \
    PYTHONPATH=src python3 -m unittest tests.test_sprint04_adversarial.Sprint04InboxBoundTests -v 2>&1 | tee "$root/event-bound-tests.log"

# Migration 0006 must preserve the original financial state and journal.
legacy_snapshot >"$root/before-position-migration.txt"
"$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -f "$repo/database/migrations/0006_paper_position_acquisition.sql" >>"$root/migration.log" 2>&1
legacy_snapshot >"$root/after-position-migration.txt"
cmp "$root/before-position-migration.txt" "$root/after-position-migration.txt"
echo "Existing financial balances preserved by migration 0006."
AI_QUANT_PAPER_TEST_ROOT="$root" AI_QUANT_TEST_PSQL="$psql" \
    PYTHONPATH=src python3 -m unittest tests.integration.test_paper_positions -v 2>&1 | tee "$root/position-tests.log"

# Apply all previous migrations without modifying their files or evidence.
for migration in "$repo"/database/migrations/000[7-9]_*.sql; do
    "$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
        -v ON_ERROR_STOP=1 -f "$migration" >>"$root/migration.log" 2>&1
done
legacy_snapshot >"$root/before-risk-snapshot-migration.txt"
"$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -f "$repo/database/migrations/0010_paper_risk_snapshot.sql" >>"$root/migration.log" 2>&1
legacy_snapshot >"$root/after-risk-snapshot-migration.txt"
cmp "$root/before-risk-snapshot-migration.txt" "$root/after-risk-snapshot-migration.txt"
echo "Existing financial balances preserved by migration 0010."
AI_QUANT_PAPER_TEST_ROOT="$root" AI_QUANT_TEST_PSQL="$psql" \
    PYTHONPATH=src python3 -m unittest tests.integration.test_paper_risk_snapshot -v 2>&1 | tee "$root/risk-snapshot-tests.log"

# Prior migrations and receipts remain immutable.
"$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -f "$repo/database/migrations/0011_paper_recovery_journal.sql" >>"$root/migration.log" 2>&1
legacy_snapshot >"$root/before-reconciled-admission-migration.txt"
"$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -f "$repo/database/migrations/0012_paper_reconciled_admission.sql" >>"$root/migration.log" 2>&1
legacy_snapshot >"$root/after-reconciled-admission-migration.txt"
cmp "$root/before-reconciled-admission-migration.txt" "$root/after-reconciled-admission-migration.txt"
echo "Existing financial balances preserved by migration 0012."
AI_QUANT_PAPER_TEST_ROOT="$root" AI_QUANT_TEST_PSQL="$psql" \
    PYTHONPATH=src python3 -m unittest tests.integration.test_paper_reconciled_admission -v 2>&1 | tee "$root/reconciled-admission-tests.log"

# Verify all committed evidence survives a full private shutdown/start.
snapshot() {
    "$psql" -X -qAt -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
        -v ON_ERROR_STOP=1 -c "SELECT encode(sha256(convert_to(string_agg(row_to_json(b)::text, ',' ORDER BY environment, sleeve_id), 'UTF8')), 'hex') FROM paper_ledger.balances b; SELECT encode(sha256(convert_to(string_agg(row_to_json(r)::text, ',' ORDER BY environment, sleeve_id, reservation_id), 'UTF8')), 'hex') FROM paper_ledger.reservations r; SELECT encode(sha256(convert_to(string_agg(row_to_json(s)::text, ',' ORDER BY environment, sleeve_id, settlement_id), 'UTF8')), 'hex') FROM paper_ledger.settlements s; SELECT encode(sha256(convert_to(string_agg(row_to_json(j)::text, ',' ORDER BY environment, sleeve_id, settlement_id, account_code), 'UTF8')), 'hex') FROM paper_ledger.settlement_journal j; SELECT encode(sha256(convert_to(string_agg(row_to_json(e)::text, ',' ORDER BY environment, sleeve_id, reservation_id, source_seq), 'UTF8')), 'hex') FROM paper_ledger.event_inbox e; SELECT encode(sha256(convert_to(string_agg(row_to_json(m)::text, ',' ORDER BY environment,sleeve_id,version), 'UTF8')), 'hex') FROM paper_ledger.mandates m; SELECT encode(sha256(convert_to(string_agg(row_to_json(a)::text, ',' ORDER BY environment,sleeve_id,authorization_id), 'UTF8')), 'hex') FROM paper_ledger.authorizations a; SELECT encode(sha256(convert_to(string_agg(row_to_json(c)::text, ',' ORDER BY environment,sleeve_id,authorization_id), 'UTF8')), 'hex') FROM paper_ledger.authorization_receipts c; SELECT encode(sha256(convert_to(string_agg(row_to_json(v)::text, ',' ORDER BY environment,sleeve_id,version,revoked_epoch), 'UTF8')), 'hex') FROM paper_ledger.mandate_revocations v; SELECT encode(sha256(convert_to(string_agg(row_to_json(s)::text, ',' ORDER BY environment,sleeve_id), 'UTF8')), 'hex') FROM paper_ledger.authority_state s; SELECT encode(sha256(convert_to(string_agg(row_to_json(p)::text, ',' ORDER BY environment,sleeve_id,reservation_id), 'UTF8')), 'hex') FROM paper_ledger.position_acquisitions p; SELECT encode(sha256(convert_to(string_agg(row_to_json(b)::text, ',' ORDER BY environment,sleeve_id,venue,symbol), 'UTF8')), 'hex') FROM paper_ledger.position_balances b; SELECT encode(sha256(convert_to(string_agg(row_to_json(b)::text, ',' ORDER BY environment,sleeve_id,reservation_id), 'UTF8')), 'hex') FROM paper_ledger.bound_risk_receipts b; SELECT encode(sha256(convert_to(string_agg(row_to_json(f)::text, ',' ORDER BY environment,sleeve_id,fill_id), 'UTF8')), 'hex') FROM paper_ledger.position_fill_identities f; SELECT encode(sha256(convert_to(string_agg(row_to_json(s)::text, ',' ORDER BY environment,sleeve_id,snapshot_id), 'UTF8')), 'hex') FROM paper_ledger.risk_snapshots s; SELECT encode(sha256(convert_to(string_agg(row_to_json(s)::text, ',' ORDER BY environment,sleeve_id), 'UTF8')), 'hex') FROM paper_ledger.sleeves s; SELECT encode(sha256(convert_to(string_agg(row_to_json(j)::text, ',' ORDER BY environment,sleeve_id,reservation_id,sequence), 'UTF8')), 'hex') FROM paper_ledger.recovery_journal j; SELECT encode(sha256(convert_to(string_agg(row_to_json(a)::text, ',' ORDER BY environment,sleeve_id,authorization_id), 'UTF8')), 'hex') FROM paper_ledger.reconciled_admission_receipts a;"
}
snapshot >"$root/before-restart.txt"
"$bin/pg_ctl" -D "$root/data" -m fast -w stop >"$root/restart.log" 2>&1
started=0
"$bin/pg_ctl" -D "$root/data" -l "$root/server.log" \
    -o "-c listen_addresses='' -c unix_socket_directories=$root/socket -c unix_socket_permissions=0700 -c port=5432 -c timezone=UTC" \
    -w start >>"$root/restart.log" 2>&1
started=1
snapshot >"$root/after-restart.txt"
cmp "$root/before-restart.txt" "$root/after-restart.txt"
echo "Committed ledger, event inbox, authority, position, reconciliation and reconciled admission snapshots match after restart."

# Verify current, unexpired reconciliations through the actual read boundary
# after restart; superseded/expired records remain immutable historical data.
verified=$("$psql" -X -qAt -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -c "SELECT count(*)>0 AND bool_and(r.state_json=paper_ledger.verify_risk_snapshot(r.environment,r.sleeve_id,r.snapshot_id,r.version,r.state_revision,r.snapshot_digest)) FROM paper_ledger.risk_snapshots r JOIN paper_ledger.sleeves s USING(environment,sleeve_id) WHERE r.state_revision=s.risk_state_revision AND r.expires_at>clock_timestamp() AND NOT EXISTS(SELECT 1 FROM paper_ledger.risk_snapshots newer WHERE newer.environment=r.environment AND newer.sleeve_id=r.sleeve_id AND newer.version>r.version);")
printf '%s\n' "$verified" >"$root/restart-verify.txt"
[[ $verified == t ]]
echo "Current unexpired risk snapshots verified through the database after restart."

# Replay exact historical admissions as the restricted role after restart.
replayed=$("$psql" -X -qAt -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
    -v ON_ERROR_STOP=1 -c "SET ROLE ai_quant_paper_reconciled_admitter; SELECT count(*)>0 AND bool_and(NOT paper_ledger.consume_reconciled_authorization(environment,sleeve_id,authorization_id,reservation_id,intent_digest,mandate_version,epoch,commitment_aud,candidate_json,snapshot_id,snapshot_version,snapshot_state_revision,snapshot_digest)) FROM paper_ledger.reconciled_admission_receipts;")
printf '%s\n' "$replayed" >"$root/restart-reconciled-replay.txt"
[[ $replayed == t ]]
snapshot >"$root/after-reconciled-replay.txt"
cmp "$root/after-restart.txt" "$root/after-reconciled-replay.txt"
echo "Exact historical reconciled admissions replayed without effects after restart."
