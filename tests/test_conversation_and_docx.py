import pytest
from fastapi.testclient import TestClient

from datapilot.api import create_app
from datapilot.knowledge import KnowledgeBase, load_document, read_docx
from datapilot.semantic import SemanticParser, Vocabulary
from datapilot.store import ConversationNotFoundError, User

from .conftest import DEMO_PASSWORD

docx = pytest.importorskip("docx")


# ------------------------------------------------------------------ follow-up parsing

@pytest.fixture(scope="module")
def parser(data_dir):
    from datapilot.config import get_settings

    return SemanticParser(Vocabulary.from_db(get_settings().data_db_path))


@pytest.mark.parametrize("follow, check", [
    ("what about 2024?", lambda p: p.year == "2024" and p.dimension == "month"),
    ("and by state?", lambda p: p.dimension == "state" and p.year == "2025"),
    ("only electronics", lambda p: p.category == "electronics" and p.dimension == "month"),
    ("now the average rating", lambda p: p.metric == "avg_review" and p.year == "2025"),
    ("overall", lambda p: p.dimension is None and p.year == "2025"),
    ("all years", lambda p: p.year is None and p.dimension == "month"),
])
def test_follow_up_changes_only_what_is_mentioned(parser, follow, check):
    first = parser.parse("Revenue by month in 2025")
    plan = parser.follow_up(first, follow)
    assert plan is not None and check(plan)


def test_follow_up_that_changes_nothing_returns_none(parser):
    first = parser.parse("Revenue by month in 2025")
    assert parser.follow_up(first, "hmm, interesting") is None


# ------------------------------------------------------------------ assistant memory

def chat(assistant, role, questions):
    user, cid, replies = User(role, role), None, []
    for q in questions:
        reply = assistant.ask(user, q, cid)
        cid = reply.conversation_id
        replies.append(reply)
    return replies


def test_data_follow_ups_reuse_the_previous_question(assistant):
    first, second, third = chat(assistant, "analyst", [
        "Revenue by month in 2025", "what about 2024?", "and by state?"])
    assert first.conversation_id == second.conversation_id == third.conversation_id
    assert second.rows[0][0].startswith("2024") and "Follow-up" in second.notes[0]
    assert third.columns[0] == "state" and "'2024'" in third.sql


def test_new_full_question_starts_fresh_even_in_a_conversation(assistant):
    _, second = chat(assistant, "analyst", ["Revenue by month in 2025", "Orders by status"])
    assert second.columns == ["status", "orders"] and "2025" not in second.sql


def test_docs_follow_up_answers_the_new_part(assistant):
    _, second = chat(assistant, "support", ["Can a customer return an opened item?",
                                            "what about books?"])
    assert second.route == "docs" and "Books" in second.answer.split("[")[0]


def test_docs_follow_up_naming_a_section_stays_on_the_document(assistant):
    _, second = chat(assistant, "admin", [
        "What does the Monthly Business Report 2025-12 say about delivery?",
        "And what about sales?"])
    assert second.route == "docs"
    assert second.sources[0].title == "Monthly Business Report 2025-12"


def test_follow_up_still_respects_roles(assistant):
    _, second = chat(assistant, "marketing", ["Revenue by category", "and by payment method?"])
    assert second.status == "denied"


def test_conversations_are_private(assistant, store):
    reply = assistant.ask(User("analyst", "analyst"), "Revenue by month")
    with pytest.raises(ConversationNotFoundError):
        assistant.ask(User("support", "support"), "and in 2024?", reply.conversation_id)
    assert store.list_conversations("support") == []


