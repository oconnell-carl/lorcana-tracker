"""Regression and unit tests for current/future set population, subtitles, and budgets."""

import inspect
import pathlib
from typing import Any

from src import api as api_mod
from src import database, enrich_subtitles, main, sealed_snapshot, targeted_snapshot


def _make_api_card(
    cm_id: int,
    name: str,
    card_number: str,
    rarity: str,
    cm_raw: float = 10.0,
    cm_eu: float | None = 12.0,
    tp_price: float | None = 11.5,
) -> dict[str, Any]:
    prices: dict[str, Any] = {
        "cardmarket": {
            "currency": "EUR",
            "lowest_near_mint": cm_raw,
            "lowest_near_mint_EU_only": cm_eu,
            "7d_average": cm_raw + 0.5,
            "30d_average": cm_raw + 1.0,
            "available_items": 15,
        }
    }
    if tp_price is not None:
        prices["tcgplayer"] = {"currency": "USD", "market_price": tp_price}
    return {
        "id": cm_id,
        "name": name,
        "card_number": card_number,
        "rarity": rarity,
        "prices": prices,
    }


def test_combined_default_budgets_respect_daily_quota() -> None:
    assert targeted_snapshot.DEFAULT_BUDGET == 82
    assert sealed_snapshot.DEFAULT_BUDGET == 18
    combined = targeted_snapshot.DEFAULT_BUDGET + sealed_snapshot.DEFAULT_BUDGET
    assert combined <= 100
    assert sealed_snapshot.DEFAULT_BUDGET >= 16

    targeted_sig = inspect.signature(main.run_targeted_snapshot)
    sealed_sig = inspect.signature(main.run_sealed_snapshot)
    targeted_default = targeted_sig.parameters["budget"].default
    sealed_default = sealed_sig.parameters["budget"].default
    assert getattr(targeted_default, "default", targeted_default) == targeted_snapshot.DEFAULT_BUDGET
    assert getattr(sealed_default, "default", sealed_default) == sealed_snapshot.DEFAULT_BUDGET


