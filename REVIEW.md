# Reviewing this repository

The reviewer reads this before the diff. `CLAUDE.md` says how to write code here.
This file says how to judge it. Keep it short: every line is read on every review.

## What failure looks like

Prices, movers, or trends disagree with the Cardmarket/TCGPlayer source data or corrupt historical SQLite snapshots — including wrong or stale card/sealed prices, junk listings (>€10k) leaking into market reports, broken pagination or rarity prioritisation exhausting the 100 req/day RapidAPI budget, or SQLite schema migrations losing snapshot history.

## Check these first

- High-consequence paths: `src/database.py` (schema, migrations, snapshot writes), `src/market_report.py` (mover calculations, noise filters, sealed filtering), `src/api.py`, `src/snapshot.py`, `src/targeted_snapshot.py`, `src/sealed_snapshot.py` (API pagination, timeouts, 100 req/day budget guards), `requirements.txt`, and factory/CI files (`.github/`, `CODEOWNERS`, `REVIEW.md`, `docs/known-issues.md`, `docs/review-log.md`, `holdout/`).
- Product claims and their sources: card and sealed prices come from `cardmarket-api-tcg` via RapidAPI (`src/api.py`); card subtitles come from the Ravensburger catalog API (`src/enrich_subtitles.py`); daily/weekly movers and all-time lows are computed from SQLite snapshots in `src/market_report.py`.
- Quiet invariants a plausible diff can break: additive-only SQLite migrations (never drop tables/columns containing snapshot history), `MIN_PRICE`/`MAX_PRICE` junk-listing filters in `src/market_report.py`, daily RapidAPI `Budget` enforcement and idempotent per-day snapshot writes, and pagination logic for sets whose API pages are not number-sorted.

## Skip

- Generated files, lockfiles and vendored code.
- Style and formatting `ruff` already checks.
- Local SQLite database files under `data/` (gitignored) and third-party CDN libraries referenced by `static/index.html`.

## Nits

Report at most two. A third is a follow-up, not a finding, and it costs the writer a
commit and another round.

## Evidence

Every finding names a file and a line, the inputs or state, and the wrong output.
"This could be a problem" is not a finding. "With an empty list, `formatTotal`
returns `NaN` at `src/total.ts:42`" is a finding.

## Document drift

Flag any change that contradicts a settled entry in `docs/decisions.md`, or makes
a claim in `CLAUDE.md`, this file, or the tier map false. A stale instruction is
read as true by the next review.

## The summary

Start with the count: "3 findings, 1 blocker." When there is nothing to fix, say so
plainly and name what you checked: "No findings. I checked the criteria, the
protected paths, and the test changes."

## When this file is wrong

If the same comment comes back twice and a line here could have prevented it, add
the line. That is how the reviewer learns this project without a prompt rewrite.
