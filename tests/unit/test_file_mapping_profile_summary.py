from __future__ import annotations

import dataclasses
from datetime import datetime, timezone

from etl_framework.reconciliation.file_mapping import (
    DiscoveredFile, FileGroup, FileMappingResult, FilePair, aggregate_reconciliation_results,
)
from etl_framework.reconciliation.models import ReconciliationResult
from etl_framework.runner.state import TestStatus


def _result(summary):
    return ReconciliationResult(
        query_name="p", source_env="s", target_env="t", source_row_count=1, target_row_count=1,
        matched_count=1, missing_in_target_count=0, missing_in_source_count=0, value_mismatch_count=0,
        mismatches=[], status=TestStatus.PASSED, executed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        duration_seconds=0.1, mismatch_summary=summary,
    )


def _pair(name):
    f = DiscoveredFile(path="/x/" + name, file_name=name, tokens={"k": name})
    group = FileGroup(key=(name,), files=[f])
    return FilePair(key=(name,), source=group, target=group)


def test_aggregate_carries_profile_and_sums_info_differences():
    mapping = FileMappingResult(match_on=("k",), pairs=[_pair("a"), _pair("b")], unmatched_sources=[], unmatched_targets=[])
    with_profile = _result({"profile": {"info_differences": {"total": 3}, "applied": {"X": "equals"}}})
    plain = _result(None)
    agg = aggregate_reconciliation_results("job", mapping, [with_profile, plain])
    assert agg.mismatch_summary["info_difference_total"] == 3
    first, second = agg.mismatch_summary["file_pairs"]
    assert first["profile"]["applied"] == {"X": "equals"}
    assert second["profile"] is None
