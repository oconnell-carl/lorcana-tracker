"""Property-based and unit domain invariant tests."""

import math
import pathlib
from datetime import date, timedelta
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from src import api as api_mod
from src import database, enrich_subtitles, market_report, targeted_snapshot

POSITIVE_PRICE = st.floats(
    min_value=0.01, max_value=9999.0, allow_nan=False, allow_infinity=False, allow_subnormal=False
)
NON_NEG_PRICE = st.one_of(
    st.just(0.0),
    st.floats(min_value=0.01, max_value=20000.0, allow_nan=False, allow_infinity=False, allow_subnormal=False),
)


@settings(max_examples=100)
@given(
    pairs=st.dictionaries(
        keys=st.integers(min_value=1, max_value=500),
        values=st.tuples(
            NON_NEG_PRICE,
            NON_NEG_PRICE,
            st.integers(min_value=0, max_value=100),
        ),
        max_size=25,
    )
)
def test_movers_invariants(pairs: dict[int, tuple[float, float, int]]) -> None:
    latest = {cid: (new_p, avail) for cid, (new_p, _old_p, avail) in pairs.items()}
    previous = {cid: (old_p, avail) for cid, (_new_p, old_p, avail) in pairs.items()}
    meta = {cid: {"name": f"Card {cid}", "subtitle": "", "rarity": "Enchanted", "set": "TFC"} for cid in pairs}

    gainers, losers = market_report.movers(latest, previous, meta)

    for row in gainers:
        assert row["chg"] > 0
        assert row["new"] >= market_report.MIN_PRICE
        assert abs(row["chg"]) >= market_report.MIN_ABS_CHANGE
        assert abs(row["pct"]) >= market_report.MIN_PCT_CHANGE
        assert math.isfinite(row["pct"])

    for row in losers:
        assert row["chg"] < 0
        assert row["new"] >= market_report.MIN_PRICE
        assert abs(row["chg"]) >= market_report.MIN_ABS_CHANGE
        assert abs(row["pct"]) >= market_report.MIN_PCT_CHANGE
        assert math.isfinite(row["pct"])

    assert [r["pct"] for r in gainers] == sorted((r["pct"] for r in gainers), reverse=True)
    assert [r["pct"] for r in losers] == sorted(r["pct"] for r in losers)


@settings(max_examples=100)
@given(
    cur_data=st.dictionaries(
        keys=st.integers(min_value=1, max_value=200),
        values=st.tuples(NON_NEG_PRICE, st.integers(min_value=0, max_value=7)),
        max_size=20,
    ),
    prev_data=st.dictionaries(
        keys=st.integers(min_value=1, max_value=200),
        values=st.tuples(NON_NEG_PRICE, st.integers(min_value=0, max_value=7)),
        max_size=20,
    ),
    min_days=st.integers(min_value=1, max_value=5),
)
def test_window_movers_min_days_and_thresholds(
    cur_data: dict[int, tuple[float, int]],
    prev_data: dict[int, tuple[float, int]],
    min_days: int,
) -> None:
    meta = {cid: {"name": f"Card {cid}", "subtitle": "", "rarity": "Iconic", "set": "TFC"} for cid in cur_data}
    gainers, losers = market_report.window_movers(cur_data, prev_data, meta, min_days=min_days)
    eligible_names = {
        f"Card {cid}"
        for cid, (cur_avg, cur_n) in cur_data.items()
        if cid in prev_data
        and cur_n >= min_days
        and prev_data[cid][1] >= min_days
        and cur_avg >= market_report.MIN_PRICE
        and prev_data[cid][0] > 0
    }
    for row in gainers + losers:
        assert row["name"] in eligible_names
        assert abs(row["chg"]) >= market_report.MIN_ABS_CHANGE
        assert abs(row["pct"]) >= market_report.MIN_PCT_CHANGE
        assert math.isfinite(row["pct"])


