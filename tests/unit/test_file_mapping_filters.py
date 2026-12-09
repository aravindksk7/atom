from __future__ import annotations

import pytest

from etl_framework.reconciliation.file_mapping import (
    DiscoveredFile, FileMappingSpec, apply_filters,
)


def _params(**extra):
    mapping = {
        "strategy": "explicit",
        "match_on": ["date"],
        "source": {"kind": "local", "root": "/s", "pattern": "T_{date:%Y%m%d}.csv"},
        "target": {"kind": "local", "root": "/t", "pattern": "T_{date:%Y%m%d}.csv"},
    }
    mapping.update(extra)
    return {"file_mapping": mapping}


def _file(name, **tokens):
    return DiscoveredFile(path="/x/" + name, file_name=name, tokens=tokens)


def test_defaults_are_unchanged():
    spec = FileMappingSpec.from_params(_params())
    assert spec.filters == {} and spec.source.recursive is False and spec.target.recursive is False


def test_recursive_and_filters_are_parsed():
    params = _params(filters={"date": "{{business_date:%Y%m%d}}"})
    params["file_mapping"]["source"]["recursive"] = True
    spec = FileMappingSpec.from_params(params)
    assert spec.source.recursive is True and spec.target.recursive is False
    assert spec.filters == {"date": "{{business_date:%Y%m%d}}"}


def test_recursive_must_be_boolean():
    params = _params()
    params["file_mapping"]["target"]["recursive"] = "yes"
    with pytest.raises(ValueError, match="file_mapping.target.recursive"):
        FileMappingSpec.from_params(params)


def test_filter_token_must_exist_in_both_patterns():
    with pytest.raises(ValueError, match="filters names token.*region"):
        FileMappingSpec.from_params(_params(filters={"region": "east"}))


def test_filters_must_be_text_values():
    with pytest.raises(ValueError, match="file_mapping.filters"):
        FileMappingSpec.from_params(_params(filters={"date": 20260101}))


def test_apply_filters_keeps_matching_files():
    files = [_file("a", date="20260101"), _file("b", date="20260102")]
    assert [f.file_name for f in apply_filters(files, {"date": "20260102"})] == ["b"]


def test_apply_filters_without_filters_returns_input_unchanged():
    files = [_file("a", date="1")]
    assert apply_filters(files, {}) is files


def test_apply_filters_rejects_unresolved_variable():
    with pytest.raises(ValueError, match="unresolved variable"):
        apply_filters([_file("a", date="1")], {"date": "{{business_date:%Y%m%d}}"})
