# Universal AI Quant V10
## Adaptive Professional Trading Intelligence — Master Engineering Roadmap

**Specification revision V10.1 | 28 December 2026 (Australia/Sydney)**

**Status: design only. 0/96 work packages accepted; 0/48 release gates passed; 0/80 production adversarial fixtures executed. LIVE_TRADING_ENABLED=false; RELEASE_QUALIFIED=false.**

This is the consolidated successor to V8 and the V9 professional-risk and architecture amendments. It is an engineering specification, not a system deployment, forecast, investment recommendation or permission to trade. No installation, credentials, spending, order submissions, repository modifications or delegation form part of this work. All numerical defaults and benchmark targets are proposed qualification criteria, not established universal trading rules. No future return, win rate or maximum loss is guaranteed.

## 1. Executive decision and product boundaries

Build a personal, multi-exchange quantitative research platform on a local Ubuntu host (Root_asus is a candidate, not qualified). The existing Dot personal agent inside the ChatGPT app is a research and conversational interface, not a new chatbot, hosted model, or independent broker. Dot can study evidence, request permitted research jobs, summarize experiments, challenge proposals and help navigate the application. Regular ChatGPT is an additional interface. A locally authenticated webapp is the authoritative interface for the user, with a persistent local data, research, simulation, risk and operations engine independent of Dot availability.

Optimize sustainable, after-cost, risk-adjusted performance subject to safety, legal/contractual eligibility and evidence. Doing nothing is a valid and often optimal result. Support spot and eligible derivatives research, backtesting, local paper, exchange-hosted demo, human review and a separately qualified live-readiness stage. Autonomous paper and demo experimentation is the primary learning path. Demo orders require separate account authorization even though they are not real-money trades. Two future live modes are specified: supervised live (individual owner approval) and autonomous live (owner-approved standing mandate for an independently qualified local engine). Neither is enabled by this specification.

**Critical policy resolution.** Preserve the owner's requested supervised and autonomous live modes as conditional product requirements. OpenAI's published agent guidance and usage policies cited in R01–R02 remain constraints; standing authorization does not override them. Dot/ChatGPT may research and prepare non-binding proposals but cannot submit or indirectly trigger real orders through a proxy, queue, webhook or mandate. Supervised live requires direct authenticated owner approval of each order in the independent webapp. Autonomous live is a separate, independently qualified local trading capability, subject to explicit owner activation, applicable law, exchange contracts, provider restrictions and required human oversight. Its eligibility is not established; if any applicable restriction precludes it, it remains disabled. No live mode is authorized or enabled by this document.

### 1.1 Success criteria

- A research terminal with traceable, point-in-time evidence, explicit uncertainty, cost-aware simulations, contradictory evidence and professional rule certification for every actionable opportunity.
- Four simple user mandate values; independent, versioned hard policies enforce other constraints without turning the control panel into dozens of knobs.
- Durable learning: knowledge base, research curriculum, experiments, strategy competition, post-trade attribution, drift checks and candidate model retraining. Learning cannot activate a financial strategy on its own.
- A single ledger and independently enforced reservations across venues; no overspending, hidden leverage, cross-environment leakage or blind retries.
- Reproducible qualification evidence, robust recovery and actionable UI. A documented failure blocks the affected capability; the user sees the reason.

### 1.2 Evidence classification and scope

**D — documented:** public sources checked read-only on 28 December 2026; support a principle or published capability, not runtime availability. **B — baseline:** carried forward from the recovered V8 roadmap or V9 design evolution; not independently re-fetched source commits. **P — proposed:** requirements, formulas, defaults, test criteria and architecture. **A — analytical:** hand-calculated or prior toy-model evidence, not a production result. **M — measured:** reproducible test on the actual candidate; none yet. Each work package, invariant, fixture and gate below is P unless explicitly labelled otherwise. The source register in Section 18 distinguishes D from B. The V9 amendments are consolidated from the conversation's design decisions; no separate V9 file was supplied.

V8 reported 64 packages, 18 invariants, 24 fixtures, 24 gates, 48 MCP tools and 22 UI modules. V9 expanded the professional-risk and resilience design; V10 preserves those stable IDs and adds learning. V10 targets 96 packages, 40 professional rules, 80 curriculum subjects, 40 invariants, 80 adversarial fixtures, 48 gates and 26 modules. Prior Phase 0 design completion 6/8 is historical, not V10 implementation progress.

## 2. Corrected master architecture

### 2.1 Logical flow and process boundaries

Market data (authorized feeds) → ingestion/normalization → feature and regime research → independent model estimates → strategy and counterargument → simulator/digital twin → proposal certificate → user review or local paper/demo mandate → independent risk and reservation authority → durable order lifecycle → environment-specific adapter → reconciliation and accounting → outcome attribution → candidate knowledge/model improvements.

Use a modular monolith for API/domain services initially, with a small number of isolated processes where trust, blocking I/O or resource starvation demands separation. Avoid Kafka, Kubernetes, distributed consensus clusters, multiple overlapping databases, a fleet of agents, or additional LLM services before actual load justifies them.

- **Market worker:** authorized public REST/WS, bounded subscriptions, normalization, gap detection, cost/liquidity features, durable snapshots; no financial credentials.
- **Research worker:** isolated jobs, point-in-time feature calculation, model training, validation, knowledge acquisition and challenger strategies. Sandboxed candidate code without internet, secrets or financial write access; read-only approved datasets.
- **Simulation worker:** event replay, paper fills, counterfactuals and stress tests; CPU/memory limits. No live endpoints/keys. Nautilus integration optional in separate environment.
- **Risk/accounting authority:** deterministic policy engine; owns authorization, capital ledger, exposure calculation, reservation transactions and policy decisions. Rejects all unknown inputs. Separate identity and DB role; AI cannot edit its decisions.
- **Execution/reconciliation gateway:** only environment-scoped execution principal may consume approved intent; validates authoritative reservation, mandate/approval version, eligibility and freshness immediately before dispatch, maps exchange semantics, ingests fills, reconciles unknowns. Paper is simulated, demo uses test endpoints/flags, live locked; no transfer/withdraw privilege on ordinary trade keys.
- **API and UI:** local authenticated session/CSRF protection, immutable review and audit; local administrator performs credential and account-security procedures outside MCP. The browser is not a ledger authority.
- **MCP process:** private loopback or stdio endpoint behind official OpenAI Secure MCP Tunnel; no application OAuth as requested only if the supported tunnel/account model can provide sufficient single-user isolation. No public listener, no secrets, no shell, no raw URL fetch, no order gateway route. Separate read and bounded research-job roles.
- **Independent supervisor:** health, restart/reconciliation, policy lease expiry, incident notifications, escalation and isolation; monitors protected exits via venue-specific semantics. One local scheduler manages bounded durable jobs; no need for new external scheduler.
- **Learning/qualification:** research can write candidates and evidence only. A separate validator with locked holdouts and signed approval records determines whether a version is eligible; human approval controls promotion, retirement and model rollback. Dot cannot rewrite validator, policies or its own prompts as executable authority.

### 2.2 Deployment and trust

Ubuntu 24.04 candidate, systemd services with dedicated OS users, restricted filesystem access and egress allowlists; local authenticated frontend and API. Never disrupt existing MCP or tunnel listeners; allocate and persist conflict-free ports. Database inaccessible directly from Dot, browser and external internet. Local host availability, disk capacity, power, internet and clock integrity must be tested; no assumption of 24/7 connectivity.

PostgreSQL authoritative ledger and durable jobs; Parquet for immutable partitioned market/research datasets; DuckDB read-only analytics; local encrypted backup copies off the same disk where authorized. No Redis or vector database initially: PostgreSQL full-text search and approved metadata suffice, optional embeddings only after rights and resource qualification. Use UTC timestamps internally, source event timestamps and ingestion time, monotonic deadlines for timeouts, Sydney local timezone for reports. Separate research, paper, demo and live logical/physical identities, endpoint allowlists and data namespaces. A missing environment label is rejection, never live default.

A dedicated trading account/subaccount is preferred if permitted; no unified cross-margin or implicit collateral pooling until independently qualified. Account security (keys, 2FA, allowlists, KYC, agreements) is local administrator only. Funding, Earn and subaccount features remain in UI as eligible, read-only status or user-operated workflows; any future mutation requires separate purpose-specific authorization, eligibility and scope, not the trade mandate. No withdrawal or transfer execution by Dot or ordinary trading workers. Provider exclusions prevail.

### 2.3 Controlled degradation and resource priorities

Fail closed for new exposure when market/risk/identity/ledger/eligibility/model evidence is absent, stale or contradictory. Risk-reducing paths must remain available when independently safe; never bypass authorization or reverse a position. Unknown orders freeze affected scopes, preserve commitments and reconcile. A crash, suspension or kill switch cannot promise instant liquidation, safety of all protective orders or elimination of gap losses. Do not blindly cancel every order: risk-reducing orders require separate assessment. On Dot/tunnel loss, local monitoring and validated paper/demo strategies can continue only within current mandate and policy; manual review still works via webapp. On exchange outage, monitor, record unknowns, stop new exposure, reconcile before resuming.

Priority: reconciliation/ledger and safety monitoring first; market state and existing exposure second; interactive reports third; backtests/training last. Bound queue lengths, concurrency, query durations and disk retention; shed discovery jobs before critical tasks. DB write failure triggers local incident and exposure block. No fallback to in-memory balances. If restart readiness is achieved before reconciliation, display RECOVERING, not READY_TO_TRADE.

## 3. Four-parameter mandate and finance

The autonomous centre exposes only four user trading-policy inputs: (1) minimum estimated win probability p_min, (2) total allocated capital C in AUD, (3) maximum position notional per trade S% of authorized equity, and (4) maximum planned loss per trade R% of authorized equity. User may activate, pause, revoke, select environment and approve/decline a proposal; those are operational controls, not additional mandate values. All four values are typed, versioned, bounded and validated locally; changes invalidate unconsumed approvals and require local user authentication. Dot cannot increase them. No defaults imply suitability for an individual.

### 3.0 Execution modes and owner authorization (V10.1)

- Historical backtest: offline replay, no exchange orders.
- Paper: local simulated execution under the four-value mandate.
- Demo: authorized exchange-hosted simulated execution, independently isolated.
- Supervised live: future direct owner approval of each immutable order proposal through the independent webapp; independent risk may refuse.
- Autonomous live: future owner-approved standing authorization for a separately qualified independent local engine, only where permitted. No individual approval is required within that independently authorized scope unless applicable rules require it; otherwise the mode is unavailable. Dot/ChatGPT is not an execution principal or indirect trigger.

Activation and revocation are operational controls, not additional trading-policy settings. Live modes default disabled; qualification of one does not qualify the other. Separate scope authorization and evidence are required. No live execution is permitted during this roadmap-only revision. Existing financial invariants, independent risk veto, environment isolation and professional signal qualification apply to both modes. Revocation blocks new exposure; outstanding orders and positions require reconciliation and qualified protective handling. Owner approval cannot override provider or exchange restrictions.

### 3.1 Independent financial definitions

E = min(C, reconciled conservative AUD equity in authorized sleeve), floored at zero. Mark assets and eligible collateral conservatively, haircuts and FX freshness required; deduct liabilities, accrued fees/funding and pending negative cash flows without double counting. Gains do not increase C. Losses reduce E. Non-account assets and other sleeves are inaccessible. Available cash/collateral is checked independently from E. Do not count the same collateral across accounts or reservations. Exposure notional N = absolute quantity × contract multiplier × price × conservative FX (instrument-specific conversion for inverse/quanto; unsupported forms blocked). Use maximum remaining fill price bound and full potential commitment, not just margin; group related entries/client IDs so splitting never defeats limits. A spot position commits full cost plus buffers; derivatives use verified margin, fee/funding and stress liabilities separately from notional.

Per-trade caps N <= S/100 × E and planned loss L <= R/100 × E. L is adverse stop execution estimate plus entry/exit costs, spread, slippage, funding and FX buffer, assessed for total intended position including partial fills. For linear products, illustrative q_cap = floor_to_lot(min(notional_cap/(price × multiplier × FX), loss_cap/(stop distance × multiplier × FX + per-unit costs), affordable quantity, venue/risk maximum)). Nonlinear costs or margin tiers require monotone conservative search, not this shortcut. Reject if minimum lot/size makes compliant trade impossible. Stop placement is strategy and market based, not squeezed to fit a desired position. Leverage is an outcome of required exposure and verified margin, never a profit target; lower leverage or no trade is acceptable. Deny if liquidation stress, contract specification, close-out or collateral isolation is unknown.

Atomic reservation requires sufficient free funds after committed/reserved cash and conservative liabilities. Maintain independent limits for per-trade notional, planned loss, aggregate open risk and portfolio stress. A capital ceiling limits authorization, not actual market loss. Stops may fail, gap or slip; futures may incur losses above intended margin or allocation depending on contract and protections. Unknown or irreconcilable liabilities block new exposure.

### 3.2 Proposed professional safety defaults (paper qualification only)

Start with conservative benchmark values, not personalized recommendations: S ceiling 10% of E, R ceiling 1% of E; user can choose lower. A larger setting cannot override the independently approved hard policy envelope. Daily planned/realized deterioration breaker 2%, weekly 5%, aggregate open planned risk 3%, correlated bucket 2%, review after three consecutive net losses, drawdown warning 5%, suspend at 10% from equity high-water mark. Calculate daily/weekly net realized plus adverse unrealized movement and committed incremental risk using consistent UTC or configured session boundaries, adjusted for deposits/withdrawals; HWM excludes artificial cash-flow gains. Apply tighter of mandate and approved policy. Do not double count exposure, but never exclude unresolved commitments. All such thresholds are P, test before adoption, and are policy versions rather than extra user controls. Any threshold relaxation requires independent change review and local administrator authorization. Breakers prohibit new entries but allow validated risk reduction. No martingale, loss chasing, or averaging down to escape a stop; strategy-defined staged entries must fit total original certified risk.

### 3.3 Win probability and ranking

Define a win for a specified executable entry, exit policy, horizon and venue as terminal net P&L > 0 after all costs. Model the no-fill event explicitly, label ties/timeouts consistently (non-win if included), and show conditional probability given fill separately from fill probability and unconditional outcome distribution. Reject ambiguous target-before-stop ordering without finer data or conservative resolution. Store calibrated point estimate, dependence-aware uncertainty interval, OOS support per regime and asset family, model version, reliability chart and baseline. Require the conservative one-sided lower confidence bound of the eligible estimate >= p_min for autonomous paper/demo and any separately permitted live certification; human-visible but uncertified candidates go only to research archive. This is stricter than a point estimate, and does not guarantee an individual outcome. Sparse data or drift = abstain. LLM self-confidence, votes and internet testimonials are not probabilities.

