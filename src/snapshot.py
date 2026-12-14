"""Daily snapshot job: fetch and store current prices for all Lorcana cards.

Usage:
    python -m src.snapshot            # full run (sets + cards + prices)
    python -m src.snapshot --sets     # only refresh the set list
    python -m src.snapshot --cards    # only refresh card lists (includes prices)
    python -m src.snapshot --prices   # re-snapshot prices for existing cards

Designed to be run via cron once per day. Respects the free-tier quota by
tracking how many API calls it makes and stopping when nearing the limit.
"""

import argparse
import logging
import sys
import time

from . import api as api_mod
from . import database

log = logging.getLogger("lorcana.snapshot")

LORCANA_API_URL = "https://api.lorcana-api.com/cards/all"

DAILY_CALL_BUDGET = 95

PAGE_SIZE = 20

REQUEST_DELAY = 0.3

SET_DELAY = 0.5


class Budget(database.SharedDailyBudget):
    def spend(self, n: int = 1) -> None:
        if not self.try_spend(n):
            raise RuntimeError(
                f"API call budget reached (run: {self.used}/{self.limit}, "
                f"daily: {self.daily_used()}/{self.daily_limit}); stopping."
            )


def refresh_sets(api: api_mod.CardmarketAPI, budget: database.SharedDailyBudget) -> int:
    log.info("Fetching Lorcana sets...")
    if not api.available:
        log.warning("No RAPIDAPI_KEY set; skipping set refresh.")
        return 0

    count = 0
    page = 1
    while True:
        if not budget.try_spend(1):
            log.warning(
                "API call budget exhausted before sets page %d (run: %d/%d, daily: %d/%d).",
                page,
                budget.used,
                budget.limit,
                budget.daily_used(),
                budget.daily_limit,
            )
            break

        params = {"page": page} if page > 1 else None
        try:
            data = api._get("/lorcana/episodes", params=params)
        except api_mod.BudgetExhaustedError as e:
            log.warning("Budget exhausted during sets page %d: %s", page, e)
            break
        except api_mod.APIError as e:
            log.warning("API error fetching sets page %d: %s", page, e)
            break

        if data is None:
            break
        items = data.get("data", []) if isinstance(data, dict) else data
        if not items:
            break

        for it in items:
            if not isinstance(it, dict):
                continue
            database.upsert_set(
                {
                    "cardmarket_id": it.get("id"),
                    "name": it.get("name", ""),
                    "code": it.get("code") or "",
                    "release_date": it.get("released_at") or it.get("release_date"),
                    "card_count": it.get("cards_total") or it.get("cards_printed_total") or 0,
                    "logo": it.get("logo"),
                }
            )
            count += 1

        meta = data.get("meta", {}) if isinstance(data, dict) else {}
        total_pages = meta.get("last_page") or meta.get("total_pages")
        if total_pages and page >= total_pages:
            break
        if len(items) < PAGE_SIZE:
            break

        page += 1
        time.sleep(REQUEST_DELAY)

    log.info("Stored %d sets.", count)
    return count


def refresh_cards_and_prices(
    api: api_mod.CardmarketAPI,
    budget: database.SharedDailyBudget,
    today: str | None = None,
) -> int:
    """Fetch all cards from all sets page-by-page. Prices come inline with card listing."""
    if not api.available:
        log.warning("No RAPIDAPI_KEY set; skipping cards refresh.")
        return 0

    sets = database.get_sets()
    total_cards = 0
    total_snapshots = 0
    snapshot_day = today or database.utc_today()
    budget_exhausted = False

    for s in sets:
        if budget_exhausted:
            break
        cm_id = s.get("cardmarket_id")
        if not cm_id:
            continue
        log.info("Fetching cards for set %s (%s)...", s.get("name"), cm_id)
        page = 1
        while True:
            if not budget.try_spend(1):
                log.warning(
                    "API call budget exhausted before set %s page %d (run: %d/%d, daily: %d/%d).",
                    s.get("name"),
                    page,
                    budget.used,
                    budget.limit,
                    budget.daily_used(),
                    budget.daily_limit,
                )
                budget_exhausted = True
                break

            params = {"page": page} if page > 1 else None
            try:
                data = api._get(f"/lorcana/episodes/{cm_id}/cards", params=params)
            except api_mod.BudgetExhaustedError as e:
                log.warning("Budget exhausted during set %s page %d: %s", s.get("name"), page, e)
                budget_exhausted = True
                break
            except api_mod.APIError as e:
                log.warning("API error for set %s page %d: %s", cm_id, page, e)
                break

            if data is None:
                break
            items = data.get("data", []) if isinstance(data, dict) else data
            if not items:
                break

            for it in items:
                if not isinstance(it, dict):
                    continue
                card = api._normalise_card(it)
                card["set_id"] = s["id"]
                card_id = database.upsert_card(card)
                total_cards += 1
                total_snapshots += database.record_card_prices(
                    card_id, card.get("prices", {}), snapshot_date=snapshot_day
                )

            meta = data.get("meta", {}) if isinstance(data, dict) else {}
            total_pages = meta.get("last_page") or meta.get("total_pages")
            if total_pages and page >= total_pages:
                break
            if len(items) < PAGE_SIZE:
                break

            page += 1
            time.sleep(REQUEST_DELAY)

        if budget_exhausted:
            break
        time.sleep(SET_DELAY)

    log.info("Stored %d cards, %d price snapshots.", total_cards, total_snapshots)
    return total_snapshots


