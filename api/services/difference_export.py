from __future__ import annotations

import csv
import io
import json
import logging
import math
import re
import shutil
import sys
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from api.schemas import (
    BOCompareRequest,
    DifferenceExportStatusOut,
    JobDefinition,
    MatrixCompareRequest,
    ReconFileCompareRequest,
    RunSettings,
    SQLCompareRequest,
)
from api.services.compare_service import CompareService
from api.services.export_progress import ExportHeartbeat, ExportProgress
from api.services.file_source import read_tabular
from api.services.frame_engine import FrameEngine
from api.services.run_executor import RunExecutor
from api.services.pass_rule_report import PASS_RULE_COLUMNS, pass_rule_cells, pass_rule_info
from api.services.run_label import report_name_base_for, short_run_id
from api.services.variable_resolution import substitute_in_job
from etl_framework.reconciliation.compare_utils import (
    normalize_string_columns,
    numeric_delta,
    resolve_key_columns,
    value_mismatch_mask,
)
from etl_framework.reconciliation.file_mapping import (
    FileMappingSpec,
    apply_filters,
    pair_files,
    pair_files_automated,
    wait_for_ready_files,
)
from etl_framework.reconciliation.matchers import apply_profile
from etl_framework.reconciliation.normalizer import TypeNormalizer
from etl_framework.reconciliation.pass_rules import (
    RULE_VIOLATION, ActiveRules, current_pass_rules, merge_summaries, rules_from_summary, use_pass_rules,
)
from etl_framework.reconciliation.profile import ComparisonProfile
from etl_framework.reconciliation.rule_backend import RuleBackend
from etl_framework.repository.database import SessionLocal
from etl_framework.repository.models import (
    DifferenceExportJob,
    MismatchDetail,
    SavedJob,
    TestResult,
    TestRun,
)
from etl_framework.repository.repository import ConfigRepository
from etl_framework.utils.serialization import csv_safe, json_safe

logger = logging.getLogger("api.services.difference_export")


DIFFERENCE_FIELDS = [
    "test_name",
    "key_values",
    "column_name",
    "source_value",
    "target_value",
    "mismatch_type",
    "delta",
    "relative_delta",
]
EXPORT_ROOT = Path("reports/exports")

# Rows that describe a job rather than a difference, so a job an export cannot show
# is named in the file instead of being left out of it.
JOB_ERROR_TYPE = "job_error"
EXPORT_INCOMPLETE_TYPE = "export_incomplete"
JOB_NOTE_TYPES = frozenset({JOB_ERROR_TYPE, EXPORT_INCOMPLETE_TYPE})
JOB_NOTE_COLUMN = "<job>"

# Several heartbeats long, so a missed write or a busy database does not end an
# export that is still working.
EXPORT_STALE_AFTER = timedelta(minutes=5)
EXPORT_STALE_MESSAGE = "Export stopped unexpectedly, try again."
REBUILD_ERROR_MAX_CHARS = 500


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _json_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(json_safe(value), ensure_ascii=False)


def _cell_text(value: Any) -> str:
    """A missing cell exports as blank, never as the string "nan" -- pandas' sentinel
    is an absence, and spelling it out invents a value the source never held."""
    if value is None or value is pd.NaT:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return csv_safe(value)


def _column_key(column: object) -> str:
    return "".join(ch for ch in str(column).lower() if ch.isalnum())


class DifferenceWriter:
    def __init__(self, path: Path, fmt: str, batch_size: int = 5000) -> None:
        self.path = path
        self.format = fmt
        self.row_count = 0
        self._batch_size = batch_size
        self._file = None
        self._csv_writer = None
        self._parquet_writer = None
        self._batch: list[dict[str, Any]] = []

        path.parent.mkdir(parents=True, exist_ok=True)
        if fmt == "csv":
            self._file = path.open("w", newline="", encoding="utf-8")
            self._csv_writer = csv.DictWriter(self._file, fieldnames=DIFFERENCE_FIELDS)
            self._csv_writer.writeheader()
        elif fmt == "json":
            self._file = path.open("w", encoding="utf-8", newline="")
        elif fmt == "parquet":
            try:
                import pyarrow as pa  # noqa: F401
                import pyarrow.parquet as pq  # noqa: F401
            except ImportError as exc:
                raise RuntimeError(
                    "pyarrow is required for Parquet exports. Install it with: pip install pyarrow"
                ) from exc
        else:
            raise ValueError(f"Unsupported export format: {fmt}")

    def write(self, row: dict[str, Any]) -> None:
        normalized = {
            field: row.get(field)
            for field in DIFFERENCE_FIELDS
        }
        normalized["key_values"] = _json_text(normalized.get("key_values") or {})
        normalized["source_value"] = _cell_text(normalized.get("source_value"))
        normalized["target_value"] = _cell_text(normalized.get("target_value"))
        if self.format == "csv":
            assert self._csv_writer is not None
            self._csv_writer.writerow(normalized)
        elif self.format == "json":
            assert self._file is not None
            self._file.write(json.dumps(json_safe(normalized), ensure_ascii=False) + "\n")
        else:
            self._batch.append(normalized)
            if len(self._batch) >= self._batch_size:
                self._flush_parquet()
        self.row_count += 1

    def _flush_parquet(self) -> None:
        if not self._batch:
            return
        import pyarrow as pa
        import pyarrow.parquet as pq

        table = pa.Table.from_pylist(self._batch)
        if self._parquet_writer is None:
            self._parquet_writer = pq.ParquetWriter(self.path, table.schema)
        self._parquet_writer.write_table(table)
        self._batch = []

    def close(self) -> None:
        if self.format == "parquet":
            self._flush_parquet()
            if self._parquet_writer is None:
                import pyarrow as pa
                import pyarrow.parquet as pq
                schema = pa.schema([
                    ("test_name", pa.string()),
                    ("key_values", pa.string()),
                    ("column_name", pa.string()),
                    ("source_value", pa.string()),
                    ("target_value", pa.string()),
                    ("mismatch_type", pa.string()),
                    ("delta", pa.float64()),
                    ("relative_delta", pa.float64()),
                ])
                pq.write_table(pa.Table.from_pylist([], schema=schema), self.path)
            else:
                self._parquet_writer.close()
        if self._file is not None:
            self._file.close()

    def __enter__(self) -> "DifferenceWriter":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False


GROUPED_FORMATS = {"csv_grouped": "grouped", "csv_split": "split"}
SUMMARY_COUNT_FIELDS = [
    "source_rows",
    "target_rows",
    "difference_count",
    "value_mismatches",
    "missing_in_target",
    "missing_in_source",
]
GROUPED_FIELDS = [
    "job_seq",
    "job_name",
    "job_status",
    "row_type",
    *SUMMARY_COUNT_FIELDS,
    *[field for field in DIFFERENCE_FIELDS if field != "test_name"],
    # Last, so files read by column position keep every earlier column.
    *PASS_RULE_COLUMNS,
]
SUMMARY_FIELDS = ["job_seq", "job_name", "job_status", *SUMMARY_COUNT_FIELDS, "file", *PASS_RULE_COLUMNS]
_VALUE_MISMATCH_TYPES = frozenset({"value_diff", "stat_diff", RULE_VIOLATION})
_MEMBER_NAME_MAX = 80


@dataclass(frozen=True)
class JobInfo:
    """One job of a run, as its grouped export's summary shows it."""

    name: str
    status: str
    source_rows: int | None
    target_rows: int | None
    pass_rules: dict[str, Any] | None = None


# Worst first: a job that ran more than once in a run shows its worst outcome.
_STATUS_RANK = {"ERROR": 5, "FAILED": 4, "CANCELLED": 3, "SLOW": 2, "PASSED": 1}