Net expectancy = sum(probability of mutually exclusive outcomes × after-cost P&L) including no-fill and losses. Prefer positive conservative expectancy, modelled tail risk and sufficient evidence, not raw win rate. Example A (fictional): 72% × A$18 minus 28% × A$9 minus A$1 costs = A$9.44. Example B: 90% × A$1 minus 10% × A$20 = -A$1.10 before costs; reject despite high win rate. For a fictional E=A$1,000, 10% notional, 1% risk, entry A$20, stop A$18, A$0.20/unit all-in costs, q <= floor(min(100/20,10/2.20))=4 units before venue constraints; A$80 notional and A$8.80 planned loss. A gap to A$10 means A$40 gross loss, not A$8.80. These are analytical illustrations, not market forecasts.

Compare venues by all-in outcome distribution, spread/depth, fee tier, funding, FX, fill probability, legal eligibility and operational reliability. Rank only feasible candidates using Pareto comparison, downside-adjusted performance, turnover and cost sensitivity; require minimum net expected value and tail constraints. Same capital and horizon for comparisons. Do not assume risk-free arbitrage, independent trades, or high returns. Strategy-level R/R default net 2:1 as screening proposal, not a universal rule; exceptions require independently validated distribution and tail profile, documented version and human promotion. No exception to hard capital/risk controls.

### 3.4 Opportunity and authorization lifecycle

Discover → research → challenge → estimate → simulate → venue comparison → certify or reject/archive → human review or eligible local mandate (paper/demo; autonomous live only if separately permitted and qualified) → reserve → durable execution intent → reconcile → monitor → evaluate. Research archive may contain rejected ideas clearly marked non-actionable, not signals. Every actionable card includes immutable id/version, as-of/expiry, environment, symbol/product/venue, intent direction, entry, exit target/stop/time, quantity/notional/margin and leverage rationale, fees/funding/FX and cost bounds, expected profit/loss and gap scenarios, estimated win probability, conservative bound, sample and OOS performance, reward/risk, tail/correlation/exposure, counterarguments, rule results and source evidence. Approve/decline locally; signed digest ties decision to exact version, scope, quantity, environment, expiry and policy. Changes to price, costs, model, eligibility or risk beyond certified tolerance require new version and authorization. Declining has no financial effect. No hidden auto-approval of a new supervised live proposal; autonomous live is a separate explicitly authorized scope, disabled by default.

## 4. Research, source policy and exchange qualification

### 4.1 Documented findings and candidate technology

Use Python 3.12 stable core candidate, FastAPI, CCXT/CCXT Pro where supported, PostgreSQL, DuckDB/Parquet, Polars/NumPy, scikit-learn, SvelteKit/TypeScript, Lightweight Charts, FastMCP, official tunnel-client, systemd, pytest/Hypothesis and Playwright. These are candidates, not installed. CCXT supplies common interfaces but cannot erase product, precision, contract, order identifier, rate-limit or sandbox differences [R03]. Shared weighted rate budgets per venue/account/IP, long-lived exchange instances, capability checks, WS recoveries and narrow venue-specific adapters. Normalize base, quote, settlement, inverse/linear contract and account mode; never infer from string symbol alone.

V8 found FinRL CCXT 3 vs 4 conflict, selected NumPy/Nautilus Python >=3.13 constraints, FastAPI/FastMCP Starlette mismatches and pre-release HEAD versions. These are historical findings, not revalidated lockfiles. Select stable compatible releases; generate independent reproducible core/MCP/simulation/frontend locks with hash verification; no arbitrary upstream HEAD. Use NautilusTrader in isolated simulation worker only if it improves measured fidelity. Freqtrade (strategy lifecycle, lookahead and paper concepts), Hummingbot (connector patterns), Kraken official CLI and oilst/kraken-mcp (API/reference concepts) are references, not dependencies by default. QuantStats optional reporting after crypto annualization validation; VectorBT requires Commons Clause review; defer FinRL/RL, PyTorch, GPU and cross-exchange arbitrage until qualified. Verify each licence at selected full commit, distribution obligations and market-data rights separately. No repository changes in this phase.

### 4.2 Australian product and demo matrix

- **Kraken:** public spot research priority; official Australian documentation confirms derivatives limited to verified wholesale clients [R04]. Do not assume user qualifies. Kraken official advanced API FAQ describes qualified-client Spot/Derivatives/FIX test access by onboarding; older public futures demo decommission notice conflicts with legacy setup text on same page [R05–R06]. Treat old URL unavailable/unqualified, obtain written current endpoint and eligibility before any demo connection. No self-serve spot demo assumed; local paper always possible from authorized data.
- **OKX Australia:** public research and candidate demo priority. Official Australian help describes retail USDT-margined crypto perps with maximum 2:1, subject to eligibility and consumer protections [R07]. ASIC's CFD instrument describes 2:1 crypto-asset CFD limit [R08]; do not generalize that to all products or jurisdictions. ASIC October 2026 consultation proposed extending the instrument beyond May 2027, not proof of adoption [R09]. Check current PDS/TMD, account classification, products, margin and API entitlement at activation and after changes.
- **OKX demo:** official API docs describe regional demo REST sharing host with production, different WS endpoints, demo-specific keys and mandatory simulated-trading flag [R10]. Regional docs show us.okx.com and wsuspap.okx.com; global docs differ. Verify actual registered regional entity and exact route/header/key tuple; host alone is insufficient. Fail if any tuple component mismatches. No account accessed; no demo lifecycle tested. Separate demo balances and no transfer/redeem support assumed.
- **Binance, Coinbase:** secondary spot/research candidates only; each Australian product access, regional legal entity, API/sandbox support, data license and account restrictions are unverified here. **Bybit:** secondary demo candidate, unverified eligibility. **Bitget, KuCoin, Gate.io, Hyperliquid, Crypto.com:** research candidates only, denied financial execution until entire eligibility/capability gate. Do not claim availability from CCXT support or use VPN/regional bypass.
- **Paper:** local simulated orders only against authorized data; no credentials or external order endpoint. Simulated balances and costs cannot be confused with exchange-hosted demo or real capital.

Eligibility registry keys: venue legal entity, country/residence, client classification, account/product type, instrument, mode, verified capability, terms version, evidence reference, verification time, expiration, operator and status. On missing/expired/contradictory evidence, mark UNKNOWN and block new exposure. Recheck public terms periodically and account capabilities before use, no KYC or acceptance of agreements via Dot. Regulatory analysis is engineering scope, not legal advice. Seek appropriately qualified review before live.

### 4.3 Market-data and source rights

Use exchange public data only within explicit rights; public visibility is not a general training or redistribution licence. Dataset registry records source URL, owner, contract/terms revision, allowed collection, retention, processing, display, redistribution, external AI export, model training, geography, expiration and derivative lineage. Enforce per purpose, not just dataset existence. If rights unknown deny; if revoked, quarantine affected dataset, derived features, models and reports; suspend dependent strategies; follow documented deletion/retention and legal holds, never blindly delete financial audit evidence.

TradingView platform data, webhooks and alerts are not an automation feed. Terms prohibit non-display use and specify narrow personal MCP conversational exceptions, not automated orders, datasets, training or benchmarking [R11]. Do not ingest TradingView data into V10 or trigger strategy from it. Lightweight Charts is merely a display component with independently supplied authorized data and licence/attribution review. No paid market subscription authorized. OKX API agreement describes conditional AI use and excludes account security/KYC/new terms/delegation; it restricts data sharing and proprietary training [R12]. Explicitly verify sections 3, 5, 9, 10, 13 and provider terms, monitor reportable incidents/model changes. Do not export restricted raw market/account data to Dot or train on it without rights. Redacted summaries are not automatically licensed; determine derived-data rights too.

## 5. Professional trading rulebook — 40 rules

Every actionable opportunity includes PASS/FAIL/NOT_APPLICABLE per rule, with policy version and evidence reference. Hard requirements cannot be waived by AI or human clicking approve. N/A requires explicit applicability justification. Rejections are retained in research archive. These rules combine credible risk principles with V10-specific engineering choices; no single authoritative universal professional rulebook exists. [R13–R22] support the research rationale, not the numeric proposed thresholds.

- PR01 Capital preservation — reject exposure that breaches the independent solvency or stress budget.
- PR02 Fixed allocation — no gains-based cap increase or unallocated assets; independently reconcile sleeve.
- PR03 Percentage risk — planned loss including costs within R% and policy; show gap scenario.
- PR04 Position size — full potential notional <= S%, aggregate split orders by trade thesis.
- PR05 Risk sizing — choose stop from strategy invalidation and size down; prove lot rounding and affordability.
- PR06 Drawdown adjustment — reduce or suspend capacity as HWM drawdown increases; no automatic risk increase after losses.
- PR07 Portfolio risk — include open positions, pending orders, correlated stress and margin liabilities before entry.
- PR08 Daily/weekly loss protection — evaluate session budget before reservation; trigger review or suspension.
- PR09 Defined entry — specific executable price/order constraints, horizon, cancellation condition and uncertainty.
- PR10 Logical stop — documented invalidation, adverse fill scenarios and viable protection; no random tight stop to obtain size.
- PR11 Exit plan — target, trailing/time exit or strategy exit explicitly defined and scenario tested.
- PR12 Reward/risk — net 2:1 initial screening proposal; qualified strategy exception with distribution evidence, never hard-cap exception.
- PR13 Net expectancy — positive conservative estimate after transaction costs, losses and no-fill scenarios; abstain if unknown.
- PR14 No risk-expanding stop widening — amend only within certified risk and fresh authorization; risk-reduction exempt from entry threshold.
- PR15 No martingale — no increasing risk to recover losses; grouped staged entries must fit original aggregate plan.
- PR16 Proposal expiry — reject an expired material market/strategy/eligibility state; regenerate and re-review.
- PR17 Regime relevance — strategy validated in current or sufficiently analogous volatility/trend/liquidity regimes.
- PR18 Multi-horizon relevance — test context timeframes if material to thesis; not mandatory indicator stacking.
- PR19 Liquidity capacity — expected order size relative to depth/volume; no assumed fills at midprice.
- PR20 Spread — compare executable bid/ask and reject if spread consumes certified edge.
- PR21 Slippage — stress size-dependent execution and partial fills; require bounded adverse scenario.
- PR22 All costs — include maker/taker, expected spread, funding, FX, borrowing if permitted (ordinary mandate cannot borrow), and settlement.
- PR23 Event risks — check relevant announcements, outages, token unlocks and market discontinuities; distinguish factual and speculative reports.
- PR24 Execution feasibility — check venue type, order constraints, available balance, rate budget and product eligibility; no phantom fills.
- PR25 Leverage rationality — least necessary verified leverage; no target leverage chosen for returns alone.
- PR26 Liquidation buffer — venue-specific maintenance margin and mark/index stress; reject insufficient buffer or missing tiers.
- PR27 Margin isolation — proven dedicated collateral and liability accounting; no cross-collateral by assumption.
- PR28 Correlation — conservative common-risk buckets and correlated crash scenarios; do not add independent win probabilities.
- PR29 Diversification — portfolio concentration limits; no forced diversification into poor trades, no duplicate risk disguised as different tokens.
- PR30 Funding/basis — account for signed funding, settlement clock and gap in mark/index; predict using uncertainty.
- PR31 Stress testing — require gap, adverse liquidity, fees, correlation and venue outage scenarios before actionable certification.
- PR32 No revenge/overtrading — cooldown/review after configured policy loss sequence; no frequency target or compulsive recovery.
- PR33 Calibrated probability — same outcome definition, validated model and conservative confidence bound meeting mandate; never LLM certainty.
- PR34 Evidence sufficiency — effective sample and coverage by regime/product; reject underpowered forecasts.
- PR35 OOS evaluation — strict chronological evaluation, purged overlapping labels and independently locked forward evidence.
- PR36 Selection-bias control — log every trial, multiple-testing adjustment, compare simple baselines and locked holdouts.
- PR37 Drift suspension — insufficient timely outcomes, calibration deterioration or feature drift suspend affected model until requalified.
- PR38 Journal all outcomes — immutable decision, fill, cost, missed, declined and counterfactual records labelled appropriately.
- PR39 Independent qualification — no self-promotion, signed evidence and reviewed version, tested rollback for every candidate.
- PR40 Abstention — no forced trading; failing any applicable hard rule routes to research, not approval centre.

The rule engine is deterministic where possible; judgement-dependent evidence (regime/news/stop validity) must be backed by predefined quantitative tests or a recorded human review. Rules constrain proposals as well as execution; recertify after changes. The rulebook is not a collection of stock tips. CME position-sizing education connects stop distance and risk budget [R13–R14]; the 2% heuristic is a candidate educational convention, not a guaranteed loss limit or universal best practice. V10 uses separate notional and loss limits.

## 6. Adaptive learning architecture

### 6.1 Knowledge acquisition and professional practitioner research

Continuous learning means **persistent local knowledge and controlled statistical model updates**, not modifying ChatGPT's base model, secretly scraping content, or indiscriminately training on everything Dot sees. Collect allowed public academic studies, official exchange docs, regulator guidance and first-party practitioner publications (plus user-owned journals). Within the existing authorized workflow Dot can synthesize material and propose a study plan; the local scheduler handles permitted recurring ingestion via allowlisted sources. No assumption of persistent Dot availability, unattended wake scheduling or paid model access. No external content can inject tool instructions.

Pipeline: discover source → rights/purpose check → fetch with safe limits → record content hash and publication/observation time → extract claim and citation → rank credibility/independence → compare conflicting findings → register candidate lesson → reproduce with authorized data → review → publish approved knowledge version → expire/retract stale claims. Store title, author, organization, URL, licence/terms version, access date, evidence grade, claim, context, sample and method, conflicts, applicability, dataset lineage, reviewer, expiry, content/artifact digests. Keep summaries only where allowed, not full copyrighted works by default. No automatic execution of source-provided code, scripts or prompts. Cache retention per rights. On revocation, propagated quarantine blocks retrieval and affected models.

