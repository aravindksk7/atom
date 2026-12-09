from __future__ import annotations

import pandas as pd
import pytest

from etl_framework.reconciliation.profile import ComparisonProfile
from etl_framework.reconciliation.profile_compare import compare_with_profile


def _profile(**kw):
    return ComparisonProfile.from_params({"comparison_profile": kw})


SRC = pd.DataFrame({"k": ["a", "b", "c"], "v": ["1.0004", "2", "3"], "note": ["x", "y", "z"], "i": ["1", "2", "3"]})
TGT = pd.DataFrame({"k": ["a", "b", "d"], "v": ["1.0001", "2.5", "4"], "note": ["x", "y", "z"], "i": ["9", "9", "9"]})


def test_counts_with_a_profile():
    profile = _profile(default_matcher={"type": "same", "digits": 3}, info_columns=["i"])
    out = compare_with_profile(SRC, TGT, key_columns=["k"], profile=profile)
    assert out.status == "FAILED"
    assert out.missing_in_target_count == 1      # c
    assert out.missing_in_source_count == 1      # d
    assert out.value_mismatch_count == 1         # b: 2 vs 2.5 (a matches: 1.000 == 1.000)
    assert out.matched_count == 2                # rows found on both sides (a, b); b has a difference
    assert out.outcome.info_differences["total"] == 2
    assert out.key_columns == ["k"]


def test_without_a_profile_it_compares_as_read():
    out = compare_with_profile(SRC, TGT, key_columns=["k"])
    assert out.outcome is None and out.value_mismatch_count >= 2


def test_exclude_columns_ignore_case_and_spacing():
    a = pd.DataFrame({"k": ["a"], "Load Time": ["1"]})
    b = pd.DataFrame({"k": ["a"], "load_time": ["2"]})
    assert compare_with_profile(a, b, key_columns=["k"], exclude_columns=["LOAD TIME"]).status == "PASSED"


def test_empty_expected_side_reports_every_candidate_row():
    a = pd.DataFrame({"k": pd.Series([], dtype=str), "v": pd.Series([], dtype=str)})
    b = pd.DataFrame({"k": ["x", "y"], "v": ["1", "2"]})
    out = compare_with_profile(a, b, key_columns=["k"])
    assert out.status == "FAILED" and out.missing_in_source_count == 2 and out.source_rows == 0 and out.target_rows == 2


def test_missing_key_column_raises_a_clear_error():
    with pytest.raises(ValueError, match="key_columns not present"):
        compare_with_profile(SRC, SRC, key_columns=["nope"])