def _add_rows(a: int | None, b: int | None) -> int | None:
    if a is None and b is None:
        return None
    return int(a or 0) + int(b or 0)


def jobs_for_run(run: Any) -> list[JobInfo]:
    """The run's jobs in the order they ran (result id order).

    Rows name their job only by test_name, so results sharing a query_name (a job
    that ran twice in one run) are one job here: rows summed, worst status kept.
    """
    jobs: dict[str, JobInfo] = {}
    for result in sorted(run.results, key=lambda result: result.id or 0):
        info = JobInfo(
            name=str(result.query_name or ""),
            status=str(getattr(result, "effective_status", None) or result.status or ""),
            source_rows=result.source_row_count,
            target_rows=result.target_row_count,
            pass_rules=pass_rule_info(result),
        )
        seen = jobs.get(info.name)
        if seen is not None:
            worst = max(seen.status, info.status, key=lambda status: _STATUS_RANK.get(status, 0))
            info = JobInfo(
                name=info.name,
                status=worst,
                source_rows=_add_rows(seen.source_rows, info.source_rows),
                target_rows=_add_rows(seen.target_rows, info.target_rows),
                pass_rules=merge_summaries([seen.pass_rules, info.pass_rules]),
            )
        jobs[info.name] = info
    return list(jobs.values())


@dataclass
class _JobBucket:
    info: JobInfo
    part: Path
    writer: "DifferenceWriter | None" = None
    differences: int = 0
    value_mismatches: int = 0
    missing_in_target: int = 0
    missing_in_source: int = 0
    rule_violations: int = 0

    def count(self, mismatch_type: str | None) -> None:
        if mismatch_type in JOB_NOTE_TYPES:
            return
        self.differences += 1
        if mismatch_type in _VALUE_MISMATCH_TYPES:
            self.value_mismatches += 1
            self.rule_violations += mismatch_type == RULE_VIOLATION
        elif mismatch_type == "missing_in_target":
            self.missing_in_target += 1
        elif mismatch_type == "missing_in_source":
            self.missing_in_source += 1

    def summary(self, seq: int) -> dict[str, Any]:
        cells = pass_rule_cells(self.info.pass_rules)
        if self.info.pass_rules is not None:
            cells["rule_violations"] = self.rule_violations
        return {
            **cells,
            "job_seq": seq,
            "job_name": self.info.name,
            "job_status": self.info.status,
            "source_rows": "" if self.info.source_rows is None else self.info.source_rows,
            "target_rows": "" if self.info.target_rows is None else self.info.target_rows,
            "difference_count": self.differences,
            "value_mismatches": self.value_mismatches,
            "missing_in_target": self.missing_in_target,
            "missing_in_source": self.missing_in_source,
        }


def _member_stem(name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:_MEMBER_NAME_MAX]
    return safe or "job"


