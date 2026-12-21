"""The app's own database: users and the usage log (questions, latency, AI cost)."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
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
