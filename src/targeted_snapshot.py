"""Targeted daily snapshot: fetch prices for priority rarities (Iconic, Enchanted, Epic, Promo).

Strategy:
1. Refresh set metadata from /lorcana/episodes within the run budget so newly
   released sets and updated card counts are picked up automatically.
2. Phase 1: Fetch priority rarity pages from ALL sets (newest release first) —
   pages containing Enchanted/Iconic/Epic cards (learned pages or card-number
   math) and all pages for Promo sets. Ensures price data for every Iconic,
   Enchanted, Epic, and Promo card across all sets before spending API calls
   on lower rarities.
3. Discovery probe: For released sets still showing card_count=0 with no stored
   cards, probe page 1 (capped per run) so newly listed sets self-heal even if
   /lorcana/episodes omits cards_total.
4. Phase 2: Full fetch remaining pages in newest-released-first order until
   budget or runtime is exhausted.

Price storage:
- Priority rarities (Iconic, Enchanted, Epic, Promo): always stored.
- Secondary rarities (Legendary, Super Rare, Rare, Uncommon, Common, Oversized,
  Quest — matched case-insensitively): stored once Phase 1 covers all priority
  sets.

Usage:
    python -m src.targeted_snapshot
    python -m src.targeted_snapshot --budget 82
    python -m src.targeted_snapshot --dry-run
    python -m src.targeted_snapshot --max-runtime 600
    python -m src.targeted_snapshot --force
"""

import argparse
import logging
import sys
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any

from . import api as api_mod
from . import database

log = logging.getLogger("lorcana.targeted_snapshot")

PRIORITY_RARITIES = {"Iconic", "Enchanted", "Epic", "Promo"}

SECONDARY_RARITIES = {
    "Legendary", "Super_rare", "SUPER RARE", "Rare", "rare",
    "Uncommon", "Common", "Oversized", "Quest",
}

_PRIORITY_RARITIES_NORM = {r.lower().replace("_", " ") for r in PRIORITY_RARITIES}
_SECONDARY_RARITIES_NORM = {r.lower().replace("_", " ") for r in SECONDARY_RARITIES}
_HIGH_PRIORITY_RARITIES_NORM = {"enchanted", "iconic", "epic"}

DEFAULT_BUDGET = 82

CARDS_PER_PAGE = 20

DEFAULT_MAX_RUNTIME = 600

REQUEST_TIMEOUT = 15.0

REQUEST_DELAY = 0.3

MAX_CONSECUTIVE_FAILURES = 3

MAX_EMPTY_SET_PROBES = 2

MAX_PAGES_PER_SET = 100

_store_secondary = False


def _normalize_rarity(rarity: str | None) -> str:
    return (rarity or "").strip().lower().replace("_", " ")


def _is_priority_rarity(rarity: str | None) -> bool:
    return _normalize_rarity(rarity) in _PRIORITY_RARITIES_NORM


def _is_secondary_rarity(rarity: str | None) -> bool:
    return _normalize_rarity(rarity) in _SECONDARY_RARITIES_NORM


class Budget:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def can_spend(self, n: int = 1) -> bool:
        return self.used + n <= self.limit

    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    def spend(self, n: int = 1) -> None:
        self.used += n
        if self.used >= self.limit:
            log.warning("API call budget reached (%d/%d)", self.used, self.limit)

    def try_spend(self, n: int = 1) -> bool:
        if not self.can_spend(n):
            return False
        self.spend(n)
        return True


BudgetLike = Budget | database.SharedDailyBudget


class RuntimeGuard:
    """Tracks elapsed time and signals when the runtime budget is exhausted."""

    def __init__(self, max_seconds: int) -> None:
        self.max_seconds = max_seconds
        self.start_time = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self.start_time

    def expired(self) -> bool:
        return self.elapsed() >= self.max_seconds

    def remaining(self) -> float:
        return max(0.0, self.max_seconds - self.elapsed())


