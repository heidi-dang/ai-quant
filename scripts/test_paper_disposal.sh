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

cd "$repo"
for migration in database/migrations/00{01..13}_*.sql; do
    "$psql" -X -h "$root/socket" -p 5432 -U paper_fixture -d postgres -v ON_ERROR_STOP=1 -f "$migration" >>"$root/migration.log" 2>&1
done
AI_QUANT_PAPER_TEST_ROOT="$root" AI_QUANT_TEST_PSQL="$psql" PYTHONPATH=src python3 -m unittest tests.integration.test_paper_disposal -v 2>&1 | tee "$root/tests.log"
snapshot() {
    for relation in hypothetical_disposals hypothetical_disposal_fills hypothetical_fifo_matches hypothetical_fifo_lots hypothetical_disposal_journal hypothetical_disposal_balances balances; do
        "$psql" -X -qAt -h "$root/socket" -p 5432 -U paper_fixture -d postgres -v ON_ERROR_STOP=1 -c "SELECT encode(sha256(convert_to(coalesce(string_agg(row_to_json(r)::text,',' ORDER BY row_to_json(r)::text),''),'UTF8')),'hex') FROM paper_ledger.$relation r;"
    done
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
echo "Seven durable disposal and accounting relation hashes match after restart."
replay=$("$psql" -X -qAt -h "$root/socket" -p 5432 -U paper_fixture -d postgres -v ON_ERROR_STOP=1 -c     "SET ROLE ai_quant_paper_disposal_recorder; SELECT paper_ledger.record_hypothetical_disposal(environment,sleeve_id,evidence_json,evidence_digest) FROM paper_ledger.hypothetical_disposals ORDER BY sleeve_id,disposal_id LIMIT 1;")
[[ "$replay" == f ]]
snapshot >"$root/after-replay.txt"
cmp "$root/before-restart.txt" "$root/after-replay.txt"
echo "Exact historical replay after restart produced no changed evidence."
