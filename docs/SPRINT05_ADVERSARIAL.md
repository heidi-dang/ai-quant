# Sprint 05 independent adversarial regression evidence

## Scope and reproduction

Baseline `8784413bcbd9e66079f85df17a200f7817136b97`; Python 3.12.3. Review of pure mandate/approval state, restricted driver admission, terminal acquisition projection and deterministic synthetic research benchmarks. No market data, external network, exchange credentials, funded orders, package installation or system database changes. The review track only adds this regression suite and evidence document.

```sh
PYTHONPATH=src python3 -m unittest tests.test_sprint05_adversarial -v
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
git diff --check
```

The two opt-in driver methods require the existing private authority fixture, a hash-qualified driver environment and all candidate migrations. Run after the existing authorized workflow tests in the same private driver cluster (the test class reuses the initialized authority database/roles; if absent it invokes the existing setup once). Use the established `AI_QUANT_DRIVER_TEST_ROOT` environment with local-only socket and existing driver interpreter:

```sh
PYTHONPATH=src PSYCOPG_IMPL=python python -m unittest \
  tests.test_sprint05_adversarial.Sprint05AuthorizedDriverTests -v
```

## Evidence mapping

| Check | Expected behavior / oracle | Roadmap links (partial only) |
| --- | --- | --- |
| Off-lattice terminal position | A self-consistent terminal replay is insufficient if a fill violates the synthetic instrument tick or lot. Aligned partial fill below order admission size remains valid. | I07, I21; F32, F44 |
| Position venue provenance | Changing instrument metadata cannot silently produce the same acquisition evidence digest. Exact duplicate input contributes once. | I08, I40; F39 |
| Historical approval | Pause/version change and expiry preserve prior immutable receipt without duplicate consumption. New approval under paused mandate denied. | I01, I23, I24; F24, F29 |
| Seeded benchmark arithmetic | 100 cases under hostile ambient Decimal context, independent Fraction directional rounding and fee/cash oracle, no-trade zero return. | I21, I30; F25, F47 |
| Current SQL mandate | Actual independent active threshold .9 cannot be relaxed by a caller request threshold .55 to admit a candidate probability .8. | I01, I02, I23, I24 |
| Candidate expiry across writes | Candidate expires in 4 seconds but grant/mandate expire later; synthetic trigger delays reservation insertion 4.5 seconds. The transaction must reject and leave no reservation, not merely check current time before starting. | I01, I10, I23, I31; F23, F29 |

The benchmark seed is 20270101. The oracle independently computes exact rational buy-side rounding up and sell-side rounding down, 8-place principal/fee rounding, terminal cash and net P&L. It is an offline price proxy, not a qualified prediction, strategy or actual fill model.

## Baseline result

Full discovery executed 289 tests in 2.224 seconds: 219 passed, three methods errored across four assertions, and 67 skipped. The new suite contributes seven methods: two pass, three error because the required instrument-binding interface is absent, and two opt-in driver tests were skipped. Pre-existing offline tests passed. Compileall and whitespace checks passed.

Independent direct baseline reproduction with the current three-argument PositionInput succeeded in producing two invalid positions:

- Tick 0.01 instrument, partial fill quantity 0.01 at price 19.001: quantity 0.01, cost basis 0.19001 accepted.
- Lot 0.01 instrument, partial fill quantity 0.005 at price 19: quantity 0.005, cost basis 0.095 accepted.

The projection calls replay_order without instrument metadata, which therefore omits lattice validation. The new regressions use mandatory `PositionInput(..., instrument=...)` and require exact cost basis on an aligned subminimum partial fill, rejection of off-lattice fills, and instrument-sensitive evidence provenance; all three methods error on the baseline's unexpected instrument keyword. The integration source fix must be measured against those regressions.

Restricted admission concerns were separately diagnosed by source inspection and reproduced against the actual isolated PostgreSQL driver fixture:

- The adapter's `_admit` uses only the request's Mandate. The SQL grant and consumption bind digest/epoch/version and commitment, but do not compare all four request settings to the independent current mandate row. The existing SQL consumes authorized commitment after validating mandate capital alone. A stricter stored probability threshold can therefore be bypassed by a looser request if an otherwise valid digest grant exists.
- Candidate freshness is checked against database time before calling the SQL consumption function. The latter checks grant and mandate expiry after row locks/writes, but not the candidate's independently derived freshness/expiry deadline. A grant with a longer expiry can therefore allow after the candidate deadline passes during a blocked or slow transaction. A dedicated private test inserts only a fixture-owned delay trigger and removes it after checking zero reservations, with a precondition that fixture setup ends before candidate expiry.

Actual isolated baseline execution: PostgreSQL 16.16, existing hash-qualified psycopg 3.3.11 pure-Python driver environment, new private local-only socket cluster, migrations 0001–0005. Both driver regressions failed as expected in 4.864 seconds: the stricter stored mandate test and the candidate-deadline-during-reservation-write test both returned successfully instead of raising. No global package installation or unrelated database was touched. The private server was stopped after testing. These measured failures must be rerun on the fixed integrated candidate; a green result is not inferred.

## Remaining qualification

A content digest is not authenticated origin. Immutable approval-state histories alone cannot establish real owner authority; replaying arbitrary historical state is not a persistent mutation principal. The test roles do not implement production per-sleeve tenancy or authenticated user identity. A candidate grant and exact reservation do not establish independent portfolio/group risk under competing distinct grants. Synthetic position receipts cannot independently prove that the database actually settled, and the research precommit timestamp is caller-supplied rather than independently registered; rights/lineage, holdout, real venue semantics and actual execution remain unqualified. No production adversarial fixture or release gate is accepted. LIVE_TRADING_ENABLED=false; RELEASE_QUALIFIED=false.


## Integrated remediation

Both actual PostgreSQL driver regressions now pass with migration 0007: the digest-bound candidate cannot relax the current stored four-value mandate, and a delayed write crossing the canonical proposal deadline rolls back the reservation. The restricted role cannot call the older unbound consumption function. Position replay explicitly requires synthetic instrument metadata, checks the lattice and includes venue and instrument digest in the derived evidence; per-venue aggregation prevents silent merging of different instruments. Migration 0006 independently binds the immutable acquisition to the original candidate preimage and stored terminal evidence. The complete integrated fixture remains synthetic and does not authenticate market, owner or real account state.
