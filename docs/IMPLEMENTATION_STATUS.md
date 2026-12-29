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

## Parallel sprint 10

The synthetic accounting and research fixtures now connect additional independent financial boundaries. The owner selected direct MCP development only; the final integrated qualification used independent local command jobs rather than further model agents.

- Migration 0013 persists strictly hypothetical FIFO disposals and exact cost/fee matching in segregated immutable relations. Actual acquisition capital and spendable cash do not change; projection cannot authorize a sale or new exposure. Ten actual PostgreSQL tests and seven relation hashes after restart verified this boundary. All 115 isolated migration tests passed. Current G11 requalification used all thirteen migrations: 10,000 randomized actual cases and 20,000 exact replays, zero overspend, duplicate effects or oracle mismatches, in 112.845 seconds. [G11 receipt](evidence/G11-PAPER-S10-20261228.json).
- Actual private logical backup/restore matched 25 relation hashes; the segregated hypothetical disposition and prior reconciled admission both replayed without effects, the unknown commitment remained fenced. Quiescent fixture RPO zero lost committed effects; RTO 1.726 seconds. [G17 receipt](evidence/G17-PAPER-S10-20261228.json).
- Cashflow-adjusted paper breaker evidence checks exact F51–53 fixtures: an 11% high-water drawdown suspends, a deposit does not conceal 3% daily loss, and an over-cap correlated bucket denies readiness. An explicit current digest-bound fixture review is required to clear a latch. No actual owner identity, order routing, or production risk authority is established.
- Synthetic uncertainty uses a deterministic moving-block bootstrap and conservative support proxy. Trial control predeclares candidates, counts failures and no-trades, adjusts comparisons, and requires single-use synthetic holdout evidence. These do not qualify real distributions, calibration or promotion. Bounded worker fixture steps run existing known research algorithms and verify immutable artifact bytes, with logical digest receipts persisted in the local SQLite store; bytes are not separately persisted and no production worker service runs.
- Measured local synthetic host performance used 600 correctly verified samples; warm P95 was 1.243 ms indicators, 0.459 ms depth, 0.308 ms rate budgets and 30.061 ms SQLite journal. [Benchmark evidence](HOST_BENCHMARK_QUALIFICATION.md). Six curated pure arithmetic/causality mutants were killed at the intended regression assertion without changing original source. [Mutation evidence](MUTATION_QUALIFICATION.md).
- **761 distinct test methods verified** across offline/retained evidence (606), isolated migration (115), actual legacy and reconciled drivers (18 and 19) and G11 (3). Expanded Python coverage was 97.93% lines, 95.23% critical arcs. The dual-driver measurement leaves 120 opt-in skips explicitly handled in the other fixtures. The child-only isolation fixture refused 23 authority/storage imports and 33 SQL privilege probes.

G11 and G17 retain their narrowly scoped synthetic paper acceptance. G19/G20/G21/G27/G35 remain partial. Actual data rights, external data, funded execution and release are unqualified and disabled.

## Parallel sprint 11

This sprint extends the synthetic research and paper interfaces while keeping their authority deliberately separate from trading. The owner-approved local coding workers and six independent review tracks used isolated worktrees. The integration lead reconciled each change and independently tested the combined candidate.

- Eligibility and degradation distinguish exact region, venue, account, product and capability scopes. Stale or unknown eligibility blocks new exposure, and protective review does not become a sale or unconditional cancellation instruction.
- Exact risk sizing, cashflow/liability journals, hypothetical stress and protective coverage bind independent limit and evidence receipts. Reviews corrected cumulative stop coverage reuse, requests predating evidence, fixed-point precision, conservative missing correlation and the inability of pending risks to conceal held losses. These reports have no executable authority or spendable-balance effect.
- Opportunity and portfolio reports recompute nested evidence and disposal digests, conserve lot/order quantities and attribute signed net results accurately. Stale, conflicting or unsupported evidence remains explicitly non-actionable. Human review records use exact immutable scope, expiry and one-use decisions; they do not authenticate an owner.
- Private local research dataset and model-metadata stores verify immutable content, canonical metadata and version/revocation chronology. The model store additionally binds exact registration time and ordering, checks directory permissions and accepts an independent current snapshot pin. No external artifacts, executable model deserialization or actual model promotion is performed.
- Synthetic adapter requirements, surveillance, source credibility, resource admission, scheduling, drift and staged release contracts preserve explicit limits and missing evidence. A bounded in-process JSON-RPC fixture exposes three typed read-only health/job views only. It does not listen on a network, accept an actual MCP client or establish production authentication.
- The existing private PostgreSQL migration, G11 concurrency and G17 restore evidence is retained for the unchanged database/harness scope. The updated independent isolation fixture denied 33 authority/storage imports, 33 SQL privilege probes and all three tested socket families without changing financial records. Twelve reviewed synthetic mutations were detected at their intended assertions; the original source remained unchanged. All five pinned artifact checks passed against the exact measured source inventory.