def _store_card_with_prices(
    card: dict[str, Any],
    set_id: int,
    today: str,
    stats: dict[str, int],
    deferred_secondary: list[tuple[int, str, dict[str, Any]]] | None = None,
) -> None:
    """Store card and its price snapshots.

    Always stores prices for PRIORITY_RARITIES (Iconic, Enchanted, Epic, Promo).
    Stores prices for SECONDARY_RARITIES (Legendary and below, case-insensitive)
    once _store_secondary is True, deferring Phase 1 secondary prices until
    all priority sets are covered.
    """
    card["set_id"] = set_id
    card_id = database.upsert_card(card)
    stats["cards_stored"] += 1

    rarity = card.get("rarity") or ""
    is_priority = _is_priority_rarity(rarity)
    is_secondary_rarity = _is_secondary_rarity(rarity)

    if is_priority or (_store_secondary and is_secondary_rarity):
        stats[f"rarity_{rarity}_cards"] = stats.get(f"rarity_{rarity}_cards", 0) + 1
        stats["snapshots_stored"] += database.record_card_prices(
            card_id, card.get("prices", {}), snapshot_date=today
        )
    elif is_secondary_rarity and deferred_secondary is not None:
        deferred_secondary.append((card_id, rarity, card.get("prices", {})))


class PageFetchStatus(Enum):
    """Outcome of fetching a single paginated cards endpoint page."""

    OK = "ok"
    EMPTY = "empty"
    ERROR = "error"


@dataclass(frozen=True)
class PageFetchBatch:
    """Result of fetching a sequence of pages for one set."""

    fetched: list[int]
    empty_from: int | None
    failed_pages: list[int]
    stopped_early: bool

    def covers_target_pages(self, target_pages: list[int]) -> bool:
        """Return True only when all target_pages completed, tolerating trailing empty pages."""
        if not target_pages or self.stopped_early or self.failed_pages or not self.fetched:
            return False
        fetched_set = set(self.fetched)
        max_fetched = max(fetched_set)
        for page in target_pages:
            if page in fetched_set:
                continue
            if self.empty_from is not None and page >= self.empty_from and self.empty_from > max_fetched:
                continue
            return False
        return True


def _extract_meta_last_page(data: Any) -> int | None:
    """Return clamped positive meta.last_page / meta.total_pages when present."""
    meta = data.get("meta") if isinstance(data, dict) else None
    if not isinstance(meta, dict):
        return None
    raw_last = meta.get("last_page") or meta.get("total_pages")
    if isinstance(raw_last, int) and not isinstance(raw_last, bool) and raw_last >= 1:
        return min(raw_last, MAX_PAGES_PER_SET)
    return None


def _record_empty_from(empty_from_by_set: dict[int, int], set_id: int, empty_from: int | None) -> None:
    """Record the earliest observed empty page boundary for a set."""
    if empty_from is None:
        return
    previous = empty_from_by_set.get(set_id)
    empty_from_by_set[set_id] = empty_from if previous is None else min(previous, empty_from)


def _extract_api_card_count(data: Any, page: int, item_count: int) -> int:
    """Infer a safe lower-bound card count from a paginated cards response.

    Uses only established pagination keys (meta.last_page / meta.total_pages)
    capped at MAX_PAGES_PER_SET, or page-1 item count when total_pages is absent.
    """
    total_pages = _extract_meta_last_page(data)
    if total_pages is not None and total_pages > 1:
        return (total_pages - 1) * CARDS_PER_PAGE + 1
    if page == 1 and item_count > 0:
        return min(item_count, MAX_PAGES_PER_SET * CARDS_PER_PAGE)
    return 0


