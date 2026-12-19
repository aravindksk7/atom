"""Which queries are rewritten to return UTC.

tests/integration/test_oracle_time_zones_live.py reads the values from a real database."""
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import oracle, postgresql

from etl_framework.db.oracle_time_zones import in_utc


def _connection(columns, dialect=oracle):
    """``columns``: name and Oracle type of each column the query returns."""
    parsed = []
    cursor = SimpleNamespace(parse=parsed.append, description=[(n, SimpleNamespace(name=t)) for n, t in columns])
    driver = SimpleNamespace(cursor=lambda: nullcontext(cursor))
    return SimpleNamespace(
        dialect=dialect.dialect(), connection=SimpleNamespace(driver_connection=driver), parsed=parsed)


ZONED = [("ID", "DB_TYPE_NUMBER"), ("AT", "DB_TYPE_TIMESTAMP_TZ")]


def test_only_zoned_columns_are_converted():
    sql = in_utc(_connection(ZONED), "SELECT id, at FROM t -- note")
    assert "(\nSELECT id, at FROM t -- note\n)" in sql
    assert 'atom_c0 AS "ID"' in sql
    assert 'SYS_EXTRACT_UTC(CAST(atom_c1 AS TIMESTAMP(9) WITH TIME ZONE)) AS "AT"' in sql


@pytest.mark.parametrize("connection, query", [
    (_connection([("ID", "DB_TYPE_NUMBER"), ("AT", "DB_TYPE_TIMESTAMP")]), "SELECT id, at FROM t"),
    (_connection(ZONED, postgresql), "SELECT id, at FROM t"),
])
def test_other_queries_stay_as_they_are(connection, query):
    assert in_utc(connection, query) == query


def test_statements_that_are_not_queries_are_not_parsed():
    connection = _connection(ZONED)
    assert in_utc(connection, "DROP TABLE t") == "DROP TABLE t"
    assert connection.parsed == []
