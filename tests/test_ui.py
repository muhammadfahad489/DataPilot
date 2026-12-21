"""Drive the real Streamlit script headlessly, with its HTTP calls sent to the API in-process."""

from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from datapilot.api import create_app

from .conftest import DEMO_PASSWORD

UI_SCRIPT = str(Path(__file__).resolve().parent.parent / "ui" / "streamlit_app.py")


@pytest.fixture()
def wired_ui(settings, store, monkeypatch):
    with TestClient(create_app(settings)) as api:
        def fake_request(method, url, headers=None, timeout=None, **kwargs):
            path = url.split("localhost:8000", 1)[1]
            response = api.request(method, path, headers=headers, **kwargs)
            response.ok = response.is_success  # match the `requests` API the UI uses
            return response

        monkeypatch.setattr(requests, "request", fake_request)
        yield


def log_in(at: AppTest, user: str) -> AppTest:
    at.run()
    at.text_input[0].input(user)
    at.text_input[1].input(DEMO_PASSWORD)
    at.button[0].click()
    return at.run()


def test_login_ask_and_see_table(wired_ui):
    at = log_in(AppTest.from_file(UI_SCRIPT, default_timeout=60), "analyst")
    assert not at.exception
    assert any("analyst" in m.value for m in at.sidebar.markdown)

    at.chat_input[0].set_value("Revenue by category").run()
    assert not at.exception
    texts = " ".join(m.value for m in at.markdown)
    assert "Revenue by category" in texts
    assert len(at.dataframe) == 1 and at.dataframe[0].value.shape[0] == 8
    assert any(c.language == "sql" for c in at.code)


def test_wrong_password_shows_error(wired_ui):
    at = AppTest.from_file(UI_SCRIPT, default_timeout=60)
    at.run()
    at.text_input[0].input("analyst")
    at.text_input[1].input("not-the-password")
    at.button[0].click()
    at.run()
    assert any("Wrong username or password" in e.value for e in at.error)


def test_admin_sees_usage_page(wired_ui):
    at = log_in(AppTest.from_file(UI_SCRIPT, default_timeout=60), "admin")
    at.sidebar.radio[0].set_value("Usage").run()
    assert not at.exception
    assert any(m.label == "Questions" for m in at.metric)


def test_follow_up_in_the_web_app_and_reopen_chat(wired_ui):
    at = log_in(AppTest.from_file(UI_SCRIPT, default_timeout=60), "analyst")
    at.chat_input[0].set_value("Revenue by month in 2025").run()
    at.chat_input[0].set_value("what about 2024?").run()
    assert not at.exception
    assert any("Follow-up understood as" in c.value for c in at.caption)
    first_id = at.session_state.conversation_id

    at.sidebar.button[0].click().run()            # "New chat"
    assert "conversation_id" not in at.session_state and not at.session_state.messages
    chat_buttons = [b for b in at.sidebar.button if b.label.startswith("Revenue by month")]
    chat_buttons[0].click().run()                  # reopen from "Recent chats"
    assert at.session_state.conversation_id == first_id
    assert len(at.session_state.messages) == 4
