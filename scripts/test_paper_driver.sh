#!/usr/bin/env bash
# Optional hash-locked driver smoke in a new private environment and Unix-socket cluster.
set -euo pipefail
umask 077
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
bin=${PG_BINDIR:-/usr/lib/postgresql/16/bin}
share_args=()
if [[ -n ${PG_SHAREDIR:-} ]]; then
    share_args=(-L "$PG_SHAREDIR")
fi
python=${PYTHON_TEST_BIN:-python3}
if [[ $(id -u) == 0 ]]; then
    echo "Run this private test as a non-root user" >&2
    exit 77
fi
"$python" -I -c 'import sys; assert sys.platform == "linux" and sys.implementation.name == "cpython" and (3,12) <= sys.version_info[:2] <= (3,13), "requires Linux CPython 3.12 or 3.13"'
for tool in postgres initdb pg_ctl; do
    if [[ ! -x "$bin/$tool" ]]; then
        echo "PostgreSQL 16 fixture prerequisite missing: $tool" >&2
        exit 77
    fi
done
if [[ $("$bin/postgres" --version) != "postgres (PostgreSQL) 16."* ]]; then
    echo "Expected PostgreSQL 16" >&2
    exit 77
fi
root=$(mktemp -d /tmp/ai-quant-driver.XXXXXXXX)
mkdir "$root/wheels" "$root/socket" "$root/home"
printf 'Private driver fixture and evidence retained at %s\n' "$root"
# Do not inherit package-index config, proxy credentials, PG settings or Python paths.
clean=(env -i "PATH=$PATH" "HOME=$root/home" "LC_ALL=C" "PIP_CONFIG_FILE=/dev/null")
started=0
cleanup() {
    if [[ $started == 1 ]] || { [[ -d "$root/data" ]] && "${clean[@]}" "$bin/pg_ctl" -D "$root/data" status >/dev/null 2>&1; }; then
        "${clean[@]}" "$bin/pg_ctl" -D "$root/data" -m fast -w stop >>"$root/stop.log" 2>&1
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"${clean[@]}" "$python" -m venv "$root/venv"
venv="$root/venv/bin/python"
lock="$repo/requirements/paper-postgres.txt"
# Fetch exactly the selected artifacts from official PyPI, then install offline.
"${clean[@]}" "$venv" -I -m pip --isolated --disable-pip-version-check download \
    --index-url https://pypi.org/simple --no-cache-dir --only-binary=:all: \
    --require-hashes -r "$lock" --dest "$root/wheels" 2>&1 | tee "$root/download.log"
sha256sum "$root"/wheels/*.whl | tee "$root/wheel-hashes.txt"
"${clean[@]}" "$venv" -I -m pip --isolated --disable-pip-version-check install \
    --no-index --find-links "$root/wheels" --only-binary=:all: --require-hashes \
    -r "$lock" 2>&1 | tee "$root/install.log"
"${clean[@]}" "$venv" -I -m pip --isolated check | tee "$root/pip-check.log"
"${clean[@]}" "$bin/initdb" "${share_args[@]}" -D "$root/data" --username=paper_driver_fixture \
    --auth-local=trust --auth-host=reject --no-locale --encoding=UTF8 >"$root/initdb.log" 2>&1
"${clean[@]}" "$bin/pg_ctl" -D "$root/data" -l "$root/server.log" \
    -o "-c listen_addresses='' -c unix_socket_directories=$root/socket -c unix_socket_permissions=0700 -c port=5432 -c timezone=UTC" \
    -w start >"$root/start.log" 2>&1
started=1
"${clean[@]}" "PSYCOPG_IMPL=python" "$venv" -I "$repo/scripts/smoke_paper_driver.py" "$root/socket" 2>&1 | tee "$root/smoke.log"
"${clean[@]}" "PSYCOPG_IMPL=python" "AI_QUANT_DRIVER_TEST_ROOT=$root" "PYTHONPATH=$repo/src" \
    "$venv" -m unittest tests.integration.test_paper_workflow tests.integration.test_paper_authorized tests.test_sprint05_adversarial.Sprint05AuthorizedDriverTests tests.test_sprint06_adversarial.Sprint06BoundSQLTests tests.test_paper_store_edges -v 2>&1 | tee "$root/workflow.log"

# The reconciled-admission fixture requires a separate private cluster because
# both authority fixtures deliberately use the same fixed database name.
PYTHON_TEST_BIN="$venv" bash "$repo/scripts/test_paper_reconciled_driver.sh"

# A full seeded concurrency qualification reuses the hash-verified driver.
# Only the explicit CI qualification step requests the 10,000-case run.
if [[ ${AI_QUANT_REQUIRE_G11:-0} == 1 ]]; then
    PYTHON_TEST_BIN="$venv" AI_QUANT_G11_CASES=10000 AI_QUANT_G11_SEED=20261228 \
        AI_QUANT_G11_LANES=8 bash "$repo/scripts/test_paper_atomic_concurrency.sh"
fi