@settings(max_examples=100)
@given(
    cur_data=st.dictionaries(
        keys=st.integers(min_value=1, max_value=100),
        values=st.tuples(POSITIVE_PRICE, st.integers(min_value=0, max_value=7)),
        max_size=20,
    ),
    prev_data=st.dictionaries(
        keys=st.integers(min_value=1, max_value=100),
        values=st.tuples(POSITIVE_PRICE, st.integers(min_value=0, max_value=7)),
        max_size=20,
    ),
)
def test_sealed_movers_thresholds_and_sorting(
    cur_data: dict[int, tuple[float, int]],
    prev_data: dict[int, tuple[float, int]],
) -> None:
    meta = {pid: {"name": f"Box {pid}", "type": "Booster Box"} for pid in cur_data}
    gainers, losers = market_report.sealed_movers(cur_data, prev_data, meta, min_days=2)
    for row in gainers + losers:
        assert abs(row["chg"]) >= 1.0
        assert abs(row["pct"]) >= market_report.MIN_PCT_CHANGE
    assert [r["pct"] for r in gainers] == sorted((r["pct"] for r in gainers), reverse=True)
    assert [r["pct"] for r in losers] == sorted(r["pct"] for r in losers)


@settings(max_examples=100)
@given(
    items=st.dictionaries(
        keys=st.integers(min_value=1, max_value=100),
        values=st.tuples(
            POSITIVE_PRICE,
            st.one_of(st.none(), st.integers(min_value=0, max_value=200)),
            st.one_of(st.none(), st.integers(min_value=0, max_value=200)),
        ),
        max_size=25,
    )
)
def test_supply_shifts_bounds(items: dict[int, tuple[float, int | None, int | None]]) -> None:
    latest = {cid: (p, new_a) for cid, (p, new_a, _old_a) in items.items()}
    previous = {cid: (p, old_a) for cid, (p, _new_a, old_a) in items.items()}
    meta = {cid: {"name": f"Card {cid}", "subtitle": "", "rarity": "Legendary"} for cid in items}

    shifts = market_report.supply_shifts(latest, previous, meta, min_drop=5)
    assert len(shifts) <= 5
    for row in shifts:
        assert row["drop"] >= 5
        assert row["drop"] / row["old"] >= 0.3
    assert [r["drop"] for r in shifts] == sorted((r["drop"] for r in shifts), reverse=True)


@settings(max_examples=100)
@given(
    offsets=st.lists(st.integers(min_value=-30, max_value=30), unique=True, max_size=20),
    max_gap=st.integers(min_value=0, max_value=10),
)
def test_nearest_date_selects_closest_within_gap(offsets: list[int], max_gap: int) -> None:
    base = date(2026, 8, 15)
    target = base.isoformat()
    dates = [(base + timedelta(days=o)).isoformat() for o in offsets]
    chosen = market_report.nearest_date(dates, target, max_gap_days=max_gap)

    valid_gaps = [abs(o) for o in offsets if abs(o) <= max_gap]
    if not valid_gaps:
        assert chosen is None
    else:
        assert chosen in dates
        chosen_gap = abs((date.fromisoformat(chosen) - base).days)
        assert chosen_gap == min(valid_gaps)


@settings(max_examples=100)
@given(name=st.text(max_size=120))
def test_derive_sealed_product_type_is_total_and_case_insensitive(name: str) -> None:
    derived = api_mod._derive_sealed_product_type(name)
    assert isinstance(derived, str) and len(derived) > 0
    assert api_mod._derive_sealed_product_type(name.upper()) == api_mod._derive_sealed_product_type(name.lower())


def test_derive_sealed_product_type_precedence_and_apostrophes() -> None:
    assert api_mod._derive_sealed_product_type("First Chapter Booster Box Case") == "Booster Box Case"
    assert api_mod._derive_sealed_product_type("First Chapter Booster Box") == "Booster Box"
    assert api_mod._derive_sealed_product_type("Disney Lorcana Collector's Set") == "Collector's Set"
    assert api_mod._derive_sealed_product_type("Disney Lorcana Collector\u2019s Set") == "Collector's Set"
    assert api_mod._derive_sealed_product_type("") == "Other"


@settings(max_examples=100)
@given(
    card_num=st.integers(min_value=1, max_value=400),
    total=st.one_of(st.integers(min_value=1, max_value=400).map(str), st.just("P3")),
    set_id=st.one_of(
        st.integers(min_value=1, max_value=30),
        st.integers(min_value=1, max_value=9).map(lambda n: f"Q{n}"),
    ),
)
def test_parse_card_identifier_round_trip(card_num: int, total: str, set_id: int | str) -> None:
    identifier = f"{card_num}/{total} EN {set_id}"
    parsed_card, parsed_set = enrich_subtitles.parse_card_identifier(identifier)
    assert parsed_card == card_num
    assert parsed_set == set_id


