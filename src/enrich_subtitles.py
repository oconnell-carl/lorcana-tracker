"""Enrich cards table with subtitle data from the official Ravensburger Lorcana API.

The RapidAPI Cardmarket endpoint only returns the character name (e.g. "Monterey Jack")
without the subtitle (e.g. "Good-Hearted Ranger"). The official Ravensburger API at
api.lorcana.ravensburger.com returns the subtitle as a separate field, and includes
ALL cards (including Epic/Enchanted/Iconic variants and promos).

This script:
1. Adds `subtitle` and `full_name` columns to the cards table (if missing).
2. Fetches all cards from the Ravensburger API (free, no key needed).
3. Matches cards by set number + card number (parsed from card_identifier).
4. Updates each card with the subtitle and full name.

Usage:
    python -m src.enrich_subtitles          # fetch + update
    python -m src.enrich_subtitles --dry-run # show what would change
"""

import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

import httpx

from src.database import _add_column_if_missing, get_conn

log = logging.getLogger("lorcana.enrich")

RAVENSBURGER_TOKEN_URL = "https://sso.ravensburger.de/token"
RAVENSBURGER_CATALOG_URL = "https://api.lorcana.ravensburger.com/v3/catalog/en"
RAVENSBURGER_AUTH = "Basic bG9yY2FuYS1hcGktcmVhZDpFdkJrMzJkQWtkMzludWt5QVNIMHc2X2FJcVZEcHpJenVrS0lxcDlBNXRlb2c5R3JkQ1JHMUFBaDVSendMdERkYlRpc2k3THJYWDl2Y0FkSTI4S096dw=="
UNITY_VERSION = "2022.3.51f1"

_NUMBERED_SET_CODE_RE = re.compile(r"^(\d+)[A-Za-z]")
_QUEST_SET_CODE_RE = re.compile(r"^QU(\d+)$", re.IGNORECASE)
_RAVENSBURGER_SET_ID_RE = re.compile(r"^set(\d+)$", re.IGNORECASE)
_RAVENSBURGER_QUEST_ID_RE = re.compile(r"^quest(\d+)$", re.IGNORECASE)


def _normalize_set_name(name: str | None) -> str:
    if not name:
        return ""
    return name.strip().lower().replace("\u2019", "'")


def build_set_name_lookup(card_sets: list[dict[str, Any]]) -> dict[str, int | str]:
    """Build normalized set name -> set_num lookup from Ravensburger card_sets."""
    lookup: dict[str, int | str] = {}
    for card_set in card_sets:
        if not isinstance(card_set, dict):
            continue
        raw_id = str(card_set.get("id") or "").strip()
        norm_name = _normalize_set_name(card_set.get("name"))
        if not raw_id or not norm_name:
            continue
        set_match = _RAVENSBURGER_SET_ID_RE.match(raw_id)
        if set_match:
            lookup[norm_name] = int(set_match.group(1))
            continue
        quest_match = _RAVENSBURGER_QUEST_ID_RE.match(raw_id)
        if quest_match:
            lookup[norm_name] = f"Q{int(quest_match.group(1))}"
    return lookup


def resolve_set_num(
    set_code: str | None,
    set_name: str | None = None,
    name_to_num: dict[str, int | str] | None = None,
) -> int | str | None:
    """Resolve a Cardmarket set code or name to a Ravensburger set identifier.

    Handles numbered main sets (e.g. '1TFC' -> 1, '13ATV' -> 13, '14HYP' -> 14),
    quest sets (e.g. 'QU1' -> 'Q1', 'QU3' -> 'Q3'), and falls back to normalized
    set name matching when set_code is missing or unmapped.
    """
    code = (set_code or "").strip()
    if code:
        num_match = _NUMBERED_SET_CODE_RE.match(code)
        if num_match:
            return int(num_match.group(1))
        quest_match = _QUEST_SET_CODE_RE.match(code)
        if quest_match:
            return f"Q{int(quest_match.group(1))}"
    if name_to_num and set_name:
        return name_to_num.get(_normalize_set_name(set_name))
    return None


