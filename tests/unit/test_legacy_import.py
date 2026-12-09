from __future__ import annotations

from pathlib import Path

import pytest

from api.services import legacy_import as li
from api.services.legacy_result_parser import parse_result_html

# Made-up files with the layout of real legacy results (see synthetic_legacy/make_fixtures.py);
# the real samples are not required for these importer tests.
FIX = Path(__file__).resolve().parents[1] / "parity" / "fixtures" / "synthetic_legacy"


def _html(name):
    return (FIX / name).read_text(encoding="utf-8")


def _opts(**kw):
    base = dict(
        expected_root="/atom/expected", candidate_root="/atom/candidate",
        expected_prefix="/legacy/ReconFiles/EXPECTED_CSV_RECON/REPORTS",
        candidate_prefix="/legacy/ReconFiles/CANDIDATE_CSV_RECON/REPORTS",
    )
    base.update(kw)
    return li.ImportOptions(**base)


def _probe(total=1, pinned=1, error=None):
    def probe(root, pattern, pinned_date):
        return {"total": total, "pinned": pinned if pinned_date else None, "error": error}
    return probe


# --- helpers -----------------------------------------------------------------------------

def test_split_names_cleans_noise():
    assert li.split_names("A, B ,\tC\n,Reporting Timestamp. ,") == ["A", "B", "C", "Reporting Timestamp"]
    assert li.split_names("Trade ID,  trade id") == ["Trade ID", "trade id"]
    assert li.split_names("") == []


@pytest.mark.parametrize("name, expected", [
    ("TRADE_I2_20261130.csv", ("TRADE_I2", "TRADE_I2_{date:%Y%m%d}.csv", True)),
    ("HEDGETRADEFUT_E_20261130.csv", ("HEDGETRADEFUT_E", "HEDGETRADEFUT_E_{date:%Y%m%d}.csv", True)),
    ("static.csv", ("static", "static.csv", False)),
])
def test_derive_pattern(name, expected):
    assert li.derive_pattern(name) == expected


@pytest.mark.parametrize("bad", ["a{b}_20260101.csv", "a*_20260101.csv", "a?.csv"])
def test_derive_pattern_rejects_pattern_characters(bad):
    with pytest.raises(ValueError, match="pattern characters"):
        li.derive_pattern(bad)


def test_map_directory():
    assert li.map_directory("/old/E/REPORTS/INTERNAL/EOD", "/old/E/REPORTS", "/new/expected") == "/new/expected/INTERNAL/EOD"
    assert li.map_directory("/old/E/REPORTS", "/old/E/REPORTS", "/new/expected/") == "/new/expected"
    assert li.map_directory("/anything", None, "/new/expected") == "/new/expected"
    assert li.map_directory("C:\\old\\E\\x", "C:/old/E", "D:/n") == "D:/n/x"
    with pytest.raises(ValueError, match="not under the prefix"):
        li.map_directory("/other/x", "/old/E", "/new")


def test_suggest_prefix_is_the_common_folder():
    assert li.suggest_prefix(["/a/b/INTERNAL/EOD", "/a/b/INTERNAL/ADHOC"]) == "/a/b/INTERNAL"
    assert li.suggest_prefix(["/a/b/EOD"]) == "/a/b/EOD"
    assert li.suggest_prefix([]) == ""


# --- build_job ----------------------------------------------------------------------------

def test_build_job_from_the_passing_sample():
    result = parse_result_html(_html("PASSED_HEDGETRADEFUT_E_20261130.html"))
    job = li.build_job(result, _opts(date_variable="business_date"))
    assert job.name == "HEDGETRADEFUT_E"
    assert job.job_type == "reconciliation"
    assert job.key_columns == ["Product Description", "Commodity", "Book"]
    mapping = job.params["file_mapping"]
    assert mapping["source"] == {"kind": "local", "root": "/atom/expected/INTERNAL/EOD",
                                 "pattern": "HEDGETRADEFUT_E_{date:%Y%m%d}.csv"}
    assert mapping["target"]["root"] == "/atom/candidate/INTERNAL/EOD"
    assert mapping["match_on"] == ["date"]
    assert mapping["filters"] == {"date": "{{business_date:%Y%m%d}}"}
    profile = job.params["comparison_profile"]
    assert profile == {
        "header_row": "auto", "read_as_text": True,
        "default_matcher": {"type": "same", "digits": 3},
        "matchers": {"PV01": {"type": "equals"}},
        "info_columns": ["Trade Id"],
    }
    assert job.params["legacy_import"]["external_reference"] == "HEDGETRADEFUT_INTERNAL"


def test_build_job_without_a_date_variable_has_no_filters():
    result = parse_result_html(_html("FAILED_TRADE_I2_20261130.html"))
    job = li.build_job(result, _opts())
    assert "filters" not in job.params["file_mapping"]
    assert job.params["comparison_profile"]["matchers"]["Clearing Date"] == {"type": "substring", "start": 0, "end": 10}
    assert len(job.params["comparison_profile"]["info_columns"]) == 9