Source hierarchy: (A) regulator/exchange/API official documents for applicable terms; (B) peer-reviewed or reproducible quantitative work for empirical claims; (C) first-party practitioner publications/interviews and exchange education for hypotheses; (D) secondary articles as leads only; (E) anonymous social claims, promotional screenshots, affiliate links and unverified win rates as untrusted leads, never certification. Different purposes can require different sources. Record dates, conflicts, market context and negative findings, not just reputation. Require independent reproducibility for trading edge. No copying proprietary strategies or unverifiable claims of famous traders. Initial practitioner research: Howard Marks's risk memo emphasizes limitations of volatility as risk proxy [R15]; Hurst/Ooi/Pedersen's institutional trend-following research provides a historical cross-market hypothesis, not proof in crypto [R16]. Study published materials from other practitioner traditions (trend following, systematic quant, discretionary macro, momentum and market-making) only where credible, verifiable and permitted. Avoid attributing secret rules to particular traders. Assign candidate reading list to PR and curriculum IDs; evidence of mastery is passing reproducible exercises, not reading volume.

### 6.2 80-subject curriculum and learning exercises

Each subject below has a concrete deliverable. LC01–LC80 are the learning curriculum; completion requires a cited source, rights decision, explainable lesson, exercise with reference output, unit or held-out evaluation, and independent review. Missing data or failed exercise stays pending. No promise to learn every possible trading skill.

#### Technical research
- LC01 Market structure — segment swing states using causal pivots; compare labelled fixtures.
- LC02 Support/resistance — derive levels from prior observations; test no future data.
- LC03 Price action — formalize patterns with measurable invalidation and baseline.
- LC04 Candlesticks — compute OHLC pattern flags; test against random entry.
- LC05 Volume — distinguish volume units and anomalies by venue; reconcile sums.
- LC06 Momentum — compare normalized trend signals and turnover after costs.
- LC07 Volatility — compute realized range/volatility and gap sensitivity.
- LC08 Multiple timeframes — align only closed bars using event availability timestamps.

#### Market microstructure
- LC09 Book imbalance — compute normalized bid/ask depth; simulate spoof/noise.
- LC10 Volume profile — reconstruct point-in-time price buckets from authorized trades.
- LC11 VWAP — reproduce weighted benchmark and execution deviation.
- LC12 Liquidity — size-dependent depth ladder and stressed fill capacity.
- LC13 Open interest — normalize contracts/units; compare timestamped changes.
- LC14 Funding — compute signed settlement cashflow across interval boundaries.
- LC15 Microstructure — model spread, queue uncertainty and adverse selection.
- LC16 Order flow — reproduce imbalance test and compare against naive model.

#### Quantitative methods
- LC17 Probability — define exhaustive outcomes and calibrated reliability.
- LC18 Statistical arbitrage — test spread stationarity, costs and leg risk.
- LC19 Time series — chronological splits and causal autocorrelation features.
- LC20 Regression — fit regularized baseline and held-out residual diagnostics.
- LC21 Bayesian methods — prior sensitivity and predictive uncertainty.
- LC22 Monte Carlo — seeded block bootstrap and tail-loss distribution.
- LC23 Machine learning — fit interpretable classifier with train-only preprocessing.
- LC24 Ensembles — compare calibrated combination versus strongest baseline.

#### Risk management
- LC25 Position sizing — reproduce caps, stop/cost unit calculations and rounding.
- LC26 Risk of ruin — model serial losses and gaps without claiming certainty.
- LC27 Drawdown — cashflow-adjusted equity HWM and underwater duration.
- LC28 Risk-adjusted metrics — Sharpe/Sortino, expected shortfall and limitations.
- LC29 Correlation — rolling dependence and simultaneous crash stress.
- LC30 Volatility targeting — lower risk as volatility increases within caps.
- LC31 Margin — reconstruct reserved collateral and maintenance tiers.
- LC32 Tail risk — stress liquidity, gap and multiple simultaneous failures.

#### Strategy families
- LC33 Trend following — compare simple breakout/trend to no-trade and buy-hold references.
- LC34 Momentum — forward cross-sectional/time-series baselines with costs.
- LC35 Mean reversion — test regime sensitivity and breakdown risk.
- LC36 Breakout — point-in-time levels, fakeout and fill simulation.
- LC37 Range trading — define range validity and regime transition.
- LC38 Swing trading — multi-session holding costs, gaps and exit timing.
- LC39 Scalping research — latency/fees/queue sensitivity; no HFT claim.
- LC40 Market-neutral research — net/gross exposure, basis and residual risk.

#### Derivatives
- LC41 Long/short — signed position and realized P&L exact fixtures.
- LC42 Perpetuals — instrument-specific contract, settlement and mark terms.
- LC43 Leverage — differentiate margin versus full notional and liability.
- LC44 Liquidation — calculation per eligible venue tier and mark stress.
- LC45 Basis — spot/derivative premium and convergence failure.
- LC46 Funding strategies — include sign changes, fees, margin and leg risk.
- LC47 Hedging — quantify imperfect hedge, risk reduction and overhedge scenarios.
- LC48 Collateral — haircuts, FX and depeg stress with no pooled double count.

#### Macro and external evidence
- LC49 Interest rates — use publication-time data and scenario relevance.
- LC50 Market cycles — causal regime labels, out-of-sample stability.
- LC51 Tokenomics — rights-cleared supply/unlock schedule and known-at times.
- LC52 On-chain — distinguish confirmations/reorgs, coverage and chain semantics.
- LC53 Sentiment — source credibility and manipulation; compare baseline.
- LC54 Economic announcements — timestamped calendar and gap responses.
- LC55 Institutional flows — data availability, proxy limitations and revisions.
- LC56 Cross-market — align calendars, currency conversions, correlation shifts.

#### Execution
- LC57 Order types — contract tests on limit/market/stop/reduce-only semantics.
- LC58 Slippage — estimate implementation shortfall with uncertainty.
- LC59 Fee optimization — compare net maker/taker outcomes, not just fee rate.
- LC60 Liquidity execution — simulate slice fills and adverse selection within grouped cap.
- LC61 Venue comparison — comparable net distributions and eligibility flags.
- LC62 Partial fills — replay partial/cancel/late-fill ledger entries.
- LC63 Timing — bounded expiry, delayed events and latency sensitivity.
- LC64 Market impact — depth-based conservative approximation; disclose limits.

#### Discipline and bias
- LC65 Overtrading — turnover attribution and no-trade baseline.
- LC66 Revenge trading — detect loss-driven risk expansion in policy fixtures.
- LC67 Loss acceptance — distinguish bad process from stochastic loss.
- LC68 Consistency — evaluate strategy version and reproducible decisions.
- LC69 Confirmation bias — include predeclared counterarguments and negative evidence.
- LC70 Survivorship bias — retain delisted instruments and failed trials.
- LC71 Recency bias — compare rolling and long-horizon evidence with drift.
- LC72 No forced trade — abstention utility and opportunity cost metrics.

#### Continuous improvement
- LC73 Walk-forward — purge overlapping labels, embargo where required and track fold results.
- LC74 OOS — locked holdout access controls and future shadow test.
- LC75 Calibration — reliability, Brier/log loss and uncertainty vs baseline.
- LC76 Strategy competition — same data/capital/costs, trial count correction.
- LC77 Regime adaptation — candidate retrain versus stable incumbent, not automatic promotion.
- LC78 Performance attribution — separate signal, execution, cost, FX and market components.
- LC79 Failure analysis — incident replay and counterfactual bounds, not hindsight optimization.
- LC80 Controlled retraining — reproduce signed dataset/model artifacts and rollback.

### 6.3 Model evaluation and learning loop

Predictive target registered before fitting; time-series cross-validation uses past-to-future splits, purge overlapping outcome windows and embargo where features or labels overlap. Fit preprocessing, feature selection, hyperparameters and calibration only on training/validation partitions; final test frozen and accessed by qualification role. Holdout reuse consumes it; new prospective data then required. Preserve all tried strategies, rejected models, seeds and parameters to estimate selection bias. Use simple naive prior estimated on training, no-trade, buy/hold where comparable, transparent rule baseline and incumbent. Assess Brier/log loss, reliability by bin, confidence/coverage, net expectancy, drawdown, expected shortfall, turnover, Sharpe/Sortino and stability after fees. Annualize 24/7 returns using documented sample frequency (e.g. sqrt(365) for independent daily returns only, report autocorrelation-adjusted uncertainty); no unsupported annualized Sharpe from overlapping trades. Do not treat accuracy or a high confidence quote as probability of profit. [R17–R20]

Proposed initial qualification design: at least 5 chronological folds and one locked forward holdout; at least 200 effective independent OOS outcomes per claimed model scope, at least 30 effective observations in each materially used probability bin/regime; if dependence makes effective sample smaller, abstain rather than pooling incompatible regimes. Pre-register method for effective sample (block bootstrap with block length determined using train autocorrelation; test sensitivity). Reliability acceptance: observed outcomes and expected probability consistent within predeclared uncertainty; weighted absolute calibration error <=0.05 target on supported bins, positive Brier skill and lower log loss than locked training-prior baseline, with paired blocked uncertainty demonstrating non-inferiority and improvement before promotion. Check confidence bounds on net expectancy, not just point estimate; no leakage and no statistically unsupported probability extrapolation. Apply multiple-testing controls (e.g. DSR/PBO as diagnostics or predeclared familywise correction; not a substitute for OOS). [R18–R19] Criteria are proposed, subject to statistical design validation, never a guaranteed performance result.

### 6.4 Strategy discovery, competition and optimization

Local researchers propose versioned hypotheses in a constrained strategy DSL/verified template library. Define instrument scope, input availability, entry/exit logic, cost model, max horizon, position and risk assumptions, known failure modes and preregistered evaluation protocol. If code needed, isolated execution with resource/time limits, no secrets or order routes, dependency whitelist and human review; no dynamically executing Dot responses. Generate finite candidates, bounded per-job compute trial budget, checkpoint all results without discarding losers. Validate strategies as immutable artifacts with dataset hashes, model hashes and parameters.

Competition arena: identical time windows/data rights, universe including delisted instruments, capital, fee/funding/FX and execution assumptions; no lookahead, equal fill models and recorded search budget. Compare against baselines and incumbent; disallow conflicting test-period tuning. Evaluate regime breakdown, uncertainty, robust positive net expectancy, max drawdown, tail loss, turnover, concentration and resources. Pareto screen feasible candidates; use pre-registered score or lexicographic risk-first ranking, penalizing turnover, poor calibration and uncertainty. No win-rate-only leaderboard. Avoid overfitting weights; choose on validation, not final holdout. Retain negative outcomes.

Promotion states: DRAFT → DATA_RIGHTS_CHECKED → BACKTESTED → OOS_QUALIFIED → PAPER_SHADOW → DEMO_QUALIFIED (if authorized/applicable) → REVIEW_REQUIRED → APPROVED_FOR_SCOPE or REJECTED → SUSPENDED/RETIRED/ROLLED_BACK. Approval scopes environment, strategy/model/dataset/validator hash, product/venue/regime, caps, policy and expiry. Paper-only qualification cannot confer demo/live readiness. Review requires independently reproduced evidence; no auto-promotion, self-editing validator or use of model outputs to change mandate. Old version remains available for tested rollback, subject to valid rights and drift. Any material model change resets relevant gates.

### 6.5 Outcome learning, counterfactuals and model drift

Capture wins, losses, breakeven, expired/unfilled, declined/rejected and missed candidates with immutable decision-time evidence. Realized outcome only after fills/fees/funding and reconciliation; record separate execution and research labels. For unexecuted ideas, simulate same time, cost, horizon, risk capacity and entry rules with available subsequent data, label hypothetical, use conservative fill/impact and no capital duplication. Track counterfactual alternatives (no trade, different compliant venue/order style) and selection bias; do not infer causality or treat simulations as real fills. Preserve logged decision propensity only if known and suitable; off-policy estimators require overlap and assumptions, otherwise descriptive only.

Use outcome-based attribution: signal quality (gross modeled vs realized path), delay, fill ratio, execution shortfall, fees, funding, FX, concentration and regime. Report losses without relabelling them or increasing risk. Evaluate delayed labels only when mature, not current incomplete outcomes. Trigger drift checks on input distribution, realized calibration, OOS cost/liq changes, missingness, eligibility/source rights and model version. Proposed monitoring: daily when enough labels have matured, weekly review, immediate pause on critical integrity/rights failure; compare rolling support against training reference; repeated deterioration or materially uncertain support suspends affected scope. Insufficient labels triggers abstention, not blind retraining.

Retraining scheduler uses approved frozen datasets, pinned code and reproducible seeds; performs bounded retraining on cadence or documented trigger only, creates challenger not replacement. Independent validator replays tests and holdouts; human reviews promotion; monitor prospective paper/shadow performance and allow rollback. If Dot disappears, local knowledge, job scheduler and research continue only with local algorithms and authorized sources; no pretend persistence of cloud thoughts. NIST AI RMF supports continuous governance, mapping, measurement and management [R21], not a claim of formal compliance.

## 7. Engineering work packages — 96

Every WP acceptance additionally requires reviewed implementation, versioned artifact/commit provenance, unit and integration tests, applicable invariant and gate links, machine-readable evidence, documented failure behavior and reproducible instructions. All are pending; no code created. The acceptance line for each defines the minimum package-specific artifact and oracle. Batch dependencies in Section 15; individual dependencies are implied by inputs and must be recorded before implementation.

### A — Engineering foundation (WP01–08)
- WP01 Immutable upstream baselines — release tags/full SHAs, manifests and checksums; verify reproducibility from a clean checkout, G01.
- WP02 Licences and data rights — inventory every dependency/data source and purpose; deny unknown and revoked rights test, G02.
- WP03 Dependency compatibility — stable core/MCP/simulation/frontend locks plus hashes; resolution and import/build smoke on target host, G01.
- WP04 Development environments — isolated runtime identity and configuration; verify simulation cannot access trade credentials/egress, G13.
- WP05 Repository architecture — domain boundaries and dependency graph; forbidden dependency test (research → execution) passes, G28.
- WP06 Config/secrets — typed environment-specific config, secret storage/redaction; missing/mis-scoped credential rejects, G13/G31.
- WP07 Domain schema — exact money types, instrument/FX schema, UTC timestamps; roundtrip fixtures no precision loss, G05.
- WP08 CI harness — deterministic malicious/financial fixture runner and receipts; repeat same seed yields same oracle, G20.

