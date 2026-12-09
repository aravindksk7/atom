from __future__ import annotations

import pytest

from api.schemas import JobDefinition, RunSettings
from api.services import file_source, upload_store
from api.services.run_executor import RunExecutor
from etl_framework.runner.state import TestStatus

SOURCE = (
    ",,,, > Data\r\n"
    "Book,Commodity,Trade Id,PV01,Clearing Date\r\n"
    "A,X,1,10.1234,01/12/2026 01:00:00 PM\r\n"
    "B,Y,2,5.0,\r\n"
)
TARGET_SAME = (
    ",,,, > Data\r\n"
    "Book,Commodity,Trade Id,PV01,Clearing Date\r\n"
    "A,X,9,10.1230,01/12/2026 09:00:00 AM\r\n"
    "B,Y,8,5.0000,\r\n"
)
TARGET_DIFFERENT = TARGET_SAME.replace("10.1230", "10.2000")

PROFILE = {
    "header_row": "auto",
    "read_as_text": True,
    "default_matcher": {"type": "same", "digits": 3},
    "matchers": {"Clearing Date": {"type": "substring", "start": 0, "end": 10}},
    "info_columns": ["Trade Id"],
}


@pytest.fixture(autouse=True)
def _allow_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))
    monkeypatch.setattr(upload_store, "UPLOAD_ROOT", (tmp_path / "uploads").resolve())


def _executor():
    ex = RunExecutor(
        db=None, run_id="t", source_env="s", target_env="t", job_sequence=[],
        run_settings=RunSettings(chunk_size=100, use_hash_precheck=True), config_snapshot={},
    )
    ex._resolve_segment_columns = lambda _job: []
    return ex


def _job(tmp_path, source_text, target_text, profile):
    (tmp_path / "s").mkdir(exist_ok=True)
    (tmp_path / "t").mkdir(exist_ok=True)
    (tmp_path / "s" / "R_20260101.csv").write_bytes(source_text.encode())
    (tmp_path / "t" / "R_20260101.csv").write_bytes(target_text.encode())
    params = {
        "source_mode": "multi_file",
        "file_mapping": {
            "strategy": "explicit", "match_on": ["date"],
            "source": {"kind": "local", "root": str(tmp_path / "s"), "pattern": "R_{date:%Y%m%d}.csv"},
            "target": {"kind": "local", "root": str(tmp_path / "t"), "pattern": "R_{date:%Y%m%d}.csv"},
        },
    }
    if profile is not None:
        params["comparison_profile"] = profile
    return JobDefinition(name="j", job_type="reconciliation", key_columns=["Book", "Commodity"], params=params)


def test_profile_makes_a_banner_file_pass_and_reports_info_differences(tmp_path):
    result = _executor()._build_case(_job(tmp_path, SOURCE, TARGET_SAME, PROFILE))()
    assert result.status == TestStatus.PASSED
    assert result.mismatch_summary["pairs_passed"] == 1
    pair = result.mismatch_summary["file_pairs"][0]
    assert pair["profile"]["applied"] == {"PV01": "same(3)", "Clearing Date": "substring(0,10)"}
    assert pair["profile"]["info_differences"]["total"] == 2
    assert pair["profile"]["info_differences"]["by_column"] == {"Trade Id": 2}
    assert result.mismatch_summary["info_difference_total"] == 2


def test_a_real_difference_still_fails(tmp_path):
    result = _executor()._build_case(_job(tmp_path, SOURCE, TARGET_DIFFERENT, PROFILE))()
    assert result.status == TestStatus.FAILED
    assert result.value_mismatch_count == 1
    assert result.mismatches[0].column_name == "PV01"


def test_without_a_profile_the_banner_file_is_not_comparable(tmp_path):
    result = _executor()._build_case(_job(tmp_path, SOURCE, TARGET_SAME, None))()
    assert result.status != TestStatus.PASSED
    assert "profile" not in (result.mismatch_summary["file_pairs"][0] or {}) or result.mismatch_summary["file_pairs"][0]["profile"] is None


def test_profile_without_matchers_changes_nothing_but_the_reader(tmp_path):
    profile = {"header_row": "auto", "read_as_text": True}
    result = _executor()._build_case(_job(tmp_path, SOURCE, TARGET_SAME, profile))()
    assert result.status == TestStatus.FAILED     # Trade Id, PV01 and Clearing Date differ as text