**1,082 distinct test methods verified** across offline/retained evidence (927), unchanged isolated migration (115), actual legacy and reconciled driver workflows (18 and 19), and unchanged actual G11 qualification (3). The instrumented dual-driver run passed 962 methods with 120 explicitly separate opt-ins, zero failures or errors, 98.43% overall lines and 96.40% critical branch arcs. The numeric thresholds passed without exclusions. The complete G20 invariant and mutation catalogue is still partial. Hosted CI requalifies the database scope.

The original roadmap is unchanged. Actual data rights, real provider access, actual market validation, production identity and isolation, funded execution, and release readiness remain unqualified. `LIVE_TRADING_ENABLED=false`; `RELEASE_QUALIFIED=false`.

## Parallel sprint 12

The adaptive research and interface phase adds thirteen isolated synthetic contracts. Actual data, accounts and orders remain disabled.

- Strategy discovery accepts only bounded data-only templates and verifies the full typed trial plan, dataset, protocol, validation membership and distinct causal evidence. The matched competition retains all predeclared trial slots, including failed and no-trade outcomes. Its frozen baseline and exact typed retained ledger independently reconstruct the selection; same strategy/seed aliases, reused evidence and fabricated positive assessment rows are rejected. A 1,000-slot synthetic case retains all observations. Feasibility-first Pareto fronts reject unsupported or negative after-cost expectancy, cost, tail and risk violations before ranking research candidates.
- The outcome journal segregates simulated paper, demo, declined and counterfactual identities, matures labels only after confirmed horizon evidence, and checks exact signed gross/fee/slippage/funding attribution. Renamed proposal/decision evidence and reused component receipts cannot double-count outcomes. Descriptive counterfactuals preserve no-trade comparisons, explicit bounded fill/cost uncertainty and unavailable actual attribution; decision, propensity and post-decision evidence must be distinct. No unsupported causal or actual performance claim is made.
- Practitioner dossiers use invented versioned sources, rights, credibility, contrary evidence, independent reviewer identities and one expected learner's submitted worksheets. Synthetic acquisition planning pins issuance rights assertions, UTC cadence, expiry and deduplication; current permitted review cannot be suppressed by revoked historical content. Regime adaptation pins exact candle interval, compatible strategy, mature drift and current rights; stale, incompatible or low-support evidence routes to abstention or scoped suspension rather than automatic retraining.
- Independent validation reconstructs the locked synthetic trial, artifact, holdout and reviewer evidence. Strict nested evidence types prevent numeric equality from accepting malformed booleans, counts or fractions. Synthetic signal review replays the submitted rule, strategy, data split, calibration, uncertainty, depth and contrary evidence. The unresolved professional rules and incompatible synthetic venue namespaces deliberately prevent readiness. No authentication, independent signing, actual promotion or authority is established.
- Read-only projections cover market values, the four paper mandate values, decision and consumed-review state, and curriculum progress. Market bars and books must be reconstructable from bounded causal histories; stale values and unavailable rights remain visible and are not treated as current. The dashboard pins the complete curriculum and receipt roster, one synthetic learner, unique worksheet evidence and a freshness policy. A late resubmission cannot make old work current. These projections are not yet a deployed web application.

The final local source/test candidate `36024abb4d14967cadd0fe1de4705c51bf29fc09` passed the entire offline and retained-evidence suite with 1,125 successful methods, 155 separate opt-ins, and no failures or errors. The isolated package refused 35 excluded imports and 33 SQL privilege probes without changing financial records. Twelve curated mutations passed their intended-assertion tests and all five locked artifact hashes verified. No migration or external trading path changed. Across the separate unchanged SQL migration and G11 fixtures and actual dual-driver tests, **1,280 distinct test methods** were verified. Instrumented Python coverage was 98.61% overall lines and 96.95% critical branch arcs, with 1,160 successful methods, zero failures/errors and 120 explicitly separate opt-ins. Full invariant and release qualification remain partial.

