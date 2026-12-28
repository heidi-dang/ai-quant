# Sprint 04 adversarial evidence

## Scope

Independent review of the Sprint 03 synthetic data rights/admission, Kraken-shaped normalization and durable event workflow. Baseline `4737daa2e4d4681581dc887423b756db814ec448`; Python 3.12.3. Tests are entirely synthetic; no actual market data, external requests, credentials, real orders, package installation or global database changes. Only this regression suite and document were changed.

```sh
PYTHONPATH=src python3 -m unittest tests.test_sprint04_adversarial -v
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
git diff --check
```

The opt-in SQL schema regression is run on a disposable fixture with migrations applied, using the established `AI_QUANT_PAPER_TEST_ROOT` environment and existing integration helper:

```sh
PYTHONPATH=src python3 -m unittest tests.test_sprint04_adversarial.Sprint04InboxBoundTests -v
```

That command requires an already initialized isolated PostgreSQL fixture; this review did not start or install one.

## Findings and coverage

| Check | Expected behavior / oracle | Roadmap relation (partial evidence only) |
| --- | --- | --- |
| Market cutoff versus current rights check | Explicit checked_at at/after replay cutoff. Expired rights deny even for historical fixture; current checked_at binds receipt while market content identity does not change. | I11, I33; F38, F58 |
| Rights matrix | 30 combinations of purpose, status and origin; only exact verified synthetic internal-research scope grants; deny external, revoked or purpose mismatch. | I11, I33; F38, F58 |
| Kraken-shaped timestamp and immutable receipt | 100 seeded microsecond samples (20261231) with precision 2 and Inexact/Rounded traps; source time equals integer microsecond oracle and post-normalization input mutation cannot alter receipt. Oversized page rejected. | I07, I10, I40; F10, F32 |
| Conflicting legacy settlement | A persisted full fill at price 19 cannot be replaced by price 18 under the same event identity and then settle through the older caller-supplied evidence path; no mutation reaches recording store. | I05, I06, I17, I22; F08, F09, F39 |
| Durable replay positive/negative controls | Exact retransmission is idempotent; conflicting event denied; nonterminal prefix cannot settle; confirmed full settlement yields exact A$38.5 spent and A$2.5 released. | I03, I05, I06, I21; F08, F09, F25 |
| Adapter and schema event bounds | Sequence 10001 rejected before adapter transaction; opt-in SQL table constraint independently rejects owner-only insert beyond the reader and replay limit. | I17, I39; F35, F76 |

The recording inbox store models the durable workflow's read/append/settle boundary and does not claim to test SQL effects. The SQL regression directly inserts one oversized-sequence canonical record using the disposable fixture owner so a sequence-gap rejection cannot mask absence of a table constraint.

## Baseline result

Full test discovery: 226 tests, 177 passed, two failures, two errors, 45 skipped (44 established integration fixtures plus the new opt-in SQL constraint test); 1.882 seconds. All previously integrated offline tests passed. This suite adds eight test methods: three pass, two fail, two error because the needed API is absent, and one SQL test remains opt-in. Compileall and whitespace checks passed.

1. **Current rights time absent:** existing `admit_kraken_fixture` supplies market `as_of` as rights `checked_at`. On the baseline the historical fixture at 2026-01-01T00:00:03Z is allowed with rights expiring at 2026-01-02T00:00:00Z; an independent current rights evaluation at that expiry returns False. The admission has no way to consume this separate current time. Both explicit checked_at regressions error with unexpected keyword argument before evaluation; they enforce the reviewed new interface. After integration, expired authorization must deny, a valid current check must be bound to the decision digest, and checks before cutoff must fail.
2. **Legacy settlement ignores durable inbox:** `settle_fixture` settles the changed fill at price 18 plus exact altered terminal totals despite existing immutable prefix at price 19. The recording store confirms no exception; this path must check against persisted evidence under the reservation lock to prevent a conflicting settlement. The established durable path itself correctly denies changed prefixes.
3. **Adapter accepts unreadable sequence:** `PaperPostgresFixtureStore.append_event` accepts valid wire evidence with source sequence 10001 and reaches its SQL transaction, even though the reader rejects inbox size above 10,000 and the reducer rejects more than 10,000 unique events. Rejection must occur before storage; an independent SQL bound is needed. The new schema regression was skipped locally because no isolated SQL harness was invoked in this track.

All red and skipped cases are retained as explicit evidence. An integration candidate must rerun and measure the fixed tests. No outcome from an unexecuted SQL fixture is claimed.

## Remaining limitations

The synthetic namespace, content digests, caller-supplied permission and observation times are not proof of actual origin, authorized external data collection or revocation registry integrity. Current permission must come from an independently controlled record and trustworthy time. A single normalized page does not guarantee complete cross-page market sequence. The adapter checks a disposable fixture and does not establish authoritative roles, concurrency correctness or account permission. Durable order events and a matching terminal settlement do not qualify real venue reconciliation, live orders, portfolio risk or full position accounting. No production adversarial fixture or release gate is accepted. LIVE_TRADING_ENABLED=false; RELEASE_QUALIFIED=false.


## Integrated result

All seven offline adversarial methods passed after the integration fixes. The opt-in table constraint test passed against PostgreSQL 16.16 after migration 0005, and a separate actual driver regression confirmed that a stored fill cannot be replaced or settled prematurely through the legacy API. The migration applies a validating constraint, so any pre-existing oversized inbox would fail migration instead of losing evidence. The rights check distinguishes a replay cutoff from the independently supplied current check time and binds the latter to the decision. The current rights registry itself is not yet authenticated. No production fixture or release gate is accepted.