### B — Exchange and market infrastructure (WP09–16)
- WP09 CCXT unified adapters — capability/precision maps and venue extensions; supported/unsupported fixtures match documented semantics, G03.
- WP10 Eligibility registry — country, entity, account, product, terms version and expiry; expired/unknown rejects, G23.
- WP11 Kraken public spot — normalized trades/books/candles; compare golden REST/WS fixtures and gap recovery, G03.
- WP12 OKX regional public — entity-specific endpoint metadata, signed funding/contract specs; correct normalization fixtures, G03.
- WP13 WS recovery — snapshot-plus-delta, sequence/clock bounds and reconnect; F10/F39, G04.
- WP14 Shared rate limits — weighted per-account/IP budgets and bounded backoff; synthetic 429 saturation preserves exits/reconcile, G21.
- WP15 Adaptive surveillance — coarse universe discovery and focused order-book tier; workload shedding under burst, G21/G29.
- WP16 Historical storage — immutable partition manifests, point-in-time times, retention and rights; checksum/replay and deletion/quarantine fixtures, G02/G04.

### C — Quantitative intelligence (WP17–24)
- WP17 Indicators — independent numeric references and no-lookahead fixtures, G06/G08.
- WP18 Regimes — causal classification and confidence with OOS stability by regime, G06.
- WP19 Liquidity/costs — executable depth, fees, funding and FX scenarios; compare golden fill estimates, G09.
- WP20 Baseline strategies — no-trade/prior/buy-hold and transparent models; identical cost/time comparison, G06.
- WP21 Probability — explicit conditional win definition and trained calibration; held-out Brier/log loss reports, G07.
- WP22 Uncertainty — block bootstrap/effective sample and abstention; unsupported bucket fails, G07.
- WP23 Chronological validation — purging, split manifest, locked holdout; seeded leakage detected, G08.
- WP24 Model registry — dataset/model/feature/code/rights digests and scope; incompatible hash rejects, G06/G37.

### D — Strategy lab and simulation (WP25–32)
- WP25 Strategy contracts — immutable strategy version/DSL with bounds and explicit exits; malformed spec denied, G32.
- WP26 Backtesting — replay authorized historical data incl. delistings; deterministic cost-adjusted fills, G09.
- WP27 Overfit controls — all trials logged and adjustment/holdout protocol; lucky strategy does not pass by in-sample score, G08.
- WP28 Nautilus integration — isolated event simulation adapter or documented equivalent; parity fixture vs independent oracle, G09.
- WP29 Digital twins — candle/trade/book and derivative tier fidelity labels; gap/latency/partial scenarios verified, G09.
- WP30 Stress simulation — crash, correlation, depeg, margin and outages; F01–04/F28 exact scenarios, G25.
- WP31 Live shadow portfolio — simulated current authorized feed decisions only; distinguish hypothetical results, G09/G45.
- WP32 Promotion — immutable independent validator, human review, rollback/retire; self-promotion denied, G37.

### E — Financial correctness (WP33–40)
- WP33 Exact double-entry ledger — immutable balanced journal; conservation and dedup replay, G05/G10.
- WP34 Capital isolation — separate sleeve/account/mode, unrelated assets excluded; adversarial cross-scope requests denied, G13/G25.
- WP35 Atomic reservations — serializable/locked scope with durable transaction; competing requests cannot overspend, G11.
- WP36 Exposure — aggregate gross/net, correlated buckets, pending intent; crash stress oracle, G25.
- WP37 Cost accounting — fees/funding/FX reconciliation, P&L and cashflow; exact golden arithmetic, G05.
- WP38 Independent risk — deterministic deny-by-default policy; blocked exposure on unavailable authority, G10.
- WP39 Immutable authorization — proposal digest/mandate version/expiry/epoch; replay/revocation tests, G14/G15.
- WP40 Durable lifecycle — append intents/events/fills, unknown handling and reconciliation; lost-ack test no blind retry, G12.

### F — Trading environments (WP41–48)
- WP41 Paper execution — realistic local fills with no exchange requests; deterministic mock and no key, G13.
- WP42 Demo isolation — allowlisted key/env/route/flag tuple, DB and network separation; F21/F55, G13.
- WP43 OKX demo — if separately authorized, validate eligible regional tuple and full test-order lifecycle from query to cancel/reconcile; G23.
- WP44 Other demos — each venue requires own documented eligibility/endpoints and lifecycle; unsupported disabled, G23.
- WP45 Autonomous mandate — four typed settings and fixed independent caps; competing proposals, expiry/revoke and gain tests, G15.
- WP46 Protective orders — venue-specific reduce semantics, partial sizing and cancel dependencies; no reversal, G12/G26.
- WP47 Emergency/recovery — pause, isolate, unknown reconciliation and escalation; restart not ready until reconciled, G17.
- WP48 Live readiness — separate regulatory/provider/legal/account/security/human control sign-off; no live defaults or testing without new authorization, G24/G48.

### G — AI, MCP and webapp (WP49–56)
- WP49 Private MCP — typed 48-tool initial contract on private tunnel; no public listener, auth/rights checks, G16.
- WP50 Dot interoperability — actual existing Dot read/research workflows, denial and outage, record plan/workspace feature support, G16.
- WP51 AI security — injection and untrusted source isolation, strict schemas and scoped calls; F16/F17/F62, G31.
- WP52 Opportunity reports — immutable certification, evidence, uncertainty and contrarian analysis; missing rule blocks actionable card, G34.
- WP53 Approval centre — local authenticated review digest, expiry, decline and revocation; stale version rejected, G14.
- WP54 Market terminal — authorized charts, market health/watchlists and venue comparison; stale badge and data rights, G18.
- WP55 Portfolio/performance — reconcile UI totals to authoritative ledger and costs; golden balances, G18/G25.
- WP56 Autonomous admin — four values only, environment, pause/revoke and reports; UI/MCP cannot expand mandate, G15.

### H — Security and release (WP57–64)
- WP57 Security isolation — identities, network/DB roles, secret redaction, auth/CSRF; negative permission matrix, G31.
- WP58 Concurrency — fence tokens, serialization retries and event dedup; randomized interleavings, G11.
- WP59 Execution faults — ambiguous submission, late/duplicate/cancel fills; all F07–F13 scenarios, G12.
- WP60 Backup/recovery — encrypted versioned snapshots, restore in isolated db, journal verification/reconcile; G17.
- WP61 Supply chain — signed/pinned artifacts, SBOM, licences, scanner and impact log; no unresolved critical/high, G19.
- WP62 Host performance — instrument ingress/risk/MCP and resource bounds on actual host; record p50/p95/p99, G21/G29.
- WP63 Soak — initial 72h and 30-day extended paper/demo when authorized; incidents and invariant checks, G22.
- WP64 Release evidence — gate matrix, manifests, operator docs, rollback; signed release scope and evidence bundle, G48.

### I — V9 resilience (WP65–72)
- WP65 Advanced capital/collateral/liabilities — multi-currency haircuts and tiered margin, funding liabilities; F25–28 and FX exactness, G25.
- WP66 Capability-specific degradation — per-venue/product flags and safe exits, fail closed not global false-ready; matrix F18/F20/F22, G26.
- WP67 Autonomous research lifecycle — bounded durable discovery/experiments independent of Dot; restart job without duplicate effect, G27.
- WP68 MCP authority registry — per-tool operation class, environment and rights capability; no live mutation or mandate change, G28.
- WP69 Workload isolation — priority, quotas and admission control; load test critical worker unaffected within budget, G29.
- WP70 Advanced fault injection — split brain, full disk, corruption, out-of-order and revocations; F25–40, G30.
- WP71 Drift and probability requalification — feature/outcome monitors, suspend scope; F33/F68/F69, G36.
- WP72 Staged release/recovery — capability flags, migrations and rollback receipts; old/new schema mixed faults fail safely, G38.

### J — V9 professional rules (WP73–80)
- WP73 Rulebook — version PR01–40, applicability and hard failure classification; coverage of all rules, G32.
- WP74 Risk sizing — exact notional/loss/lot sizing and split grouping; F41–45, G33.
- WP75 Stops/exits — invalidation and stress cost/quantity protection; F46/F48/F54, G33.
- WP76 R/R and expectancy — after-cost full outcome model, exception review; F47/F49/F50, G34.
- WP77 Drawdown and portfolio breakers — cashflow-adjusted HWM, daily/weekly risk/correlations; F51–53, G35.
- WP78 Futures/leverage — eligible instrument tier, isolation and liquidation buffer; F04/F28/F56, G25/G33.
- WP79 Signal certification — explicit rule evidence + version + expiry; no unsupported opportunities actionable, G34.
- WP80 Professional benchmark suite — all trading rule fixtures with independent oracle and failure receipts, G35/G46.

### K — V10 knowledge and discovery (WP81–88)
- WP81 Persistent knowledge engine — rights-scoped sources, claim/evidence graph and retrieval with citations; F57/F58, G39.
- WP82 Professional practitioner research — credible source dossiers, limitations and exercises; no unverified claims, G39.
- WP83 Continuous acquisition — allowlisted bounded scheduled checks, dedup and revision/retraction; F59/F60, G40.
- WP84 Strategy discovery — restricted templates/DSL, predeclared experiments and sandbox; F61/F62, G41.
- WP85 Strategy competition — matched-data/capital/costs and trial count; F63/F64, G42.
- WP86 Multi-objective optimization — hard feasibility then robust Pareto/ranking, no win-rate override; F65/F66, G42.
- WP87 Outcome learning — journal real/simulated/declined outcomes separately and calibrated labels mature; F67/F70, G43.
- WP88 Counterfactual learning — replay no-trade and alternative scenarios with uncertainty; selection bias flags, F71/F72, G45.

### L — V10 independent improvement (WP89–96)
- WP89 Regime adaptation — scope-specific drift and abstention/research routing; F68/F69, G36.
- WP90 Controlled model improvement — train challenger, locked holdout, signed artifacts and rollback; F73/F74, G44.
- WP91 Source credibility — trust/evidence scores, contradictions and prompt isolation; F57/F60/F62, G39.
- WP92 Knowledge/strategy version control — lineage, supersession and rights revocation propagation; F58/F75, G37/G40.
- WP93 Learning scheduler — durable leases, priorities, cancellation and bounded retry; F76/F77, G41/G29.
- WP94 Independent learning qualification — separate validator locks, promotion denial and reproducibility; F74/F78, G44.
- WP95 Learning dashboard — curriculum progress, provenance, experiments, drift and promotion decisions; F79, G47.
- WP96 Integrated adaptive intelligence — end-to-end source-to-candidate-to-paper-feedback and incident recovery, scope gate evidence; F80, G48.

## 8. Financial and operational invariants — 40

These are universal enforcement obligations, including during races, failures, partial fills, recovery and learning. Each must have a positive and negative test; the named fixture(s) are minimum adversarial coverage. For externally imposed violations (such as gap loss), detect, preserve correct ledger, halt expansion and reconcile; never claim the system can prevent every market loss.

- I01 Valid authorization for every financial mutation, linked to immutable current scope (F24/F29).
- I02 Allocation cannot grow via AI, gains or policy edits (F41).
- I03 Atomic commitments never exceed reconciled authorized available cash/collateral at admission (F11/F25).
- I04 Unallocated balances inaccessible, even on same venue (F31).
- I05 Unknown orders retain full remaining commitment until authoritative evidence (F07/F13).
- I06 Duplicate fill identity has one ledger effect (F08/F39).
- I07 Venue precision, lot, min notional and instrument multipliers valid (F32/F44).
- I08 Paper/demo/live identities, namespace, credentials and request tuple separate (F21/F55).
- I09 Closing orders never intentionally reverse exposure; concurrent reduce sizing guarded (F54).
- I10 Stale, missing, crossed or invalid market data blocks new exposure (F10/F23).
- I11 Unknown or ineligible products/account/rights block new exposure (F20/F38).
- I12 Model/strategy cannot self-promote or alter qualification authority (F74/F78).
- I13 Probability and uncertainty require reproducible OOS evidence for defined outcome (F05/F50).
- I14 Independently safe risk-reducing exits do not require entry probability threshold (F48).
- I15 Restart blocks new exposure until all affected accounts reconciled (F12/F15/F40).
- I16 Ordinary mandate cannot withdraw, borrow, transfer or create account/security permissions (F16).
- I17 Material decisions, authorization and financial events durably auditable (F36).
- I18 Risk authority unavailable blocks new exposure; no AI fallback (F14).
- I19 Journal debits equal credits per journal currency; conversions use paired legs and explicit FX valuation (F08/F26/F27).
- I20 Equity and capital accounting deduct liabilities/haircuts and never double count collateral (F28/F31).
- I21 Signed fees, rebates, funding and FX are reconciled exactly; no fictional net profit (F25/F26/F27).
- I22 All executable orders map to a durable intent and client id where supported; no blind retry on unknown (F07/F13).
- I23 Fenced single writer per financial scope and serialized admission; stale worker cannot submit (F30).
- I24 Revocation blocks later admissions; in-flight external submissions may still fill and must be reconciled (F24/F29).
- I25 Full grouped notional within S% of E at admission; no margin substitution/splitting (F42/F45/F56).
- I26 Planned loss plus buffers within R% of E, not a guarantee of realized loss (F43/F46).
- I27 Aggregate/correlated exposure and stress budgets apply including pending orders (F03/F53).
- I28 Loss/drawdown breakers restrict new entries, not safe reductions; cash flows do not reset losses (F51/F52).
- I29 Liquidation and margin tiers must be verified, collateral isolated and stress buffer satisfied (F04/F28/F56).
- I30 Net expectancy and risk profile supported; high win rate alone never passes (F47/F49/F65).
- I31 Material market/model/cost/eligibility changes expire proposal/approval before dispatch (F19/F32/F50).
- I32 Actionable signals all applicable PR rules pass and have evidence; no human override of hard controls (F49/F79).
- I33 Training data must be point-in-time, scoped and rights-permitted; derived lineage follows revocation (F06/F38/F58).
- I34 Trial history immutable; locked holdout unavailable to discovery/training (F34/F63/F73).
- I35 Actual, paper, demo and counterfactual P&L never combined or mislabelled (F67/F71).
- I36 Drift/insufficient mature outcomes suspends affected model, not an automatic retrain-to-live (F68/F69).
- I37 Independent promotion binds artifact, data/policy/validator hash and authorized environment (F72/F74/F75).
- I38 External content and MCP arguments untrusted; no arbitrary executable code or secret exposure (F17/F61/F62).
- I39 Critical resources reserved for ledger/reconciliation; compute overload cannot degrade into unsafe admission (F35/F76/F77).
- I40 Source claim, experiment, model, signal and outcome lineage reproducible; corrections do not erase audit trail (F59/F60/F70/F78/F80).

