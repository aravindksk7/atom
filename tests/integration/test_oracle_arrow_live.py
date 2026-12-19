"""Live Oracle: rows read through Arrow are the frames the ordinary read gives.

Start: docker compose -f docker-compose.integration.yml up -d --wait oracle
Run:   RUN_LIVE_LARGE_TABLE_TESTS=1 python -m pytest tests/integration/test_oracle_arrow_live.py -v
Stop:  docker compose -f docker-compose.integration.yml down -v --remove-orphans
"""
from __future__ import annotations

import logging
import os
import random

import pandas as pd
import pytest

oracledb = pytest.importorskip("oracledb")

from etl_framework.config.models import EnvironmentConfig
from etl_framework.db.engine import DBEngine

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE_LARGE_TABLE_TESTS") != "1",
    reason="set RUN_LIVE_LARGE_TABLE_TESTS=1 and start oracle from docker-compose.integration.yml",
)

# One column each: the values of its rows.
SAME = {
    "number_whole": ["CAST(5 AS NUMBER)", "CAST(-6 AS NUMBER)"],
    "number_above_2_53": ["CAST(9007199254740993 AS NUMBER)", "CAST(-9007199254740993 AS NUMBER)"],
    "number_above_2_63": ["CAST(9223372036854775809 AS NUMBER)", "CAST(5 AS NUMBER)"],
    "number_above_2_63_and_negative": ["CAST(9223372036854775809 AS NUMBER)", "CAST(-5 AS NUMBER)"],
    "number_above_2_64": ["CAST(12345678901234567890123456789012345678 AS NUMBER)", "CAST(5 AS NUMBER)"],
    "number_1e50": ["CAST(1e50 AS NUMBER)", "CAST(5 AS NUMBER)"],
    "number_1e100": ["CAST(1e100 AS NUMBER)", "CAST(5 AS NUMBER)"],
    "number_tiny": ["CAST(1e-100 AS NUMBER)", "CAST(5 AS NUMBER)"],
    "number_fraction": ["CAST(0.1 AS NUMBER)", "CAST(1 AS NUMBER) / 3"],
    "number_fraction_and_large": ["CAST(0.1 AS NUMBER)", "CAST(9007199254740993 AS NUMBER)"],
    "number_large_fraction": ["CAST(1234567890123456789.5 AS NUMBER)", "CAST(5 AS NUMBER)"],
    "number_and_null": ["CAST(7 AS NUMBER)", "CAST(NULL AS NUMBER)"],
    "number_large_and_null": ["CAST(9007199254740993 AS NUMBER)", "CAST(NULL AS NUMBER)"],
    "number_huge_and_null": ["CAST(12345678901234567890123456789012345678 AS NUMBER)", "CAST(NULL AS NUMBER)"],
    "number_5": ["CAST(5 AS NUMBER(5))", "CAST(NULL AS NUMBER(5))"],
    "number_18": ["CAST(999999999999999999 AS NUMBER(18))", "CAST(6 AS NUMBER(18))"],
    "number_19": ["CAST(9223372036854775808 AS NUMBER(19))", "CAST(6 AS NUMBER(19))"],
    "number_38": ["CAST(12345678901234567890123456789012345678 AS NUMBER(38))", "CAST(6 AS NUMBER(38))"],
    "number_12_2": ["CAST(5.25 AS NUMBER(12,2))", "CAST(NULL AS NUMBER(12,2))"],
    "number_12_2_whole": ["CAST(5 AS NUMBER(12,2))", "CAST(6 AS NUMBER(12,2))"],
    "number_38_10": ["CAST(1234567890123456789012345678.0123456789 AS NUMBER(38,10))", "CAST(6 AS NUMBER(38,10))"],
    "number_5_minus_2": ["CAST(500 AS NUMBER(5,-2))", "CAST(600 AS NUMBER(5,-2))"],
    "integer": ["CAST(5 AS INTEGER)", "CAST(9007199254740993 AS INTEGER)"],
    "float": ["CAST(0.1 AS FLOAT)", "CAST(2 AS FLOAT)"],
    "float_whole": ["CAST(1 AS FLOAT)", "CAST(2 AS FLOAT)"],
    "float_whole_large": ["CAST(9007199254740993 AS FLOAT)", "CAST(2 AS FLOAT)"],
    "binary_float": ["CAST(0.1 AS BINARY_FLOAT)", "CAST(2 AS BINARY_FLOAT)"],
    "binary_double": ["CAST(0.1 AS BINARY_DOUBLE)", "BINARY_DOUBLE_INFINITY"],
    "binary_double_whole": ["CAST(1 AS BINARY_DOUBLE)", "CAST(2 AS BINARY_DOUBLE)"],
    "binary_double_nan": ["BINARY_DOUBLE_NAN", "CAST(2 AS BINARY_DOUBLE)"],
    "date": ["DATE '0001-01-02'", "TO_DATE('9999-12-31 23:59:59','YYYY-MM-DD HH24:MI:SS')"],
    "date_and_null": ["DATE '2024-01-02'", "CAST(NULL AS DATE)"],
    "timestamp": ["TIMESTAMP '2024-01-02 03:04:05.123456'", "CAST(NULL AS TIMESTAMP)"],
    "timestamp_far": ["TIMESTAMP '9999-12-31 00:00:00'", "TIMESTAMP '0001-01-01 00:00:00'"],
    "timestamp_9": ["CAST(TIMESTAMP '2024-01-02 03:04:05.123456789' AS TIMESTAMP(9))",
                    "CAST(TIMESTAMP '1960-01-02 03:04:05.123456789' AS TIMESTAMP(9))"],
    "timestamp_tz": ["TIMESTAMP '2024-01-02 03:04:05.123456 +02:00'", "TIMESTAMP '2024-01-02 03:04:05 +00:00'"],
    "timestamp_local_tz": ["CAST(TIMESTAMP '2024-01-02 03:04:05.1 +02:00' AS TIMESTAMP WITH LOCAL TIME ZONE)",
                           "CAST(NULL AS TIMESTAMP WITH LOCAL TIME ZONE)"],
    "varchar": ["'a'", "NULL"],
    "varchar_unicode": ["UNISTR('\\00e9\\4e2d')", "N' b '"],
    "char": ["CAST('a' AS CHAR(3))", "CAST(NULL AS CHAR(3))"],
    "raw": ["HEXTORAW('00FF')", "NULL"],
    "clob": ["TO_CLOB(RPAD('x', 4000, 'y')) || RPAD('z', 4000, 'w')", "TO_CLOB(NULL)"],
    "blob": ["TO_BLOB(HEXTORAW('00FF'))", "EMPTY_BLOB()"],
    "boolean": ["TRUE", "FALSE"],
    "boolean_and_null": ["TRUE", "CAST(NULL AS BOOLEAN)"],
    "all_null_number": ["CAST(NULL AS NUMBER)", "CAST(NULL AS NUMBER)"],
    "all_null_date": ["CAST(NULL AS DATE)", "CAST(NULL AS DATE)"],
    "all_null_varchar": ["CAST(NULL AS VARCHAR2(5))", "CAST(NULL AS VARCHAR2(5))"],
}
OTHER_READ = {
    "interval": "SELECT INTERVAL '1 02:03:04' DAY TO SECOND v FROM dual",
    "rowid": "SELECT ROWID v FROM dual",
    "two_columns_of_one_name": "SELECT 1 a, 2 a FROM dual",
}


