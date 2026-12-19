"""RapidAPI client for cardmarket-api-tcg (Disney Lorcana prices).

Confirmed endpoints (tested 2026-06-27):
  GET /lorcana/episodes                        -> {"data": [...sets...]}
  GET /lorcana/episodes/{id}/cards             -> {"data": [...cards with prices...]}
  GET /lorcana/episodes/{id}/cards?page=2      -> pagination
  GET /lorcana/cards/{id}                      -> single card detail (rate-limited)

Cards come with prices inline in the episode cards listing. The card detail
endpoint may provide more data but is heavily rate-limited on the free tier.
"""

import logging
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import httpx

log = logging.getLogger("lorcana.api")

BASE_URL = os.environ.get(
    "RAPIDAPI_BASE_URL", "https://cardmarket-api-tcg.p.rapidapi.com"
)
DEFAULT_HOST = os.environ.get("RAPIDAPI_HOST", "cardmarket-api-tcg.p.rapidapi.com")
DEFAULT_TIMEOUT = 30.0
TIMEOUT = DEFAULT_TIMEOUT


class APIError(RuntimeError):
    pass


class BudgetExhaustedError(APIError):
    pass


_RETRY_GUARDS: ContextVar[dict[int, Callable[[], bool] | None] | None] = ContextVar(
    "lorcana_api_retry_guards", default=None
)
_CALL_GUARDS: ContextVar[dict[int, Callable[[], bool] | None] | None] = ContextVar(
    "lorcana_api_call_guards", default=None
)


