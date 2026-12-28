# Contract, replay and paper lifecycle adversarial evidence

## Scope and reproduction

This independent Sprint 02 suite reviews the previously integrated synthetic contracts and lifecycle against baseline `75154251635ba662aa693b21ca24ea982a68937b`. Python 3.12.3, standard library only. No exchange transport, account credentials, funded orders, external market data, installed dependencies or persistent financial state was used.

Run from repository root:

```sh
PYTHONPATH=src python3 -m unittest tests.security.test_contract_replay_adversarial -v
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
git diff --check
```

The terminal-accounting oracle uses exact rational arithmetic (standard-library Fraction) for 250 deterministic cases with seed 20261229. Each case uses 8-place synthetic prices, quantities and fees, derives a 16-place exact cash value, and runs the reducer under an ambient decimal precision of 2 with rounding traps. Alternating cases represent full fills and partial fills followed by cancellation acknowledgement and final reconciliation. Quantity, fees, original cash commitment, reserved cash, released cash, terminal status and repeat receipt identity are asserted against independent expectations.

## Evidence map

| Check | Expected behavior | Roadmap relation (partial evidence only) |
| --- | --- | --- |
| Mutable timezone: snapshot/proposal, book high-water, intent/fill | Validated UTC timestamps remain immutable. Shifting a caller-held timezone cannot refresh an expired observation or hide a backward admission clock. | I10, I31; F23; G05, G10 |
| Import-time decimal defaults | Fixed context remains exact with DefaultContext Emax=9 and precision 2. Maximum input quantity and price still multiply exactly and reconcile. | I21, I26; G05 |
| Same-asset spot and sequence limit | Reject AUD/AUD and oversized lifecycle sequence values outside signed 64-bit range; maximum valid sequence constructs. | I07, I11; F19, F32; G05 |
| Scoped payload hash | Identical content can have the same payload digest in different scopes; full event metadata differs; paper lifecycle rejects non-paper or unrelated-sleeve events. | I08, I01; F21, F55; G13 |
| Replay receipt | Changing dataset/venue/instrument, quantity, policy or cutoff changes provenance; mixed stream and oversized sequence range deny. | I10, I31, I40; F10, F23; G04 |
| Dataset limits/rights/partition integrity | Oversized metadata rejected without allocation; all partitions must verify; status unknown/revoked, expiration boundary, future permission, changed identity and digest mismatch deny. | I11, I33, I40; F38, F58; G02, G04 |
| Terminal cash conservation / duplicate replay | Exact independent accounting for total consumption, pending cash and released cash; no release before terminal evidence, replay has one effect. | I03, I05, I06, I21; F08, F09, F25, F39; G10 |

## Baseline results

Full discovery: 109 tests in 0.466 seconds, 90 passed, 6 failed, 13 skipped (isolated PostgreSQL harness required; not invoked in this track). All previously integrated non-PostgreSQL tests passed. This suite contributes 11 tests, 5 passing and 6 intentionally red regressions for integration:

1. `test_frozen_risk_evidence_cannot_be_refreshed_by_mutating_timezone`: originally stale snapshot and proposal at T−120 seconds become apparently fresh after the retained timezone offset changes by −120 seconds; the risk decision incorrectly returns allowed.
2. `test_mutable_timestamp_cannot_rewrite_reservation_clock_high_water`: previously recorded admission at T+1 is rewritten by mutating the supplied timezone offset by +120 seconds, so the regression to T is incorrectly admitted.
3. `test_intent_and_fill_timestamps_are_immutable_against_mutable_timezone`: validated timezone reference mutates after intent/event construction; intent timestamp no longer equals its original UTC value.
4. `test_lifecycle_context_independent_of_mutated_import_time_defaults`: importing paper lifecycle while DefaultContext.Emax=9 triggers decimal.Overflow at addition of a valid 1e12 fill quantity.
5. `test_lifecycle_sequence_has_same_bounded_wire_range_as_other_contracts`: a sequence of 2^63 is accepted at lifecycle event construction rather than rejected.
6. `test_same_asset_base_quote_is_not_a_spot_proposal`: AUD/AUD accepted at construction despite the distinct-asset requirement already enforced by instrument and synthetic stream contracts.

Compileall and whitespace checks passed. The integration lead must verify the six regressions on the actual patched candidate. The baseline failures are preserved; this record does not stand in for a measured green run.

## Residual limits

These tests establish neither authenticated provenance nor authoritative authorization. A bare digest cannot prove who created a dataset or event, and manifest observation ranges are assertions that a replay consumer must compare with the parsed events. Verified bytes remain immutable after the read, but current rights and digest pins must originate from trusted records. The synthetic replay result and reducer state are not signed certificates or durable financial state. Generic canonical payload nesting is bounded; aggregate wire-size limits and untrusted input decoding need qualification at future external entry points. Persistent reconciliation, database transaction isolation, real venue identities, external rights revocation, margin and fees across currencies, and execution quality remain outside this test track. No production fixture or release gate is marked qualified. LIVE_TRADING_ENABLED=false; RELEASE_QUALIFIED=false.

## Integrated result

All six baseline failures pass after the integration fixes. Domain timestamps are stabilized to UTC, same-asset spot pairs are refused, lifecycle event sequences are bounded, decimal contexts are independent of mutable defaults, and reservation time cannot regress through mutated timestamp evidence. All 11 added adversarial test methods passed, including the 250 seeded exact-accounting comparisons. These are measured synthetic reference tests, not a comprehensive live-market qualification.
