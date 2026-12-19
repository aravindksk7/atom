"""Live Oracle: zoned timestamps are read as the instant they stand for, in UTC.

Start: docker compose -f docker-compose.integration.yml up -d --wait oracle postgres
Run:   RUN_LIVE_LARGE_TABLE_TESTS=1 python -m pytest tests/integration/test_oracle_time_zones_live.py -v
Stop:  docker compose -f docker-compose.integration.yml down -v --remove-orphans
"""
from __future__ import annotations

import logging
import os

import pandas as pd
import pytest

pytest.importorskip("oracledb")
psycopg = pytest.importorskip("psycopg")

from etl_framework.config.models import EnvironmentConfig
from etl_framework.db.engine import DBEngine
from etl_framework.reconciliation.data_sources import _extract_sql_source
from etl_framework.reconciliation.engine import ReconciliationEngine

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE_LARGE_TABLE_TESTS") != "1",
    reason="set RUN_LIVE_LARGE_TABLE_TESTS=1 and start oracle and postgres from docker-compose.integration.yml",
)
ORACLE = (os.getenv("LIVE_ORACLE_HOST", "127.0.0.1"), int(os.getenv("LIVE_ORACLE_PORT", "1521")))
POSTGRES = (os.getenv("LIVE_POSTGRES_HOST", "127.0.0.1"), int(os.getenv("LIVE_POSTGRES_PORT", "25432")))

THREE_AT_PLUS_TWO = "TIMESTAMP '2024-07-02 03:04:05.123456 +02:00'"
INSTANT = pd.Timestamp("2024-07-02 01:04:05.123456")


@pytest.fixture(scope="module")
def oracle():
    with DBEngine(EnvironmentConfig(
        name="oracle", db_type="oracle", db_host=ORACLE[0], db_port=ORACLE[1], db_name="FREEPDB1",
        db_user="e2e_src", db_password="Oracle_Test_12345",
    )) as made:
        yield made
        made.dispose()


@pytest.fixture(scope="module")
def postgres():
    with DBEngine(EnvironmentConfig(
        name="postgres", db_type="postgresql", db_host=POSTGRES[0], db_port=POSTGRES[1], db_name="atom_live",
        db_user="atom", db_password="Atom_Test_12345", db_sslmode="disable",
    )) as made:
        yield made
        made.dispose()


@pytest.fixture(params=["whole", "batches", "arrow"])
def read(request, oracle, monkeypatch):
    monkeypatch.setenv("ATOM_ORACLE_ARROW", "1" if request.param == "arrow" else "0")
    if request.param == "whole":
        return oracle.execute_query
    return lambda query, params=None: pd.concat(oracle.iter_query_batches(query, params, batch_size=10))


@pytest.mark.parametrize("value", [
    THREE_AT_PLUS_TWO,
    "TIMESTAMP '2024-07-01 20:04:05.123456 -05:00'",
    "TIMESTAMP '2024-07-02 03:04:05.123456 Europe/Paris'",
    f"CAST({THREE_AT_PLUS_TWO} AS TIMESTAMP WITH LOCAL TIME ZONE)",
    "TIMESTAMP '2024-07-02 01:04:05.123456'",
    "CAST(TIMESTAMP '2024-07-02 03:04:05.123456999 +02:00' AS TIMESTAMP(9) WITH TIME ZONE)",
    "CAST(TIMESTAMP '2024-07-02 03:04:05.123456999 +02:00' AS TIMESTAMP(9) WITH LOCAL TIME ZONE)",
])
def test_the_instant_is_read(read, value):
    assert read(f"SELECT {value} v FROM dual").v.tolist() == [INSTANT]


def test_the_rest_of_the_query_is_untouched(read):
    frame = read(
        f"WITH t AS (SELECT LEVEL id FROM dual CONNECT BY LEVEL <= 25)\n"
        f'SELECT id, {THREE_AT_PLUS_TWO} "When", :word "a:b", CAST(NULL AS TIMESTAMP WITH TIME ZONE) never '
        "FROM t WHERE id <= :many ORDER BY id DESC -- last", {"word": "x", "many": 15})
    assert list(frame.columns) == ["id", "When", "a:b", "never"]
    assert frame.id.tolist() == list(range(15, 0, -1))
    assert set(frame["When"]) == {INSTANT} and set(frame["a:b"]) == {"x"} and frame.never.isna().all()


