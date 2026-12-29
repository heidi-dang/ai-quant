# Roadmap acceptance register

The roadmap is immutable. This register tracks engineering evidence separately from acceptance. **Partial** means a useful implementation or verified slice exists, not that the package or gate passed. **Pending** means no accepted implementation. **Conditional** means explicit prerequisites or authorization are required. **Accepted** names the exact qualified scope; a paper acceptance does not qualify demo, live or overall release. A gate can be accepted only with reproducible evidence against a specific source candidate and qualified scope.

## Work packages

| ID | Work package | Status | Evidence or outstanding requirement |
| --- | --- | --- | --- |
| WP01 | Immutable upstream baselines | Partial | Pinned upstream candidates and private PG/runtime manifests; complete release locks still open. |
| WP02 | Licences and data rights | Partial | Purpose-scoped synthetic rights and lineage quarantine; Binance archive terms candidate, territorial eligibility unresolved. |
| WP03 | Dependency compatibility | Partial | Python 3.12/3.13 and hash-locked fixture driver; complete future service dependency graph pending. |
| WP04 | Development environments | Partial | Private Unix socket, SCRAM roles and child-only socket guard; separate deployed OS identities pending. |
| WP05 | Repository architecture | Partial | Isolated domain, research and finance modules; full application boundaries pending. |
| WP06 | Config/secrets | Partial | Private fixture credential generation and scope constraints; deployed secret store pending. |
| WP07 | Domain schema | Partial | Exact AUD spot, UTC envelopes and candidate schemas; FX and additional instrument contracts pending. |
| WP08 | CI harness | Partial | Deterministic CI and isolated actual database fixtures; complete catalogue and coverage pending. |
| WP09 | CCXT unified adapters | Partial | Typed synthetic capabilities and precision metadata, fail-closed unsupported operations and immutable current revision/request pins; actual CCXT and venue qualification pending. |
| WP10 | Eligibility registry | Partial | Immutable synthetic country/entity/account/product eligibility, revision/expiry and revocation checks; real territorial/account eligibility pending. |
| WP11 | Kraken public spot | Partial | Synthetic Kraken-shaped trades and rights admission; actual licensed feed and recovery pending. |
| WP12 | OKX regional public | Partial | Fictional regional/entity-specific spot and signed funding metadata replay with exact source and rights pins; actual OKX regional contracts still unqualified. |
| WP13 | WS recovery | Partial | Synthetic order-book snapshot/delta, sequence, epoch and stale/gap recovery verified; real venue transport pending. |
| WP14 | Shared rate limits | Partial | Synthetic weighted venue/account/IP budgets, reserved capacity and cooldown; actual provider and durable coordination pending. |
| WP15 | Adaptive surveillance | Partial | Bounded synthetic coarse/focused surveillance and workload shedding; live source scheduling and resource qualification pending. |
| WP16 | Historical storage | Partial | Actual private synthetic partition ingress, exact source-rights/payload/lineage replay and irreversible quarantine; licensed durable production storage pending. |
| WP17 | Indicators | Partial | Exact causal synthetic SMA/EMA/range/volume and horizon oracle; verified actual data pending. |
| WP18 | Regimes | Partial | Deterministic synthetic regime classification and disjoint chronological stability fixture; real OOS stability pending. |
| WP19 | Liquidity/costs | Partial | Exact fresh synthetic book-depth cost estimate with fees, slippage, partial/no fill; actual venue/funding/FX not qualified. |
| WP20 | Baseline strategies | Partial | No-trade and scheduled after-cost synthetic baselines; full validation remains pending. |
| WP21 | Probability | Partial | Training prior and held-out synthetic calibration; effective support and actual distribution unqualified. |
| WP22 | Uncertainty | Partial | Seeded synthetic block-bootstrap, bounded sample support and abstention; dependence and real outcome calibration pending. |
| WP23 | Chronological validation | Partial | Chronological split, precommitment digests and purge; independent locked holdout pending. |
| WP24 | Model registry | Partial | Private SQLite immutable synthetic model metadata and revocations with content pins; actual model artifact/training and independent holdout qualification pending. |
| WP25 | Strategy contracts | Partial | Bounded immutable declarative strategy, explicit exit/invalidation and evidence timing; non-actionable synthetic hypotheses only. |
| WP26 | Backtesting | Partial | Deterministic synthetic replay and baseline evaluation; full historical backtest pending. |
| WP27 | Overfit controls | Partial | Immutable declared synthetic trial ledger, selection correction and single-use holdout evidence; independent durable holdout and actual trial qualification pending. |
| WP28 | Nautilus integration | Partial | Independent integer accounting parity oracle verifies canonical synthetic lifecycle and recovery prefixes; actual Nautilus adapter and authorized comparison pending. |
| WP29 | Digital twins | Partial | Synthetic trades, bars and immutable spot book recovery; actual venue and derivative fidelity unqualified. |
| WP30 | Stress simulation | Partial | Exact synthetic cash-funded position and haircut stress fixtures; actual venue/derivative stress and distribution qualification pending. |
| WP31 | Live shadow portfolio | Partial | Pinned synthetic shadow observation review, exact hypothetical outcome replay and distinct actual reference balances; real current authorized feed and actual shadow qualification pending. |
| WP32 | Promotion | Partial | Synthetic historical independent validation, review/retire/rollback lineage with exact recorded/current rights and scope; authenticated signing and promotion remain unavailable. |
| WP33 | Exact double-entry ledger | Partial | Balanced synthetic settlement and signed cashflow journals with identity/replay and projected-versus-spendable separation; complete authoritative multi-currency ledger pending. |
| WP34 | Capital isolation | Partial | Scope-locked paper balances and restricted roles; tenant/account/collateral isolation pending. |
| WP35 | Atomic reservations | Accepted | Paper scope 8a0a5b1: lock-bound reservation, F11 both orders and G11 10,000 interleavings; [receipt](evidence/G11-PAPER-20261228.json). Current 0013 schema requalified in [Sprint 10](evidence/G11-PAPER-S10-20261228.json). |
| WP36 | Exposure | Partial | Exact linked-group and portfolio exposure assessment; external marks/correlation authority pending. |
| WP37 | Cost accounting | Partial | Durable segregated hypothetical FIFO and signed cashflow/funding liability projections; exact reconciliation, spendable capital unchanged; actual sale/FX/funding pending. |
| WP38 | Independent risk | Partial | Separate actual Python role driver and current reconciled SQL admission; unvalued holdings block; external valuation and production authority pending. |
| WP39 | Immutable authorization | Partial | Immutable grant, snapshot, epoch, expiry, candidate and consumption receipts; authenticated owner authorization pending. |
| WP40 | Durable lifecycle | Partial | Immutable event inbox, terminal settlement and acquisition; actual venue lost-ack/reconciliation pending. |
| WP41 | Paper execution | Partial | Synthetic paper workflow; complete simulator and deployed isolation not accepted. |
| WP42 | Demo isolation | Partial | Synthetic paper/demo isolation tuple matrix, independently verified receipt for account/database/mock credential class/route/flag; actual deployed account and network separation pending. |
| WP43 | OKX demo | Conditional | Separate authorized eligible demo account and rights required. |
| WP44 | Other demos | Conditional | Separate provider eligibility and account authorization required. |
| WP45 | Autonomous mandate | Partial | Four exact mandate values, revocation and cap enforcement; owner UI and protective exit pending. |
| WP46 | Protective orders | Partial | Typed synthetic protective coverage and review decisions, no reversal or automatic cancel; actual venue reduce semantics and execution qualification pending. |
| WP47 | Emergency/recovery | Partial | Latest private restore preserves both admission paths and unresolved journal; production supervision, safe exits and escalation pending. |
| WP48 | Live readiness | Conditional | Real readiness independently gated; no live activation authorized. |
| WP49 | Private MCP | Partial | Fixed ephemeral loopback MCP-shaped HTTP transport, initialization/list/read-only tools and strict framing; deployed private tunnel and authentication pending. |
| WP50 | Dot interoperability | Partial | Actual local loopback client/three fixed reads, initialization/catalog, denial/outage/stale and malformed responses; actual Dot/tunnel compatibility pending. |
| WP51 | AI security | Partial | Strict bounded typed request parsing, scope checks, source text treated as evidence; full deployed tool threat and prompt-injection qualification pending. |
| WP52 | Opportunity reports | Partial | Immutable synthetic non-actionable opportunity receipt across rule, strategy, uncertainty and depth pins with explicit contrarian risks; actual opportunity certification pending. |
| WP53 | Approval centre | Partial | Immutable synthetic review record, expiry, revoke and exact one-use transition; no authenticated owner or actual approval authority. |
| WP54 | Market terminal | Partial | Typed synthetic UTC market projection and actual ephemeral loopback read-only HTML; browser E2E, licensed data and deployed UI pending. |
| WP55 | Portfolio/performance | Partial | Exact synthetic current portfolio and segregated hypothetical disposal/P&L projection, digest and FIFO reconciliation; deployed UI and actual account history pending. |
| WP56 | Autonomous admin | Partial | Read-only synthetic administration view with exactly four mandate values and review/degradation state; actual authenticated administration pending. |
| WP57 | Security isolation | Partial | Private SCRAM, narrow role and socket-denial fixtures; complete production isolation pending. |
| WP58 | Concurrency | Partial | Transaction locking and concurrency qualification; complete employee/service fencing pending. |
| WP59 | Execution faults | Partial | Synthetic invalid prefix, duplicates, late expiry and rollback; full execution fault catalogue pending. |
| WP60 | Backup/recovery | Partial | Private logical backup/restore and recovery gate verified; encrypted versioned production backups pending. |
| WP61 | Supply chain | Partial | Exact source inventory and reproducible SPDX 2.3 candidate; external schema validation, vulnerability scan, signatures and full closure pending. |
| WP62 | Host performance | Partial | Actual host 600 validated synthetic indicator/depth/rate/journal latency samples; end-to-end ingress/risk/MCP and load qualification pending. |
| WP63 | Soak | Partial | Accelerated 72-virtual-hour invariant fixture and actual seconds-scale persisted samples, overrun/clock/restart evidence; continuous 72h/30d pending. |
| WP64 | Release evidence | Partial | Unsigned exact-source 48-gate matrix and independently pinned artifact metadata/bytes; external signing, recursive closure and full release evidence pending. |
| WP65 | Advanced capital/collateral/liabilities | Partial | Exact synthetic cashflow liabilities and conservative collateral/haircut stress; real FX/collateral/margin rules pending. |
| WP66 | Capability-specific degradation | Partial | Exact scope degraded synthetic capabilities; qualified reduction review separated from entries, unknown protection never cancels; deployed outage and venue matrix pending. |
| WP67 | Autonomous research lifecycle | Partial | Bounded synthetic fixture computation and verified artifact bytes, durable SQLite logical receipt/fences; actual deployed worker and 24-hour continuity pending. |
| WP68 | MCP authority registry | Partial | All 48 typed nonfinancial capability names and 480-case offline role/environment matrix; actual MCP authentication and isolation pending. |
| WP69 | Workload isolation | Partial | Bounded synthetic admission and exact replay, plus fixed local child CPU/address-space/wall-limit fixture; actual critical-worker load and deployed quotas pending. |
| WP70 | Advanced fault injection | Partial | Independent synthetic adversarial and fault fixtures; full F25–40 catalogue pending. |
| WP71 | Drift and probability requalification | Partial | Immutable synthetic drift thresholds, mature-only outcomes and calibration evidence, abstention/suspension on stale or revoked evidence; actual drift distributions/retraining pending. |
| WP72 | Staged release/recovery | Partial | Synthetic staged release compatibility and rollback evidence pins, mixed-version failure guards; actual deployment/rollback qualification pending. |
| WP73 | Rulebook | Partial | All 40 versioned rule receipts, explicit N/A and hard-rule rejection; seven supported synthetic passes, remaining applicable rules unqualified. |
| WP74 | Risk sizing | Partial | Exact conservative lot sizing with tighter independent mandate/capital/correlation/fee/stop bounds; F41–45 synthetic tests; actual venue/derivative oracle pending. |
| WP75 | Stops/exits | Partial | Synthetic long entry/stop constraints and hypothetical disposals; protective exit dispatch not qualified. |
| WP76 | R/R and expectancy | Partial | Cost-adjusted baseline and conditional outcomes; real strategy expectancy/SR not qualified. |
| WP77 | Drawdown and portfolio breakers | Partial | Exact cashflow-adjusted HWM, UTC loss and correlation budgets, plus synthetic PR32 loss-sequence cooldown and exact review latch; deployed controls pending. |
| WP78 | Futures/leverage | Partial | Invented collateral and maintenance stress fixtures with exact arithmetic, fail-closed eligibility and evidence alias rejection; actual futures/leverage and liquidation qualification pending. |
| WP79 | Signal certification | Partial | Independent synthetic signal evidence reconstruction, policy, calibration, uncertainty, depth and contrary evidence; unresolved rules and venue identity mismatch remain non-actionable. |
| WP80 | Professional benchmark suite | Partial | Seeded independent numerical tests; complete benchmark programme pending. |
| WP81 | Persistent knowledge engine | Partial | Immutable synthetic knowledge source credibility and evidence registry, purpose-specific version/retraction; durable governed knowledge engine and actual sources pending. |
| WP82 | Professional practitioner research | Partial | Synthetic practitioner dossiers with versioned cited source/rights, contrary evidence, distinct reviewer and one learner’s submitted exercise proof; real source review pending. |
| WP83 | Continuous acquisition | Partial | Bounded rights-pinned synthetic cadence, backpressure, dedup and review planning; actual acquisition and deployed worker pending. |
| WP84 | Strategy discovery | Partial | Pure data-only restricted strategy templates, exact typed trial-plan and distinct evidence checks; actual sandbox/discovery workflow pending. |
| WP85 | Strategy competition | Partial | Matched synthetic competition protocol with complete immutable trial roster, failed/no-trade retention and independent statistical receipt; deployed durability pending. |
| WP86 | Multi-objective optimization | Partial | Exact synthetic feasibility-first Pareto fronts with net expectancy, uncertainty, cost, tail and risk bounds; actual data/calibration pending. |
| WP87 | Outcome learning | Partial | Segregated synthetic outcome journal with mature labels, exact signed non-overlapping attribution and alias protection; actual reconciled outcome provenance pending. |
| WP88 | Counterfactual learning | Partial | Descriptive synthetic replay compares no-trade and bounded fill/cost scenarios; no actual balance effects or causal claims; real qualified replay pending. |
| WP89 | Regime adaptation | Partial | Scoped synthetic model/regime and mature drift review, unknown evidence abstains; no automatic promotion or risk expansion; actual qualification pending. |
| WP90 | Controlled model improvement | Partial | Deterministic synthetic baseline/challenger training-only projection commitment, exact artifact and independent historical review linkage; actual independent signed retraining and rollback pending. |
| WP91 | Source credibility | Partial | Typed synthetic credibility/provenance, purpose, expiry, evidence pin, version and revocation; actual verified external credibility and contradiction resolution pending. |
| WP92 | Knowledge/strategy version control | Partial | Private SQLite synthetic model metadata versioning and revocation plus exact pins; full governed persistent knowledge/strategy revision control pending. |
| WP93 | Learning scheduler | Partial | Bounded synthetic schedule planning with UTC cutoffs, unique cadence, backpressure and restart replay; deployed learning scheduler and real continuity pending. |
| WP94 | Independent learning qualification | Partial | Synthetic typed independent validator/reviewer identities and exact locked holdout/reproducibility pins; actual authenticated signature and independent environment pending. |
| WP95 | Learning dashboard | Partial | Read-only synthetic curriculum view from complete pinned evidence roster, stale/failed visibility, exact exercise progress; deployed UI and 80-subject evidence pending. |
| WP96 | Integrated adaptive intelligence | Partial | Bounded end-to-end synthetic evidence pipeline for source, dataset, training, validation, governance, hypothetical outcomes and incident replay; actual integrated adaptive release pending. |