No new overall release gate is accepted solely from these foundations. Actual market data access, production deployments, authenticated review, extended real-time soak and funded execution are outside this scope. `LIVE_TRADING_ENABLED=false`; `RELEASE_QUALIFIED=false`.

## Serial development: resource containment

Development moved to a resource-constrained Linux host and now runs
sequentially. The published Sprint 12 baseline was independently
requalified: 1,123 offline methods and all 115 PostgreSQL migration methods
passed; the hash-locked dual-driver coverage run passed 1,160 methods with
120 separately exercised or opt-in skips, zero failures and errors,
98.61% overall line coverage and 96.95% critical branch coverage. The
independent isolation fixture denied 35 mutation imports, 33 SQL privileges
and three socket families. SCRAM verified five distinct identities, 14
authentication denials and 27 privilege/escalation denials. The private
backup/restore fixture matched 25 relations and retained the outstanding
commitment; measured quiescent recovery was 7.326 seconds with no lost
committed transactions. These are local synthetic results, not production
qualification. The unchanged prior G11 evidence remains scoped to its
measured original source and host.

The new [resource containment fixture](RESOURCE_CONTAINMENT_QUALIFICATION.md)
runs four fixed inert subprocess cases sequentially under actual Linux
address-space and CPU limits and a bounded wall timeout. All four children
started under the limits and were reaped; all 82 independent parent
arithmetic checks matched. The new two-method regression failed before the
fixture was implemented and passed afterward. Full offline discovery
executed 1,282 methods: 1,125 passed, 157 separate opt-ins, no failures or
errors. Compilation and diff integrity passed. No financial code, database
migrations, data rights, credentials or external routes changed.

WP69 and G29 remain partial until sustained actual critical-worker load,
deployed resource enforcement and full F35/F76/F77 qualification. Live
trading and release qualification remain disabled.

## Serial development: instrument revision evidence

The synthetic spot adapter now binds each metadata observation to an
immutable version, explicit evidence digest and bounded 60-second fixture
freshness window. A research request must match the independently supplied
current digest, original proposal digest, venue, symbol and time. The exact
request digest includes price, quantity and evaluation time. A changed lot,
fee or other metadata revision requires fresh research evidence even when
the old quantity would fit the new lattice. In the F32 fixture, a quantity
of 0.06 is rejected after the lot changes from 0.01 to 0.1; no silent
rounding occurs. A fresh exact 0.1 research quantity passes lattice
validation but never becomes actionable authorisation.

The measured source/test commit `9210d61862e2d0ad771a1444bed1154234d77eda`
passed 19 focused adapter methods, including five new revision tests.
Targeted module coverage reached 472 of 473 lines and 208 of 210 branch
arcs. The local full dual-driver run discovered 1,287 methods: 1,167
passed, 120 separately exercised or opt-in skips, zero failures and
errors. Overall line coverage was 18,702/18,965 (98.61%); critical arcs
6,064/6,254 (96.96%). The numeric thresholds passed; the gate remains
partial because these runs do not qualify all invariant and mutation cases.
Compilation and diff checks passed. No database migration or external
route changed.

This adds synthetic evidence for F32 and I07/I31, not proof of authenticated
venue metadata, live lifecycle behaviour, or approval dispatch fencing.
Real-market connectivity and release qualification remain disabled.

## Serial development: instrument mutation qualification

The private exact-commit mutation harness detected all fourteen curated
failures, including the two synthetic metadata revision defects described
in [mutation qualification](MUTATION_QUALIFICATION.md). The intended
assertions in unmodified tests passed; the original source remained
unchanged. [Supply-chain inventory](SUPPLY_CHAIN_QUALIFICATION.md) regenerated
for the exact candidate and independently verified all five requested
artifact hashes.

The full offline suite discovered 1,289 methods: 1,132 passed, 157 separate
opt-ins, zero failures and errors. Compilation and diff checks passed.
Financial source, migrations and runtime permissions did not change in
this test-only slice. The previous instrument revision numeric coverage
is retained for its measured scope; full G19 and G20 remain partial.

