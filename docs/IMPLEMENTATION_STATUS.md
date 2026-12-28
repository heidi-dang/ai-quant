# Implementation status

The [V10.1 roadmap](MASTER_ROADMAP.md) is the baseline specification. Its original design-only status has been preserved. This file records subsequent engineering progress.

## Current scope

First milestone: offline domain definitions, paper-only risk validation, and deterministic tests. No real-money execution, no exchange credentials, no external data collection, and no application deployment.

The final product target is market-connected: authorized real market data, validated exchange adapters, independent research and risk, paper/demo qualification, and separately authorized live readiness where permitted. None of these later integration stages is claimed complete by the current offline implementation.

| Work package | Status | Evidence |
| --- | --- | --- |
| WP01 Immutable upstream baselines | Pending | Upstream dependency pins and licences remain to be qualified. |
| WP02 Licences and data rights | Pending | No third-party code or market datasets are included. |
| WP03 Dependency compatibility | In development | Standard-library-only Python core; CI on 3.12 and 3.13. |
| WP05 Repository architecture | In development | Initial modular structure and isolated domain contracts. |
| WP07 Domain schema | In development | Exact decimal inputs, UTC timestamps, explicit scope and four validated mandate values. |
| WP08 CI harness | In development | 22 offline tests pass on Python 3.12.3 (local host). |

## Initial paper-risk reference

The first implementation checks a synthetic AUD-quoted long spot candidate against a reconciled snapshot and the four mandate values. The decision includes notional, estimated planned loss, the cash commitment, and explicit rejection reasons. It separately checks current cash, capital already committed, per-position and aggregate planned risk. The single-process reservation book serializes access, returns the same receipt for an identical accepted proposal, rejects conflicting reuse of its identifier, and groups new reservations for the same instrument so a different group identifier cannot bypass their combined cap.

The policy ceilings of 10% notional, 1% planned loss and 3% aggregate planned risk are roadmap paper benchmarks, not personal trading advice. A 60-second freshness boundary is a temporary synthetic test policy. Neither is a production qualification. The probability and cost buffer are inputs, not validated model predictions.

Local verification: 22 tests pass, including malformed financial values, stale/future observations, environment isolation, capital and cash limits, duplicate identifiers, concurrency and exact arithmetic. Python compilation passed. The reservation book is transient, has no fills or releases, does not identify existing instrument positions, and is not a durable authoritative ledger. It cannot authorize an exchange order.

Next implementation slice: event and instrument contracts, durable PostgreSQL ledger migrations and atomic transactions, followed by explicit fixture replay and recovery. Dependency and data-rights qualification remain open.

No complete work package or release gate has yet been independently accepted. The production adversarial fixture catalogue has not been executed.

- `LIVE_TRADING_ENABLED=false`
- `RELEASE_QUALIFIED=false`
