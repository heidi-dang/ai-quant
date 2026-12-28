"""Run only against a private socket fixture created by test_paper_driver.sh."""

from decimal import Decimal
from importlib import metadata
from pathlib import Path
import os
import stat
import sys

import psycopg
from psycopg import pq


def main() -> None:
    socket = Path(sys.argv[1])
    if (
        socket != socket.resolve()
        or socket.name != "socket"
        or socket.parent.parent != Path("/tmp")
        or not socket.parent.name.startswith("ai-quant-driver.")
        or not socket.is_dir()
        or socket.parent.stat().st_uid != os.getuid()
        or stat.S_IMODE(socket.parent.stat().st_mode) != 0o700
    ):
        raise ValueError("private fixture socket directory required")
    if metadata.version("psycopg") != "3.3.11" or pq.__impl__ != "python":
        raise RuntimeError("wrong driver distribution or implementation")
    if sys.version_info[:2] == (3, 12):
        assert metadata.version("typing-extensions") == "4.16.0"
    else:
        try:
            metadata.version("typing-extensions")
        except metadata.PackageNotFoundError:
            pass
        else:
            raise RuntimeError("unexpected Python 3.13 dependency")
    for name in ("psycopg-c", "psycopg-binary", "psycopg-pool", "ccxt", "fastapi"):
        try:
            metadata.version(name)
        except metadata.PackageNotFoundError:
            pass
        else:
            raise RuntimeError(f"unexpected optional dependency: {name}")

    amount = Decimal("123456789012345678.123456789012345678")
    with psycopg.connect(host=str(socket), port=5432, dbname="postgres",
                         user="paper_driver_fixture", connect_timeout=5) as conn:
        assert conn.info.server_version // 10000 == 16
        assert conn.execute("SELECT inet_server_addr() IS NULL").fetchone() == (True,)
        assert conn.execute("SHOW listen_addresses").fetchone() == ("",)
        conn.execute("CREATE TABLE driver_smoke (amount numeric NOT NULL)")
        conn.execute("INSERT INTO driver_smoke VALUES (%s)", (amount,))
        conn.commit()
        conn.execute("INSERT INTO driver_smoke VALUES (%s)", (Decimal("0.01"),))
        conn.rollback()
        assert conn.execute("SELECT amount FROM driver_smoke").fetchall() == [(amount,)]
        assert type(conn.execute("SELECT amount FROM driver_smoke").fetchone()[0]) is Decimal
        print(f"Python {sys.version.split()[0]}, psycopg {psycopg.__version__}, "
              f"implementation {pq.__impl__}, libpq {pq.version()}, server {conn.info.server_version}")
    print("Verified private Unix socket, exact decimal adaptation, commit and rollback; no extras.")


if __name__ == "__main__":
    main()
