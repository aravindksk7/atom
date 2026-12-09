"""Replay legacy samples and synthetic cases through the real executor."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

from api.schemas import JobDefinition, RunSettings
from api.services import legacy_import
from api.services.legacy_result_parser import (
    LegacyOutcome, LegacyResultHtml, parse_result_csv, parse_result_html, split_legacy_path,
)
from api.services.run_executor import RunExecutor
from api.services.variable_resolution import substitute_in_job
from etl_framework.reconciliation.models import ReconciliationResult
from etl_framework.runner.state import TestStatus

# Real samples are private: point ATOM_LEGACY_SAMPLES_DIR at a folder outside git rather
# than copying them into fixtures/legacy_samples/.
FIXTURES = Path(
    os.environ.get("ATOM_LEGACY_SAMPLES_DIR")
    or Path(__file__).resolve().parent / "fixtures" / "legacy_samples"
)
# Made-up files with the same layout (fixtures/synthetic_legacy/make_fixtures.py). Replaying
# them proves the harness and importer work end to end; it is never evidence about the
# legacy tool's behaviour.
SYNTHETIC_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "synthetic_legacy"
SAMPLES = ("HEDGETRADEFUT_E_20261130", "TRADE_I2_20261130", "TRADE_IA_20261130")


def has_real_sample(stem: str) -> bool:
    return any(FIXTURES.glob(f"*_{stem}.html"))


@dataclass(frozen=True)
class LegacySample:
    stem: str                    # e.g. "TRADE_I2_20261130"
    result: LegacyResultHtml
    outcome: LegacyOutcome
    expected_csv: Path
    candidate_csv: Path


def load_sample(stem: str, folder: Path = FIXTURES) -> LegacySample:
    html = next(folder.glob(f"*_{stem}.html"))
    csv_path = html.with_suffix(".csv")
    return LegacySample(
        stem=stem,
        result=parse_result_html(html.read_text(encoding="utf-8")),
        outcome=parse_result_csv(csv_path.read_text(encoding="utf-8")),
        expected_csv=folder / f"EXPECTED_{stem}.csv",
        candidate_csv=folder / f"CANDIDATE_{stem}.csv",
    )


def build_sample_job(sample: LegacySample, tmp_path: Path, *, date_variable: str | None = None) -> JobDefinition:
    """Lay the sample files out as the legacy paths describe, then build the job with the importer."""
    expected_dir, expected_name = split_legacy_path(sample.result.expected_path)
    candidate_dir, candidate_name = split_legacy_path(sample.result.candidate_path)
    expected_root = tmp_path / "expected" / sample.stem
    candidate_root = tmp_path / "candidate" / sample.stem
    expected_root.mkdir(parents=True)
    candidate_root.mkdir(parents=True)
    (expected_root / expected_name).write_bytes(sample.expected_csv.read_bytes())
    (candidate_root / candidate_name).write_bytes(sample.candidate_csv.read_bytes())
    options = legacy_import.ImportOptions(
        expected_root=str(expected_root), candidate_root=str(candidate_root),
        expected_prefix=expected_dir, candidate_prefix=candidate_dir,
        date_variable=date_variable,
    )
    return legacy_import.build_job(sample.result, options)


def executor() -> RunExecutor:
    ex = RunExecutor(
        db=None, run_id="parity", source_env="expected", target_env="candidate", job_sequence=[],
        run_settings=RunSettings(chunk_size=100, use_hash_precheck=True), config_snapshot={},
    )
    ex._resolve_segment_columns = lambda _job: []
    return ex


def run_job(job: JobDefinition, variables: dict[str, str] | None = None) -> ReconciliationResult:
    if variables:
        job = substitute_in_job(job, variables)
    return executor()._build_case(job)()


def legacy_classes(result: ReconciliationResult) -> dict[str, int]:
    """Translate Atom's counts to the legacy outcome classes.

    Atom's ``matched_count`` is the number of keys found on both sides, including rows with a
    value difference; the legacy ``match`` label means a fully equal row. A row with value
    differences is counted once however many of its columns differ.
    """
    different_rows = {
        tuple(sorted((k, str(v)) for k, v in m.key_values.items() if k != "__pair__"))
        for m in result.mismatches if m.mismatch_type == "value_diff"
    }
    return {
        "matched": result.matched_count - len(different_rows),
        "missing_in_source": result.missing_in_source_count,
        "missing_in_target": result.missing_in_target_count,
        "value_diff": len(different_rows),
    }


def parity_discrepancies(result: ReconciliationResult, sample: LegacySample) -> list[str]:
    """Empty list = Atom reproduced the legacy outcome."""
    legacy = sample.outcome.by_class
    actual = legacy_classes(result)
    problems: list[str] = []
    wanted = TestStatus.PASSED if sample.result.status == "PASSED" else TestStatus.FAILED
    if result.status != wanted:
        problems.append(f"status {result.status.value} != legacy {sample.result.status}")
    for label in ("matched", "missing_in_source", "missing_in_target", "value_diff"):
        if actual[label] != legacy.get(label, 0):
            problems.append(f"{label} {actual[label]} != legacy {legacy.get(label, 0)}")
    return problems
