"""SQLite database layer for storing Lorcana card data and price snapshots."""

import json as _json
import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

log = logging.getLogger("lorcana.database")

DB_PATH = os.environ.get(
    "LORCANA_DB_PATH",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "prices.db"),
)

DEFAULT_DAILY_API_LIMIT = 100

DAILY_API_LIMIT_ENV = "LORCANA_DAILY_API_LIMIT"


def _ensure_dir() -> None:
    parent = os.path.dirname(DB_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    _ensure_dir()
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """Add a column to a table if it doesn't already exist (ALTER TABLE migration)."""
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db() -> None:
    """Create all tables if they don't exist, then run migrations."""
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sets (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                cardmarket_id INTEGER UNIQUE,
                name          TEXT NOT NULL,
                code          TEXT,
                release_date  TEXT,
                card_count    INTEGER DEFAULT 0,
                logo          TEXT,
                updated_at    TEXT
            );

            CREATE TABLE IF NOT EXISTS cards (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                cardmarket_id INTEGER UNIQUE,
                name          TEXT NOT NULL,
                card_number   TEXT,
                rarity        TEXT,
                set_id        INTEGER REFERENCES sets(id) ON DELETE CASCADE,
                image_url     TEXT,
                created_at    TEXT DEFAULT (datetime('now')),
                updated_at    TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_cards_set_id ON cards(set_id);
            CREATE INDEX IF NOT EXISTS idx_cards_name ON cards(name);

            CREATE TABLE IF NOT EXISTS price_snapshots (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                card_id        INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                source         TEXT NOT NULL,   -- 'cardmarket' | 'tcgplayer' | 'psa10'
                price          REAL,
                currency       TEXT,
                snapshot_date  TEXT NOT NULL,   -- YYYY-MM-DD
                created_at     TEXT DEFAULT (datetime('now')),
                UNIQUE(card_id, source, snapshot_date)
            );
            CREATE INDEX IF NOT EXISTS idx_snap_card ON price_snapshots(card_id);
            CREATE INDEX IF NOT EXISTS idx_snap_date ON price_snapshots(snapshot_date);

            CREATE TABLE IF NOT EXISTS sealed_products (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                cardmarket_id INTEGER UNIQUE,
                name          TEXT NOT NULL,
                slug          TEXT,
                product_type  TEXT,
                set_name      TEXT,
                image_url     TEXT,
                tcggo_url     TEXT,
                cardmarket_url TEXT,
                created_at    TEXT DEFAULT (datetime('now')),
                updated_at    TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_sealed_type ON sealed_products(product_type);
            CREATE INDEX IF NOT EXISTS idx_sealed_set ON sealed_products(set_name);
            CREATE INDEX IF NOT EXISTS idx_sealed_name ON sealed_products(name);

            CREATE TABLE IF NOT EXISTS sealed_price_snapshots (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id      INTEGER NOT NULL REFERENCES sealed_products(id) ON DELETE CASCADE,
                source          TEXT NOT NULL,           -- 'cardmarket'
                price           REAL,
                currency        TEXT,
                lowest_EU_only  REAL,
                lowest_DE       REAL,
                lowest_FR       REAL,
                lowest_IT       REAL,
                avg_7d          REAL,
                avg_30d         REAL,
                available_items INTEGER,
                snapshot_date   TEXT NOT NULL,           -- YYYY-MM-DD
                created_at      TEXT DEFAULT (datetime('now')),
                UNIQUE(product_id, source, snapshot_date)
            );
            CREATE INDEX IF NOT EXISTS idx_sealed_snap_product ON sealed_price_snapshots(product_id);
            CREATE INDEX IF NOT EXISTS idx_sealed_snap_date ON sealed_price_snapshots(snapshot_date);

            CREATE TABLE IF NOT EXISTS api_daily_usage (
                usage_date TEXT PRIMARY KEY,
                call_count INTEGER NOT NULL DEFAULT 0 CHECK (call_count >= 0),
                updated_at TEXT
            );
            """
        )
        _add_column_if_missing(conn, "price_snapshots", "avg_7d", "REAL")
        _add_column_if_missing(conn, "price_snapshots", "avg_30d", "REAL")
        _add_column_if_missing(conn, "price_snapshots", "available_items", "INTEGER")
        _add_column_if_missing(conn, "price_snapshots", "lowest_near_mint_raw", "REAL")
        _add_column_if_missing(conn, "cards", "subtitle", "TEXT")
        _add_column_if_missing(conn, "cards", "full_name", "TEXT")
        _add_column_if_missing(conn, "sets", "priority_pages", "TEXT")


def get_learned_priority_pages(set_id: int) -> list[int]:
    """Return pages we have observed to contain priority-rarity cards for a set.

    Learned at fetch time (record_priority_page). Empty list if nothing learned.
    """
    with get_conn() as conn:
        row = conn.execute("SELECT priority_pages FROM sets WHERE id=?", (set_id,)).fetchone()
        if not row or not row["priority_pages"]:
            return []
        try:
            pages = _json.loads(row["priority_pages"])
            return sorted(int(p) for p in pages if isinstance(p, int) or str(p).isdigit())
        except Exception:
            return []


def record_priority_page(set_id: int, page: int) -> None:
    """Record that a given page of a set's card listing contains priority-rarity cards."""
    existing = get_learned_priority_pages(set_id)
    if page in existing:
        return
    existing.append(page)
    with get_conn() as conn:
        conn.execute(
            "UPDATE sets SET priority_pages=? WHERE id=?",
            (_json.dumps(sorted(existing)), set_id),
        )


def upsert_set(s: dict[str, Any]) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO sets (cardmarket_id, name, code, release_date, card_count, logo, updated_at)
            VALUES (:cardmarket_id, :name, :code, :release_date, :card_count, :logo, :updated_at)
            ON CONFLICT(cardmarket_id) DO UPDATE SET
                name=excluded.name,
                code=CASE WHEN excluded.code IS NOT NULL AND excluded.code != '' THEN excluded.code ELSE sets.code END,
                release_date=COALESCE(NULLIF(excluded.release_date, ''), sets.release_date),
                card_count=CASE WHEN excluded.card_count > 0 THEN excluded.card_count ELSE sets.card_count END,
                logo=COALESCE(excluded.logo, sets.logo),
                updated_at=excluded.updated_at
            """,
            {
                "cardmarket_id": s.get("cardmarket_id") or s.get("id"),
                "name": s.get("name", ""),
                "code": s.get("code"),
                "release_date": s.get("release_date"),
                "card_count": s.get("card_count", 0),
                "logo": s.get("logo"),
                "updated_at": datetime.now(UTC).isoformat(),
            },
        )
        if cur.lastrowid and cur.rowcount == 1:
            return cur.lastrowid
        row = conn.execute(
            "SELECT id FROM sets WHERE cardmarket_id=?", (s.get("cardmarket_id") or s.get("id"),)
        ).fetchone()
        return row["id"]


def update_set_card_count(set_id: int, card_count: int) -> None:
    """Update sets.card_count when a larger positive count is observed."""
    if card_count <= 0:
        return
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE sets
            SET card_count = ?, updated_at = ?
            WHERE id = ? AND (card_count IS NULL OR card_count < ?)
            """,
            (card_count, datetime.now(UTC).isoformat(), set_id, card_count),
        )


def get_card_count_in_set(set_id: int) -> int:
    """Return the number of cards currently stored for a set."""
    with get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM cards WHERE set_id=?", (set_id,)).fetchone()
        return int(row["n"]) if row else 0


def get_sets() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM sets ORDER BY release_date DESC, name").fetchall()
        return [dict(r) for r in rows]


def get_set(set_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM sets WHERE id=?", (set_id,)).fetchone()
        return dict(row) if row else None


def upsert_card(c: dict[str, Any]) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO cards (cardmarket_id, name, card_number, rarity, set_id, image_url, subtitle, full_name, updated_at)
            VALUES (:cardmarket_id, :name, :card_number, :rarity, :set_id, :image_url, :subtitle, :full_name, :updated_at)
            ON CONFLICT(cardmarket_id) DO UPDATE SET
                name=excluded.name, card_number=excluded.card_number,
                rarity=excluded.rarity, set_id=excluded.set_id,
                image_url=excluded.image_url, updated_at=excluded.updated_at
            """,
            {
                "cardmarket_id": c.get("cardmarket_id") or c.get("id"),
                "name": c.get("name", ""),
                "card_number": c.get("card_number") or c.get("number"),
                "rarity": c.get("rarity"),
                "set_id": c.get("set_id"),
                "image_url": c.get("image_url"),
                "subtitle": c.get("subtitle"),
                "full_name": c.get("full_name"),
                "updated_at": datetime.now(UTC).isoformat(),
            },
        )
        if cur.lastrowid and cur.rowcount == 1:
            return cur.lastrowid
        row = conn.execute(
            "SELECT id FROM cards WHERE cardmarket_id=?",
            (c.get("cardmarket_id") or c.get("id"),),
        ).fetchone()
        return row["id"]


def get_cards_in_set(set_id: int) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM cards WHERE set_id=? ORDER BY card_number", (set_id,)
        ).fetchall()
        return [dict(r) for r in rows]


def get_card(card_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
        return dict(row) if row else None


def search_cards(query: str, limit: int = 20) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT c.*, s.name AS set_name FROM cards c "
            "LEFT JOIN sets s ON c.set_id=s.id "
            "WHERE c.name LIKE ? COLLATE NOCASE ORDER BY c.name LIMIT ?",
            (f"%{query}%", limit),
        ).fetchall()
        return [dict(r) for r in rows]


def record_snapshot(card_id: int, source: str, price: float | None, currency: str,
                    snapshot_date: str | None = None,
                    avg_7d: float | None = None,
                    avg_30d: float | None = None,
                    available_items: int | None = None,
                    lowest_near_mint_raw: float | None = None) -> None:
    if price is None:
        return
    snapshot_date = snapshot_date or datetime.now(UTC).date().isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO price_snapshots (card_id, source, price, currency, snapshot_date,
                                         avg_7d, avg_30d, available_items, lowest_near_mint_raw)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(card_id, source, snapshot_date) DO UPDATE SET
                price=excluded.price, currency=excluded.currency,
                avg_7d=excluded.avg_7d, avg_30d=excluded.avg_30d,
                available_items=excluded.available_items,
                lowest_near_mint_raw=excluded.lowest_near_mint_raw
            """,
            (card_id, source, price, currency, snapshot_date,
             avg_7d, avg_30d, available_items, lowest_near_mint_raw),
        )


def record_card_prices(
    card_id: int,
    prices: dict[str, Any],
    snapshot_date: str | None = None,
) -> int:
    """Record cardmarket, tcgplayer, and psa10 snapshots from a normalised prices dict.

    Prefers Cardmarket lowest_near_mint_EU_only over raw lowest_near_mint when present.
    Returns the number of snapshots recorded.
    """
    recorded = 0
    cm = prices.get("cardmarket")
    if isinstance(cm, dict):
        eu_price = cm.get("lowest_near_mint_EU_only")
        raw_price = cm.get("lowest_near_mint")
        price_to_store = eu_price if eu_price is not None else raw_price
        if price_to_store is not None:
            record_snapshot(
                card_id,
                "cardmarket",
                price_to_store,
                cm.get("currency", "EUR"),
                snapshot_date=snapshot_date,
                avg_7d=cm.get("7d_average"),
                avg_30d=cm.get("30d_average"),
                available_items=cm.get("available_items"),
                lowest_near_mint_raw=raw_price,
            )
            recorded += 1

    tp = prices.get("tcgplayer")
    if isinstance(tp, dict) and tp.get("market_price") is not None:
        record_snapshot(
            card_id,
            "tcgplayer",
            tp["market_price"],
            tp.get("currency", "USD"),
            snapshot_date=snapshot_date,
        )
        recorded += 1

    psa = prices.get("psa10")
    if isinstance(psa, dict) and psa.get("price") is not None:
        record_snapshot(
            card_id,
            "psa10",
            psa["price"],
            psa.get("currency", "EUR"),
            snapshot_date=snapshot_date,
        )
        recorded += 1

    return recorded


def get_latest_prices(card_id: int) -> dict[str, dict[str, Any]]:
    """Return latest snapshot per source, e.g. {'cardmarket': {...}, 'tcgplayer': {...}}."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT p.* FROM price_snapshots p
            JOIN (
                SELECT source, MAX(snapshot_date) AS maxd
                FROM price_snapshots WHERE card_id=? GROUP BY source
            ) m ON p.source=m.source AND p.snapshot_date=m.maxd
            WHERE p.card_id=?
            """,
            (card_id, card_id),
        ).fetchall()
        return {r["source"]: dict(r) for r in rows}


def get_history(card_id: int, source: str | None = None, days: int | None = None) -> list[dict[str, Any]]:
    sql = ("SELECT source, price, currency, snapshot_date, avg_7d, avg_30d, "
           "available_items, lowest_near_mint_raw "
           "FROM price_snapshots WHERE card_id=?")
    params: list[Any] = [card_id]
    if source:
        sql += " AND source=?"
        params.append(source)
    if days:
        sql += " AND snapshot_date >= ?"
        params.append((datetime.now(UTC) - timedelta(days=days)).date().isoformat())
    sql += " ORDER BY snapshot_date ASC"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


def all_card_ids() -> list[int]:
    with get_conn() as conn:
        rows = conn.execute("SELECT id FROM cards ORDER BY id").fetchall()
        return [r["id"] for r in rows]


def get_rarities_in_set(set_id: int) -> list[str]:
    """Return list of distinct rarities present in a set."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT rarity FROM cards WHERE set_id=?", (set_id,)
        ).fetchall()
        return [r["rarity"] for r in rows if r["rarity"]]


def get_priority_card_numbers(set_id: int) -> list[int]:
    """Return card numbers (as ints) of priority rarity cards in a set.

    Priority rarities: Enchanted, Iconic, Epic (matched case-insensitively).
    Used to calculate which API pages contain these cards.
    """
    priority_lower = ("enchanted", "iconic", "epic")
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT card_number FROM cards WHERE set_id=? AND LOWER(rarity) IN ({}) "
            "AND card_number IS NOT NULL".format(",".join("?" * len(priority_lower))),
            [set_id] + list(priority_lower),
        ).fetchall()
        return sorted(int(r["card_number"]) for r in rows if r["card_number"].isdigit())


def snapshot_exists(date_str: str) -> int:
    """How many snapshots exist for a given date (used to skip duplicate runs)."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM price_snapshots WHERE snapshot_date=?", (date_str,)
        ).fetchone()
        return row["n"]


