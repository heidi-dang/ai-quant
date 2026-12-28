# Offline paper-risk adversarial evidence

## Scope and reproduction

This is a regression suite for the in-memory paper reservation reference, not a production qualification. All inputs are synthetic AUD long-spot proposals, with a fixed UTC observation time of 2026-01-01. There are no credentials, exchange requests, market-data requests, database writes, or live routes.

Baseline source: `3048c591d8b145f1c84b698d66c0af7a38b4588f`. Python 3.12.3; standard-library unittest only. Run from repository root:

```sh
PYTHONPATH=src python3 -m unittest tests.security.test_risk_adversarial -v
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
git diff --check
```

The arithmetic oracle uses `Fraction` with an exact conversion from decimal inputs, independently computes notional, planned loss, full cash commitment and each applicable limit, and compares all denial reasons and calculated amounts. Seed 20261228 selects 1,000 cases; each runs under precision 2, restricted exponents, ROUND_DOWN, and trapped Inexact/Rounded. A separate interpreter mutates decimal defaults before importing the risk module. Seed 20261229 shuffles eight calls in each of 40 concurrency rounds, with a barrier to encourage contention (320 calls); OS scheduling itself is not deterministic. Either distinct proposal may win, but exactly one commitment, four identical winning receipt responses, and no spending beyond A$500 are required.

## Evidence mapping

| Tests | Oracle / boundary | Roadmap relation (partial only) |
| --- | --- | --- |
| Seeded exact amounts, exact limit/one-unit increment, mutated import-time decimal defaults | Exact rational agreement on all amounts and denial reasons, no ambient rounding or overflow | I03, I25, I26, I27; F25, F41–F43; G05, G10 |
| Fee buffer, capital and risk limits, equity gain/loss/zero | Full principal plus cost, independent limits, E = min(C, equity) | I02, I03, I20, I25–I27; F25, F41–F43; G10 |
| Same group across symbols, independent group and symbol positive control | Two A$60 requests in one group cannot exceed A$100 notional; two A$6.1 planned losses cannot exceed A$10; unrelated groups may admit when all limits fit | I25, I26; F45; G10 |
| Concurrent duplicates, changed accepted identity, expired receipt replay | Two A$300 requests compete for A$500; accepted retries do not increase capital; changed payload denied; previously issued receipt remains a historical reservation result, never renewed authorization | I03, I23; F11, F25; G11 |
| Scope matrix | 100 state/proposal combinations; only two matching paper sleeve cases allowed, every other combination denied | I08, I04; F21, F55; G13 |
| Malformed values, freshness boundaries and unknown evidence | Reject type confusion, nonfinite or negative inputs; <=60 s inclusive evidence age, expiry exclusive, future/older/unknown/unreconciled evidence denied | I07, I10, I31; F19, F23, F32; G05, G10 |
| Clock regression | Admission denied at +61 s; a new identifier with the old observation must also be denied when clock returns to +1 s | I10, I31; F23; G10 |

## Baseline result

The full suite executed 37 tests in 0.345 seconds: 33 passed, 4 failed. The pre-existing 22 tests all passed. The added suite contributed 15 methods: 11 passed and 4 failed. Compileall and whitespace checks passed. The four baseline failures are genuine regressions:

- `test_clock_regression_cannot_revalidate_expired_admission`: new reservation returned `allowed=True` after the observation had already expired at a later clock reading. The reference needs a monotonic admission-time guard.
- `test_same_group_cannot_evade_loss_cap_by_switching_symbols`: the second A$6.10 planned loss returned no rejection reason because only instrument commitments were tracked.
- `test_same_group_cannot_evade_notional_cap_by_switching_symbols`: the second A$60 notional returned no rejection reason for the same cause. Both group and instrument limits must be enforced.
- `test_fixed_context_ignores_mutated_import_time_decimal_defaults`: import-time `DefaultContext.Emax=9` caused `decimal.Overflow` at notional multiplication (quantity and price A$1e12 each, both valid domain values). Explicit context configuration must be independent of mutable defaults.

These regressions are intentionally red against the baseline and retained unchanged for integration against the production fixes. A subsequent green result must be measured on the integrated candidate, not inferred from this record.

## Remaining limits

The tests cover reference-model arithmetic and single-process admission only. They do not establish authoritative snapshot provenance, monotonic wall-clock health across restart, durable intent/idempotency, identifier lineage for rejected candidates, serializable PostgreSQL transactions, fencing, network uncertainty, venue precision, fee/funding journals, open position history, correlated portfolio stress, model qualification, or live/demo isolation. No test uses a real venue or makes an order. F11's 10,000 randomized reserve/revoke interleavings and production transaction-isolation requirement remain unmet; the paper scope matrix is not a test of credentials, transport or endpoints. No production adversarial fixture or release gate is marked qualified. LIVE_TRADING_ENABLED=false; RELEASE_QUALIFIED=false.

## Integrated regression result

After the four causal fixes, the combined candidate passed all 15 adversarial methods, including all four previously failing tests. The reference now counts transitive instrument/group exposure, refuses new reservations after clock regression, and fixes the decimal context independently of ambient defaults. Historical accepted receipts remain immutable and are not new authorization. The 1,000 seeded arithmetic comparisons, 320 concurrent attempts, and 100 scope combinations passed.
