"""Unit, property, and end-to-end tests for Markdown table formatting in market_report."""

import pathlib
from datetime import date, timedelta
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st
from src import database, market_report


def _count_unescaped_pipes(line: str) -> int:
    count = 0
    backslashes = 0
    for ch in line:
        if ch == "\\":
            backslashes += 1
        else:
            if ch == "|" and backslashes % 2 == 0:
                count += 1
            backslashes = 0
    return count


def test_md_table_basic_and_empty_rows() -> None:
    table = market_report.md_table(["Card", "Price"], [["Elsa", "€650.00"], ["Stitch", 42]])
    assert table.splitlines() == [
        "| Card | Price |",
        "| --- | --- |",
        "| Elsa | €650.00 |",
        "| Stitch | 42 |",
    ]

    empty = market_report.md_table(["Rarity", "Cards", "Avg value"], [])
    assert empty.splitlines() == [
        "| Rarity | Cards | Avg value |",
        "| --- | --- | --- |",
    ]


def test_md_table_escapes_pipes_and_newlines() -> None:
    table = market_report.md_table(
        ["Card | Name", "Notes"],
        [
            ["Elsa | Promo", "Line1\nLine2\r\nLine3\rEnd"],
            ["Spirit \\| Winter", "a\\\\|b"],
        ],
    )
    lines = table.splitlines()
    assert len(lines) == 4
    assert lines[0] == "| Card \\| Name | Notes |"
    assert lines[1] == "| --- | --- |"
    assert lines[2] == "| Elsa \\| Promo | Line1 Line2 Line3 End |"
    assert lines[3] == "| Spirit \\\\\\| Winter | a\\\\\\\\\\|b |"
    for line in lines:
        assert _count_unescaped_pipes(line) == 3
    assert _count_unescaped_pipes("| Spirit \\\\| Winter |") == 3


@settings(max_examples=100)
@given(
    num_cols=st.integers(min_value=1, max_value=5),
    data=st.data(),
)
def test_md_table_property_preserves_row_count_and_column_boundaries(
    num_cols: int,
    data: st.DataObject,
) -> None:
    cell_text = st.text(max_size=24)
    headers = data.draw(st.lists(cell_text, min_size=num_cols, max_size=num_cols))
    rows = data.draw(
        st.lists(st.lists(cell_text, min_size=num_cols, max_size=num_cols), max_size=8)
    )

    rendered = market_report.md_table(headers, rows)
    lines = rendered.splitlines()
    assert len(lines) == 2 + len(rows)
    for line in lines:
        assert line.startswith("|")
        assert line.endswith("|")
        assert _count_unescaped_pipes(line) == num_cols + 1


def test_movers_table_formats_rows_and_preserves_all_entries() -> None:
    rows = [
        {
            "name": "Elsa",
            "subtitle": "Spirit | Winter",
            "rarity": "Enchanted",
            "set": "The First Chapter",
            "old": 600.0,
            "new": 660.0,
            "chg": 60.0,
            "pct": 10.0,
        },
        {
            "name": "Maleficent",
            "subtitle": "",
            "rarity": "Legendary",
            "set": "Set | 2",
            "old": 40.0,
            "new": 32.0,
            "chg": -8.0,
            "pct": -20.0,
        },
    ]
    table = market_report.movers_table(rows)
    lines = table.splitlines()
    assert lines == [
        "| Card | Rarity | Was | Now | Δ |",
        "| --- | --- | --- | --- | --- |",
        "| 🟢 Elsa — Spirit \\| Winter (The First Chapter) | Enchanted | €600.00 | €660.00 | +60.00 (+10.0%) |",
        "| 🔴 Maleficent (Set \\| 2) | Legendary | €40.00 | €32.00 | -8.00 (-20.0%) |",
    ]


def test_sealed_movers_table_formats_rows_and_preserves_all_entries() -> None:
    rows = [
        {
            "name": "First Chapter | Booster Box",
            "type": "Booster Box",
            "old": 200.0,
            "new": 220.0,
            "chg": 20.0,
            "pct": 10.0,
        },
        {
            "name": "Floodborn Trove",
            "type": "Illumineer's Trove",
            "old": 80.0,
            "new": 70.0,
            "chg": -10.0,
            "pct": -12.5,
        },
    ]
    table = market_report.sealed_movers_table(rows)
    assert table.splitlines() == [
        "| Product | Was | Now | Δ |",
        "| --- | --- | --- | --- |",
        "| 🟢 First Chapter \\| Booster Box | €200.00 | €220.00 | +20.00 (+10.0%) |",
        "| 🔴 Floodborn Trove | €80.00 | €70.00 | -10.00 (-12.5%) |",
    ]