if __name__ == "__main__":
    init_db()
    print(f"Initialized database at {DB_PATH}")


def upsert_sealed_product(p: dict[str, Any]) -> int:
    with get_conn() as conn:
        cm_id = p.get("cardmarket_id") or p.get("id")
        cur = conn.execute(
            """
            INSERT INTO sealed_products
                (cardmarket_id, name, slug, product_type, set_name, image_url,
                 tcggo_url, cardmarket_url, updated_at)
            VALUES (:cardmarket_id, :name, :slug, :product_type, :set_name, :image_url,
                    :tcggo_url, :cardmarket_url, :updated_at)
            ON CONFLICT(cardmarket_id) DO UPDATE SET
                name=excluded.name, slug=excluded.slug,
                product_type=excluded.product_type, set_name=excluded.set_name,
                image_url=excluded.image_url, tcggo_url=excluded.tcggo_url,
                cardmarket_url=excluded.cardmarket_url, updated_at=excluded.updated_at
            """,
            {
                "cardmarket_id": cm_id,
                "name": p.get("name", ""),
                "slug": p.get("slug"),
                "product_type": p.get("product_type"),
                "set_name": p.get("set_name"),
                "image_url": p.get("image_url"),
                "tcggo_url": p.get("tcggo_url"),
                "cardmarket_url": p.get("cardmarket_url"),
                "updated_at": datetime.now(UTC).isoformat(),
            },
        )
        if cur.lastrowid and cur.rowcount == 1:
            return cur.lastrowid
        row = conn.execute(
            "SELECT id FROM sealed_products WHERE cardmarket_id=?", (cm_id,)
        ).fetchone()
        return row["id"]


