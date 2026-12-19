"""FastAPI app serving the Lorcana price tracker UI and JSON API."""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from . import api as api_mod
from . import database
from . import sealed_snapshot as sealed_snapshot_mod
from . import targeted_snapshot as targeted_snapshot_mod

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("lorcana.main")

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    database.init_db()
    log.info("Database initialized at %s", database.DB_PATH)
    if not api_mod.get_api().available:
        log.warning("RAPIDAPI_KEY not set; running in cached/offline mode.")
    yield


app = FastAPI(title="Lorcana Price Tracker", version="0.1.0", lifespan=lifespan)

class NoCacheHTMLMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.endswith(".html"):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            if "etag" in response.headers:
                del response.headers["etag"]
            if "last-modified" in response.headers:
                del response.headers["last-modified"]
        return response

app.add_middleware(NoCacheHTMLMiddleware)

RANGE_DAYS = {"30d": 30, "3m": 90, "6m": 180, "1y": 365, "all": None}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _attach_prices(card: dict[str, Any]) -> dict[str, Any]:
    prices = database.get_latest_prices(card["id"])
    card["prices"] = {
        src: {
            "price": snap["price"],
            "currency": snap["currency"],
            "date": snap["snapshot_date"],
            "avg_7d": snap.get("avg_7d"),
            "avg_30d": snap.get("avg_30d"),
            "available_items": snap.get("available_items"),
            "lowest_near_mint_raw": snap.get("lowest_near_mint_raw"),
        }
        for src, snap in prices.items()
    }
    return card


def _attach_sealed_prices(product: dict[str, Any]) -> dict[str, Any]:
    prices = database.get_latest_sealed_prices(product["id"])
    product["prices"] = {
        src: {
            "price": snap["price"],
            "currency": snap["currency"],
            "date": snap["snapshot_date"],
            "lowest_EU_only": snap.get("lowest_EU_only"),
            "lowest_DE": snap.get("lowest_DE"),
            "lowest_FR": snap.get("lowest_FR"),
            "lowest_IT": snap.get("lowest_IT"),
            "avg_7d": snap.get("avg_7d"),
            "avg_30d": snap.get("avg_30d"),
            "available_items": snap.get("available_items"),
        }
        for src, snap in prices.items()
    }
    return product