def refresh_prices_only(api: api_mod.CardmarketAPI, budget: database.SharedDailyBudget) -> int:
    """Re-fetch card listings to get fresh prices (same as cards+prices)."""
    return refresh_cards_and_prices(api, budget)


def enrich_card_names() -> int:
    """Enrich card names with subtitles from the free lorcana-api.com.
    e.g. 'Buzz Lightyear' -> 'Buzz Lightyear - Space Ranger'

    Updates the `full_name` and `subtitle` columns on the cards table.
    The `name` column is left as the base character name.
    """

    from .enrich_subtitles import run_enrichment

    log.info("Enriching card names from lorcana-api.com...")
    try:
        run_enrichment(dry_run=False)
        import sqlite3
        conn = sqlite3.connect(database.DB_PATH)
        count = conn.execute(
            "SELECT COUNT(*) FROM cards WHERE full_name IS NOT NULL AND full_name != ''"
        ).fetchone()[0]
        conn.close()
        log.info("Enriched %d card names.", count)
        return count
    except Exception as e:
        log.warning("Card name enrichment failed: %s", e)
        return 0


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Lorcana price snapshot job")
    parser.add_argument("--sets", action="store_true", help="Only refresh sets")
    parser.add_argument("--cards", action="store_true", help="Refresh card lists and prices")
    parser.add_argument("--prices", action="store_true", help="Re-snapshot prices only")
    parser.add_argument(
        "--budget",
        type=int,
        default=DAILY_CALL_BUDGET,
        help=f"Per-run API call budget (default: {DAILY_CALL_BUDGET})",
    )
    parser.add_argument(
        "--daily-limit",
        type=int,
        default=None,
        help="Shared daily RapidAPI ceiling override (defaults to LORCANA_DAILY_API_LIMIT or 100)",
    )
    args = parser.parse_args(argv)
    if args.budget < 0:
        parser.error("--budget must be >= 0")
    if args.daily_limit is not None and args.daily_limit < 0:
        parser.error("--daily-limit must be >= 0")

    database.init_db()
    api = api_mod.get_api()
    if not api.available:
        log.warning("No RAPIDAPI_KEY set; skipping live fetch. Cached data will be used.")
        return 0

    today = database.utc_today()
    budget = Budget(args.budget, daily_limit=args.daily_limit, usage_date=today)
    log.info(
        "Snapshot budget: %d run / %d shared daily (%d already used today)",
        budget.limit,
        budget.daily_limit,
        budget.daily_used(),
    )
    try:
        with api.with_retry_guard(budget.try_spend):
            do_all = not (args.sets or args.cards or args.prices)
            if do_all or args.sets:
                refresh_sets(api, budget)
            if do_all or args.cards or args.prices:
                refresh_cards_and_prices(api, budget, today=today)
        enrich_card_names()
    except RuntimeError as e:
        log.warning("Stopped early: %s", e)
    log.info(
        "Snapshot complete. API calls used: %d / %d (shared daily: %d / %d)",
        budget.used,
        budget.limit,
        budget.daily_used(),
        budget.daily_limit,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
