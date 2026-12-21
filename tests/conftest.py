from __future__ import annotations

import os
from pathlib import Path

import pytest

from datapilot.llm import LLM, Usage

DEMO_PASSWORD = "test-password-123"


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory) -> Path:
    """One sample dataset for the whole test run (same seed as the real demo)."""
    root = tmp_path_factory.mktemp("datapilot")
    os.environ["DATAPILOT_DATA_DIR"] = str(root)
    os.environ["DATAPILOT_JWT_SECRET"] = "test-secret-not-for-production-use-0123456789"
    os.environ.pop("OPENAI_API_KEY", None)

    from datapilot.config import get_settings
    from datapilot.seed import generate, write_monthly_reports

    get_settings.cache_clear()
    settings = get_settings()
    generate(settings.data_db_path)
    write_monthly_reports(settings.data_db_path, settings.reports_dir)
    return root


@pytest.fixture()
def settings(data_dir, tmp_path):
    """Settings with a fresh app database (users, usage) per test."""
    from dataclasses import replace

    from datapilot.config import get_settings

    return replace(get_settings(), app_db_path=tmp_path / "app.db",
                   uploads_dir=tmp_path / "uploads")


@pytest.fixture()
def store(settings):
    from datapilot.rbac import ROLES
    from datapilot.store import AppStore

    s = AppStore(settings.app_db_path)
    for role in ROLES:
        s.create_user(role, DEMO_PASSWORD, role)
    return s


@pytest.fixture()
def assistant(settings, store):
    from datapilot.assistant import Assistant

    return Assistant(settings, store, llm=LLM())


class FakeLLM(LLM):
    """Returns scripted replies and records every prompt."""

    model = "gpt-4o-mini"

    def __init__(self, replies: list[str], tokens: tuple[int, int] = (1000, 200)):
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []
        self.tokens = tokens

    @property
    def available(self) -> bool:
        return True

    def complete(self, system: str, user: str, *, max_tokens: int = 600):
        from datapilot.llm import cost_of

        self.calls.append((system, user))
        reply = self.replies.pop(0) if self.replies else "DOCS"
        p, c = self.tokens
        return reply, Usage(p, c, cost_of(self.model, p, c))


@pytest.fixture()
def fake_llm_factory():
    return FakeLLM
