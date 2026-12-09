"""Compare two frames the way a profiled multi-file job does, without the run machinery."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import pandas as pd

from etl_framework.reconciliation.backends.pandas_backend import PandasBackend
from etl_framework.reconciliation.column_names import column_key
from etl_framework.reconciliation.compare_utils import resolve_key_columns
from etl_framework.reconciliation.matchers import ProfileOutcome, apply_profile
from etl_framework.reconciliation.models import MismatchRecord
from etl_framework.reconciliation.profile import ComparisonProfile


@dataclass
class ProfileComparison:
    status: str
    source_rows: int
    target_rows: int
    matched_count: int
    missing_in_source_count: int
    missing_in_target_count: int
    value_mismatch_count: int
    mismatches: list[MismatchRecord]
    outcome: ProfileOutcome | None
    key_columns: list[str]


def compare_with_profile(
    df_source: pd.DataFrame,
    df_target: pd.DataFrame,
    *,
    key_columns: list[str],
    exclude_columns: Iterable[str] = (),
    profile: ComparisonProfile | None = None,
    float_tolerance: float = 1e-9,
    null_equals_null: bool = True,
    mismatch_row_limit: int = 1000,
) -> ProfileComparison:
    outcome = None
    source, target = df_source, df_target
    if profile is not None:
        source, target, outcome = apply_profile(source, target, profile, list(key_columns))

    excluded = {column_key(c) for c in exclude_columns}
    if excluded:
        source = source.drop(columns=[c for c in source.columns if column_key(c) in excluded])
        target = target.drop(columns=[c for c in target.columns if column_key(c) in excluded])

    source, target, keys = resolve_key_columns(source, target, key_columns, exclude_columns)
    result = PandasBackend(
        key_columns=keys, float_tolerance=float_tolerance,
        null_equals_null=null_equals_null, mismatch_row_limit=mismatch_row_limit,
    ).compare_with_counts(source, target)
    failed = bool(
        result.missing_in_source_count or result.missing_in_target_count or result.value_mismatch_count
    )
    return ProfileComparison(
        status="FAILED" if failed else "PASSED",
        source_rows=len(source), target_rows=len(target),
        matched_count=result.matched_count,
        missing_in_source_count=result.missing_in_source_count,
        missing_in_target_count=result.missing_in_target_count,
        value_mismatch_count=result.value_mismatch_count,
        mismatches=result.mismatches,
        outcome=outcome, key_columns=keys,
    )