## Release gates

| ID | Gate | Status | Evidence or outstanding requirement |
| --- | --- | --- | --- |
| G01 | Supply reproducibility | Partial | Pinned candidate and fixture hashes; full product lock graph pending. |
| G02 | Data rights | Partial | Synthetic rights guards; licensed actual source and retraction propagation pending. |
| G03 | Adapter contracts | Partial | Typed synthetic capabilities, precision and F32 stale metadata guard, plus fictional regional spot/funding normalization and exact source pin; actual provider/CCXT contracts unqualified. |
| G04 | Market recovery | Partial | Synthetic snapshot/delta recovery, clock/sequence gaps, reconnect and malformed book tests; authenticated source and venue transport pending. |
| G05 | Financial arithmetic | Partial | Exact synthetic cashflow, settlement, FIFO and portfolio accounting oracles; complete real FX/funding/precision pending. |
| G06 | Model reproducibility | Partial | Synthetic indicator/regime and model evidence digest verification; actual model artifact reproducibility pending. |
| G07 | Calibration | Partial | Synthetic training-only outcome, bootstrap uncertainty and holdout identity; independent locked OOS skill and actual calibration pending. |
| G08 | Leakage/overfit | Partial | Causal features and synthetic preregistered trial correction/single-use holdout evidence; actual five-fold and independent durable holdout qualification pending. |
| G09 | Twin fidelity | Partial | Synthetic parity oracle of 13 scenarios and 39 canonical lifecycle/recovery prefixes, distinct hypothetical shadow outcomes; actual authorized demo fidelity comparison pending. |
| G10 | Invariants | Partial | Selected financial invariants and role tests, full I01–40 catalogue pending. |
| G11 | Atomic concurrency | Accepted | Paper scope 8a0a5b1: 10,000 real PostgreSQL interleavings, 20,000 replays, no overspend/duplicates; [receipt](evidence/G11-PAPER-20261228.json). Latest reconciled-mode [receipt details](evidence/G11-PAPER-S10-20261228.json). |
| G12 | Order reconciliation | Partial | Durable hypothetical lost-ack journal and restart, late-fill proof and scope fence; complete actual venue matrix pending. |
| G13 | Isolation | Partial | Actual child socket guard, 45 authority/storage imports and 33 private SQL denials, synthetic scope tuple matrix; deployed isolation and credentials unqualified. |
| G14 | Human authorization | Partial | Immutable synthetic review plus existing signed grant/expiry/role boundaries; authenticated owner and complete matrix pending. |
| G15 | Four-value mandate | Partial | Four values and caps; UI/protective exits pending. |
| G16 | Dot/tunnel | Partial | Actual ephemeral loopback MCP-shaped three-read transport, client initialization/catalog/denial/framing; actual Dot/tunnel authentication pending. |
| G17 | Recovery | Accepted | Paper scope 7040a22: 25 restored relation hashes, unknown retained, hypothetical FIFO projection exact and both paths fenced; quiescent RPO zero lost effects, RTO 1.726 s; [receipt](evidence/G17-PAPER-S10-20261228.json). |
| G18 | Webapp | Partial | Static HTML served over actual ephemeral loopback, typed read-only synthetic projections; browser E2E and deployment pending. |
| G19 | Security/dependencies | Partial | Reproducible exact inventory (323 files, five checked archives) and SPDX 2.3 candidate; external schema, licence/security scan and signatures pending. |
| G20 | Test adequacy | Partial | 1,373 passed in latest dual-driver run (120 separate opt-ins); 98.45% lines, 96.60% critical arcs; fourteen curated mutation checks, full catalogue pending. |
| G21 | Host benchmark | Partial | 600 actual local synthetic timing samples with independent correctness checks; full host ingress/risk/MCP and resource saturation pending. |
| G22 | Soak | Partial | Accelerated 72 virtual hours, 4,680 invariant checks and actual seconds-scale persisted samples with clock/overrun incidents; continuous 72h/30d pending. |
| G23 | Eligibility/demo | Conditional | Separate authorized demo account and verified product/region rights required. |
| G24 | Live readiness | Conditional | Independent legal/provider/account and security qualification; no funded action authorized. |
| G25 | Advanced accounting/portfolio | Partial | Exact synthetic cost/liability, stress/haircut and invented collateral/maintenance fixtures; actual venues, derivatives and full scope oracle unqualified. |
| G26 | Degradation | Partial | Synthetic per-scope degradation, unknown protective-state denial and reduction review separation; actual venue and complete outage matrix pending. |
| G27 | Research continuity | Partial | Actual deterministic fixture computations and durable logical receipts, restart/fence/replay checks; deployed worker and 24-hour outage qualification pending. |
| G28 | Authority | Partial | Offline 48-tool authority matrix, actual database restrictions and three fixed loopback read-only tools; deployed transport/authentication pending. |
| G29 | Resource containment | Partial | Synthetic admission and priority reserve/replay; actual fixed child resource-limit checks, parent arithmetic continuity; deployed resource and critical-worker latency qualification pending. |
| G30 | Fault containment | Partial | Rollback and negative fixtures; full F25–40 and fault containment pending. |
| G31 | Security boundaries | Partial | Private role authentication and security tests; full threat coverage pending. |
| G32 | Professional rulebook | Partial | 40 typed rule receipts, exact scope/time binding and fail-closed aggregation; full rule qualification pending. |
| G33 | Sizing and leverage | Partial | Exact conservative synthetic sizing and invented leverage/margin stress permission denial; actual venue/derivative leverage qualification pending. |
| G34 | Signal evidence | Partial | Synthetic signal evidence independently replays rule, strategy, calibration, uncertainty and depth; incompatible scope and unresolved applicable rules deny readiness; actual qualification pending. |
| G35 | Loss and discipline | Partial | Exact synthetic F51–53 loss/drawdown, correlated exposure and PR32 cooldown/review evidence; full stop/overtrade and authoritative deployment pending. |
| G36 | Drift | Partial | Synthetic feature/outcome drift and scoped regime review with mature-label support, suspension and stale/insufficient abstention; actual requalification pending. |
| G37 | Strategy/model lineage | Partial | Immutable synthetic strategy/model lineage and typed historical governance/rollback evidence, revocation deny; production signed authenticated promotion pending. |
| G38 | Upgrades/rollback | Partial | Verified forward migration and restart, synthetic staged compatibility/mixed-version records; actual rollback and deployment pending. |
| G39 | Knowledge credibility | Partial | Typed synthetic dossiers with credible source/rights, contrary evidence, distinct review and actual submitted synthetic worksheets; real source credibility pending. |
| G40 | Revision/retraction | Partial | Synthetic lineage quarantine, purpose-specific rights and immutable private dataset ingestion/replay; production revocation propagation pending. |
| G41 | Discovery fairness/security | Partial | Bounded pure data-only predeclared discovery templates, full typed trial-plan/causal roster checks; actual durable sandboxed execution pending. |
| G42 | Competition/optimization | Partial | Matched synthetic competition with complete trial history and exact feasibility-first optimization; end-to-end independent actual data/evidence qualification pending. |
| G43 | Outcome integrity | Partial | Synthetic segregated mature outcome journal with exact signed attribution and immutable evidence alias checks; actual reconciled outcome lineage pending. |
| G44 | Controlled retraining | Partial | Deterministic synthetic training-only challenger, independently pinned split, typed historical validation and governance rollback; actual signed retraining cycles and production signing pending. |
| G45 | Counterfactual | Partial | Descriptive synthetic counterfactual with no actual effect, fill/cost intervals and explicit unsupported causality; real qualified outcome replay pending. |
| G46 | Adversarial coverage | Partial | Adversarial regressions with independent receipts; full F01–80 pending. |
| G47 | Learning UI | Partial | Synthetic curriculum and evidence roster projection with exact exercise progress and stale/failed states; actual 80-subject UI and E2E checks pending. |
| G48 | Integrated release | Partial | Synthetic source-to-hypothetical-outcome pipeline plus unsigned exact-source 48-gate evidence matrix; authenticated full release and real markets pending. |

The original [master roadmap](MASTER_ROADMAP.md) defines the complete criteria; [implementation status](IMPLEMENTATION_STATUS.md) contains measured sprint evidence. Real-market data access and live readiness are separate gates; paper development is not evidence of live qualification.