def test_unpopulated_mid_size_set_uses_tail_priority_pages_and_page_cap(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "prices.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    database.init_db()

    mid_id = database.upsert_set(
        {
            "cardmarket_id": 601,
            "name": "Mid Set",
            "code": "16MID",
            "release_date": "2026-10-01",
            "card_count": 140,
        }
    )
    small_id = database.upsert_set(
        {
            "cardmarket_id": 602,
            "name": "Small Set",
            "code": "PR6",
            "release_date": "2026-10-01",
            "card_count": 30,
        }
    )
    mid_set = database.get_set(mid_id)
    small_set = database.get_set(small_id)
    assert mid_set is not None and small_set is not None
    assert targeted_snapshot._get_priority_pages(mid_set) == [5, 6, 7]
    assert targeted_snapshot._get_priority_pages(small_set) == [1, 2]
    assert targeted_snapshot._get_total_pages(10**9) == targeted_snapshot.MAX_PAGES_PER_SET
    assert targeted_snapshot._extract_api_card_count({"meta": {"last_page": 10**6}}, 1, 20) == (
        (targeted_snapshot.MAX_PAGES_PER_SET - 1) * targeted_snapshot.CARDS_PER_PAGE + 1
    )

    assert targeted_snapshot._is_released({"release_date": "2026-10-01"}, "2026-12-13") is True
    assert targeted_snapshot._is_released({"release_date": "2026-12-13"}, "2026-12-13") is True
    assert targeted_snapshot._is_released({"release_date": "2027-01-01"}, "2026-12-13") is False
    assert targeted_snapshot._is_released({"release_date": ""}, "2026-12-13") is True
    assert targeted_snapshot._is_released({"release_date": None}, "2026-12-13") is True


def test_targeted_snapshot_refreshes_sets_and_captures_rare_casing(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "prices.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr("src.snapshot.enrich_card_names", lambda: 0)
    database.init_db()

    hyp_id = database.upsert_set(
        {
            "cardmarket_id": 429,
            "name": "Hyperia City",
            "code": "",
            "release_date": "2026-12-31",
            "card_count": 0,
        }
    )
    database.upsert_set(
        {
            "cardmarket_id": 401,
            "name": "Winterspell",
            "code": "11WSP",
            "release_date": "2026-02-13",
            "card_count": 20,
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
            page = (params or {}).get("page", 1)
            if path == "/lorcana/episodes":
                return {
                    "data": [
                        {
                            "id": 429,
                            "name": "Hyperia City",
                            "code": "14HYP",
                            "released_at": "2026-10-23",
                            "cards_total": 40,
                        },
                        {
                            "id": 401,
                            "name": "Winterspell",
                            "code": "11WSP",
                            "released_at": "2026-02-13",
                            "cards_total": 20,
                        },
                    ],
                    "meta": {"last_page": 1},
                }
            if path == "/lorcana/episodes/429/cards" and page == 1:
                return {
                    "data": [
                        _make_api_card(77623, "Nick Wilde", "11", "Rare", cm_raw=4.0, cm_eu=5.5),
                        _make_api_card(77626, "Nick Wilde", "14", "SUPER RARE", cm_raw=8.0, cm_eu=9.0),
                        _make_api_card(77614, "Abuelita", "2", "Common", cm_raw=0.2, cm_eu=0.3),
                    ],
                    "meta": {"total": 40, "last_page": 2},
                }
            if path == "/lorcana/episodes/429/cards" and page == 2:
                return {
                    "data": [
                        _make_api_card(77820, "Baymax", "213", "Enchanted", cm_raw=140.0, cm_eu=155.0),
                    ],
                    "meta": {"total": 40, "last_page": 2},
                }
            if path == "/lorcana/episodes/401/cards" and page == 1:
                return {
                    "data": [
                        _make_api_card(66001, "Elsa", "205", "Enchanted", cm_raw=200.0, cm_eu=210.0),
                    ],
                    "meta": {"total": 20, "last_page": 1},
                }
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = targeted_snapshot.main(["--budget", "20", "--force"])
    assert rc == 0
    assert len(calls) <= 20

    refreshed_hyp = database.get_set(hyp_id)
    assert refreshed_hyp is not None
    assert refreshed_hyp["card_count"] == 40
    assert refreshed_hyp["code"] == "14HYP"
    assert refreshed_hyp["release_date"] == "2026-10-23"

    hyp_cards = {c["cardmarket_id"]: c for c in database.get_cards_in_set(hyp_id)}
    assert set(hyp_cards.keys()) == {77614, 77623, 77626, 77820}

    rare_prices = database.get_latest_prices(hyp_cards[77623]["id"])
    assert rare_prices["cardmarket"]["price"] == 5.5
    assert rare_prices["cardmarket"]["lowest_near_mint_raw"] == 4.0
    assert rare_prices["tcgplayer"]["price"] == 11.5

    enchanted_prices = database.get_latest_prices(hyp_cards[77820]["id"])
    assert enchanted_prices["cardmarket"]["price"] == 155.0

    common_prices = database.get_latest_prices(hyp_cards[77614]["id"])
    assert common_prices["cardmarket"]["price"] == 0.3


def test_zero_card_count_falls_back_to_db_cards_and_upsert_preserves_positive_count(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "prices.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 429,
            "name": "Hyperia City",
            "code": "14HYP",
            "release_date": "2026-10-23",
            "card_count": 242,
        }
    )
    database.upsert_set(
        {
            "cardmarket_id": 429,
            "name": "Hyperia City",
            "code": "",
            "release_date": "",
            "card_count": 0,
        }
    )
    preserved = database.get_set(set_id)
    assert preserved is not None
    assert preserved["card_count"] == 242
    assert preserved["code"] == "14HYP"
    assert preserved["release_date"] == "2026-10-23"

    zero_set_id = database.upsert_set(
        {
            "cardmarket_id": 435,
            "name": "Promo Set 4",
            "code": "PR4",
            "release_date": "2026-09-04",
            "card_count": 0,
        }
    )
    for num in range(1, 7):
        database.upsert_card(
            {
                "cardmarket_id": 9000 + num,
                "name": f"Promo {num}",
                "card_number": str(num),
                "rarity": "Promo",
                "set_id": zero_set_id,
            }
        )
    zero_set = database.get_set(zero_set_id)
    assert zero_set is not None
    assert targeted_snapshot._get_effective_card_count(zero_set) == 6
    assert targeted_snapshot._get_priority_pages(zero_set) == [1]


def test_phase2_prioritizes_newest_sets_and_skips_unreleased_empty_sets(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "prices.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr("src.snapshot.enrich_card_names", lambda: 0)
    database.init_db()

    database.upsert_set(
        {
            "cardmarket_id": 432,
            "name": "Into the Inkdark",
            "code": "",
            "release_date": "2099-01-01",
            "card_count": 0,
        }
    )
    new_set_id = database.upsert_set(
        {
            "cardmarket_id": 429,
            "name": "Hyperia City",
            "code": "14HYP",
            "release_date": "2026-10-23",
            "card_count": 40,
        }
    )
    old_set_id = database.upsert_set(
        {
            "cardmarket_id": 9,
            "name": "The First Chapter",
            "code": "1TFC",
            "release_date": "2023-08-18",
            "card_count": 40,
        }
    )
    database.record_priority_page(new_set_id, 2)
    database.record_priority_page(old_set_id, 2)

    requested_paths: list[tuple[str, int]] = []

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            page = int((params or {}).get("page", 1))
            requested_paths.append((path, page))
            if path == "/lorcana/episodes":
                return {"data": [], "meta": {"last_page": 1}}
            if path == "/lorcana/episodes/429/cards" and page == 2:
                return {"data": [_make_api_card(801, "Baymax", "213", "Enchanted", cm_raw=100.0)]}
            if path == "/lorcana/episodes/9/cards" and page == 2:
                return {"data": [_make_api_card(802, "Elsa", "207", "Enchanted", cm_raw=500.0)]}
            if path == "/lorcana/episodes/429/cards" and page == 1:
                return {"data": [_make_api_card(803, "Nick Wilde", "11", "Rare", cm_raw=4.0)]}
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = targeted_snapshot.main(["--budget", "4", "--force"])
    assert rc == 0
    assert ("/lorcana/episodes/432/cards", 1) not in requested_paths
    assert requested_paths == [
        ("/lorcana/episodes", 1),
        ("/lorcana/episodes/429/cards", 2),
        ("/lorcana/episodes/9/cards", 2),
        ("/lorcana/episodes/429/cards", 1),
    ]


def test_released_empty_set_probe_discovers_cards_and_updates_count(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "prices.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(targeted_snapshot, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr("src.snapshot.enrich_card_names", lambda: 0)
    database.init_db()

    promo_set_id = database.upsert_set(
        {
            "cardmarket_id": 500,
            "name": "Promo Set 5",
            "code": "PR5",
            "release_date": "2026-10-01",
            "card_count": 0,
        }
    )

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            if path == "/lorcana/episodes":
                return {
                    "data": [
                        {
                            "id": 500,
                            "name": "Promo Set 5",
                            "code": "PR5",
                            "released_at": "2026-10-01",
                            "cards_total": 0,
                        }
                    ],
                    "meta": {"last_page": 1},
                }
            if path == "/lorcana/episodes/500/cards":
                return {
                    "data": [
                        _make_api_card(9501, "Mickey", "1", "Promo", cm_raw=15.0, cm_eu=18.0),
                        _make_api_card(9502, "Minnie", "2", "Promo", cm_raw=10.0, cm_eu=12.0),
                    ],
                    "meta": {"total": 2, "last_page": 1},
                }
            return {"data": []}

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = targeted_snapshot.main(["--budget", "10", "--force"])
    assert rc == 0

    refreshed = database.get_set(promo_set_id)
    assert refreshed is not None
    assert refreshed["card_count"] == 2
    cards = database.get_cards_in_set(promo_set_id)
    assert len(cards) == 2
    assert database.get_latest_prices(cards[0]["id"])["cardmarket"]["price"] == 18.0


def test_lazy_load_set_cards_persists_inline_prices_and_card_count(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "prices.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 429,
            "name": "Hyperia City",
            "code": "",
            "release_date": "2026-10-23",
            "card_count": 0,
        }
    )

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def get_cards_in_set(self, cm_set_id: int) -> list[dict[str, Any]]:
            assert cm_set_id == 429
            return [
                self._normalise_card(
                    _make_api_card(77820, "Baymax", "213", "Enchanted", cm_raw=140.0, cm_eu=155.0)
                ),
                self._normalise_card(
                    _make_api_card(77623, "Nick Wilde", "11", "Rare", cm_raw=4.0, cm_eu=None)
                ),
            ]

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    payload = main.set_cards(set_id)
    assert payload["set"]["card_count"] == 2
    assert len(payload["cards"]) == 2
    prices_by_cm_id = {c["cardmarket_id"]: c["prices"] for c in payload["cards"]}
    assert prices_by_cm_id[77820]["cardmarket"]["price"] == 155.0
    assert prices_by_cm_id[77820]["cardmarket"]["lowest_near_mint_raw"] == 140.0
    assert prices_by_cm_id[77820]["tcgplayer"]["price"] == 11.5
    assert prices_by_cm_id[77623]["cardmarket"]["price"] == 4.0


def test_enrich_subtitles_dynamic_set_codes_and_name_fallback(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    name_map = enrich_subtitles.build_set_name_lookup(
        [
            {"id": "set13", "name": "Attack of the Vine!"},
            {"id": "set14", "name": "Hyperia City"},
            {"id": "set15", "name": "Into the Inkdark"},
            {"id": "quest3", "name": "Hunny Rescue \u2013 Illumineer\u2019s Quest"},
        ]
    )
    assert enrich_subtitles.resolve_set_num("1TFC") == 1
    assert enrich_subtitles.resolve_set_num("12WIL") == 12
    assert enrich_subtitles.resolve_set_num("13ATV") == 13
    assert enrich_subtitles.resolve_set_num("14HYP") == 14
    assert enrich_subtitles.resolve_set_num("15INK") == 15
    assert enrich_subtitles.resolve_set_num("QU1") == "Q1"
    assert enrich_subtitles.resolve_set_num("QU3") == "Q3"
    assert enrich_subtitles.resolve_set_num("PR4", "Promo Set 4", name_map) is None
    assert enrich_subtitles.resolve_set_num("C2", "Challenge Promo Set 2", name_map) is None
    assert enrich_subtitles.resolve_set_num("", "Hyperia City", name_map) == 14

    db_file = tmp_path / "prices.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    database.init_db()

    s13 = database.upsert_set(
        {"cardmarket_id": 422, "name": "Attack of the Vine!", "code": "13ATV", "card_count": 1}
    )
    s14 = database.upsert_set(
        {"cardmarket_id": 429, "name": "Hyperia City", "code": "", "card_count": 1}
    )
    c13 = database.upsert_card(
        {"cardmarket_id": 5001, "name": "Mike Wazowski", "card_number": "1", "rarity": "Common", "set_id": s13}
    )
    c14 = database.upsert_card(
        {"cardmarket_id": 5002, "name": "Fru Fru", "card_number": "1", "rarity": "Common", "set_id": s14}
    )
    sp4 = database.upsert_set(
        {"cardmarket_id": 435, "name": "Promo Set 4", "code": "PR4", "card_count": 1}
    )
    cp4 = database.upsert_card(
        {"cardmarket_id": 5003, "name": "Promo Card", "card_number": "1", "rarity": "Promo", "set_id": sp4}
    )

    fake_catalog = [
        {"card_identifier": "1/204 EN 13", "name": "Mike Wazowski", "subtitle": "Comedian"},
        {"card_identifier": "1/RPH EN 14", "name": "Everyone Knows Juanita", "subtitle": ""},
        {"card_identifier": "1/204 EN 14", "name": "Fru Fru", "subtitle": "VIP Guest"},
        {"card_identifier": "1/P4 EN 14", "name": "Donald Duck", "subtitle": "Taxi Driver"},
    ]
    monkeypatch.setattr(
        enrich_subtitles,
        "fetch_ravensburger_catalog",
        lambda: (fake_catalog, name_map),
    )

    enrich_subtitles.run_enrichment(dry_run=False)

    card13 = database.get_card(c13)
    card14 = database.get_card(c14)
    cardp4 = database.get_card(cp4)
    assert card13 is not None and card13["full_name"] == "Mike Wazowski - Comedian"
    assert card14 is not None and card14["full_name"] == "Fru Fru - VIP Guest"
    assert cardp4 is not None and cardp4["full_name"] is None


def test_sealed_snapshot_covers_16_pages_within_default_budget(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    db_file = tmp_path / "prices.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(sealed_snapshot, "REQUEST_DELAY", 0.0)
    database.init_db()

    pages_requested: list[int] = []

    class FakeAPI(api_mod.CardmarketAPI):
        def __init__(self) -> None:
            self.key = "test-key"
            self.host = "example.test"
            self._timeout = 5.0

        def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
            assert path == "/lorcana/products"
            page = int((params or {}).get("page", 1))
            pages_requested.append(page)
            count = 20 if page < 16 else 5
            base = (page - 1) * 20
            return {
                "data": [
                    {
                        "id": base + i + 1,
                        "name": f"Hyperia City Booster Box {base + i + 1}",
                        "episode": {"name": "Hyperia City"},
                        "prices": {"cardmarket": {"currency": "EUR", "lowest": 120.0}},
                    }
                    for i in range(count)
                ],
                "meta": {"last_page": 16},
            }

    monkeypatch.setattr(api_mod, "get_api", lambda: FakeAPI())

    rc = sealed_snapshot.main(["--force"])
    assert rc == 0
    assert pages_requested == list(range(1, 17))
    assert len(pages_requested) <= sealed_snapshot.DEFAULT_BUDGET
    assert len(database.get_sealed_products()) == 305
