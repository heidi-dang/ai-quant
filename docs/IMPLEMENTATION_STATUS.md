# Implementation status

The [V10.1 roadmap](MASTER_ROADMAP.md) is the baseline specification. Its original design-only status has been preserved. This file records subsequent engineering progress.

## Current scope

First milestone: offline domain definitions, paper-only risk validation, and deterministic tests. No real-money execution, no exchange credentials, no external data collection, and no application deployment.

The final product target is market-connected: authorized real market data, validated exchange adapters, independent research and risk, paper/demo qualification, and separately authorized live readiness where permitted. None of these later integration stages is claimed complete by the current offline implementation.

| Work package | Status | Evidence |
| --- | --- | --- |
| WP01 Immutable upstream baselines | In development | Candidate source commits, manifests and checksums recorded; isolated PostgreSQL package verified. |
| WP02 Licences and data rights | In development | Source licence inventory and synthetic dataset rights checks; no external data rights qualified. |
| WP03 Dependency compatibility | In development | Standard-library-only Python core; CI on 3.12 and 3.13. |
| WP05 Repository architecture | In development | Initial modular structure and isolated domain contracts. |
| WP07 Domain schema | In development | Exact values, UTC scope, versioned event envelopes and AUD spot instrument contracts. |
| WP08 CI harness | In development | 85 offline tests and 13 isolated PostgreSQL tests pass locally; CI gates configured. |

## Initial paper-risk reference

The first implementation checks a synthetic AUD-quoted long spot candidate against a reconciled snapshot and the four mandate values. The decision includes notional, estimated planned loss, the cash commitment, and explicit rejection reasons. It separately checks current cash, capital already committed, per-position and aggregate planned risk. The single-process reservation book serializes access, returns the same receipt for an identical accepted proposal, rejects conflicting reuse of its identifier, and groups new reservations for the same instrument so a different group identifier cannot bypass their combined cap.

The policy ceilings of 10% notional, 1% planned loss and 3% aggregate planned risk are roadmap paper benchmarks, not personal trading advice. A 60-second freshness boundary is a temporary synthetic test policy. Neither is a production qualification. The probability and cost buffer are inputs, not validated model predictions.

Local verification: 22 tests pass, including malformed financial values, stale/future observations, environment isolation, capital and cash limits, duplicate identifiers, concurrency and exact arithmetic. Python compilation passed. The reservation book is transient, has no fills or releases, does not identify existing instrument positions, and is not a durable authoritative ledger. It cannot authorize an exchange order.

## Parallel sprint 01

Six isolated workstreams produced the following integrated development slices. See [the parallel programme](PARALLEL_DEVELOPMENT.md) for sequencing and [dependency qualification](DEPENDENCY_QUALIFICATION.md) for candidate source versions, licence and actual host evidence.

| Area | Implemented evidence | Remaining limitation |
| --- | --- | --- |
| Domain contracts | Versioned event envelope, deterministic canonical hashing, strict UTC and exact AUD spot instrument metadata | Persistent identity/sequence, FX, authenticated provenance |
| Paper risk | Exact decimal arithmetic, linked position-group exposure, clock-regression latch, 15 adversarial methods | Durable risk authority and qualified external snapshots |
| PostgreSQL reservation | Atomic paper-only reservation migration with independent cash/capital limits, duplicate/rollback checks, immutable audit | Full balanced accounting, release, fills, reconciliation and independent role authorization |
| Market replay | Synthetic trades, sequence integrity, stale/future rejection, deterministic replay receipt | Live market adapters, book recovery, durable collection and actual market-data rights |
| Dataset manifest | Sorted immutable content/checksum metadata, explicit synthetic rights and retention, safe file reads | Authoritative rights registry, durable publication and revocation/retraction |
| Paper lifecycle | Exact synthetic fill and fee accounting, duplicate detection, partial/full/cancellation transitions | Integration with durable reservations, reconciliation and accounting |