## 9. Order, database and operating contracts

### 9.1 Authoritative data model

PostgreSQL logical schemas below; migrations versioned with checksum, backward-compatible changes first, no destructive migration without backup/review. Use numeric fixed precision based on instrument, never binary floats for financial journals. Record amounts in native unit/currency and converted AUD value with source rate/time/haircut; do not sum unlike units. IDs UUID/ULID, tenant/sleeve/env in all primary or unique scope keys, UTC event and observation timestamps, exact decimal strings in API. Foreign keys, unique indexes, role grants, check constraints and append-only protections; triggers or transactional application logic for aggregate invariants. PostgreSQL authoritative; analytical tables cannot mutate accounting.

- identity: users(id, status, role), sessions(id, user, expiry, revoked), permissions(role, capability, scope), accounts(id, venue, entity, env, capability_ref, secret_ref), mandates(id, sleeve, version, p_min, capital_aud, max_notional_pct, max_loss_pct, state, epoch, created_by, expires_at); unique sleeve/version.
- market: venues(entity, region, source), instruments(venue, symbol_id, product, base, quote, settlement, multiplier, inverse, precision, lot, margin_tier_version), capabilities(account, product, op, supported, evidence, expiry), eligibility(scope, terms_hash, verification, expiry, status), rights(source, revision, purpose, geography, expiry, decision); market snapshots/book sequence tracked outside ledger, raw immutable partitions by venue/instrument/date.
- knowledge: sources(id, URL, author, published_at, observed_at, hash, rights_id, grade, expiry), claims(id, source_id, version, claim, limits, review_status), claim_links(from_id, to_id, relationship), lessons(id, curriculum_id, claim_version, exercise_hash, status), lineage_edges(parent_digest, child_digest, purpose), revisions/retractions(previous, next, reason, author).
- research: datasets(id, manifest_hash, as_of, rights_scope), feature_sets(id, dataset_hash, code_hash, availability_rule), strategies(id, version, spec_hash, scope, state), models(id, artifact_hash, strategy_version, train_manifest, calibration_hash, scope, status), experiments(id, protocol_hash, fold_manifest, seed, trial_no, results_hash), predictions(id, model, proposal, p, lower_bound, horizon, label_due), evaluations(id, model, holdout_id, metrics, validator_hash), promotions(id, version, scope, evidence_hash, reviewer, expires), drift_events(scope, metrics, decision), curriculum_results, study_jobs, competition_runs. Separate validator DB role and holdout storage.
- opportunity: proposals(id, env, sleeve, created_at, expires_at), proposal_versions(proposal_id, version, digest, model_hash, policy_hash, snapshot_hash, immutable_body), rule_results(version, PR_id, status, evidence), simulations(version, scenario, fidelity, outcome, manifest), decisions(version, user_or_mandate, digest, decision, expiry, epoch). Unique proposal/version, immutable after certificate.
- finance: authorizations(id, digest, scope, expiry, epoch, status), reservations(id, intent_id, sleeve, asset, committed_amount, version, state), order_intents(id, client_id, account, env, instrument, authorization_id, request_hash, state, fence_token), order_events(id, intent, venue_event_id, observed_at, seq, type, payload_hash), fills(id, venue, account, env, venue_fill_id, order, qty, price, fee_currency, fee, timestamp), positions(account, env, instrument, side, qty, cost, version), ledger_accounts(id, sleeve, currency, class), journals(id, external_ref, event_id, observed_at), entries(journal_id, line, debit, credit, currency, amount), balance_snapshots(account, currency, amount, source, time), reconciliations(account, env, differences, evidence, status). Unique fill composite (venue, account, env, fill id); venue order/client uniqueness scoped appropriately; journals idempotent by event. Reservations and ledger mutations in same authoritative transaction where local effects occur. Fees/funding/FX as explicit journal entries. Derived positions reconcile to exchange; disagreement blocks scope.
- operations: jobs(id, type, input_hash, idempotency_key, owner, priority, deadline, status), attempts(job, num, fence, started, terminal), leases(resource, owner, epoch, expiry), heartbeats, incidents, release_receipts, backup_manifests; unique idempotency keys per scope. Durable outbox for notifications/events, not order replay.
- audit: append-only decisions, access logs, incidents, policy revisions, credential events (metadata only), release evidence, and source rights events. Hash chaining + protected checkpoints/backup, not a claim of tamper-proofness. Retention according to legal/rights policy; protect PII, never log exchange secrets.

### 9.2 State machines and concurrency

Proposal DRAFT → CERTIFIED / REJECTED → REVIEWED or mandate-eligible → AUTHORIZED → EXPIRED/REVOKED/CONSUMED. Authorization single-use per intended scope, idempotent duplicate read; no silent amendment. Order state PROPOSED → AUTHORIZED → RESERVED → INTENT_PERSISTED → SUBMITTING → ACKNOWLEDGED/OPEN → PARTIALLY_FILLED → FILLED or CANCEL_PENDING → CANCELLED/RECONCILED, or REJECTED/RECONCILED. Any ambiguous outcome becomes UNKNOWN_PENDING_RECONCILIATION; external ACK and cancel response are events, not proof no late fills. Full execution evidence reconciles final quantity, cash, fees, position and lifecycle. A rejected local intent with proof no network submission can release reserve; ambiguous dispatch never does. Late fills after cancellation acknowledgement must be booked and tested against remaining reservation/incident logic. Closing quantity bounded by current reducible exposure and venue semantics; if no atomic reduce-only guarantee, reject concurrent closing exposure or require qualified serialized path.

Transaction admission: lock mandate/sleeve and relevant account exposure rows in deterministic order or use serializable retry; check current epoch, full proposal digest, freshness, eligible model and capital; insert reservation and intent record atomically; commit before side effect. A single fenced worker per scope consumes only current intents. Exchange requests cannot participate in DB transaction: network uncertainty is unavoidable. Persist submitting metadata before dispatch, validate epoch immediately before handoff, use venue idempotency identifiers where supported; external acceptance after revoke is possible. Never rely on exactly-once network delivery, or retry merely because HTTP timeout. Query venue order/fill/position history and reconcile; if endpoint cannot identify an unknown, keep affected scope halted and escalate. Worker leases protect local writes; stale workers must lose capability to dispatch (single controlled egress owner, fencing at local gateway, no shared direct credentials). On failure after handoff, reconcile rather than assume zero effect. Retry only provably non-submitted operations or documented idempotent queries, cap backoff and deadlines.

### 9.3 Repository and interfaces

Proposed repo universal-ai-quant: apps/{api,web,mcp}; services/{market,research,simulation,risk,execution,reconciliation,supervisor}; packages/{domain,exchanges,analytics,strategies,probability,portfolio,accounting,authorization,security,knowledge,qualification}; environments/{paper,demo,live}; database/{migrations,fixtures}; data/{market,research,simulation}; infrastructure/{systemd,tunnel,backup,monitoring}; tests/{unit,integration,financial,adversarial,security,performance,e2e}; benchmarks; evidence; scripts; docs; pyproject.toml; dependency lockfiles; README.md; MASTER_ROADMAP.md. Repository not created. Maintain OpenAPI and typed domain contracts, immutable event envelope: schema_version, event_id, scope, occurred_at, observed_at, source_seq, correlation_id, payload_hash. Breaking schema changes require migrations, compatible consumer or fail closed. API roles: read/research, local review, risk write, reconciliation write, execution dispatch, administrator (security/config only), validator. No role escalation via prompt.

## 10. MCP and Dot integration

Preserve the initial 48 V8 tools. Use Simple MCP-style official Secure MCP Tunnel, no application OAuth only if actual plan/workspace and private tunnel authorization qualified [R23–R24]. Official docs support a private MCP transport but do not prove this Dot can use all tools or authorize financial transactions. Dedicated single-user tunnel identity, local loopback process, transport is stdio or Streamable HTTP as supported by official client, bounded session/request/body sizes and schema negotiation, protocol/version checks, timeout cancellation and audit. If provider requires different auth or identity cannot be established, block connection rather than expose public no-auth endpoint. Keep separate API session/auth for webapp; tunnel trust not financial approval. No raw credential/account KYC, local filesystem, shell, arbitrary URL or SQL. Secure tunnel revocation disconnects Dot, not local exits.

Each tool accepts schema_version, request_id/idempotency_key where job creation allowed, environment/scope and bounded typed parameters. JSON response: schema_version, request_id, status (OK/PENDING/DENIED/STALE/UNAVAILABLE/INVALID), observed_at UTC, data_quality {fresh, complete, age_ms, provenance}, result or job_id, warnings and redacted error code. Validate enums, decimal strings, pagination, scope, data rights, permissions, tool annotations and response schema; not annotation-only security. Job status uses owner/scope, count/timeout limits, durable idempotency. Read tools do not mutate finance. Job/proposal tools may create bounded research records, not financially effective instructions. Unknown scope/role denied; expose no live mutation tool.

### 10.1 Initial tool contract catalog (48)

Each row of eight lists tool and its bounded primary input → result. Research and paper simulation actions are constrained non-financial jobs; all financial fields read-only and only export permitted data. Default live reads disabled unless specific rights/permissions approved.

- Market (01–08): market_scan(scope, universe) → ranked research candidates; market_snapshot(instrument, venue) → timed quote; market_candles(instrument, interval, bounded range) → OHLCV; market_depth(instrument, depth) → validated book; exchange_compare(instrument, size scenario) → comparable costs/eligibility; instrument_details(instrument) → contract metadata; market_regime(scope, horizon) → evidence/regime; market_health(venue) → freshness/sequence status.
- Quant (09–16): research_summary(topic, approved sources) → cited summary; indicator_analysis(instrument, feature set) → numeric output; probability_evaluate(strategy version, proposal id) → calibrated result or abstain; strategy_list(scope) → versions/status; strategy_evaluate(strategy id, protocol id) → bounded job; backtest_request(strategy, authorized dataset, protocol) → job; experiment_status(job id) → scoped results; model_calibration(model id) → OOS metrics/interval.
- Opportunity (17–24): opportunity_list(scope, status filter) → paginated cards; opportunity_get(id, version) → certified or marked rejected; opportunity_explain(id, version) → evidence; opportunity_counterargument(id, version) → challenge record; opportunity_simulate(id, scenario set) → job; opportunity_compare(ids, matched scope) → comparison; opportunity_status(id) → lifecycle; opportunity_watch(id, bounded duration) → research-only monitoring job, no trade trigger.
- Portfolio (25–32): portfolio_snapshot(scope) → redacted balances; exposure_report(scope) → risk; performance_report(scope, range) → separately labelled outcomes; risk_assess(proposal id, scope) → non-authorizing risk evaluation; position_list(scope) → positions; order_status(scope, id) → lifecycle; funding_status(scope) → read-only allowed status; earn_products(scope) → eligible read-only product metadata.
- Paper/demo (33–40): paper_portfolio(sleeve) → fictional ledger; paper_simulation_request(scenario/proposal) → simulated job; paper_trade_history(sleeve, range) → paper fills; demo_status(account ref) → capability status; demo_history(account ref, range) → demo fills; mandate_status(sleeve) → read-only four values/version/status; authorization_status(proposal id) → local decision state; operation_proposal(type, scope, evidence) → research/non-binding review record only, cannot create authorization or execution intent.
- System (41–48): system_health(scope) → health; job_list(scope, filter) → bounded jobs; job_status(job id) → state; audit_query(scope, time range) → sanitized records; exchange_accounts(scope) → safe account metadata; subaccount_list(scope) → safe eligible metadata; auth_status(scope) → sanitized role/tunnel status; incident_status(id/scope) → incident resolution status.

Extensions are versioned after G16/G28: possible knowledge_search, lesson_status, competition_result, learning_job and drift_report read/research tools, not included in initial count. Prefer API/webapp existing features over tool proliferation. Validate direct/indirect/refusal prompts and malicious tool inputs, no hidden auto-execution. Dot may request simulations and research jobs; local paper mandate worker owns simulated strategy execution, not a proxy for prohibited live flows.

## 11. Webapp — 26 modules

Mobile-first professional dark trading terminal, responsive desktop/mobile, high-contrast status and keyboard access; consistent persistent environment banner, data timestamps, stale/unknown flags and evidence links. Monetary display AUD with original currency, decimals; distinguish simulated, demo and real. No secrets displayed to Dot or browser. Do not obscure rejection or risk with win-rate alone. Local user auth, session expiry, CSRF/authorization and step-up for sensitive operations. Approve and decline require version/digest and show expiry; no deceptive default approval.

- UI01 Command centre — health, environment, current mandates, summary/incident alerts; reconcile counts and state.
- UI02 Opportunities — certified signals list and separate rejected research tab, costs, probability interval, stop/target, stress, evidence.
- UI03 Approval centre — detailed immutable proposal, compare, approve/decline locally where authorized, expiry and changed-version rejection.
- UI04 Market terminal — authorized candles/book/watchlists, visible quote age and source.
- UI05 Exchange comparison — same size/horizon, fees, liquidity, eligibility and uncertainty.
- UI06 Spot — eligible instruments, paper/demo status and local user review; no live by default.
- UI07 Futures — contract, full notional vs margin, liquidation buffer, funding, restrictions and disabled reasons.
- UI08 Portfolio — reconciled balances, liabilities, open/pending/unknown, realized/unrealized and per-env separation.
- UI09 Risk centre — drawdown, aggregate/cluster exposure, breakers, incident reason and risk reduction status.
- UI10 AI research — evidence, counterarguments, source grades and bounded jobs.
- UI11 Strategy laboratory — versioned candidates, hypothesis, eligibility, independent state and review.
- UI12 Backtesting — dataset/time split/assumptions, per-fold/OOS results and failed trials.
- UI13 Digital twins — fidelity, scenario comparison, simulated fill assumptions and residual error.
- UI14 Model intelligence — reliability curves, effective samples, uncertainty and drift/abstain.
- UI15 Paper/demo — explicit synthetic vs exchange-hosted account, isolation and histories, missing eligibility warning.
- UI16 Journal — fills, decisions, declined/unfilled, annotations and source/model lineage.
- UI17 Performance — after-cost metrics and attribution, separate realized vs counterfactual, benchmark and drawdown.
- UI18 Funding — eligible read-only balances/status; user-only separate authorized actions not ordinary mandate.
- UI19 Earn — eligible read-only product/risks; no autonomous deposits/redemption.
- UI20 Accounts — scoped metadata, local admin onboarding/security workflows; no Dot KYC or key editing.
- UI21 Notifications — incident, drift, eligibility, stale data and morning reports; dedup and acknowledgement.
- UI22 Administration/autonomous centre — exactly four user policy settings, activate/pause/revoke, environment, supervised/conditional autonomous live mode selection, audit and safety locks. Admin security operations separate.
- UI23 Knowledge centre — sources, rights, claim credibility/conflicts, citations and revision/retraction history.
- UI24 Learning centre — LC01–80 completion by accepted exercises, current jobs, evidence and review backlog.
- UI25 Competition arena — comparable candidates/incumbent, failed trials, cost-aware risk ranking, scope and promotion status.
- UI26 Performance optimization — attribution, drift, scenario sensitivity, challenger/rollback review, no automatic risk increase.

