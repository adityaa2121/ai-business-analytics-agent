import pytest

from app.agent.sql_guard import UnsafeSQLError, validate_sql


@pytest.mark.parametrize("sql", [
    "SELECT * FROM orders",
    "WITH x AS (SELECT region_id FROM orders) SELECT count(*) FROM x",
    "SELECT name FROM products UNION SELECT name FROM regions",
])
def test_allows_selects(sql):
    out = validate_sql(sql, row_limit=100)
    assert "LIMIT 100" in out


@pytest.mark.parametrize("sql,reason", [
    ("DELETE FROM orders", "Only SELECT"),
    ("SELECT 1; DROP TABLE orders", "Exactly one"),
    ("SELECT pg_sleep(5)", "pg_sleep"),
    ("SELECT * FROM pg_user", "not available"),
    ("SELECT * FROM information_schema.tables", "not allowed"),
    ("SELECT * FROM doc_chunks", "not available"),
    ("SELECT * INTO hacked FROM orders", "INTO"),
    ("UPDATE orders SET status = 'x'", "Only SELECT"),
])
def test_blocks_unsafe(sql, reason):
    with pytest.raises(UnsafeSQLError, match=reason):
        validate_sql(sql)


def test_caps_large_limit():
    assert "LIMIT 50" in validate_sql("SELECT * FROM orders LIMIT 100000", row_limit=50)