class CardmarketAPI:
    def __init__(
        self,
        timeout: float = DEFAULT_TIMEOUT,
        retry_guard: Callable[[], bool] | None = None,
        call_guard: Callable[[], bool] | None = None,
    ) -> None:
        self.key = os.environ.get("RAPIDAPI_KEY", "").strip()
        self.host = os.environ.get("RAPIDAPI_HOST", DEFAULT_HOST).strip()
        self.client = httpx.Client(timeout=timeout)
        self._timeout = timeout
        self._retry_guard = retry_guard
        self._call_guard = call_guard

    @property
    def retry_guard(self) -> Callable[[], bool] | None:
        scoped = _RETRY_GUARDS.get()
        if scoped is not None and id(self) in scoped:
            return scoped[id(self)]
        return getattr(self, "_retry_guard", None)

    @retry_guard.setter
    def retry_guard(self, guard: Callable[[], bool] | None) -> None:
        self._retry_guard = guard

    @contextmanager
    def with_retry_guard(self, guard: Callable[[], bool] | None) -> Iterator[None]:
        """Temporarily bind a thread-safe budget check invoked before HTTP 429 retries."""
        current = _RETRY_GUARDS.get()
        updated = {} if current is None else dict(current)
        updated[id(self)] = guard
        token = _RETRY_GUARDS.set(updated)
        try:
            yield
        finally:
            _RETRY_GUARDS.reset(token)

    @property
    def call_guard(self) -> Callable[[], bool] | None:
        scoped = _CALL_GUARDS.get()
        if scoped is not None and id(self) in scoped:
            return scoped[id(self)]
        return getattr(self, "_call_guard", None)

    @call_guard.setter
    def call_guard(self, guard: Callable[[], bool] | None) -> None:
        self._call_guard = guard

    @contextmanager
    def with_call_guard(self, guard: Callable[[], bool] | None) -> Iterator[None]:
        """Temporarily bind a thread-safe budget check invoked before paginated get_sets/get_cards_in_set requests."""
        current = _CALL_GUARDS.get()
        updated = {} if current is None else dict(current)
        updated[id(self)] = guard
        token = _CALL_GUARDS.set(updated)
        try:
            yield
        finally:
            _CALL_GUARDS.reset(token)

    def _consume_call_guard(self, label: str) -> bool:
        guard = self.call_guard
        if guard is not None and not guard():
            log.warning("API call budget exhausted before %s", label)
            return False
        return True

    @property
    def available(self) -> bool:
        return bool(self.key)

    def _headers(self) -> dict[str, str]:
        return {
            "X-RapidAPI-Key": self.key,
            "X-RapidAPI-Host": self.host,
            "Accept": "application/json",
        }

    def _get(self, path: str, params: dict | None = None) -> dict | None:
        """Make a GET request, return parsed JSON or None."""
        if not self.available:
            log.warning("No RAPIDAPI_KEY set; skipping API call.")
            return None
        url = f"{BASE_URL}{path}"
        try:
            r = self.client.get(url, headers=self._headers(), params=params)
        except httpx.HTTPError as e:
            log.warning("Request error %s: %s", path, e)
            return None

        if r.status_code == 200:
            return r.json()
        elif r.status_code == 429:
            retry_guard = getattr(self, "retry_guard", None)
            if retry_guard is not None and not retry_guard():
                raise BudgetExhaustedError("daily RapidAPI call budget reached before 429 retry")
            log.warning("Rate limited by RapidAPI (429), waiting 60s...")
            time.sleep(60)
            try:
                r = self.client.get(url, headers=self._headers(), params=params)
            except httpx.HTTPError as e:
                log.warning("Retry failed: %s", e)
                return None
            if r.status_code == 200:
                return r.json()
            elif r.status_code == 429:
                raise APIError("rate limited (429) after retry")
            else:
                log.warning("API %s -> %d: %s", path, r.status_code, r.text[:200])
                return None
        else:
            log.warning("API %s -> %d: %s", path, r.status_code, r.text[:200])
            return None

    def get_sets(self) -> list[dict[str, Any]]:
        """Fetch all Lorcana sets/episodes, handling pagination."""
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            if not self._consume_call_guard(f"sets page {page}"):
                break
            if page > 1:
                time.sleep(0.3)
            params = {"page": page} if page > 1 else None
            try:
                data = self._get("/lorcana/episodes", params=params)
            except BudgetExhaustedError as e:
                log.warning("API call budget exhausted during sets page %d: %s", page, e)
                break
            if data is None:
                break
            items = data.get("data", []) if isinstance(data, dict) else data
            if not items:
                break
            for it in items:
                if not isinstance(it, dict):
                    continue
                out.append({
                    "cardmarket_id": it.get("id"),
                    "name": it.get("name", ""),
                    "code": it.get("code") or "",
                    "release_date": it.get("released_at") or it.get("release_date"),
                    "card_count": it.get("cards_total") or it.get("cards_printed_total") or 0,
                    "logo": it.get("logo"),
                })
            meta = data.get("meta", {}) if isinstance(data, dict) else {}
            total_pages = meta.get("last_page") or meta.get("total_pages")
            if total_pages and page >= total_pages:
                break
            if len(items) < 20:
                break
            page += 1
        return out

    def get_cards_in_set(self, set_id: int) -> list[dict[str, Any]]:
        """Fetch all cards in a set, handling pagination.

        Returns normalised card dicts with prices inline.
        """
        all_cards: list[dict[str, Any]] = []
        page = 1
        while True:
            if not self._consume_call_guard(f"set {set_id} cards page {page}"):
                break
            if page > 1:
                time.sleep(0.3)
            params = {"page": page} if page > 1 else None
            try:
                data = self._get(f"/lorcana/episodes/{set_id}/cards", params=params)
            except BudgetExhaustedError as e:
                log.warning(
                    "API call budget exhausted during set %s cards page %d: %s",
                    set_id,
                    page,
                    e,
                )
                break
            if data is None:
                break
            items = data.get("data", []) if isinstance(data, dict) else data
            if not items:
                break
            for it in items:
                if not isinstance(it, dict):
                    continue
                card = self._normalise_card(it)
                all_cards.append(card)
            meta = data.get("meta", {}) if isinstance(data, dict) else {}
            total_pages = meta.get("last_page") or meta.get("total_pages")
            if total_pages and page >= total_pages:
                break
            if len(items) < 20:
                break
            page += 1

        return all_cards

    def _normalise_card(self, it: dict[str, Any]) -> dict[str, Any]:
        """Normalise a card dict from the API response."""
        prices = it.get("prices") or {}
        cm_prices = prices.get("cardmarket") or {}

        psa10_price = None
        graded = cm_prices.get("graded", [])
        if isinstance(graded, list):
            for g in graded:
                if isinstance(g, dict):
                    grade = g.get("grade") or g.get("label") or ""
                    if "10" in str(grade) and "PSA" in str(g.get("company", "PSA")).upper():
                        psa10_price = g.get("price") or g.get("lowest")
                        break
                elif isinstance(g, dict) and g.get("psa10"):
                    psa10_price = g["psa10"]
        elif isinstance(graded, dict):
            psa = graded.get("psa", {})
            psa10_price = psa.get("psa10") or psa.get("10") or psa.get("price")

        return {
            "cardmarket_id": it.get("id"),
            "name": it.get("name", ""),
            "card_number": it.get("card_number"),
            "rarity": it.get("rarity"),
            "image_url": it.get("image") or it.get("image_url"),
            "set_name": it.get("episode", {}).get("name") if isinstance(it.get("episode"), dict) else None,
            "prices": {
                "cardmarket": {
                    "currency": cm_prices.get("currency", "EUR"),
                    "lowest_near_mint": cm_prices.get("lowest_near_mint"),
                    "lowest_near_mint_EU_only": cm_prices.get("lowest_near_mint_EU_only"),
                    "7d_average": cm_prices.get("7d_average"),
                    "30d_average": cm_prices.get("30d_average"),
                    "available_items": cm_prices.get("available_items"),
                },
                "tcgplayer": self._extract_tcgplayer(prices),
                "psa10": {"currency": cm_prices.get("currency", "EUR"), "price": psa10_price} if psa10_price else None,
            },
        }

    def _extract_tcgplayer(self, prices: dict[str, Any]) -> dict[str, Any] | None:
        """Extract TCGPlayer price data if available."""
        tp = prices.get("tcg_player") or prices.get("tcgplayer")
        if isinstance(tp, dict) and tp:
            return {
                "currency": tp.get("currency", "USD"),
                "market_price": tp.get("market_price") or tp.get("market") or tp.get("price"),
            }
        return None

    def get_card_detail(self, card_id: int) -> dict[str, Any] | None:
        """Fetch single card detail (rate-limited, use sparingly)."""
        data = self._get(f"/lorcana/cards/{card_id}")
        if data is None:
            return None
        return self._normalise_card(data)

    def get_sealed_products(self) -> list[dict[str, Any]]:
        """Fetch all Lorcana sealed products, handling pagination.

        Returns normalised sealed-product dicts with prices inline.
        Each page returns 20 products (299 products / 15 pages observed 2026-12-13).
        """
        all_products: list[dict[str, Any]] = []
        page = 1
        while True:
            params = {"page": page} if page > 1 else None
            data = self._get("/lorcana/products", params=params)
            if data is None:
                break
            items = data.get("data", []) if isinstance(data, dict) else data
            if not items:
                break
            for it in items:
                if not isinstance(it, dict):
                    continue
                all_products.append(self._normalise_sealed_product(it))
            if len(items) < 20:
                break
            page += 1
            time.sleep(0.3)
        return all_products

    def _normalise_sealed_product(self, it: dict[str, Any]) -> dict[str, Any]:
        """Normalise a sealed product dict from the API response."""
        prices = it.get("prices") or {}
        cm_prices = prices.get("cardmarket") or {}
        links = it.get("links") or {}
        episode = it.get("episode") or {}

        return {
            "cardmarket_id": it.get("cardmarket_id") or it.get("id"),
            "name": it.get("name", ""),
            "slug": it.get("slug"),
            "product_type": _derive_sealed_product_type(it.get("name", "")),
            "set_name": episode.get("name") if isinstance(episode, dict) else None,
            "image_url": it.get("image") or it.get("image_url"),
            "tcggo_url": it.get("tcggo_url"),
            "cardmarket_url": links.get("cardmarket"),
            "prices": {
                "cardmarket": {
                    "currency": cm_prices.get("currency", "EUR"),
                    "lowest": cm_prices.get("lowest"),
                    "lowest_EU_only": cm_prices.get("lowest_EU_only"),
                    "lowest_DE": cm_prices.get("lowest_DE"),
                    "lowest_FR": cm_prices.get("lowest_FR"),
                    "lowest_IT": cm_prices.get("lowest_IT"),
                    "30d_average": cm_prices.get("30d_average"),
                    "7d_average": cm_prices.get("7d_average"),
                    "available_items": cm_prices.get("available_items"),
                },
            },
        }


