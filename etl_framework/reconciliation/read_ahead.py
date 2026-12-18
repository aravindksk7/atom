"""Reads a query result until it is known whether it is large.

A small result becomes one DataFrame, as ever. Once a result passes a limit, the
rows read so far and the still open query are handed to the on-disk comparison,
so nothing is read twice and the whole result is never in memory.
"""
from __future__ import annotations

from collections import deque
from typing import Any, Iterator

import pandas as pd

from etl_framework.reconciliation.compare_memory import MB, memory_available

_SAMPLE_ROWS = 1000


def default_byte_limit() -> int:
    """Comparing in memory takes about four times the two results. With this
    limit per result, several large jobs at once still fit."""
    return max(16 * MB, memory_available() // 64)


def default_batch_rows(wanted: int) -> int:
    """Fewer rows at a time on a server below 16 GB: each side of each running
    job holds a batch, which adds up in a small container."""
    return min(wanted, max(10_000, int(100_000 * memory_available() / (16 * 1024 * MB))))


class ReadAhead:
    """One side of a comparison. ``iter_query_batches`` makes it usable as the
    engine of the on-disk comparison."""

    def __init__(self, engine, query: str, params: dict | None, *, batch_rows: int, max_rows: int, max_bytes: int):
        self._engine = engine
        self._query = query
        self._params = params
        self._batch_rows = batch_rows
        self._max_rows = max_rows
        self._max_bytes = max_bytes
        self._read: deque[pd.DataFrame] = deque()
        self._rest: Iterator[pd.DataFrame] | None = None
        self._env = getattr(engine, "_env", None)

    def __enter__(self) -> "ReadAhead":
        return self

    def __exit__(self, *exc: object) -> None:
        close = getattr(self._rest, "close", None)  # ends the query and its connection
        if close is not None:
            close()

    def why_large(self) -> str | None:
        """Read until the result ends (None) or a limit is passed (the reason)."""
        rows, size = 0, 0
        self._rest = self._open()
        for batch in self._rest:
            self._read.append(batch)
            rows += len(batch)
            size += _size(batch)
            if rows > self._max_rows:
                return f"more than {self._max_rows:,} rows"
            if size > self._max_bytes:
                return f"more than {self._max_bytes // MB:,} MB of data"
        return None

    def frame(self) -> pd.DataFrame:
        """The whole result, after ``why_large`` returned None."""
        batches = list(self._read)
        self._read.clear()
        if len(batches) < 2:
            return batches[0] if batches else pd.DataFrame()
        return pd.concat(_with_typed_blanks(batches), ignore_index=True)

    def iter_query_batches(self, query: str, params: dict | None = None, *, batch_size: int = 0) -> Iterator[pd.DataFrame]:
        while self._read:
            yield self._read.popleft()
        if self._rest is None:
            self._rest = self._open()
        yield from self._rest

    def _open(self) -> Iterator[pd.DataFrame]:
        batches = getattr(self._engine, "iter_query_batches", None)
        if batches is not None:
            return iter(batches(self._query, self._params, batch_size=self._batch_rows))
        return self._slices()

    def _slices(self) -> Iterator[pd.DataFrame]:
        """A source that is already in memory, such as a file that was read."""
        if self._params is None:
            whole = self._engine.execute_query(self._query)
        else:
            whole = self._engine.execute_query(self._query, self._params)
        if len(whole) <= self._max_rows and _size(whole) <= self._max_bytes:
            yield whole
            return
        for start in range(0, len(whole), self._batch_rows):
            yield whole.iloc[start:start + self._batch_rows]


def _size(frame: pd.DataFrame) -> int:
    if frame.empty:
        return 0
    sample = frame.iloc[::max(1, len(frame) // _SAMPLE_ROWS)]
    return int(sample.memory_usage(index=False, deep=True).sum() * len(frame) / len(sample))


def _with_typed_blanks(batches: list[pd.DataFrame]) -> list[pd.DataFrame]:
    """A batch without any value in a column gives that column no real type.
    It takes the type of the other batches, as in one read of the whole result."""
    changes: list[dict[Any, pd.Series]] = [{} for _ in batches]
    for position, column in enumerate(batches[0].columns):
        series = [batch.iloc[:, position] for batch in batches]
        blank = [pd.api.types.is_object_dtype(s) and s.isna().all() for s in series]
        if not any(blank) or all(blank):
            continue
        typed = next(s.dtype for s, is_blank in zip(series, blank) if not is_blank)
        if pd.api.types.is_object_dtype(typed) or pd.api.types.is_bool_dtype(typed):
            continue
        if pd.api.types.is_integer_dtype(typed):
            typed = "float64"
        for index, is_blank in enumerate(blank):
            if is_blank:
                changes[index][column] = pd.Series([None] * len(series[index]), index=series[index].index, dtype=typed)
    return [_replace(batch, change) if change else batch for batch, change in zip(batches, changes)]


def _replace(batch: pd.DataFrame, columns: dict[Any, pd.Series]) -> pd.DataFrame:
    out = batch.copy(deep=False)
    for name, series in columns.items():
        out[name] = series
    return out
