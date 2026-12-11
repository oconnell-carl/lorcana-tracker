# Protected and high-consequence paths

These paths must never change silently. Every edit requires owner review via `CODEOWNERS` and at least the tier declared in `.github/cstack/tier-map.json`.

## Factory & CI governance (Tier C / D)

- `.github/` — CI workflows, pull request merge-card template, tier map, and tier-floor checker.
- `CODEOWNERS` — Owner review requirements.
- `REVIEW.md` — Independent reviewer brief and failure criteria.
- `docs/known-issues.md` — Append-only pre-existing defect backlog (writers do not edit).
- `docs/review-log.md` — Append-only review finding classes and eval history.
- `docs/protected-paths.md` — This list.
- `holdout/` — Holdout tests outside writer scope (Tier D; also blocked by `.github/workflows/cstack-holdout.yml`).
- `.env*` — Environment and RapidAPI credential templates/config (Tier D; real `.env` is gitignored and must never be committed).

## High-consequence product paths (Tier C)

- `src/database.py` — SQLite schema, migrations, and historical price snapshots. A bad migration or write can corrupt or lose irreplaceable historical price data.
- `src/market_report.py` — Daily/weekly mover calculations, all-time lows, sealed ladders, and junk-listing noise filters that Carl acts on.
- `src/api.py` — RapidAPI (`cardmarket-api-tcg`) client, endpoints, and request handling.
- `src/snapshot.py`, `src/targeted_snapshot.py`, `src/sealed_snapshot.py` — Daily ingestion jobs enforcing the 100 req/day free RapidAPI budget, timeouts, pagination, and per-day snapshot idempotency.
- `requirements.txt`, `requirements-dev.txt`, `pyproject.toml`, `tests/test_invariants.py` — Runtime/dev dependencies, `ruff`/`mypy`/`pytest` config, and un-bypassable code-quality guardrail tests.
