"""Unit and property tests for Phase 1 priority-page completion and trailing empty page tolerance."""

import pathlib
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from src import api as api_mod
from src import database, targeted_snapshot


def _make_api_card(
    cm_id: int,
    name: str,
    card_number: str,
    rarity: str,
    cm_price: float = 10.0,
) -> dict[str, Any]:
    return {
        "id": cm_id,
        "name": name,
        "card_number": card_number,
        "rarity": rarity,
        "prices": {
            "cardmarket": {
                "currency": "EUR",
                "lowest_near_mint": cm_price,
                "lowest_near_mint_EU_only": cm_price + 1.0,
                "7d_average": cm_price + 0.5,
                "30d_average": cm_price + 0.2,
                "available_items": 8,
            }
        },
    }


def _seed_promo_set(cm_id: int, name: str, card_count: int) -> int:
    sid = database.upsert_set(
        {
            "cardmarket_id": cm_id,
            "name": name,
            "code": "PRX",
            "release_date": "2026-09-01",
            "card_count": card_count,
        }
    )
    database.upsert_card(
        {
            "cardmarket_id": cm_id * 1000,
            "name": f"{name} Seed Promo",
            "card_number": "1",
            "rarity": "Promo",
            "set_id": sid,
        }
    )
    return sid


def test_partial_budget_stop_does_not_mark_phase1_covered_and_keeps_fetched_data(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "partial_budget.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr("src.snapshot.enrich_card_names", lambda: 0)
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-15")
    database.init_db()

    sid = _seed_promo_set(701, "Promo Partial", card_count=60)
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
            if path == "/lorcana/episodes":
                return {"data": [], "meta": {"last_page": 1}}
            if path == "/lorcana/episodes/701/cards" and page in (1, 2, 3):
                return {
                    "data": [
                        _make_api_card(7100 + page, f"Promo {page}", str(page), "Promo", cm_price=20.0),
                        _make_api_card(7200 + page, f"Rare {page}", str(20 + page), "Rare", cm_price=4.0),
                    ]
                }
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = targeted_snapshot.main(["--budget", "3", "--daily-limit", "3", "--force"])
    assert rc == 0
    assert targeted_snapshot._store_secondary is False
    assert len(calls) == 3
    assert database.get_daily_api_usage("2026-12-15") == 3
    assert calls == [
        ("/lorcana/episodes", 1),
        ("/lorcana/episodes/701/cards", 1),
        ("/lorcana/episodes/701/cards", 2),
    ]

    cards = {c["cardmarket_id"]: c for c in database.get_cards_in_set(sid)}
    assert {7101, 7102, 7201, 7202}.issubset(cards.keys())
    assert 7103 not in cards
    assert database.get_latest_prices(cards[7101]["id"])["cardmarket"]["price"] == 21.0
    assert database.get_latest_prices(cards[7102]["id"])["cardmarket"]["price"] == 21.0
    assert database.get_latest_prices(cards[7201]["id"]) == {}
    assert database.get_latest_prices(cards[7202]["id"]) == {}


def test_partial_runtime_stop_does_not_mark_phase1_covered_and_keeps_fetched_data(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "partial_runtime.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr("src.snapshot.enrich_card_names", lambda: 0)
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-15")
    database.init_db()

    sid = _seed_promo_set(702, "Promo Runtime", card_count=60)
    card_pages_fetched: list[int] = []

    class ExpiringGuard(targeted_snapshot.RuntimeGuard):
        def expired(self) -> bool:
            return len(card_pages_fetched) >= 1

    monkeypatch.setattr(targeted_snapshot, "RuntimeGuard", ExpiringGuard)

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0
            self.retry_guard = None

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            page = int((params or {}).get("page", 1))
            if path == "/lorcana/episodes":
                return {"data": [], "meta": {"last_page": 1}}
            if path == "/lorcana/episodes/702/cards":
                card_pages_fetched.append(page)
                return {
                    "data": [
                        _make_api_card(7300 + page, f"Promo {page}", str(page), "Promo", cm_price=15.0),
                        _make_api_card(7400 + page, f"Rare {page}", str(20 + page), "Rare", cm_price=3.0),
                    ]
                }
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = targeted_snapshot.main(["--budget", "10", "--force"])
    assert rc == 0
    assert card_pages_fetched == [1]
    assert targeted_snapshot._store_secondary is False

    cards = {c["cardmarket_id"]: c for c in database.get_cards_in_set(sid)}
    assert 7301 in cards and 7401 in cards
    assert database.get_latest_prices(cards[7301]["id"])["cardmarket"]["price"] == 16.0
    assert database.get_latest_prices(cards[7401]["id"]) == {}


def test_api_error_or_malformed_payload_prevents_phase1_covered(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "api_error.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr("src.snapshot.enrich_card_names", lambda: 0)
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-15")
    database.init_db()

    sid = _seed_promo_set(703, "Promo Error", card_count=60)

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0
            self.retry_guard = None

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            page = int((params or {}).get("page", 1))
            if path == "/lorcana/episodes":
                return {"data": [], "meta": {"last_page": 1}}
            if path == "/lorcana/episodes/703/cards":
                if page == 1:
                    return {
                        "data": [
                            _make_api_card(7501, "Promo 1", "1", "Promo", cm_price=18.0),
                            _make_api_card(7511, "Rare 1", "11", "Rare", cm_price=5.0),
                        ]
                    }
                if page == 2:
                    return {"message": "upstream gateway error"}
                if page == 3:
                    return {"data": [_make_api_card(7503, "Promo 3", "3", "Promo", cm_price=22.0)]}
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = targeted_snapshot.main(["--budget", "4", "--force"])
    assert rc == 0
    assert targeted_snapshot._store_secondary is False

    cards = {c["cardmarket_id"]: c for c in database.get_cards_in_set(sid)}
    assert 7501 in cards and 7503 in cards
    assert database.get_latest_prices(cards[7501]["id"])["cardmarket"]["price"] == 19.0
    assert database.get_latest_prices(cards[7503]["id"])["cardmarket"]["price"] == 23.0
    assert database.get_latest_prices(cards[7511]["id"]) == {}


def test_dry_run_partial_budget_does_not_mark_phase1_covered(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "dry_run_partial.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-15")
    database.init_db()

    _seed_promo_set(704, "Promo DryRun", card_count=60)

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0
            self.retry_guard = None

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            raise AssertionError("dry-run must not call API")

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    assert targeted_snapshot.main(["--dry-run", "--budget", "3", "--force"]) == 0
    assert targeted_snapshot._store_secondary is False
    assert database.get_daily_api_usage("2026-12-15") == 0

    assert targeted_snapshot.main(["--dry-run", "--budget", "4", "--force"]) == 0
    assert targeted_snapshot._store_secondary is True
    assert database.get_daily_api_usage("2026-12-15") == 0


def test_full_completion_marks_phase1_covered_and_flushes_secondary(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "full_complete.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr("src.snapshot.enrich_card_names", lambda: 0)
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-15")
    database.init_db()

    sid = _seed_promo_set(705, "Promo Full", card_count=60)

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0
            self.retry_guard = None

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            page = int((params or {}).get("page", 1))
            if path == "/lorcana/episodes":
                return {"data": [], "meta": {"last_page": 1}}
            if path == "/lorcana/episodes/705/cards" and page in (1, 2, 3):
                return {
                    "data": [
                        _make_api_card(7600 + page, f"Promo {page}", str(page), "Promo", cm_price=25.0),
                        _make_api_card(7700 + page, f"Rare {page}", str(20 + page), "Rare", cm_price=6.0),
                    ],
                    "meta": {"last_page": 3},
                }
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = targeted_snapshot.main(["--budget", "10", "--force"])
    assert rc == 0
    assert targeted_snapshot._store_secondary is True

    cards = {c["cardmarket_id"]: c for c in database.get_cards_in_set(sid)}
    for page in (1, 2, 3):
        assert database.get_latest_prices(cards[7600 + page]["id"])["cardmarket"]["price"] == 26.0
        assert database.get_latest_prices(cards[7700 + page]["id"])["cardmarket"]["price"] == 7.0


def test_trailing_empty_overshoot_marks_covered_without_refetching_empty_pages(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "trailing_empty.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr("src.snapshot.enrich_card_names", lambda: 0)
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-15")
    database.init_db()

    sid = database.upsert_set(
        {
            "cardmarket_id": 706,
            "name": "Overshoot Set",
            "code": "16OVR",
            "release_date": "2026-10-01",
            "card_count": 80,
        }
    )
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
            if path == "/lorcana/episodes":
                return {"data": [], "meta": {"last_page": 1}}
            if path == "/lorcana/episodes/706/cards":
                if page == 1:
                    return {"data": [_make_api_card(7801, "Common 1", "1", "Common", cm_price=1.0)]}
                if page == 2:
                    return {
                        "data": [
                            _make_api_card(7802, "Enchanted 2", "40", "Enchanted", cm_price=120.0),
                            _make_api_card(7812, "Rare 2", "35", "Rare", cm_price=4.5),
                        ]
                    }
                return {"data": []}
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = targeted_snapshot.main(["--budget", "20", "--force"])
    assert rc == 0
    assert targeted_snapshot._store_secondary is True
    assert calls == [
        ("/lorcana/episodes", 1),
        ("/lorcana/episodes/706/cards", 2),
        ("/lorcana/episodes/706/cards", 3),
        ("/lorcana/episodes/706/cards", 1),
    ]

    cards = {c["cardmarket_id"]: c for c in database.get_cards_in_set(sid)}
    assert database.get_latest_prices(cards[7802]["id"])["cardmarket"]["price"] == 121.0
    assert database.get_latest_prices(cards[7812]["id"])["cardmarket"]["price"] == 5.5
    assert database.get_latest_prices(cards[7801]["id"])["cardmarket"]["price"] == 2.0


def test_trailing_empty_via_meta_last_page_skips_overshoot_pages_even_under_tight_budget(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "meta_overshoot.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr("src.snapshot.enrich_card_names", lambda: 0)
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-15")
    database.init_db()

    sid = _seed_promo_set(707, "Promo Meta Short", card_count=80)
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
            if path == "/lorcana/episodes":
                return {"data": [], "meta": {"last_page": 1}}
            if path == "/lorcana/episodes/707/cards" and page in (1, 2):
                return {
                    "data": [
                        _make_api_card(7900 + page, f"Promo {page}", str(page), "Promo", cm_price=30.0),
                        _make_api_card(7950 + page, f"Rare {page}", str(10 + page), "Rare", cm_price=7.0),
                    ],
                    "meta": {"last_page": 2},
                }
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = targeted_snapshot.main(["--budget", "3", "--daily-limit", "3", "--force"])
    assert rc == 0
    assert targeted_snapshot._store_secondary is True
    assert calls == [
        ("/lorcana/episodes", 1),
        ("/lorcana/episodes/707/cards", 1),
        ("/lorcana/episodes/707/cards", 2),
    ]

    cards = {c["cardmarket_id"]: c for c in database.get_cards_in_set(sid)}
    assert database.get_latest_prices(cards[7951]["id"])["cardmarket"]["price"] == 8.0
    assert database.get_latest_prices(cards[7952]["id"])["cardmarket"]["price"] == 8.0


def test_all_target_pages_empty_does_not_mark_covered_and_phase2_stops_at_empty(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "all_empty_target.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr("src.snapshot.enrich_card_names", lambda: 0)
    monkeypatch.setattr(database, "utc_today", lambda: "2026-12-15")
    database.init_db()

    database.upsert_set(
        {
            "cardmarket_id": 708,
            "name": "Short Main Set",
            "code": "17SHM",
            "release_date": "2026-10-01",
            "card_count": 240,
        }
    )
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
            if path == "/lorcana/episodes":
                return {"data": [], "meta": {"last_page": 1}}
            if path == "/lorcana/episodes/708/cards" and page in (1, 2):
                return {"data": [_make_api_card(8000 + page, f"Card {page}", str(page), "Enchanted", cm_price=90.0)]}
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = targeted_snapshot.main(["--budget", "20", "--force"])
    assert rc == 0
    assert targeted_snapshot._store_secondary is False
    assert calls == [
        ("/lorcana/episodes", 1),
        ("/lorcana/episodes/708/cards", 10),
        ("/lorcana/episodes/708/cards", 1),
        ("/lorcana/episodes/708/cards", 2),
        ("/lorcana/episodes/708/cards", 3),
    ]


@settings(max_examples=40, deadline=None)
@given(
    target_pages=st.lists(
        st.integers(min_value=1, max_value=12), min_size=1, max_size=6, unique=True
    ).map(sorted),
    actual_last_page=st.integers(min_value=0, max_value=12),
    budget_limit=st.integers(min_value=0, max_value=10),
    error_idx=st.one_of(st.none(), st.integers(min_value=0, max_value=5)),
    include_meta=st.booleans(),
)
def test_fetch_pages_phase1_coverage_and_budget_properties(
    tmp_path_factory: pytest.TempPathFactory,
    target_pages: list[int],
    actual_last_page: int,
    budget_limit: int,
    error_idx: int | None,
    include_meta: bool,
) -> None:
    db_file = tmp_path_factory.mktemp("p1prop") / "prices.db"
    prev_db = database.DB_PATH
    prev_delay = targeted_snapshot.REQUEST_DELAY
    database.DB_PATH = str(db_file)
    targeted_snapshot.REQUEST_DELAY = 0.0
    try:
        database.init_db()
        set_id = database.upsert_set(
            {
                "cardmarket_id": 900,
                "name": "Prop Set",
                "code": "99PRP",
                "release_date": "2026-01-01",
                "card_count": max(target_pages) * targeted_snapshot.CARDS_PER_PAGE,
            }
        )
        error_page = target_pages[error_idx] if error_idx is not None and error_idx < len(target_pages) else None
        requested_pages: list[int] = []

        class FakeAPI(api_mod.CardmarketAPI):
            def __init__(self) -> None:
                self.key = "test-key"
                self.host = "example.test"
                self._timeout = 5.0
                self.retry_guard = None

            def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
                page = int((params or {}).get("page", 1))
                requested_pages.append(page)
                if error_page is not None and page == error_page:
                    raise api_mod.APIError("injected page error")
                if page <= actual_last_page:
                    resp: dict[str, Any] = {
                        "data": [
                            _make_api_card(
                                90000 + page, f"Card {page}", str(page), "Enchanted", cm_price=50.0
                            )
                        ]
                    }
                    if include_meta:
                        resp["meta"] = {"last_page": actual_last_page}
                    return resp
                return {"data": []}

        budget = database.SharedDailyBudget(
            budget_limit,
            daily_limit=budget_limit,
            usage_date="2026-12-15",
        )
        stats: dict[str, int] = {"cards_stored": 0, "snapshots_stored": 0}
        runtime = targeted_snapshot.RuntimeGuard(60)
        batch = targeted_snapshot._fetch_pages(
            FakeAPI(),
            900,
            target_pages,
            budget,
            set_id,
            "2026-12-15",
            stats,
            runtime,
        )

        assert len(requested_pages) == budget.used
        assert budget.used <= budget_limit
        assert len(requested_pages) == len(set(requested_pages))
        assert len(database.get_cards_in_set(set_id)) == len(batch.fetched)

        if batch.empty_from is not None:
            remaining = targeted_snapshot._get_remaining_pages(
                {"id": set_id, "card_count": max(target_pages) * targeted_snapshot.CARDS_PER_PAGE},
                set(batch.fetched),
                empty_from=batch.empty_from,
            )
            assert all(p < batch.empty_from for p in remaining)
            assert set(remaining).isdisjoint(set(batch.fetched))

        covered = batch.covers_target_pages(target_pages)
        populated_targets = [p for p in target_pages if p <= actual_last_page]
        if batch.stopped_early or batch.failed_pages or not populated_targets:
            assert covered is False
        else:
            assert covered is True
            assert set(batch.fetched) == set(populated_targets)
    finally:
        database.DB_PATH = prev_db
        targeted_snapshot.REQUEST_DELAY = prev_delay
