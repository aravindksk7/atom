"""Rows with a blank key pair with each other, whichever way a job compares."""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from etl_framework.reconciliation import compare_utils
from etl_framework.reconciliation.backends import PandasBackend, PolarsBackend
from etl_framework.reconciliation.engine import ReconciliationEngine
from etl_framework.reconciliation.large_table import LargeTableReconciler
from etl_framework.reconciliation.pass_rules import ActiveRule, ActiveRules, PassRuleDefinition


class _Frame:
    def __init__(self, frame):
        self._env = SimpleNamespace(name="x")
        self._frame = frame

    def execute_query(self, query, params=None):
        return self._frame


def _engine(source, target, keys, strategy="streaming", **options):
    return ReconciliationEngine(_Frame(source), _Frame(target), key_columns=keys, strategy=strategy, **options)


def _counts(result):
    return (result.matched_count, result.missing_in_target_count, result.missing_in_source_count,
            result.value_mismatch_count)


KEYS = [
    {"id": ["a", "b", None]},
    {"id": [1, 2, None]},
    {"id": ["a", "a", None], "part": [1, None, None]},
    {"id": [pd.Timestamp("2024-01-01"), pd.Timestamp("2024-01-02"), None]},
]


@pytest.mark.parametrize("keys", KEYS)
@pytest.mark.parametrize("strategy, backend", [
    ("in_memory", PandasBackend), ("in_memory", PolarsBackend), ("streaming", None),
])
def test_every_way_gives_the_same_result(keys, strategy, backend):
    names = list(keys)
    source = pd.DataFrame({**keys, "value": [1, 2, 3], "area": ["x", "y", "z"]})
    options = {"backend": backend(names)} if backend else {}
    engine = _engine(source, source.assign(value=[1, 2, 9]), names, strategy, segment_columns=["area"], **options)
    result = engine.reconcile("q", "q")
    assert _counts(result) == (3, 0, 0, 1)
    (difference,) = result.mismatches
    assert pd.isna(difference.key_values["id"])
    assert (int(difference.source_value), int(difference.target_value)) == (3, 9)
    assert difference.segment_values == {"area": "z"}


def test_a_blank_key_on_one_side_only_is_missing():
    source = pd.DataFrame({"id": ["a", None], "value": [1, 2]})
    assert _counts(_engine(source, source.iloc[:1], ["id"]).reconcile("q", "q")) == (1, 1, 0, 0)


def test_the_export_agrees_with_the_run():
    source = pd.DataFrame({"id": ["a", None], "value": [1, 2]})
    engine = _engine(source, source.assign(value=[1, 9]), ["id"])
    rows = list(LargeTableReconciler(engine).stream_mismatches("q", "q", None))
    assert [(r.mismatch_type, int(r.source_value), int(r.target_value)) for r in rows] == [("value_diff", 2, 9)]


@pytest.mark.parametrize("options", [{"strategy": "streaming"}, {"strategy": "in_memory", "backend": PolarsBackend(["id"])}],
                         ids=["on disk", "polars"])
def test_too_many_blank_keys_to_pair_stay_unpaired(options, monkeypatch, caplog):
    """Every blank on one side pairs with every blank on the other."""
    monkeypatch.setattr(compare_utils, "MAX_BLANK_KEY_PAIRS", 8)
    source = pd.DataFrame({"id": ["a", None, None, None], "value": [1, 2, 2, 2]})
    assert _counts(_engine(source, source, ["id"], **options).reconcile("q", "q")) == (1, 3, 3, 0)
    assert "blank key" in caplog.text


def test_polars_counts_only_pairs_whose_other_keys_agree(monkeypatch):
    monkeypatch.setattr(compare_utils, "MAX_BLANK_KEY_PAIRS", 3)
    source = pd.DataFrame({"id": ["a", "b", "c"], "part": [None, None, None], "value": [1, 2, 3]}).astype({"part": "str"})
    result = _engine(source, source, ["id", "part"], "in_memory", backend=PolarsBackend(["id", "part"])).reconcile("q", "q")
    assert _counts(result) == (3, 0, 0, 0)


KEY_RULE = ActiveRules((ActiveRule("Ids", PassRuleDefinition.model_validate(
    {"scope": "key", "columns": ["id"], "check": {"type": "same_text", "trim": True}})),))


@pytest.mark.parametrize("strategy", ["in_memory", "streaming"])
def test_a_key_rule_cleans_keys_before_blanks_are_paired(strategy):
    """Text on one side and numbers on the other are only comparable once cleaned."""
    source = pd.DataFrame({"region": ["x", None, None], "id": ["1", "A2", " 3 "], "value": [1, 2, 3]})
    target = pd.DataFrame({"region": ["x", None, None], "id": [1, 2, 3], "value": [1, 2, 3]})
    result = _engine(source, target, ["region", "id"], strategy, pass_rules=KEY_RULE).reconcile("q", "q")
    assert _counts(result) == (2, 1, 1, 0)


def test_blank_keys_are_counted_after_cleaning(monkeypatch, caplog):
    monkeypatch.setattr(compare_utils, "MAX_BLANK_KEY_PAIRS", 8)
    source = pd.DataFrame({"region": [None] * 3, "id": ["1", " 1", "1 "], "value": [1, 1, 1]})
    result = _engine(source, source, ["region", "id"], pass_rules=KEY_RULE).reconcile("q", "q")
    assert _counts(result) == (0, 3, 3, 0)
    assert "blank key" in caplog.text
