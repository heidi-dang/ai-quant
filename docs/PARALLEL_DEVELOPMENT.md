# Parallel development programme

The goal is to develop the 96-work-package roadmap as quickly as the dependencies and qualification gates allow. Parallel implementation is useful when interfaces are stable and ownership is clear. It is not a reason to relax financial, security or release requirements.

## Current execution mode

Development currently runs sequentially through the designated local MCP on a resource-constrained host. Each of the tracks below is a workstream, not a separate agent. Run one substantial test or implementation workload at a time; keep the main checkout available for integration and avoid concurrent database fixtures, package downloads or long-running builds. Resume from recorded source and task receipts before starting a new job.

The parallel model below remains a reference for a future explicitly authorized change of execution mode. It does not grant permission to launch agents.

## Working model

One integration lead maintains the sprint baseline, shared interfaces, acceptance evidence and protected main branch. Six specialist tracks can run independently in isolated branches and worktrees. The integration lead uses direct MCP execution and may launch authorized local OpenCode sessions through the MCP terminal for public source and synthetic fixtures. Keep sessions and worktrees separate; do not use Codex or ChatGPT Work agents, external private data, or unapproved models or spending. Each track owns a limited set of files and delivers reviewed source and reproducible tests. The lead merges their changes into an integration branch, runs the full suite, reconciles interfaces and reviews the combined result before opening a pull request.

| Track | Initial responsibility | Roadmap focus |
| --- | --- | --- |
| Qualification and provenance | Verify upstream releases, licences, dependencies and host capability; record exclusions. | WP01–04, G01–02, G13 |
| Domain and contracts | Exact financial types, canonical event envelope and instrument metadata. | WP05–07, G05, G28 |
| Financial ledger | PostgreSQL state, durable transactions, idempotency, reservations, accounting and reconciliation. | WP33–40, WP65, WP68 |
| Market infrastructure | Normalization, sequence integrity, freshness and deterministic fixture replay. | WP09–16, G03–04, G21 |
| Simulation and lifecycle | State transitions, offline fills, fee accounting and duplicate-event handling. | WP25–32, WP41–42 |
| Adversarial qualification | Independent negative tests, invariant review, fault injection and regression evidence. | WP08, WP57–64, WP70–72 |

These are work allocations, not accepted work packages. The initial sprint can address portions of later packages by building pure contracts and test fixtures; it does not activate execution or bypass prerequisites.

## Sprint sequence

**Sprint 01 — Foundational contracts and evidence.** Establish qualified dependencies, immutable event/instrument contracts, a paper-only PostgreSQL reservation migration, synthetic replay and a pure simulation lifecycle. Review the existing risk reference independently. Establish the common integration vocabulary and actual regression results. No external market data, accounts or live routes.

**Sprint 02 — Integrated paper transaction.** Freeze the interfaces accepted in sprint 01. Connect the durable ledger, risk decision, reservation and synthetic lifecycle. Test partial fills, fees, duplicate events, cancellation, concurrency and crash recovery. The financial ledger is authoritative; no in-memory fallback. Report a complete simulated trade from input to accounting and reconciled result.

**Sprint 03 — Market connectivity and research baseline.** With rights, eligibility and endpoint approval, qualify public data adapters and replay, source timing and rate limits. Evaluate a simple cost-aware strategy using point-in-time evidence and conservative simulation. Keep market workers isolated from financial authorization.

**Sprint 04 — Paper interface and research automation.** Add local authenticated webapp modules and narrowly scoped MCP research tools after backend contracts stabilize. Implement transparent proposal decisions and operations monitoring.

**Sprint 05 — Adaptive intelligence and hardening.** Run independent strategy competition, curated knowledge acquisition, retraining candidates and qualification using validated data and held-out evaluation. Keep promotion separate from model output. Expand resilience, security, regression and benchmark evidence.

**Conditional account and live-readiness phases.** Only after applicable qualifications and explicit separate authorization, assess exchange-hosted demo connectivity and separately controlled real-market readiness. Real public market data and qualified exchange connectivity remain final product goals. The owner retains direct responsibility for regulated transactions; neither Dot nor the MCP research interface can initiate real orders.

The full list of packages and gates remains in the master roadmap. These sprints are practical delivery slices, not replacements for the roadmap or claims that all packages are complete.

## Execution and resource management

- Create each worktree from the same verified baseline. Write only in the assigned paths. Track branch, exact base, commit, tests and unresolved dependencies.
- Agree on shared interfaces before connecting modules. If a contract changes, the integration lead coordinates the affected tracks rather than allowing contradictory independent revisions.
- Run independent work concurrently where the host can sustain it. Keep resource-intensive builds and database tests bounded and avoid duplicate package downloads. Never run a second conflicting service or database.
- Agents report causal failures immediately. The integration lead assigns a fix to the owner of the affected file; regression tests are not weakened to hide failures.
- Agents do not alter shared configuration, protected main, credentials or existing services. Push and merge from the integration branch only after review and successful exact-head CI.
- Preserve private local receipts and isolate synthetic data. Do not put secrets, host paths, or raw private logs in public Git history.

## Definition of done

For each slice: a real implementation, focused and full-suite tests, documented limitations, checked rights and dependency provenance as applicable, and a clean source diff. Record the exact measured evidence against the relevant roadmap requirement. The integration branch must pass the combined suite, protected main checks and any additional gate required by the slice.

The team must not claim progress through plans, placeholders, test counts without context, or successful CI alone. No release gate is accepted until its actual criteria pass on the relevant candidate. Live trading and production release qualification remain disabled.
