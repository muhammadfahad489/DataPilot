"""Read-only, role-checked access to the shop database."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from .rbac import Role
from .sql_guard import UnsafeSQLError, clean_sql, cte_names

SCHEMA_FILE = Path(__file__).with_name("schema.sql")

# sqlite3 exposes these on most builds; the numbers are fixed by SQLite itself.
_SELECT = getattr(sqlite3, "SQLITE_SELECT", 21)
_READ = getattr(sqlite3, "SQLITE_READ", 20)
_FUNCTION = getattr(sqlite3, "SQLITE_FUNCTION", 31)
_RECURSIVE = getattr(sqlite3, "SQLITE_RECURSIVE", 33)

# Functions a query may call. Anything else (e.g. load_extension) is refused.
_ALLOWED_FUNCTIONS = {
    "count", "sum", "avg", "min", "max", "total", "group_concat", "round", "abs",
    "coalesce", "ifnull", "nullif", "iif", "length", "lower", "upper", "trim", "ltrim",
    "rtrim", "substr", "substring", "replace", "instr", "printf", "format", "cast",
    "date", "time", "datetime", "julianday", "strftime", "unixepoch",
    "row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile", "lag",
    "lead", "first_value", "last_value", "nth_value", "like", "glob", "typeof",
    "random", "char", "unicode", "hex", "quote", "sign", "ceil", "ceiling", "floor",
    "sqrt", "power", "pow", "exp", "ln", "log", "log10", "mod",
}


class AccessDeniedError(PermissionError):
    """The query touches a table or column the user's role may not read."""


class QueryError(RuntimeError):
    """The query is valid SQL-wise but failed (bad column, timeout, ...)."""


@dataclass
class QueryResult:
    sql: str
    columns: list[str]
    rows: list[list]
    truncated: bool = False
    elapsed_ms: float = 0.0
    notes: list[str] = field(default_factory=list)


def connect_rw(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))


def connect_ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise FileNotFoundError(
            f"Database not found at {path}. Run `python -m datapilot seed` first."
        )
    # mode=ro: SQLite itself refuses every write, whatever the SQL says.
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, check_same_thread=False)


def table_columns(path: Path) -> dict[str, list[str]]:
    """All user tables and their columns, in schema order."""
    conn = connect_ro(path)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name")]
        return {t: [r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')] for t in tables}
    finally:
        conn.close()


def describe_schema(path: Path, role: Role) -> str:
    """The part of the schema this role may see, as text for a prompt or the UI."""
    lines = []
    for table, columns in table_columns(path).items():
        if not role.can_read_table(table):
            continue
        visible = role.visible_columns(table, columns)
        lines.append(f"{table}({', '.join(visible)})")
    return "\n".join(lines)


class _Authorizer:
    def __init__(self, role: Role, cte: set[str] | None = None):
        self.role = role
        self.cte = cte or set()  # names defined by WITH in this query (not real tables)
        self.denied: str | None = None

    def __call__(self, action, arg1, arg2, db_name, trigger):
        if action in (_SELECT, _RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == _FUNCTION:
            if (arg2 or "").lower() in _ALLOWED_FUNCTIONS:
                return sqlite3.SQLITE_OK
            self.denied = f"the function {arg2}()"
            return sqlite3.SQLITE_DENY
        if action == _READ:
            table, column = (arg1 or "").lower(), (arg2 or "").lower()
            if table.startswith("sqlite_"):
                self.denied = "internal database tables"
                return sqlite3.SQLITE_DENY
            if table in self.cte:
                return sqlite3.SQLITE_OK
            if not self.role.can_read_table(table):
                self.denied = f"the table '{table}'"
                return sqlite3.SQLITE_DENY
            if column and not self.role.can_read_column(table, column):
                self.denied = f"the column '{table}.{column}'"
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.denied = "this kind of statement"
        return sqlite3.SQLITE_DENY


def _real_tables(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN "
                                       "('table', 'view')")]


def run_query(path: Path, sql: str, role: Role, *, max_rows: int = 500,
              timeout_s: float = 5.0) -> QueryResult:
    """Run one read-only query as `role`. Raises UnsafeSQLError, AccessDeniedError
    or QueryError."""
    sql = clean_sql(sql)
    conn = connect_ro(path)
    cte = cte_names(sql)
    clash = cte & {t.lower() for t in _real_tables(conn)}
    if clash:
        conn.close()
        raise UnsafeSQLError(f"A WITH name may not reuse a table name: {', '.join(sorted(clash))}")
    authorizer = _Authorizer(role, cte)
    started = time.perf_counter()
    deadline = started + timeout_s

    def _progress() -> int:
        return 1 if time.perf_counter() > deadline else 0

    try:
        conn.set_authorizer(authorizer)
        conn.set_progress_handler(_progress, 2000)
        try:
            cursor = conn.execute(sql)
            rows = cursor.fetchmany(max_rows + 1)
        except sqlite3.DatabaseError as exc:
            message = str(exc)
            if authorizer.denied or "not authorized" in message or "prohibited" in message:
                what = authorizer.denied or "part of this data"
                raise AccessDeniedError(
                    f"Your role ({role.name}) is not allowed to read {what}."
                ) from None
            if "interrupted" in message:
                raise QueryError(
                    f"The query took longer than {timeout_s:g} seconds and was stopped."
                ) from None
            raise QueryError(f"The database rejected the query: {message}") from None
        columns = [d[0] for d in cursor.description or []]
    finally:
        conn.close()

    truncated = len(rows) > max_rows
    result = QueryResult(
        sql=sql,
        columns=columns,
        rows=[list(r) for r in rows[:max_rows]],
        truncated=truncated,
        elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
    )
    if truncated:
        result.notes.append(f"Showing the first {max_rows} rows only.")
    return result


__all__ = [
    "AccessDeniedError", "QueryError", "QueryResult", "UnsafeSQLError",
    "connect_ro", "connect_rw", "create_schema", "describe_schema", "run_query",
    "table_columns",
]