class GroupedDifferenceWriter:
    """Writes a run's differences grouped by job, either as one CSV (each job's
    SUMMARY row, then its DIFF and NOTE rows) or as a zip (a summary plus one flat
    CSV per job).

    Rows arrive in whatever order the export produces them, and a job's counts are
    only known once all of its rows are in, so each job's rows go to a flat part
    file first and the output is assembled on close. Counts then always match the
    rows in the file.
    """

    def __init__(self, path: Path, layout: str, jobs: list[JobInfo]) -> None:
        if layout not in ("grouped", "split"):
            raise ValueError(f"Unsupported layout: {layout}")
        self.path = path
        self.layout = layout
        self.row_count = 0
        self._parts_dir = path.parent / f".{path.name}.parts"
        self._parts_dir.mkdir(parents=True, exist_ok=True)
        self._buckets: dict[str, _JobBucket] = {}
        self._single_job = len(jobs) == 1
        for info in jobs:
            if info.name not in self._buckets:
                self._new_bucket(info)

    def _new_bucket(self, info: JobInfo) -> _JobBucket:
        bucket = _JobBucket(info=info, part=self._parts_dir / f"{len(self._buckets)}.csv")
        self._buckets[info.name] = bucket
        return bucket

    def _bucket_for(self, test_name: str) -> _JobBucket:
        if self._single_job:
            return next(iter(self._buckets.values()))
        bucket = self._buckets.get(test_name)
        if bucket is None:
            bucket = self._new_bucket(JobInfo(name=test_name, status="", source_rows=None, target_rows=None))
        return bucket

    def write(self, row: dict[str, Any]) -> None:
        bucket = self._bucket_for(str(row.get("test_name") or ""))
        if bucket.writer is None:
            bucket.writer = DifferenceWriter(bucket.part, "csv")
        bucket.writer.write({**row, "test_name": bucket.info.name})
        bucket.count(row.get("mismatch_type"))
        self.row_count += 1

    def _close_parts(self) -> None:
        for bucket in self._buckets.values():
            if bucket.writer is not None:
                bucket.writer.close()

    def _part_rows(self, bucket: _JobBucket):
        if bucket.writer is None:
            return
        with bucket.part.open(encoding="utf-8", newline="") as handle:
            yield from csv.DictReader(handle)

    def _write_grouped(self) -> None:
        with self.path.open("w", encoding="utf-8", newline="") as handle:
            out = csv.DictWriter(handle, fieldnames=GROUPED_FIELDS)
            out.writeheader()
            for seq, bucket in enumerate(self._buckets.values(), start=1):
                group = {"job_seq": seq, "job_name": bucket.info.name, "job_status": bucket.info.status}
                out.writerow({**bucket.summary(seq), "row_type": "SUMMARY"})
                for row in self._part_rows(bucket):
                    row_type = "NOTE" if row.get("mismatch_type") in JOB_NOTE_TYPES else "DIFF"
                    row.pop("test_name", None)
                    out.writerow({**row, **group, "row_type": row_type})

    def _write_split(self) -> None:
        # The sequence prefix keeps member names unique even when two job names
        # sanitise to the same text.
        width = max(2, len(str(len(self._buckets))))
        members: list[tuple[str, _JobBucket]] = []
        for seq, bucket in enumerate(self._buckets.values(), start=1):
            stem = f"{seq:0{width}d}_{_member_stem(bucket.info.name)}"
            if bucket.info.status:
                stem += f"_{_member_stem(bucket.info.status)}"
            members.append((f"{stem}.csv", bucket))

        summary = io.StringIO()
        out = csv.DictWriter(summary, fieldnames=SUMMARY_FIELDS)
        out.writeheader()
        for seq, (name, bucket) in enumerate(members, start=1):
            out.writerow({**bucket.summary(seq), "file": name})

        header = ",".join(DIFFERENCE_FIELDS) + "\r\n"
        with zipfile.ZipFile(self.path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("00_summary.csv", summary.getvalue())
            for name, bucket in members:
                if bucket.writer is None:
                    archive.writestr(name, header)
                else:
                    archive.write(bucket.part, arcname=name)

    def close(self) -> None:
        try:
            self._close_parts()
            if self.layout == "grouped":
                self._write_grouped()
            else:
                self._write_split()
        finally:
            shutil.rmtree(self._parts_dir, ignore_errors=True)

    def abort(self) -> None:
        self._close_parts()
        shutil.rmtree(self._parts_dir, ignore_errors=True)
        self.path.unlink(missing_ok=True)

    def __enter__(self) -> "GroupedDifferenceWriter":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is not None:
            self.abort()
        else:
            self.close()
        return False


def open_difference_writer(path: Path, fmt: str, run: Any) -> "DifferenceWriter | GroupedDifferenceWriter":
    """The writer for an export format: grouped formats need the run's jobs."""
    layout = GROUPED_FORMATS.get(fmt)
    if layout is not None:
        return GroupedDifferenceWriter(path, layout, jobs_for_run(run))
    return DifferenceWriter(path, fmt)


def validate_difference_format(fmt: str) -> str:
    normalized = fmt.lower().strip()
    if normalized not in {"csv", "parquet", "json", *GROUPED_FORMATS}:
        raise HTTPException(
            status_code=422,
            detail="format must be csv, csv_grouped, csv_split, parquet, or json",
        )
    return normalized


def stored_detail_counts(db: Session, run_id: str) -> dict[int, int]:
    rows = (
        db.query(MismatchDetail.test_result_id, func.count(MismatchDetail.id))
        .join(TestResult, TestResult.id == MismatchDetail.test_result_id)
        .filter(TestResult.run_id == run_id)
        .group_by(MismatchDetail.test_result_id)
        .all()
    )
    return {int(result_id): int(count) for result_id, count in rows}


def stored_rows_are_complete(db: Session, run: TestRun) -> bool:
    counts = stored_detail_counts(db, run.run_id)
    return all(int(result.total_issues or 0) <= counts.get(result.id, 0) for result in run.results)


def stored_completeness_summary(db: Session, run: TestRun) -> dict[str, int]:
    counts = stored_detail_counts(db, run.run_id)
    stored = sum(counts.values())
    total = sum(int(result.total_issues or 0) for result in run.results)
    return {"stored_rows": stored, "total_issues": total}


def accepted_counts(db: Session, run_id: str, result_id: int | None = None) -> dict[str, int]:
    query = (
        db.query(MismatchDetail.accepted, func.count(MismatchDetail.id))
        .join(TestResult, TestResult.id == MismatchDetail.test_result_id)
        .filter(TestResult.run_id == run_id)
    )
    if result_id is not None:
        query = query.filter(TestResult.id == result_id)
    rows = query.group_by(MismatchDetail.accepted).all()
    counts = {"accepted": 0, "open": 0}
    for accepted, count in rows:
        counts["accepted" if accepted else "open"] += int(count)
    return counts


def export_dir(run_id: str) -> Path:
    path = EXPORT_ROOT / run_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def media_type_for(fmt: str) -> str:
    if fmt == "parquet":
        return "application/vnd.apache.parquet"
    if fmt == "json":
        return "application/x-ndjson"
    if fmt == "html":
        return "text/html"
    if fmt == "csv_split":
        return "application/zip"
    return "text/csv"


def export_filename(run: Any, fmt: str, export_id: str | None = None) -> str:
    if fmt == "parquet":
        suffix = "parquet"
    elif fmt == "json":
        suffix = "jsonl"
    elif fmt == "html":
        suffix = "html"
    elif fmt == "csv_split":
        suffix = "zip"
    else:
        suffix = "csv"
    stem = f"{report_name_base_for(run)}_{short_run_id(run.run_id)}"
    if export_id:
        stem += f"_{export_id}"
    return f"{stem}.{suffix}"


def write_stored_differences(db: Session, run: TestRun, fmt: str) -> tuple[Path, int]:
    path = export_dir(run.run_id) / export_filename(run, fmt, f"stored_{uuid.uuid4().hex[:8]}")
    with open_difference_writer(path, fmt, run) as writer:
        for result in run.results:
            _write_stored_result_rows(db, result, writer)
            if result.status == "ERROR":
                _write_job_error(result, writer)
        return path, writer.row_count


def _write_stored_result_rows(db: Session, result: TestResult, writer: DifferenceWriter) -> int:
    written = 0
    for mismatch in (
        db.query(MismatchDetail)
        .filter(MismatchDetail.test_result_id == result.id)
        .order_by(MismatchDetail.id)
        .yield_per(1000)
    ):
        writer.write({
            "test_name": result.query_name,
            "key_values": mismatch.key_values or {},
            "column_name": mismatch.column_name or "",
            "source_value": mismatch.source_value,
            "target_value": mismatch.target_value,
            "mismatch_type": mismatch.mismatch_type or "",
            "delta": mismatch.delta,
            "relative_delta": mismatch.relative_delta,
        })
        written += 1
    return written


def _write_job_note(writer: DifferenceWriter, test_name: str, mismatch_type: str, message: str) -> None:
    writer.write({
        "test_name": test_name,
        "key_values": {},
        "column_name": JOB_NOTE_COLUMN,
        "source_value": message,
        "target_value": None,
        "mismatch_type": mismatch_type,
    })


def _write_job_error(result: TestResult, writer: DifferenceWriter) -> None:
    _write_job_note(
        writer,
        result.query_name,
        JOB_ERROR_TYPE,
        result.error_message or "The job ended in an error and compared no rows.",
    )


def _write_stored_rows_for_unrebuilt_job(
    db: Session,
    result: TestResult | None,
    writer: DifferenceWriter,
) -> None:
    """A job the export cannot run again still found its differences, and the run
    stored them up to its row cap -- show those, and say so when they are not all."""
    if result is None or not result.total_issues:
        return
    written = _write_stored_result_rows(db, result, writer)
    if written < result.total_issues:
        _write_job_note(
            writer,
            result.query_name,
            EXPORT_INCOMPLETE_TYPE,
            f"Showing {written} of {result.total_issues} differences: this job cannot be "
            "run again for an export, so only the rows stored by the run are available.",
        )


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def expire_if_stale(db: Session, job: DifferenceExportJob) -> bool:
    """End an unfinished export nothing is working on any more -- its worker was
    restarted, say. Checked on demand, not at startup, because with several workers
    a restarting one must not end exports the others are still running."""
    if job.status not in ("PENDING", "RUNNING"):
        return False
    last_alive = _as_utc(job.heartbeat_at or job.created_at)
    if _utcnow() - last_alive <= EXPORT_STALE_AFTER:
        return False
    job.status = "FAILED"
    job.error_message = EXPORT_STALE_MESSAGE
    job.completed_at = _utcnow()
    db.commit()
    return True


def create_or_reuse_export_job(db: Session, run_id: str, fmt: str) -> tuple[DifferenceExportJob, bool]:
    existing = (
        db.query(DifferenceExportJob)
        .filter(
            DifferenceExportJob.run_id == run_id,
            DifferenceExportJob.format == fmt,
            DifferenceExportJob.status.in_(["PENDING", "RUNNING"]),
        )
        .order_by(DifferenceExportJob.created_at.desc())
        .first()
    )
    if existing is not None and not expire_if_stale(db, existing):
        return existing, False
    completed = (
        db.query(DifferenceExportJob)
        .filter(
            DifferenceExportJob.run_id == run_id,
            DifferenceExportJob.format == fmt,
            DifferenceExportJob.status == "COMPLETED",
        )
        .order_by(DifferenceExportJob.completed_at.desc())
        .first()
    )
    if (
        completed is not None
        and completed.artifact_path
        and Path(completed.artifact_path).exists()
        and int(completed.row_count or 0) >= _minimum_export_rows(db, run_id)
        and not (completed.metadata_json or {}).get("failed_jobs")
    ):
        return completed, False
    job = DifferenceExportJob(
        export_id=str(uuid.uuid4()),
        run_id=run_id,
        format=fmt,
        status="PENDING",
        row_count=0,
        created_at=_utcnow(),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job, True


def _minimum_export_rows(db: Session, run_id: str) -> int:
    """Rows a finished export of this run should hold. One with fewer -- say a blank
    file written before a job type could be rebuilt -- is built again, not served."""
    results = db.query(TestResult).filter(TestResult.run_id == run_id).all()
    return sum(1 if result.status == "ERROR" else result.total_issues for result in results)


def export_status_out(job: DifferenceExportJob) -> DifferenceExportStatusOut:
    return DifferenceExportStatusOut(
        export_id=job.export_id,
        run_id=job.run_id,
        format=job.format,
        status=job.status,
        row_count=int(job.row_count or 0),
        error_message=job.error_message,
        artifact_path=job.artifact_path,
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        recomputed_at=job.recomputed_at,
        metadata=job.metadata_json,
    )


def run_difference_export_job(export_id: str) -> None:
    db = SessionLocal()
    progress = ExportProgress()
    try:
        job = db.query(DifferenceExportJob).filter(DifferenceExportJob.export_id == export_id).first()
        if job is None or job.status == "COMPLETED":
            return
        job.status = "RUNNING"
        job.started_at = _utcnow()
        job.heartbeat_at = job.started_at
        job.error_message = None
        db.commit()

        run = db.query(TestRun).filter(TestRun.run_id == job.run_id).first()
        if run is None:
            raise RuntimeError("Run not found")

        path = export_dir(job.run_id) / export_filename(run, job.format, job.export_id)
        with ExportHeartbeat(export_id, progress, SessionLocal):
            if job.format == "html":
                row_count = write_full_html_report(db, run, path, progress=progress)
            else:
                row_count = write_recomputed_differences(db, run, job.format, path, progress=progress)
        job.status = "COMPLETED"
        job.artifact_path = str(path)
        job.row_count = row_count
        job.completed_at = _utcnow()
        job.recomputed_at = job.completed_at
        job.metadata_json = {
            "recomputed_at": job.recomputed_at.isoformat(),
            "warning": "Sources were rebuilt at export time; live/API data may have drifted since the original run.",
            "progress": progress.snapshot(),
            "failed_jobs": progress.failed_jobs,
        }
        db.commit()
    except Exception as exc:
        db.rollback()
        job = db.query(DifferenceExportJob).filter(DifferenceExportJob.export_id == export_id).first()
        if job is not None:
            job.status = "FAILED"
            job.error_message = _friendly_export_error(exc)
            job.completed_at = _utcnow()
            job.metadata_json = {"progress": progress.snapshot()}
            db.commit()
    finally:
        db.close()


def _friendly_export_error(exc: Exception) -> str:
    if isinstance(exc, HTTPException):
        from api.services.adapter_service import _friendly_error

        return _friendly_error(exc)
    return str(exc) or exc.__class__.__name__


def write_recomputed_differences(
    db: Session,
    run: TestRun,
    fmt: str,
    path: Path,
    progress: ExportProgress | None = None,
) -> int:
    snapshot = run.config_snapshot or {}
    request_type = snapshot.get("compare_request_type")
    payload = snapshot.get("request") if isinstance(snapshot.get("request"), dict) else None
    with open_difference_writer(path, fmt, run) as writer:
        if request_type == "sql":
            _write_sql_compare(db, payload or {}, writer)
        elif request_type == "bo_report":
            _write_bo_compare(db, payload or {}, writer)
        elif request_type == "recon_file":
            _write_recon_file_compare(db, payload or {}, writer)
        elif request_type == "multi_file":
            _write_multi_file_compare(db, payload or {}, writer)
        elif request_type == "matrix":
            _write_matrix_compare(db, payload or {}, writer)
        else:
            _write_reconciliation_run(db, run, writer, progress or ExportProgress())
        return writer.row_count


TRIAGE_FIELDS = (
    "accepted", "accepted_by", "accepted_at", "accepted_note",
    "rejected", "rejected_by", "rejected_at", "rejected_note",
)


def _triage_token(value: Any) -> str:
    """One key component rendered so a value read back from a CSV still matches the
    JSON-stored one -- pandas hands back 9.0 where the run stored 9, and rows stored
    before null keys were normalised still hold NaN where a recompute now has None."""
    if isinstance(value, float) and value != value:
        return str(None)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _triage_key(test_name: Any, column_name: Any, key_values: Any) -> str:
    """Identity of a difference row across a recompute: which test it came from,
    which column drifted, and the row key."""
    key = (
        {str(name): _triage_token(value) for name, value in key_values.items()}
        if isinstance(key_values, dict) else {}
    )
    return json.dumps([str(test_name or ""), str(column_name or ""), key], sort_keys=True)


def stored_triage_by_row(run: TestRun) -> dict[str, dict[str, Any]]:
    """Accept/reject decisions from the run's stored details, keyed by row identity.

    The full report rebuilds its rows from a recompute, which knows nothing about
    triage -- without this the download paints every decided row as untouched.
    """
    triage: dict[str, dict[str, Any]] = {}
    for result in run.results:
        for mismatch in result.mismatches:
            if not (mismatch.accepted or mismatch.rejected):
                continue
            key = _triage_key(result.query_name, mismatch.column_name, mismatch.key_values)
            triage[key] = {field: getattr(mismatch, field) for field in TRIAGE_FIELDS}
    return triage


def write_full_html_report(
    db: Session,
    run: TestRun,
    path: Path,
    progress: ExportProgress | None = None,
) -> int:
    """Recompute the run's complete difference set and render it into a single,
    self-contained HTML report at `path` -- no live API calls needed to view the
    whole comparison, unlike the capped report the "Report" view/download produces.
    """
    from api.services.artifact_service import _current_app_timezone
    from api.services.run_report import build_run_report_snapshot
    from etl_framework.reporting.generator import ReportGenerator

    tmp_path = path.with_suffix(".rows.jsonl")
    row_count = write_recomputed_differences(db, run, "json", tmp_path, progress=progress)

    triage = stored_triage_by_row(run)
    rows_by_test: dict[str, list[dict[str, Any]]] = {}
    with tmp_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            key_values = row.get("key_values")
            if isinstance(key_values, str):
                try:
                    key_values = json.loads(key_values)
                except (TypeError, ValueError):
                    key_values = {}
            test_name = row.get("test_name") or ""
            rows_by_test.setdefault(test_name, []).append({
                "column_name": row.get("column_name"),
                "mismatch_type": row.get("mismatch_type"),
                "key_values": key_values,
                # A blank cell is an absent value, and the report renders absence as
                # a NULL marker rather than as an empty panel.
                "source_value": row.get("source_value") or None,
                "target_value": row.get("target_value") or None,
                **triage.get(_triage_key(test_name, row.get("column_name"), key_values), {}),
            })
    tmp_path.unlink(missing_ok=True)

    snapshot = build_run_report_snapshot(run, include_mismatches=False)
    snapshot.rebuilt_at = _utcnow()
    for result in snapshot.results:
        result.mismatches = rows_by_test.get(result.query_name, [])
        result.total_issues_override = sum(
            1 for row in result.mismatches if row["mismatch_type"] not in JOB_NOTE_TYPES
        )

    generator = ReportGenerator(output_dir=str(path.parent), timezone=_current_app_timezone())
    generator.generate(snapshot, filename=path.name)
    return row_count


def _write_sql_compare(db: Session, payload: dict[str, Any], writer: DifferenceWriter) -> None:
    req = SQLCompareRequest(**payload)
    svc = CompareService(db, ConfigRepository(db))
    test_name = req.label_a or "file_a"
    adv = req.advanced
    if req.key_columns and (
        adv.reconciliation_strategy != "in_memory"
        or (adv.auto_stream_rows and (adv.comparison_backend == "pandas" or bool(current_pass_rules())) and adv.sample_frac is None)
    ):
        engine_a, engine_b = svc._sql_engines(req)
        try:
            handled = _write_streaming_differences(
                engine_a, engine_b,
                query=req.query_a, target_query=req.query_b, params=None,
                key_columns=list(req.key_columns), exclude_columns=req.exclude_columns or [],
                options=adv, test_name=test_name, writer=writer, match_case=True, force_disk=False,
            )
            if handled:
                return
        finally:
            engine_a.dispose()
            engine_b.dispose()
    df_a, df_b = svc._load_sql_frames(req)
    _write_tabular_differences(
        df_a,
        df_b,
        key_columns=req.key_columns or [],
        exclude_columns=req.exclude_columns or [],
        options=req.advanced,
        test_name=test_name,
        writer=writer,
    )


def _write_bo_compare(db: Session, payload: dict[str, Any], writer: DifferenceWriter) -> None:
    req = BOCompareRequest(**payload)
    svc = CompareService(db, ConfigRepository(db))
    # This re-pulls the sources from a stored payload to build an export. The
    # bytes were already persisted by the run that produced that payload, so
    # storing them again would duplicate them under a second directory.
    df_a, df_b, pdf_info = svc._load_bo_frames(
        req.source_a,
        req.source_b,
        req.doc_id,
        req.report_id,
        store_responses=False,
        key_columns=req.key_columns,
        exclude_columns=req.exclude_columns,
        rewrap=req.pdf_rewrap,
    )
    key_columns = (
        svc._pdf_key_rules(df_a, df_b, req.key_columns, req.label_a, req.label_b)
        if pdf_info is not None
        else (req.key_columns or [])
    )
    _write_tabular_differences(
        df_a,
        df_b,
        key_columns=key_columns,
        exclude_columns=req.exclude_columns or [],
        options=req.advanced,
        test_name=req.label_a or "bo_comparison",
        writer=writer,
    )


def _write_recon_file_compare(db: Session, payload: dict[str, Any], writer: DifferenceWriter) -> None:
    req = ReconFileCompareRequest(**payload)
    svc = CompareService(db, ConfigRepository(db))
    source_a = svc._load_recon_source(req, "a")
    source_b = svc._load_recon_source(req, "b")
    if isinstance(source_a, pd.DataFrame) and isinstance(source_b, pd.DataFrame):
        _write_tabular_differences(
            source_a,
            source_b,
            key_columns=req.key_columns or [],
            exclude_columns=req.exclude_columns or [],
            options=req.advanced,
            test_name=req.label_a or "file_a",
            writer=writer,
        )
        return
    if isinstance(source_a, dict) and isinstance(source_b, dict):
        for test_name in sorted(set(source_a) | set(source_b)):
            left = source_a.get(test_name, {})
            right = source_b.get(test_name, {})
            for metric in ("status", "source_row_count", "target_row_count", "total_issues"):
                if left.get(metric) != right.get(metric):
                    writer.write({
                        "test_name": test_name,
                        "key_values": {"test_name": test_name},
                        "column_name": metric,
                        "source_value": left.get(metric),
                        "target_value": right.get(metric),
                        "mismatch_type": "stat_diff",
                    })
        return
    raise RuntimeError("Both recompute sources must resolve to the same type")


def _write_multi_file_compare(db: Session, payload: dict[str, Any], writer: DifferenceWriter) -> None:
    """Recompute an ad-hoc (no saved job) multi-file compare and stream ALL
    differences to ``writer`` -- uncapped, unlike the persisted MismatchDetail
    rows the inline report shows. Mirrors ``CompareService.run_multi_file_compare``
    (discover -> pair -> reconcile every pair), tagging each row with its
    ``__pair__`` key exactly as the live path did, so a downstream full report /
    differences export shows the same rows the run originally found.

    Without this branch, ``write_recomputed_differences`` fell through to
    ``_write_reconciliation_run``, which only recomputes SAVED reconciliation
    jobs -- an ad-hoc ``multi_file`` run has no ``SavedJob``, so zero rows were
    written and "Load all", the full-differences export, and the full HTML
    report all came back empty once the run exceeded the inline row cap.
    """
    from api.schemas import MultiFileCompareRequest
    from api.services.multi_file_remote import RemoteFileSourceSession

    req = MultiFileCompareRequest(**payload)
    spec = FileMappingSpec.from_params({"file_mapping": req.file_mapping})
    if spec.source.kind != "local" or spec.target.kind != "local":
        raise RuntimeError("Ad-hoc multi-file compare only supports 'local' source/target kinds.")
    test_name = req.label_a or "multi_file_compare"

    with RemoteFileSourceSession(db) as session:
        source_files = session.discover(spec.source)
        target_files = session.discover(spec.target)

        if spec.strategy == "automated":
            source_frames = {f.path: session.read_file(f, spec.source) for f in source_files}
            target_frames = {f.path: session.read_file(f, spec.target) for f in target_files}
            mapping, _ = pair_files_automated(
                source_files, source_frames, target_files, target_frames, spec.automated,
            )
        else:
            mapping = pair_files(source_files, target_files, spec.match_on)

        for pair in mapping.pairs:
            source_df = pd.concat(
                [session.read_file(f, spec.source) for f in pair.source.files],
                ignore_index=True,
            )
            target_df = pd.concat(
                [session.read_file(f, spec.target) for f in pair.target.files],
                ignore_index=True,
            )
            source_df, target_df, resolved_keys = resolve_key_columns(
                source_df, target_df, req.key_columns or [], req.exclude_columns or [],
            )
            pair_key = dict(zip(mapping.match_on, pair.key)) if mapping.match_on else {
                "source_file": pair.source.files[0].file_name if pair.source.files else None,
                "target_file": pair.target.files[0].file_name if pair.target.files else None,
            }
            pair_writer = _PairKeyDifferenceWriter(writer, pair_key)
            _write_tabular_differences(
                source_df,
                target_df,
                key_columns=resolved_keys,
                exclude_columns=req.exclude_columns or [],
                options=req.advanced,
                test_name=test_name,
                writer=pair_writer,
            )


def _write_matrix_compare(db: Session, payload: dict[str, Any], writer: DifferenceWriter) -> None:
    req = MatrixCompareRequest(**payload)
    df_a, df_b = CompareService(db, ConfigRepository(db))._load_matrix_frames(req)
    options = req.to_advanced_options(list(set(df_a.columns).union(set(df_b.columns))))
    _write_tabular_differences(
        df_a,
        df_b,
        key_columns=req.key_columns or [],
        exclude_columns=req.exclude_columns or [],
        options=options,
        test_name=req.label_a or "matrix_comparison",
        writer=writer,
    )


def _write_compare_job(
    db: Session,
    job: JobDefinition,
    writer: DifferenceWriter,
    settings: RunSettings | None = None,
) -> bool:
    """Recompute a job saved via the Compare tab's "Save as Job" button
    (job_type == 'compare') from its own params, the same way a
    'compare_request_type'-tagged ad-hoc run does. Job-executed compare runs
    never get that snapshot key set (only the ad-hoc /api/compare/* endpoints
    do), so without this the caller's job_type == 'reconciliation' filter
    would silently drop the job and export zero rows for it.

    Returns False when the job has no tabular difference set to rebuild.
    """
    params = job.params or {}
    compare_type = params.get("compare_type")
    payload = dict(params.get("request") or {})
    svc = CompareService(db, ConfigRepository(db))
    use_live = settings.use_live_connections if settings is not None else True
    pdf_key_columns: list[str] | None = None
    if compare_type == "bo":
        req = BOCompareRequest(**payload)
        if not use_live and any(
            source.source_type in ("live", "api")
            for source in (req.source_a, req.source_b)
        ):
            raise ValueError(
                "compare jobs with live or API sources require live connections to be enabled"
            )
        df_a, df_b, pdf_info = svc._load_bo_frames(
            req.source_a,
            req.source_b,
            req.doc_id,
            req.report_id,
            store_responses=False,
            key_columns=req.key_columns,
            exclude_columns=req.exclude_columns,
            rewrap=req.pdf_rewrap,
        )
        if pdf_info is not None:
            pdf_key_columns = svc._pdf_key_rules(
                df_a,
                df_b,
                req.key_columns,
                req.label_a,
                req.label_b,
            )
        options = req.advanced
    elif compare_type == "recon_file":
        req = ReconFileCompareRequest(**payload)
        source_a = svc._load_recon_source(req, "a")
        source_b = svc._load_recon_source(req, "b")
        if not (isinstance(source_a, pd.DataFrame) and isinstance(source_b, pd.DataFrame)):
            # Report-shaped (HTML/stored-run stats) sources compare test-by-test,
            # not row-by-row -- there is no tabular difference set to add here.
            return False
        df_a, df_b = source_a, source_b
        options = req.advanced
    elif compare_type == "matrix":
        req = MatrixCompareRequest(**payload)
        if not use_live and any(
            source.source_type != "file"
            for source in (req.source_a, req.source_b)
        ):
            raise ValueError(
                "compare jobs with live or API sources require live connections to be enabled"
            )
        df_a, df_b = svc._load_matrix_frames(req)
        options = req.to_advanced_options(list(set(df_a.columns).union(set(df_b.columns))))
    elif compare_type == "sql":
        req = SQLCompareRequest(**payload)
        if not use_live:
            raise ValueError("compare jobs with SQL sources require live connections to be enabled")
        adv = req.advanced
        if req.key_columns and (
            adv.reconciliation_strategy != "in_memory"
            or (adv.auto_stream_rows and (adv.comparison_backend == "pandas" or bool(current_pass_rules())) and adv.sample_frac is None)
        ):
            engine_a, engine_b = svc._sql_engines(req)
            try:
                if _write_streaming_differences(
                    engine_a, engine_b,
                    query=req.query_a, target_query=req.query_b, params=None,
                    key_columns=list(req.key_columns), exclude_columns=req.exclude_columns or [],
                    options=adv, test_name=job.name, writer=writer, match_case=True, force_disk=False,
                ):
                    return True
            finally:
                engine_a.dispose()
                engine_b.dispose()
        df_a, df_b = svc._load_sql_frames(req)
        options = req.advanced
    else:
        return False
    _write_tabular_differences(
        df_a,
        df_b,
        key_columns=pdf_key_columns if pdf_key_columns is not None else (req.key_columns or []),
        exclude_columns=req.exclude_columns or [],
        options=options,
        test_name=job.name,
        writer=writer,
    )
    return True


def _write_reconciliation_run(
    db: Session,
    run: TestRun,
    writer: DifferenceWriter,
    progress: ExportProgress,
) -> None:
    snapshot = run.config_snapshot or {}
    job_names = [
        item.get("job_name") if isinstance(item, dict) else str(item)
        for item in snapshot.get("job_sequence") or [result.query_name for result in run.results]
    ]
    settings_data = snapshot.get("run_settings") or {}
    settings = RunSettings(**settings_data) if isinstance(settings_data, dict) else RunSettings()
    executor = RunExecutor(
        db=db,
        run_id=f"export-{run.run_id}",
        source_env=run.source_env or "source",
        target_env=run.target_env or "target",
        job_sequence=[],
        run_settings=settings,
        config_snapshot=snapshot,
    )
    results_by_job = {result.query_name: result for result in run.results}
    # A job that errored found no differences, so running it now could only report
    # rows the run never did.
    errored_jobs = {result.query_name for result in run.results if result.status == "ERROR"}
    for result in run.results:
        if result.status == "ERROR":
            _write_job_error(result, writer)

    def needs_rebuild(job_name: str) -> bool:
        if job_name in errored_jobs:
            return False
        result = results_by_job.get(job_name)
        # The run found nothing in a job with no issues. Querying again costs time
        # on every source and can only add rows from data that drifted since.
        return result is None or bool(result.total_issues)

    to_rebuild = [job_name for job_name in job_names if needs_rebuild(job_name)]
    progress.set_jobs(to_rebuild)
    for job_name in to_rebuild:
        result = results_by_job.get(job_name)
        progress.start(job_name)
        rows_before = writer.row_count
        try:
            _rebuild_job(db, job_name, result, executor, settings, snapshot, writer)
        except Exception as exc:
            logger.warning("Could not rebuild job '%s' for an export", job_name, exc_info=True)
            db.rollback()
            _record_rebuild_failure(db, job_name, result, exc, writer.row_count - rows_before, writer, progress)
            continue
        progress.finish(job_name, writer.row_count - rows_before)


def _rebuild_job(
    db: Session,
    job_name: str,
    result: TestResult | None,
    executor: RunExecutor,
    settings: RunSettings,
    snapshot: dict[str, Any],
    writer: DifferenceWriter,
) -> None:
    saved = db.query(SavedJob).filter(SavedJob.name == job_name).first()
    if saved is None or saved.job_type not in ("compare", "reconciliation"):
        _write_stored_rows_for_unrebuilt_job(db, result, writer)
        return
    # The same values the run itself used, so the rebuild reads the same data.
    job = substitute_in_job(executor._job_to_definition(saved), snapshot.get("variables") or {})
    # The rules as the run applied them; they may have changed since.
    rules = rules_from_summary(result.mismatch_summary if result is not None else None)
    with use_pass_rules(rules):
        _rebuild_job_rows(db, job, result, executor, settings, snapshot, writer)


def _rebuild_job_rows(
    db: Session,
    job: JobDefinition,
    result: TestResult | None,
    executor: RunExecutor,
    settings: RunSettings,
    snapshot: dict[str, Any],
    writer: DifferenceWriter,
) -> None:
    if job.job_type == "compare":
        if not _write_compare_job(db, job, writer, settings=settings):
            _write_stored_rows_for_unrebuilt_job(db, result, writer)
        return
    if job.params.get("source_mode") == "bo_live":
        _write_stored_rows_for_unrebuilt_job(db, result, writer)
        return
    if job.params.get("source_mode") == "multi_file":
        _write_multi_file_reconciliation_job(db, job, settings, writer, snapshot)
        return
    src_engine, tgt_engine = executor._build_engines(job)
    key_columns = job.key_columns or settings.key_columns
    exclude_columns = job.exclude_columns or settings.exclude_columns
    force_disk = bool(
        result is not None
        and ((result.mismatch_summary or {}).get("execution") or {}).get("automatic")
    )
    if key_columns and (
        force_disk
        or settings.reconciliation_strategy != "in_memory"
        or (settings.auto_stream_rows and (settings.comparison_backend == "pandas" or bool(current_pass_rules())))
    ):
        if _write_streaming_differences(
            src_engine, tgt_engine,
            query=job.query, target_query=job.query, params=job.params,
            key_columns=list(key_columns), exclude_columns=list(exclude_columns or []),
            options=settings, test_name=job.name, writer=writer, match_case=False, force_disk=force_disk,
        ):
            return
    df_a = src_engine.execute_query(job.query, job.params)
    df_b = tgt_engine.execute_query(job.query, job.params)
    _write_tabular_differences(
        df_a,
        df_b,
        key_columns=key_columns,
        exclude_columns=exclude_columns,
        options=settings,
        test_name=job.name,
        writer=writer,
    )


def _record_rebuild_failure(
    db: Session,
    job_name: str,
    result: TestResult | None,
    exc: Exception,
    rows_written: int,
    writer: DifferenceWriter,
    progress: ExportProgress,
) -> None:
    """Keep what the failed job can still show. Rows it already wrote stand, as a
    later file pair can fail after earlier ones; adding its stored rows to them
    would list the same differences twice."""
    reason = _friendly_export_error(exc)[:REBUILD_ERROR_MAX_CHARS]
    if rows_written:
        rows = rows_written
        message = f"Could not finish rebuilding this job: {reason} Kept the {rows_written} rows written before it failed."
    else:
        rows = _write_stored_result_rows(db, result, writer) if result is not None else 0
        total = result.total_issues if result is not None else 0
        message = f"Could not rebuild this job: {reason} Showing {rows} of {total} differences stored by the run."
    _write_job_note(writer, job_name, EXPORT_INCOMPLETE_TYPE, message)
    progress.fail(job_name, reason, rows=rows)


def _write_multi_file_reconciliation_job(
    db: Session,
    job,
    settings: RunSettings,
    writer: DifferenceWriter,
    config_snapshot: dict[str, Any] | None = None,  # no longer used for RemoteFileSourceSession -- credentials now resolve via `db`; kept for now, cleanup TBD
) -> None:
    from api.services.multi_file_remote import RemoteFileSourceSession

    spec = FileMappingSpec.from_params(job.params)
    # Discover, filter, read and profile exactly as RunExecutor's multi-file case
    # does, or the export lists differences the run never compared.
    profile = ComparisonProfile.from_params(job.params)
    read_options = profile.read_options() if profile is not None else None

    # This function iterates pairs sequentially (no parallelism, unlike
    # RunExecutor's live-execution path), so a single session can safely be
    # reused across discovery and every pair's file reads -- one S3/SFTP
    # connection per (kind, credentials_ref) for this whole job, not one per
    # file or per pair.
    with RemoteFileSourceSession(db) as session:
        def _discover(side_spec):
            return apply_filters(session.discover(side_spec, recursive=side_spec.recursive), spec.filters)

        if spec.source.readiness is not None:
            source_files = wait_for_ready_files(lambda: _discover(spec.source), spec.source.readiness)
        else:
            source_files = _discover(spec.source)

        if spec.target.readiness is not None:
            target_files = wait_for_ready_files(lambda: _discover(spec.target), spec.target.readiness)
        else:
            target_files = _discover(spec.target)

        if spec.strategy == "automated":
            source_frames = {f.path: session.read_file(f, spec.source, read_options) for f in source_files}
            target_frames = {f.path: session.read_file(f, spec.target, read_options) for f in target_files}
            mapping, _ = pair_files_automated(source_files, source_frames, target_files, target_frames, spec.automated)
        else:
            mapping = pair_files(source_files, target_files, spec.match_on)

        if mapping.unmatched_sources or mapping.unmatched_targets:
            if spec.unmatched_policy == "fail":
                raise ValueError(
                    f"multi_file reconciliation for '{job.name}' has "
                    f"{len(mapping.unmatched_sources)} unmatched source group(s) and "
                    f"{len(mapping.unmatched_targets)} unmatched target group(s)"
                )
            if spec.unmatched_policy == "warn":
                logger.warning(
                    "multi_file reconciliation for '%s' proceeding with %d unmatched "
                    "source group(s) and %d unmatched target group(s)",
                    job.name, len(mapping.unmatched_sources), len(mapping.unmatched_targets),
                )
        if not mapping.pairs:
            raise ValueError(f"multi_file reconciliation for '{job.name}' matched zero file pairs")

        for pair in mapping.pairs:
            source_df = pd.concat(
                [session.read_file(f, spec.source, read_options) for f in pair.source.files],
                ignore_index=True,
            )
            target_df = pd.concat(
                [session.read_file(f, spec.target, read_options) for f in pair.target.files],
                ignore_index=True,
            )
            if profile is not None:
                source_df, target_df, _ = apply_profile(
                    source_df, target_df, profile, job.key_columns or settings.key_columns or [],
                )
            source_df, target_df, resolved_keys = resolve_key_columns(
                source_df,
                target_df,
                job.key_columns or settings.key_columns,
                job.exclude_columns or settings.exclude_columns,
            )
            pair_key = dict(zip(mapping.match_on, pair.key)) if mapping.match_on else {
                "source_file": pair.source.files[0].file_name if pair.source.files else None,
                "target_file": pair.target.files[0].file_name if pair.target.files else None,
            }
            pair_writer = _PairKeyDifferenceWriter(writer, pair_key)
            _write_tabular_differences(
                source_df,
                target_df,
                key_columns=resolved_keys,
                exclude_columns=job.exclude_columns or settings.exclude_columns,
                options=settings,
                test_name=job.name,
                writer=pair_writer,
            )


class _PairKeyDifferenceWriter:
    def __init__(self, writer: DifferenceWriter, pair_key: dict[str, Any]) -> None:
        self._writer = writer
        self._pair_key = pair_key

    def write(self, row: dict[str, Any]) -> None:
        key_values = row.get("key_values") if isinstance(row.get("key_values"), dict) else {}
        self._writer.write({**row, "key_values": {**key_values, "__pair__": self._pair_key}})


def _read_file_path(path: str) -> pd.DataFrame:
    return read_tabular(path=path)


def _write_streaming_differences(
    src_engine,
    tgt_engine,
    *,
    query: str,
    target_query: str | None,
    params: dict[str, Any] | None,
    key_columns: list[str],
    exclude_columns: list[str],
    options: Any,
    test_name: str,
    writer: DifferenceWriter,
    match_case: bool,
    force_disk: bool,
) -> bool:
    """Stream uncapped mismatches through LargeTableReconciler when the job ran
    on disk or exceeds ``auto_stream_rows`` / byte limit. Returns False when the
    caller should fall back to in-memory loading."""
    from etl_framework.reconciliation.engine import ReconciliationEngine
    from etl_framework.reconciliation.large_table import LargeTableReconciler

    if not key_columns:
        return False

    strategy = getattr(options, "reconciliation_strategy", "in_memory") or "in_memory"
    auto_stream_rows = int(getattr(options, "auto_stream_rows", 0) or 0)
    tolerance = getattr(options, "float_tolerance", None)
    reconciler = ReconciliationEngine(
        src_engine, tgt_engine,
        key_columns=list(key_columns),
        exclude_columns=list(exclude_columns or []),
        float_tolerance=1e-9 if tolerance is None else float(tolerance),  # 0 means exact
        null_equals_null=bool(getattr(options, "null_equals_null", True)),
        mismatch_row_limit=sys.maxsize,
        column_tolerances=getattr(options, "column_tolerances", None) or None,
        datetime_tolerance_seconds=float(getattr(options, "datetime_tolerance_seconds", 0.0) or 0.0),
        case_insensitive_columns=getattr(options, "case_insensitive_columns", None) or None,
        whitespace_normalize_columns=getattr(options, "whitespace_normalize_columns", None) or None,
        strategy=strategy,
        pushdown_buckets=int(getattr(options, "pushdown_buckets", 16384) or 16384),
        stream_batch_size=int(getattr(options, "stream_batch_size", 100_000) or 100_000),
        duckdb_memory_limit=getattr(options, "duckdb_memory_limit", None) or None,
        pass_rules=current_pass_rules(),
        auto_stream_rows=auto_stream_rows or (1 if force_disk else 0),
    )

    def _emit(mismatch) -> None:
        writer.write({
            "test_name": test_name,
            "key_values": mismatch.key_values,
            "column_name": mismatch.column_name,
            "source_value": mismatch.source_value,
            "target_value": mismatch.target_value,
            "mismatch_type": mismatch.mismatch_type,
            "delta": mismatch.delta,
            "relative_delta": mismatch.relative_delta,
        })

    # A run that switched to disk by itself pairs blank keys and keeps text apart
    # from numbers, as in memory. Only ``sides`` below does the same.
    if strategy != "in_memory":
        for mismatch in LargeTableReconciler(reconciler, match_case=match_case).stream_mismatches(
            query, test_name, params, target_query=target_query,
        ):
            _emit(mismatch)
        return True

    if not any(hasattr(e, "iter_query_batches") for e in (src_engine, tgt_engine)):
        return False

    from etl_framework.reconciliation.read_ahead import can_read_in_parallel, probe_pair

    with reconciler.read_ahead(src_engine, query, params) as side_a, \
            reconciler.read_ahead(tgt_engine, target_query or query, params) as side_b:
        reason = probe_pair(side_a, side_b, allow_parallel=can_read_in_parallel(src_engine, tgt_engine))
        if reason is not None:
            for mismatch in LargeTableReconciler(
                reconciler, sides=(side_a, side_b), match_case=match_case,
            ).stream_mismatches(query, test_name, params, target_query=target_query):
                _emit(mismatch)
            return True
        df_a, df_b = side_a.frame(), side_b.frame()
        if match_case:
            from api.services.compare_service import _align_frames
            df_a, df_b = _align_frames(df_a, df_b, key_columns)
    _write_tabular_differences(
        df_a, df_b,
        key_columns=key_columns,
        exclude_columns=exclude_columns,
        options=options,
        test_name=test_name,
        writer=writer,
    )
    return True


def _write_tabular_differences(
    df_source: pd.DataFrame,
    df_target: pd.DataFrame,
    key_columns: list[str],
    exclude_columns: list[str],
    options: Any,
    test_name: str,
    writer: DifferenceWriter,
) -> None:
    key_columns = list(key_columns or [])
    if not key_columns:
        try:
            key_columns = CompareService._infer_key_columns(df_source, df_target)
        except HTTPException:
            df_source, df_target = CompareService._sort_for_positional_compare(
                df_source,
                df_target,
                exclude_columns or [],
            )
            df_source = df_source.copy()
            df_target = df_target.copy()
            df_source.insert(0, "__row__", range(1, len(df_source) + 1))
            df_target.insert(0, "__row__", range(1, len(df_target) + 1))
            key_columns = ["__row__"]
    CompareService._validate_key_columns(df_source, df_target, key_columns)

    normalizer = TypeNormalizer()
    df_source = normalizer.normalize(df_source)
    df_target = normalizer.normalize(df_target)
    df_source, df_target = _preprocess(df_source, df_target, options)

    excluded = {_column_key(col) for col in (exclude_columns or [])}
    common_columns = [
        col for col in df_source.columns
        if col in df_target.columns and _column_key(col) not in excluded
    ]
    for key in key_columns:
        if key not in common_columns:
            common_columns.insert(0, key)
    df_source = df_source[common_columns]
    df_target = df_target[common_columns]

    rules = current_pass_rules()
    if rules:
        _write_rule_differences(df_source, df_target, key_columns, rules, options, test_name, writer)
        return

    merged = pd.merge(
        df_source,
        df_target,
        on=key_columns,
        how="outer",
        indicator=True,
        suffixes=("_src", "_tgt"),
    )
    for _, row in merged[merged["_merge"] == "left_only"].iterrows():
        writer.write({
            "test_name": test_name,
            "key_values": {key: row.get(key) for key in key_columns},
            "column_name": "<row>",
            "source_value": "present",
            "target_value": "missing",
            "mismatch_type": "missing_in_target",
        })
    for _, row in merged[merged["_merge"] == "right_only"].iterrows():
        writer.write({
            "test_name": test_name,
            "key_values": {key: row.get(key) for key in key_columns},
            "column_name": "<row>",
            "source_value": "missing",
            "target_value": "present",
            "mismatch_type": "missing_in_source",
        })

    both = merged[merged["_merge"] == "both"]
    for col in [c for c in df_source.columns if c not in key_columns]:
        src_col = f"{col}_src" if f"{col}_src" in both.columns else col
        tgt_col = f"{col}_tgt" if f"{col}_tgt" in both.columns else col
        if src_col not in both.columns or tgt_col not in both.columns:
            continue
        mismatch_mask = _value_mismatch_mask(
            both,
            src_col,
            tgt_col,
            df_source[col],
            options,
            str(col),
        )
        for _, row in both.loc[mismatch_mask].iterrows():
            sv = row[src_col]
            tv = row[tgt_col]
            delta, relative_delta = numeric_delta(sv, tv)
            writer.write({
                "test_name": test_name,
                "key_values": {key: row.get(key) for key in key_columns},
                "column_name": col,
                "source_value": sv,
                "target_value": tv,
                "mismatch_type": "value_diff",
                "delta": delta,
                "relative_delta": relative_delta,
            })


def _write_rule_differences(
    df_source: pd.DataFrame,
    df_target: pd.DataFrame,
    key_columns: list[str],
    rules: ActiveRules,
    options: Any,
    test_name: str,
    writer: DifferenceWriter,
) -> None:
    """The differences a run with pass rules reported, without its row limit."""
    result = RuleBackend(
        list(key_columns), rules, null_safe_keys=True,
        float_tolerance=float(getattr(options, "float_tolerance", 1e-9) or 1e-9),
        null_equals_null=bool(getattr(options, "null_equals_null", True)),
        mismatch_row_limit=sys.maxsize,
        column_tolerances=getattr(options, "column_tolerances", None) or {},
        datetime_tolerance_seconds=float(getattr(options, "datetime_tolerance_seconds", 0.0) or 0.0),
    ).compare_with_counts(df_source, df_target)
    for mismatch in result.mismatches:
        writer.write({
            "test_name": test_name,
            "key_values": mismatch.key_values,
            "column_name": mismatch.column_name,
            "source_value": mismatch.source_value,
            "target_value": mismatch.target_value,
            "mismatch_type": mismatch.mismatch_type,
            "delta": mismatch.delta,
            "relative_delta": mismatch.relative_delta,
        })


def _preprocess(
    df_source: pd.DataFrame,
    df_target: pd.DataFrame,
    options: Any,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    return (
        normalize_string_columns(
            df_source,
            getattr(options, "case_insensitive_columns", []) or [],
            getattr(options, "whitespace_normalize_columns", []) or [],
        ),
        normalize_string_columns(
            df_target,
            getattr(options, "case_insensitive_columns", []) or [],
            getattr(options, "whitespace_normalize_columns", []) or [],
        ),
    )


def _value_mismatch_mask(
    both: pd.DataFrame,
    src_col: str,
    tgt_col: str,
    source_series: pd.Series,
    options: Any,
    column_name: str,
) -> pd.Series:
    null_equals_null = bool(getattr(options, "null_equals_null", True))
    float_tol = float(getattr(options, "float_tolerance", 1e-9) or 1e-9)
    column_tolerances = getattr(options, "column_tolerances", None) or {}
    tol = float(column_tolerances.get(column_name, float_tol))
    datetime_tolerance_seconds = float(getattr(options, "datetime_tolerance_seconds", 0.0) or 0.0)
    return value_mismatch_mask(
        both,
        src_col,
        tgt_col,
        source_series,
        null_equals_null=null_equals_null,
        float_tolerance=float_tol,
        column_tolerance=tol,
        datetime_tolerance_seconds=datetime_tolerance_seconds,
    )


