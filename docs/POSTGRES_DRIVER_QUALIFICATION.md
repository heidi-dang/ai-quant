# Optional paper PostgreSQL driver qualification

2026-12-28 UTC. WP03 narrow dependency scope: Linux CPython 3.12/3.13, pure-Python psycopg using system libpq, no C, binary or pool extras. This is an optional qualification lock, not a new mandatory project dependency. No CCXT, FastAPI, web, MCP or venue integration is introduced. The baseline source and system package provenance is in [dependency qualification](DEPENDENCY_QUALIFICATION.md).

## Exact wheel lock

[requirements/paper-postgres.txt](../requirements/paper-postgres.txt) pins every direct and conditional Python runtime dependency for this scope. It intentionally accepts only the approved wheel hashes, not source distributions. The two PyPI release metadata records report non-yanked universal wheels.

| Package | Full source commit | Advertised and locally verified wheel SHA-256 | Licence |
| --- | --- | --- | --- |
| [psycopg 3.3.11](https://pypi.org/pypi/psycopg/3.3.11/json) | [96b0d4b07a059950d5ee211225c8847b3fe62c3a](https://github.com/psycopg/psycopg/commit/96b0d4b07a059950d5ee211225c8847b3fe62c3a) | `df7bcaeacddfe33dd05bf8d83b1ea575af3a1f79346f6a675f5f78d32eccc94e` | LGPL-3.0-only |
| [typing-extensions 4.16.0](https://pypi.org/pypi/typing-extensions/4.16.0/json) | [f29cd28d8ed7642cafb1d18daf5aa41be6a5c0aa](https://github.com/python/typing_extensions/commit/f29cd28d8ed7642cafb1d18daf5aa41be6a5c0aa) | `481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8` | PSF-2.0 (package metadata) |

The pinned psycopg manifest and downloaded wheel METADATA both declare typing-extensions >=4.6 on Python <3.13; the wheel also declares tzdata on Windows, which is outside this Linux-only lock. Typing-extensions has no runtime dependencies in its wheel METADATA. The resolved marker was evaluated for both Python 3.12 (true) and 3.13 (false) using the installed pip requirement parser. No Python 3.13 interpreter was available for this run, so actual 3.13 installation/import/SQL acceptance remains unverified. There is no supported Windows lock.

Typing-extensions' pinned [LICENSE](https://github.com/python/typing_extensions/blob/f29cd28d8ed7642cafb1d18daf5aa41be6a5c0aa/LICENSE) has SHA-256 `3b2f81fe21d181c499c59a256c8e1968455d6689d269aa85373bfb6af41da3bf`; its [pyproject.toml](https://github.com/python/typing_extensions/blob/f29cd28d8ed7642cafb1d18daf5aa41be6a5c0aa/pyproject.toml) has SHA-256 `78bc1fcc5e354c7586d13a9d3311f1c6475c2de5354b170924ebdbef956a9528`. GitHub's licence detector returned NOASSERTION, while the package metadata explicitly reports PSF-2.0. Both downloaded wheels include their respective licence files. Retain applicable copyright/licence notices, review LGPL library source and relinking/modification obligations for the actual distribution model, and retain the PSF licence obligations before distributing. This is not a full legal review, source-to-wheel reproducibility proof or transitive system-library audit.

## Reproduce the smoke

Prerequisites: Linux non-root account, CPython 3.12 or 3.13 with venv/pip, system libpq, PostgreSQL 16 binaries and share data (a previously authorized private extraction can be supplied instead of a global installation), and network access to the official PyPI package index for artifact acquisition only.

```bash
# For a private server extraction, set PG_BINDIR and PG_SHAREDIR to its binary/share directories.
bash scripts/test_paper_driver.sh
```

Use `PYTHON_TEST_BIN=python3.13` to explicitly exercise the second supported interpreter when available. The script creates a private temporary directory per run, strips inherited environment settings from its subprocesses, downloads with pip hash enforcement and wheel-only resolution from official PyPI, prints the local artifact checksums, then installs from the local wheel directory with `--no-index` and `--require-hashes`. It checks dependency consistency, creates a private temporary cluster with local fixture authentication, rejects host authentication, disables TCP listening, forces the Python driver implementation and stops the fixture on exit. The local directory and logs are retained for evidence; no system package, persistent background process, real database, credentials or external market data is used.

## Observed results

Two fresh isolated Python 3.12.3 virtual environments on Ubuntu 24.04.5 LTS used pip 24.0. Both downloaded wheel SHA-256s matched the above PyPI values; offline install and `pip check` succeeded. The environment contained only the bootstrapped pip and two selected distributions. The actual PostgreSQL fixture used the previously checksum-verified Ubuntu 16.16 private server extraction (not a system server installation) and existing system libpq; driver and server reported libpq/server version 160016.

Both runs verified the actual pure-Python driver import, exact high-precision Decimal parameter binding and round trip, committed write persistence across a rollback of a second write, private Unix-socket connection and absence of unselected driver extras or unrelated frameworks. The second run additionally asserted no TCP listener via SQL server configuration and validated the private socket directory before connecting. Both servers shut down on completion. An independently copied test wheel was deliberately modified by appending bytes; a local-only pip hash-checked download from that fixture failed with the expected hash mismatch, without modifying the authentic artifact or global environment.

The lock regression test failed on the missing file before implementation and passed once the lock was added. The standard test discovery ran 99 tests with 13 expected PostgreSQL fixture skips in the ordinary invocation; 86 passed. The dedicated smoke runs against real PostgreSQL are separate from those skips and the existing ledger acceptance runner.

## Remaining qualification

This closes the optional Python 3.12 driver lock/import/SQL smoke slice, not WP03 or G01 in their entirety. Require actual Python 3.13 acceptance, reproducible system-package and full build provenance, dependency/SBOM vulnerability review and independent production-like least-privilege runtime tests. The driver smoke uses a fixture-only role, not the authoritative ledger application-role privilege model. No OS-enforced egress isolation is claimed from a socket-only SQL smoke. Future core integration may adopt the optional lock only with measured ledger and isolation acceptance. G01/G13 and release qualification remain pending; live trading is disabled.
