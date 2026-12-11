# Lorcana Price Tracker — Agent Guide

This repository uses the **cstack** software factory. Read `REVIEW.md` before judging changes and `docs/decisions.md` before altering architecture or process.

## Governance & risk boundaries

- **Risk tiers & domain claims:** Authoritative map is `.github/cstack/tier-map.json` (enforced by `.github/workflows/cstack-tier.yml`). Do not repeat or weaken it here.
- **Protected paths:** Listed in `CODEOWNERS` and `docs/protected-paths.md`.
- **Holdout tests:** `holdout/` is strictly read-only for writers and guarded by `.github/workflows/cstack-holdout.yml`.
- **Pre-existing defects:** Recorded in `docs/known-issues.md` (append-only; writers do not edit it).

## Running the app & scripts

- **Start web server:** `python -m src.main` (FastAPI + uvicorn on `http://localhost:8000`; requires `pip install -r requirements.txt`).
- **Database location:** `data/prices.db` by default, overrideable with `LORCANA_DB_PATH` (use a temporary file for tests/smoke runs so real snapshots are never touched).
- **Snapshot & report commands:**
  - `python -m src.targeted_snapshot --dry-run` (budget-aware card snapshot)
  - `python -m src.sealed_snapshot --dry-run` (sealed products snapshot)
  - `python -m src.market_report` (daily Telegram-formatted HTML market report)
  - `python -m src.enrich_subtitles --dry-run` (Ravensburger catalog subtitle enrichment)

## Production story (D33)

- **Where it runs:** Local web app (`python -m src.main`) plus daily scheduled snapshot and market-report runs on Carl's home NUC (`home-server`).
- **Deploy & error stream:** There is no public hosted web production or automated error-tracking service. Local/CI verification (`CI` workflow, and `verify:runtime` once added via `cstack-harden`) plus the daily market report output stand in as the late oracle.

## Code quality foundations (status)

- Starter CI (`.github/workflows/ci.yml`) currently checks Python bytecode compilation and SQLite schema initialization.
- Linter (`ruff`), typechecker (`mypy`), unit/invariant/property tests (`pytest` + `hypothesis`), `docs/feature-map.md`, and reusable `verify:runtime` are not yet wired and should be retrofitted in a dedicated `cstack-harden` PR.
- Never silence a check with `# noqa`, `# type: ignore`, or workaround comments — fix the root cause.