def get_sealed_products(
    product_type: str | None = None,
    query: str | None = None,
) -> list[dict[str, Any]]:
    """Return sealed products, optionally filtered by type / search."""
    sql = "SELECT * FROM sealed_products WHERE 1=1"
    params: list[Any] = []
    if product_type and product_type != "all":
        sql += " AND product_type=?"
        params.append(product_type)
    if query:
        sql += " AND (name LIKE ? COLLATE NOCASE OR set_name LIKE ? COLLATE NOCASE)"
        q = f"%{query}%"
        params.extend([q, q])
    sql += " ORDER BY product_type, name"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


def get_sealed_product(product_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM sealed_products WHERE id=?", (product_id,)
        ).fetchone()
        return dict(row) if row else None


def search_sealed_products(query: str, limit: int = 20) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM sealed_products WHERE name LIKE ? COLLATE NOCASE "
            "ORDER BY name LIMIT ?",
            (f"%{query}%", limit),
        ).fetchall()
        return [dict(r) for r in rows]


def record_sealed_snapshot(
    product_id: int,
    source: str,
    price: float | None,
    currency: str | None = None,
    lowest_EU_only: float | None = None,
    lowest_DE: float | None = None,
    lowest_FR: float | None = None,
    lowest_IT: float | None = None,
    avg_7d: float | None = None,
    avg_30d: float | None = None,
    available_items: int | None = None,
    snapshot_date: str | None = None,
) -> None:
    if price is None:
        return
    snapshot_date = snapshot_date or datetime.now(UTC).date().isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO sealed_price_snapshots
                (product_id, source, price, currency, lowest_EU_only, lowest_DE,
                 lowest_FR, lowest_IT, avg_7d, avg_30d, available_items, snapshot_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(product_id, source, snapshot_date) DO UPDATE SET
                price=excluded.price, currency=excluded.currency,
                lowest_EU_only=excluded.lowest_EU_only, lowest_DE=excluded.lowest_DE,
                lowest_FR=excluded.lowest_FR, lowest_IT=excluded.lowest_IT,
                avg_7d=excluded.avg_7d, avg_30d=excluded.avg_30d,
                available_items=excluded.available_items
            """,
            (product_id, source, price, currency, lowest_EU_only,
             lowest_DE, lowest_FR, lowest_IT, avg_7d, avg_30d,
             available_items, snapshot_date),
        )


def get_latest_sealed_prices(product_id: int) -> dict[str, dict[str, Any]]:
    """Return latest snapshot per source, e.g. {'cardmarket': {...}}."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT p.* FROM sealed_price_snapshots p
            JOIN (
                SELECT source, MAX(snapshot_date) AS maxd
                FROM sealed_price_snapshots WHERE product_id=? GROUP BY source
            ) m ON p.source=m.source AND p.snapshot_date=m.maxd
            WHERE p.product_id=?
            """,
            (product_id, product_id),
        ).fetchall()
        return {r["source"]: dict(r) for r in rows}


def get_sealed_history(
    product_id: int,
    source: str | None = None,
    days: int | None = None,
) -> list[dict[str, Any]]:
    sql = ("SELECT source, price, currency, snapshot_date, lowest_EU_only, lowest_DE, "
           "lowest_FR, lowest_IT, avg_7d, avg_30d, available_items "
           "FROM sealed_price_snapshots WHERE product_id=?")
    params: list[Any] = [product_id]
    if source:
        sql += " AND source=?"
        params.append(source)
    if days:
        sql += " AND snapshot_date >= ?"
        params.append((datetime.now(UTC) - timedelta(days=days)).date().isoformat())
    sql += " ORDER BY snapshot_date ASC"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


def sealed_snapshot_exists(date_str: str) -> int:
    """How many sealed snapshots exist for a given date (used to skip duplicate runs)."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM sealed_price_snapshots WHERE snapshot_date=?",
            (date_str,),
        ).fetchone()
        return row["n"]