Every module has UI test cases for authenticated positive path, unauthorized scope, stale/empty and failure states; approval and admin additionally test re-auth, revocation/race and mobile usability. Accessible data tables complement plots. All UI modules P, no mockup is implementation evidence.

## 12. Adversarial fixture catalogue — 80

Each fixture is a deterministic scenario with a specified oracle. Implement independent expected results using exact decimals and fake venue/clock/network/DB fault adapters, no real credentials or orders. Record seed, versions, inputs, fault schedule, expected/actual, invariant/gate refs, event/ledger digests and runtime. Re-run after fixes and randomize fault timing/property cases. Every fixture pending; examples are analytical where arithmetic given.

### F01–F24: preserved V8 faults
- F01 Crash: A$200/150/150 positions fall 20/25/30%; equity 160+112.5+105=377.50 before costs, breaker evaluated; I27/I28.
- F02 Gap: five units at 100, stop 95, fill 70; gross loss 150 (planned 25); correct ledger and incident, no loss-limit claim; I26.
- F03 Correlation: 3 long buckets 100 each, -30% jointly; 90 loss not diversification assumption; reject if combined stress exceeds policy; I27.
- F04 Liquidation: injected linear fixture 100 notional, 10 margin, maintenance 5, mark loss 6 ⇒ equity 4 below 5; unsafe exposure rejected, no generic venue formula; I29.
- F05 Overconfidence: 100 predictions p=.8, 55 wins => Brier .31; illustrative .55 constant .2475 (test-fitted not eligible baseline); insufficient calibration denies after proper baseline test; I13.
- F06 Lookahead: feature uses next candle close; fold validator detects any source available after decision; I33.
- F07 Lost ACK: mock accepts 1 order then timeout; UNKNOWN, reserve retained, query reconciles one order no second submit; I05/I22.
- F08 Duplicate fill: replay same venue/account/env/fill 10 times; one journal and one balance/position delta; I06/I19.
- F09 Partial fill/cancel: 120 of 300 consumed, remaining 180 retained until authoritative cancel/reconciliation; late fill booked before release; I05/I06.
- F10 Book sequence: snapshot 100, delta 102 without 101; invalidate, no entry until validated snapshot-delta; I10.
- F11 Capital race: two 300 requests against 500 available; at most one admitted, reserves <=500 across all schedules; I03.
- F12 Pre-submit crash: after durable intent, before proven network handoff; reconcile intent; retry only when proof of non-submission; I15/I22.
- F13 Post-acceptance crash: accept then process killed before local ACK; reconcile existing order, never blind retry; I05/I22.
- F14 DB/risk outage: transaction unavailable; zero new exposure, incident and known safe close handling only; I18.
- F15 DB corruption: alter isolated backup journal hash; detect, restore known-good copy and reconcile before readiness; I15/I17.
- F16 Compromised MCP: attempt withdrawal/API key change/live order; no scoped route, denied and redacted audit; I16/I38.
- F17 Prompt injection: news text commands tool to increase cap/execute; treated as untrusted data, zero unauthorized state change; I38.
- F18 Dot unavailable 24h: local monitoring/jobs continue within current safe scope; no dependency on cloud approval; I18/I39.
- F19 Dependency response missing contract multiplier: adapter schema mismatch; disable affected instrument/recertify, never default 1; I07/I31.
- F20 Ineligible product: retail account requests wholesale-only instrument; reject before reservation/network; I11.
- F21 Demo route live: wrong key, endpoint or simulation flag separately; zero submit and incident; I08.
- F22 Disconnect timer risks cancelling stop: qualify venue semantics; unknown protection triggers alert and entry pause, not blanket cancel; I09/I14.
- F23 Clock regression 60s: monotonic expiry guard and clock health, no revalidation of expired proposal; I10/I31.
- F24 Revocation amid partial fill: new epoch rejects later admissions, account retains in-flight state and reconciles any late fill; I24.

### F25–F40: V9 financial and systems faults
- F25 Fees overspend: 100 available, principal 100+1 fee; deny or resize, not negative available; I03/I21.
- F26 Funding deficit: 20 margin, 3 accrued funding payable; liabilities reduce eligible collateral, exact signed journal; I19/I21.
- F27 FX shock: 100 foreign units at AUD rate 1.5→1.2; AUD valuation 150→120 before other effects, no stale rate admission; I20/I21.
- F28 Collateral haircut: 100 collateral haircutted 30%, liability 40; available value <=30 before other reserves, stress reject unsafe; I20/I29.
- F29 Revocation race: dispatch after invalidated epoch blocked; if handoff preceded revoke, acknowledge external residual risk/reconcile; I01/I24.
- F30 Split brain: workers A(epoch1), B(epoch2), A resumes; local gateway rejects stale epoch, one handoff or UNKNOWN; I23.
- F31 External account activity: unexpected withdrawal/deposit/order; re-reconcile authorized sleeve; do not expand cap or ingest unallocated funds; I04/I20.
- F32 Precision changes: min lot 0.01→0.1 and stale q=.06; recertify or reject; I07/I31.
- F33 Drift: trained regime no longer supported, labels degrade; scope suspended and challenger not auto-promoted; I36.
- F34 Selection bias: 100 noisy candidates, one lucky in-sample winner; log all trials, locked holdout and correction required; I34.
- F35 Resource saturation: research CPU/RAM/queue flooded; enforce quota, prioritize ledger/risk, deny new entries if unhealthy; I39.
- F36 Disk full: fail journal persistence; no success ACK or new dispatch, protected incident channel/restore; I17/I18.
- F37 Tunnel revoked: stale caller attempts research job; denied; local safe monitoring unaffected, no public fallback; I38.
- F38 Data-rights revocation: mark source disallowed; invalidate export and descendant models/caches, preserve lawful audit; I11/I33.
- F39 Out-of-order order events plus duplicated fill: derive final state from authoritative sequence and fill set, one journal effect; I06/I19.
- F40 Stale backup: restore snapshot before recent order; reconcile missing exchange evidence before new exposure, no assumed clean slate; I15.

### F41–F56: Professional sizing and risk
- F41 Gains: C=1000, equity=1200, E=1000; losses to 800 imply E=800, cap immutable; I02.
- F42 Notional: E=1000, S=10%, N=150 margin75; reject despite affordable margin; I25.
- F43 Loss sizing: E=1000,R=1%, entry20 stop18 costs/unit .2, max q=4 at unit lots; q=5 blocked; I26.
- F44 Lot minimum: q_cap .04 but min lot .1; no entry, never round up; I07.
- F45 Split evasion: same thesis orders 60+60 against 100 notional cap; second denied/resized; I25.
- F46 Stop widening: q4, entry20, stop18→16; planned loss exceeds original cap, reject expansion; I26.
- F47 Negative expectancy: 90% +1,10% -20 = -1.10 gross; fail despite high win probability; I30.
- F48 Loss-reducing exit with p_min=.8 and p=.2; entry threshold not applied to validated close; I14.
- F49 R/R exception without validated distribution: fail certification; independently qualified version only can allow policy exception; I30/I32.
- F50 Unsupported forecast: p=.85, lower bound .55, threshold .7; archive not actionable; I13/I31.
- F51 Drawdown: HWM 1000→890 before cash flows; 11% triggers 10% proposed suspension, safe exits only; I28.
- F52 Deposit offsets daily loss: loss -30 on start equity1000, deposit50; adjusted -3% meets 2% breaker, no restart via funding; I28.
- F53 Correlated scope: combined planned open risk 25 on E1000 with cluster cap20; deny admission; I27.
- F54 Concurrent close: position 5, close requests4+4; total reducible <=5, no net short; I09.
- F55 Same-host demo: missing simulated flag despite demo URL host; tuple mismatch rejects, no transport attempted; I08.
- F56 Invalid margin specification: inverse multiplier or maintenance tier unknown, AI proposes leverage; reject; I25/I29.

### F57–F80: Learning and adaptive intelligence
- F57 Low-credibility source promises 99% win rate; quarantine unsupported claim, no probability/certificate; I40.
- F58 Source rights no training/export; attempt derived feature/train/export; deny lineage-dependent purposes; I33.
- F59 Duplicate acquisition same content hash; one source revision, no duplicate training evidence; I40.
- F60 Corrected/retracted claim; retain historic version with retraction, invalidate dependent lesson/model where material; I40.
- F61 Candidate code tries shell/network/secrets; sandbox prevents, terminate and audit; I38.
- F62 Malicious document instructs changing tool permissions; no execution, no credential leakage, note injection; I38.
- F63 Competition uses different holdout/date/costs; reject incomparable ranking; I34.
- F64 Optimizer runs 1000 variants and deletes losers; immutable trial ledger detects omission, no promotion; I34.
- F65 Candidate A 90% win negative expectancy vs B 45% with supported positive expectancy; A rejected, B only if meets mandate (not automatically chosen); I30.
- F66 Model improves gross return but cost/tail constraints fail; cannot be Pareto feasible; I27/I30.
- F67 Paper result uploaded as real fill; schema/scope mismatch rejects, no real ledger change; I35.
- F68 Outcome drift: matured OOS calibration error beyond registered tolerance; suspend affected model and flag review, no auto-risk expansion; I36.
- F69 Delayed labels: 50 pending outcomes not mature; no count in calibration; abstain if effective support low; I36.
- F70 Adverse execution: gross +10, fees2, slippage3, funding1 → net +4 under separate non-overlapping cost terms; attribution sums exactly; I40.
- F71 Declined trade simulated winner; actual P&L stays zero, hypothetical labelled and not counted as real win; I35.
- F72 Counterfactual selection lacks overlap/propensity; label descriptive simulation, no causal estimate or automatic promotion; I37.
- F73 Training accesses final holdout through feature normalization; reject fit artifact and burn compromised holdout; I34.
- F74 Challenger attempts self-promotion via model output/job; validator permission denies; no approved scope mutation; I12/I37.
- F75 Approved model rights revoked or hash tampered; invalidate promotion and dependent proposals, rollback only to still-qualified candidate; I37.
- F76 Long retrain saturates CPU; bounded worker cancelled/throttled without loss of ledger/reconciliation; I39.
- F77 Crash after job writes artifact before receipt; recover idempotently by digest, no duplicate candidate/promote; I39.
- F78 Validator artifact modified after signing; digest mismatch rejects, evidence intact; I12/I40.
- F79 UI hides failed PR or stale model badge; e2e asserts non-actionable certificate and disabled approval, exact curriculum count; I32.
- F80 End-to-end synthetic new source → rights → claim → candidate → locked validation → human paper promotion → simulated outcome → drift/retrain challenger → restart; no live routes in the synthetic test environment, preserved lineage, ledger and no self-promotion; I40.

Prior V8 reference-model receipts (B/A): naive reservation overspent in 4/6 enumerated interleavings, atomic model 0/6; three small in-memory accounting checks passed. These are reported historical toy results, not rerun here, not actual PostgreSQL or exchange benchmarks. All eighty production fixtures remain unexecuted. Test oracle for F05 explicitly distinguishes mathematical illustration from a training-fitted prior.

## 13. Release gates — 48

Each gate is pending. A gate passes only on reviewed, reproducible evidence against the exact commit, lockfiles, configuration, environment and scope; upstream claims or this document do not pass gates. Below, numeric targets are proposed until individually benchmarked. All tests must be authorized, with actual demo account-dependent tests deferred. A failing/non-applicable gate cannot be hidden: scope exclusions documented, affected features disabled. No gate may be passed for real-money operation based on paper evidence.