def _fetch_single_page(
    api: api_mod.CardmarketAPI,
    cm_id: int,
    page: int,
    set_id: int,
    today: str,
    stats: dict[str, int],
    deferred_secondary: list[tuple[int, str, dict[str, Any]]] | None = None,
) -> tuple[PageFetchStatus, int | None]:
    """Fetch a single page and store cards/prices.

    Returns (status, observed_last_page) distinguishing populated pages, valid
    empty pages, and fetch errors.
    """
    params = {"page": page} if page > 1 else None

    try:
        data = api._get(f"/lorcana/episodes/{cm_id}/cards", params=params)
    except api_mod.BudgetExhaustedError:
        raise
    except api_mod.APIError as e:
        log.warning("API error on set cm_id=%d page %d: %s", cm_id, page, e)
        return (PageFetchStatus.ERROR, None)
    except Exception as e:
        log.warning("Unexpected error on set cm_id=%d page %d: %s", cm_id, page, e)
        return (PageFetchStatus.ERROR, None)

    if data is None:
        return (PageFetchStatus.ERROR, None)

    if isinstance(data, dict):
        raw_items = data.get("data")
        if not isinstance(raw_items, list):
            log.warning("Malformed cards payload on set cm_id=%d page %d", cm_id, page)
            return (PageFetchStatus.ERROR, None)
        items = raw_items
    elif isinstance(data, list):
        items = data
    else:
        log.warning("Unexpected payload type on set cm_id=%d page %d", cm_id, page)
        return (PageFetchStatus.ERROR, None)

    observed_last_page = _extract_meta_last_page(data)
    if not items:
        return (PageFetchStatus.EMPTY, observed_last_page)

    page_has_priority = False
    for it in items:
        if not isinstance(it, dict):
            continue
        card = api._normalise_card(it)
        if _is_priority_rarity(card.get("rarity")):
            page_has_priority = True
        _store_card_with_prices(card, set_id, today, stats, deferred_secondary=deferred_secondary)

    if page_has_priority:
        database.record_priority_page(set_id, page)

    inferred_count = _extract_api_card_count(data, page, len(items))
    if inferred_count > 0:
        database.update_set_card_count(set_id, inferred_count)

    return (PageFetchStatus.OK, observed_last_page)


def _fetch_pages(
    api: api_mod.CardmarketAPI,
    cm_id: int,
    pages: list[int],
    budget: BudgetLike,
    set_id: int,
    today: str,
    stats: dict[str, int],
    runtime: RuntimeGuard,
    deferred_secondary: list[tuple[int, str, dict[str, Any]]] | None = None,
) -> PageFetchBatch:
    """Fetch specific pages from a set and store cards/prices.

    Returns a PageFetchBatch recording populated pages, earliest trailing empty
    page boundary, failed pages, and whether execution stopped early.
    """
    fetched: list[int] = []
    failed_pages: list[int] = []
    empty_from: int | None = None
    stopped_early = False
    consecutive_failures = 0

    for page in pages:
        if empty_from is not None and page >= empty_from:
            continue

        if runtime.expired():
            log.warning(
                "Runtime limit (%ds) reached, stopping. elapsed=%.1fs",
                runtime.max_seconds,
                runtime.elapsed(),
            )
            stopped_early = True
            break

        if not budget.try_spend(1):
            log.warning("Budget exhausted before page %d of set cm_id=%d", page, cm_id)
            stopped_early = True
            break

        try:
            status, observed_last_page = _fetch_single_page(
                api,
                cm_id,
                page,
                set_id,
                today,
                stats,
                deferred_secondary=deferred_secondary,
            )
        except api_mod.BudgetExhaustedError as e:
            log.warning("Budget exhausted during retry on set cm_id=%d page %d: %s", cm_id, page, e)
            stopped_early = True
            break

        if status == PageFetchStatus.OK:
            fetched.append(page)
            consecutive_failures = 0
            if observed_last_page is not None and observed_last_page >= page:
                candidate_empty = observed_last_page + 1
                empty_from = candidate_empty if empty_from is None else min(empty_from, candidate_empty)
        elif status == PageFetchStatus.EMPTY:
            consecutive_failures = 0
            empty_from = page if empty_from is None else min(empty_from, page)
            log.info(
                "Reached empty page %d for set cm_id=%d; skipping higher pages",
                page,
                cm_id,
            )
        else:
            failed_pages.append(page)
            consecutive_failures += 1
            log.warning(
                "Failed to fetch page %d for set cm_id=%d (consecutive failures: %d)",
                page,
                cm_id,
                consecutive_failures,
            )
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                log.error(
                    "Too many consecutive failures (%d), aborting set cm_id=%d",
                    consecutive_failures,
                    cm_id,
                )
                stopped_early = True
                break

        time.sleep(REQUEST_DELAY)

    return PageFetchBatch(
        fetched=fetched,
        empty_from=empty_from,
        failed_pages=failed_pages,
        stopped_early=stopped_early,
    )