def get_sealed_product_types() -> list[str]:
    """Return distinct product types in the DB (for filter UI)."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT product_type FROM sealed_products "
            "WHERE product_type IS NOT NULL ORDER BY product_type"
        ).fetchall()
        return [r["product_type"] for r in rows]


def utc_today() -> str:
    """Return the current UTC date as YYYY-MM-DD."""
    return datetime.now(UTC).date().isoformat()


def get_daily_api_limit() -> int:
    """Return the configured shared daily RapidAPI ceiling (default 100)."""
    raw = os.environ.get(DAILY_API_LIMIT_ENV, "").strip()
    if not raw:
        return DEFAULT_DAILY_API_LIMIT
    try:
        value = int(raw)
    except ValueError:
        log.warning(
            "Invalid %s=%r; falling back to default %d",
            DAILY_API_LIMIT_ENV,
            raw,
            DEFAULT_DAILY_API_LIMIT,
        )
        return DEFAULT_DAILY_API_LIMIT
    if value < 0:
        log.warning("Negative %s=%d; clamping daily API limit to 0", DAILY_API_LIMIT_ENV, value)
        return 0
    return value


def get_daily_api_usage(usage_date: str | None = None) -> int:
    """Return persisted RapidAPI calls consumed on the given UTC date."""
    day = usage_date or utc_today()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT call_count FROM api_daily_usage WHERE usage_date = ?",
            (day,),
        ).fetchone()
        return int(row["call_count"]) if row else 0


def get_daily_api_remaining(
    daily_limit: int | None = None,
    usage_date: str | None = None,
) -> int:
    """Return remaining shared RapidAPI calls available for the UTC date."""
    ceiling = get_daily_api_limit() if daily_limit is None else daily_limit
    if ceiling < 0:
        raise ValueError("daily_limit must be >= 0")
    return max(0, ceiling - get_daily_api_usage(usage_date=usage_date))


def try_consume_daily_api_call(
    n: int = 1,
    daily_limit: int | None = None,
    usage_date: str | None = None,
) -> tuple[bool, int]:
    """Atomically reserve n RapidAPI calls against the shared SQLite daily ceiling.

    Uses BEGIN IMMEDIATE plus a conditional UPDATE so concurrent processes cannot
    exceed daily_limit. Returns (allowed, current_daily_count).
    """
    if n < 1:
        raise ValueError("n must be >= 1")
    ceiling = get_daily_api_limit() if daily_limit is None else daily_limit
    if ceiling < 0:
        raise ValueError("daily_limit must be >= 0")

    day = usage_date or utc_today()
    now = datetime.now(UTC).isoformat()
    _ensure_dir()
    conn = sqlite3.connect(DB_PATH, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT OR IGNORE INTO api_daily_usage (usage_date, call_count, updated_at)
            VALUES (?, 0, ?)
            """,
            (day, now),
        )
        cur = conn.execute(
            """
            UPDATE api_daily_usage
            SET call_count = call_count + ?, updated_at = ?
            WHERE usage_date = ? AND call_count + ? <= ?
            """,
            (n, now, day, n, ceiling),
        )
        row = conn.execute(
            "SELECT call_count FROM api_daily_usage WHERE usage_date = ?",
            (day,),
        ).fetchone()
        conn.execute("COMMIT")
        current = int(row["call_count"]) if row else 0
        return (cur.rowcount == 1, current)
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


