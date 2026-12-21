"""DataPilot web app. Run the API first, then:  streamlit run ui/streamlit_app.py"""

from __future__ import annotations

import os

import pandas as pd
import requests
import streamlit as st

API_URL = os.getenv("DATAPILOT_API_URL", "http://localhost:8000").rstrip("/")
TIMEOUT = 60

st.set_page_config(page_title="DataPilot", page_icon="🧭", layout="wide")


# ------------------------------------------------------------------ API helpers

def api(method: str, path: str, **kwargs):
    headers = kwargs.pop("headers", {})
    token = st.session_state.get("token")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = requests.request(method, f"{API_URL}{path}", headers=headers,
                                    timeout=TIMEOUT, **kwargs)
    except requests.RequestException:
        st.error(f"Cannot reach the DataPilot API at {API_URL}. Is it running?")
        st.stop()
    if response.status_code == 401 and path != "/auth/login":
        st.session_state.clear()
        st.warning("Your session ended. Please log in again.")
        st.rerun()
    return response


def error_text(response) -> str:
    try:
        return response.json().get("detail", response.text)
    except ValueError:
        return response.text


# ------------------------------------------------------------------ login

def login_screen() -> None:
    st.title("🧭 DataPilot")
    st.caption("Ask questions about sales data and company documents in plain English.")
    with st.form("login"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Log in", type="primary")
    if submitted:
        response = api("POST", "/auth/login", json={"username": username, "password": password})
        if response.ok:
            data = response.json()
            st.session_state.token = data["access_token"]
            st.session_state.messages = []
            st.rerun()
        else:
            st.error(error_text(response))


# ------------------------------------------------------------------ chat

def render_answer(message: dict) -> None:
    status = message.get("status", "ok")
    text = message["answer"]
    if status == "blocked":
        st.warning(text, icon="🛡️")
    elif status == "denied":
        st.error(text, icon="🔒")
    elif status in ("error", "not_understood"):
        st.info(text)
    else:
        st.markdown(text)

    rows, columns = message.get("rows") or [], message.get("columns") or []
    if rows:
        frame = pd.DataFrame(rows, columns=columns)
        chart = message.get("chart")
        if chart and len(columns) == 2 and len(frame) > 1:
            series = frame.set_index(columns[0])[columns[1]]
            if chart == "line":
                st.line_chart(series)
            else:
                st.bar_chart(series)
        st.dataframe(frame, width="stretch", hide_index=True)
    if message.get("sql"):
        with st.expander("SQL used"):
            st.code(message["sql"], language="sql")
    if message.get("sources"):
        with st.expander(f"Sources ({len(message['sources'])})"):
            for i, source in enumerate(message["sources"], 1):
                st.markdown(f"**[{i}] {source['title']}** – {source['section']}")
                st.caption(source["snippet"])
    for note in message.get("notes") or []:
        st.caption(f"ℹ️ {note}")
    meta = [message.get("route"), message.get("engine")]
    if message.get("latency_ms") is not None:
        meta.append(f"{message['latency_ms']:.0f} ms")
    if message.get("cost_usd"):
        meta.append(f"${message['cost_usd']:.5f}")
    st.caption(" · ".join(str(m) for m in meta if m))


def chat_page(me: dict) -> None:
    st.title("🧭 DataPilot")
    if not st.session_state.messages:
        st.markdown("**Try asking:**")
        cols = st.columns(len(me["examples"]) or 1)
        for col, example in zip(cols, me["examples"], strict=True):
            if col.button(example, width="stretch"):
                st.session_state.pending = example
                st.rerun()

    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            if message["role"] == "user":
                st.markdown(message["content"])
            else:
                render_answer(message)

    question = st.chat_input("Ask about revenue, orders, deliveries, policies...")
    question = question or st.session_state.pop("pending", None)
    if question:
        st.session_state.messages.append({"role": "user", "content": question})
        with st.chat_message("user"):
            st.markdown(question)
        with st.chat_message("assistant"), st.spinner("Thinking..."):
            response = api("POST", "/ask", json={
                "question": question,
                "conversation_id": st.session_state.get("conversation_id")})
            if response.ok:
                answer = response.json() | {"role": "assistant"}
                st.session_state.conversation_id = answer.get("conversation_id")
            else:
                answer = {"role": "assistant", "status": "error", "answer": error_text(response)}
            render_answer(answer)
        st.session_state.messages.append(answer)


def documents_page(me: dict) -> None:
    st.header("Documents you can read")
    response = api("GET", "/documents")
    if response.ok:
        docs = response.json()
        st.dataframe(pd.DataFrame(docs), width="stretch", hide_index=True)
    if not me["can_manage"]:
        return
    st.subheader("Add a document")
    with st.form("upload", clear_on_submit=True):
        file = st.file_uploader("File (.md, .txt, .pdf or .docx, max 5 MB)",
                                type=["md", "txt", "pdf", "docx"])
        title = st.text_input("Title (optional)")
        roles = st.multiselect("Who can read it", ["admin", "analyst", "support", "marketing"],
                               default=["admin", "analyst", "support", "marketing"])
        if st.form_submit_button("Upload", type="primary") and file is not None:
            result = api("POST", "/documents",
                         files={"file": (file.name, file.getvalue())},
                         data={"title": title, "roles": ",".join(roles)})
            if result.ok:
                st.success(f"Added “{result.json()['title']}”.")
            else:
                st.error(error_text(result))


def schema_page() -> None:
    st.header("Data you can query")
    response = api("GET", "/schema")
    if response.ok:
        for table, columns in response.json().items():
            st.markdown(f"**{table}** — {', '.join(columns)}")


def usage_page() -> None:
    st.header("Usage and cost")
    days = st.slider("Days", 1, 90, 30)
    response = api("GET", "/admin/usage", params={"days": days})
    if not response.ok:
        st.error(error_text(response))
        return
    data = response.json()
    totals = data["totals"]
    c = st.columns(5)
    c[0].metric("Questions", totals["questions"])
    c[1].metric("Answered", totals["answered"])
    c[2].metric("Blocked", totals["blocked"])
    c[3].metric("Avg latency", f"{totals['avg_latency_ms']:.0f} ms")
    c[4].metric("AI cost", f"${totals['cost_usd']:.4f}")
    if data["per_day"]:
        st.subheader("Questions per day")
        st.bar_chart(pd.DataFrame(data["per_day"]).set_index("day")["questions"])
    left, right = st.columns(2)
    left.subheader("By user")
    left.dataframe(pd.DataFrame(data["per_user"]), width="stretch", hide_index=True)
    right.subheader("By route")
    right.dataframe(pd.DataFrame(data["per_route"]), width="stretch", hide_index=True)
    st.subheader("Latest questions")
    st.dataframe(pd.DataFrame(data["recent"]), width="stretch", hide_index=True)


def recent_chats(page: str) -> None:
    """Reopen an earlier conversation; follow-up questions keep its context."""
    if page != "Ask":
        return
    response = api("GET", "/conversations")
    chats = response.json() if response.ok else []
    if not chats:
        return
    st.caption("Recent chats")
    for chat in chats[:8]:
        label = chat["title"] if len(chat["title"]) <= 34 else chat["title"][:33] + "…"
        current = chat["id"] == st.session_state.get("conversation_id")
        if st.button(("▸ " if current else "") + label, key=f"chat-{chat['id']}",
                     width="stretch"):
            detail = api("GET", f"/conversations/{chat['id']}")
            if detail.ok:
                messages = []
                for turn in detail.json()["turns"]:
                    messages.append({"role": "user", "content": turn["question"]})
                    messages.append(turn["response"] | {"role": "assistant"})
                st.session_state.messages = messages
                st.session_state.conversation_id = chat["id"]
                st.rerun()


# ------------------------------------------------------------------ main

def main() -> None:
    st.session_state.setdefault("messages", [])
    if "token" not in st.session_state:
        login_screen()
        return
    me_response = api("GET", "/me")
    if not me_response.ok:
        st.error(error_text(me_response))
        return
    me = me_response.json()

    with st.sidebar:
        st.markdown(f"**{me['username']}** · {me['role']}")
        st.caption(me["role_description"])
        if me["ai_enabled"]:
            st.caption(f"AI spend today: ${me['spent_today_usd']:.4f} of "
                       f"${me['daily_budget_usd']:.2f}")
        else:
            st.caption("Running on the built-in engine (no AI key set).")
        pages = ["Ask", "Documents", "Data"] + (["Usage"] if me["can_manage"] else [])
        page = st.radio("Go to", pages, label_visibility="collapsed")
        if st.button("New chat", type="primary"):
            st.session_state.messages = []
            st.session_state.pop("conversation_id", None)
            st.rerun()
        recent_chats(page)
        if st.button("Log out"):
            st.session_state.clear()
            st.rerun()

    if page == "Ask":
        chat_page(me)
    elif page == "Documents":
        documents_page(me)
    elif page == "Data":
        schema_page()
    else:
        usage_page()


main()
