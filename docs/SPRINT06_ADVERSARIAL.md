# Sprint 06 adversarial qualification evidence

Baseline: `39379e41f519983cc1749e905a8a99039f992a04`. Python 3.12.3. Synthetic local-only inputs; no external data, credentials or orders.

Run offline discovery and the private SQL regression independently:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
git diff --check
# On an existing isolated authority fixture only, with AI_QUANT_DRIVER_TEST_ROOT set:
PYTHONPATH=src PSYCOPG_IMPL=python python -m unittest tests.test_sprint06_adversarial.Sprint06BoundSQLTests -v
```

The offline run discovered 351 tests: 264 passed, 87 skipped (opt-in database and role fixtures), in 2.467 seconds. Three new pure tests passed: 100 seeded exact cash/equity/accounting cases (20270102) using Fraction under a hostile decimal context; pinned revision, stale and future observations; chronological split membership independent of feature and label values, with boundary label purging. Compilation and whitespace checks passed.

## Actual PostgreSQL baseline defects

PostgreSQL 16.16, existing psycopg 3.3.11 pure-Python driver, private Unix socket with no TCP listener, migrations 0001–0007. Four methods executed in 0.585 seconds, six failed assertions including subtests. The independent private server was stopped after testing. No system package or service was installed or modified.

- Canonical bound admission accepted a grant whose pinned preimage omitted instrument, quantity, entry and planned-loss fields.
- Financial strings replaced by JSON integers passed coercive SQL extraction and still admitted.
- False notional and planned-loss values were accepted without recomputing independent risk totals.
- Two separately granted same-group 100 AUD notional orders against a 100 AUD group limit both consumed despite the second using stale cash and commitments.
- A distinct case with refreshed cash 899, commitment 101 and planned risk 6 also consumed a second 100 AUD same-group order. This isolates grouped exposure from stale-snapshot detection.
- Two internally valid terminal positions with reuse of a fill identity across orders were both projected; the conservative Python sleeve projection rejects this overlap.

The first three scenarios require a pre-existing synthetic grant from the trusted authorizer; they are not unauthorized access or role escalation. Regression tests require fail-closed independent validation and no additional reservation or position projection. No source changes were made on this review track. Integration needs a measured green run against corrected migrations.

## Residual limits

Pure snapshot and chronological validation require independent trusted evidence, current revision and permission sources. Neither hash identity nor fixture grants establish real user identity, external market provenance, live account eligibility, independent portfolio risk or model qualification. No production adversarial fixture or release gate is claimed. LIVE_TRADING_ENABLED=false; RELEASE_QUALIFIED=false.

## Integrated result

The corrected migrations 0008–0009 passed all four driver methods against the actual private PostgreSQL fixture. The full G11 workload also passed 10,000 unique seeded interleavings, 20,000 repeat checks and both observed F11 lock orders with no duplicate local effects or overspending. The accepted scope is synthetic paper atomic concurrency, not external execution. See the [receipt](evidence/G11-PAPER-20261228.json) and [acceptance register](ROADMAP_ACCEPTANCE.md).
