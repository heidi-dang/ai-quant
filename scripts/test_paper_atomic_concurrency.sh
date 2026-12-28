#!/usr/bin/env bash
# Opt-in G11/WP35 real-PostgreSQL fixture. No installs/downloads/network.
set -euo pipefail
umask 077
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
bin=${PG_BINDIR:-/usr/lib/postgresql/16/bin}
psql=${PG_TEST_PSQL:-/usr/lib/postgresql/16/bin/psql}
python=${PYTHON_TEST_BIN:-python3}
cases=${AI_QUANT_G11_CASES:-10000}
seed=${AI_QUANT_G11_SEED:-20261228}
lanes=${AI_QUANT_G11_LANES:-8}
share_args=()
if [[ -n ${PG_SHAREDIR:-} ]]; then
    share_args=(-L "$PG_SHAREDIR")
fi
if [[ $(id -u) == 0 ]]; then
    echo "Run the private fixture as a non-root user" >&2
    exit 77
fi
for tool in postgres initdb pg_ctl; do
    if [[ ! -x "$bin/$tool" ]]; then
        echo "PostgreSQL 16 fixture prerequisite missing: $tool" >&2
        exit 77
    fi
done
if [[ $("$bin/postgres" --version) != "postgres (PostgreSQL) 16."* || ! -x "$psql" ]]; then
    echo "Expected PostgreSQL 16 server and psql client" >&2
    exit 77
fi
# Reuse an already hash-locked private driver environment; never install here.
"$python" -I -c 'import psycopg; assert psycopg.__version__ == "3.3.11", "Expected existing locked psycopg==3.3.11"'
root=$(mktemp -d /tmp/ai-quant-pg.XXXXXXXX)
mkdir "$root/socket" "$root/home"
printf 'Private G11 PostgreSQL fixture and evidence retained at %s\n' "$root"
clean=(env -i "PATH=/usr/bin:/bin" "HOME=$root/home" "LC_ALL=C")
started=0
cleanup() {
    if [[ $started == 1 ]] || { [[ -d "$root/data" ]] && "${clean[@]}" "$bin/pg_ctl" -D "$root/data" status >/dev/null 2>&1; }; then
        "${clean[@]}" "$bin/pg_ctl" -D "$root/data" -m fast -w stop >>"$root/stop.log" 2>&1
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"${clean[@]}" "$bin/initdb" "${share_args[@]}" -D "$root/data" --username=paper_fixture \
    --auth-local=trust --auth-host=reject --no-locale --encoding=UTF8 >"$root/initdb.log" 2>&1
"${clean[@]}" "$bin/pg_ctl" -D "$root/data" -l "$root/server.log" \
    -o "-c listen_addresses='' -c unix_socket_directories=$root/socket -c unix_socket_permissions=0700 -c port=5432 -c timezone=UTC -c max_connections=100 -c log_min_error_statement=panic" \
    -w start >"$root/start.log" 2>&1
started=1
query=("${clean[@]}" "$psql" -X -w -qAt -h "$root/socket" -p 5432 -U paper_fixture -d postgres -v ON_ERROR_STOP=1)
# Include the strict candidate migration when it exists in the integrated tree;
# the receipt identifies exactly which migrations were applied.
for migration in "$repo"/database/migrations/[0-9][0-9][0-9][0-9]_*.sql; do
    sha256sum "$migration" >>"$root/migration-hashes.txt"
    "${query[@]}" -f "$migration" >>"$root/migration.log" 2>&1
done
"${query[@]}" <<'SQL' >>"$root/migration.log"
CREATE ROLE paper_g11_admin LOGIN INHERIT NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS;
CREATE ROLE paper_g11_authorizer LOGIN INHERIT NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS;
CREATE ROLE paper_g11_admitter LOGIN INHERIT NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS;
GRANT ai_quant_paper_mandate_admin TO paper_g11_admin WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;
GRANT ai_quant_paper_authorizer TO paper_g11_authorizer WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;
SQL
if grep -q "0012_" "$root/migration-hashes.txt"; then
    "${query[@]}" <<'SQL' >>"$root/migration.log"
CREATE ROLE paper_g11_reconciler LOGIN INHERIT NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS;
GRANT ai_quant_paper_reconciler TO paper_g11_reconciler WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;
GRANT ai_quant_paper_reconciled_admitter TO paper_g11_admitter WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;
SQL
else
    "${query[@]}" -c "GRANT ai_quant_paper_admitter TO paper_g11_admitter WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;" >>"$root/migration.log"
fi
cd "$repo"
"${clean[@]}" "PSYCOPG_IMPL=python" "PYTHONPATH=$repo/src" \
    "AI_QUANT_G11_ROOT=$root" "AI_QUANT_G11_CASES=$cases" "AI_QUANT_G11_SEED=$seed" "AI_QUANT_G11_LANES=$lanes" \
    "$python" -m unittest tests.integration.test_paper_atomic_concurrency -v 2>&1 | tee "$root/tests.log"
