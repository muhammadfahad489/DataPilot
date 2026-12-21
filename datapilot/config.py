"""Runtime settings, read from environment variables (and an optional .env file)."""

from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

log = logging.getLogger(__name__)

try:  # python-dotenv is optional; plain environment variables always work.
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env")
except ImportError:  # pragma: no cover
    pass


def _path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    return Path(value).expanduser().resolve() if value else default


def _float(name: str, default: float) -> float:
    value = os.getenv(name)
    if not value:
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {value!r}") from exc


def _int(name: str, default: int) -> int:
    return int(_float(name, default))


@dataclass(frozen=True)
class Settings:
    data_db_path: Path
    app_db_path: Path
    docs_dir: Path
    reports_dir: Path
    uploads_dir: Path
    openai_api_key: str | None
    openai_model: str
    openai_timeout_s: float
    jwt_secret: str
    jwt_ttl_minutes: int
    max_rows: int
    query_timeout_s: float
    max_question_chars: int
    daily_budget_usd: float

    @property
    def llm_enabled(self) -> bool:
        return bool(self.openai_api_key)


def load_settings() -> Settings:
    data_dir = _path("DATAPILOT_DATA_DIR", PROJECT_ROOT / "data")
    jwt_secret = os.getenv("DATAPILOT_JWT_SECRET", "").strip()
    if not jwt_secret:
        # Safe default: a random secret per process. Logins then last only until restart.
        jwt_secret = secrets.token_hex(32)
        log.warning("DATAPILOT_JWT_SECRET is not set; using a random secret for this run.")
    return Settings(
        data_db_path=_path("DATAPILOT_DATA_DB", data_dir / "shop.db"),
        app_db_path=_path("DATAPILOT_APP_DB", data_dir / "app.db"),
        docs_dir=_path("DATAPILOT_DOCS_DIR", PROJECT_ROOT / "docs_corpus"),
        reports_dir=data_dir / "reports",
        uploads_dir=data_dir / "uploads",
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip() or None,
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
        openai_timeout_s=_float("OPENAI_TIMEOUT_S", 30.0),
        jwt_secret=jwt_secret,
        jwt_ttl_minutes=_int("DATAPILOT_TOKEN_MINUTES", 480),
        max_rows=_int("DATAPILOT_MAX_ROWS", 500),
        query_timeout_s=_float("DATAPILOT_QUERY_TIMEOUT_S", 5.0),
        max_question_chars=_int("DATAPILOT_MAX_QUESTION_CHARS", 1000),
        daily_budget_usd=_float("DATAPILOT_DAILY_BUDGET_USD", 1.0),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