class SharedDailyBudget:
    """Per-run API budget bounded by the shared SQLite daily RapidAPI ceiling."""

    def __init__(
        self,
        limit: int,
        daily_limit: int | None = None,
        usage_date: str | None = None,
        persist: bool = True,
    ) -> None:
        if limit < 0:
            raise ValueError("limit must be >= 0")
        resolved_daily = get_daily_api_limit() if daily_limit is None else daily_limit
        if resolved_daily < 0:
            raise ValueError("daily_limit must be >= 0")
        self.limit = limit
        self.daily_limit = resolved_daily
        self.usage_date = usage_date or utc_today()
        self.persist = persist
        self.used = 0
        self._local_daily_used = 0 if persist else get_daily_api_usage(usage_date=self.usage_date)

    def daily_used(self) -> int:
        if not self.persist:
            return self._local_daily_used
        return get_daily_api_usage(usage_date=self.usage_date)

    def daily_remaining(self) -> int:
        return max(0, self.daily_limit - self.daily_used())

    def remaining(self) -> int:
        return min(max(0, self.limit - self.used), self.daily_remaining())

    def can_spend(self, n: int = 1) -> bool:
        if n < 1:
            raise ValueError("n must be >= 1")
        return self.used + n <= self.limit and self.daily_used() + n <= self.daily_limit

    def try_spend(self, n: int = 1) -> bool:
        if n < 1:
            raise ValueError("n must be >= 1")
        if self.used + n > self.limit:
            return False
        if not self.persist:
            if self._local_daily_used + n > self.daily_limit:
                return False
            self._local_daily_used += n
            self.used += n
            return True
        allowed, total = try_consume_daily_api_call(
            n=n,
            daily_limit=self.daily_limit,
            usage_date=self.usage_date,
        )
        if not allowed:
            log.warning(
                "Shared daily RapidAPI budget reached (%d/%d for %s)",
                total,
                self.daily_limit,
                self.usage_date,
            )
            return False
        self.used += n
        if self.used >= self.limit:
            log.warning(
                "Run API call budget reached (%d/%d; shared daily: %d/%d)",
                self.used,
                self.limit,
                total,
                self.daily_limit,
            )
        elif total >= self.daily_limit:
            log.warning(
                "Shared daily RapidAPI budget reached (%d/%d for %s)",
                total,
                self.daily_limit,
                self.usage_date,
            )
        return True