Integrated local verification on Python 3.12.3: **98 tests discovered; 85 offline tests passed, 13 PostgreSQL integration tests separately passed against a privately extracted, checksum-verified PostgreSQL 16.16 server.** The isolated database was stopped and restarted; committed reservation/balance snapshots matched. No system database was installed or modified. All four initially failing adversarial regressions passed after the causal fixes; the test suite covers a seeded 1,000-case exact-arithmetic oracle and concurrent overspend attempts. Compilation and diff-integrity checks passed.

Run the offline suite using the README command. Run the PostgreSQL integration fixture with `bash scripts/test_paper_postgres.sh` on an approved non-root host with PostgreSQL 16 server/client binaries, or set `PG_BINDIR`, `PG_SHAREDIR` and `PG_TEST_PSQL` to an isolated verified extraction. It uses a private Unix socket and no network listener, shuts down its own cluster and retains diagnostic evidence.

Next implementation slice: connect these individually tested modules into one durable end-to-end paper transaction, including exactly-once events and a balanced ledger, safe release after confirmed terminal evidence, and recovery from failure between state transitions. Complete dependency and data-rights qualification before real-market collection.

No complete work package or release gate has yet been independently accepted. The production adversarial fixture catalogue has not been executed.

- `LIVE_TRADING_ENABLED=false`
- `RELEASE_QUALIFIED=false`

## Parallel sprint 02

The integrated synthetic transaction now connects validated instrument and financial candidate admission, the immutable paper intent, a committed PostgreSQL reservation, canonical replay evidence, confirmed terminal settlement and balanced AUD journal projection. This is a local test fixture, not a production account or execution route.

- The optional pure-Python PostgreSQL driver is hash-locked, with the conditional Python 3.12 dependency pinned. A private environment verified wheel contents, imports, exact numeric adaptation and actual socket-only SQL commit/rollback; see [driver qualification](POSTGRES_DRIVER_QUALIFICATION.md).
- Migration 0002 preserves historical reservations, keeps consumed cash committed against both ceilings, releases only confirmed unused reserved capital, and rejects conflicting settlement identities or evidence. The immutable settlement records project balanced cash, acquired-cost and fee entries. Both migration suites passed against isolated PostgreSQL 16.16.
- Composite paper candidate admission applies instrument and financial limits before emitting a contextual intent digest. Ordered canonical event replay verifies digest, scope, order, sequence and exact terminal amounts. The synthetic OHLCV reference uses verified trades, explicit missing bars and observation cutoffs.
- Independent adversarial review found six additional baseline regressions. Integrated fixes freeze UTC evidence, refuse same-asset spot proposals, bound event sequence values, make decimal contexts independent of mutable defaults and preserve fail-closed clock behavior. [Contract and replay evidence](CONTRACT_REPLAY_ADVERSARIAL.md) records the baseline and integrated result.

Local integrated verification on Python 3.12.3: **161 tests discovered; 132 offline tests passed, 26 PostgreSQL reservation/settlement tests passed in the separate fixture, and three actual driver workflow tests passed.** One end-to-end case commits a reservation, reconnects from a new database connection, replays a confirmed synthetic full fill, settles exactly once, and verifies balanced journal values; the other cases protect an unconfirmed partial cancellation and reject risk-denied or tampered evidence. Database restart snapshots across reservation, settlement, journal and balances matched exactly. The fixture scripts stop their own database instances.

These are synthetic acquisition and terminal-settlement tests only. Individual fill event persistence, durable per-order intermediate state, authenticated reconciliation, complete position/valuation/P&L accounting, authoritative database roles, cross-process risk and mandate fencing, and real market-data and execution qualification remain open. The Python 3.13 driver/SQL tests are part of CI; they were not run on the local Python 3.12 host.

No complete release gate is claimed from these partial results. Live trading and release qualification remain disabled.

## Parallel sprint 03

This sprint adds the first offline exchange-shaped data adapter and strengthens financial evidence persistence. It deliberately does not connect to an exchange.

