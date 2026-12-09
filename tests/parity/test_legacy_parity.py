from __future__ import annotations

from pathlib import Path

import pytest

from etl_framework.reconciliation.profile import ComparisonProfile
from etl_framework.reconciliation.profile_compare import compare_with_profile
from etl_framework.reconciliation.tabular_read import read_csv_with_options

from tests.parity.harness import (
    FIXTURES, SAMPLES, SYNTHETIC_FIXTURES, build_sample_job, has_real_sample, load_sample,
    parity_discrepancies, run_job,
)

# "observed" = the real legacy samples (skipped until they are added to fixtures/legacy_samples/).
# "synthetic" = made-up files with the same layout; they exercise the harness, not the legacy tool.
SOURCES = [
    pytest.param(FIXTURES, id="observed"),
    pytest.param(SYNTHETIC_FIXTURES, id="synthetic"),
]


def _load(stem: str, folder: Path):
    if folder == FIXTURES and not has_real_sample(stem):
        pytest.skip(f"real legacy sample {stem} not present in {FIXTURES}")
    return load_sample(stem, folder)


@pytest.mark.parametrize("folder", SOURCES)
@pytest.mark.parametrize("stem", SAMPLES)
@pytest.mark.parametrize("pin_date", [False, True], ids=["unpinned", "pinned-to-business-date"])
def test_sample_matches_the_legacy_outcome(stem, pin_date, folder, tmp_path):
    """observed: expected vs candidate files and the legacy result for the same pair."""
    sample = _load(stem, folder)
    job = build_sample_job(sample, tmp_path, date_variable="business_date" if pin_date else None)
    variables = {"business_date": "2026-11-30"} if pin_date else None
    result = run_job(job, variables)
    assert parity_discrepancies(result, sample) == []


@pytest.mark.parametrize("folder", SOURCES)
def test_pinning_to_another_date_finds_no_pair(folder, tmp_path):
    sample = _load("HEDGETRADEFUT_E_20261130", folder)
    job = build_sample_job(sample, tmp_path, date_variable="business_date")
    with pytest.raises(ValueError, match="no file pairs|zero file pairs|unmatched"):
        run_job(job, {"business_date": "2026-12-25"})


@pytest.mark.parametrize("folder", SOURCES)
@pytest.mark.parametrize("stem", SAMPLES)
def test_dry_run_comparison_agrees_with_the_executor(stem, folder, tmp_path):
    sample = _load(stem, folder)
    job = build_sample_job(sample, tmp_path)
    executed = run_job(job)
    profile = ComparisonProfile.from_params(job.params)
    options = profile.read_options()
    comparison = compare_with_profile(
        read_csv_with_options(sample.expected_csv.read_bytes(), options),
        read_csv_with_options(sample.candidate_csv.read_bytes(), options),
        key_columns=job.key_columns, profile=profile,
    )
    assert comparison.status == executed.status.value
    assert comparison.matched_count == executed.matched_count
    assert comparison.missing_in_source_count == executed.missing_in_source_count
    assert comparison.missing_in_target_count == executed.missing_in_target_count
    assert comparison.value_mismatch_count == executed.value_mismatch_count
