"""Tests for shared SQLite daily RapidAPI budget enforcement on FastAPI lazy-load endpoints."""

import concurrent.futures
import logging
import pathlib
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from src import api as api_mod
from src import database, sealed_snapshot
from src import main as main_mod


def _make_raw_card(cm_id: int, name: str, card_number: str, rarity: str = "Rare") -> dict[str, Any]:
    return {
        "id": cm_id,
        "name": name,
        "card_number": card_number,
        "rarity": rarity,
        "prices": {
            "cardmarket": {
                "currency": "EUR",
                "lowest_near_mint": 4.5,
                "lowest_near_mint_EU_only": 5.25,
                "7d_average": 5.0,
                "30d_average": 4.8,
                "available_items": 12,
            }
        },
    }


def _make_raw_set(cm_id: int, name: str, code: str, release_date: str = "2026-10-01") -> dict[str, Any]:
    return {
        "id": cm_id,
        "name": name,
        "code": code,
        "released_at": release_date,
        "cards_total": 40,
    }


def test_get_sets_lazy_load_reserves_shared_daily_budget_and_caches(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "sets_lazy.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-19")
    monkeypatch.delenv(database.DAILY_API_LIMIT_ENV, raising=False)
    monkeypatch.setattr(api_mod.time, "sleep", lambda _s: None)

    calls: list[tuple[str, dict[str, Any] | None]] = []

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            calls.append((path, params))
            return {
                "data": [
                    _make_raw_set(101, "The First Chapter", "1TFC", "2023-08-18"),
                    _make_raw_set(102, "Hyperia City", "14HYP", "2026-10-23"),
                ],
                "meta": {"last_page": 1},
            }

    fake_api = FakeAPI()
    monkeypatch.setattr(api_mod, "get_api", lambda: fake_api)

    with TestClient(main_mod.app) as client:
        first = client.get("/api/sets")
        assert first.status_code == 200
        body = first.json()
        assert body["api_available"] is True
        assert len(body["sets"]) == 2
        assert len(calls) == 1
        assert database.get_daily_api_usage("2026-12-19") == 1
        assert fake_api.call_guard is None
        assert fake_api.retry_guard is None

        second = client.get("/api/sets")
        assert second.status_code == 200
        assert len(second.json()["sets"]) == 2
        assert len(calls) == 1
        assert database.get_daily_api_usage("2026-12-19") == 1


def test_get_sets_budget_exhausted_skips_api_and_logs_warning(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_file = tmp_path / "sets_exhausted.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-19")
    monkeypatch.delenv(database.DAILY_API_LIMIT_ENV, raising=False)
    database.init_db()

    allowed, count = database.try_consume_daily_api_call(100, daily_limit=100, usage_date="2026-12-19")
    assert allowed is True and count == 100

    api_invoked = False

    class GuardedFakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def get_sets(self) -> list[dict[str, Any]]:
            nonlocal api_invoked
            api_invoked = True
            return []

    monkeypatch.setattr(api_mod, "get_api", lambda: GuardedFakeAPI())

    with caplog.at_level(logging.WARNING, logger="lorcana.main"):
        with TestClient(main_mod.app) as client:
            resp = client.get("/api/sets")

    assert resp.status_code == 200
    assert resp.json() == {"sets": [], "api_available": True}
    assert api_invoked is False
    assert database.get_daily_api_usage("2026-12-19") == 100
    assert any("budget exhausted" in rec.getMessage().lower() for rec in caplog.records)


def test_get_set_cards_lazy_load_reserves_shared_daily_budget_and_caches(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "cards_lazy.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-19")
    monkeypatch.delenv(database.DAILY_API_LIMIT_ENV, raising=False)
    monkeypatch.setattr(api_mod.time, "sleep", lambda _s: None)
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 429,
            "name": "Hyperia City",
            "code": "14HYP",
            "release_date": "2026-10-23",
            "card_count": 0,
        }
    )

    calls: list[tuple[str, dict[str, Any] | None]] = []

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            calls.append((path, params))
            return {
                "data": [
                    _make_raw_card(77001, "Baymax", "213", "Enchanted"),
                    _make_raw_card(77002, "Nick Wilde", "11", "Rare"),
                ],
                "meta": {"last_page": 1},
            }

    fake_api = FakeAPI()
    monkeypatch.setattr(api_mod, "get_api", lambda: fake_api)

    with TestClient(main_mod.app) as client:
        first = client.get(f"/api/sets/{set_id}/cards")
        assert first.status_code == 200
        body = first.json()
        assert body["set"]["card_count"] == 2
        assert len(body["cards"]) == 2
        assert len(calls) == 1
        assert database.get_daily_api_usage("2026-12-19") == 1

        allowed, total = database.try_consume_daily_api_call(99, daily_limit=100, usage_date="2026-12-19")
        assert allowed is True and total == 100

        cached = client.get(f"/api/sets/{set_id}/cards")
        assert cached.status_code == 200
        assert len(cached.json()["cards"]) == 2
        assert len(calls) == 1
        assert database.get_daily_api_usage("2026-12-19") == 100