def test_market_overview_with_week_positive_negative_and_missing_prior() -> None:
    cur_avg = {
        1: (600.0, 5),
        2: (400.0, 5),
        3: (180.0, 4),
        4: (50.0, 3),
    }
    prev_avg = {
        1: (500.0, 5),
        2: (300.0, 5),
        3: (200.0, 4),
    }
    meta = {
        1: {"rarity": "Enchanted"},
        2: {"rarity": "Enchanted"},
        3: {"rarity": "Legendary"},
        4: {"rarity": "Promo"},
    }
    table = market_report.market_overview(cur_avg, prev_avg, meta)
    assert table.splitlines() == [
        "| Rarity | Cards | Avg value | Δ w/w |",
        "| --- | --- | --- | --- |",
        "| Enchanted | 2 | €1,000 | +€200 (+25.0%) |",
        "| Promo | 1 | €50 | — |",
        "| Legendary | 1 | €180 | -€20 (-10.0%) |",
    ]


def test_market_overview_matched_peers_and_flat_vs_missing_baseline() -> None:
    cur_avg = {
        1: (600.0, 5),
        2: (400.0, 5),
        3: (100.0, 4),
        4: (50.0, 3),
        5: (200.0, 3),
    }
    prev_avg = {
        1: (500.0, 5),
        99: (300.0, 5),
        3: (100.0, 4),
        5: (0.0, 3),
    }
    meta = {
        1: {"rarity": "Enchanted"},
        2: {"rarity": "Enchanted"},
        99: {"rarity": "Enchanted"},
        3: {"rarity": "Epic"},
        4: {"rarity": "Promo"},
        5: {"rarity": "Iconic"},
    }
    table = market_report.market_overview(cur_avg, prev_avg, meta)
    assert table.splitlines() == [
        "| Rarity | Cards | Avg value | Δ w/w |",
        "| --- | --- | --- | --- |",
        "| Iconic | 1 | €200 | — |",
        "| Enchanted | 2 | €1,000 | +€100 (+20.0%) |",
        "| Epic | 1 | €100 | +€0 (+0.0%) |",
        "| Promo | 1 | €50 | — |",
    ]


