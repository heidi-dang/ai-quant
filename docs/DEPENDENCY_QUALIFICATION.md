# Initial dependency qualification

Observed 2026-12-28 UTC. Scope: the first deterministic offline paper milestone, as described in [the roadmap](MASTER_ROADMAP.md), WP01–WP04 and gates G01, G02 and G13. These are read-only source and host observations, not accepted work packages, successful builds, or release qualification.

## Candidate source register

Each tag below resolved through its upstream GitHub commit endpoint to the full commit shown. Licence files and manifests were retrieved by full commit, not a branch, and their decoded bytes were hashed. The links identify the exact reviewed files. Historical roadmap prefixes were also resolved; they are provenance, not recommended runtime versions. The PostgreSQL release is selected to match the observed local client major/minor; it is not a declaration that the distro package is identical to the upstream source.

| Component | Stable-labelled release candidate and reviewed commit | Source licence and evidence | Python/runtime declaration | Proposed scope |
| --- | --- | --- | --- | --- |
| PostgreSQL | [REL_16_16 / 16.16](https://github.com/postgres/postgres/commit/c0534eb02de050ac1035ad7b3ad7c3f02980f153) | [PostgreSQL licence (COPYRIGHT)](https://github.com/postgres/postgres/blob/c0534eb02de050ac1035ad7b3ad7c3f02980f153/COPYRIGHT); GitHub repository metadata says NOASSERTION, so the file is the basis | [configure.ac](https://github.com/postgres/postgres/blob/c0534eb02de050ac1035ad7b3ad7c3f02980f153/configure.ac) declares 16.16 | Required for durable financial ledger; isolated server fixture evidence is distinct from system installation and service qualification |
| psycopg | [3.3.11](https://github.com/psycopg/psycopg/commit/96b0d4b07a059950d5ee211225c8847b3fe62c3a) | [LGPL-3.0-only manifest and licence](https://github.com/psycopg/psycopg/blob/96b0d4b07a059950d5ee211225c8847b3fe62c3a/LICENSE.txt) | [psycopg/pyproject.toml](https://github.com/psycopg/psycopg/blob/96b0d4b07a059950d5ee211225c8847b3fe62c3a/psycopg/pyproject.toml): >=3.10; pure Python package requires typing-extensions on <3.13, tzdata on Windows, libpq at runtime; exact optional C/binary extras 3.3.11 | Candidate direct driver, prefer pure Python using the existing system libpq for initial acceptance; no pool or binary extras needed initially |
| CCXT | [v4.5.99](https://github.com/ccxt/ccxt/commit/9bcbe46a2dda750cd6cb908b647a7b798ed94c69) | [MIT](https://github.com/ccxt/ccxt/blob/9bcbe46a2dda750cd6cb908b647a7b798ed94c69/LICENSE.txt) | [pyproject.toml](https://github.com/ccxt/ccxt/blob/9bcbe46a2dda750cd6cb908b647a7b798ed94c69/pyproject.toml): >=3.10; requests, cryptography, aiohttp, certifi, typing-extensions and additional native/network dependencies, with ranges and platform markers | Deferred until authorized public data and venue-specific contracts; unnecessary for synthetic replay |
| FastAPI | [0.169.1](https://github.com/fastapi/fastapi/commit/daed8bb9bb6b89cfff877aa7014fe82d6352add1) | [MIT](https://github.com/fastapi/fastapi/blob/daed8bb9bb6b89cfff877aa7014fe82d6352add1/LICENSE) | [pyproject.toml](https://github.com/fastapi/fastapi/blob/daed8bb9bb6b89cfff877aa7014fe82d6352add1/pyproject.toml): >=3.11; Starlette >=1.6.0, AnyIO >=4.1.0, Pydantic >=2.9.0 and typing/telemetry requirements | Deferred until API/UI; test Starlette/FastMCP compatibility in a separate lock before adding MCP extras |

The CCXT and FastAPI GitHub releases are the latest non-prerelease releases returned by the API on the observed date (published 2026-12-24 and 2026-12-27 respectively). Their manifests classify maturity as beta; release selection does not imply proven runtime stability. PostgreSQL and psycopg had no GitHub Releases API entry; exact tags were resolved via Git commit endpoints, and psycopg's published package metadata was checked independently. Psycopg's tag reference is distinct from its resolved commit. Historical prefixes in roadmap section 18 expand as follows: PostgreSQL `9a96fa1fb5bb237355a81ae9580365c4193bb0fe`, CCXT `4c78eaf0e4c209b75e55f2b173ebc772331b4148`, FastAPI `daed8bb9bb6b89cfff877aa7014fe82d6352add1`. The first two differ from the chosen release commits.

### Reviewed source-file SHA-256

| Source | Licence file | Manifest |
| --- | --- | --- |
| PostgreSQL | `3d6af92ff8a4c2cdf69afb1cf44edea727922f5cd0cf8b5f72b11cdecac8fdfd` | `0233af4c2a8f75ff8ca5138310a27728dff205b0037512641eebd5eb1a97def6` |
| psycopg | `e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118` | `17eccaa014daea52dbf0a31f92da5344181c0aa6def158968ebc156cf95cdc61` |
| CCXT | `1086fddb6d4084c1d5ef1175ff9e524c574a4c5b27255258911a58d8b9efa39c` | `d8b3d5b54b5b46f68c09fc9d22f1e7e484aae674e287432ccae77adea1289a1a` |
| FastAPI | `4ec89ffc81485b97fec584b2d4a961032eeffe834453894fd9c1274906cc744e` | `5212592a0afe35df382892184c7936aad88c934a9710298f8ef9b3c6dacb6a68` |

### Published artifact checksum metadata

These are upstream-advertised SHA-256 digests, not independently downloaded and verified distribution archives. The PyPI responses also confirmed versions, Python requirements and licence expressions consistent with the pinned manifests; the wheel and sdist records were not yanked. No artifact was installed or downloaded.

| Metadata source | Artifact | Advertised SHA-256 |
| --- | --- | --- |
| [PostgreSQL checksum](https://ftp.postgresql.org/pub/source/v16.16/postgresql-16.16.tar.bz2.sha256) | postgresql-16.16.tar.bz2 | `9d5cd8633043b75740d5d59749c6b7365e6aeb53c47098b1a5e80bb18f87881a` |
| [PyPI psycopg 3.3.11](https://pypi.org/pypi/psycopg/3.3.11/json) | psycopg-3.3.11-py3-none-any.whl | `df7bcaeacddfe33dd05bf8d83b1ea575af3a1f79346f6a675f5f78d32eccc94e` |
| | psycopg-3.3.11.tar.gz | `4def5804265c295cf4ceb25687864f9e1dcb10960d2aa3696f00976e8c4583c4` |
| [PyPI CCXT 4.5.99](https://pypi.org/pypi/ccxt/4.5.99/json) | ccxt-4.5.99-py3-none-any.whl | `d5d7de14bc3ca35375d2da5fe0c87f41c38812119c1125413ea53b8fe871448c` |
| | ccxt-4.5.99.tar.gz | `ec566ce71cbbbaad0e5626e920530e05796135fa815aacc331406877088da19b` |
| [PyPI FastAPI 0.169.1](https://pypi.org/pypi/fastapi/0.169.1/json) | fastapi-0.169.1-py3-none-any.whl | `36fc8b54417050d6f22dda732c604764e0a433130430019cca8b9ade5ebca995` |
| | fastapi-0.169.1.tar.gz | `2c3bdf812f96a5c4da374312e888acf53616422f1bd37245ad012d8fd8fb1538` |

## Existing CI and project pins

At baseline `3048c591d8b145f1c84b698d66c0af7a38b4588f`, the project declares Python >=3.12,<3.14 and no third-party Python runtime dependencies. CI uses a Python 3.12/3.13 matrix on `ubuntu-latest` with exact action commits. Both action commits resolved upstream and GitHub's licence endpoint reported MIT at each selected ref. Their action manifests and package lock blobs exist:

| Action | Commit | action.yml Git blob | package-lock.json Git blob |
| --- | --- | --- | --- |
| [checkout](https://github.com/actions/checkout/commit/11d5960a326750d5838078e36cf38b85af677262) | `11d5960a326750d5838078e36cf38b85af677262` | `24e73e5a12126edc2adb9e5cd1bf245ce85bde56` | `aef29d3bce5069236ea8ed92827834d6381f2685` |
| [setup-python](https://github.com/actions/setup-python/commit/a26af69be951a213d495a4c3e4e4022e16d87065) | `a26af69be951a213d495a4c3e4e4022e16d87065` | `efa8de904209196588db1453bdb44079b3c393d7` | `6b05a120102011adbcff08268da05dfb6689a8ac` |

These are existing immutable action pins, not reviewed transitive dependency locks, and the runner image and Python patch versions are floating. No workflow changed. CI success on any exact integration commit is separate evidence.

## Host observations

Read-only commands: OS release, `uname -m`, `nproc`, `free -h`, `df -h .`, `python3 -V`, `dpkg-query`, `psql --version`, `pg_config --version`, Python distribution metadata lookup and server executable availability under standard install paths.

- Ubuntu 24.04.5 LTS, x86_64, 12 logical CPUs; 15 GiB memory total (13 GiB available) and 4 GiB swap; 75 GB filesystem free of 96 GB at observation.
- Python 3.12.3 is within the declared range; 3.13 was not tested locally in this scope.
- Installed `postgresql-client-16` and `libpq5`: `16.16-0ubuntu0.24.04.1`. Client and pg_config report 16.16. The `postgresql-16` server package is **not installed**, and the standard postgres executable was absent. The system package observation alone is not a PostgreSQL-server acceptance test. The local APT metadata candidate for private extraction is `postgresql-16_16.16-0ubuntu0.24.04.1_amd64.deb`, SHA-256 `bf1f4e1f6b755ce4da092cfb0abe4ff997d3e72083f8232b6eaa1e20b1ad792c` (metadata observed using apt-cache, not independently hashing the package in this worktree).
- psycopg, psycopg2, CCXT and FastAPI distribution metadata were not installed in the observed system interpreter. Source manifest Python compatibility is plausible, not verified dependency resolution/import.
- Separate sprint integration evidence: the integration run verified that the Ubuntu package digest above matched APT metadata, privately extracted it with `dpkg-deb -x`, and observed postgres/initdb 16.16. With `PG_BINDIR` and `PG_SHAREDIR` pointing to the extracted tree, `bash scripts/test_paper_postgres.sh` passed 13/13 tests in 0.588s; committed reservation and balance snapshots matched after restart (integration receipt reported separately). No global server installation or psycopg installation was performed. This establishes actual server availability for that fixture, not a driver import, clean installation, persistent service, complete production concurrency or recovery gate.
- Capacity is an observation, not a performance, isolation or throughput benchmark.

No host changes, service starts, software installation, account access, orders, paid resources, raw market data collection or proprietary source copying occurred in this qualification worktree. The separate private server fixture is recorded above.

## Rights and distribution

PostgreSQL and MIT licences are permissive but require applicable copyright/licence notices when distributing covered material. Psycopg is LGPL-3.0-only; assess notice, corresponding library source and relinking/modification obligations for the actual distribution model, including any binary extras. This is a preliminary source-licence inventory, not a legal review of all transitive dependencies, compiled artifacts or product distribution.

The smallest replay uses only project-authored synthetic fixtures. CCXT's source MIT licence does not convey rights in venue data. All external market-data collection, retention, processing, training, redistribution, export and derivative-data rights remain UNKNOWN and denied until recorded per source and purpose against current provider terms. No external dataset is enabled or acquired by this review. TradingView data is excluded per the roadmap; no market subscription, provider credentials or account access were used. Provider eligibility, demo and live routes remain out of scope and disabled.

## Remaining acceptance work

| WP | Verified evidence | Outstanding requirement |
| --- | --- | --- |
| WP01 / G01 | Full source commits, source-file digests and advertised direct artifact checksums; existing action pins resolve | Authorize and verify clean source/artifact acquisition; complete direct/transitive source and system package provenance, checksum verification and reproducible rebuild |
| WP02 / G02 | Four source licences identified; market-data rights denied by scope | Complete dependency/SBOM licence inventory and notices; implement and test purpose-specific data denial/retraction; qualify provider rights only if enabled |
| WP03 / G01 | Manifest requirements intersect the observed Python version | Resolve and hash-lock smallest core (driver and its actual dependencies), verify isolated installation/import/SQL smoke; separate future adapter/UI/MCP/simulation locks, conflict and vulnerability scans |
| WP04 / G13 | Host capacity and configured interpreter observed; client/libpq installed and private server fixture reported | Isolated server/role/database and paper runtime identity, explicit environment config, credential absence and egress denial under adversarial tests; measure actual host performance later |

Do not expand the initial dependency set merely because these candidates are available. Keep CCXT, FastAPI and all later roadmap frameworks/references out of the first offline paper runtime unless separately justified and qualified. The private server fixture provides a narrow integration route without global installation; a persistent service and the Python driver still require separate authorization and verification before the corresponding durable runtime gates can pass. Until the relevant evidence exists, G01, G02, G13 and WP01–WP04 remain unqualified; `LIVE_TRADING_ENABLED=false` and `RELEASE_QUALIFIED=false`.

## Sprint 03 CI action maintenance

The previous action pins are historical baseline evidence. The CI workflow now pins [checkout v5](https://github.com/actions/checkout/commit/fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09) and [setup-python v6](https://github.com/actions/setup-python/commit/ece7cb06caefa5fff74198d8649806c4678c61a1), whose exact action manifests declare Node 24. Exact candidate CI verification remains distinct from broader dependency qualification.
