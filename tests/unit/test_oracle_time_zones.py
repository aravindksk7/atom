"""Which queries are rewritten to return UTC.

tests/integration/test_oracle_time_zones_live.py reads the values from a real database."""
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy.dialects import oracle, postgresql

from etl_framework.db.oracle_time_zones import in_utc, named


def _connection(columns, dialect=oracle):
    """``columns``: name and Oracle type of each column the query returns."""
    parsed = []
    cursor = SimpleNamespace(parse=parsed.append, description=[(n, SimpleNamespace(name=t)) for n, t in columns])
    driver = SimpleNamespace(cursor=lambda: nullcontext(cursor))
    return SimpleNamespace(
        dialect=dialect.dialect(), connection=SimpleNamespace(driver_connection=driver), parsed=parsed)


ZONED = [("ID", "DB_TYPE_NUMBER"), ("AT", "DB_TYPE_TIMESTAMP_TZ")]


def test_only_zoned_columns_are_converted():
    sql, names = in_utc(_connection(ZONED), "SELECT id, at FROM t -- note")
    assert "(\nSELECT id, at FROM t -- note\n)" in sql
    assert "SYS_EXTRACT_UTC(CAST(atom_c1 AS TIMESTAMP(9) WITH TIME ZONE)) AS atom_c1" in sql
    assert "SYS_EXTRACT_UTC(CAST(atom_c0" not in sql
    assert names == ["id", "at"]


def test_names_that_oracle_accepts_for_no_alias_are_kept():
    """An expression without an alias is named after its text, at any length."""
    text = "TO_CHAR(SYSDATE,'YYYY-MM-DD\"T\"HH24')"
    sql, names = in_utc(_connection([*ZONED, (text, "DB_TYPE_VARCHAR"), ("X" * 200, "DB_TYPE_NUMBER")]), "SELECT 1 FROM t")
    assert text not in sql and "X" * 200 not in sql
    assert names == ["id", "at", text, "x" * 200]


def test_frames_get_the_names_of_the_query():
    frame = pd.DataFrame([[1, 2]], columns=["atom_c0", "atom_c1"])
    assert list(named(frame, ["a", "a"]).columns) == ["a", "a"]
    assert list(named(pd.DataFrame({"b": [1]}), None).columns) == ["b"]


@pytest.mark.parametrize("connection, query", [
    (_connection([("ID", "DB_TYPE_NUMBER"), ("AT", "DB_TYPE_TIMESTAMP")]), "SELECT id, at FROM t"),
    (_connection(ZONED, postgresql), "SELECT id, at FROM t"),
])
def test_other_queries_stay_as_they_are(connection, query):
    assert in_utc(connection, query) == (query, None)


def test_statements_that_are_not_queries_are_not_parsed():
    connection = _connection(ZONED)
    assert in_utc(connection, "DROP TABLE t") == ("DROP TABLE t", None)
    assert connection.parsed == []