- [Market-data qualification](MARKET_DATA_QUALIFICATION.md) reviews Kraken and OKX official Australian-region terms and technical documentation. Actual collection, retention, external sharing and research/training rights have not all been established for the intended use. Real endpoints remain disabled until the relevant purpose is qualified. The Kraken-shaped adapter normalizes project-authored fictional trade pages only; cursor and trade identifiers are preserved without inventing gapless sequence semantics.
- The versioned source policy separates purpose-specific data rights from exchange/account eligibility. Missing, mismatched, expired, revoked and external records fail closed. A synthetic Kraken research admission binds the normalized evidence to the current rights receipt.
- Bounded canonical event-wire ingestion rejects duplicate JSON keys, noncanonical encodings, excessive sizes, malformed or tampered records. Independent review also fixed observation-order reversal, mutable payload decoding, unbounded replay and off-tick/off-lot fixture fills.
- Migration 0003 persists an immutable, contiguous, digest-bound paper event inbox. The driver workflow can reconnect, rebuild a recorded partial-fill prefix, reject unfinished settlement, append final evidence and settle exactly once under the scope-row lock. Invalid prefixes leave the inbox and commitment unchanged. No event insertion by itself releases cash.

Local integrated verification: **218 tests discovered; 174 offline tests passed, 39 isolated PostgreSQL migration tests passed, and five optional-driver paper workflow tests passed.** All three migration suites ran on PostgreSQL 16.16, and five committed data snapshots (reservations, settlements, journal projection, events and balances) matched after a private database restart. All added adversarial regressions passed after the integration fixes. No real market feed, credentials, account or global database service was accessed or enabled.

The next market integration step requires verified permission for the intended data purpose, not just a technically reachable public API. Actual source ingestion, long-term storage/replay, training rights, accountability roles, connected exchange/demo eligibility and complete live readiness remain unqualified. Paper execution remains synthetic; no real-money capability has been added.


## Parallel sprint 04

The six tracks extend the offline financial authority and research foundations without enabling external market access.

- **Mandate and approvals:** immutable versioned PAPER-only mandate, four validated input values, epoch fencing, explicit expiry, decline and terminal revocation. Pure approval state refuses stale scope, digest, version, clock regression and reuse. Its caller still supplies identity and state; it is not an authenticated owner approval system.
- **Durable authority:** migration 0004 adds immutable authorization grants and consumptions, three restricted database capability roles and a transactional reservation path. Tests prove exact retries, alternate-ID replay refusal, expiry during admission, both observed revoke/consume lock orderings, aggregate capital, rollback and audit immutability. The role-held fixture authorizer is trusted to perform independent risk assessment; PostgreSQL enforces binding, cash and capital but does not independently validate model probability or portfolio stress. The SQL migration is guarded for disposable non-listening clusters. The old owner-only reservation function remains for historical tests and is not available to the new admission role.
- **Position acquisition:** validated synthetic terminal evidence yields exact acquired quantity, principal, fees and aggregate acquisition cost by scoped symbol, with duplicate/conflict protection and immutable provenance. It does not establish actual account ownership, mark-to-market value, realized P&L or sale/exit accounting.
- **Research baselines:** deterministic no-trade and scheduled, cost-adjusted long-only print-proxy comparisons; exact fixed-point rounding, explicit missing/insufficient evidence outcomes and result digest. The claimed historical decision time still needs an independently recorded experiment protocol. Hypothetical prints do not prove fill liquidity, predictive accuracy or positive real-market expectancy.
- **Isolated research:** the private research-only package imports ten data/contract/benchmark modules, rejects nine excluded authority modules and successfully replays the synthetic baseline. The child-only kernel seccomp fixture denies IPv4, IPv6 and Unix sockets; the private PostgreSQL research role is denied thirteen operations. This is not full OS, process, authentication, tenant or credential isolation.
- **Adversarial remediation:** current rights verification now has an explicit time separate from historical market cutoff. Legacy settlement cannot replace a persisted prefix or finalize incomplete durable evidence; the check holds the scope lock across settlement. Migration 0005 and adapter preflight enforce the 10,000-event reader limit without truncating prior immutable data. See [adversarial evidence](SPRINT04_ADVERSARIAL.md) and [isolation evidence](PAPER_ISOLATION_QUALIFICATION.md).

