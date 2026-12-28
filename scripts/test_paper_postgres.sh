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
AI_QUANT_PAPER_TEST_ROOT="$root" AI_QUANT_TEST_PSQL="$psql" \
    PYTHONPATH=src python3 -m unittest tests.integration.test_paper_postgres -v 2>&1 | tee "$root/tests.log"

# Verify committed reservation and cash state survive a full private shutdown/start.
snapshot() {
    "$psql" -X -qAt -h "$root/socket" -p 5432 -U paper_fixture -d postgres \
        -v ON_ERROR_STOP=1 -c "SELECT encode(sha256(convert_to(string_agg(row_to_json(b)::text, ',' ORDER BY environment, sleeve_id), 'UTF8')), 'hex') FROM paper_ledger.balances b; SELECT encode(sha256(convert_to(string_agg(row_to_json(r)::text, ',' ORDER BY environment, sleeve_id, reservation_id), 'UTF8')), 'hex') FROM paper_ledger.reservations r;"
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
echo "Committed reservation and balance snapshots match after restart."
