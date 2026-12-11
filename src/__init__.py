"""Lorcana price tracker package."""

from pathlib import Path

from dotenv import load_dotenv

_REPO_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(_REPO_ENV_PATH)