Integrated local verification on Python 3.12.3: **282 test methods discovered; 217 offline passed, 57 actual PostgreSQL migration tests passed, and eight actual hash-locked driver workflow tests passed.** Ten committed ledger and authorization snapshots matched after a private PostgreSQL 16.16 restart. The actual restricted admission role consumed a matching grant exactly once, rejected a changed candidate and an unconsumed revoked grant, and could not invoke legacy reserve. The earlier recorded-fill conflict was also reproduced and rejected in the actual driver fixture. The independent host isolation checks passed three kernel socket denials, nine excluded imports and thirteen SQL privilege denials with no financial changes. Compilation, shell syntax and diff checks passed.

This is development integration only. Authoritative authenticated mandate administration, independently verified risk inputs and ledger role identity, production least-privilege services, complete positions/P&L and reconciliation, and real-market source rights and eligibility remain open. The synthetic grant is not a permission to trade. No complete work package or release gate has been accepted; `LIVE_TRADING_ENABLED=false` and `RELEASE_QUALIFIED=false`.


## Parallel sprint 05

The integration strengthens the paper financial boundary and adds the first reproducible chronological research split. No real-market feed or account is enabled.

- Durable acquisition migration 0006 independently derives exact positive terminal acquisition quantity, principal and fee from the canonical candidate preimage, recorded event stream and settled reservation. It checks replay and settlement digests, instrument lattice and scope, exact totals, immutable identities and a restricted recorder role. No extra ledger debit is posted. The position projection groups venue and symbol. It does not yet support sales, transfers, valuation or realized P&L.
- Migration 0007 binds restricted admission to the complete canonical candidate and independently stored mandate. Its database-clock deadline is derived from the proposal expiry and evidence freshness, checked under the existing sleeve lock and after reservation writes. The admission role cannot call the old unbound function. The trusted fixture authorizer still must perform independent risk assessment.
- Pure reconciliation compares expected terminal acquisition evidence, position rows, settlement rows and cash in both directions. Stale, incomplete, unknown or cross-venue evidence cannot reconcile. Risk snapshot reconciliation checks gross/free cash, reserved/consumed amounts, unpaid liabilities and explicit conservative marks without reusing cost basis as valuation. Exact sixteen-place calculations fail rather than silently rounding when the existing domain bridge cannot represent the value.
- Chronological research validation binds the dataset, plan, seed and feature/label evidence to an immutable result; purges leakage, overlapping evidence and unavailable labels, and identifies insufficient partitions. This does not yet implement independently locked holdout storage, statistical calibration or model promotion.
- The private SCRAM fixture authenticates five separate test identities and checks missing/wrong credentials, privilege separation and restricted bound grant consumption. The isolated research package still performs only synthetic replay and baseline research. Same-UID filesystem access, actual service identities, secure owner sessions and actual exchange credentials remain outside this qualification.

The independent review reproduced two actual database defects (loose caller mandate overriding the stored mandate and expiration crossing a delayed reservation write) and one position-lattice defect. All regressions passed after the fixes. The actual driver workflow now exercises a restricted bound grant, canonical terminal inbox, settlement and position acquisition; a duplicate acquisition produces no second cash effect.

Integrated local verification: **344 test methods discovered; 261 offline passed, 72 isolated PostgreSQL migration tests passed, and eleven hash-locked driver workflow tests passed.** Twelve committed evidence snapshots matched after restart. The authenticated fixture verified fourteen credential denials and twenty-two privilege denials; the non-listening isolation fixture denied seventeen SQL operations, eleven imports outside the research package and three kernel socket families. Compilation, shell parsing and diff checks passed.

These slices still have partial roadmap acceptance. The next priority is measured G11 concurrency qualification and the independently governed risk, role and recovery requirements, while continuing chronological research and source-rights enforcement. `LIVE_TRADING_ENABLED=false`; `RELEASE_QUALIFIED=false`.


## Parallel sprint 06

This sprint closes the first measured atomic-concurrency gate for the existing synthetic paper scope and advances the exposure, costs and research foundations.

