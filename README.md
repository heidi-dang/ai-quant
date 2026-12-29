# AI Quant

AI Quant is a local-first quantitative research and paper-trading platform. It is designed to turn market evidence into reproducible experiments, compare strategies after costs, and enforce capital and risk constraints independently of any conversational AI.

[![CI](https://github.com/heidi-dang/ai-quant/actions/workflows/ci.yml/badge.svg)](https://github.com/heidi-dang/ai-quant/actions/workflows/ci.yml)

## Project status

This project is under development. The current milestone is an offline research and simulation foundation, not a trading service. It has no exchange credentials, network order routes, or real-money execution. Live trading and release qualification remain disabled.

The intended final product works with real market data and qualified exchange connectivity. Historical replay, paper trading and exchange-hosted demo establish correctness before any separately authorized live-readiness work. Funded operation is conditional on applicable law, exchange terms, independent risk controls and qualification; the owner retains direct responsibility for financial transactions.

The [V10.1 master roadmap](docs/MASTER_ROADMAP.md) defines the intended architecture, work packages, financial invariants, adversarial fixtures, and release gates. [Implementation status](docs/IMPLEMENTATION_STATUS.md) records what has actually been built and tested. The [acceptance register](docs/ROADMAP_ACCEPTANCE.md) tracks all 96 work packages and 48 release gates separately.

## Design principles

- Research first. Prefer simple, reproducible baselines to unvalidated models. Record uncertainty, data provenance, fees, and slippage.
- Keep financial decisions independent of research models and chat interfaces. Missing, stale, or contradictory evidence must block new exposure.
- Separate historical replay, local paper trading, exchange-hosted demo, and any future live environment. Never default to a live account.
- Reserve capital before simulated execution. Use exact decimal arithmetic and explicit units.
- Keep the local engine useful without an AI connection. The user remains responsible for real financial decisions.

The proposed product integrates a locally authenticated web interface, independent research and risk services, and a narrowly scoped MCP research interface. Those components will be introduced only as their prerequisites are qualified.

## Try the offline demonstrator

Generate a self-contained HTML workspace with fictional market and learning evidence:

```bash
PYTHONPATH=src python3 -m ai_quant.research_demo_workspace > demo.html
```

Open `demo.html` locally in a browser. It shows a read-only market snapshot, a paused synthetic paper mandate, and independently pinned curriculum progress. It uses no network requests, exchange credentials or external assets, and contains no order or administrative controls. This is a demonstrator, not a deployed or real-market application.

## Run the development checks

Python 3.12 or 3.13 is required for the initial foundation. No third-party Python packages or exchange accounts are needed.

```bash
git clone https://github.com/heidi-dang/ai-quant.git
cd ai-quant
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

The offline test suite is local and uses synthetic inputs. The isolated PostgreSQL integration tests run separately via `bash scripts/test_paper_risk_snapshot.sh` with the approved PostgreSQL 16 fixture. For host isolation and role checks, run `python3 scripts/check_paper_isolation.py --require-kernel --postgres` with an existing Linux libseccomp runtime. A private backup/restore qualification uses `python3 scripts/check_paper_backup_restore.py --postgres`. The SCRAM-authenticated role fixture uses `python3 scripts/check_paper_role_auth.py --postgres`. The optional hash-locked driver, restricted paper grant and end-to-end synthetic transaction are verified with `bash scripts/test_paper_driver.sh`; neither script starts a network listener or uses an exchange account. Do not add API keys or real market-order tests to this repository.

## Repository layout

- `src/ai_quant/` — exact domain, paper risk, replay, accounting and research modules.
- `tests/` — unit, financial-invariant, security and PostgreSQL integration tests.
- `database/migrations/` — paper-only reservations, settlement, event inbox, authorization and acquisition fixtures.
- `scripts/` — isolated database qualification harness.
- `docs/` — architecture decisions, the roadmap and verified implementation status.
- `.github/` — CI and contribution workflows.

See [AGENTS.md](AGENTS.md) for repository-specific engineering instructions, [CONTRIBUTING.md](CONTRIBUTING.md) for contribution conventions, and [SECURITY.md](SECURITY.md) for reporting vulnerabilities.

## Scope and licence

This software is experimental and is not financial advice. Results from a simulator do not establish future performance. No open-source licence has been selected yet; public visibility is not a grant of redistribution rights beyond the applicable platform terms.
