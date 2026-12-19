"""Reads Oracle rows in column form (Arrow) instead of one Python object per value.

The frames are the ones ``pd.read_sql`` gives, in about a quarter of the time.
Switched on with ``ATOM_ORACLE_ARROW=1``. A query Arrow cannot read exactly
raises ``NotPossible`` before its first batch, and the caller reads it as before.
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterator
from contextlib import closing
from decimal import Decimal

import pandas as pd
from sqlalchemy import text

SETTING = "ATOM_ORACLE_ARROW"
# From here on a double no longer holds every whole number.
_EXACT_IN_DOUBLE = 2 ** 53
_QUERY = re.compile(r"(?:\s|\(|--[^\n]*(?:\n|$)|/\*.*?\*/)*(?:SELECT|WITH)\b", re.IGNORECASE | re.DOTALL)


class NotPossible(Exception):
    """This query has to be read without Arrow."""


def enabled() -> bool:
    return os.environ.get(SETTING, "").strip().lower() in ("1", "true", "yes", "on")


def iter_batches(conn, query: str, params: dict | None, batch_size: int) -> Iterator[pd.DataFrame]:
    """``query`` on a SQLAlchemy connection, in frames of ``batch_size`` rows."""
    import pyarrow as pa

    if not _QUERY.match(query):
        raise NotPossible("it is not a SELECT")  # parsing can already run other statements
    raw = conn.connection.driver_connection
    sql, binds = _compile(conn, query, params)
    with raw.cursor() as cursor:
        cursor.parse(sql)
        described = cursor.description or []
    columns = [d[0] for d in described]
    if not columns or len(set(columns)) < len(columns):
        raise NotPossible("its columns need distinct names")
    types = [_arrow_type(pa, d) for d in described]
    exact = [i for i, d in enumerate(described) if _may_exceed_double(d)]
    if exact:
        # Arrow carries these numbers as doubles only. The few too large for
        # that also come as text.
        copies = []
        for number, position in enumerate(exact):
            name = '"' + columns[position].replace(":", r"\:") + '"'
            copies.append(
                f"CASE WHEN ABS({name}) >= {_EXACT_IN_DOUBLE} THEN "
                f"TO_CHAR({name}, 'TM9', 'NLS_NUMERIC_CHARACTERS=''.,''') END AS ATOM_EXACT_{number}"
            )
        sql, binds = _compile(conn, f"SELECT atom_q.*, {', '.join(copies)} FROM (\n{query}\n) atom_q", params)
    # Without a schema the driver takes nanoseconds for timestamps, and the
    # year 9999 silently becomes 1816.
    schema = pa.schema([(f"c{i}", t) for i, t in enumerate(types + [pa.large_string()] * len(exact))])
    names = [conn.dialect.normalize_name(c) for c in columns]

    with closing(raw.fetch_df_batches(sql, binds, size=batch_size, requested_schema=schema)) as batches:
        first = True
        for batch in batches:
            frame = pa.table(batch).to_pandas()
            if not first and frame.empty:
                continue
            first = False
            series = [frame.iloc[:, i] for i in range(len(columns))]
            for number, position in enumerate(exact):
                series[position] = _exact_numbers(series[position], frame.iloc[:, len(columns) + number])
            series = [s.astype(object).where(s.notna(), None) if s.isna().all() else s for s in series]
            out = pd.concat(series, axis=1)
            out.columns = names
            yield out


def _compile(conn, query: str, params: dict | None) -> tuple[str, dict]:
    compiled = text(query).compile(dialect=conn.dialect)
    missing = set(compiled.binds) - set(params or {})
    if missing or compiled.escaped_bind_names:
        raise NotPossible("its parameters are missing or have unusual names")
    binds = {name: params[name] for name in compiled.binds} if params else {}
    if any(not isinstance(value, (str, int, float)) for value in binds.values()):
        raise NotPossible("it has parameters other than text and numbers")
    return str(compiled), binds


def _arrow_type(pa, described):
    kind, precision, scale = described[1].name, described[4], described[5]
    if kind == "DB_TYPE_NUMBER":
        return pa.int64() if scale == 0 and 0 < (precision or 0) <= 18 else pa.float64()
    if kind in ("DB_TYPE_BINARY_FLOAT", "DB_TYPE_BINARY_DOUBLE"):
        return pa.float64()
    if kind == "DB_TYPE_DATE" or kind.startswith("DB_TYPE_TIMESTAMP"):
        return pa.timestamp("us")
    if kind in ("DB_TYPE_VARCHAR", "DB_TYPE_NVARCHAR", "DB_TYPE_CHAR", "DB_TYPE_NCHAR",
                "DB_TYPE_CLOB", "DB_TYPE_NCLOB", "DB_TYPE_LONG", "DB_TYPE_LONG_NVARCHAR"):
        return pa.large_string()
    if kind in ("DB_TYPE_RAW", "DB_TYPE_BLOB", "DB_TYPE_LONG_RAW"):
        return pa.large_binary()
    if kind == "DB_TYPE_BOOLEAN":
        return pa.bool_()
    raise NotPossible(f"column {described[0]!r} is of type {kind}")


def _may_exceed_double(described) -> bool:
    """Whole numbers that the ordinary read returns exactly and a double may
    not. Numbers with decimal places are doubles in both."""
    precision, scale = described[4] or 0, described[5]
    if described[1].name != "DB_TYPE_NUMBER":
        return False
    return precision > 18 if scale == 0 else precision == 0


def _exact_numbers(doubles: pd.Series, texts: pd.Series) -> pd.Series:
    """One NUMBER column: whole numbers as integers, others as doubles."""
    large = texts.notna().to_numpy()
    if not large.any():
        whole = len(doubles) and doubles.notna().all() and (doubles % 1 == 0).all()
        return doubles.astype("int64") if whole else doubles
    cells = []
    for value, digits, is_large in zip(doubles, texts, large):
        if is_large:
            exact = Decimal(digits)
            cells.append(int(exact) if exact == exact.to_integral_value() else float(exact))
        elif value != value:
            cells.append(None)
        else:
            cells.append(int(value) if value.is_integer() else value)
    if any(isinstance(cell, float) for cell in cells):
        # The ordinary read does the same, except next to whole numbers above
        # 64 bits: there it keeps int and Decimal objects side by side.
        return doubles
    return pd.DataFrame.from_records([(c,) for c in cells], columns=[doubles.name], coerce_float=True).iloc[:, 0]