- Migrations 0008–0009 require an exact typed canonical candidate, recompute its basic risk amounts and lattice, compare the snapshot cash and commitments against the locked sleeve and retain immutable admitted risk by order, symbol and group. Transitive related exposure and aggregate risk are limited independently; untracked historical open exposure fails closed. A second admission cannot reuse a stale snapshot or exceed a related group cap with a refreshed snapshot. The immutable position-fill registry rejects reuse of an already projected fill ID across orders; a pre-existing duplicate would fail migration instead of being removed.
- A pure reconciled portfolio reference enforces conservative upper marks, linked group/cross-venue symbol exposure, explicit correlation groups, gross limits and exact cash/fee treatment. The synthetic FIFO disposal calculation conserves exact acquisition cost and fee residuals; incomplete or oversold evidence returns unknown P&L rather than a partial result. Neither component authenticates external valuations, authorizes a sale or mutates an account.
- The chronological research fixture now reports a training-only prior, held-out conditional win Brier and log loss, reliability bins, explicit no-fill outcomes and abstention when support is insufficient. It does not fit on a holdout or promote a model. Statistical support, independently locked holdout, release calibration and predictive skill are still unqualified.
- A synthetic lineage DAG propagates missing, expired, revoked or changed purpose-specific rights to affected descendants without deleting evidence. The Binance Vision archive terms are a credible documentary candidate for private local research, but incorporated Australian territorial terms could not be verified, so archive ingestion remains disabled. The separate delayed SONIA benchmark is an open-license reference, not an executable crypto price. See [alternative data rights](ALTERNATIVE_DATA_RIGHTS.md).

**G11 / WP35, paper scope only.** Against the candidate recorded in the [qualified receipt](evidence/G11-PAPER-20261228.json), the real PostgreSQL 16.16 fixture ran 10,000 unique seeded reserve/revoke interleavings (seed 20261228, eight lanes, 93.810 seconds), including six observed lock-order permutations. All 20,000 historical replay checks matched; zero overspend, duplicate local effects or independent oracle mismatches. There were 6,659 newly accepted reservations and 3,341 cases with no reservation. Exact F11 races (A$300 versus A$300, A$500 available) passed both orderings with at most one admitted. Repeatable-read and serializable stale snapshots each produced the expected serialization failure. All nine migration hashes are in the receipt, and the cluster was verified stopped. The protected CI now requires this complete reproducible workload, not a reduced smoke. This qualifies paper atomic reservation concurrency only; it does not qualify live submission or portfolio/external risk.

Integrated local suite: **394 test methods discovered; 304 offline, 72 actual migration, 15 actual driver and three atomic-concurrency methods passed.** The private SCRAM fixture verified fourteen credential and twenty-four privilege denials; the isolation harness denied nineteen SQL operations, thirteen excluded module imports and three kernel socket families. The four independent SQL regression methods now pass, as do all prior paper workflows. Compilation, shell syntax and diff integrity passed. See the [roadmap acceptance register](ROADMAP_ACCEPTANCE.md) for the full 96 packages and 48 gates, with partial evidence distinguished from acceptance.

The next dependency is qualified durable financial replay, independent risk snapshots and source admissibility, while parallel research advances. The paper G11/WP35 acceptance does not qualify any real-market account or full release. `LIVE_TRADING_ENABLED=false`; `RELEASE_QUALIFIED=false`.


## Parallel sprint 07

This sprint advances recoverable financial evidence, real-data-shaped offline parsing and the future read/research boundary.

