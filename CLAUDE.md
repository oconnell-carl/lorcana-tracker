# Lorcana Price Tracker — Agent Guide

This repository uses the **cstack** software factory. Read `REVIEW.md` before judging changes and `docs/decisions.md` before altering architecture or process.

## Governance & risk boundaries

- **Risk tiers & domain claims:** Authoritative map is `.github/cstack/tier-map.json` (enforced by `.github/workflows/cstack-tier.yml`). Do not repeat or weaken it here.
- **Protected paths:** Listed in `CODEOWNERS` and `docs/protected-paths.md`.
- **Holdout tests:** `holdout/` is strictly read-only for writers and guarded by `.github/workflows/cstack-holdout.yml`.
- **Pre-existing defects:** Recorded in `docs/known-issues.md` (append-only; writers do not edit it).
- **Feature map:** `docs/feature-map.md` lists screens, routes, CLI jobs, `verify_runtime`, and preview steps.

## Running the app & scripts

- **Start web server:** `python -m src.main` (FastAPI + uvicorn on `http://localhost:8000`; requires `pip install -r requirements.txt`).
- **Database location:** `data/prices.db` by default, overrideable with `LORCANA_DB_PATH` (use a temporary file for tests/smoke runs so real snapshots are never touched).
- **Snapshot & report commands:**
  - `python -m src.targeted_snapshot --dry-run` (budget-aware card snapshot)
  - `python -m src.sealed_snapshot --dry-run` (sealed products snapshot)
  - `python -m src.market_report` (daily Telegram market report with HTML headings and Markdown tables for OpenClaw)
  - `python -m src.enrich_subtitles --dry-run` (Ravensburger catalog subtitle enrichment)

## Quality checks & guardrails

Install dev dependencies with `pip install -r requirements.txt -r requirements-dev.txt` (or `uv pip install`), then run:

- **Lint:** `ruff check src tests scripts`
- **Typecheck:** `mypy src tests scripts`
- **Tests (invariants + Hypothesis properties):** `pytest`
- **Runtime smoke (`verify:runtime`):** `python scripts/verify_runtime.py`

Deterministic rules enforced by `pyproject.toml` and `tests/test_invariants.py`:

- **Layer import boundaries:** `src/database.py` and `src/api.py` (data/external leaf layer) may not import other `src/` modules; collectors/reports (`snapshot`, `targeted_snapshot`, `sealed_snapshot`, `enrich_subtitles`, `market_report`) may not import `src/main.py`.
- **Zero `#` comments across `src/`, `tests/`, and `scripts/`:** Record non-obvious external API or architectural constraints in `docs/decisions.md`, never inline comments.
- **Zero lint/type suppressions:** Never use `# noqa`, `# type: ignore`, `# pyright: ignore`, or `# pylint: disable` — fix the root cause.

## Production story (D33)

- **Where it runs:** Local web app (`python -m src.main`) plus daily scheduled snapshot and market-report runs on a local home server.
- **Deploy & error stream:** There is no public hosted web production or automated error-tracking service. CI (`ruff`, `mypy`, `pytest`, `python scripts/verify_runtime.py`) plus the daily market report output stand in as the late oracle.
