# Feature Map

Shared user-facing vocabulary for `lorcana-tracker`. `cstack-verify` reads this page first when verifying changes.

## Top-level views & navigation

The single-page web UI (`static/index.html`, `static/app.js`, `static/style.css`) exposes two primary views plus an inline detail/chart view:

1. **Cards tab (`cards`)**
   - **Header & Search bar:** Live search input (debounced) querying `GET /api/search?q=<query>`, plus API availability/status indicator backed by `GET /api/status`.
   - **Sets grid / selector:** Lists Lorcana sets ordered by release date descending (`GET /api/sets`). Selecting a set loads its cards (`GET /api/sets/{set_id}/cards`).
   - **Card detail & Price trend chart:** Displays card metadata (name, subtitle, rarity, set, image), latest Cardmarket / TCGPlayer / PSA 10 prices (`GET /api/cards/{card_id}`), and a Chart.js price history graph across selectable ranges `30d`, `3m`, `6m`, `1y`, `all` (`GET /api/cards/{card_id}/history?range=<range>`).

2. **Sealed tab (`sealed`)**
   - **Type filter & Search:** Filter sealed products by derived `product_type` (e.g. `Booster Box`, `Illumineer's Trove`, `Starter Deck`) and text search (`GET /api/sealed?type=<type>&q=<query>`).
   - **Sealed detail & Price trend chart:** Shows latest Cardmarket lowest, per-country lows (EU/DE/FR/IT), 7d/30d averages, available supply (`GET /api/sealed/{product_id}`), and historical price chart (`GET /api/sealed/{product_id}/history?range=<range>`).

## Backing HTTP endpoints (`src/main.py`)

| Endpoint | Purpose |
|---|---|
| `GET /` | Serves `static/index.html` with `Cache-Control: no-cache, no-store, must-revalidate` |
| `GET /static/*` | Serves static JS/CSS assets |
| `GET /api/status` | Reports `api_available`, `db_path`, `set_count`, `card_count`, `sealed_count` |
| `GET /api/sets` | Lists sets (lazy-populates from RapidAPI within the shared `api_daily_usage` budget only when DB is empty and key is set) |
| `GET /api/sets/{set_id}/cards` | Lists cards with latest attached prices for a set (lazy-populates within the shared `api_daily_usage` budget on cache miss; `404` if missing) |
| `GET /api/cards/{card_id}` | Single card details with latest attached prices and `set_name` (`404` if missing) |
| `GET /api/cards/{card_id}/history` | Card price history grouped by source; `range` validated against `30d\|3m\|6m\|1y\|all` (`422` otherwise) |
| `GET /api/search?q=...` | Case-insensitive card search (`min_length=1`, `422` if empty) |
| `GET /api/snapshot/targeted` | Triggers `src.targeted_snapshot.main(["--budget", ...])` and returns captured logs |
| `GET /api/sealed` | Lists sealed products with optional `type` and `q` filters plus distinct `types` |
| `GET /api/sealed/snapshot` | Triggers `src.sealed_snapshot.main(["--budget", ...])` (registered before `/{product_id}`) |
| `GET /api/sealed/{product_id}` | Single sealed product details with latest prices (`404` if missing) |
| `GET /api/sealed/{product_id}/history` | Sealed product price history grouped by source (`range` validated) |

## CLI jobs

| Command | Purpose |
|---|---|
| `python -m src.main` | Starts FastAPI + Uvicorn web server on port `8000` |
| `python -m src.targeted_snapshot [--dry-run] [--budget N] [--force]` | Budget-aware daily card snapshot prioritising Iconic/Enchanted/Epic/Promo |
| `python -m src.sealed_snapshot [--dry-run] [--budget N] [--force]` | Daily sealed product snapshot |
| `python -m src.snapshot [--sets\|--cards\|--prices]` | Full card snapshot collector |
| `python -m src.market_report [--date YYYY-MM-DD] [--output PATH]` | Generates daily Telegram market mover report (HTML headings + Markdown tables for OpenClaw) |
| `python -m src.enrich_subtitles [--dry-run]` | Enriches card subtitles from the Ravensburger catalog API |

## Automated runtime smoke verification (`verify:runtime`)

Run:

```bash
python scripts/verify_runtime.py
```

What it verifies:
1. Creates an isolated temporary SQLite database via `LORCANA_DB_PATH` (never touches `data/prices.db`), initializes schema, and seeds representative set, card, sealed product, and multi-day snapshot fixtures.
2. Boots the real Uvicorn/FastAPI server on an ephemeral `127.0.0.1` loopback port with `RAPIDAPI_KEY=""` (offline mode).
3. Verifies `GET /` serves HTML with `no-cache` headers and no `ETag`.
4. Verifies `GET /api/status`, `GET /api/sets`, `GET /api/sets/{id}/cards`, `GET /api/cards/{id}`, `GET /api/cards/{id}/history?range=30d`, `GET /api/search?q=...`, `GET /api/sealed`, `GET /api/sealed/{id}`, and `GET /api/sealed/{id}/history?range=all` return exact seeded records.
5. Verifies boundary/validation rejections: `404` for unknown set/card/sealed IDs, `422` for empty search query `?q=` and invalid history `range=invalid`, and verifies `GET /api/sealed/snapshot` routes to the snapshot handler rather than integer `product_id`.
6. Verifies `src.market_report.build_report()` runs end-to-end against the seeded temp DB and outputs the expected mover report (HTML headings and Markdown tables).
7. Shuts down the server cleanly and removes the temporary database directory.

## Interactive T3 Code preview checklist (for UI changes)

When a change touches `static/` or frontend-visible API responses:
1. Boot `LORCANA_DB_PATH=/tmp/lorcana-preview.db python -m src.main` (or seed with a temp DB).
2. Open the local port with `preview_open` (`target: { kind: "environment-port", port: 8000 }`).
3. Call `preview_snapshot` and assert zero console errors and zero page errors.
4. Exercise the changed flow via `preview_act` (search a card, open a set, switch to Sealed tab, toggle a history range).
5. Close the preview tab with `t3_preview_close` and remove `/tmp/lorcana-preview.db`.
