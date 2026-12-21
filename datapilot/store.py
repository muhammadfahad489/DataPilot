"""The app's own database: users and the usage log (questions, latency, AI cost)."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .rbac import ROLES

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username       TEXT PRIMARY KEY,
    password_hash  TEXT NOT NULL,
    role           TEXT NOT NULL,
    created_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage_log (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    ts                 TEXT NOT NULL,
    username           TEXT NOT NULL,
    role               TEXT NOT NULL,
    question           TEXT NOT NULL,
    route              TEXT NOT NULL,
    engine             TEXT NOT NULL,
    status             TEXT NOT NULL,
    latency_ms         REAL NOT NULL,
    prompt_tokens      INTEGER NOT NULL DEFAULT 0,
    completion_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_usd           REAL NOT NULL DEFAULT 0,
    detail             TEXT
);
CREATE INDEX IF NOT EXISTS idx_usage_user_ts ON usage_log(username, ts);
CREATE TABLE IF NOT EXISTS conversations (
    id          TEXT PRIMARY KEY,
    username    TEXT NOT NULL,
    title       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(username, updated_at);
CREATE TABLE IF NOT EXISTS turns (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id  TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    ts               TEXT NOT NULL,
    question         TEXT NOT NULL,
    route            TEXT NOT NULL,
    status           TEXT NOT NULL,
    answer           TEXT NOT NULL,
    plan_json        TEXT,             -- the built-in engine's plan, for follow-ups
    response_json    TEXT NOT NULL     -- full response, to show the chat again later
);
CREATE INDEX IF NOT EXISTS idx_turns_conversation ON turns(conversation_id, id);
"""

_ITERATIONS = 240_000
_USERNAME_RULE = "3-32 characters: letters, digits, dot, dash or underscore"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = stored.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex),
                                     int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


# Used when a username does not exist, so a failed login takes the same time either way.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


@dataclass(frozen=True)
class User:
    username: str
    role: str


@dataclass
class Turn:
    question: str
    route: str
    status: str
    answer: str
    plan: dict | None
    response: dict


class ConversationNotFoundError(LookupError):
    """No conversation with that id belongs to this user."""


@dataclass
class UsageRecord:
    username: str
    role: str
    question: str
    route: str
    engine: str
    status: str
    latency_ms: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    detail: str | None = None


def _now() -> datetime:
    return datetime.now(UTC)


class AppStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open a connection, commit on success, and always close it."""
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:  # commits, or rolls back on error
                yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------- users
    def create_user(self, username: str, password: str, role: str, *,
                    replace: bool = False) -> User:
        username = username.strip().lower()
        if not re.fullmatch(r"[a-z0-9._-]{3,32}", username):
            raise ValueError(f"Invalid username. Use {_USERNAME_RULE}.")
        if role not in ROLES:
            raise ValueError(f"Unknown role {role!r}. Valid roles: {', '.join(ROLES)}")
        if len(password) < 8:
            raise ValueError("Passwords must be at least 8 characters.")
        verb = "INSERT OR REPLACE" if replace else "INSERT"
        with self._lock, self._connect() as conn:
            try:
                conn.execute(f"{verb} INTO users VALUES (?,?,?,?)",
                             (username, hash_password(password), role, _now().isoformat()))
            except sqlite3.IntegrityError:
                raise ValueError(f"User {username!r} already exists.") from None
        return User(username, role)

    def authenticate(self, username: str, password: str) -> User | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?",
                               ((username or "").strip().lower(),)).fetchone()
        if row is None:
            verify_password(password or "", _DUMMY_HASH)
            return None
        if not verify_password(password or "", row["password_hash"]):
            return None
        return User(row["username"], row["role"])

    def get_user(self, username: str) -> User | None:
        with self._connect() as conn:
            row = conn.execute("SELECT username, role FROM users WHERE username = ?",
                               (username,)).fetchone()
        return User(row["username"], row["role"]) if row else None

    def list_users(self) -> list[User]:
        with self._connect() as conn:
            return [User(r["username"], r["role"])
                    for r in conn.execute("SELECT username, role FROM users ORDER BY username")]

    def delete_user(self, username: str) -> bool:
        with self._lock, self._connect() as conn:
            return conn.execute("DELETE FROM users WHERE username = ?", (username,)).rowcount > 0

    # ------------------------------------------------------------- usage
    def log(self, record: UsageRecord) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO usage_log (ts, username, role, question, route, engine, status, "
                "latency_ms, prompt_tokens, completion_tokens, cost_usd, detail) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (_now().isoformat(), record.username, record.role, record.question[:2000],
                 record.route, record.engine, record.status, record.latency_ms,
                 record.prompt_tokens, record.completion_tokens, record.cost_usd,
                 (record.detail or "")[:500] or None))

    def spent_today(self, username: str) -> float:
        start = _now().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        with self._connect() as conn:
            value = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM usage_log WHERE username = ? AND ts >= ?",
                (username, start)).fetchone()[0]
        return round(float(value), 6)

    def usage_summary(self, days: int = 30, username: str | None = None) -> dict:
        since = (_now() - timedelta(days=days)).isoformat()
        where, params = "ts >= ?", [since]
        if username:
            where += " AND username = ?"
            params.append(username)
        with self._connect() as conn:
            totals = conn.execute(
                f"SELECT COUNT(*) AS questions, "
                f"COALESCE(SUM(status = 'ok'), 0) AS answered, "
                f"COALESCE(SUM(status = 'blocked'), 0) AS blocked, "
                f"COALESCE(SUM(status = 'error'), 0) AS errors, "
                f"ROUND(COALESCE(AVG(latency_ms), 0), 1) AS avg_latency_ms, "
                f"COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens, "
                f"ROUND(COALESCE(SUM(cost_usd), 0), 6) AS cost_usd "
                f"FROM usage_log WHERE {where}", params).fetchone()
            per_user = conn.execute(
                f"SELECT username, role, COUNT(*) AS questions, "
                f"ROUND(SUM(cost_usd), 6) AS cost_usd FROM usage_log WHERE {where} "
                f"GROUP BY username, role ORDER BY questions DESC", params).fetchall()
            per_day = conn.execute(
                f"SELECT substr(ts, 1, 10) AS day, COUNT(*) AS questions, "
                f"ROUND(SUM(cost_usd), 6) AS cost_usd FROM usage_log WHERE {where} "
                f"GROUP BY day ORDER BY day", params).fetchall()
            per_route = conn.execute(
                f"SELECT route, engine, COUNT(*) AS questions FROM usage_log WHERE {where} "
                f"GROUP BY route, engine ORDER BY questions DESC", params).fetchall()
            recent = conn.execute(
                f"SELECT ts, username, role, question, route, engine, status, latency_ms, "
                f"cost_usd FROM usage_log WHERE {where} ORDER BY id DESC LIMIT 25",
                params).fetchall()
        return {
            "days": days,
            "totals": dict(totals),
            "per_user": [dict(r) for r in per_user],
            "per_day": [dict(r) for r in per_day],
            "per_route": [dict(r) for r in per_route],
            "recent": [dict(r) for r in recent],
        }

    # ------------------------------------------------------------- conversations
    def start_conversation(self, username: str, title: str) -> str:
        conversation_id = uuid.uuid4().hex
        now = _now().isoformat()
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO conversations VALUES (?,?,?,?,?)",
                         (conversation_id, username, title.strip()[:80] or "New chat", now, now))
        return conversation_id

    def _owned(self, conn: sqlite3.Connection, conversation_id: str, username: str) -> None:
        row = conn.execute("SELECT 1 FROM conversations WHERE id = ? AND username = ?",
                           (conversation_id, username)).fetchone()
        if row is None:
            raise ConversationNotFoundError(conversation_id)

    def recent_turns(self, conversation_id: str, username: str, limit: int = 6) -> list[Turn]:
        with self._connect() as conn:
            self._owned(conn, conversation_id, username)
            rows = conn.execute(
                "SELECT * FROM (SELECT * FROM turns WHERE conversation_id = ? "
                "ORDER BY id DESC LIMIT ?) ORDER BY id", (conversation_id, limit)).fetchall()
        return [Turn(r["question"], r["route"], r["status"], r["answer"],
                     json.loads(r["plan_json"]) if r["plan_json"] else None,
                     json.loads(r["response_json"])) for r in rows]

    def add_turn(self, conversation_id: str, username: str, question: str, response: dict,
                 plan: dict | None) -> None:
        now = _now().isoformat()
        with self._lock, self._connect() as conn:
            self._owned(conn, conversation_id, username)
            conn.execute(
                "INSERT INTO turns (conversation_id, ts, question, route, status, answer, "
                "plan_json, response_json) VALUES (?,?,?,?,?,?,?,?)",
                (conversation_id, now, question[:2000], response["route"], response["status"],
                 response["answer"][:4000], json.dumps(plan) if plan else None,
                 json.dumps(response, default=str)))
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?",
                         (now, conversation_id))

    def list_conversations(self, username: str, limit: int = 30) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT c.id, c.title, c.created_at, c.updated_at, COUNT(t.id) AS turns "
                "FROM conversations c LEFT JOIN turns t ON t.conversation_id = c.id "
                "WHERE c.username = ? GROUP BY c.id ORDER BY c.updated_at DESC LIMIT ?",
                (username, limit)).fetchall()
        return [dict(r) for r in rows]

    def get_conversation(self, conversation_id: str, username: str) -> dict:
        with self._connect() as conn:
            self._owned(conn, conversation_id, username)
            meta = conn.execute("SELECT id, title, created_at, updated_at FROM conversations "
                                "WHERE id = ?", (conversation_id,)).fetchone()
            turns = conn.execute("SELECT question, response_json FROM turns "
                                 "WHERE conversation_id = ? ORDER BY id",
                                 (conversation_id,)).fetchall()
        return dict(meta) | {"turns": [{"question": t["question"],
                                        "response": json.loads(t["response_json"])}
                                       for t in turns]}

    def delete_conversation(self, conversation_id: str, username: str) -> None:
        with self._lock, self._connect() as conn:
            self._owned(conn, conversation_id, username)
            conn.execute("DELETE FROM turns WHERE conversation_id = ?", (conversation_id,))
            conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
