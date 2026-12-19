"""Oracle reads through Arrow: when they are used, and what happens when they fail.

tests/integration/test_oracle_arrow_live.py compares the values with a real database."""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import create_engine

from etl_framework.db import oracle_arrow
from etl_framework.db.engine import DBEngine


@pytest.fixture
def engine():
    """An engine that takes itself for Oracle; its ordinary read is SQLite's."""
    sqlite = create_engine("sqlite://")
    sqlite.dialect.name = "oracle"
    with DBEngine(SimpleNamespace(name="x"), _engine=sqlite) as made:
        yield made
        made.dispose()


def _rows(engine):
    return [batch["a"].tolist() for batch in engine.iter_query_batches("SELECT 1 AS a", batch_size=5)]


def test_off_unless_switched_on(engine, monkeypatch):
    monkeypatch.delenv("ATOM_ORACLE_ARROW", raising=False)
    monkeypatch.setattr(oracle_arrow, "iter_batches", lambda *a: pytest.fail("Arrow was used"))
    assert _rows(engine) == [[1]]


def test_only_for_oracle(engine, monkeypatch):
    monkeypatch.setenv("ATOM_ORACLE_ARROW", "1")
    engine._engine.dialect.name = "sqlite"
    monkeypatch.setattr(oracle_arrow, "iter_batches", lambda *a: pytest.fail("Arrow was used"))
    assert _rows(engine) == [[1]]


def test_a_failure_before_the_first_batch_uses_the_ordinary_read(engine, monkeypatch, caplog):
    monkeypatch.setenv("ATOM_ORACLE_ARROW", "1")
    with caplog.at_level("INFO"):
        assert _rows(engine) == [[1]]  # SQLite's cursor has no parse()
    assert "without Arrow" in caplog.text


def test_a_failure_after_rows_were_handed_out_is_raised(engine, monkeypatch):
    def breaks(*_):
        yield pd.DataFrame({"a": [7]})
        raise RuntimeError("connection lost")

    monkeypatch.setenv("ATOM_ORACLE_ARROW", "1")
    monkeypatch.setattr(oracle_arrow, "iter_batches", breaks)
    batches = engine.iter_query_batches("SELECT 1 AS a", batch_size=5)
    assert next(batches)["a"].tolist() == [7]
    with pytest.raises(RuntimeError, match="connection lost"):
        next(batches)


@pytest.mark.parametrize("doubles, texts, expected, dtype", [
    ([1.0, 2.0], [None, None], [1, 2], "int64"),
    ([1.0, 2.5], [None, None], [1.0, 2.5], "float64"),
    ([9007199254740992.0, 5.0], ["9007199254740993", None], [9007199254740993, 5], "int64"),
    ([9007199254740992.0, 0.5], ["9007199254740993", None], [9007199254740992.0, 0.5], "float64"),
    ([1e38, 5.0], ["99999999999999999999999999999999999999", None], [10 ** 38 - 1, 5], "object"),
])
def test_numbers_without_a_precision_stay_exact(doubles, texts, expected, dtype):
    out = oracle_arrow._exact_numbers(pd.Series(doubles), pd.Series(texts, dtype=object))
    assert out.tolist() == expected
    assert out.dtype == dtype