def test_get_set_cards_budget_exhausted_skips_api_and_logs_warning(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_file = tmp_path / "cards_exhausted.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-19")
    monkeypatch.delenv(database.DAILY_API_LIMIT_ENV, raising=False)
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 429,
            "name": "Hyperia City",
            "code": "14HYP",
            "release_date": "2026-10-23",
            "card_count": 204,
        }
    )
    allowed, count = database.try_consume_daily_api_call(100, daily_limit=100, usage_date="2026-12-19")
    assert allowed is True and count == 100

    api_invoked = False

    class GuardedFakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def get_cards_in_set(self, cm_set_id: int) -> list[dict[str, Any]]:
            nonlocal api_invoked
            api_invoked = True
            return []

    monkeypatch.setattr(api_mod, "get_api", lambda: GuardedFakeAPI())

    with caplog.at_level(logging.WARNING, logger="lorcana.main"):
        with TestClient(main_mod.app) as client:
            resp = client.get(f"/api/sets/{set_id}/cards")

    assert resp.status_code == 200
    body = resp.json()
    assert body["set"]["id"] == set_id
    assert body["cards"] == []
    assert api_invoked is False
    assert database.get_daily_api_usage("2026-12-19") == 100
    assert any("budget exhausted" in rec.getMessage().lower() for rec in caplog.records)


def test_multipage_lazy_load_never_exceeds_shared_daily_cap(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_file = tmp_path / "multipage.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-19")
    monkeypatch.delenv(database.DAILY_API_LIMIT_ENV, raising=False)
    monkeypatch.setattr(api_mod.time, "sleep", lambda _s: None)
    database.init_db()

    allowed, count = database.try_consume_daily_api_call(99, daily_limit=100, usage_date="2026-12-19")
    assert allowed is True and count == 99

    set_pages_fetched: list[int] = []

    class MultiPageSetsAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            assert path == "/lorcana/episodes"
            page = int((params or {}).get("page", 1))
            set_pages_fetched.append(page)
            base = (page - 1) * 20
            return {
                "data": [
                    _make_raw_set(base + i + 1, f"Set {base + i + 1}", f"S{base + i + 1}")
                    for i in range(20)
                ],
                "meta": {"last_page": 2},
            }

    monkeypatch.setattr(api_mod, "get_api", lambda: MultiPageSetsAPI())

    with caplog.at_level(logging.WARNING, logger="lorcana.main"):
        with TestClient(main_mod.app) as client:
            sets_resp = client.get("/api/sets")

    assert sets_resp.status_code == 200
    assert len(sets_resp.json()["sets"]) == 20
    assert set_pages_fetched == [1]
    assert database.get_daily_api_usage("2026-12-19") == 100
    assert any("partial results" in rec.getMessage().lower() for rec in caplog.records)

    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-20")
    allowed_day2, count_day2 = database.try_consume_daily_api_call(
        98, daily_limit=100, usage_date="2026-12-20"
    )
    assert allowed_day2 is True and count_day2 == 98

    set_id = database.get_sets()[0]["id"]
    card_pages_fetched: list[int] = []

    class MultiPageCardsAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            assert path.endswith("/cards")
            page = int((params or {}).get("page", 1))
            card_pages_fetched.append(page)
            base = (page - 1) * 20
            return {
                "data": [
                    _make_raw_card(50000 + base + i, f"Card {base + i + 1}", str(base + i + 1))
                    for i in range(20)
                ],
                "meta": {"last_page": 5},
            }

    monkeypatch.setattr(api_mod, "get_api", lambda: MultiPageCardsAPI())
    caplog.clear()

    with caplog.at_level(logging.WARNING, logger="lorcana.main"):
        with TestClient(main_mod.app) as client:
            cards_resp = client.get(f"/api/sets/{set_id}/cards")

    assert cards_resp.status_code == 200
    assert len(cards_resp.json()["cards"]) == 40
    assert card_pages_fetched == [1, 2]
    assert database.get_daily_api_usage("2026-12-20") == 100
    assert any("partial results" in rec.getMessage().lower() for rec in caplog.records)


