#!/usr/bin/env bash
# Reuse an existing hash-locked driver; no downloads or package installs.
set -euo pipefail
umask 077
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
bin=${PG_BINDIR:-/usr/lib/postgresql/16/bin}
python=${PYTHON_TEST_BIN:-python3}
share_args=()
if [[ -n ${PG_SHAREDIR:-} ]]; then
    share_args=(-L "$PG_SHAREDIR")
fi
if [[ $(id -u) == 0 ]]; then
    echo "Run the private driver fixture as a non-root user" >&2
    exit 77
fi
for tool in postgres initdb pg_ctl; do
    if [[ ! -x "$bin/$tool" ]]; then
        echo "Missing PostgreSQL 16 fixture prerequisite: $tool" >&2
        exit 77
    fi
done
if [[ $("$bin/postgres" --version) != "postgres (PostgreSQL) 16."* ]]; then
    echo "Expected PostgreSQL 16" >&2
    exit 77
fi
"$python" -I -c 'import psycopg; assert psycopg.__version__ == "3.3.11", "Expected existing locked psycopg==3.3.11"'
root=$(mktemp -d /tmp/ai-quant-driver.XXXXXXXX)
mkdir "$root/socket" "$root/home"
printf 'Private reconciled driver fixture and evidence retained at %s\n' "$root"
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
"${clean[@]}" "$bin/initdb" "${share_args[@]}" -D "$root/data" --username=paper_driver_fixture \
    --auth-local=trust --auth-host=reject --no-locale --encoding=UTF8 >"$root/initdb.log" 2>&1
"${clean[@]}" "$bin/pg_ctl" -D "$root/data" -l "$root/server.log" \
    -o "-c listen_addresses='' -c unix_socket_directories=$root/socket -c unix_socket_permissions=0700 -c port=5432 -c timezone=UTC" \
    -w start >"$root/start.log" 2>&1
started=1
cd "$repo"
"${clean[@]}" "PSYCOPG_IMPL=python" "AI_QUANT_RECONCILED_DRIVER_ROOT=$root" "PYTHONPATH=$repo/src" \
    "$python" -m unittest tests.integration.test_paper_reconciled_admission_driver -v 2>&1 | tee "$root/tests.log"