def _refresh_sets(
    api: api_mod.CardmarketAPI,
    budget: BudgetLike,
    runtime: RuntimeGuard,
    dry_run: bool = False,
) -> int:
    """Refresh set metadata from /lorcana/episodes within the shared run budget."""
    if dry_run:
        existing_sets = database.get_sets()
        est_pages = max(1, (len(existing_sets) + CARDS_PER_PAGE - 1) // CARDS_PER_PAGE)
        pages_to_spend = min(est_pages, budget.remaining())
        if pages_to_spend > 0:
            budget.try_spend(pages_to_spend)
        log.info("[DRY RUN] Would refresh sets (~%d API calls)", pages_to_spend)
        return len(existing_sets)

    upserted = 0
    page = 1
    consecutive_failures = 0
    while True:
        if runtime.expired():
            log.warning("Runtime limit reached during set refresh")
            break
        if not budget.try_spend(1):
            log.warning("Budget exhausted before set refresh page %d", page)
            break

        params = {"page": page} if page > 1 else None
        try:
            data = api._get("/lorcana/episodes", params=params)
        except api_mod.BudgetExhaustedError as e:
            log.warning("Budget exhausted during set refresh page %d: %s", page, e)
            break
        except api_mod.APIError as e:
            log.warning("API error refreshing sets page %d: %s", page, e)
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                break
            time.sleep(REQUEST_DELAY)
            continue
        except Exception as e:
            log.warning("Unexpected error refreshing sets page %d: %s", page, e)
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                break
            time.sleep(REQUEST_DELAY)
            continue

        if data is None:
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                break
            time.sleep(REQUEST_DELAY)
            continue

        items = data.get("data", []) if isinstance(data, dict) else data
        if not items:
            break

        consecutive_failures = 0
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
            upserted += 1

        meta = data.get("meta", {}) if isinstance(data, dict) else {}
        total_pages = meta.get("last_page") or meta.get("total_pages")
        if total_pages and page >= total_pages:
            break
        if len(items) < CARDS_PER_PAGE:
            break

        page += 1
        time.sleep(REQUEST_DELAY)

    log.info("Refreshed %d sets from API (API calls used: %d/%d)", upserted, budget.used, budget.limit)
    return upserted


def _get_effective_card_count(s: dict[str, Any]) -> int:
    """Return the larger of sets.card_count and actual stored card count in SQLite."""
    card_count = int(s.get("card_count") or 0)
    set_id = s.get("id")
    if isinstance(set_id, int):
        db_count = database.get_card_count_in_set(set_id)
        if db_count > card_count:
            return db_count
    return max(0, card_count)


def _is_released(s: dict[str, Any], today: str) -> bool:
    release_date = (s.get("release_date") or "").strip()
    if not release_date:
        return True
    return release_date[:10] <= today


def _set_sort_key(s: dict[str, Any]) -> tuple[str, int]:
    return (str(s.get("release_date") or ""), int(s.get("id") or 0))


def _get_total_pages(card_count: int) -> int:
    """Estimate total pages for a set based on card count, capped at MAX_PAGES_PER_SET."""
    if card_count <= 0:
        return 0
    return min(MAX_PAGES_PER_SET, (card_count + CARDS_PER_PAGE - 1) // CARDS_PER_PAGE)


def _already_snapshotted_today(today: str) -> int:
    """Check if today's snapshot already ran. Returns count of existing snapshots."""
    return database.snapshot_exists(today)


def _get_priority_pages(s: dict[str, Any]) -> list[int]:
    """Determine which pages to fetch for priority rarities in a set.

    Prefers learned priority pages persisted in sets.priority_pages, then card
    number math from stored priority cards, then all pages for Promo sets or
    unpopulated small sets, and the last 3 pages for unpopulated main sets.
    """
    effective_count = _get_effective_card_count(s)
    total_pages = _get_total_pages(effective_count)
    if total_pages == 0:
        return []

    learned = database.get_learned_priority_pages(s["id"])
    if learned:
        log.info(
            "    Using learned priority pages %s for set %s (id=%d)",
            learned,
            s.get("name", "?"),
            s["id"],
        )
        return list(learned)

    rars = {_normalize_rarity(r) for r in database.get_rarities_in_set(s["id"])}
    has_high_priority = bool(rars & _HIGH_PRIORITY_RARITIES_NORM)

    if has_high_priority:
        priority_card_nums = database.get_priority_card_numbers(s["id"])
        if priority_card_nums:
            min_page = (min(priority_card_nums) - 1) // CARDS_PER_PAGE + 1
            max_page = (max(priority_card_nums) - 1) // CARDS_PER_PAGE + 1
            min_page = max(1, min(min_page, total_pages))
            max_page = min(max_page, total_pages)
            return list(range(min_page, max_page + 1))
        return list(range(max(1, total_pages - 2), total_pages + 1))
    if "promo" in rars:
        return list(range(1, total_pages + 1))
    if not rars or total_pages >= 10:
        log.info(
            "    Set %s (id=%d): fetching tail priority pages for %d-page set",
            s.get("name", "?"),
            s["id"],
            total_pages,
        )
        return list(range(max(1, total_pages - 2), total_pages + 1))
    return []


def _get_remaining_pages(
    s: dict[str, Any],
    already_done: set[int],
    empty_from: int | None = None,
) -> list[int]:
    """Get pages not yet fetched for a set in ascending page order."""
    total_pages = _get_total_pages(_get_effective_card_count(s))
    if empty_from is not None:
        total_pages = min(total_pages, max(0, empty_from - 1))
    if total_pages == 0:
        return []
    all_pages = set(range(1, total_pages + 1))
    return sorted(all_pages - already_done)


def main(argv=None) -> int:
    global _store_secondary

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Targeted Lorcana price snapshot (priority rarities)")
    parser.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help="API call budget")
    parser.add_argument(
        "--daily-limit",
        type=int,
        default=None,
        help="Shared daily RapidAPI ceiling override (defaults to LORCANA_DAILY_API_LIMIT or 100)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print plan without making API calls")
    parser.add_argument(
        "--max-runtime",
        type=int,
        default=DEFAULT_MAX_RUNTIME,
        help=f"Hard runtime limit in seconds (default: {DEFAULT_MAX_RUNTIME})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Run even if snapshots already exist for today",
    )
    args = parser.parse_args(argv)
    if args.budget < 0:
        parser.error("--budget must be >= 0")
    if args.daily_limit is not None and args.daily_limit < 0:
        parser.error("--daily-limit must be >= 0")

    database.init_db()
    api = api_mod.get_api()
    if not api.available:
        log.warning("No RAPIDAPI_KEY set; skipping.")
        return 0

    today = database.utc_today()

    existing = _already_snapshotted_today(today)
    if existing > 0 and not args.force:
        log.info("Today's snapshot already has %d records. Use --force to re-run. Skipping.", existing)
        return 0

    _store_secondary = False
    budget = database.SharedDailyBudget(
        args.budget,
        daily_limit=args.daily_limit,
        usage_date=today,
        persist=not args.dry_run,
    )
    runtime = RuntimeGuard(args.max_runtime)
    stats: dict[str, int] = {"cards_stored": 0, "snapshots_stored": 0}

    try:
        api.client = api_mod.httpx.Client(timeout=REQUEST_TIMEOUT)
    except Exception:
        pass

    log.info("=== Targeted Snapshot for %s ===", today)
    log.info(
        "Budget: %d run / %d shared daily (%d already used today) | Max runtime: %ds | Request timeout: %.0fs",
        budget.limit,
        budget.daily_limit,
        budget.daily_used(),
        args.max_runtime,
        REQUEST_TIMEOUT,
    )
    log.info("Priority rarities: %s", ", ".join(sorted(PRIORITY_RARITIES)))
    log.info("Secondary rarities: %s", ", ".join(sorted(SECONDARY_RARITIES)))

    retry_guard = None if args.dry_run else budget.try_spend
    with api.with_retry_guard(retry_guard):
        log.info("\n--- Step 0: Refreshing sets metadata ---")
        _refresh_sets(api, budget, runtime, dry_run=args.dry_run)

        ordered_sets = sorted(database.get_sets(), key=_set_sort_key, reverse=True)
        priority_target_sets: set[int] = set()

        for s in ordered_sets:
            sid = s["id"]
            rars = {_normalize_rarity(r) for r in database.get_rarities_in_set(sid)}
            effective_count = _get_effective_card_count(s)
            total_pages = _get_total_pages(effective_count)
            if effective_count > 0 and (
                bool(rars & _PRIORITY_RARITIES_NORM) or total_pages >= 10 or not rars
            ):
                priority_target_sets.add(sid)

        log.info("Sets ordered newest-first (%d total); priority target sets: %s",
                 len(ordered_sets), sorted(priority_target_sets))

        pages_fetched_by_set: dict[int, set[int]] = {}
        empty_from_by_set: dict[int, int] = {}
        deferred_secondary: list[tuple[int, str, dict[str, Any]]] = []

        log.info("\n--- Phase 1: Priority rarity pages from ALL sets (newest first) ---")
        phase1_covered: set[int] = set()

        for s in ordered_sets:
            if runtime.expired():
                log.warning("Runtime limit reached during Phase 1")
                break
            if not budget.can_spend(1):
                log.warning("Budget exhausted during Phase 1")
                break

            sid = s["id"]
            target_pages = _get_priority_pages(s)
            if not target_pages:
                log.info(
                    "  Set %s (id=%d): no priority pages to fetch (effective_card_count=%d)",
                    s["name"],
                    sid,
                    _get_effective_card_count(s),
                )
                continue

            cm_id = s["cardmarket_id"]
            log.info(
                "  Set %s (id=%d, cm_id=%d): fetching priority pages %s",
                s["name"],
                sid,
                cm_id,
                target_pages,
            )

            if args.dry_run:
                affordable = target_pages[: budget.remaining()]
                if affordable and budget.try_spend(len(affordable)):
                    pages_fetched_by_set[sid] = set(affordable)
                    if len(affordable) == len(target_pages):
                        phase1_covered.add(sid)
                continue

            batch = _fetch_pages(
                api,
                cm_id,
                target_pages,
                budget,
                sid,
                today,
                stats,
                runtime,
                deferred_secondary=deferred_secondary,
            )
            pages_fetched_by_set[sid] = set(batch.fetched)
            _record_empty_from(empty_from_by_set, sid, batch.empty_from)
            if batch.covers_target_pages(target_pages):
                phase1_covered.add(sid)
            log.info(
                "    Got %d/%d pages from %s (covered=%s)",
                len(batch.fetched),
                len(target_pages),
                s["name"],
                sid in phase1_covered,
            )

        log.info(
            "Phase 1 complete. API calls used: %d/%d (shared daily: %d/%d) | Budget remaining: %d | Runtime: %.1fs",
            budget.used,
            budget.limit,
            budget.daily_used(),
            budget.daily_limit,
            budget.remaining(),
            runtime.elapsed(),
        )

        all_priorities_covered = priority_target_sets.issubset(phase1_covered)
        if all_priorities_covered:
            log.info("All priority rarities covered across all sets. Secondary rarity pricing enabled.")
            _store_secondary = True
            for card_id, rarity, prices in deferred_secondary:
                stats[f"rarity_{rarity}_cards"] = stats.get(f"rarity_{rarity}_cards", 0) + 1
                stats["snapshots_stored"] += database.record_card_prices(
                    card_id, prices, snapshot_date=today
                )
        else:
            uncovered = priority_target_sets - phase1_covered
            log.warning(
                "Not all priority sets covered (missing: %s). Secondary pricing disabled.",
                sorted(uncovered),
            )
            _store_secondary = False

        probes_done = 0
        for idx, s in enumerate(ordered_sets):
            if probes_done >= MAX_EMPTY_SET_PROBES or runtime.expired() or not budget.can_spend(1):
                break
            if _get_effective_card_count(s) > 0 or not _is_released(s, today):
                continue
            sid = s["id"]
            cm_id = s["cardmarket_id"]
            if not cm_id:
                continue
            log.info("  Probing released empty set %s (id=%d, cm_id=%d) page 1", s["name"], sid, cm_id)
            probes_done += 1
            if args.dry_run:
                if not budget.try_spend(1):
                    break
                continue
            batch = _fetch_pages(api, cm_id, [1], budget, sid, today, stats, runtime)
            _record_empty_from(empty_from_by_set, sid, batch.empty_from)
            if batch.fetched:
                pages_fetched_by_set[sid] = pages_fetched_by_set.get(sid, set()) | set(batch.fetched)
                refreshed = database.get_set(sid)
                if refreshed:
                    ordered_sets[idx] = refreshed

        log.info("\n--- Phase 2: Remaining pages in newest-released-first order ---")
        for s in ordered_sets:
            if runtime.expired() or not budget.can_spend(1):
                log.warning("Budget/runtime exhausted, stopping Phase 2")
                break

            sid = s["id"]
            already_done = pages_fetched_by_set.get(sid, set())
            remaining = _get_remaining_pages(
                s,
                already_done,
                empty_from=empty_from_by_set.get(sid),
            )
            if not remaining:
                continue

            cm_id = s["cardmarket_id"]
            affordable = remaining[: budget.remaining()]
            if not affordable:
                continue

            log.info(
                "  Set %s (id=%d): %d remaining pages, fetching %d (budget: %d left, runtime: %.0fs left)",
                s["name"],
                sid,
                len(remaining),
                len(affordable),
                budget.remaining(),
                runtime.remaining(),
            )

            if args.dry_run:
                if budget.try_spend(len(affordable)):
                    pages_fetched_by_set[sid] = pages_fetched_by_set.get(sid, set()) | set(affordable)
                continue

            batch = _fetch_pages(api, cm_id, affordable, budget, sid, today, stats, runtime)
            pages_fetched_by_set[sid] = pages_fetched_by_set.get(sid, set()) | set(batch.fetched)
            _record_empty_from(empty_from_by_set, sid, batch.empty_from)
            log.info("    Got %d/%d pages from %s", len(batch.fetched), len(affordable), s["name"])

    log.info(
        "Phase 2 complete. API calls used: %d/%d (shared daily: %d/%d) | Runtime: %.1fs",
        budget.used,
        budget.limit,
        budget.daily_used(),
        budget.daily_limit,
        runtime.elapsed(),
    )

    log.info("\n=== Summary ===")
    log.info(
        "API calls used: %d / %d (shared daily: %d / %d)",
        budget.used,
        budget.limit,
        budget.daily_used(),
        budget.daily_limit,
    )
    log.info("Runtime: %.1fs / %ds", runtime.elapsed(), args.max_runtime)
    log.info("Cards stored: %d", stats["cards_stored"])
    log.info("Price snapshots stored: %d", stats["snapshots_stored"])
    log.info("Secondary rarity pricing: %s", "ENABLED" if _store_secondary else "DISABLED")
    for key in sorted(k for k in stats if k.startswith("rarity_") and k.endswith("_cards")):
        rarity_label = key.removeprefix("rarity_").removesuffix("_cards")
        log.info("  %s cards with prices: %d", rarity_label, stats[key])

    if not args.dry_run and not runtime.expired():
        log.info("\nEnriching card names from lorcana-api.com...")
        try:
            from .snapshot import enrich_card_names

            enriched = enrich_card_names()
            log.info("Enriched %d card names.", enriched)
        except Exception as e:
            log.warning("Card name enrichment failed: %s", e)

    return 0


if __name__ == "__main__":
    sys.exit(main())
