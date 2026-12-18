from __future__ import annotations

import pytest

from etl_framework.db.sql_utils import (
    is_read_only_sql,
    quote_identifier,
    reject_mutating_sql,
    strip_trailing_semicolon,
    validate_identifier,
    wrap_query,
)


def test_read_only_sql_detection():
    assert is_read_only_sql("SELECT * FROM orders;")
    assert is_read_only_sql("WITH x AS (SELECT 1) SELECT * FROM x")
    assert not is_read_only_sql("DELETE FROM orders")
    assert not is_read_only_sql("SELECT * FROM a; SELECT * FROM b")


@pytest.mark.parametrize("sql", [
    "SELECT * FROM t WHERE name = 'x--' ; DROP TABLE t",
    "SELECT 1 /* ' */ ; DROP TABLE t",
    'SELECT * FROM t WHERE "a--" = 1 ; DROP TABLE t',
    "DELETE FROM t",
    "SELECT E'\\'' ; DROP TABLE t ; --'",
    "SELECT 'a\\' ; DROP TABLE t --'",
])
def test_read_only_sql_rejects_statements_hidden_near_literals_and_comments(sql):
    assert not is_read_only_sql(sql)


@pytest.mark.parametrize("sql", [
    "SELECT * FROM t WHERE a = 'a;b'",
    "SELECT * FROM t WHERE action IN ('INSERT','UPDATE')",
    "SELECT 'it''s' AS x",
    "SELECT 'C:\\temp' AS p",
    "SELECT * FROM t WHERE p LIKE 'C:\\%'",
    "SELECT 1 -- trailing comment",
    "SELECT 1 /* c */ FROM t;",
])
def test_read_only_sql_accepts_literals_and_comments(sql):
    assert is_read_only_sql(sql)


def test_backticks_hide_nothing_outside_bigquery():
    # Postgres reads $$`$$ as a string, so the DELETE between two of them runs.
    assert not is_read_only_sql("SELECT $$`$$; DELETE FROM t; SELECT $$`$$")


@pytest.mark.parametrize("sql", [
    # Postgres reads each one as a SELECT, a DELETE that runs, and another SELECT.
    "SELECT $$'$$; DELETE FROM t; SELECT $$'$$",
    "SELECT $tag$'$tag$; DELETE FROM t; SELECT $tag$'$tag$",
    "SELECT $$/*$$; DELETE FROM t; SELECT $$*/$$",
    "SELECT $$--$$; DELETE FROM t",
    "SELECT ARRAY[']']; DELETE FROM t; SELECT ARRAY[']']",
    "SELECT 1 /* /* */ ' */; DELETE FROM t --'",
])
def test_read_only_sql_rejects_statements_hidden_by_postgres_syntax(sql):
    assert not is_read_only_sql(sql)


@pytest.mark.parametrize("sql", [
    "SELECT * FROM v$session WHERE sid = 1",
    "SELECT a$b, c$d FROM t WHERE x = $1 AND y = $2",
    "SELECT $$it's; a DELETE$$ AS note",
    "SELECT [update], [Order's] FROM [create table]",
    "SELECT tags[1], ARRAY['a;b', 'DROP'] FROM t",
])
def test_read_only_sql_accepts_dollars_and_brackets(sql):
    assert is_read_only_sql(sql)


@pytest.mark.parametrize("sql", [
    "SELECT REPLACE(name, 'a', 'b') FROM t",
    "SELECT * REPLACE (UPPER(name) AS name) FROM t",
    "SELECT * FROM `my-proj.update.orders`",
    "SELECT `delete`, `create` FROM `proj-1.ds.tbl--name`",
    "SELECT `my\\`col` FROM `proj.ds.tbl`",
    "SELECT 1 # it's a note; delete later\nFROM t",
    "SELECT '''it's; DELETE''' AS a, \"\"\"x\"y\"\"\" AS b",
    "SELECT r'\\d+; drop' AS pattern",
    "SELECT ['a]', 'b'][OFFSET(0)]",
    "SELECT 1 /* delete */ -- drop\r\nFROM t;",
])
def test_bigquery_read_only_accepts(sql):
    assert is_read_only_sql(sql, dialect="bigquery")
    assert reject_mutating_sql(sql, dialect="bigquery")


@pytest.mark.parametrize("sql", [
    "SELECT * FROM `unclosed",
    "SELECT `a\\` ; DROP TABLE t",
    "DELETE FROM `proj.ds.tbl`",
    "CREATE OR REPLACE TABLE t AS SELECT 1",
    "SELECT 1; CREATE OR REPLACE TABLE t AS SELECT 1",
    "SELECT `a` FROM `b` ; DELETE FROM `c`",
    # Each one is a valid BigQuery script whose DELETE runs.
    "SELECT 1 # '\n; DELETE FROM t WHERE true; SELECT 1 # '",
    "SELECT '''a'b'''; DELETE FROM t WHERE true; SELECT '''a'b'''",
    'SELECT ["]"]; DELETE FROM t WHERE true; SELECT ["["]',
    "SELECT 1 # \r; DELETE FROM t WHERE true",
    "SELECT 'unclosed",
    "SELECT 1 /* unclosed",
])
def test_bigquery_read_only_rejects_hidden_statements(sql):
    assert not is_read_only_sql(sql, dialect="bigquery")
    with pytest.raises(ValueError, match="read-only"):
        reject_mutating_sql(sql, dialect="bigquery")


def test_reject_mutating_sql_returns_clean_query():
    assert reject_mutating_sql(" SELECT 1; ") == "SELECT 1"
    with pytest.raises(ValueError, match="read-only"):
        reject_mutating_sql("DROP TABLE orders")


def test_identifier_helpers():
    assert validate_identifier("orders_1") == "orders_1"
    assert quote_identifier("orders", "sqlserver") == "[orders]"
    assert wrap_query("SELECT 1", "src") == '(SELECT 1) AS "src"'
    with pytest.raises(ValueError):
        validate_identifier("orders;drop")


def test_strip_trailing_semicolon():
    assert strip_trailing_semicolon(" SELECT 1;; ") == "SELECT 1"
