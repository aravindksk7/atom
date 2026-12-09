from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

import pytest

from api.services import legacy_result_parser as p

FIX = Path(
    os.environ.get("ATOM_LEGACY_SAMPLES_DIR")
    or Path(__file__).resolve().parents[1] / "parity" / "fixtures" / "legacy_samples"
)


def _read(name: str) -> str:
    path = FIX / name
    if not path.is_file():
        pytest.skip(f"real legacy sample {name} not present")
    return path.read_text(encoding="utf-8")


def _html(rows, ext="X_INTERNAL", status="PASSED"):
    body = "".join(f"<tr><td>{a}</td><td>{b}</td><td>{c}</td><td>{d}</td></tr>" for a, b, c, d in rows)
    return (
        f"<html><body><H1>Result for teststep S: {ext} with Result: {status}---0-Minutes</H1>"
        "<table><tr><th>Test Script External Reference:</th><td>TSC_X</td></tr>"
        "<tr><th>Test Cycle:</th><td>1</td></tr>"
        "<tr><th>Expected (Benchmark) File:</th><td>/a/EXPECTED/X_20260101.csv</td></tr>"
        "<tr><th>Candidate File:</th><td>/a/CANDIDATE/X_20260101.csv</td></tr></table>"
        f"<b>External Reference: {ext}</b>"
        "<table><tr><th>Type</th><th>Field Name</th><th>Matcher</th><th>Parameter</th></tr>"
        f"{body}</table></body></html>"
    )


# Synthetic configuration mirroring the shape of a real one (made-up field names).
_MIX_ROWS = [
    ("KEY", "Trade Status", "None", "None"),
    ("KEY", "Trade Source ID", "None", "None"),
    ("INFO", "Netting ID", "None", "None"),
    ("INFO", "Trade ID", "None", "None"),
    ("MATCHING", "Account", "Same (3)", "null"),
    ("MATCHING", "Price", "Same (5)", "null"),
    ("MATCHING", "Notional Amount", "Equals", "null"),
    ("MATCHING", "Clearing Date", "Substring", "0,10"),
]


def test_parse_synthetic_html_header_fields():
    r = p.parse_result_html(_html(_MIX_ROWS, ext="TRADE_INTERNAL", status="FAILED"))
    assert r.external_reference == "TRADE_INTERNAL"
    assert r.status == "FAILED"
    assert r.script_reference == "TSC_X"
    assert r.test_cycle == "1"
    assert r.expected_path == "/a/EXPECTED/X_20260101.csv"
    assert r.candidate_path == "/a/CANDIDATE/X_20260101.csv"


def test_parse_synthetic_html_matcher_mix():
    r = p.parse_result_html(_html(_MIX_ROWS))
    assert r.keys == ["Trade Status", "Trade Source ID"]
    assert r.info_columns == ["Netting ID", "Trade ID"]
    assert Counter(m.kind for m in r.matchers.values()) == {"same": 2, "equals": 1, "substring": 1}
    assert r.matchers["Clearing Date"] == p.LegacyMatcher("substring", start=0, end=10)
    assert r.matchers["Notional Amount"] == p.LegacyMatcher("equals")
    assert r.matchers["Account"] == p.LegacyMatcher("same", digits=3)
    assert r.matchers["Price"] == p.LegacyMatcher("same", digits=5)
    assert len(r.fields) == 8


def test_parse_passed_hedge_html():
    r = p.parse_result_html(_read("PASSED_HEDGETRADEFUT_E_20261130.html"))
    assert r.external_reference == "HEDGETRADEFUT_INTERNAL"
    assert r.status == "PASSED"
    assert r.script_reference == "TSC_Internal_Report_Comparison_HEDGETRADEFUT"
    assert r.test_cycle == "43"
    assert r.expected_path.endswith("/EXPECTED_CSV_RECON/REPORTS/INTERNAL/EOD/HEDGETRADEFUT_E_20261130.csv")
    assert r.candidate_path.endswith("/CANDIDATE_CSV_RECON/REPORTS/INTERNAL/EOD/HEDGETRADEFUT_E_20261130.csv")
    assert r.keys == ["Product Description", "Commodity", "Book"]
    assert r.info_columns == ["Trade Id"]
    assert r.matchers == {"PV01": p.LegacyMatcher("equals")}