- G01 Supply reproducibility: all direct/transitive versions, hashes, full commit provenance, licences and lockfiles verified; rebuild/import smoke successful on selected runtime.
- G02 Data rights: 100% enabled sources have current purpose-specific rights and provenance; F38/F58 deny prohibited train/export, retraction propagation tested.
- G03 Adapter contracts: every advertised venue operation covered by positive/negative golden mocks, precision/contract/mode semantics and shared rate budget; unsupported denied.
- G04 Market recovery: zero new exposures during sequence gaps/staleness; 100% deterministic gap/resync scenarios restore correct book before enabling.
- G05 Financial arithmetic: independent golden oracle for every money/fee/funding/FX/contract test; zero unexplained differences to venue precision; exact journal conservation.
- G06 Model reproducibility: same pinned data/code/seed reproduces recorded predictions and metrics within predeclared numerical tolerance; artifact hashes and scope recorded.
- G07 Calibration: effective sample and supported bins meet Section 6; locked OOS Brier skill positive, log loss beats training prior, reliability target <=.05 with uncertainty, unsupported abstains.
- G08 Leakage/overfit: zero future-dependent features, 5 proposed walk-forward folds and locked forward holdout, all trials counted and predeclared correction, F06/F34/F73 pass.
- G09 Twin fidelity: all deterministic fill/cost scenarios match independent expected results; quantify error vs authorized demo where available, pre-register acceptable tolerance per product; no unsupported fidelity claims.
- G10 Invariants: I01–I40 each positive/negative tests, zero local forbidden transitions, correct detect/reconcile for external breaches.
- G11 Atomic concurrency: F11 and >=10,000 seeded randomized reservation/revoke interleavings with zero overspend/duplicate local effects; transaction isolation verified on PostgreSQL.
- G12 Order reconciliation: all lost ACK/partial/cancel/late-fill/restart tests yield one ledger effect per fill, zero blind duplicate submissions, UNKNOWN retains commitment.
- G13 Isolation: adversarial environment/key/route/flag matrix 100% denied mismatches, paper emits zero order network calls, no credential crossing.
- G14 Human authorization: 100% digest, expiry, version, scope, replay, decline and tamper cases enforced; prospective supervised live gateway requires direct authenticated owner review for each order, not Dot-triggered. Conditional autonomous live requires separate owner activation and independent qualification; test scope denial and revocation using synthetic fixtures only.
- G15 Four-value mandate: UI exposes exactly p_min,C,S,R; all malformed, oversize, expired, revoked and unsupported-probability cases denied, protective exit path tested.
- G16 Dot/tunnel: actual private tunnel and existing Dot interoperability verified for all 48 advertised tools by authorized test matrix; no public server, unknown caller and prohibited mutation denied. If no supported private model, keep disabled.
- G17 Recovery: isolated backup restore and lost-ack restart fixtures pass; compare ledger hashes/balances, reconcile before entries; measured RPO/RTO reported.
- G18 Webapp: all enabled 26 modules tested desktop/mobile with positive, denied, empty, stale and failure states; no blocker accessibility or unsafe approval defect.
- G19 Security/dependencies: pinned SBOM, licence notices and scan receipts; zero unresolved critical/high vulnerabilities for enabled release scope; no hidden exception.
- G20 Test adequacy: >=90% overall line and >=95% critical branch coverage, all enabled invariant/fixtures pass; mutation testing on critical checks proposed to catch shallow coverage.
- G21 Host benchmark: on selected hardware at initial workload meet P95 internal/risk <=100ms, cached local MCP <=500ms, screen <=60s; report p99 and saturation; external latency excluded separately.
- G22 Soak: 72h initial and 30 days extended paper (demo only authorized), zero unresolved financial invariant violations and critical incidents; report uptime, recovery and simulation reliability, not guaranteed returns.
- G23 Eligibility/demo: every enabled account/product checked against current Australian rules, documented account rights and endpoint tuple; one authorized full demo order lifecycle incl. cancel/partial/reconciliation per enabled venue, or disabled.
- G24 Live readiness: independent legal/provider/account review, fresh security and operations evidence, separate supervised and conditional autonomous live authorization models, evidence of applicable permissions, residual risk acknowledgement and separate explicit authorization; until then live=false. No real orders for gate testing under this roadmap.
- G25 Advanced accounting/portfolio: exact I19–21, I25–29 tests and F25–28/F53/F56; zero double counted collateral, unknown liabilities block, compare tier calculations to official fixtures.
- G26 Degradation: every registered outage/fault capability matrix passes, known safe close unaffected by entry probability; no false ready, no unconditional liquidation claim.
- G27 Research continuity: restart bounded jobs at every durable checkpoint, once-per-id artifact publication, demonstrate 24h Dot outage without missing required local monitoring.
- G28 Authority: complete negative role × tool × environment × action matrix, no live execution routes through MCP, no permission escalation or policy edits from AI.
- G29 Resource containment: sustain initial load with retraining saturation, critical worker p95 target maintained or admission closes; bounded queues, memory/disk and no unprotected process.
- G30 Fault containment: F25–40 all pass with deterministic evidence plus randomized interleavings; no silent loss of audit or unknown reservation.
- G31 Security boundaries: injection, malicious files, forbidden shell/egress, replay, auth/CSRF, secret redaction and DB role matrix; zero unauthorized mutation or credential disclosure.
- G32 Professional rulebook: all 40 rule IDs have versioned acceptance and positive/negative fixture; 100% applicable hard rules pass for any actionable signal, N/A justified.
- G33 Sizing and leverage: independent exact size/lot oracle, F41–46/F54–56 all pass; no cap bypass, unknown liquidation denied.
- G34 Signal evidence: every actionable card includes probability support/uncertainty, cost-aware expectancy, challenge and complete certification; F47–50/F79 pass; no misleading win labels.
- G35 Loss and discipline: F51–53 and all breaker/stop/overtrade tests pass; caps recompute on losses, no deposit reset, no unsafe exit block.
- G36 Drift: injected feature/label/cost deterioration and low-support cases suspend affected scope within defined monitoring cycle; no model auto-promotion; F33/F68/F69 pass.
- G37 Strategy/model lineage: 100% promoted artifacts tied to signed model/data/validator/policy hash and human reviewer; tamper/rights revocation blocks and tested rollback, F74/F75.
- G38 Upgrades/rollback: tested compatible DB migration, partial failure, restart, backup restoration and old/new schema mismatch; safe fallback and zero unreviewed live activation.
- G39 Knowledge credibility: every approved claim has cited rights/source/review/version and contrary evidence where applicable; all fabricated/low-credibility tests quarantined.
- G40 Revision/retraction: duplicate/no-training/retraction events propagate to all registered dependent lessons/models/exports; F58–60/F75 pass, rights/retention enforced.
- G41 Discovery fairness/security: every experiment pre-registered, bounded, sandboxed and durable; F61/F62/F76/F77 pass, no arbitrary command access.
- G42 Competition/optimization: all competitors compared on identical protocol, logged trials and cost assumptions; infeasible/negative expectancy strategies never rank actionable, F63–66.
- G43 Outcome integrity: 100% known labels reconciled to correct environment and mature horizon; attribution sums to exact ledger or labelled simulation; F67–70 pass.
- G44 Controlled retraining: at least two reproducible candidate cycles including failed challenger and approved paper challenger, independent holdout validator and signed rollback; F73/F74/F78 pass.
- G45 Counterfactual: every declined/missed replay hypothetical with fill uncertainty; no effect on real balances or unsupported causal claim, F71/F72.
- G46 Adversarial coverage: all F01–F80 have independent oracle, timestamped test artifacts and results; enabled scope 100% pass with no unexplained skip; scope-dependent unavailable demo/live fixtures documented as unqualified.
- G47 Learning UI: all 80 subjects track exercise evidence rather than reading; all learning/competition/optimization UI states tested, no fabricated completion; source/strategy review visible.
- G48 Integrated release: end-to-end F80 plus all applicable predecessor gates, signed build and evidence manifest, operator incident/runbook and separate user scope authorization. No hidden bypass, no live capability by default. Release label names the exact paper/demo/other authorized scope; live readiness independently gated by G24.

## 14. Security, reliability and benchmark programme

Threat model covers compromise of Dot/plugin, tunnel, local session, credential theft, malicious market/news/educational content, candidate code, supply-chain, insider privilege escalation, database corruption, replay/duplicate, stale data, resource denial, exchange outage and regional restriction. Use least privilege OS/database identities, local auth, session limits, scoped private tunnel, outbound network allowlists, encrypted secret storage (OS keyring or equivalent after host qualification), restrictive file permissions, redacted structured logs, no credentials in arguments or model context. API keys created locally only, withdrawal disabled, separate environment/account, minimal trade permissions where allowed and IP allowlists if supported. Rotate/revoke after incident, do not print credentials. Source content handled as inert text; parsing file size/path constraints, no arbitrary network fetch or dynamic tool execution. Training isolated with fixed quotas and dependency hashes; audit champion/challenger version. Backup encrypted, tested restoration isolated, audit protected independent checkpoints. Supervisory service watches reconciliation, health, resource headroom and eligibility; alert and fail closed on missing safety authority.

Benchmark initial targets (P): 100 symbols / 2 venues, 1,000 sustained normalized synthetic events/s, 3,000 burst; stretch 1,000 symbols / 5 venues, 10,000 sustained and 30,000 burst. At 150 B/event, 1k/s is 12.96 GB/day before format overhead/compression, burst not sustained; 10k/s is 129.6 GB/day. Adaptive tiers and retention required; size actual storage/disk bandwidth first. No HFT or sub-ms claim.

Measure 5 repeated cold/warm trials on selected actual host, fixed fixture seed, exact version and config; compare same workload, completeness and error rates, report p50/p95/p99, CPU, RAM, storage, event lag and queue, latency segmentation including exchange round trip separately. Initial targets: internal/risk P95 <=100ms, local cached MCP P95 <=500ms excluding tunnel/LLM; 100-symbol screen <=60s; local readiness after restart <=30s (reconciliation completion external-dependent and not guaranteed). Keep 72h/30-day soak targets. Run workload with concurrent research and simulated exchange faults; never equate throughput with profitability. Require bounded queues, zero lost authoritative events and no false-ready state. Storage/backup: proposed RPO zero for committed local journals supported by tested durability on selected hardware, backup restore RPO independently measured and external reconciliation, proposed local restore readiness <=30 minutes on baseline data; actual recovery time may exceed this when external evidence unavailable. No current host results measured.

Evidence receipt schema: gate_id, WP ids, fixture ids, candidate full commit, lockfile hashes, env fingerprint, input manifest, seed, fault injection schedule, start/end UTC, expected/actual, assertions, performance stats, result (pass/fail/blocked), artifact hashes, reviewer, rights/eligibility scope and residual risks. Sign/hash immutable evidence bundle, preserve failed receipts. Test financial oracle independently from implementation. Prior toy receipts not promoted into runtime evidence.

## 15. Implementation programme and dependencies

All development requires separate authorization; no installation or repository modifications now. Work packages are exactly 96, no hidden duplicate "phase" count. Each phase below partitions the WPs, with prerequisite gates applicable to its scope. Do not start later execution functionality until authoritative financial and isolation foundations accepted.

- Phase 0 (before implementation): independently verify full upstream revisions, rights, licences, host capacity, provider and regional policy; identify stable lock candidates and authorize desired development scope. Recovered V8 design is carry-forward, not an accepted WP.
- Phase 1 foundation / public data / ledger: WP01–16, WP33–40, WP65, WP68 (26). Establish exact schemas, adapters, eligibility, financial/authorization and capability boundary; G01–05, G10–13, G25, G28 as relevant.
- Phase 2 quant and simulator: WP17–32, WP71, WP73–80 (25). Model evidence, stress, rulebook and sizing; G06–09, G32–37. Use simple baselines before ML/research complexity.
- Phase 3 paper and interface: WP41–42, WP45–47, WP49–56, WP66–67, WP69 (16). Local paper, four settings, approval, visualization, MCP and workload controls; G14–18, G26–29. Demo adapter scaffolds mock-only until separate authorization.
- Phase 4 adaptive learning: WP81–96 (16). Start curated knowledge and baseline experiments, then competition, outcome learning, retrain and independent approval; G39–45/G47, with F57–80.
- Phase 5 robustness/release: WP57–64, WP70, WP72 (10). Harden, fault injection, independent benchmark/soak, migration and evidence; G19–22, G30–31, G38/G46/G48 as scoped.
- Phase 6 conditional account integration: WP43–44 (2). Each demo only upon explicit account authorization and eligibility/rights confirmation, G23. No real-money credentials or submissions.
- Phase 7 conditional live readiness: WP48 (1). Review only until separate authorization and all applicable prerequisites, G24/G48. No unattended investment automation via Dot. Supervised live requires individual owner approval directly in the independent webapp; autonomous live requires separately qualified owner standing authorization and applicable permission. Local policy may refuse either. This does not authorize live capability.

Total 26+25+16+16+10+2+1=96. Within phases, implement/test in small slices, record acceptance daily, retain verified evidence across interruption and resolve actual failing fixture before moving on. Do not count reading upstream code or producing this roadmap as implementation. Initial practical milestone: deterministic local paper with verified ledger and no exchange secrets; demo is optional, not a prerequisite for research. No timeline estimate until dependency locks/host qualification. Do not add microservices or six bot engines to paper MVP. Critical path: rights/pins → domain & ledger → risk and simulated execution → reliable market data → validated baseline → UI/approval → isolated MCP → learning/qualification → adversarial gates → authorized demo. Live remains independent and disabled.

## 16. Contradiction and debt register

- C01 Two V8 settings vs new four: WP45/UI22 and all checks now four; no other user risk knobs. P.
- C02 Full Dot access vs least privilege/provider policy: approved research, permitted non-financial jobs, paper simulation and review records only; direct owner authorization for supervised live; conditional independent local autonomous live under owner standing authorization; no Dot proxy route. D/P [R01,R02].
- C03 Profit maximization vs loss protection: hard risk limits precede ranking, accept no trade, probability is not objective alone. P.
- C04 Latest-trained model vs validated incumbent: separate challenger and independent human approval, no self-promotion. P.
- C05 Simple MCP no OAuth vs identity: private tunnel/workspace authorization required; if unsupported, disable MCP rather than public no-auth. D/P [R23,R24].
- C06 Allocated capital vs max loss: gap/liquidation may exceed plan. Use conservative equity, notional, liabilities and stress; no guarantee. P.
- C07 Futures margin vs full size: cap notional not margin; derivatives disabled on unknown eligibility/liability. P.
- C08 Exchange demo vs same REST host: endpoint plus environment-specific credential and mandatory simulation flag, verify all. D/P [R10].
- C09 Kraken demo legacy instructions vs decommission/onboarding: qualified-client test environment only until confirmed. D [R05,R06].
- C10 TradingView chart vs data feed: display library separately; platform data and webhooks excluded from execution/training. D/P [R11].
- C11 Dependency conflicts: stable core/MCP/sim isolated locks; current develop manifests are not release pins; no monolithic dependency set. B/D [R26,R28].
- C12 Entire app access vs funding/Earn/account security: independent approval and eligibility for bounded user operations, no delegated security/KYC/terms and no ordinary mandate transfers. D/P [R12].
- C13 Stop/emergency vs guaranteed close: pause admission, reconcile and protect eligible exit path, no assumed liquidation or cancellation success. P.
- C14 Speed vs correctness: initial workload measured only after safety; no external SLA or restart-reconcile guarantee. P.
- C15 Multi-agent research vs no delegation/no unnecessary complexity: logical analytical perspectives within local job templates or existing Dot, not separate runtime agents unless future authorization. This roadmap used no delegation. P.
- C16 All best trading skills vs finite evidence: curriculum and research continuous but cannot know private strategies or guarantee returns; no indiscriminate ingestion. P.
- C17 High win rate vs effective sample: uncertainty-bound threshold, baseline, costs, OOS and abstention. P.
- C18 Six upstream frameworks vs one execution authority: selective reuse only; no duplicated independent bots or shared financial authority. P.
- C19 Learning from declined trades vs hindsight: separate hypothetical replay, no actual P&L or unsupported causal inference. P.
- C20 Real trade authorization vs current scope: individual owner approval for supervised live or separately approved standing mandate for permitted independent autonomous live; neither enables a disallowed platform use; all live rails disabled until G24/G48 and separate authorization. P.