- Migration 0010 records independent, immutable, versioned and expiry-bound paper reconciliation snapshots tied to a locked, monotonically advancing financial revision. It verifies actual cash, risk, authorization, settlement, acquisition and event evidence; unknown liabilities, missing accounting evidence or unresolved recovery fail closed. It never marks an account or grants admission readiness.
- The synthetic lost-ack reducer and canonical wire codec now have an actual durable control journal (migration 0011), with scope, candidate and recovery intent binding, hash-chained predecessors, exact duplicate receipts, ordered controls and a dedicated restricted recorder role. Reconnecting reconstructs UNKNOWN and holds the original commitment; no resubmit exists. Complete matching terminal evidence is advisory until independently settled. New exposure is blocked in a sleeve with unresolved recovery. The actual driver test verifies restored unknown status, no new admission and no release merely from a control confirmation.
- The private database restore fixture now includes all eleven migrations and compares eighteen ledger relations by exact counts and hashes, including risk snapshots and recovery controls. A committed unknown attempt replays as UNKNOWN and still holds A$41 after restoration; the scope remains fenced even after overall reconciliation while a separately reconciled sleeve may admit one valid reservation and return an idempotent retry.
- The conservative synthetic mark and directional FX reference keeps quote units explicit, uses outward rounding once at the AUD boundary, rejects stale/unknown/inverse/unsupported evidence and does not use cost basis as valuation. BTC/USDT research cannot enter AUD risk without matching verified FX evidence.
- The Binance Vision-shaped parser verifies checksummed, bounded archive bytes, a single expected ZIP member, canonical interval coverage, epoch units, exact Decimal OHLC and timing using invented data. No real archive was fetched. Australian territorial eligibility remains unresolved despite the documented data-rights candidate.
- The pure 48-name research capability catalogue tests 480 role/environment combinations; all demo/live environments and unknown scopes are denied, no financial mutation is represented, and zero implementations are advertised by default. This is a reference policy, not an installed MCP server or authenticated runtime.

**G17 local paper recovery scope.** The isolated PostgreSQL 16.16 backup/restore and lost-ack restart fixture passed. A 203,100-byte custom archive was checked; both separate tampered and truncated copies were rejected before restore. Eighteen exact relation hashes and balances matched; the restored login stayed disabled until reconciliation evidence was persisted, and the unresolved sleeve remained fenced. The measured quiescent fixture RPO was zero lost committed effects, dump duration 0.102 seconds, gate ready 1.616 seconds and resumed admission RTO 1.681 seconds. These are small synthetic local measurements, not encrypted production backup, live-write recovery, or a promised service RPO/RTO. See [G17 receipt](evidence/G17-PAPER-20261228.json). WP60 and WP47 remain partial.

The G11 concurrency gate was requalified against all eleven migrations: **10,000** unique seeded interleavings, **20,000** replay checks in 94.309 seconds, both exact F11 orderings, no overspend/duplicates or oracle mismatches; [current receipt](evidence/G11-PAPER-S07-20261228.json). The eight raw result digests match the previous deterministic run. Integrated verification: **465 test methods** including 360 offline/evidence, 86 actual migration, sixteen actual driver and three atomic-concurrency methods. The private snapshot fixture verified sixteen data hashes and current snapshot reads across restart. The isolated role fixture denied 23 SQL operations and 17 excluded imports; SCRAM verified 14 credential and 27 privilege denials. No external market data, credentials, exchange account or actual order was accessed, and both backup clusters stopped.

These are local paper qualifications only. [Roadmap acceptance](ROADMAP_ACCEPTANCE.md) records exact scoping and unresolved work. `LIVE_TRADING_ENABLED=false`; `RELEASE_QUALIFIED=false`.

A pre-merge review identified that a full 10,000-record recovery journal could not accept an exact retry. The reducer now limits distinct records separately from total input processing. The regression constructs the full journal, verifies unchanged checkpoint on an exact retry, rejects a new 10,001st record, and rejects input above the separate 20,000-record processing bound.

## Parallel sprint 08

The paper admission boundary now requires a current independent ledger-reconciliation snapshot, issued grant and exact immutable consumption receipt through a separate restricted database role. Stale, superseded, expired or revoked evidence, unresolved liabilities, and unvalued holdings block new admission. Identical historical requests return the existing outcome without another reservation. The legacy test path remains separately scoped; this is not permission to trade.