_api: CardmarketAPI | None = None


def get_api() -> CardmarketAPI:
    global _api
    if _api is None:
        _api = CardmarketAPI()
    return _api


_APH = "['\u2019]"
_SEALED_TYPE_RULES: list[tuple] = [
    (r"\bsimplified chinese (?:slim )?booster box\b", "Simplified Chinese Booster Box"),
    (r"\bjapanese booster box\b", "Japanese Booster Box"),
    (r"\bbooster box case\b", "Booster Box Case"),
    (r"\bbooster box\b", "Booster Box"),
    (r"\bsleeved booster\b", "Sleeved Booster"),
    (r"\bparticipation booster\b", "Participation Booster"),
    (r"\bevent prize booster\b", "Event Prize Booster"),
    (r"\bspecial promotion pack\b", "Special Promotion Pack"),
    (r"\bprerelease box\b", "Prerelease Box"),
    (r"\bprerelease pack\b", "Prerelease Pack"),
    (r"\bcollection starter set\b", "Collection Starter Set"),
    (rf"\bcollector{_APH}s set\b", "Collector's Set"),
    (r"\bgift box\b", "Gift Box"),
    (r"\bgift set\b", "Gift Set"),
    (r"\billustrated starter deck\b", "Starter Deck"),
    (rf"\bvictor{_APH}s pack\b", "Starter Deck"),
    (r"\bcollector set\b", "Collector's Set"),
    (r"\b(?:2[- ]player )?starter set\b", "Starter Deck"),
    (r"\b3 starter deck set\b", "3 Starter Deck Set"),
    (r"\b2 starter deck set\b", "2 Starter Deck Set"),
    (r"\bstarter deck display\b", "Starter Deck Display"),
    (r"\bstarter deck\b", "Starter Deck"),
    (r"\billuminee.*trove\b", "Illumineer's Trove"),
    (r"\bbooster pack\b", "Booster Pack"),
    (r"\bbooster\b", "Booster Pack"),
    (r"\bdeck\b", "Starter Deck"),
]


def _derive_sealed_product_type(name: str) -> str:
    """Derive a product type from a sealed product name.

    Returns the most specific matching type, or 'Other' if nothing matches.
    """
    import re

    if not name:
        return "Other"
    lower = name.lower()
    for pattern, ptype in _SEALED_TYPE_RULES:
        if re.search(pattern, lower):
            return ptype
    return "Other"
