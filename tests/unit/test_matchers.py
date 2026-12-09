from __future__ import annotations

import pandas as pd
import pytest

from etl_framework.reconciliation.matchers import INFO_DIFF_LIMIT, apply_profile, transform
from etl_framework.reconciliation.profile import ComparisonProfile, Matcher


def _profile(**kw):
    return ComparisonProfile.from_params({"comparison_profile": kw})


def _col(values):
    return pd.Series(values, dtype=object)


@pytest.mark.parametrize("raw, expected", [
    ("24.1449", "24.145"), ("24.1444", "24.144"), ("4", "4.000"), ("4.000000", "4.000"),
    ("0.0005", "0.001"), ("0.0015", "0.002"), ("-0.0004", "0.000"), ("-1.2346", "-1.235"),
    ("1e2", "100.000"), (" 7.5 ", "7.500"),
    ("30E/360", "30E/360"), ("AUD/BBSW/3M/BBSW", "AUD/BBSW/3M/BBSW"), ("", ""), ("01/12/2026", "01/12/2026"),
    ("NaN", "NaN"), ("inf", "inf"),
])
def test_same_three_digits(raw, expected):
    assert transform(_col([raw]), Matcher("same", digits=3)).tolist() == [expected]


def test_same_with_zero_digits():
    assert transform(_col(["2.5", "3.4999"]), Matcher("same", digits=0)).tolist() == ["3", "3"]


def test_equals_keeps_text_and_blanks_missing_values():
    out = transform(_col(["4.000000", None, float("nan")]), Matcher("equals")).tolist()
    assert out == ["4.000000", "", ""]


def test_substring_takes_the_date_part():
    out = transform(_col(["30/11/2026 01:10:38 PM", "", "short"]), Matcher("substring", start=0, end=10)).tolist()
    assert out == ["30/11/2026", "", "short"]


def test_transform_empty_series():
    assert transform(_col([]), Matcher("same", digits=3)).tolist() == []


def _frames():
    src = pd.DataFrame({
        "Book": ["A", "B"], "PV01": ["10.1234", "5.0"], "Clearing Date": ["30/11/2026 01:00:00 PM", ""],
        "Trade ID": ["1", "2"], "Note": ["x", "y"],
    })
    tgt = pd.DataFrame({
        "book": ["A", "B"], "PV01": ["10.1230", "5.0000"], "Clearing Date": ["30/11/2026 09:00:00 AM", ""],
        "Trade ID": ["9", "2"], "Note": ["x", "z"],
    })
    return src, tgt


def test_apply_profile_matchers_default_and_info():
    src, tgt = _frames()
    profile = _profile(
        default_matcher={"type": "same", "digits": 3},
        matchers={"clearing date": {"type": "substring", "start": 0, "end": 10}},
        info_columns=["trade_id"],
    )
    out_s, out_t, outcome = apply_profile(src, tgt, profile, ["Book"])
    assert "Trade ID" not in out_s.columns and "Trade ID" not in out_t.columns
    assert out_s["PV01"].tolist() == out_t["PV01"].tolist() == ["10.123", "5.000"]
    assert out_s["Clearing Date"].tolist() == out_t["Clearing Date"].tolist() == ["30/11/2026", ""]
    assert out_s["Note"].tolist() == ["x", "y"] and out_t["Note"].tolist() == ["x", "z"]   # text left as is
    assert out_s["Book"].tolist() == ["A", "B"] and out_t["book"].tolist() == ["A", "B"]   # keys untouched
    assert outcome.applied == {"PV01": "same(3)", "Clearing Date": "substring(0,10)", "Note": "same(3)"}
    assert outcome.info_differences["total"] == 1
    assert outcome.info_differences["by_column"] == {"Trade ID": 1}
    assert outcome.info_differences["samples"] == [
        {"key": {"Book": "A"}, "column": "Trade ID", "source": "1", "target": "9"},
    ]
    assert outcome.info_differences["truncated"] is False
    assert outcome.warnings == []


def test_inputs_are_not_modified():
    src, tgt = _frames()
    before = src.copy()
    apply_profile(src, tgt, _profile(default_matcher={"type": "equals"}, info_columns=["Trade ID"]), ["Book"])
    assert src.equals(before)


def test_without_default_matcher_unlisted_columns_are_untouched():
    src, tgt = _frames()
    out_s, _, outcome = apply_profile(src, tgt, _profile(matchers={"PV01": {"type": "same"}}), ["Book"])
    assert outcome.applied == {"PV01": "same(3)"}
    assert out_s["Clearing Date"].tolist() == src["Clearing Date"].tolist()


def test_missing_matcher_column_and_info_column_produce_warnings():
    src, tgt = _frames()
    profile = _profile(matchers={"Nope": {"type": "equals"}}, info_columns=["Ghost"])
    _, _, outcome = apply_profile(src, tgt, profile, ["Book"])
    assert any("Nope" in w and "ignored" in w for w in outcome.warnings)
    assert any("Ghost" in w for w in outcome.warnings)