- Migration 0012 passed 105 actual migration tests including concurrency, invalid pins, rollback, role isolation and restart equality. The existing hash-locked driver also passed 16 actual workflow tests. New-mode G11 verified 10,000 randomized PostgreSQL interleavings (all six observed lock orders) and 20,000 exact replay checks in 117.302 seconds, with no overspend, duplicate effects or oracle mismatch. The retained eight lane hashes and migration pins were independently validated; [latest G11 evidence](evidence/G11-PAPER-S08-20261228.json).
- The extended private recovery fixture restored 19 exact relation hashes, held the unresolved A$41 commitment, fenced both admission logins until reconciliation, and verified a separately eligible restored grant exactly once. Quiescent RPO zero lost committed effects and measured RTO 1.426 seconds apply only to the local fixture; [G17 evidence](evidence/G17-PAPER-S08-20261228.json).
- The professional rulebook reports all 40 versioned rule IDs, their applicability and evidence. The supported synthetic case has seven passing, four explicitly not applicable and 29 unqualified rules; the aggregate remains non-actionable. Price and evidence inputs are synthetic, not investment recommendations.
- Synthetic spot book snapshot/delta state rejects stale, crossed and gapped evidence, requires a validated reconnect, and never opens a network connection. Immutable research job state models bounded claims, fencing, expiry, timeout, retry and exact artifact receipt, but does not run jobs or claim durable deployment.
- Independent financial oracles evaluated 1,100 seeded cases, and targeted regressions improved measured Python coverage to 97.64% of lines and 95.36% of critical branches. The independent child-only isolation fixture denied 20 authority imports and 29 private SQL privileges, and both old and new admission paths remained separately fenced. See [coverage qualification](COVERAGE_QUALIFICATION.md).

**575 distinct test methods verified** across the offline/evidence (451), isolated migration (105), driver (16) and G11 (3) executions. The numeric coverage thresholds are met on the measured synthetic Python source, but G20 is partial until the complete enabled invariant and mutation qualification. WP35 and G11 and G17 remain accepted only for their specific synthetic paper scopes. Data rights, real-source access, deployed identities, actual market and order execution, and live readiness remain unqualified. No real data or funded transactions were used.

## Parallel sprint 09

The latest paper architecture connects the independent reconciler, authorization and admission roles through a typed Python driver. Its transactional receipt validation refuses changed or incomplete pins and rolls back effects if the exact receipt or deadline cannot be independently verified. Actual private PostgreSQL tests cover historical retries after expiration/revocation, competing admission, unknown recovery, unvalued holdings and transaction rollback. No real accounts, data or external order paths are present.

- Research now has bounded declarative strategy specifications, causal exact indicator and regime receipts, synthetic depth-cost estimation and weighted shared-scope budgets. These are research hypotheses and test contracts, not trading recommendations or executable orders. Numeric oracles and no-lookahead checks use invented fixtures; actual market and statistical validity remain open.
- The immutable model registry pins dataset, code, feature, artifact, rights, split and training-only evidence. Incompatibility or revocation abstains/quarantines; the fixture cannot train, deserialize executable artifacts or promote models.
- The bounded local SQLite research journal uses atomic replay, fenced lease transitions and exact logical artifact receipts. Actual close/reopen, concurrent session, corruption, rollback and capacity checks passed. No worker launches or real artifact publication are performed by the fixture.
- The reproducible source/dependency inventory verifies 188 files, 50 static import roots, seven component pins and five requested archive hashes at the measured candidate. A vulnerability scan, signature verification and complete transitive runtime closure are not yet qualified.
- **694 distinct methods verified** across offline/raw evidence (549), unchanged migration (105), actual legacy driver (18), reconciled driver (19) and unchanged G11 (3) scopes. The actual expanded dual-driver instrumented run achieved 98.09% overall lines and 96.36% critical branches. The coverage harness returns nonzero because 110 opt-in methods run separately. Independent child isolation excludes 22 authority/storage imports and denies 29 private SQL privileges. Production identity and service isolation remain unqualified.

Sprint 08 measured G11/G17 paper acceptance is retained against the unchanged migrations and concurrency/recovery harnesses. The hosted paper CI re-runs actual migration and G11 qualification; real provider rights and territorial eligibility are unresolved, so no actual archive collection or training occurred. G20 is still partial, notwithstanding the numeric Python coverage result.