def test_build_job_options_are_honoured():
    result = parse_result_html(_html("FAILED_TRADE_I2_20261130.html"))
    job = li.build_job(result, _opts(default_matcher=None, read_as_text=False))
    profile = job.params["comparison_profile"]
    assert "default_matcher" not in profile and profile["read_as_text"] is False


def test_build_job_rejects_differing_expected_and_candidate_names():
    result = parse_result_html(_html("FAILED_TRADE_I2_20261130.html"))
    other = result.__class__(**{**result.__dict__, "candidate_path": "/legacy/x/OTHER_20261130.csv"})
    with pytest.raises(ValueError, match="differ"):
        li.build_job(other, _opts())


def test_build_job_requires_the_prefix_to_match():
    result = parse_result_html(_html("FAILED_TRADE_I2_20261130.html"))
    with pytest.raises(ValueError, match="not under the prefix"):
        li.build_job(result, _opts(expected_prefix="/somewhere/else"))


# --- inventory ------------------------------------------------------------------------------

INVENTORY = (
    "Report Name,Report Type,Primary Keys,Columns ignored,Timestamp ignored\n"
    'TRADE,Internal,"Trade Source ID, Trade Status","USI/UTI Prefix, USI/UTI Value, Trade ID, Prior USI Prefix, '
    'Prior USI Value, Prior UTI Prefix, Prior UTI Value, Termination Date, Rejection/Termination Time",Clearing Date\n'
    "HEDGETRADEFUT_E,Internal,\"Book, Commodity, Product Description\",Trade Id,\n"
    "XMARGIN,External,\"Member ID, Account\",,\n"
)


def test_read_inventory_maps_headers():
    rows = li.read_inventory("inv.csv", INVENTORY.encode())
    assert rows[0]["report_name"] == "TRADE" and rows[0]["ignore_timestamp_columns"] == "Clearing Date"
    assert len(rows) == 3


def test_cross_check_reports_drift_in_both_directions():
    inv = li.read_inventory("inv.csv", INVENTORY.encode())
    result = parse_result_html(_html("FAILED_TRADE_I2_20261130.html"))
    messages = li.cross_check(result, "TRADE_I2", inv)
    assert any("Termination Date" in m and "not marked INFO" in m for m in messages)
    assert any("Netting ID" in m and "inventory does not list" in m for m in messages)
    assert not any("keys" in m for m in messages)          # keys agree


def test_cross_check_matches_by_file_stem_too():
    inv = li.read_inventory("inv.csv", INVENTORY.encode())
    result = parse_result_html(_html("PASSED_HEDGETRADEFUT_E_20261130.html"))
    assert li.cross_check(result, "HEDGETRADEFUT_E", inv) == []


def test_inventory_without_report_type_still_matches():
    """Report Type is optional in the sheet; rows without it match on the name
    (file stem, the report reference, or its prefix before '_<type>')."""
    inv = li.read_inventory("inv.csv", (
        "Report Name,Primary Keys\n"
        'TRADE,"Trade Source ID, Trade Status"\n'
        'HEDGETRADEFUT_E,"Book, Commodity, Product Description"\n').encode())
    hedge = parse_result_html(_html("PASSED_HEDGETRADEFUT_E_20261130.html"))
    trade = parse_result_html(_html("FAILED_TRADE_I2_20261130.html"))
    assert li.cross_check(hedge, "HEDGETRADEFUT_E", inv) != ["no inventory row matches this report"]
    assert li.cross_check(trade, "TRADE_I2", inv) != ["no inventory row matches this report"]
    assert not any("keys" in m for m in li.cross_check(trade, "TRADE_I2", inv))


def test_cross_check_without_a_matching_row():
    result = parse_result_html(_html("PASSED_HEDGETRADEFUT_E_20261130.html"))
    assert li.cross_check(result, "HEDGETRADEFUT_E", [{"report_name": "OTHER", "report_type": "Internal", "key_columns": "a"}]) == \
        ["no inventory row matches this report"]


# --- preview_import -------------------------------------------------------------------------

def _files(*names):
    return [(n, _html(n)) for n in names]


ALL = ("PASSED_HEDGETRADEFUT_E_20261130.html", "FAILED_TRADE_I2_20261130.html", "FAILED_TRADE_IA_20261130.html")