## Serial development: loss-sequence discipline

The synthetic paper breaker now evaluates a complete immutable sequence of
reconciled closed-trade results against a configured consecutive-loss limit
and cooldown. It uses the actual observation time, rejects duplicate
identities or evidence, stale history, scope mismatches and invalid
chronology. A gain or elapsed cooldown cannot clear an existing latch.
An exact current policy/history review, after cooldown expiry, is required.
The reviewed result binds the review digest and evaluation time. The separate
protective reduction review remains available, with no actionable authority.

Measured source/test candidate 01f73bc1e8247ed09c7d9ef3fe78e983ef964017
passed 22 focused breaker methods,
including seven new discipline methods. The full dual-driver run discovered
1,296 methods: 1,176 passed, 120 separate opt-ins, zero failures or errors.
Overall lines 18,847/19,110 (98.62%), critical branches 6,096/6,286 (96.98%);
the numeric thresholds passed. Compilation and diff checks passed. No
migration, credentials, market connection or executable trading route changed.

PR32/WP77/G35 remain partial until independent historical evidence, actual
authenticated review and deployed risk controls are qualified. This fixture
does not authorize a trade or guarantee loss limits.

## Parallel sprint 13

The synthetic foundations now include an integrated offline demonstrator, model training and lifecycle review, independently checked paper replay and fault simulation. The ten work packages that previously had no implementation evidence now have scoped fixture foundations, but no actual operating environment is qualified by that fact.

- The regional adapter exercises explicitly fictional entity, source, spot instrument and signed funding metadata with strict rights and source/payload/receipt pins. It does not claim equivalence to an actual OKX regional API or permit derivatives execution. The toy instrument maintenance and collateral fixture uses invented exact values, distinct source/scenario evidence and independent denial of unknown or incompatible contracts; no real liquidation price, leverage or market entitlement is inferred.
- An independent integer accounting oracle checks all 13 synthetic canonical lifecycle scenarios and 39 prefixes, including duplicate fills, rejected evidence, late cancellation and lost-ack recovery. Exact typed journal and immutable wire records, complete receipt roster and independently derived actual recovered settlement are bound. A separate scope tuple fixture exercises 64 paper/demo mismatch combinations and independent detached receipt replay; neither fixture performs actual demo transport.
- The fictional shadow review verifies the source, scoped hypothetical outcome ledger and immutable actual paper-reference basis. Fresh mark evidence can change valuation, but the same ledger revision cannot change cash, reserves or acquired basis. Hypothetical outcome sums never enter actual balances or actual win-rate accounting.
- A deterministic toy challenger fits only the independently pinned training projection and preserves failed candidates. It verifies that changed holdout values cannot alter fitted artifact bytes. The model lifecycle reconstructs historical independent validation and current rights separately, retains immutable review/retire/rollback records and rejects self-review or stale/revoked contexts. Independent identities remain synthetic, not authenticated signing or promotion authority.
- The adaptive fixture combines versioned source/rights and worksheet evidence, chronological data, training projection, independently verified artifact, model review and segregated hypothetical outcome evidence with exact stage and incident replay pins. It remains research-only; authenticated incident clearance, actual paper feedback, signing, promotion and real model performance remain unqualified.
- An accelerated seed-73 soak exercises 72 virtual hourly scenarios, 360 checkpoints and 4,680 independent invariant checks with zero failures. Forty-five intentionally unknown terminal states retain full commitments. Eighteen malformed events are rejected without changing prior state. Verified receipt reproduction also rejects rehashed or missing checkpoint evidence. Actual wall-clock runtime of the representative seed run was 0.530 seconds, not 72 hours; no claim is made about continuous operation or 30-day soak readiness.
- The fixed in-process protocol client performs real fixture initialization, catalog validation and three bounded read-only reads, including outage, denial, stale and malformed response rejection. The static HTML renderer binds independent market, paper administration and learning projection pins; meaningful stale/gap/rights labels, exact mandate and learner progress, escaped content and output limits are tested. Run the self-contained fictional workspace with `PYTHONPATH=src python3 -m ai_quant.research_demo_workspace > demo.html` and open the generated file locally. No server, network access, controls or external assets are needed. The local HTML parser and command execution are verified; an attempted isolated headless Firefox check could not launch because the installed Snap wrapper required unavailable capabilities. Actual browser E2E remains unqualified rather than bypassing confinement.

