from __future__ import annotations

import pytest

from api.schemas import JobDefinition, RunSettings
from api.services import file_source
from api.services.run_executor import RunExecutor
from etl_framework.runner.state import TestStatus


@pytest.fixture(autouse=True)
def _allow_tmp(tmp_path, monkeypatch):
    from api.services import upload_store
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


def _write(path, text="id,v\n1,a\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _job(tmp_path, *, source_recursive=False, filters=None):
    mapping = {
        "strategy": "explicit",
        "match_on": ["date"],
        "source": {"kind": "local", "root": str(tmp_path / "s"), "pattern": "T_{date:%Y%m%d}.csv",
                   "recursive": source_recursive},
        "target": {"kind": "local", "root": str(tmp_path / "t"), "pattern": "T_{date:%Y%m%d}.csv"},
        "unmatched_policy": "ignore",
    }
    if filters:
        mapping["filters"] = filters
    return JobDefinition(
        name="j", job_type="reconciliation", key_columns=["id"],
        params={"source_mode": "multi_file", "file_mapping": mapping},
    )


def test_non_recursive_ignores_subfolders(tmp_path):
    _write(tmp_path / "s" / "sub" / "T_20260101.csv")
    _write(tmp_path / "s" / "T_20260102.csv")
    _write(tmp_path / "t" / "T_20260102.csv")
    result = _executor()._build_case(_job(tmp_path))()
    assert result.mismatch_summary["pairs_total"] == 1


def test_recursive_finds_files_in_subfolders(tmp_path):
    _write(tmp_path / "s" / "sub" / "T_20260101.csv")
    _write(tmp_path / "s" / "T_20260102.csv")
    _write(tmp_path / "t" / "T_20260101.csv")
    _write(tmp_path / "t" / "T_20260102.csv")
    job = _job(tmp_path, source_recursive=True)
    # target is not recursive; its files are in the root
    result = _executor()._build_case(job)()
    assert result.mismatch_summary["pairs_total"] == 2 and result.status == TestStatus.PASSED


def test_filters_pin_one_date(tmp_path):
    for day in ("20260101", "20260102"):
        _write(tmp_path / "s" / f"T_{day}.csv")
        _write(tmp_path / "t" / f"T_{day}.csv")
    result = _executor()._build_case(_job(tmp_path, filters={"date": "20260102"}))()
    assert result.mismatch_summary["pairs_total"] == 1
    assert result.mismatch_summary["file_pairs"][0]["key"] == {"date": "20260102"}


def test_unresolved_variable_in_filter_fails_clearly(tmp_path):
    _write(tmp_path / "s" / "T_20260101.csv")
    _write(tmp_path / "t" / "T_20260101.csv")
    job = _job(tmp_path, filters={"date": "{{business_date:%Y%m%d}}"})
    with pytest.raises(ValueError, match="unresolved variable"):
        _executor()._build_case(job)()
