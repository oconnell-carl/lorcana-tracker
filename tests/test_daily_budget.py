"""Unit, concurrency, migration, and property tests for shared daily RapidAPI budget."""

import concurrent.futures
import pathlib
import sqlite3
from typing import Any

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from src import api as api_mod
from src import database, sealed_snapshot, snapshot, targeted_snapshot


def _make_api_card(cm_id: int, name: str, card_number: str, rarity: str = "Rare") -> dict[str, Any]:
    return {
        "id": cm_id,
        "name": name,
        "card_number": card_number,
        "rarity": rarity,
        "prices": {
            "cardmarket": {
                "currency": "EUR",
                "lowest_near_mint": 5.0,
                "lowest_near_mint_EU_only": 6.0,
                "7d_average": 5.5,
                "30d_average": 5.2,
                "available_items": 10,
            }
        },
    }


def test_additive_migration_preserves_legacy_history(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE sets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cardmarket_id INTEGER UNIQUE,
            name TEXT NOT NULL,
            code TEXT,
            release_date TEXT,
            card_count INTEGER DEFAULT 0,
            logo TEXT,
            updated_at TEXT
        );
        CREATE TABLE cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cardmarket_id INTEGER UNIQUE,
            name TEXT NOT NULL,
            card_number TEXT,
            rarity TEXT,
            set_id INTEGER REFERENCES sets(id) ON DELETE CASCADE,
            image_url TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT
        );
        CREATE TABLE price_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_id INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
            source TEXT NOT NULL,
            price REAL,
            currency TEXT,
            snapshot_date TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(card_id, source, snapshot_date)
        );
        CREATE TABLE sealed_products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cardmarket_id INTEGER UNIQUE,
            name TEXT NOT NULL,
            slug TEXT,
            product_type TEXT,
            set_name TEXT,
            image_url TEXT,
            tcggo_url TEXT,
            cardmarket_url TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT
        );
        CREATE TABLE sealed_price_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES sealed_products(id) ON DELETE CASCADE,
            source TEXT NOT NULL,
            price REAL,
            currency TEXT,
            lowest_EU_only REAL,
            lowest_DE REAL,
            lowest_FR REAL,
            lowest_IT REAL,
            avg_7d REAL,
            avg_30d REAL,
            available_items INTEGER,
            snapshot_date TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(product_id, source, snapshot_date)
        );
        """
    )
    conn.execute(
        "INSERT INTO sets (id, cardmarket_id, name, code, release_date, card_count) "
        "VALUES (1, 1001, 'The First Chapter', '1TFC', '2023-08-18', 204)"
    )
    conn.execute(
        "INSERT INTO cards (id, cardmarket_id, name, card_number, rarity, set_id) "
        "VALUES (1, 2001, 'Elsa', '207', 'Enchanted', 1)"
    )
    conn.execute(
        "INSERT INTO price_snapshots (card_id, source, price, currency, snapshot_date) "
        "VALUES (1, 'cardmarket', 650.0, 'EUR', '2026-08-01')"
    )
    conn.execute(
        "INSERT INTO sealed_products (id, cardmarket_id, name, product_type, set_name) "
        "VALUES (1, 3001, 'TFC Booster Box', 'Booster Box', 'The First Chapter')"
    )
    conn.execute(
        "INSERT INTO sealed_price_snapshots (product_id, source, price, currency, snapshot_date) "
        "VALUES (1, 'cardmarket', 220.0, 'EUR', '2026-08-01')"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    database.init_db()
    database.init_db()

    sets = database.get_sets()
    assert len(sets) == 1 and sets[0]["name"] == "The First Chapter"
    history = database.get_history(1, source="cardmarket")
    assert len(history) == 1 and history[0]["price"] == 650.0
    sealed_hist = database.get_sealed_history(1, source="cardmarket")
    assert len(sealed_hist) == 1 and sealed_hist[0]["price"] == 220.0
    assert database.get_daily_api_usage("2026-12-14") == 0

    allowed, count = database.try_consume_daily_api_call(1, daily_limit=100, usage_date="2026-12-14")
    assert allowed is True
    assert count == 1


def test_daily_api_limit_env_and_validation(tmp_path: pathlib.Path, monkeypatch: Any) -> None:
    db_file = tmp_path / "env.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    database.init_db()

    monkeypatch.delenv(database.DAILY_API_LIMIT_ENV, raising=False)
    assert database.get_daily_api_limit() == 100

    monkeypatch.setenv(database.DAILY_API_LIMIT_ENV, "85")
    assert database.get_daily_api_limit() == 85

    monkeypatch.setenv(database.DAILY_API_LIMIT_ENV, "0")
    assert database.get_daily_api_limit() == 0

    monkeypatch.setenv(database.DAILY_API_LIMIT_ENV, "-5")
    assert database.get_daily_api_limit() == 0

    monkeypatch.setenv(database.DAILY_API_LIMIT_ENV, "not-an-int")
    assert database.get_daily_api_limit() == 100

    with pytest.raises(ValueError):
        database.try_consume_daily_api_call(0, daily_limit=10, usage_date="2026-12-14")
    with pytest.raises(ValueError):
        database.try_consume_daily_api_call(1, daily_limit=-1, usage_date="2026-12-14")
    with pytest.raises(ValueError):
        database.SharedDailyBudget(-1, daily_limit=10, usage_date="2026-12-14")
    with pytest.raises(ValueError):
        database.SharedDailyBudget(10, daily_limit=-1, usage_date="2026-12-14")


@settings(max_examples=25, deadline=None)
@given(
    daily_limit=st.integers(min_value=0, max_value=120),
    runs=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=120),
            st.lists(st.integers(min_value=1, max_value=15), max_size=5),
        ),
        min_size=1,
        max_size=3,
    ),
)
def test_shared_daily_budget_never_exceeds_daily_limit_property(
    tmp_path_factory: pytest.TempPathFactory,
    daily_limit: int,
    runs: list[tuple[int, list[int]]],
) -> None:
    db_file = tmp_path_factory.mktemp("prop") / "prices.db"
    previous_path = database.DB_PATH
    database.DB_PATH = str(db_file)
    try:
        database.init_db()
        day1 = "2026-12-14"
        day2 = "2026-12-15"
        total_spent = 0

        for run_limit, costs in runs:
            budget = database.SharedDailyBudget(run_limit, daily_limit=daily_limit, usage_date=day1)
            for cost in costs:
                expected = budget.used + cost <= run_limit and total_spent + cost <= daily_limit
                assert budget.can_spend(cost) is expected
                spent = budget.try_spend(cost)
                assert spent is expected
                if spent:
                    total_spent += cost
                assert budget.used <= run_limit
                assert total_spent <= daily_limit
                assert budget.remaining() >= 0
                assert budget.daily_remaining() >= 0

        assert database.get_daily_api_usage(day1) == total_spent
        assert database.get_daily_api_remaining(daily_limit=daily_limit, usage_date=day2) == daily_limit
        if daily_limit >= 1:
            next_day_budget = database.SharedDailyBudget(1, daily_limit=daily_limit, usage_date=day2)
            assert next_day_budget.try_spend(1) is True
            assert database.get_daily_api_usage(day2) == 1
            assert database.get_daily_api_usage(day1) == total_spent
    finally:
        database.DB_PATH = previous_path


def test_concurrent_try_consume_never_exceeds_ceiling(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "concurrent.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    database.init_db()

    def worker(_idx: int) -> int:
        succeeded = 0
        for _ in range(25):
            allowed, _count = database.try_consume_daily_api_call(
                1, daily_limit=100, usage_date="2026-12-14"
            )
            if allowed:
                succeeded += 1
        return succeeded

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))

    assert sum(results) == 100
    assert database.get_daily_api_usage("2026-12-14") == 100


def test_combined_collectors_never_exceed_100_calls_and_reset_next_day(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "combined.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr(sealed_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr(snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr(snapshot, "SET_DELAY", 0.0)
    monkeypatch.setattr(snapshot, "enrich_card_names", lambda: 0)
    monkeypatch.delenv(database.DAILY_API_LIMIT_ENV, raising=False)
    database.init_db()

    current_day = {"value": "2026-12-14"}
    monkeypatch.setattr(database, "utc_today", lambda: current_day["value"])

    for idx in range(1, 7):
        database.upsert_set(
            {
                "cardmarket_id": 100 + idx,
                "name": f"Set {idx}",
                "code": f"{idx}SET",
                "release_date": f"2026-0{idx}-01",
                "card_count": 400,
            }
        )

    calls_by_day: dict[str, list[tuple[str, int]]] = {"2026-12-14": [], "2026-12-15": []}

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0
            self.retry_guard = None

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            page = int((params or {}).get("page", 1))
            calls_by_day[current_day["value"]].append((path, page))
            if path == "/lorcana/products":
                count = 20 if page < 16 else 5
                base = (page - 1) * 20
                return {
                    "data": [
                        {
                            "id": base + i + 1,
                            "name": f"Set 1 Booster Box {base + i + 1}",
                            "episode": {"name": "Set 1"},
                            "prices": {"cardmarket": {"currency": "EUR", "lowest": 110.0}},
                        }
                        for i in range(count)
                    ],
                    "meta": {"last_page": 16},
                }
            if path == "/lorcana/episodes":
                return {
                    "data": [
                        {
                            "id": 100 + idx,
                            "name": f"Set {idx}",
                            "code": f"{idx}SET",
                            "released_at": f"2026-0{idx}-01",
                            "cards_total": 400,
                        }
                        for idx in range(1, 7)
                    ],
                    "meta": {"last_page": 1},
                }
            if path.startswith("/lorcana/episodes/") and path.endswith("/cards"):
                cm_set_id = int(path.split("/")[3])
                card_id = cm_set_id * 1000 + page
                return {
                    "data": [
                        _make_api_card(
                            card_id,
                            f"Card {card_id}",
                            str((page - 1) * 20 + 1),
                            "Enchanted" if page == 20 else "Rare",
                        )
                    ],
                    "meta": {"last_page": 20},
                }
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    assert sealed_snapshot.main(["--force"]) == 0
    assert len(calls_by_day["2026-12-14"]) == 16
    assert database.get_daily_api_usage("2026-12-14") == 16

    assert targeted_snapshot.main(["--force"]) == 0
    assert len(calls_by_day["2026-12-14"]) == 98
    assert database.get_daily_api_usage("2026-12-14") == 98

    assert snapshot.main(["--sets", "--cards"]) == 0
    assert len(calls_by_day["2026-12-14"]) == 100
    assert database.get_daily_api_usage("2026-12-14") == 100

    assert targeted_snapshot.main(["--force"]) == 0
    assert sealed_snapshot.main(["--force"]) == 0
    assert snapshot.main(["--cards"]) == 0
    assert len(calls_by_day["2026-12-14"]) == 100
    assert database.get_daily_api_usage("2026-12-14") == 100

    current_day["value"] = "2026-12-15"
    assert database.get_daily_api_remaining(usage_date="2026-12-15") == 100
    assert sealed_snapshot.main(["--budget", "2", "--force"]) == 0
    assert len(calls_by_day["2026-12-15"]) == 2
    assert database.get_daily_api_usage("2026-12-15") == 2
    assert database.get_daily_api_usage("2026-12-14") == 100


def test_shared_ceiling_caps_oversized_run_budget_and_respects_env_override(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "env_cap.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(sealed_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr(snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr(snapshot, "SET_DELAY", 0.0)
    monkeypatch.setattr(snapshot, "enrich_card_names", lambda: 0)
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-14")
    monkeypatch.setenv(database.DAILY_API_LIMIT_ENV, "3")
    database.init_db()

    calls: list[tuple[str, int]] = []

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0
            self.retry_guard = None

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            page = int((params or {}).get("page", 1))
            calls.append((path, page))
            if path == "/lorcana/products":
                return {
                    "data": [
                        {
                            "id": page * 100 + i,
                            "name": f"Booster Box {page}-{i}",
                            "episode": {"name": "Set 1"},
                            "prices": {"cardmarket": {"currency": "EUR", "lowest": 100.0}},
                        }
                        for i in range(20)
                    ],
                    "meta": {"last_page": 25},
                }
            return {"data": [], "meta": {"last_page": 1}}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    assert sealed_snapshot.main(["--budget", "150", "--force"]) == 0
    assert len(calls) == 3
    assert database.get_daily_api_usage("2026-12-14") == 3

    assert targeted_snapshot.main(["--budget", "150", "--force"]) == 0
    assert len(calls) == 3


def test_dry_run_respects_but_does_not_mutate_daily_usage(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "dry_run.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-14")
    database.init_db()

    database.upsert_set(
        {
            "cardmarket_id": 101,
            "name": "Set 1",
            "code": "1SET",
            "release_date": "2026-01-01",
            "card_count": 200,
        }
    )
    allowed, total = database.try_consume_daily_api_call(90, daily_limit=100, usage_date="2026-12-14")
    assert allowed is True and total == 90

    calls: list[str] = []

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0
            self.retry_guard = None

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            calls.append(path)
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    assert targeted_snapshot.main(["--dry-run", "--force"]) == 0
    assert sealed_snapshot.main(["--dry-run", "--force"]) == 0
    assert calls == []
    assert database.get_daily_api_usage("2026-12-14") == 90


def test_http_429_retry_consumes_shared_budget_and_blocks_at_ceiling(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "retry.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    sleep_calls: list[float] = []
    monkeypatch.setattr(api_mod.time, "sleep", lambda s: sleep_calls.append(s))
    database.init_db()

    allowed, count = database.try_consume_daily_api_call(98, daily_limit=100, usage_date="2026-12-14")
    assert allowed is True and count == 98

    ok_calls = 0

    def ok_handler(request: httpx.Request) -> httpx.Response:
        nonlocal ok_calls
        ok_calls += 1
        if ok_calls == 1:
            return httpx.Response(429, request=request, text="rate limited")
        return httpx.Response(200, request=request, json={"data": [{"id": 1}]})

    api = api_mod.CardmarketAPI()
    api.key = "test-key"
    api.client = httpx.Client(transport=httpx.MockTransport(ok_handler))
    budget = database.SharedDailyBudget(10, daily_limit=100, usage_date="2026-12-14")

    with api.with_retry_guard(budget.try_spend):
        assert budget.try_spend(1) is True
        payload = api._get("/lorcana/products")

    assert api.retry_guard is None
    assert payload == {"data": [{"id": 1}]}
    assert ok_calls == 2
    assert sleep_calls == [60]
    assert budget.used == 2
    assert database.get_daily_api_usage("2026-12-14") == 100

    allowed_day2, count_day2 = database.try_consume_daily_api_call(
        99, daily_limit=100, usage_date="2026-12-15"
    )
    assert allowed_day2 is True and count_day2 == 99

    sleep_calls.clear()
    blocked_calls = 0

    def blocked_handler(request: httpx.Request) -> httpx.Response:
        nonlocal blocked_calls
        blocked_calls += 1
        return httpx.Response(429, request=request, text="rate limited")

    api.client = httpx.Client(transport=httpx.MockTransport(blocked_handler))
    budget_day2 = database.SharedDailyBudget(10, daily_limit=100, usage_date="2026-12-15")

    with pytest.raises(
        api_mod.BudgetExhaustedError,
        match=r"^RapidAPI call budget reached before 429 retry$",
    ):
        with api.with_retry_guard(budget_day2.try_spend):
            assert budget_day2.try_spend(1) is True
            api._get("/lorcana/products")

    assert api.retry_guard is None
    assert blocked_calls == 1
    assert sleep_calls == []
    assert budget_day2.used == 1
    assert database.get_daily_api_usage("2026-12-15") == 100

    run_blocked_calls = 0

    def run_blocked_handler(request: httpx.Request) -> httpx.Response:
        nonlocal run_blocked_calls
        run_blocked_calls += 1
        return httpx.Response(429, request=request, text="rate limited")

    api.client = httpx.Client(transport=httpx.MockTransport(run_blocked_handler))
    run_limited_budget = database.SharedDailyBudget(1, daily_limit=100, usage_date="2026-12-16")

    with pytest.raises(
        api_mod.BudgetExhaustedError,
        match=r"^RapidAPI call budget reached before 429 retry$",
    ):
        with api.with_retry_guard(run_limited_budget.try_spend):
            assert run_limited_budget.try_spend(1) is True
            api._get("/lorcana/products")

    assert api.retry_guard is None
    assert run_blocked_calls == 1
    assert sleep_calls == []
    assert run_limited_budget.used == 1
    assert database.get_daily_api_usage("2026-12-16") == 1


def test_collectors_have_no_legacy_budget_helpers() -> None:
    assert not hasattr(snapshot, "Budget")
    assert not hasattr(targeted_snapshot, "Budget")
    assert not hasattr(targeted_snapshot, "BudgetLike")
    assert not hasattr(sealed_snapshot, "Budget")


def test_snapshot_accounts_every_paginated_page_individually(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "snapshot_pages.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr(snapshot, "SET_DELAY", 0.0)
    monkeypatch.setattr(snapshot, "enrich_card_names", lambda: 0)
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-14")
    database.init_db()

    s1 = database.upsert_set(
        {"cardmarket_id": 201, "name": "Set A", "code": "1A", "release_date": "2026-01-01", "card_count": 100}
    )
    s2 = database.upsert_set(
        {"cardmarket_id": 202, "name": "Set B", "code": "2B", "release_date": "2026-02-01", "card_count": 100}
    )

    requested: list[tuple[str, int]] = []

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0
            self.retry_guard = None

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            page = int((params or {}).get("page", 1))
            requested.append((path, page))
            cm_set_id = int(path.split("/")[3])
            base = cm_set_id * 1000 + page * 20
            return {
                "data": [
                    _make_api_card(base + i, f"Card {base + i}", str((page - 1) * 20 + i + 1))
                    for i in range(20)
                ],
                "meta": {"last_page": 5},
            }

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = snapshot.main(["--cards", "--budget", "6", "--daily-limit", "6"])
    assert rc == 0
    assert len(requested) == 6
    assert database.get_daily_api_usage("2026-12-14") == 6
    assert len(database.get_cards_in_set(s1)) + len(database.get_cards_in_set(s2)) == 120