def test_columns_of_one_name(read):
    frame = read(f"SELECT 1 a, {THREE_AT_PLUS_TWO} a FROM dual")
    assert list(frame.columns) == ["a", "a"] and frame.iloc[0].tolist() == [1, INSTANT]


@pytest.mark.parametrize("expression", [
    """TO_CHAR(DATE '2024-07-02', 'YYYY-MM-DD"T"HH24')""",
    "CASE WHEN 1 = 1 THEN 'a' " + " ".join(f"WHEN 1 = {i} THEN 'other value {i}'" for i in range(2, 9)) + " END",
    "1+1",
    "12345678901234567890 + 0",
])
def test_expressions_without_an_alias(read, expression):
    """They get the same name and value as without a zoned column next to them."""
    alone = read(f"SELECT {expression} FROM dual")
    frame = read(f"SELECT {expression}, {THREE_AT_PLUS_TWO} v FROM dual")
    assert list(frame.columns) == [*alone.columns, "v"]
    assert frame.iloc[0].tolist() == [alone.iloc[0, 0], INSTANT]


@pytest.fixture(scope="module")
def tables(oracle, postgres):
    """Ids 1 and 2 are the same instants everywhere, written with other offsets
    in tz_b. Id 3 shows the same clock time but is another instant in tz_b."""
    rows = {
        "tz_a": ["03:00:00 +02:00", "23:30:00 -05:00", "03:00:00 +02:00"],
        "tz_b": ["01:00:00 +00:00", "20:30:00 -08:00", "03:00:00 +00:00"],
    }

    def drop():
        with oracle._engine.begin() as conn:
            for table in rows:
                conn.exec_driver_sql(f"BEGIN EXECUTE IMMEDIATE 'DROP TABLE {table} PURGE'; "
                                     "EXCEPTION WHEN OTHERS THEN NULL; END;")
        with postgres._engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE IF EXISTS tz_b")

    drop()
    with oracle._engine.begin() as conn:
        for table, times in rows.items():
            conn.exec_driver_sql(f"CREATE TABLE {table} (id NUMBER(9), zoned TIMESTAMP WITH TIME ZONE, "
                                 "here TIMESTAMP WITH LOCAL TIME ZONE)")
            for number, time in enumerate(times, 1):
                value = f"TIMESTAMP '2024-07-02 {time}'"
                conn.exec_driver_sql(f"INSERT INTO {table} VALUES ({number}, {value}, {value})")
    with postgres._engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE tz_b (id integer, zoned timestamptz, here timestamptz)")
        for number, time in enumerate(rows["tz_b"], 1):
            conn.exec_driver_sql(f"INSERT INTO tz_b VALUES ({number}, '2024-07-02 {time}', '2024-07-02 {time}')")
    yield
    drop()


@pytest.mark.parametrize("arrow", ["0", "1"])
@pytest.mark.parametrize("strategy", ["in_memory", "streaming", "pushdown"])
@pytest.mark.parametrize("column", ["zoned", "here"])
@pytest.mark.parametrize("other", ["oracle", "postgres"])
def test_comparisons_go_by_the_instant(tables, request, monkeypatch, caplog, other, column, strategy, arrow):
    monkeypatch.setenv("ATOM_ORACLE_ARROW", arrow)
    engine = ReconciliationEngine(
        request.getfixturevalue("oracle"), request.getfixturevalue(other), key_columns=["id"], strategy=strategy)
    queries = [f"SELECT id, {column} FROM {table}" for table in ("tz_a", "tz_b")]
    with caplog.at_level(logging.INFO):
        result = engine.reconcile(queries[0], "zones", target_query=queries[1])
    assert "pushdown unavailable" not in caplog.text
    assert (result.value_mismatch_count, result.missing_in_target_count, result.missing_in_source_count) == (1, 0, 0)
    assert int(result.mismatches[0].key_values["id"]) == 3


@pytest.mark.parametrize("spec", [{"query": "SELECT * FROM tz_a ORDER BY id"}, {"table": "tz_a"}])
def test_sources_with_a_connection_string(tables, spec):
    url = f"oracle+oracledb://e2e_src:Oracle_Test_12345@{ORACLE[0]}:{ORACLE[1]}/?service_name=FREEPDB1"
    frame = _extract_sql_source({"connection_string": url, **spec})
    expected = [pd.Timestamp("2024-07-02 01:00"), pd.Timestamp("2024-07-03 04:30"), pd.Timestamp("2024-07-02 01:00")]
    for column in (frame.zoned, frame.here):
        assert pd.to_datetime(column, utc=True).dt.tz_localize(None).tolist() == expected
