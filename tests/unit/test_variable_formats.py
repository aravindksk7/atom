from __future__ import annotations

from api.services.variable_resolution import _substitute_text, substitute_in_params


def test_plain_placeholder_is_unchanged():
    assert _substitute_text("x_{{d}}", {"d": "2026-11-30"}) == "x_2026-11-30"


def test_format_suffix_formats_iso_dates():
    assert _substitute_text("T_{{d:%Y%m%d}}.csv", {"d": "2026-11-30"}) == "T_20261130.csv"
    assert _substitute_text("{{ d : %d/%m/%Y }}", {"d": "2026-11-30"}) == "30/11/2026"


def test_format_on_a_non_date_value_is_left_verbatim():
    assert _substitute_text("{{n:%Y}}", {"n": "abc"}) == "{{n:%Y}}"


def test_unknown_variable_is_left_verbatim():
    assert _substitute_text("{{nope:%Y}}", {"d": "2026-11-30"}) == "{{nope:%Y}}"


def test_substitute_in_params_walks_nested_values():
    params = {"file_mapping": {"filters": {"date": "{{d:%Y%m%d}}"}}, "list": ["{{d}}"], "n": 3}
    out = substitute_in_params(params, {"d": "2026-11-30"})
    assert out == {"file_mapping": {"filters": {"date": "20261130"}}, "list": ["2026-11-30"], "n": 3}
    assert params["file_mapping"]["filters"]["date"] == "{{d:%Y%m%d}}"  # input not mutated


def test_substitute_in_params_without_variables_returns_input():
    params = {"a": "{{d}}"}
    assert substitute_in_params(params, {}) is params
