from __future__ import annotations

import pytest

from etl_framework.reconciliation.column_names import column_key, find_column
from etl_framework.reconciliation.profile import ComparisonProfile, Matcher
from etl_framework.reconciliation.tabular_read import ReadOptions


def test_column_key_ignores_case_spacing_and_punctuation():
    assert column_key("Trade ID") == column_key("trade_id") == column_key(" Trade-Id ") == "tradeid"
    assert column_key("USI/UTI Value") == "usiutivalue"


def test_find_column_returns_the_original_label():
    assert find_column(["Book", "Trade Id"], "trade_id") == "Trade Id"
    assert find_column(["Book"], "missing") is None


def _params(**profile):
    return {"comparison_profile": profile}


def test_absent_profile_is_none():
    assert ComparisonProfile.from_params(None) is None
    assert ComparisonProfile.from_params({}) is None


def test_defaults_for_an_empty_profile():
    p = ComparisonProfile.from_params(_params())
    assert p.header_row == "auto"
    assert p.read_as_text is False
    assert p.default_matcher is None
    assert p.matchers == {} and p.info_columns == ()


def test_full_profile():
    p = ComparisonProfile.from_params(_params(
        header_row=1, read_as_text=True,
        default_matcher={"type": "same", "digits": 3},
        matchers={"Clearing Date": {"type": "substring", "start": 0, "end": 10}, "PV01": {"type": "equals"}},
        info_columns=["Trade ID", "USI/UTI Value"],
    ))
    assert p.header_row == 1 and p.read_as_text is True
    assert p.default_matcher == Matcher("same", digits=3)
    assert p.matchers["Clearing Date"] == Matcher("substring", start=0, end=10)
    assert p.matchers["PV01"] == Matcher("equals")
    assert p.info_columns == ("Trade ID", "USI/UTI Value")
    assert p.read_options() == ReadOptions(header_row=1, as_text=True)


def test_header_row_accepts_null_for_no_skipping():
    assert ComparisonProfile.from_params(_params(header_row=None)).header_row is None


@pytest.mark.parametrize("value", [-1, "later", True, 1.5])
def test_invalid_header_row(value):
    with pytest.raises(ValueError, match="header_row"):
        ComparisonProfile.from_params(_params(header_row=value))


def test_same_defaults_to_three_digits():
    p = ComparisonProfile.from_params(_params(default_matcher={"type": "same"}))
    assert p.default_matcher.digits == 3


@pytest.mark.parametrize("matcher, message", [
    ({"type": "regex"}, "matcher type"),
    ({"type": "equals", "digits": 3}, "unexpected"),
    ({"type": "same", "digits": 11}, "digits"),
    ({"type": "same", "digits": "3"}, "digits"),
    ({"type": "substring", "start": 5, "end": 5}, "end"),
    ({"type": "substring", "start": -1, "end": 5}, "start"),
    ({"type": "substring", "start": 0}, "end"),
    ("equals", "object"),
])
def test_invalid_matchers(matcher, message):
    with pytest.raises(ValueError, match=message):
        ComparisonProfile.from_params(_params(matchers={"A": matcher}))


def test_unknown_profile_key():
    with pytest.raises(ValueError, match="unknown.*colour"):
        ComparisonProfile.from_params(_params(colour="red"))


def test_profile_must_be_an_object():
    with pytest.raises(ValueError, match="object"):
        ComparisonProfile.from_params({"comparison_profile": "auto"})


def test_duplicate_matcher_columns_after_normalisation():
    with pytest.raises(ValueError, match="more than once"):
        ComparisonProfile.from_params(_params(matchers={"Trade ID": {"type": "equals"}, "trade_id": {"type": "equals"}}))


def test_info_column_cannot_have_a_matcher():
    with pytest.raises(ValueError, match="INFO column.*matcher"):
        ComparisonProfile.from_params(_params(matchers={"Trade ID": {"type": "equals"}}, info_columns=["trade id"]))


def test_info_columns_are_deduplicated_and_trimmed():
    p = ComparisonProfile.from_params(_params(info_columns=[" A ", "a", "B", ""]))
    assert p.info_columns == ("A", "B")


def test_matcher_labels_and_round_trip():
    assert Matcher("equals").label() == "equals"
    assert Matcher("same", digits=3).label() == "same(3)"
    assert Matcher("substring", start=0, end=10).label() == "substring(0,10)"
    for raw in ({"type": "equals"}, {"type": "same", "digits": 2}, {"type": "substring", "start": 1, "end": 4}):
        assert Matcher.from_dict(raw, "x").to_dict() == raw

@pytest.mark.parametrize("profile, message", [
    ({"matchers": ["Amount"]}, "matchers must be an object"),
    ({"info_columns": "Comment"}, "info_columns must be a list"),
])
def test_wrongly_shaped_profile_fields_are_value_errors(profile, message):
    with pytest.raises(ValueError, match=message):
        ComparisonProfile.from_params(_params(**profile))