@settings(max_examples=50)
@given(
    matched_cur=st.floats(min_value=2.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
    matched_prev=st.floats(min_value=2.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
    new_card_price=st.floats(min_value=2.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
    dropped_card_price=st.floats(min_value=2.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
)
def test_market_overview_unmatched_cards_do_not_change_peer_delta(
    matched_cur: float,
    matched_prev: float,
    new_card_price: float,
    dropped_card_price: float,
) -> None:
    meta = {
        1: {"rarity": "Enchanted"},
        2: {"rarity": "Enchanted"},
        3: {"rarity": "Enchanted"},
    }
    baseline = market_report.market_overview({1: (matched_cur, 5)}, {1: (matched_prev, 5)}, meta)
    with_unmatched = market_report.market_overview(
        {1: (matched_cur, 5), 2: (new_card_price, 3)},
        {1: (matched_prev, 5), 3: (dropped_card_price, 4)},
        meta,
    )
    base_cells = [c.strip() for c in baseline.splitlines()[2].strip("|").split("|")]
    unmatched_cells = [c.strip() for c in with_unmatched.splitlines()[2].strip("|").split("|")]
    assert base_cells[0] == unmatched_cells[0] == "Enchanted"
    assert base_cells[1] == "1"
    assert unmatched_cells[1] == "2"
    assert unmatched_cells[2] == f"€{matched_cur + new_card_price:,.0f}"
    assert unmatched_cells[3] == base_cells[3]


def test_all_time_lows_enforces_and_documents_min_ten_snapshots(
    tmp_path: pathlib.Path,
    monkeypatch: Any,
) -> None:
    doc = market_report.all_time_lows.__doc__ or ""
    assert "min 10 snapshots" in doc
    assert "min 3 snapshots" not in doc

    db_file = tmp_path / "atl.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(market_report, "DB_PATH", db_file)
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 1001,
            "name": "The First Chapter",
            "code": "1TFC",
            "release_date": "2023-08-18",
            "card_count": 216,
        }
    )
    nine_snap_id = database.upsert_card(
        {
            "cardmarket_id": 2101,
            "name": "Nine Snaps",
            "card_number": "207",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )
    ten_snap_id = database.upsert_card(
        {
            "cardmarket_id": 2102,
            "name": "Ten Snaps",
            "card_number": "208",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )

    latest = date(2026, 8, 20)
    for offset in range(9):
        snap_date = (latest - timedelta(days=offset)).isoformat()
        price = 50.0 if offset == 0 else 80.0
        database.record_snapshot(nine_snap_id, "cardmarket", price, "EUR", snapshot_date=snap_date)
    for offset in range(10):
        snap_date = (latest - timedelta(days=offset)).isoformat()
        price = 60.0 if offset == 0 else 90.0
        database.record_snapshot(ten_snap_id, "cardmarket", price, "EUR", snapshot_date=snap_date)

    conn = market_report.get_conn()
    try:
        meta = market_report.card_meta(conn)
        lows = market_report.all_time_lows(conn, "2026-08-20", meta)
    finally:
        conn.close()

    assert [row["name"] for row in lows] == ["Ten Snaps"]
    assert lows[0]["price"] == 60.0


def test_market_overview_empty_and_no_week() -> None:
    assert market_report.market_overview({}, {}, {}).splitlines() == [
        "| Rarity | Cards | Avg value | Δ w/w |",
        "| --- | --- | --- | --- |",
    ]
    assert market_report.market_overview_no_week({}, {}).splitlines() == [
        "| Rarity | Cards | Avg value |",
        "| --- | --- | --- |",
    ]

    cur_avg = {1: (1200.0, 2), 2: (30.0, 2), 3: (20.0, 2)}
    meta = {
        1: {"rarity": "Iconic"},
        2: {"rarity": "Legendary"},
        3: {"rarity": "Legendary"},
    }
    assert market_report.market_overview_no_week(cur_avg, meta).splitlines() == [
        "| Rarity | Cards | Avg value |",
        "| --- | --- | --- |",
        "| Iconic | 1 | €1,200 |",
        "| Legendary | 2 | €50 |",
    ]


def test_build_report_renders_all_sections_as_markdown_tables(
    tmp_path: pathlib.Path,
    monkeypatch: Any,
) -> None:
    db_file = tmp_path / "full_report.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(market_report, "DB_PATH", db_file)
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 1001,
            "name": "The First Chapter",
            "code": "1TFC",
            "release_date": "2023-08-18",
            "card_count": 216,
        }
    )
    gainer_id = database.upsert_card(
        {
            "cardmarket_id": 2001,
            "name": "Elsa | Promo",
            "subtitle": "Spirit of Winter",
            "card_number": "207",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )
    loser_low_id = database.upsert_card(
        {
            "cardmarket_id": 2002,
            "name": "Belle",
            "subtitle": "Strange but Special",
            "card_number": "214",
            "rarity": "Legendary",
            "set_id": set_id,
        }
    )
    junk_id = database.upsert_card(
        {
            "cardmarket_id": 2003,
            "name": "Junk Card",
            "card_number": "215",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )

    box_id = database.upsert_sealed_product(
        {
            "cardmarket_id": 3001,
            "name": "TFC | Booster Box",
            "product_type": "Booster Box",
            "set_name": "The First Chapter",
        }
    )
    trove_id = database.upsert_sealed_product(
        {
            "cardmarket_id": 3002,
            "name": "TFC Illumineer's Trove",
            "product_type": "Illumineer's Trove",
            "set_name": "The First Chapter",
        }
    )
    deck_id = database.upsert_sealed_product(
        {
            "cardmarket_id": 3003,
            "name": "TFC Starter Deck",
            "product_type": "Starter Deck",
            "set_name": "The First Chapter",
        }
    )

    latest = date(2026, 8, 20)
    for offset in range(13, -1, -1):
        snap_date = (latest - timedelta(days=offset)).isoformat()
        in_prev_week = offset >= 7

        elsa_price = 500.0 if in_prev_week else (600.0 if offset > 0 else 720.0)
        elsa_avail = 25 if offset > 0 else 10
        database.record_snapshot(
            gainer_id,
            "cardmarket",
            elsa_price,
            "EUR",
            snapshot_date=snap_date,
            available_items=elsa_avail,
        )

        belle_price = 80.0 if in_prev_week else (50.0 if offset > 0 else 40.0)
        database.record_snapshot(
            loser_low_id,
            "cardmarket",
            belle_price,
            "EUR",
            snapshot_date=snap_date,
            available_items=15,
        )

        database.record_snapshot(
            junk_id,
            "cardmarket",
            25000.0 if not in_prev_week else 100.0,
            "EUR",
            snapshot_date=snap_date,
            available_items=2,
        )

        box_price = 200.0 if in_prev_week else (240.0 if offset > 0 else 280.0)
        database.record_sealed_snapshot(box_id, "cardmarket", box_price, "EUR", snapshot_date=snap_date)

        trove_price = 100.0 if in_prev_week else (80.0 if offset > 0 else 65.0)
        database.record_sealed_snapshot(trove_id, "cardmarket", trove_price, "EUR", snapshot_date=snap_date)

        database.record_sealed_snapshot(deck_id, "cardmarket", 20.0 + offset, "EUR", snapshot_date=snap_date)

    report = market_report.build_report("2026-08-20")

    report_lines = report.splitlines()
    assert "| Card | Rarity | Was | Now | Δ |" in report_lines
    assert "| Product | Was | Now | Δ |" in report_lines
    assert "| Card | Rarity | Price |" in report_lines
    assert "| Booster Box | 7d avg |" in report_lines
    assert "| Card | Rarity | Listings | Price |" in report_lines
    assert "<b>Market overview (7d avg tracked value, w/w):</b>" in report_lines
    assert "| Rarity | Cards | Avg value | Δ w/w |" in report_lines
    assert "| Rarity | Cards | Avg value |" not in report_lines
    assert "| Enchanted | 1 | €617 | +€117 (+23.4%) |" in report_lines
    assert "| Legendary | 1 | €49 | -€31 (-39.3%) |" in report_lines

    assert "Elsa \\| Promo — Spirit of Winter (The First Chapter)" in report
    assert "TFC \\| Booster Box" in report
    assert "Belle — Strange but Special (The First Chapter) | Legendary | €40.00 |" in report
    assert "Elsa \\| Promo — Spirit of Winter | Enchanted | 25 → 10 | €720.00 |" in report

    assert "Junk Card" not in report
    assert "Starter Deck" not in report
    assert "\n• " not in report

    for line in report.splitlines():
        if line.startswith("|"):
            assert line.endswith("|")


def test_build_report_no_prior_week_uses_three_column_overview(
    tmp_path: pathlib.Path,
    monkeypatch: Any,
) -> None:
    db_file = tmp_path / "two_day_report.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(market_report, "DB_PATH", db_file)
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 1001,
            "name": "The First Chapter",
            "code": "1TFC",
            "release_date": "2023-08-18",
            "card_count": 216,
        }
    )
    card_id = database.upsert_card(
        {
            "cardmarket_id": 2001,
            "name": "Elsa",
            "subtitle": "Spirit of Winter",
            "card_number": "207",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )
    database.record_snapshot(card_id, "cardmarket", 600.0, "EUR", snapshot_date="2026-08-09", available_items=20)
    database.record_snapshot(card_id, "cardmarket", 660.0, "EUR", snapshot_date="2026-08-10", available_items=18)

    report = market_report.build_report("2026-08-10")

    assert "<b>Market overview (7d avg tracked value):</b>" in report
    assert "<b>Market overview (7d avg tracked value, w/w):</b>" not in report
    assert "w/w" not in report
    assert "| Rarity | Cards | Avg value |" in report
    assert "| Rarity | Cards | Avg value | Δ w/w |" not in report
    assert "| Enchanted | 1 | €630 |" in report
    assert "Week-on-week" not in report
    assert "\n• " not in report


def test_build_report_market_overview_handles_new_card_and_zero_peer_rarity(
    tmp_path: pathlib.Path,
    monkeypatch: Any,
) -> None:
    db_file = tmp_path / "peer_parity.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(market_report, "DB_PATH", db_file)
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 1001,
            "name": "The First Chapter",
            "code": "1TFC",
            "release_date": "2023-08-18",
            "card_count": 216,
        }
    )
    matched_enchanted = database.upsert_card(
        {
            "cardmarket_id": 2201,
            "name": "Elsa",
            "card_number": "207",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )
    new_enchanted = database.upsert_card(
        {
            "cardmarket_id": 2202,
            "name": "Stitch",
            "card_number": "208",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )
    new_promo = database.upsert_card(
        {
            "cardmarket_id": 2203,
            "name": "Mickey Promo",
            "card_number": "P1",
            "rarity": "Promo",
            "set_id": set_id,
        }
    )

    latest = date(2026, 8, 20)
    for offset in range(13, -1, -1):
        snap_date = (latest - timedelta(days=offset)).isoformat()
        in_prev_week = offset >= 7
        database.record_snapshot(
            matched_enchanted,
            "cardmarket",
            500.0 if in_prev_week else 600.0,
            "EUR",
            snapshot_date=snap_date,
        )
        if not in_prev_week:
            database.record_snapshot(
                new_enchanted,
                "cardmarket",
                400.0,
                "EUR",
                snapshot_date=snap_date,
            )
            database.record_snapshot(
                new_promo,
                "cardmarket",
                50.0,
                "EUR",
                snapshot_date=snap_date,
            )

    report = market_report.build_report("2026-08-20")
    report_lines = report.splitlines()

    assert "<b>Market overview (7d avg tracked value, w/w):</b>" in report_lines
    assert "| Enchanted | 2 | €1,000 | +€100 (+20.0%) |" in report_lines
    assert "| Promo | 1 | €50 | — |" in report_lines
