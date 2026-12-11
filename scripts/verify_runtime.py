"""End-to-end runtime smoke verifier against an isolated temporary SQLite DB."""

import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time

import httpx

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _seed_database(db_path: pathlib.Path) -> dict[str, int]:
    os.environ["LORCANA_DB_PATH"] = str(db_path)
    sys.path.insert(0, str(REPO_ROOT))
    from src import database

    database.DB_PATH = str(db_path)
    database.init_db()

    set_id = database.upsert_set(
        {
            "cardmarket_id": 9001,
            "name": "The First Chapter",
            "code": "1TFC",
            "release_date": "2023-08-18",
            "card_count": 216,
        }
    )
    elsa_id = database.upsert_card(
        {
            "cardmarket_id": 9101,
            "name": "Elsa",
            "subtitle": "Spirit of Winter",
            "full_name": "Elsa - Spirit of Winter",
            "card_number": "207",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )
    junk_id = database.upsert_card(
        {
            "cardmarket_id": 9102,
            "name": "Mickey Mouse",
            "subtitle": "Junk Listing",
            "full_name": "Mickey Mouse - Junk Listing",
            "card_number": "208",
            "rarity": "Enchanted",
            "set_id": set_id,
        }
    )
    common_id = database.upsert_card(
        {
            "cardmarket_id": 9103,
            "name": "HeiHei",
            "card_number": "1",
            "rarity": "Common",
            "set_id": set_id,
        }
    )

    database.record_snapshot(elsa_id, "cardmarket", 600.0, "EUR", snapshot_date="2026-08-09", available_items=20)
    database.record_snapshot(elsa_id, "cardmarket", 660.0, "EUR", snapshot_date="2026-08-10", available_items=12)
    database.record_snapshot(junk_id, "cardmarket", 500.0, "EUR", snapshot_date="2026-08-09", available_items=5)
    database.record_snapshot(junk_id, "cardmarket", 25000.0, "EUR", snapshot_date="2026-08-10", available_items=5)
    database.record_snapshot(common_id, "cardmarket", 0.10, "EUR", snapshot_date="2026-08-09", available_items=100)
    database.record_snapshot(common_id, "cardmarket", 0.25, "EUR", snapshot_date="2026-08-10", available_items=100)

    box_id = database.upsert_sealed_product(
        {
            "cardmarket_id": 9201,
            "name": "The First Chapter Booster Box",
            "product_type": "Booster Box",
            "set_name": "The First Chapter",
        }
    )
    deck_id = database.upsert_sealed_product(
        {
            "cardmarket_id": 9202,
            "name": "The First Chapter Starter Deck",
            "product_type": "Starter Deck",
            "set_name": "The First Chapter",
        }
    )
    database.record_sealed_snapshot(box_id, "cardmarket", 200.0, "EUR", snapshot_date="2026-08-09")
    database.record_sealed_snapshot(box_id, "cardmarket", 220.0, "EUR", snapshot_date="2026-08-10")
    database.record_sealed_snapshot(deck_id, "cardmarket", 15.0, "EUR", snapshot_date="2026-08-09")
    database.record_sealed_snapshot(deck_id, "cardmarket", 25.0, "EUR", snapshot_date="2026-08-10")

    return {"set_id": set_id, "elsa_id": elsa_id, "box_id": box_id}


def _wait_until_ready(base_url: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{base_url}/api/status", timeout=1.0)
            if resp.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.15)
    raise RuntimeError(f"Server did not become ready at {base_url} within {timeout}s")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="lorcana-verify-") as tmpdir:
        db_path = pathlib.Path(tmpdir) / "smoke.db"
        ids = _seed_database(db_path)
        port = _pick_free_port()
        base_url = f"http://127.0.0.1:{port}"

        env = os.environ.copy()
        env["LORCANA_DB_PATH"] = str(db_path)
        env["RAPIDAPI_KEY"] = ""
        env["PYTHONPATH"] = str(REPO_ROOT)

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "src.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            _wait_until_ready(base_url)

            with httpx.Client(base_url=base_url, timeout=5.0) as client:
                home = client.get("/")
                assert home.status_code == 200, f"GET / failed: {home.status_code}"
                assert "no-store" in home.headers.get("cache-control", "")
                assert "etag" not in home.headers

                status = client.get("/api/status").json()
                assert status["api_available"] is False
                assert status["set_count"] == 1
                assert status["card_count"] == 3
                assert status["sealed_count"] == 2

                sets_payload = client.get("/api/sets").json()
                assert len(sets_payload["sets"]) == 1
                assert sets_payload["sets"][0]["name"] == "The First Chapter"

                set_cards = client.get(f"/api/sets/{ids['set_id']}/cards").json()
                assert len(set_cards["cards"]) == 3

                card = client.get(f"/api/cards/{ids['elsa_id']}").json()["card"]
                assert card["name"] == "Elsa"
                assert card["prices"]["cardmarket"]["price"] == 660.0

                hist = client.get(f"/api/cards/{ids['elsa_id']}/history", params={"range": "all"}).json()
                assert len(hist["series"]["cardmarket"]) == 2

                search = client.get("/api/search", params={"q": "Elsa"}).json()
                assert len(search["results"]) == 1
                assert search["results"][0]["id"] == ids["elsa_id"]

                sealed_list = client.get("/api/sealed", params={"type": "Booster Box"}).json()
                assert sealed_list["count"] == 1
                assert sealed_list["products"][0]["id"] == ids["box_id"]

                sealed_detail = client.get(f"/api/sealed/{ids['box_id']}").json()["product"]
                assert sealed_detail["prices"]["cardmarket"]["price"] == 220.0

                sealed_hist = client.get(
                    f"/api/sealed/{ids['box_id']}/history", params={"range": "all"}
                ).json()
                assert len(sealed_hist["series"]["cardmarket"]) == 2

                assert client.get("/api/cards/999999").status_code == 404
                assert client.get("/api/sets/999999/cards").status_code == 404
                assert client.get("/api/sealed/999999").status_code == 404
                assert client.get("/api/search", params={"q": ""}).status_code == 422
                assert (
                    client.get(f"/api/cards/{ids['elsa_id']}/history", params={"range": "invalid"}).status_code
                    == 422
                )

                snap = client.get("/api/sealed/snapshot", params={"budget": 1})
                assert snap.status_code == 200
                snap_body = snap.json()
                assert snap_body["status"] == "ok"
                assert snap_body["return_code"] == 0

            report_proc = subprocess.run(
                [sys.executable, "-m", "src.market_report", "--date", "2026-08-10"],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            report = report_proc.stdout
            assert "Elsa" in report
            assert "Junk Listing" not in report
            assert "HeiHei" not in report
            assert "Booster Box" in report
            assert "Starter Deck" not in report

            print("verify_runtime: 12/12 checks passed")
            return 0
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    sys.exit(main())