@pytest.fixture(scope="module")
def engine():
    with DBEngine(EnvironmentConfig(
        name="oracle", db_type="oracle", db_host=os.getenv("LIVE_ORACLE_HOST", "127.0.0.1"),
        db_port=int(os.getenv("LIVE_ORACLE_PORT", "1521")), db_name="FREEPDB1",
        db_user="e2e_src", db_password="Oracle_Test_12345",
    )) as made:
        yield made
        made.dispose()


def _read(engine, monkeypatch, arrow, query, params=None, batch_size=1000):
    monkeypatch.setenv("ATOM_ORACLE_ARROW", "1" if arrow else "0")
    return list(engine.iter_query_batches(query, params, batch_size=batch_size))


def _both(engine, monkeypatch, caplog, query, params=None, batch_size=1000, through_arrow=True):
    ordinary = _read(engine, monkeypatch, False, query, params, batch_size)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="etl_framework.db.engine"):
        arrow = _read(engine, monkeypatch, True, query, params, batch_size)
    assert ("without Arrow" not in caplog.text) is through_arrow, caplog.text
    assert len(arrow) == len(ordinary)
    for left, right in zip(arrow, ordinary):
        pd.testing.assert_frame_equal(left, right, check_exact=True)
    return arrow


@pytest.mark.parametrize("name", SAME)
def test_same_frame(engine, monkeypatch, caplog, name):
    first, second = SAME[name]
    _both(engine, monkeypatch, caplog, f"SELECT {first} v FROM dual UNION ALL SELECT {second} FROM dual")