All later data, account, deployment and release conditions remain explicit in the roadmap register. `LIVE_TRADING_ENABLED=false`; `RELEASE_QUALIFIED=false`.

### Recovered integrated qualification

Sprint 13 was reconciled with the subsequent serial development changes
after the original development host reconnected. Exact source/test candidate
`644404889c729fba745ed7cceabe61163f146460` passed the combined instrumented
dual-driver suite: 1,452 discovered, 1,332 passed, 120 separate opt-ins,
zero failures and errors. Overall line coverage was 21,999/22,292 (98.69%);
critical branches 7,237/7,448 (97.17%). The numeric targets were met.
The earlier interrupted run is not counted.

Actual private isolation denied 40 authority/storage imports, three kernel
socket families and 33 database privileges without changing financial
records. Five SCRAM identities, 14 authentication denials and 27
privilege/escalation denials were verified. The private backup/restore
matched 25 relations, retained the unresolved commitment and fenced both
admission modes; quiescent RPO zero and fixture RTO 1.666 seconds were
observed. Fourteen curated mutations were detected at the intended
assertions. The exact dependency inventory regenerated and all five
requested artifact hashes verified. Actual provider rights, complete
catalogue qualification and deployed release/financial authority remain
unqualified.

## Recovered Sprint 14

The saved work was reconciled after the host interruption. The unsigned
release-evidence source file lost during the interrupted write was rebuilt
from retained tests, then independently strengthened. Six integrated
slices now provide:

- A bounded read-only loopback HTTP view, and a separate fixed MCP-shaped
  HTTP fixture with actual loopback session initialization, catalog and
  three read operations. Invalid method, host, scope, framing and deadline
  are rejected. These listeners are ephemeral, are never publicly
  exposed and do not establish real Dot/tunnel authentication.
- Immutable synthetic dataset ingress binds exact source-rights assertions,
  partition bytes, chronological replay and private storage. Denied or
  revoked access is quarantined before publication or read; actual
  provider rights remain unqualified.
- Seconds-scale wall-clock soak observations bind monotonic time, boot
  identity, UTC chronology and the independently pinned accelerated
  workload. Exceptions latch a terminal incident; failed replacement
  preserves earlier evidence, and a retained first append can be
  recovered with its independent plan pin. Symlink, hardlink, permissions
  and noncanonical checkpoint tests deny invalid evidence. Neither
  isolated elapsed samples nor 72 virtual hours establish a continuous
  72-hour or 30-day service soak.
- An unsigned synthetic release bundle verifies the exact root Git object
  bytes, master-roadmap digest, independent artifact pins, duplicate
  payload refusal, chronology, and the exact 48-gate matrix. This is
  content verification, not recursive object closure, signatures,
  authenticated eligibility or release authority.
- The canonical SPDX 2.3 candidate export independently reconstructs
  source/dependency records and hashes without fetching external data.
  Formal external schema validation, security scanning, licence closure
  and signing are still unqualified.

The first full traced test run correctly reported a workload overrun:
independent tracing measured the same pinned workload at 13.1804 seconds,
which exceeded its three-second observation cadence. The actual-clock
integration test now executes the unchanged three-second cadence in an
isolated, untraced interpreter and a separate regression checks overrun
latching. Both the eight traced focused methods and the real-clock
subprocess passed. No application limit or verification logic was relaxed.

Exact measured source/test candidate `8d4ad54be8593aa7b85a2f65bad3d5dd7f76bc28`
discovered 1,493 instrumented methods, 1,373 passed, 120 separate opt-ins,
zero failures/errors. Overall lines 22,954/23,316 (98.45%); critical branch
arcs 7,504/7,768 (96.60%). The numeric thresholds passed. Actual isolation
denied 45 authority/storage imports, three kernel socket families and
33 SQL privileges with financial records unchanged. All 14 curated
mutations passed the intended-assertion checks; the canonical inventory
and SPDX candidate regenerated and five artifact hashes verified.

Production integration, real-market data rights, authenticated release
authority and lengthy continuous soak remain unqualified. Live trading
and release qualification remain disabled.
