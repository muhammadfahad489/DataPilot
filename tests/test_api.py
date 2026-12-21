import pytest
from fastapi.testclient import TestClient

from datapilot.api import create_app
from datapilot.auth import AuthError, create_token, read_token
from datapilot.store import AppStore, User, hash_password, verify_password

from .conftest import DEMO_PASSWORD


@pytest.fixture()
def client(settings, store):
    with TestClient(create_app(settings)) as c:
        yield c


def login(client, user, password=DEMO_PASSWORD):
    r = client.post("/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ------------------------------------------------------------------ passwords & tokens

def test_password_hashing():
    h = hash_password("correct horse")
    assert verify_password("correct horse", h) and not verify_password("wrong", h)
    assert not verify_password("x", "garbage") and "correct" not in h


def test_tokens_expire_and_cannot_be_forged():
    user = User("ana", "analyst")
    assert read_token(create_token(user, "s" * 32, 5), "s" * 32)["sub"] == "ana"
    with pytest.raises(AuthError, match="expired"):
        read_token(create_token(user, "s" * 32, -1), "s" * 32)
    with pytest.raises(AuthError):
        read_token(create_token(user, "s" * 32, 5), "t" * 32)


def test_user_rules(tmp_path):
    s = AppStore(tmp_path / "a.db")
    with pytest.raises(ValueError):
        s.create_user("x", "longenough", "analyst")          # name too short
    with pytest.raises(ValueError):
        s.create_user("valid", "short", "analyst")           # password too short
    with pytest.raises(ValueError):
        s.create_user("valid", "longenough", "ceo")          # unknown role
    s.create_user("valid", "longenough", "analyst")
    with pytest.raises(ValueError):
        s.create_user("valid", "longenough", "analyst")      # duplicate
    assert s.authenticate("VALID", "longenough").role == "analyst"
    assert s.authenticate("valid", "wrong") is None and s.authenticate("nobody", "x") is None


# ------------------------------------------------------------------ API

def test_health_is_public(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["ai_model"] is None and body["documents"] > 0


def test_login_and_ask(client):
    headers = login(client, "analyst")
    me = client.get("/me", headers=headers).json()
    assert me["role"] == "analyst" and not me["can_manage"] and not me["ai_enabled"]
    r = client.post("/ask", json={"question": "Revenue by category"}, headers=headers)
    assert r.status_code == 200 and r.json()["route"] == "data" and r.json()["rows"]


def test_wrong_password_and_missing_token(client):
    r = client.post("/auth/login", json={"username": "analyst", "password": "nope"})
    assert r.status_code == 401
    assert client.post("/ask", json={"question": "hi"}).status_code == 401
    bad = {"Authorization": "Bearer not-a-token"}
    assert client.get("/me", headers=bad).status_code == 401


def test_deleted_user_token_stops_working(client, store):
    headers = login(client, "support")
    store.delete_user("support")
    assert client.get("/me", headers=headers).status_code == 401


def test_admin_only_endpoints(client):
    analyst = login(client, "analyst")
    assert client.get("/admin/usage", headers=analyst).status_code == 403
    assert client.post("/documents", headers=analyst,
                       files={"file": ("a.md", b"text")}).status_code == 403
    admin = login(client, "admin")
    assert client.get("/admin/usage", headers=admin).status_code == 200
    assert len(client.get("/admin/users", headers=admin).json()) == 4


def test_schema_endpoint_hides_columns(client):
    schema = client.get("/schema", headers=login(client, "marketing")).json()
    assert "payments" not in schema and "email" not in schema["customers"]


def test_upload_then_search(client):
    admin = login(client, "admin")
    content = b"# Gift wrapping\n\nGift wrapping costs R$ 7 per item and is free above R$ 200."
    r = client.post("/documents", headers=admin, files={"file": ("../../evil name.md", content)},
                    data={"title": "Gift Wrapping Rules", "roles": "support"})
    assert r.status_code == 201, r.text
    assert r.json()["id"] == "uploads/evil_name.md"     # path tricks removed
    support = login(client, "support")
    answer = client.post("/ask", json={"question": "How much does gift wrapping cost?"},
                         headers=support).json()
    assert answer["sources"][0]["title"] == "Gift Wrapping Rules"
    marketing = login(client, "marketing")
    titles = [d["title"] for d in client.get("/documents", headers=marketing).json()]
    assert "Gift Wrapping Rules" not in titles


def test_upload_rejects_bad_files(client):
    admin = login(client, "admin")
    assert client.post("/documents", headers=admin,
                       files={"file": ("x.exe", b"MZ")}).status_code == 400
    assert client.post("/documents", headers=admin, files={"file": ("x.md", b"t")},
                       data={"roles": "ceo"}).status_code == 400
    big = b"a" * (5 * 1024 * 1024 + 10)
    assert client.post("/documents", headers=admin,
                       files={"file": ("x.md", big)}).status_code == 413


def test_login_rate_limit(client):
    codes = [client.post("/auth/login", json={"username": "x", "password": "y"}).status_code
             for _ in range(12)]
    assert codes[:10] == [401] * 10 and codes[-1] == 429


def test_question_length_validation(client):
    headers = login(client, "analyst")
    assert client.post("/ask", json={"question": ""}, headers=headers).status_code == 422
    r = client.post("/ask", json={"question": "a" * 1500}, headers=headers).json()
    assert r["status"] == "blocked"
