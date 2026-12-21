import sqlite3

import pytest

from datapilot.db import (
    AccessDeniedError,
    QueryError,
    _Authorizer,
    connect_ro,
    describe_schema,
    run_query,
)
from datapilot.rbac import ROLES, get_role
from datapilot.sql_guard import UnsafeSQLError


def q(settings, sql, role="admin", **kw):
    return run_query(settings.data_db_path, sql, get_role(role), **kw)


def test_admin_reads_everything(settings):
    result = q(settings, "SELECT name, email FROM customers LIMIT 3")
    assert result.columns == ["name", "email"]
    assert len(result.rows) == 3


@pytest.mark.parametrize("role, sql, what", [
    ("analyst", "SELECT email FROM customers", "customers.email"),
    ("analyst", "SELECT * FROM customers", "customers."),
    ("analyst", "SELECT c.customer_id FROM customers c WHERE c.name LIKE 'A%'", "customers.name"),
    ("marketing", "SELECT COUNT(*) FROM payments", "payments"),
    ("marketing", "SELECT * FROM sellers", "sellers"),
    ("support", "SELECT name FROM sellers", "sellers"),
    ("marketing", "SELECT (SELECT COUNT(*) FROM payments)", "payments"),
    ("marketing", "WITH p AS (SELECT amount FROM payments) SELECT SUM(amount) FROM p", "payments"),
    ("analyst", "SELECT order_id FROM orders WHERE customer_id IN "
                "(SELECT customer_id FROM customers WHERE phone IS NOT NULL)", "customers.phone"),
    ("analyst", "SELECT name FROM sqlite_master", "internal"),
])
def test_role_limits_are_enforced_by_the_database(settings, role, sql, what):
    with pytest.raises(AccessDeniedError) as err:
        q(settings, sql, role)
    assert what in str(err.value)
    assert role in str(err.value)


def test_allowed_columns_work_for_restricted_roles(settings):
    result = q(settings, "SELECT state, COUNT(*) FROM customers GROUP BY state", "analyst")
    assert result.rows


def test_unknown_function_is_refused(settings):
    # sqlite_version() is harmless but not on the allow-list; proves the list is applied.
    with pytest.raises(AccessDeniedError):
        q(settings, "SELECT sqlite_version()")


def test_writes_are_impossible_even_if_the_text_check_is_bypassed(settings):
    conn = connect_ro(settings.data_db_path)
    conn.set_authorizer(_Authorizer(get_role("admin")))
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM orders")
    conn.close()
    conn = connect_ro(settings.data_db_path)  # read-only file mode, no authorizer
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM orders")
    conn.close()


def test_unsafe_sql_rejected_before_running(settings):
    with pytest.raises(UnsafeSQLError):
        q(settings, "SELECT 1; DELETE FROM orders")


def test_row_limit_and_truncation_flag(settings):
    result = q(settings, "SELECT order_id FROM orders", max_rows=50)
    assert len(result.rows) == 50 and result.truncated and result.notes


def test_timeout_stops_long_queries(settings):
    slow = ("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) "
            "SELECT COUNT(*) FROM n")
    with pytest.raises(QueryError, match="longer than"):
        q(settings, slow, timeout_s=0.2)


def test_bad_column_gives_query_error(settings):
    with pytest.raises(QueryError):
        q(settings, "SELECT not_a_column FROM orders")


def test_schema_description_hides_forbidden_parts(settings):
    analyst = describe_schema(settings.data_db_path, ROLES["analyst"])
    assert "email" not in analyst and "customers(customer_id" in analyst
    marketing = describe_schema(settings.data_db_path, ROLES["marketing"])
    assert "payments" not in marketing and "sellers" not in marketing
    assert "email" in describe_schema(settings.data_db_path, ROLES["admin"])


def test_with_names_cannot_disguise_a_forbidden_table(settings):
    # "customers" is partly allowed for marketing; it must not become a window onto payments.
    with pytest.raises(UnsafeSQLError, match="reuse a table name"):
        q(settings, "WITH customers AS (SELECT amount FROM payments) SELECT * FROM customers",
          "marketing")


def test_recursive_queries_work_within_the_role(settings):
    result = q(settings, "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n "
                         "WHERE x < 5) SELECT SUM(x) FROM n", "marketing")
    assert result.rows == [[15]]
