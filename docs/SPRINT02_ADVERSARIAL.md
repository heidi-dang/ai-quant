# Sprint 02 workflow and replay adversarial evidence

## Scope and reproduction

Independent Sprint 03 review of the already integrated synthetic candidate, wire replay, OHLCV aggregation and settlement workflow. Baseline `5cb50444c40186f85b886b23c536d52af5127f25`; Python 3.12.3, standard library only. The workflow tests use a recording store to observe its side-effect boundary without a PostgreSQL connection. They are not database integration receipts and cannot establish durable financial authority. No external market data, credentials, exchange orders, network requests or dependency installation was used.

```sh
PYTHONPATH=src python3 -m unittest tests.security.test_sprint02_adversarial -v
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
git diff --check
```

The seeded bar oracle (20261230) independently partitions 100 synthetic trade sequences by source-time interval, verifies all bracketing witness sequences, distinguishes missing intervals, checks OHLC from ordered trades, and sums volume using Fraction under an ambient precision of two and trapped Inexact/Rounded. Each case also denies a replay whose cutoff is moved before the last interval can be closed reliably.

## Evidence map

| Check | Expected behavior | Roadmap relation (partial only) |
| --- | --- | --- |
| Regressing observation time | Final settlement evidence must not precede observation of a fill it confirms. Equal observations and exact retransmission after newer evidence are valid. | I05, I10, I22, I31; F09, F23, F39 |
| Payload mutation boundary | A caller-held mutable payload cannot change the decoded event after successful digest verification. The deterministic fault injection mutates the original dict at the verification/parse boundary, not the verified content or result. | I06, I17, I40; F39, F78 |
| Replay input count | Reject more than 20,000 total wire evidence deliveries including exact duplicates; this is a synthetic resource bound, not a production SLA. | I39; F35, F76 |
| Off-tick/off-lot partial fills | Workflow rejects incompatible instrument lattice before settlement; aligned partial fills below order admission size/notional still work. | I07, I21; F09, F32, F44 |
| Stale/unknown admission | Snapshot stale or unreconciled evidence and expired candidate/instrument checks block reservation and settlement calls for the invalid request. | I10, I31; F23 |
| Settlement identity | Exact wire retry has the same replay and settlement digest; a changed proposal produces a distinct candidate/settlement digest; exact cash is conserved. | I03, I06, I17; F08, F25 |
| Seeded bar oracle | Complete source-time half-open interval membership, exact volume, explicit missing bar, observation cutoff enforcement. | I10, I33, I40; F06, F10 |

## Baseline results

Full discovery executed 170 tests in 1.808 seconds: 137 passing test methods, four failing methods (six failed assertions including subtests) and 29 integration tests skipped because the isolated PostgreSQL/driver harness was not invoked on this track. All 132 pre-existing offline methods passed. This suite adds nine methods, five passing and four failing against the original implementation. Compileall and whitespace checks passed.

The integration regressions are intentionally retained red:

- `test_terminal_evidence_cannot_predate_observation_of_fill`: seq 1 full fill occurs at T+1 but is observed at T+10; seq 2 finalization occurs at T+2 and is observed at T+3. The replay and composed workflow both accept terminal evidence that precedes observation of its required fill.
- `test_verified_event_payload_is_snapshotted_before_parsing`: the original payload is changed after successful digest verification from quantity 2 and price 19 to quantity 1 and price 1. The decoder uses the unverified latter values rather than the original digest-bound evidence.
- `test_replay_total_input_bound_includes_duplicate_events`: 20,001 copies of one valid wire event are processed without rejection. Duplicate delivery is valid within a bounded synthetic workload but must not bypass the total delivery limit.
- `test_workflow_rejects_off_tick_and_off_lot_partial_fills`: tick 0.01 and lot 0.01 instrument metadata was respected at order admission, but settlement accepts partial fills at price 19.001 or quantity 0.005 and passes a terminal receipt toward the store. An aligned quantity 0.01 at price 19 remains valid despite falling below the order-level minimum quantity/notional.

No source file was modified in this review track. These findings require a measured green result on the integrated source fixes.

## Residual limits

Synthetic event hashes prove content equality, not authenticity, and the recording store merely captures attempted method calls, not transaction results. The composite request uses a caller-supplied historical admission timestamp and snapshot; it is not a live or durable independent risk decision. A separate authoritative ledger must enforce cross-request grouped risk and capital, authenticate evidence, record all intermediate lifecycle events, reconcile unknowns, and fence independent writers. The bar receipt recomputes internal trade integrity, not external completeness or rights; the manifest pin, authorized dataset identity and current permissions must be established upstream. Replay event limits alone do not bound arbitrary iterator stalls or input construction costs. Production adversarial fixtures and release gates remain unqualified. LIVE_TRADING_ENABLED=false; RELEASE_QUALIFIED=false.

## Integrated Sprint 03 result

All nine added methods passed after remediation. Unique observation order is enforced; exact retransmission remains idempotent. Hash verification and decoding use a single flat payload snapshot. Offline replay is bounded to 20,000 records and 10,000 unique events. Synthetic fills are checked against the admitted instrument tick/lot lattice without applying a minimum order size to an individual aligned partial fill. The 100 seeded bar oracle cases and all baseline regressions passed. These are local synthetic evidence, not a live venue or release qualification.