def test_parse_failed_trade_html_matcher_mix():
    r = p.parse_result_html(_read("FAILED_TRADE_I2_20261130.html"))
    assert r.external_reference == "TRADE_INTERNAL"
    assert r.status == "FAILED"
    assert r.keys == ["Trade Status", "Trade Source ID"]
    assert len(r.info_columns) == 9 and "Netting ID" in r.info_columns
    kinds = Counter(m.kind for m in r.matchers.values())
    assert kinds == {"same": 28, "equals": 22, "substring": 1}
    assert r.matchers["Clearing Date"] == p.LegacyMatcher("substring", start=0, end=10)
    assert r.matchers["Notional Amount"] == p.LegacyMatcher("equals")
    assert r.matchers["Account"] == p.LegacyMatcher("same", digits=3)
    assert len(r.fields) == 62


def test_two_trade_files_share_one_configuration():
    a = p.parse_result_html(_read("FAILED_TRADE_I2_20261130.html"))
    b = p.parse_result_html(_read("FAILED_TRADE_IA_20261130.html"))
    assert (a.keys, a.info_columns, a.matchers) == (b.keys, b.info_columns, b.matchers)
    assert a.expected_path != b.expected_path


def test_profile_dicts():
    assert p.LegacyMatcher("equals").to_profile_dict() == {"type": "equals"}
    assert p.LegacyMatcher("same", digits=3).to_profile_dict() == {"type": "same", "digits": 3}
    assert p.LegacyMatcher("substring", start=0, end=10).to_profile_dict() == {"type": "substring", "start": 0, "end": 10}


def test_same_without_digits_uses_documented_default():
    r = p.parse_result_html(_html([("KEY", "id", "None", "None"), ("MATCHING", "a", "Same", "null")]))
    assert r.matchers["a"] == p.LegacyMatcher("same", digits=3)


def test_unsupported_matcher_is_reported_by_name():
    html = _html([("KEY", "id", "None", "None"), ("MATCHING", "a", "Regex", ".*")])
    with pytest.raises(p.LegacyResultError, match="unsupported matcher 'Regex'.*field 'a'"):
        p.parse_result_html(html)


def test_bad_substring_parameter():
    html = _html([("KEY", "id", "None", "None"), ("MATCHING", "a", "Substring", "abc")])
    with pytest.raises(p.LegacyResultError, match="substring"):
        p.parse_result_html(html)
    html = _html([("KEY", "id", "None", "None"), ("MATCHING", "a", "Substring", "5,5")])
    with pytest.raises(p.LegacyResultError, match="end must be greater than start"):
        p.parse_result_html(html)


def test_missing_configuration_table():
    full = _html([("KEY", "id", "None", "None")])
    without_table = full.split("<table><tr><th>Type")[0] + "</body></html>"
    with pytest.raises(p.LegacyResultError, match="configuration table"):
        p.parse_result_html(without_table)


def test_missing_input_files():
    with pytest.raises(p.LegacyResultError, match="expected and the candidate file"):
        p.parse_result_html("<html><body><H1>Result for teststep S: X with Result: PASSED</H1></body></html>")


def test_no_key_fields_is_an_error():
    with pytest.raises(p.LegacyResultError, match="no KEY"):
        p.parse_result_html(_html([("MATCHING", "a", "Equals", "null")]))


def test_split_legacy_path_handles_both_separators():
    assert p.split_legacy_path("/a/b/c_20260101.csv") == ("/a/b", "c_20260101.csv")
    assert p.split_legacy_path("C:\\a\\b\\c_20260101.csv") == ("C:/a/b", "c_20260101.csv")


def test_parse_synthetic_result_csv():
    text = "\ufeffBook,Amount,Matching Result\nA,1,match\nB,2,match\nC,3,Single Side Candidate\n"
    out = p.parse_result_csv(text)
    assert out.total == 3
    assert out.by_label == {"match": 2, "Single Side Candidate": 1}
    assert out.by_class == {"matched": 2, "missing_in_source": 1}


def test_parse_result_csv_passed_and_failed():
    passed = p.parse_result_csv(_read("PASSED_HEDGETRADEFUT_E_20261130.csv"))
    assert passed.total == 45 and passed.by_label == {"match": 45}
    assert passed.by_class == {"matched": 45}
    failed = p.parse_result_csv(_read("FAILED_TRADE_IA_20261130.csv"))
    assert failed.total == 4 and failed.by_class == {"missing_in_source": 4}


def test_classify_label():
    assert p.classify_label("match") == "matched"
    assert p.classify_label("Single Side Candidate") == "missing_in_source"
    assert p.classify_label("single side expected") == "missing_in_target"
    assert p.classify_label("anything else") == "value_diff"


def test_result_csv_requires_matching_result_column():
    with pytest.raises(p.LegacyResultError, match="Matching Result"):
        p.parse_result_csv("a,b\n1,2\n")
