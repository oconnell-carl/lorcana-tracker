"""Tests verifying FastAPI lifespan startup migration and absence of on_event warnings."""

import ast
import logging
import os
import pathlib
import sqlite3
import subprocess
import sys
import warnings
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from src import api as api_mod
from src import database
from src import main as main_mod

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_main_uses_lifespan_without_on_event_hooks() -> None:
    source = (REPO_ROOT / "src" / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source, filename="src/main.py")
    on_event_attrs = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr == "on_event"
    ]
    assert on_event_attrs == [], f"Unexpected on_event usage in src/main.py at lines {on_event_attrs}"
    assert main_mod.app.router.on_startup == []
    assert main_mod.app.router.on_shutdown == []
    assert callable(main_mod.lifespan)


def test_fresh_import_emits_no_on_event_deprecation_warning() -> None:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    code = (
        "import warnings\n"
        "with warnings.catch_warnings(record=True) as caught:\n"
        "    warnings.simplefilter('always')\n"
        "    import src.main\n"
        "bad = [str(w.message) for w in caught if 'on_event' in str(w.message)]\n"
        "assert not bad, f'Found on_event warnings: {bad!r}'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Subprocess failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"


def test_lifespan_initializes_db_and_logs_offline_warning_before_serving(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_path = tmp_path / "lifespan_offline.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_path))

    events: list[str] = []
    real_init_db = database.init_db

    def tracked_init_db() -> None:
        events.append("init_db")
        real_init_db()

    class StubOfflineAPI:
        @property
        def available(self) -> bool:
            events.append("check_available")
            return False

    monkeypatch.setattr(database, "init_db", tracked_init_db)
    monkeypatch.setattr(api_mod, "get_api", lambda: StubOfflineAPI())

    with (
        caplog.at_level(logging.INFO, logger="lorcana.main"),
        warnings.catch_warnings(record=True) as caught,
    ):
        warnings.simplefilter("always")
        with TestClient(main_mod.app) as client:
            assert events == ["init_db", "check_available"]
            assert db_path.exists()
            with closing(sqlite3.connect(db_path)) as conn:
                tables = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
            assert {"sets", "cards", "price_snapshots", "sealed_products", "sealed_price_snapshots"} <= tables

            messages = [(rec.levelno, rec.getMessage()) for rec in caplog.records]
            assert messages == [
                (logging.INFO, f"Database initialized at {db_path}"),
                (logging.WARNING, "RAPIDAPI_KEY not set; running in cached/offline mode."),
            ]

            resp = client.get("/api/status")
            assert resp.status_code == 200
            assert resp.json() == {
                "api_available": False,
                "db_path": str(db_path),
                "set_count": 0,
                "card_count": 0,
                "sealed_count": 0,
            }

    on_event_warnings = [str(w.message) for w in caught if "on_event" in str(w.message)]
    assert on_event_warnings == []


def test_lifespan_omits_offline_warning_when_api_available(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_path = tmp_path / "lifespan_online.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_path))

    events: list[str] = []
    real_init_db = database.init_db

    def tracked_init_db() -> None:
        events.append("init_db")
        real_init_db()

    class StubOnlineAPI:
        @property
        def available(self) -> bool:
            events.append("check_available")
            return True

    monkeypatch.setattr(database, "init_db", tracked_init_db)
    monkeypatch.setattr(api_mod, "get_api", lambda: StubOnlineAPI())

    with caplog.at_level(logging.INFO, logger="lorcana.main"):
        with TestClient(main_mod.app) as client:
            assert events == ["init_db", "check_available"]
            messages = [(rec.levelno, rec.getMessage()) for rec in caplog.records]
            assert messages == [
                (logging.INFO, f"Database initialized at {db_path}"),
            ]

            resp = client.get("/api/status")
            assert resp.status_code == 200
            assert resp.json()["api_available"] is True
