from __future__ import annotations

import pytest

from api.schemas import JobDefinition
from etl_framework.runner.state import TestStatus

from tests.parity.harness import legacy_classes, run_job
from tests.parity.synthetic import CASES


def _job(tmp_path, case) -> JobDefinition:
    for side, text in (("s", case.expected), ("t", case.candidate)):
        (tmp_path / side).mkdir()
        (tmp_path / side / "R_20260101.csv").write_bytes(text.encode())
    return JobDefinition(
        name=case.name, job_type="reconciliation", key_columns=list(case.key_columns),
        params={
            "source_mode": "multi_file",
            "file_mapping": {
                "strategy": "explicit", "match_on": ["date"],
                "source": {"kind": "local", "root": str(tmp_path / "s"), "pattern": "R_{date:%Y%m%d}.csv"},
                "target": {"kind": "local", "root": str(tmp_path / "t"), "pattern": "R_{date:%Y%m%d}.csv"},
            },
            "comparison_profile": case.profile,
        },
    )


@pytest.mark.parametrize("case", CASES, ids=[f"{c.basis}::{c.name}" for c in CASES])
def test_synthetic_case(case, tmp_path):
    result = run_job(_job(tmp_path, case))
    assert result.status == (TestStatus.PASSED if case.status == "PASSED" else TestStatus.FAILED)
    assert legacy_classes(result) == {
        "matched": case.matched, "missing_in_source": case.missing_in_source,
        "missing_in_target": case.missing_in_target, "value_diff": case.value_mismatches,
    }
    assert result.mismatch_summary["info_difference_total"] == case.info_total


def test_every_case_declares_its_evidence_level():
    assert {c.basis for c in CASES} <= {"observed", "assumed"}
    assert len({c.name for c in CASES}) == len(CASES)
