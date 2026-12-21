"""Static checks on SQL text before it reaches the database.

This is the first of two safety layers. The second (and stronger) one is the SQLite
authorizer in db.py, which checks every table and column the query actually touches.
"""

from __future__ import annotations

import re


class UnsafeSQLError(ValueError):
    """The SQL is not a single read-only query."""


_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|replace|drop|alter|create|attach|detach|pragma|vacuum|"
    r"reindex|analyze|begin|commit|rollback|savepoint|release|load_extension)\b",
    re.IGNORECASE,
)

_QUOTES = {"'": "'", '"': '"', "`": "`", "[": "]"}


def _scan(sql: str) -> tuple[str, list[int]]:
    """One pass over `sql`.

    Returns the code with comments replaced by a space and quoted text blanked out
    (so keywords inside strings or identifiers are ignored), and the source positions
    of every semicolon that is real code. Raises on unterminated quotes or comments.
    """
    code: list[str] = []
    semicolons: list[int] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in _QUOTES:
            close = _QUOTES[ch]
            j = i + 1
            while True:
                if j >= n:
                    raise UnsafeSQLError("Unterminated quoted text in SQL.")
                if sql[j] == close:
                    if close != "]" and j + 1 < n and sql[j + 1] == close:  # '' escape
                        j += 2
                        continue
                    break
                j += 1
            code.append(ch + " " * (j - i - 1) + close)
            i = j + 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j == -1 else j
            code.append(" ")
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j == -1:
                raise UnsafeSQLError("Unterminated comment in SQL.")
            code.append(" ")
            i = j + 2
        else:
            if ch == ";":
                semicolons.append(i)
                code.append(f"\0{len(semicolons) - 1}\0")  # marker, removed below
            else:
                code.append(ch)
            i += 1
    return "".join(code), semicolons


def clean_sql(sql: str) -> str:
    """Check that `sql` is exactly one read-only SELECT/WITH query.

    Returns the query without a trailing semicolon. Raises UnsafeSQLError otherwise.
    """
    if not sql or not sql.strip():
        raise UnsafeSQLError("The SQL query is empty.")
    sql = sql.strip()
    code, semicolons = _scan(sql)

    if semicolons:
        if len(semicolons) > 1:
            raise UnsafeSQLError("Only one SQL statement is allowed.")
        before, after = code.split("\0" + "0" + "\0", 1)
        if after.strip():
            raise UnsafeSQLError("Only one SQL statement is allowed.")
        code = before
        sql = sql[: semicolons[0]].rstrip()

    if not re.match(r"\s*(select|with)\b", code, re.IGNORECASE):
        raise UnsafeSQLError("Only SELECT queries are allowed.")
    match = _FORBIDDEN.search(code)
    if match:
        raise UnsafeSQLError(f"The keyword {match.group(0).upper()} is not allowed.")
    return sql


_CTE_NAME = re.compile(
    r"(?:\bwith\s+(?:recursive\s+)?|,\s*)([A-Za-z_][A-Za-z0-9_]*)\s*(?:\([^()]*\))?\s*as\s*"
    r"(?:not\s+)?(?:materialized\s+)?\(",
    re.IGNORECASE,
)


def cte_names(sql: str) -> set[str]:
    """Names defined by WITH clauses in `sql` (lower case)."""
    code, _ = _scan(sql)
    return {m.group(1).lower() for m in _CTE_NAME.finditer(code)}
