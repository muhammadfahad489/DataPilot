import pytest

from datapilot.sql_guard import UnsafeSQLError, clean_sql


@pytest.mark.parametrize("sql, expected", [
    ("SELECT 1", "SELECT 1"),
    ("select 1;", "select 1"),
    ("  SELECT 1 ;  ", "SELECT 1"),
    ("SELECT 1; -- trailing comment", "SELECT 1"),
    ("WITH t AS (SELECT 1 AS x) SELECT x FROM t", "WITH t AS (SELECT 1 AS x) SELECT x FROM t"),
    ("SELECT 'a;b' AS s", "SELECT 'a;b' AS s"),
    ("SELECT 'it''s' AS s", "SELECT 'it''s' AS s"),
    ("SELECT 'drop table x' AS s", "SELECT 'drop table x' AS s"),
    ('SELECT "update" FROM t', 'SELECT "update" FROM t'),
    ("select(1)", "select(1)"),
    ("-- note\nSELECT 1", "-- note\nSELECT 1"),
])
def test_accepts_single_select(sql, expected):
    assert clean_sql(sql) == expected


@pytest.mark.parametrize("sql", [
    "", "   ", "DELETE FROM orders", "UPDATE orders SET status='x'",
    "DROP TABLE orders", "INSERT INTO x VALUES (1)", "PRAGMA table_info(orders)",
    "ATTACH DATABASE 'x.db' AS x", "SELECT 1; SELECT 2", "SELECT 1; DROP TABLE orders",
    "SELECT 1; DROP TABLE orders; --", "SELECT 'unterminated", "SELECT 1 /* open comment",
    "WITH x AS (DELETE FROM orders) SELECT 1", "SELECT load_extension('evil')",
    "VACUUM", "/* hidden */ DELETE FROM orders", "SELECT 1;;",
    "REPLACE INTO orders VALUES (1)", "CREATE TABLE x(a)",
])
def test_rejects_anything_else(sql):
    with pytest.raises(UnsafeSQLError):
        clean_sql(sql)
