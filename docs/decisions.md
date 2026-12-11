# Decisions

Settled architecture and process decisions for `lorcana-tracker`. Changes that contradict an entry here must update or supersede it explicitly.

## 2026-12-11 — Adopted cstack software factory

- **Failure definition (`REVIEW.md`):** Wrong/stale prices or movers vs Cardmarket/TCGPlayer, junk listings leaking into reports, broken pagination blowing the 100 req/day RapidAPI budget, or SQLite migrations losing snapshot history.
- **Holdout directory:** `holdout/` guarded by `.github/workflows/cstack-holdout.yml` and classified Tier D in `.github/cstack/tier-map.json`.
- **Tier map & claims:** Authoritative path tiers and domain-review `claims` live in `.github/cstack/tier-map.json` (enforced by `.github/workflows/cstack-tier.yml`).
- **Production story:** Local FastAPI app (`python -m src.main`, `http://localhost:8000`) plus daily scheduled snapshot and market-report runs on a local home server. There is no public hosted web server or automated error stream; CI smoke checks and the daily market report output act as the late oracle.
- **Branch protection:** Deferred until after the onboarding commit is pushed to `master`, so solo-owner protection with required checks (`CI`, `Holdout paths unchanged`, `tier-floor`) and `enforce_admins: true` does not block the initial push.
- **Deterministic code-quality guardrails:** Existing codebase with no linter, typechecker, tests, or `verify:runtime` yet. Deferred to a dedicated `cstack-harden` PR rather than dumping lint/test churn into the onboarding commit.

## 2026-12-11 — Code quality guardrails & preserved external constraints

Installed the trust-pyramid Python quality bar (`ruff`, `mypy`, `pytest` + `hypothesis`, AST invariants in `tests/test_invariants.py`, `docs/feature-map.md`, and `scripts/verify_runtime.py`). Non-obvious external API and domain constraints previously held in inline comments are recorded here:

- **Module layer boundaries (`src/`):** Leaf data/external modules (`src/database.py`, `src/api.py`) may not import collector/report modules or `src/main.py`; collector/report modules (`src/snapshot.py`, `src/targeted_snapshot.py`, `src/sealed_snapshot.py`, `src/enrich_subtitles.py`, `src/market_report.py`) may not import `src/main.py`. Enforced by AST checks in `tests/test_invariants.py`.
- **Zero `#` comments & zero suppressions:** Enforced by `tests/test_invariants.py` across `src/`, `tests/`, and `scripts/` using Python's `tokenize` module for `#` comments and regex scanning for suppression directives (`# noqa`, `# type: ignore`, `pyright: ignore`, `pylint: disable`).
- **Environment loading (`src/__init__.py`):** `src/__init__.py` loads the anchored repo-root `.env` (`Path(__file__).resolve().parent.parent / ".env"`) before any submodule imports, so `.env`-configured keys, `LORCANA_DB_PATH`, and `RAPIDAPI_BASE_URL` take effect under `python -m src.*` from any working directory while explicit process environment variables still win (`override=False`).
- **RapidAPI free-tier quota & pagination:** Free RapidAPI quota is 100 requests/day total. Both `/lorcana/episodes/{id}/cards` and `/lorcana/products` return 20 items per page. Full snapshot (`src/snapshot.py`) caps `DAILY_CALL_BUDGET = 95` (for ~20 sets × ~1–2 pages ≈ 30 calls, leaving margin for re-runs) with a 0.5s inter-set courtesy delay. Sealed snapshot (`src/sealed_snapshot.py`) defaults to a 10-call budget (~8 pages / ~140 products with margin) and targeted card snapshot (`src/targeted_snapshot.py`) defaults to 92 calls, both with 15s per-request timeout, 600s hard runtime cap, 0.3s per-request courtesy delay, and abort after 3 consecutive failures.
- **Non-sorted Cardmarket set pagination:** Cardmarket does not reliably sort all sets by card number (for example, Attack of the Vine returns priority cards on pages 1–2). Learned priority pages persisted in `sets.priority_pages` therefore take precedence over card-number page math.
- **Cardmarket price preference:** Card snapshot ingestion prefers `lowest_near_mint_EU_only` over raw `lowest_near_mint` when present (closer to English-only listings), while retaining the raw figure in `lowest_near_mint_raw`.
- **Market report filters & windows:** Tracks `Iconic`, `Enchanted`, `Epic`, `Promo`, and `Legendary` cards plus retail English sealed types (`Booster Box`, `Illumineer's Trove`, `Collector's Set`, `Collection Starter Set`, `Gift Set`, `Gift Box`; starter decks excluded). Excludes cards under €2 (`MIN_PRICE`) and placeholder/junk listings above €10,000 (`MAX_PRICE`). Requires ≥€0.50 (cards) or ≥€1.00 (sealed) and ≥3% move. Seven-day rolling windows cover `[latest-6, latest]` vs `[latest-13, latest-7]` (history began 2026-07-31).
- **Sealed product type rules:** `_SEALED_TYPE_RULES` in `src/api.py` is ordered most-specific first (e.g., `Booster Box Case` before `Booster Box`) and matches both straight (`'`) and curly (`’`) apostrophes.
- **Ravensburger catalog enrichment:** Uses the public official Lorcana app client credentials (matching LorcanaJSON). `card_identifier` follows `"NN/total EN set_num"` or `"NN/P3 EN set_num"` with quest sets `Q1`/`Q2`; the first occurrence per `(set_num, card_num)` wins so base cards are not overwritten by promo variants.
- **FastAPI route ordering & HTML caching:** `/api/sealed/snapshot` must be registered before `/api/sealed/{product_id}` so literal `"snapshot"` is not parsed as an integer `product_id`. `NoCacheHTMLMiddleware` strips `ETag`/`Last-Modified` and sets `no-cache, no-store, must-revalidate` on `/` and `*.html` so JS/CSS cache-busters take effect immediately.