def test_matcher_on_key_column_is_ignored_with_a_warning():
    src, tgt = _frames()
    out_s, _, outcome = apply_profile(src, tgt, _profile(matchers={"Book": {"type": "substring", "start": 0, "end": 1}}), ["Book"])
    assert out_s["Book"].tolist() == ["A", "B"]
    assert any("key column" in w for w in outcome.warnings)


def test_info_column_that_is_a_key_is_an_error():
    src, tgt = _frames()
    with pytest.raises(ValueError, match="INFO column.*key"):
        apply_profile(src, tgt, _profile(info_columns=["Book"]), ["Book"])


def test_duplicate_keys_skip_info_differences_with_a_warning():
    src = pd.DataFrame({"k": ["a", "a"], "i": ["1", "2"]})
    tgt = pd.DataFrame({"k": ["a", "a"], "i": ["1", "3"]})
    _, _, outcome = apply_profile(src, tgt, _profile(info_columns=["i"]), ["k"])
    assert outcome.info_differences["total"] == 0
    assert any("not unique" in w for w in outcome.warnings)


def test_info_samples_are_capped():
    n = INFO_DIFF_LIMIT + 5
    src = pd.DataFrame({"k": [str(i) for i in range(n)], "i": ["a"] * n})
    tgt = pd.DataFrame({"k": [str(i) for i in range(n)], "i": ["b"] * n})
    _, _, outcome = apply_profile(src, tgt, _profile(info_columns=["i"]), ["k"])
    assert outcome.info_differences["total"] == n
    assert len(outcome.info_differences["samples"]) == INFO_DIFF_LIMIT
    assert outcome.info_differences["truncated"] is True


def test_unnamed_columns_warn_about_the_header_row():
    src = pd.DataFrame({"Unnamed: 0": ["Book"], " > Data": ["x"]})
    _, _, outcome = apply_profile(src, src, _profile(), ["Book"])
    assert any("header" in w for w in outcome.warnings)


def test_empty_frames_with_columns_are_fine():
    src = pd.DataFrame({"k": pd.Series([], dtype=str), "v": pd.Series([], dtype=str)})
    tgt = pd.DataFrame({"k": ["a"], "v": ["1.0"]})
    out_s, out_t, outcome = apply_profile(src, tgt, _profile(default_matcher={"type": "same"}, info_columns=["v2"]), ["k"])
    assert len(out_s) == 0 and out_t["v"].tolist() == ["1.000"]


def test_summary_shape():
    src, tgt = _frames()
    profile = _profile(read_as_text=True, default_matcher={"type": "equals"}, info_columns=["Trade ID"])
    _, _, outcome = apply_profile(src, tgt, profile, ["Book"])
    summary = outcome.to_summary(profile)
    assert set(summary) == {"read_as_text", "applied", "warnings", "info_differences"}
    assert summary["read_as_text"] is True


def test_columns_sharing_a_normalised_name_are_all_transformed_with_a_warning():
    src = pd.DataFrame({"k": ["a"], "Amount": ["5.001"], "AMOUNT": ["5.001"]})
    tgt = pd.DataFrame({"k": ["a"], "Amount": ["5.00"], "AMOUNT": ["5.00"]})
    out_s, out_t, outcome = apply_profile(src, tgt, _profile(default_matcher={"type": "same", "digits": 2}), ["k"])
    assert out_s["AMOUNT"].tolist() == out_t["AMOUNT"].tolist() == ["5.00"]
    assert out_s["Amount"].tolist() == out_t["Amount"].tolist() == ["5.00"]
    assert any("AMOUNT" in w and "same name" in w for w in outcome.warnings)


def test_info_differences_without_key_columns_warn():
    src = pd.DataFrame({"v": ["1"], "i": ["x"]})
    _, _, outcome = apply_profile(src, src, _profile(info_columns=["i"]), [])
    assert any("INFO differences skipped" in w and "key" in w for w in outcome.warnings)


def test_info_differences_with_no_rows_joined_warn():
    src = pd.DataFrame({"k": [1], "i": ["x"]})
    tgt = pd.DataFrame({"k": [1.5], "i": ["y"]})
    _, _, outcome = apply_profile(src, tgt, _profile(info_columns=["i"]), ["k"])
    assert outcome.info_differences["total"] == 0
    assert any("no rows matched on the key" in w for w in outcome.warnings)


def test_text_matchers_see_the_same_number_in_int_and_float_columns():
    """Without read_as_text, a blank cell makes pandas read a column as float:
    5 in an int column and 5.0 in a float column must compare equal, as they do
    without a profile."""
    ints = pd.Series([5, 20261130])
    floats = pd.Series([5.0, 20261130.0, None])
    assert transform(ints, Matcher("equals")).tolist() == ["5", "20261130"]
    assert transform(floats, Matcher("equals")).tolist() == ["5", "20261130", ""]
    assert transform(floats, Matcher("substring", start=0, end=8)).tolist()[1] == "20261130"
    assert transform(pd.Series([2.5]), Matcher("equals")).tolist() == ["2.5"]