@settings(max_examples=100)
@given(raw=st.text(max_size=80))
def test_parse_card_identifier_never_raises(raw: str) -> None:
    card_num, set_num = enrich_subtitles.parse_card_identifier(raw)
    assert card_num is None or isinstance(card_num, int)
    assert set_num is None or isinstance(set_num, (int, str))


@settings(max_examples=100, deadline=None)
@given(
    limit=st.integers(min_value=0, max_value=200),
    daily_limit=st.integers(min_value=0, max_value=200),
    spends=st.lists(st.integers(min_value=1, max_value=20), max_size=20),
)
def test_budget_never_negative_remaining(
    tmp_path_factory: pytest.TempPathFactory,
    limit: int,
    daily_limit: int,
    spends: list[int],
) -> None:
    db_file = tmp_path_factory.mktemp("budget_prop") / "prices.db"
    prev_db = database.DB_PATH
    database.DB_PATH = str(db_file)
    try:
        database.init_db()
        for persist, usage_date in ((False, "2026-12-15"), (True, "2026-12-16")):
            budget = database.SharedDailyBudget(
                limit,
                daily_limit=daily_limit,
                usage_date=usage_date,
                persist=persist,
            )
            for cost in spends:
                expected_can = budget.used + cost <= limit and budget.daily_used() + cost <= daily_limit
                assert budget.can_spend(cost) is expected_can
                assert budget.try_spend(cost) is expected_can
                assert budget.remaining() >= 0
                assert budget.daily_remaining() >= 0
                assert budget.used <= limit
                assert budget.daily_used() <= daily_limit
    finally:
        database.DB_PATH = prev_db


@settings(max_examples=100)
@given(
    card_count=st.integers(min_value=-10, max_value=1000),
    done=st.sets(st.integers(min_value=1, max_value=60), max_size=30),
)
def test_pagination_helpers_invariants(card_count: int, done: set[int]) -> None:
    total = targeted_snapshot._get_total_pages(card_count)
    if card_count <= 0:
        assert total == 0
    else:
        assert total == math.ceil(card_count / targeted_snapshot.CARDS_PER_PAGE)

    remaining = targeted_snapshot._get_remaining_pages({"card_count": card_count}, done)
    assert remaining == sorted(remaining)
    assert set(remaining).isdisjoint(done)
    assert all(1 <= page <= total for page in remaining)


def test_database_init_and_snapshot_idempotency(tmp_path: pathlib.Path, monkeypatch: Any) -> None:
    db_file = tmp_path / "test_prices.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))

    database.init_db()
    database.init_db()

    set_id = database.upsert_set(
        {"cardmarket_id": 1001, "name": "The First Chapter", "code": "1TFC", "card_count": 204}
    )
    card_id = database.upsert_card(
        {
            "cardmarket_id": 2001,
            "name": "Elsa",
            "card_number": "207",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )
    database.record_snapshot(card_id, "cardmarket", 650.0, "EUR", snapshot_date="2026-08-10")
    database.record_snapshot(card_id, "cardmarket", 675.0, "EUR", snapshot_date="2026-08-10")

    history = database.get_history(card_id, source="cardmarket")
    assert len(history) == 1
    assert history[0]["price"] == 675.0
    assert database.snapshot_exists("2026-08-10") == 1

    product_id = database.upsert_sealed_product(
        {
            "cardmarket_id": 3001,
            "name": "The First Chapter Booster Box",
            "product_type": "Booster Box",
            "set_name": "The First Chapter",
        }
    )
    database.record_sealed_snapshot(product_id, "cardmarket", 210.0, "EUR", snapshot_date="2026-08-10")
    database.record_sealed_snapshot(product_id, "cardmarket", 215.0, "EUR", snapshot_date="2026-08-10")
    sealed_hist = database.get_sealed_history(product_id, source="cardmarket")
    assert len(sealed_hist) == 1
    assert sealed_hist[0]["price"] == 215.0