def _get_ravensburger_token() -> str:
    """Get an OAuth token from the Ravensburger SSO."""
    resp = httpx.post(
        RAVENSBURGER_TOKEN_URL,
        headers={
            "authorization": RAVENSBURGER_AUTH,
            "content-type": "application/x-www-form-urlencoded",
            "user-agent": f"UnityPlayer/{UNITY_VERSION} (UnityWebRequest/1.0, libcurl/8.10.1-DEV)",
            "x-unity-version": UNITY_VERSION,
        },
        data={"grant_type": "client_credentials"},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def fetch_ravensburger_catalog() -> tuple[list[dict[str, Any]], dict[str, int | str]]:
    """Fetch cards and set-name lookup from the official Ravensburger Lorcana API."""
    log.info("Fetching token from Ravensburger SSO...")
    token = _get_ravensburger_token()

    log.info("Fetching card catalog from Ravensburger API...")
    resp = httpx.get(
        RAVENSBURGER_CATALOG_URL,
        headers={
            "authorization": f"Bearer {token}",
            "user-agent": f"UnityPlayer/{UNITY_VERSION} (UnityWebRequest/1.0, libcurl/8.10.1-DEV)",
            "x-unity-version": UNITY_VERSION,
        },
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()

    cards_dict = data.get("cards", {})
    all_cards: list[dict[str, Any]] = []
    for _category, cards in cards_dict.items():
        all_cards.extend(cards)

    name_to_num = build_set_name_lookup(data.get("card_sets", []))
    log.info(
        "Received %d cards and %d set mappings from Ravensburger API",
        len(all_cards),
        len(name_to_num),
    )
    return all_cards, name_to_num


def fetch_ravensburger_cards() -> list[dict[str, Any]]:
    """Fetch all cards from the official Ravensburger Lorcana API."""
    cards, _name_to_num = fetch_ravensburger_catalog()
    return cards


def parse_card_identifier(identifier: str) -> tuple[int | None, Any | None]:
    """Parse '205/204 EN 12' -> (card_num=205, set_num=12).
    Also handles '53/P3 EN 12' -> (53, 12).
    Also handles '18/35 EN Q2' -> (18, 'Q2').
    Returns (None, None) if unparseable.
    """
    if not identifier:
        return None, None
    parts = identifier.strip().split()
    if len(parts) < 3:
        return None, None
    try:
        card_num = int(parts[0].split("/")[0])
    except (ValueError, IndexError):
        return None, None
    set_part = parts[-1]
    if set_part.isdigit():
        return card_num, int(set_part)
    if set_part.startswith("Q") and set_part[1:].isdigit():
        return card_num, set_part
    return None, None


def _is_base_set_identifier(identifier: str) -> bool:
    """Return True when the card identifier has a numeric set total (e.g. '1/204 EN 14')."""
    parts = identifier.strip().split()
    if not parts or "/" not in parts[0]:
        return False
    denom = parts[0].split("/", 1)[1]
    return denom.isdigit()


def build_lookup(ravensburger_cards: list[dict[str, Any]]) -> dict[tuple[Any, int], dict[str, str]]:
    """Build a lookup dict keyed by (set_num, card_num) -> {full_name, subtitle, name}.

    Numeric-denominator base cards (e.g. '1/204 EN 14') take precedence over
    promo/special-denominator variants (e.g. '1/RPH EN 14', '1/P4 EN 14').
    """
    lookup: dict[tuple[Any, int], dict[str, str]] = {}
    is_base_entry: dict[tuple[Any, int], bool] = {}
    for card in ravensburger_cards:
        identifier = card.get("card_identifier", "")
        card_num, set_num = parse_card_identifier(identifier)
        if card_num is None or set_num is None:
            continue

        name = card.get("name", "")
        subtitle = card.get("subtitle", "") or ""
        full_name = f"{name} - {subtitle}" if subtitle else name
        is_base = _is_base_set_identifier(identifier)

        key = (set_num, card_num)
        if key not in lookup or (is_base and not is_base_entry.get(key, False)):
            lookup[key] = {
                "full_name": full_name,
                "name": name,
                "subtitle": subtitle,
            }
            is_base_entry[key] = is_base

    return lookup


def run_enrichment(dry_run: bool = False) -> None:
    """Add subtitle columns and enrich all matching cards."""
    with get_conn() as conn:
        _add_column_if_missing(conn, "cards", "subtitle", "TEXT")
        _add_column_if_missing(conn, "cards", "full_name", "TEXT")
        conn.commit()
    log.info("Migration: subtitle + full_name columns ensured on cards table")

    ravensburger_cards, name_to_num = fetch_ravensburger_catalog()
    lookup = build_lookup(ravensburger_cards)
    log.info("Lookup built: %d entries", len(lookup))

    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT c.id, c.name, c.card_number, c.subtitle, c.full_name,
                   s.code AS set_code, s.name AS set_name
            FROM cards c
            JOIN sets s ON c.set_id = s.id
            """
        ).fetchall()
        log.info("Database has %d cards across sets", len(rows))

        matched = 0
        updated = 0
        skipped_already = 0
        no_match = 0

        for row in rows:
            set_code = row["set_code"]
            set_name = row["set_name"]
            card_number = row["card_number"]
            set_num = resolve_set_num(set_code, set_name, name_to_num)

            if not set_num:
                no_match += 1
                continue

            try:
                card_num_int = int(str(card_number).strip())
            except (ValueError, TypeError):
                no_match += 1
                continue

            key = (set_num, card_num_int)
            api_card = lookup.get(key)

            if not api_card:
                no_match += 1
                continue

            matched += 1

            if row["subtitle"] == api_card["subtitle"] and row["full_name"] == api_card["full_name"]:
                skipped_already += 1
                continue

            if dry_run:
                old_subtitle = row["subtitle"] or "(none)"
                old_full = row["full_name"] or "(none)"
                log.info(
                    "  UPDATE card %s (#%s): subtitle '%s'->'%s', full_name '%s'->'%s'",
                    row["name"], card_number, old_subtitle,
                    api_card["subtitle"], old_full, api_card["full_name"],
                )
                updated += 1
                continue

            conn.execute(
                """
                UPDATE cards
                SET subtitle = ?, full_name = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    api_card["subtitle"],
                    api_card["full_name"],
                    datetime.now(UTC).isoformat(),
                    row["id"],
                ),
            )
            updated += 1

        if not dry_run:
            conn.commit()

    log.info("=== Enrichment Summary ===")
    log.info("Total cards in DB: %d", len(rows))
    log.info("Matched to Ravensburger API: %d", matched)
    log.info("Updated: %d", updated)
    log.info("Already enriched (skipped): %d", skipped_already)
    log.info("No match (promo/quest/parse): %d", no_match)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    dry_run = "--dry-run" in sys.argv
    run_enrichment(dry_run=dry_run)


if __name__ == "__main__":
    main()