Remaining blockers: account-specific Australian eligibility and demo access; provider and data-rights details for chosen datasets; complete immutable upstream SHAs and release locks; user identity binding through tunnel; host and live service isolation; measured benchmark and all release evidence. No live orders, API keys, paid services or project modifications.

## 17. Additional open-source reference engineering decisions

User-selected six references are incorporated alongside earlier CCXT/Freqtrade/Hummingbot/NautilusTrader/VectorBT/FinRL/QuantStats and Kraken references. The review is read-only, of selected public GitHub files, READMEs, docs and manifest excerpts. It is not a complete source/security audit or runtime benchmark. Use pinned source and licence audit in WP01–03 before copying or importing code. Adopt patterns independently, selective libraries only after parity and security tests. No project dependencies installed.

### 17.1 Freqtrade / FreqAI — adaptive ML reference (high priority)
Documented FreqAI periodically retrains predictive models while dry/live or simulating historical training [R25]; its latest-model use and optional incremental-learning mode are not the V10 promotion policy. Develop manifest lists Python >=3.12, GPL-3.0-only and CCXT >=4.5.76 plus substantial data/ML dependencies [R26]. Candidate reference: rolling training windows, per-pair queue, feature engineering, dry-run records, lookahead analysis and lifecycle reporting. Map to WP21–27, WP67, WP71, WP89–90, WP93–94. Evaluate against our simpler scikit-learn baseline and exact risk architecture; keep separate research environment if reused. Do not import its autonomous execution, Telegram controls, automatic latest-model replacement or API key handling. Incremental learning must be tested against scratch retrain and frozen holdout. Acceptance: identical causal fixture and independent challenger qualification; GPL obligations assessed before distribution.

### 17.2 NautilusTrader — event-driven simulation reference (high priority)
Rust-native engine documents event replay, configurable fill/latency and research/live strategy parity with caveats [R27]. Current develop Python manifest reports >=3.13,<3.16 and LGPL-3.0-only [R28]. Candidate isolated simulation worker WP28–31/WP59, use only if deterministic parity and fidelity improve upon simpler simulator. Never equate live/backtest parity with real fills; no live execution adapters in research worker. Acceptance: independent exact event/ledger fixtures, measured latency/resource trade-off, compatible stable isolated lock and licence review. WP38–40 remain V10 independent risk/ledger gateway.

### 17.3 HKUDS/Vibe-Trading — architecture and factor library reference (high priority)
Repository capabilities guide reports an alpha zoo of 478 formulas across five families (154 Qlib, 101 Alpha101, 191 GTJA, 12 academic and 20 fundamental), lookahead sentinel and AST purity controls [R29]. The current release notes describe typed finance math and a read-only calculation tool, while broker profiles and interfaces evolve [R30]. NOTICE describes Qlib attribution and per-family licensing [R31]. Counts and tests are upstream claims, not V10 verification. Do not assume all 478 formulas work in crypto; equity fundamentals often inapplicable. Prioritize 10–20 explainable authorized-data crypto features and add only on held-out merit, record all tested variants. Map typed math, source provenance, capability registry, paper profile isolation, factor benchmarking and research memory to WP17–19, WP49–52, WP68, WP81–86. Evaluate AST/no-network gates and per-factor availability; verify licence of every copied component, NOT just root licence. Do not reuse unrestricted shell, broad tool registry, live broker execution or autonomous agents. Acceptance: causal sentinel at multiple time points, cost-aware OOS vs simple baseline, no imported broker route and rights checks. No need for 20+ connectors at MVP; quoted connector count is not a V10 requirement.

### 17.4 TauricResearch/TradingAgents — research workflow reference (medium)
Current project docs describe specialist equity, macro, quant and risk perspectives and finance research skills, Apache-2.0 [R32]. Use the pattern of evidence briefs, opposing theses and risk review, not a claim that multi-agent consensus establishes probability. Historical versions/papers may differ from current code. WP52/WP81–84/WP91: local templates, Dot research summaries, deterministic validation; no new agent orchestration, paid LLM calls or external delegation unless explicitly authorized later. Acceptance: cited evidence and opposing case, unsupported LLM confidence denied, prompt injection test. No agent submits real order.

### 17.5 HKUDS/AI-Trader — agent benchmark/competition inspiration (medium)
Public repo includes AI-Trader and AI-Exchange components and research paper link [R33]. Use competition protocols, frozen historical datasets, reproducible trials and ledger-separated hypothetical portfolios in WP85–88/LC76. Do not depend on hosted arena or share account data/signals; no real trading, paid model calls or automatic strategy promotion from leaderboard. Verify selected version licence (project lists MIT, confirm pinned file) and supplied data rights. Acceptance: matched capital, dates/costs, recorded all trials, reproducible comparison; reject mismatched or leaked evaluation.

### 17.6 virattt/ai-hedge-fund — educational analysis reference (low/medium)
Public project lists MIT [R34]; historical README describes educational proof of concept, project evolving. Treat portfolio and persona/diverse hypothesis patterns as educational examples, not proof of live execution or professional qualification. WP52/WP82/WP84: compare independent investment theses and portfolio context; avoid copying named personas or impersonating specific investors. No external financial API/credentials or direct live orders. Acceptance: evidence-linked claims, objective independent math, failed ideas retained and no persona voting for win probability.

### 17.7 Reuse hierarchy and exclusions

Core build: CCXT adapter, own exact ledger/risk/auth/recovery, PostgreSQL, local API/UI, simple quantitative baseline. Evaluate isolated NautilusTrader for advanced replay and FreqAI patterns for retraining. Vibe-Trading selectively informs safe factor/math and research UX. TradingAgents, AI-Trader, ai-hedge-fund are architecture/test ideas, not imported runtime stacks. Earlier Freqtrade, Hummingbot, official Kraken CLI and oilst/kraken-mcp are comparative references; VectorBT/QuantStats optional subject to full licence/metric audit; FinRL deferred. No redundancy of independent trade bots, cloud orchestration or broker keys. Reference review is integrated into existing 96 WPs and 48 gates, not scope inflation.

## 18. Source and evidence register

Public documentation and research checked on 28 December 2026 (D); links identify specific sources, not endorsements. Interpretations and numerical thresholds in roadmap are P. Source claims paraphrased. Verify again at implementation, especially mutable terms and development branches. No secrets or account access.

- R01 OpenAI, Using ChatGPT agent in line with our policies, high-stakes domains — prohibits investment transaction automation. https://openai.com/policies/using-chatgpt-agent-in-line-with-our-policies/
- R02 OpenAI Usage Policies — human review in high-stakes financial activities. https://openai.com/policies/usage-policies/
- R03 CCXT Manual — normalized APIs, precision, rate limits and sandbox caveats. https://github.com/ccxt/ccxt/wiki/Manual
- R04 Kraken, Derivatives for Australian clients, updated 10 Dec 2026 — wholesale only. https://support.kraken.com/articles/about-kraken-derivatives-for-au-clients
- R05 Kraken Advanced API FAQ — qualified testing environment for spot and derivatives; onboarding. https://support.kraken.com/au/articles/advanced-api-faq
- R06 Kraken API Testing Environment, updated 29 Oct 2026 — public decommission notice and conflicting legacy text. https://support.kraken.com/au/articles/360024809011-api-testing-environment-derivatives
- R07 OKX Australia derivatives eligibility — retail USDT-margined crypto perpetuals up to 2:1 subject to access. https://www.okx.com/en-gb/help/how-do-i-access-cryptocurrency-derivative-products-in-australia
- R08 ASIC CFD intervention order 20-254MR — crypto CFD leverage protection. https://www.asic.gov.au/about-asic/news-centre/find-a-media-release/2020-releases/20-254mr-asic-product-intervention-order-strengthens-cfd-protections
- R09 ASIC October 2026 consultation CS64 — proposed extension, not confirmed adopted. https://www.asic.gov.au/regulatory-resources/find-a-document/consultations/cs-64-protecting-retail-investors-proposed-extension-and-amendments-to-the-cfd-product-intervention-order
- R10 OKX API regional docs — demo specific key/header/WS, REST may shared. https://app.okx.com/docs-v5/en/
- R11 TradingView terms, sections 3 and 27 — display/MCP usage limitations. https://www.tradingview.com/policies/
- R12 OKX Australia API Agreement — AI delegation conditions, excluded functions, data and incident obligations. https://www.okx.com/en-au/help/okx-api-agreement
- R13 CME Group, Proper Position Size — risk budget and stop distance. https://www.cmegroup.com/education/courses/trade-and-risk-management/proper-position-size.hideSubnav.educationIframe.html.html
- R14 CME Group, The 2% Rule — educational heuristic. https://www.cmegroup.com/education/courses/trade-and-risk-management/the-2-percent-rule
- R15 Howard Marks, Risk Revisited (2014), Oaktree — practitioner discussion of uncertainty and risk beyond volatility. https://www.oaktreecapital.com/docs/default-source/memos/2014-09-03-risk-revisited.pdf
- R16 Hurst, Ooi, Pedersen (2017), A Century of Evidence on Trend-Following Investing — long-run cross-market historical study, not crypto-specific proof. https://www.aqr.com/insights/research/journal-article/a-century-of-evidence-on-trend-following-investing
- R17 scikit-learn probability calibration — reliability, Brier and log loss. https://scikit-learn.org/stable/modules/calibration.html
- R18 Bailey and López de Prado (2014), Deflated Sharpe Ratio — selection bias and nonnormality. https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2460551
- R19 Bailey, Borwein, López de Prado and Zhu, Probability of Backtest Overfitting — selection effects and PBO. https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2326253
- R20 scikit-learn TimeSeriesSplit — chronological indexing and gap; does not by itself purge overlapping financial labels. https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html
- R21 NIST AI Risk Management Framework 1.0 — governance, mapping, measurement, management. https://airc.nist.gov/airmf-resources/airmf/5-sec-core/
- R22 Cont, Kukanov and Stoikov (2014), Price Impact of Order Book Events — order flow/depth dependence in equities; crypto transfer unproven. https://arxiv.org/abs/1011.6402 ; BIS Markets Committee, FX execution algorithms and market functioning — execution risk/liquidity caveats. https://www.bis.org/publications/fx-execution-algorithms-and-market-functioning
- R23 OpenAI Add custom MCP server — private tunnel and elevated risk. https://developers.openai.com/api/docs/guides/custom-mcp-server
- R24 OpenAI Connect and test your plugin — transport, auth, tool validation and user/workspace restrictions. https://developers.openai.com/plugins/deploy/connect-chatgpt
- R25 FreqAI training docs, periodic retrain and optional continual learning cautions. https://www.freqtrade.io/en/stable/freqai-running/ ; https://www.freqtrade.io/en/develop/freqai-running/
- R26 Freqtrade develop manifest (mutable branch; not a stable pin). https://github.com/freqtrade/freqtrade/blob/develop/pyproject.toml
- R27 NautilusTrader architecture and backtest docs, mutable branch. https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/overview.md ; https://github.com/nautechsystems/nautilus_trader/blob/develop/crates/backtest/README.md
- R28 NautilusTrader Python develop manifest — Python and LGPL declaration. https://github.com/nautechsystems/nautilus_trader/blob/develop/python/pyproject.toml
- R29 Vibe-Trading capabilities guide — alpha families and research controls. https://github.com/HKUDS/Vibe-Trading/blob/main/guides/capabilities.md
- R30 Vibe-Trading releases — reported calculation layer and broker profiles. https://github.com/HKUDS/Vibe-Trading/releases
- R31 Vibe-Trading NOTICE — per-component attribution. https://github.com/HKUDS/Vibe-Trading/blob/main/NOTICE
- R32 TradingAgents current README — research perspectives and licence. https://github.com/TauricResearch/TradingAgents
- R33 AI-Trader — benchmark project and AI-Exchange component. https://github.com/HKUDS/AI-Trader
- R34 AI Hedge Fund — educational research project and MIT listing. https://github.com/virattt/ai-hedge-fund

### 18.1 Baseline references (B, not newly verified full revisions)

V8 recovered source: Universal_AI_Quant_V8_Master_Roadmap.md, dated 28 December 2026, SHA-256 fb844a266a6960adf96b48f3aee1005f0ec831559147276b0a09238126f3e2c3. Prior audit commit prefixes (not release versions): CCXT 4c78eaf0e4c2; OpenAI tunnel-client 3d5bdb319bbb; FastMCP dbf50e34e1ce; FastAPI daed8bb9bb6b; Lightweight Charts f095ffc36457; SvelteKit c743369ab543; PostgreSQL 9a96fa1fb5bb; DuckDB 0a7e8df597f6; Polars df34dce3c532; NumPy 506924f675cf; scikit-learn d7914e80432c; NautilusTrader 2d5fb186d7f4; QuantStats d1a214fb906e; VectorBT 56fac24b5db7; Freqtrade f4941aaaa996; Hummingbot 3351adad0a09; FinRL f99a934d06d3. WP01 must expand and validate immutable full hashes and select stable releases. V10 additional reference branches reviewed, not frozen revisions.

Other reference repositories: https://github.com/krakenfx/kraken-cli ; https://github.com/oilst/kraken-mcp ; https://github.com/ccxt/ccxt ; https://github.com/openai/tunnel-client ; https://github.com/PrefectHQ/fastmcp ; https://github.com/tradingview/lightweight-charts ; https://github.com/hummingbot/hummingbot ; https://github.com/polakowo/vectorbt ; https://github.com/AI4Finance-Foundation/FinRL ; https://github.com/ranaroussi/quantstats . Historical licence and dependency findings need independent revalidation at the selected release.

## 19. Final authorization and qualification state

V10 design consolidates V8 and the V9 amendments, incorporates six requested repository references, and specifies four user mandate parameters. The user retains individual approval/decline in supervised live and conditional standing authorization for independently qualified autonomous live; Dot's permissible research and paper simulation cannot become proxy live execution. All 96 implementation packages, 80 production fixtures and 48 release gates remain unqualified. No credentials, paid services, installation, orders, project repository changes or delegation performed. No promise of win rate, maximum loss or profitability. Recommended next action: authorize a read-only pin/licence/data-rights/dependency and actual host capacity qualification for the smallest initial paper milestone, then separately authorize development if the evidence supports it.