def test_lazy_load_http_429_retry_respects_shared_daily_budget(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_file = tmp_path / "retry_429.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-19")
    monkeypatch.delenv(database.DAILY_API_LIMIT_ENV, raising=False)
    sleep_calls: list[float] = []
    monkeypatch.setattr(api_mod.time, "sleep", lambda s: sleep_calls.append(s))
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 429,
            "name": "Hyperia City",
            "code": "14HYP",
            "release_date": "2026-10-23",
            "card_count": 40,
        }
    )
    allowed, count = database.try_consume_daily_api_call(99, daily_limit=100, usage_date="2026-12-19")
    assert allowed is True and count == 99

    http_calls = 0

    def handler_page1_429(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(429, request=request, text="rate limited")

    real_api = api_mod.CardmarketAPI()
    real_api.key = "test-key"
    real_api.client = httpx.Client(transport=httpx.MockTransport(handler_page1_429))
    monkeypatch.setattr(api_mod, "get_api", lambda: real_api)

    with caplog.at_level(logging.WARNING, logger="lorcana.main"):
        with TestClient(main_mod.app) as client:
            resp = client.get(f"/api/sets/{set_id}/cards")

    assert resp.status_code == 200
    assert resp.json()["cards"] == []
    assert http_calls == 1
    assert sleep_calls == []
    assert database.get_daily_api_usage("2026-12-19") == 100
    assert real_api.call_guard is None
    assert real_api.retry_guard is None
    assert any("budget" in rec.getMessage().lower() for rec in caplog.records)

    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-20")
    allowed2, count2 = database.try_consume_daily_api_call(98, daily_limit=100, usage_date="2026-12-20")
    assert allowed2 is True and count2 == 98

    http_calls_day2 = 0

    def handler_page2_429(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls_day2
        http_calls_day2 += 1
        page = int(request.url.params.get("page", "1"))
        if page == 1:
            return httpx.Response(
                200,
                request=request,
                json={
                    "data": [_make_raw_card(60000 + i, f"Card {i + 1}", str(i + 1)) for i in range(20)],
                    "meta": {"last_page": 2},
                },
            )
        return httpx.Response(429, request=request, text="rate limited")

    real_api.client = httpx.Client(transport=httpx.MockTransport(handler_page2_429))
    caplog.clear()

    with caplog.at_level(logging.WARNING, logger="lorcana.main"):
        with TestClient(main_mod.app) as client:
            resp2 = client.get(f"/api/sets/{set_id}/cards")

    assert resp2.status_code == 200
    assert len(resp2.json()["cards"]) == 20
    assert http_calls_day2 == 2
    assert sleep_calls == [0.3]
    assert database.get_daily_api_usage("2026-12-20") == 100
    assert any("partial results" in rec.getMessage().lower() for rec in caplog.records)


def test_lazy_load_shares_budget_with_collectors_and_env_override(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "shared_with_collectors.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-19")
    monkeypatch.setenv(database.DAILY_API_LIMIT_ENV, "3")
    monkeypatch.setattr(sealed_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr(api_mod.time, "sleep", lambda _s: None)

    calls: list[str] = []

    class SharedFakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            calls.append(path)
            if path == "/lorcana/episodes":
                return {
                    "data": [
                        _make_raw_set(301, "Set One", "1ONE", "2026-01-01"),
                        _make_raw_set(302, "Set Two", "2TWO", "2026-02-01"),
                    ],
                    "meta": {"last_page": 1},
                }
            if path == "/lorcana/episodes/301/cards":
                return {
                    "data": [_make_raw_card(30101, "Elsa", "1", "Enchanted")],
                    "meta": {"last_page": 1},
                }
            if path == "/lorcana/episodes/302/cards":
                return {
                    "data": [_make_raw_card(30201, "Mickey", "1", "Legendary")],
                    "meta": {"last_page": 1},
                }
            if path == "/lorcana/products":
                return {
                    "data": [
                        {
                            "id": 9001,
                            "name": "Set One Booster Box",
                            "episode": {"name": "Set One"},
                            "prices": {"cardmarket": {"currency": "EUR", "lowest": 120.0}},
                        }
                    ],
                    "meta": {"last_page": 1},
                }
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: SharedFakeAPI())

    with TestClient(main_mod.app) as client:
        sets_resp = client.get("/api/sets")
        assert sets_resp.status_code == 200
        sets_by_cm = {s["cardmarket_id"]: s["id"] for s in sets_resp.json()["sets"]}
        assert database.get_daily_api_usage("2026-12-19") == 1

        set1_resp = client.get(f"/api/sets/{sets_by_cm[301]}/cards")
        assert set1_resp.status_code == 200
        assert len(set1_resp.json()["cards"]) == 1
        assert database.get_daily_api_usage("2026-12-19") == 2

        assert sealed_snapshot.main(["--force"]) == 0
        assert database.get_daily_api_usage("2026-12-19") == 3

        set2_resp = client.get(f"/api/sets/{sets_by_cm[302]}/cards")
        assert set2_resp.status_code == 200
        assert set2_resp.json()["cards"] == []

    assert len(calls) == 3
    assert database.get_daily_api_usage("2026-12-19") == 3


def test_concurrent_lazy_load_requests_respect_shared_budget_and_isolate_guards(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "concurrent_lazy.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-19")
    monkeypatch.delenv(database.DAILY_API_LIMIT_ENV, raising=False)
    monkeypatch.setattr(api_mod.time, "sleep", lambda _s: None)
    database.init_db()

    set_ids = [
        database.upsert_set(
            {
                "cardmarket_id": 500 + idx,
                "name": f"Set {idx}",
                "code": f"{idx}SET",
                "release_date": f"2026-0{idx}-01",
                "card_count": 40,
            }
        )
        for idx in range(1, 7)
    ]
    allowed, count = database.try_consume_daily_api_call(99, daily_limit=100, usage_date="2026-12-19")
    assert allowed is True and count == 99

    requested_paths: list[str] = []

    def transport_handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        return httpx.Response(
            200,
            request=request,
            json={
                "data": [_make_raw_card(80000 + i, f"Card {i}", str(i + 1)) for i in range(20)],
                "meta": {"last_page": 3},
            },
        )

    shared_api = api_mod.CardmarketAPI()
    shared_api.key = "test-key"
    shared_api.client = httpx.Client(transport=httpx.MockTransport(transport_handler))
    monkeypatch.setattr(api_mod, "get_api", lambda: shared_api)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(main_mod.set_cards, set_ids))

    assert len(results) == 6
    assert len(requested_paths) == 1
    assert database.get_daily_api_usage("2026-12-19") == 100
    assert shared_api.call_guard is None
    assert shared_api.retry_guard is None


def test_cached_endpoints_unaffected_when_budget_is_zero(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_file = tmp_path / "cached_zero_budget.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-19")
    monkeypatch.setenv(database.DAILY_API_LIMIT_ENV, "0")
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 701,
            "name": "The First Chapter",
            "code": "1TFC",
            "release_date": "2023-08-18",
            "card_count": 204,
        }
    )
    card_id = database.upsert_card(
        {
            "cardmarket_id": 70101,
            "name": "Elsa",
            "card_number": "207",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )
    database.record_snapshot(card_id, "cardmarket", 650.0, "EUR", snapshot_date="2026-12-19")

    class NeverCallAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def get_sets(self) -> list[dict[str, Any]]:
            raise AssertionError("cached /api/sets must not invoke RapidAPI")

        def get_cards_in_set(self, cm_set_id: int) -> list[dict[str, Any]]:
            raise AssertionError("cached /api/sets/{set_id}/cards must not invoke RapidAPI")

    monkeypatch.setattr(api_mod, "get_api", lambda: NeverCallAPI())

    with caplog.at_level(logging.WARNING, logger="lorcana.main"):
        with TestClient(main_mod.app) as client:
            sets_resp = client.get("/api/sets")
            cards_resp = client.get(f"/api/sets/{set_id}/cards")

    assert sets_resp.status_code == 200
    assert len(sets_resp.json()["sets"]) == 1
    assert cards_resp.status_code == 200
    assert len(cards_resp.json()["cards"]) == 1
    assert cards_resp.json()["cards"][0]["prices"]["cardmarket"]["price"] == 650.0
    assert database.get_daily_api_usage("2026-12-19") == 0
    assert caplog.records == []
