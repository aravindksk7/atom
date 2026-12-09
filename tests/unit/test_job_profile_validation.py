from __future__ import annotations

import pytest
from pydantic import ValidationError

from api.schemas import JobDefinition
from etl_framework.runner.job_validation import validate_job_definition


def _mapping():
    return {
        "strategy": "explicit", "match_on": [],
        "source": {"kind": "local", "root": "/s", "pattern": "a.csv"},
        "target": {"kind": "local", "root": "/t", "pattern": "a.csv"},
    }


def _job(profile=None, source_mode="multi_file"):
    params = {"source_mode": source_mode, "file_mapping": _mapping()}
    if profile is not None:
        params["comparison_profile"] = profile
    return {"name": "j", "job_type": "reconciliation", "key_columns": ["id"], "params": params}


def test_valid_profile_is_accepted():
    job = JobDefinition(**_job({"read_as_text": True, "default_matcher": {"type": "same"}}))
    assert job.params["comparison_profile"]["read_as_text"] is True


def test_invalid_profile_is_rejected_at_save():
    with pytest.raises(ValidationError, match="matcher type"):
        JobDefinition(**_job({"matchers": {"A": {"type": "regex"}}}))


def test_profile_on_a_non_multi_file_job_is_rejected():
    data = {"name": "j", "job_type": "reconciliation", "query": "select 1", "key_columns": ["id"],
            "params": {"comparison_profile": {}}}
    with pytest.raises(ValidationError, match="only supported for multi_file"):
        JobDefinition(**data)


def test_validate_endpoint_logic_reports_profile_issues():
    issues = validate_job_definition(_job({"header_row": "later"}))
    assert any(i.field == "params.comparison_profile" and "header_row" in i.message for i in issues)
    assert not any(i.field == "params.comparison_profile" for i in validate_job_definition(_job({})))