def test_conversation_api(settings, store):
    with TestClient(create_app(settings)) as client:
        def login(user):
            token = client.post("/auth/login", json={"username": user,
                                                     "password": DEMO_PASSWORD}).json()
            return {"Authorization": f"Bearer {token['access_token']}"}

        analyst, support = login("analyst"), login("support")
        first = client.post("/ask", json={"question": "Revenue by month in 2025"},
                            headers=analyst).json()
        cid = first["conversation_id"]
        second = client.post("/ask", json={"question": "what about 2024?",
                                           "conversation_id": cid}, headers=analyst).json()
        assert second["conversation_id"] == cid and second["rows"][0][0].startswith("2024")

        listed = client.get("/conversations", headers=analyst).json()
        assert listed[0]["id"] == cid and listed[0]["turns"] == 2
        detail = client.get(f"/conversations/{cid}", headers=analyst).json()
        assert [t["question"] for t in detail["turns"]] == ["Revenue by month in 2025",
                                                            "what about 2024?"]
        # Another user can't read, continue or delete it.
        assert client.get(f"/conversations/{cid}", headers=support).status_code == 404
        assert client.post("/ask", json={"question": "and 2023?", "conversation_id": cid},
                           headers=support).status_code == 404
        assert client.delete(f"/conversations/{cid}", headers=support).status_code == 404
        assert client.delete(f"/conversations/{cid}", headers=analyst).status_code == 204
        assert client.get(f"/conversations/{cid}", headers=analyst).status_code == 404


# ------------------------------------------------------------------ Word files

def make_docx(path, title="Warehouse Safety Rules"):
    document = docx.Document()
    document.core_properties.title = title
    document.add_heading("Forklifts", level=1)
    document.add_paragraph("Only certified staff may drive forklifts in aisle B.")
    document.add_heading("Ladders", level=1)
    document.add_paragraph("Ladders above 2 meters need a second person holding them.")
    document.add_paragraph("Check the ladder before each use", style="List Bullet")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Zone", "Speed limit"
    table.cell(1, 0).text, table.cell(1, 1).text = "Loading dock", "5 km/h"
    document.save(path)


def test_read_docx_keeps_headings_lists_and_tables(tmp_path):
    path = tmp_path / "safety.docx"
    make_docx(path)
    text, title = read_docx(path)
    assert title == "Warehouse Safety Rules"
    assert "## Forklifts" in text and "## Ladders" in text
    assert "- Check the ladder before each use" in text
    assert "Loading dock | 5 km/h" in text


def test_docx_document_is_searchable_by_section(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    make_docx(folder / "safety.docx")
    (folder / "safety.roles").write_text("---\nroles: [support]\n---\n", encoding="utf-8")
    kb = KnowledgeBase([folder])
    hit = kb.search("who can drive forklifts", "support")[0]
    assert hit.title == "Warehouse Safety Rules" and hit.passage.heading == "Forklifts"
    assert kb.search("who can drive forklifts", "marketing") == []


def test_broken_docx_gives_a_clear_error(tmp_path):
    path = tmp_path / "broken.docx"
    path.write_bytes(b"not really a word file")
    with pytest.raises(ValueError, match="Not a readable Word file"):
        load_document(path)


def test_upload_word_file_through_the_api(settings, store, tmp_path):
    path = tmp_path / "safety.docx"
    make_docx(path)
    with TestClient(create_app(settings)) as client:
        token = client.post("/auth/login", json={"username": "admin",
                                                 "password": DEMO_PASSWORD}).json()
        headers = {"Authorization": f"Bearer {token['access_token']}"}
        r = client.post("/documents", headers=headers,
                        files={"file": ("safety.docx", path.read_bytes())},
                        data={"roles": "support"})
        assert r.status_code == 201, r.text
        assert r.json()["title"] == "Warehouse Safety Rules"   # the file's own title
        bad = client.post("/documents", headers=headers,
                          files={"file": ("x.docx", b"garbage")})
        assert bad.status_code == 400
        support_token = client.post("/auth/login", json={"username": "support",
                                                         "password": DEMO_PASSWORD}).json()
        answer = client.post("/ask", json={"question": "What is the speed limit at the "
                                                       "loading dock?"},
                             headers={"Authorization":
                                      f"Bearer {support_token['access_token']}"}).json()
        assert answer["sources"][0]["title"] == "Warehouse Safety Rules"
        assert "5 km/h" in answer["answer"]