@pytest.mark.parametrize("name", OTHER_READ)
def test_columns_arrow_cannot_carry_use_the_ordinary_read(engine, monkeypatch, caplog, name):
    _both(engine, monkeypatch, caplog, OTHER_READ[name], through_arrow=False)


def _numbers(seed, digits, exponents):
    rng = random.Random(seed)
    return [f"{rng.choice(('', '-'))}{rng.randrange(10 ** rng.randint(1, digits))}e{rng.randint(*exponents)}"
            for _ in range(300)]


def _as_number(values):
    return " UNION ALL ".join(f"SELECT CAST({v} AS NUMBER) v, CAST(MOD({v}, 1e20) AS NUMBER(38,15)) w FROM dual"
                              for v in values)


@pytest.mark.parametrize("digits, exponents", [(38, (-60, -20)), (18, (-20, 0)), (38, (0, 20)), (18, (0, 0))])
def test_numbers_of_every_size(engine, monkeypatch, caplog, digits, exponents):
    _both(engine, monkeypatch, caplog, _as_number(_numbers(5, digits, exponents)))


def test_fractions_next_to_numbers_above_64_bits_are_doubles(engine, monkeypatch):
    """The one known difference: the ordinary read keeps int and Decimal objects."""
    query = _as_number(_numbers(6, 38, (-45, 20)))
    (ordinary,), (arrow,) = (_read(engine, monkeypatch, on, query) for on in (False, True))
    assert ordinary.v.dtype == object and arrow.v.dtype == "float64"
    assert arrow.v.tolist() == [float(v) for v in ordinary.v]

def test_names_batches_and_order_by(engine, monkeypatch, caplog):
    batches = _both(
        engine, monkeypatch, caplog,
        'WITH t AS (SELECT LEVEL id FROM dual CONNECT BY LEVEL <= 25)\n'
        'SELECT id, id * 2 "Mixed", id "a:b", COUNT(*) OVER () total FROM t ORDER BY id DESC -- last', batch_size=10)
    assert [len(b) for b in batches] == [10, 10, 5]
    assert list(batches[0].columns) == ["id", "Mixed", "a:b", "total"]


def test_no_rows(engine, monkeypatch, caplog):
    (frame,) = _both(engine, monkeypatch, caplog, "SELECT 1 id, 'x' name FROM dual WHERE 1 = 0")
    assert list(frame.columns) == ["id", "name"]


def test_parameters(engine, monkeypatch, caplog):
    query = "SELECT LEVEL id, :word word FROM dual WHERE :word = 'a' CONNECT BY LEVEL <= :many"
    (frame,) = _both(engine, monkeypatch, caplog, query, {"word": "a", "many": 3, "unused": 1})
    assert len(frame) == 3


def test_sql_errors_read_as_before(engine, monkeypatch):
    for arrow in (False, True):
        with pytest.raises(Exception, match="ORA-00942"):
            _read(engine, monkeypatch, arrow, "SELECT * FROM no_such_table")


def test_stopping_early_gives_the_connection_back(engine, monkeypatch):
    monkeypatch.setenv("ATOM_ORACLE_ARROW", "1")
    rows = engine.iter_query_batches("SELECT LEVEL id FROM dual CONNECT BY LEVEL <= 1000", batch_size=10)
    next(rows)
    rows.close()
    assert engine._engine.pool.checkedout() == 0
    assert engine.execute_query("SELECT 1 a FROM dual").a[0] == 1