def _lazy_load_with_budget(
    api: api_mod.CardmarketAPI,
    resource_label: str,
    fetch: Callable[[], list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    daily_limit = database.get_daily_api_limit()
    budget = database.SharedDailyBudget(daily_limit, daily_limit=daily_limit)
    if not budget.try_spend(1):
        log.warning(
            "Skipping live RapidAPI fetch for %s: shared daily budget exhausted (%d/%d).",
            resource_label,
            budget.daily_used(),
            budget.daily_limit,
        )
        return []

    first_page_reserved = True
    budget_exhausted = False

    def call_guard() -> bool:
        nonlocal first_page_reserved, budget_exhausted
        if first_page_reserved:
            first_page_reserved = False
            return True
        if budget.try_spend(1):
            return True
        budget_exhausted = True
        return False

    def retry_guard() -> bool:
        nonlocal budget_exhausted
        if budget.try_spend(1):
            return True
        budget_exhausted = True
        return False

    with ExitStack() as stack:
        with_call_guard = getattr(api, "with_call_guard", None)
        if callable(with_call_guard):
            stack.enter_context(with_call_guard(call_guard))
        with_retry_guard = getattr(api, "with_retry_guard", None)
        if callable(with_retry_guard):
            stack.enter_context(with_retry_guard(retry_guard))
        try:
            items = fetch()
        except api_mod.BudgetExhaustedError as e:
            log.warning(
                "Shared daily RapidAPI budget exhausted while fetching %s (%d/%d): %s",
                resource_label,
                budget.daily_used(),
                budget.daily_limit,
                e,
            )
            return []
        except api_mod.APIError as e:
            log.warning("API error fetching %s: %s", resource_label, e)
            return []

    if budget_exhausted:
        log.warning(
            "Shared daily RapidAPI budget reached during %s lazy-load (%d/%d); returning partial results.",
            resource_label,
            budget.daily_used(),
            budget.daily_limit,
        )
    return items


@app.get("/api/sets")
def list_sets() -> dict[str, Any]:
    api = api_mod.get_api()
    sets = database.get_sets()
    if not sets and api.available:
        api_sets = _lazy_load_with_budget(api, "sets", api.get_sets)
        if api_sets:
            for s in api_sets:
                database.upsert_set(s)
            sets = database.get_sets()
    return {"sets": sets, "api_available": api.available}


@app.get("/api/sets/{set_id}/cards")
def set_cards(set_id: int) -> dict[str, Any]:
    s = database.get_set(set_id)
    if not s:
        raise HTTPException(status_code=404, detail="Set not found")
    cards = database.get_cards_in_set(set_id)
    api = api_mod.get_api()
    if not cards and api.available and s.get("cardmarket_id"):
        cm_set_id = s["cardmarket_id"]
        api_cards = _lazy_load_with_budget(
            api,
            f"set {set_id} cards",
            lambda: api.get_cards_in_set(cm_set_id),
        )
        if api_cards:
            for c in api_cards:
                c["set_id"] = set_id
                card_id = database.upsert_card(c)
                database.record_card_prices(card_id, c.get("prices", {}))
            if len(api_cards) > (s.get("card_count") or 0):
                database.update_set_card_count(set_id, len(api_cards))
                s = database.get_set(set_id) or s
            cards = database.get_cards_in_set(set_id)
    cards = [_attach_prices(c) for c in cards]
    return {"set": s, "cards": cards}


@app.get("/api/cards/{card_id}")
def card_detail(card_id: int) -> dict[str, Any]:
    card = database.get_card(card_id)
    if not card:
        raise HTTPException(status_code=404, detail="Card not found")
    card = _attach_prices(card)
    if card.get("set_id"):
        s = database.get_set(card["set_id"])
        card["set_name"] = s["name"] if s else None
    return {"card": card}


@app.get("/api/cards/{card_id}/history")
def card_history(
    card_id: int,
    range: str = Query("30d", pattern="^(30d|3m|6m|1y|all)$"),
    source: str | None = None,
) -> dict[str, Any]:
    card = database.get_card(card_id)
    if not card:
        raise HTTPException(status_code=404, detail="Card not found")
    days = RANGE_DAYS.get(range)
    history = database.get_history(card_id, source=source, days=days)


    series: dict[str, list[dict[str, Any]]] = {}
    for h in history:
        series.setdefault(h["source"], []).append({
            "date": h["snapshot_date"], "price": h["price"], "currency": h["currency"],
            "avg_7d": h.get("avg_7d"), "avg_30d": h.get("avg_30d"),
            "available_items": h.get("available_items"),
        })
    return {"card_id": card_id, "range": range, "series": series}


@app.get("/api/search")
def search(q: str = Query(..., min_length=1)) -> dict[str, Any]:
    cards = database.search_cards(q)
    cards = [_attach_prices(c) for c in cards]
    return {"query": q, "results": cards}


@app.get("/api/status")
def status() -> dict[str, Any]:
    return {
        "api_available": api_mod.get_api().available,
        "db_path": database.DB_PATH,
        "set_count": len(database.get_sets()),
        "card_count": len(database.all_card_ids()),
        "sealed_count": len(database.get_sealed_products()),
    }


@app.get("/api/snapshot/targeted")
def run_targeted_snapshot(
    budget: int = Query(default=targeted_snapshot_mod.DEFAULT_BUDGET, ge=1, le=100),
) -> dict[str, Any]:
    """Run the targeted snapshot job (priority rarities only)."""
    import io

    log_buffer = io.StringIO()
    handler = logging.StreamHandler(log_buffer)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger = logging.getLogger("lorcana.targeted_snapshot")
    logger.addHandler(handler)

    try:
        result = targeted_snapshot_mod.main(["--budget", str(budget)])
        logger.removeHandler(handler)
        return {"status": "ok", "return_code": result, "logs": log_buffer.getvalue()}
    except Exception as e:
        logger.removeHandler(handler)
        return {"status": "error", "error": str(e), "logs": log_buffer.getvalue()}


@app.get("/api/sealed")
def list_sealed_products(
    type: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    """List all sealed products with latest prices attached.

    Optional filters:
      type: product type (e.g. "Booster Box", "Starter Deck")
      q: search query (matches name or set_name)
    """
    products = database.get_sealed_products(product_type=type, query=q)
    products = [_attach_sealed_prices(p) for p in products]
    return {
        "products": products,
        "types": database.get_sealed_product_types(),
        "count": len(products),
    }


@app.get("/api/sealed/snapshot")
def run_sealed_snapshot(
    budget: int = Query(default=sealed_snapshot_mod.DEFAULT_BUDGET, ge=1, le=100),
) -> dict[str, Any]:
    """Run the sealed products snapshot job.

    Budget is the number of API calls allowed. The /lorcana/products endpoint
    is paginated (20 per page, ~15 pages = ~300 products). The default budget
    covers one full run with headroom while keeping combined daily runs <= 100.
    """
    import io

    log_buffer = io.StringIO()
    handler = logging.StreamHandler(log_buffer)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger = logging.getLogger("lorcana.sealed_snapshot")
    logger.addHandler(handler)

    try:
        result = sealed_snapshot_mod.main(["--budget", str(budget)])
        logger.removeHandler(handler)
        return {"status": "ok", "return_code": result, "logs": log_buffer.getvalue()}
    except Exception as e:
        logger.removeHandler(handler)
        return {"status": "error", "error": str(e), "logs": log_buffer.getvalue()}


@app.get("/api/sealed/{product_id}")
def sealed_product_detail(product_id: int) -> dict[str, Any]:
    product = database.get_sealed_product(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Sealed product not found")
    product = _attach_sealed_prices(product)
    return {"product": product}


@app.get("/api/sealed/{product_id}/history")
def sealed_product_history(
    product_id: int,
    range: str = Query("30d", pattern="^(30d|3m|6m|1y|all)$"),
    source: str | None = None,
) -> dict[str, Any]:
    product = database.get_sealed_product(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Sealed product not found")
    days = RANGE_DAYS.get(range)
    history = database.get_sealed_history(product_id, source=source, days=days)

    series: dict[str, list[dict[str, Any]]] = {}
    for h in history:
        series.setdefault(h["source"], []).append({
            "date": h["snapshot_date"],
            "price": h["price"],
            "currency": h["currency"],
            "lowest_EU_only": h.get("lowest_EU_only"),
            "lowest_DE": h.get("lowest_DE"),
            "lowest_FR": h.get("lowest_FR"),
            "lowest_IT": h.get("lowest_IT"),
            "avg_7d": h.get("avg_7d"),
            "avg_30d": h.get("avg_30d"),
            "available_items": h.get("available_items"),
        })
    return {"product_id": product_id, "range": range, "series": series}


def main() -> None:
    import uvicorn
    uvicorn.run("src.main:app", host="0.0.0.0", port=8000, reload=False)


if __name__ == "__main__":
    main()
