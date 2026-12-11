# Decisions

Settled architecture and process decisions for `lorcana-tracker`. Changes that contradict an entry here must update or supersede it explicitly.

## 2026-12-11 — Adopted cstack software factory

- **Failure definition (`REVIEW.md`):** Wrong/stale prices or movers vs Cardmarket/TCGPlayer, junk listings leaking into reports, broken pagination blowing the 100 req/day RapidAPI budget, or SQLite migrations losing snapshot history.
- **Holdout directory:** `holdout/` guarded by `.github/workflows/cstack-holdout.yml` and classified Tier D in `.github/cstack/tier-map.json`.
- **Tier map & claims:** Authoritative path tiers and domain-review `claims` live in `.github/cstack/tier-map.json` (enforced by `.github/workflows/cstack-tier.yml`).
- **Production story:** Local FastAPI app (`python -m src.main`, `http://localhost:8000`) plus daily scheduled snapshot and market-report runs on the home NUC (`home-server`). There is no public hosted web server or automated error stream; CI smoke checks and the daily market report output act as the late oracle.
- **Branch protection:** Deferred until after the onboarding commit is pushed to `master`, so solo-owner protection with required checks (`CI`, `Holdout paths unchanged`, `tier-floor`) and `enforce_admins: true` does not block the initial push.
- **Deterministic code-quality guardrails:** Existing codebase with no linter, typechecker, tests, or `verify:runtime` yet. Deferred to a dedicated `cstack-harden` PR rather than dumping lint/test churn into the onboarding commit.