def test_preview_builds_three_valid_jobs():
    out = li.preview_import(_files(*ALL), _opts(date_variable="business_date"), set(),
                            probe=_probe(), pinned_date="20261130")
    assert (out["valid_count"], out["invalid_count"], out["skipped_count"]) == (3, 0, 0)
    assert [r["job_name"] for r in out["rows"]] == ["HEDGETRADEFUT_E", "TRADE_I2", "TRADE_IA"]
    row = out["rows"][1]
    assert row["status"] == "valid" and row["external_reference"] == "TRADE_INTERNAL"
    assert row["files"]["source"] == {"root": "/atom/expected/INTERNAL/INTRATWO",
                                      "pattern": "TRADE_I2_{date:%Y%m%d}.csv", "total": 1, "pinned": 1}
    assert row["summary"] == {"keys": ["Trade Status", "Trade Source ID"], "info_columns": 9, "matchers": 51}
    assert row["job"]["name"] == "TRADE_I2"
    assert out["pinned_date"] == "20261130"


def test_preview_flags_existing_jobs_as_updates():
    out = li.preview_import(_files(ALL[1]), _opts(), {"TRADE_I2"}, probe=_probe(), pinned_date=None)
    assert out["rows"][0]["will_update"] is True


def test_preview_marks_missing_files_and_probe_errors_as_invalid():
    out = li.preview_import(_files(ALL[1]), _opts(), set(), probe=_probe(total=0), pinned_date=None)
    assert out["rows"][0]["status"] == "invalid"
    assert any("no file matches" in e for e in out["rows"][0]["errors"])
    out = li.preview_import(_files(ALL[1]), _opts(), set(), probe=_probe(error="folder not allowed"), pinned_date=None)
    assert "folder not allowed" in out["rows"][0]["errors"][0]


def test_preview_warns_when_the_pinned_date_has_no_file():
    out = li.preview_import(_files(ALL[1]), _opts(date_variable="d"), set(), probe=_probe(pinned=0), pinned_date="20261201")
    row = out["rows"][0]
    assert row["status"] == "valid"
    assert any("20261201" in w for w in row["warnings"])


def test_preview_reports_unparsable_files():
    out = li.preview_import([("bad.html", "<html><body>nothing</body></html>")], _opts(), set(), probe=_probe(), pinned_date=None)
    assert out["rows"][0]["status"] == "invalid"
    assert out["rows"][0]["job"] is None and out["invalid_count"] == 1


def test_identical_duplicates_are_skipped_and_conflicting_ones_are_errors():
    twice = _files(ALL[1], ALL[1])
    out = li.preview_import(twice, _opts(), set(), probe=_probe(), pinned_date=None)
    assert [r["status"] for r in out["rows"]] == ["valid", "skipped"]
    assert out["skipped_count"] == 1
    # same stem, different configuration
    head, _, tail = _html(ALL[1]).rpartition("<td>Trade Source ID</td>")   # last occurrence = configuration table
    other = head + "<td>Something Else</td>" + tail
    out = li.preview_import([(ALL[1], _html(ALL[1])), ("again.html", other)], _opts(), set(), probe=_probe(), pinned_date=None)
    assert [r["status"] for r in out["rows"]] == ["invalid", "invalid"]
    assert "different configurations" in out["rows"][0]["errors"][0]


def test_preview_suggests_prefixes_and_summarises_the_inventory():
    inv = li.read_inventory("inv.csv", INVENTORY.encode())
    options = _opts(expected_prefix=None, candidate_prefix=None)
    out = li.preview_import(_files(ALL[1]), options, set(), probe=_probe(), pinned_date=None, inventory=inv)
    assert out["suggested"]["expected_prefix"].endswith("/EXPECTED_CSV_RECON/REPORTS/INTERNAL/INTRATWO")
    assert out["inventory"]["rows"] == 3
    assert "XMARGIN (External)" in out["inventory"]["uncovered"]
    assert "HEDGETRADEFUT_E (Internal)" in out["inventory"]["uncovered"]   # no file for it in this preview


# --- commit validation ------------------------------------------------------------------------

def test_validate_commit_jobs():
    result = parse_result_html(_html(ALL[1]))
    good = li.build_job(result, _opts())
    assert li.validate_commit_jobs([good]) == []
    bad = good.model_copy(update={"params": {**good.params, "legacy_import": None}})
    assert any("not created by the legacy import" in m for m in li.validate_commit_jobs([bad]))
    remote = good.model_copy(update={"params": {**good.params, "file_mapping": {
        **good.params["file_mapping"], "source": {"kind": "s3", "root": "s3://b", "pattern": "x.csv"}}}})
    assert any("local" in m for m in li.validate_commit_jobs([remote]))
    assert any("Duplicate job names" in m for m in li.validate_commit_jobs([good, good]))


def test_same_configuration_with_different_provenance_is_skipped_not_an_error():
    first = _html(ALL[1])
    other_run = first.replace("with Result: FAILED", "with Result: PASSED").replace("<td>43</td>", "<td>44</td>")
    assert other_run != first
    out = li.preview_import([(ALL[1], first), ("again.html", other_run)], _opts(), set(), probe=_probe(), pinned_date=None)
    assert [r["status"] for r in out["rows"]] == ["valid", "skipped"]
