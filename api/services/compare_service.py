from __future__ import annotations
import io
import logging
import base64
import os
import re
import time
from datetime import date, datetime, timezone
from decimal import Context, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Sequence

import duckdb
import numpy as np
import pandas as pd
from fastapi import HTTPException
from sqlalchemy.orm import Session

from api.schemas import (
    BOCompareRequest, BOPdfPreviewRequest, ReconFileCompareRequest, SQLCompareRequest,
    ColumnStatsRequest, ColumnStatsOut, ColumnStatsDiffOut,
    MismatchDiffRequest, MismatchDiffOut, MismatchRecordOut,
    AdvancedCompareOptions, MultiFileCompareRequest, MatrixCompareRequest,
    SourceConfig,
)
from api.services.api_artifact import (
    adhoc_artifact_dir,
    build_api_response_sink,
    run_artifact_dir,
)
from api.services.file_source import read_tabular, resolve_allowed_path
from api.services.frame_engine import FrameEngine
from api.services.run_data_artifact import TABULAR_EXTS as _TABULAR_EXTS, load_row_diffable_frame
from etl_framework.bo_layout import (
    PdfReadError,
    PdfReadOptions,
    PdfSourceInfo,
    align_pdf_frames,
    preview_pdf_report,
    read_pdf_report,
)
from etl_framework.bo_layout.align import align_column_case as _align_column_case
from etl_framework.reconciliation.chunker import load_in_chunks
from etl_framework.reconciliation.data_sources import extract_data_source
from etl_framework.reconciliation.engine import ReconciliationEngine
from etl_framework.reconciliation.read_ahead import can_read_in_parallel, probe_pair, read_pair
from etl_framework.repository.models import TestResult
from etl_framework.repository.repository import ConfigRepository, RunRepository
from etl_framework.reporting.metrics import MetricsWriter
from etl_framework.runner.state import TestStatus


def _load_in_chunks(
    db_engine: "DBEngine",
    query: str,
    key_cols: list[str],
    chunk_size: int,
) -> pd.DataFrame:
    return load_in_chunks(db_engine, query, key_cols, chunk_size)

logger = logging.getLogger("api.services.compare_service")

_SENTINEL_QUERY = "__file_source__"
_BARE_TABLE_NAME = re.compile(r"[A-Za-z_][\w$#]*(\.[A-Za-z_][\w$#]*)*")
_BQ_BARE_TABLE_NAME = re.compile(r"[A-Za-z_][\w$-]*(?:\.[A-Za-z_][\w$-]*)*")
MATRIX_MAX_ROWS = 1_000_000


def _expand_bare_table_query(query_or_table: str, *, backtick_quote: bool = False) -> str:
    """Convert a bare table name into ``SELECT * FROM ...`` while leaving SQL queries untouched."""
    stripped = str(query_or_table).strip()
    if stripped.upper() not in ("SELECT", "WITH"):
        candidate = stripped.strip("`") if backtick_quote else stripped
        pattern = _BQ_BARE_TABLE_NAME if backtick_quote else _BARE_TABLE_NAME
        if candidate and pattern.fullmatch(candidate):
            return f"SELECT * FROM `{candidate}`" if backtick_quote else f"SELECT * FROM {candidate}"
    return stripped


def _coerce_athena_cell(value: Any, raw_type: str | None) -> Any:
    """Convert an Athena VarCharValue cell to a Python scalar using ColumnInfo.Type."""
    if value is None or not isinstance(value, str):
        return value
    if not raw_type:
        return value
    base = raw_type.strip().lower().split("(", 1)[0].strip()
    if base in ("", "varchar", "string", "char"):
        return value
    text_val = value.strip()
    if text_val == "":
        return None
    try:
        if base in ("integer", "int", "bigint", "smallint", "tinyint"):
            return int(text_val)
        if base in ("decimal", "numeric"):
            return Decimal(text_val)
        if base in ("double", "float", "real"):
            return float(text_val)
        if base == "date":
            return date.fromisoformat(text_val)
        if base in ("timestamp", "timestamp with time zone"):
            return pd.Timestamp(text_val).to_pydatetime()
        if base in ("boolean", "bool"):
            lowered = text_val.lower()
            if lowered in ("true", "1", "t"):
                return True
            if lowered in ("false", "0", "f"):
                return False
    except (ValueError, InvalidOperation):
        return value
    return value


def _coerce_athena_rows(rows: list[dict[str, Any]], column_types: dict[str, str]) -> list[dict[str, Any]]:
    if not column_types or not rows:
        return rows
    return [
        {col: _coerce_athena_cell(val, column_types.get(col)) for col, val in row.items()}
        for row in rows
    ]


def _coerce_bigquery_cell(value: Any, raw_type: str | None) -> Any:
    """Restore DATE/DATETIME/TIMESTAMP/NUMERIC values serialized by BigQueryRunner.json_safe."""
    if value is None or not raw_type:
        return value
    upper = raw_type.strip().upper()
    try:
        if upper == "DATE" and isinstance(value, str):
            return date.fromisoformat(value.strip())
        if upper in ("DATETIME", "TIMESTAMP") and isinstance(value, str):
            return pd.Timestamp(value.strip()).to_pydatetime()
        if upper in ("NUMERIC", "BIGNUMERIC", "DECIMAL", "BIGDECIMAL") and isinstance(value, (str, int, float)) and not isinstance(value, bool):
            return Decimal(str(value))
    except (ValueError, InvalidOperation):
        return value
    return value


def _coerce_bigquery_rows(rows: list[dict[str, Any]], column_types: dict[str, str]) -> list[dict[str, Any]]:
    if not column_types or not rows:
        return rows
    return [
        {col: _coerce_bigquery_cell(val, column_types.get(col)) for col, val in row.items()}
        for row in rows
    ]


def _rows_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """``pd.DataFrame(rows)``, which turns whole numbers with a blank among them
    into floats, without the rounding that does to long ones."""
    df = pd.DataFrame(rows)
    for col in df.columns:
        if not (pd.api.types.is_float_dtype(df[col]) and (df[col].abs() >= 2**53).any()):
            continue
        values = [row.get(col) for row in rows]
        if all(v is None or isinstance(v, int) for v in values):
            df[col] = pd.array(values, dtype="Int64")
    return df


_MAX_DECIMAL = Context(prec=200)  # an Oracle NUMBER has up to 126 digits before its point


def _is_exact_number(series: pd.Series) -> bool:
    return pd.api.types.is_integer_dtype(series) or (
        pd.api.types.is_object_dtype(series) and pd.api.types.infer_dtype(series, skipna=True) == "decimal"
    )


def _rounds_as_float(series: pd.Series, tolerance: float) -> bool:
    """Would a float lose more of some value than ``tolerance`` forgives?"""
    values = series.dropna()
    floats = values.astype("float64").to_numpy()
    risky = np.isfinite(floats) & (np.spacing(np.abs(floats)) > tolerance)
    limit = Decimal(tolerance) / 2
    return any(
        abs(_MAX_DECIMAL.subtract(Decimal(repr(float(f))), v if isinstance(v, Decimal) else Decimal(int(v)))) > limit
        for f, v in zip(floats[risky], values[risky])
    )


def _keep_long_decimals_exact(
    df_a: pd.DataFrame, df_b: pd.DataFrame, numeric_tolerance: float,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Comparison reads decimals as floats, which hold about 16 digits. Where
    that would hide a difference, give both sides the same exact text instead.

    Not with a tolerance of the user's own: text cannot be nearly equal. The
    built-in one is kept by rounding to its nine places.
    """
    if numeric_tolerance > 0 or not (df_a.columns.is_unique and df_b.columns.is_unique):
        return df_a, df_b
    step = Decimal("1e-9")

    def text(value: Any) -> str | None:
        if pd.isna(value):
            return None
        exact = value if isinstance(value, Decimal) else Decimal(int(value))
        if not exact.is_finite():
            return str(exact)
        exact = _MAX_DECIMAL.normalize(_MAX_DECIMAL.quantize(exact, step))
        return format(exact or Decimal(0), "f")  # "or": no "-0"

    exact_a, exact_b = df_a.copy(deep=False), df_b.copy(deep=False)
    for col in df_a.columns.intersection(df_b.columns):
        a, b = df_a[col], df_b[col]
        if not (_is_exact_number(a) and _is_exact_number(b)):
            continue
        if pd.api.types.is_integer_dtype(a) and pd.api.types.is_integer_dtype(b):
            continue  # compared as whole numbers
        if _rounds_as_float(a, float(step)) or _rounds_as_float(b, float(step)):
            exact_a[col] = pd.Series([text(v) for v in a], index=a.index, dtype=object)
            exact_b[col] = pd.Series([text(v) for v in b], index=b.index, dtype=object)
    return exact_a, exact_b


_DEFAULT_PDF_PREVIEW_TIMEOUT_S = 60


def _is_pdf_source(src: Any) -> bool:
    return getattr(src, "is_pdf", False) is True


def _pdf_preview_timeout_s() -> int:
    raw = os.environ.get("ATOM_PDF_PREVIEW_TIMEOUT_SECONDS")
    if raw is None:
        return _DEFAULT_PDF_PREVIEW_TIMEOUT_S
    try:
        return max(1, int(raw))
    except ValueError:
        return _DEFAULT_PDF_PREVIEW_TIMEOUT_S


def _pdf_error_to_http(exc: PdfReadError, side: str | None = None) -> HTTPException:
    if exc.code == "busy":
        return HTTPException(status_code=503, detail="PDF reader busy")
    detail: dict[str, Any] = {"message": exc.message, "code": exc.code, "tables": exc.tables}
    if side is not None:
        # Lets the UI route a table list to the PDF it came from.
        detail["side"] = side
    return HTTPException(status_code=422, detail=detail)


def _column_is_usable_key(df: pd.DataFrame, col: Any) -> bool:
    """True when every value of ``df[col]`` is present, non-blank and unique."""
    seen: set[Any] = set()
    for val in df[col].tolist():
        if pd.isna(val) or (isinstance(val, str) and val.strip() == ""):
            return False
        try:
            if val in seen:
                return False
            seen.add(val)
        except TypeError:
            return False
    return True


def _suggest_pdf_key(df: pd.DataFrame, df_other: pd.DataFrame | None = None) -> str | None:
    """Return the first column that is non-empty and unique in ``df`` and, when
    given, also present, non-empty and unique in ``df_other``; else None."""
    if len(df) == 0:
        return None
    for col in df.columns:
        if not _column_is_usable_key(df, col):
            continue
        if df_other is not None and (
            col not in df_other.columns or not _column_is_usable_key(df_other, col)
        ):
            continue
        return str(col)
    return None


def _collapse_ws(value: str) -> str:
    return " ".join(value.split())


def _recon_kind_label(is_dataframe: bool) -> str:
    """Human-readable name for what a recon source loaded as, for error details."""
    return "a tabular file" if is_dataframe else "an HTML report or stored run"


def _compare_report_stats(
    stats_a: dict[str, dict],
    stats_b: dict[str, dict],
    label_a: str | None,
    label_b: str | None,
) -> list[tuple["ReconciliationResult", list["MismatchRecord"]]]:
    """Compare report-shaped stats and return synthetic results plus details."""
    from etl_framework.reconciliation.models import ReconciliationResult, MismatchRecord
    from etl_framework.runner.state import TestStatus as TS

    pairs = []
    compared_metrics = (
        "status", "source_row_count", "target_row_count", "total_issues",
    )
    for name in sorted(set(stats_a) | set(stats_b)):
        a = stats_a.get(name, {})
        b = stats_b.get(name, {})
        differences = sum(a.get(metric) != b.get(metric) for metric in compared_metrics)
        ok = bool(a and b and differences == 0)
        result = ReconciliationResult(
            query_name=name,
            source_env=label_a,
            target_env=label_b,
            source_row_count=a.get("source_row_count", 0),
            target_row_count=b.get("target_row_count", 0),
            matched_count=0,
            missing_in_target_count=0,
            missing_in_source_count=0,
            value_mismatch_count=0 if ok else max(1, differences),
            mismatches=[],
            status=TS.PASSED if ok else TS.FAILED,
            executed_at=datetime.now(timezone.utc),
            duration_seconds=0.0,
            mismatch_summary={
                "by_column": {
                    metric: 1
                    for metric in compared_metrics
                    if a.get(metric) != b.get(metric)
                },
                "compared_rows_by_column": {
                    metric: 1
                    for metric in compared_metrics
                },
                "by_type": {
                    "value_diff": max(0, differences),
                    "missing_in_target": 0,
                    "missing_in_source": 0,
                },
            },
        )
        records = [
            MismatchRecord(
                key_values={"test_name": name},
                column_name=metric,
                source_value=str(a.get(metric)) if a.get(metric) is not None else "",
                target_value=str(b.get(metric)) if b.get(metric) is not None else "",
                mismatch_type="stat_diff",
            )
            for metric in compared_metrics
            if a.get(metric) != b.get(metric)
        ]
        pairs.append((result, records))
    return pairs


def aggregate_stat_results(
    job_name: str,
    results: list["ReconciliationResult"],
    label_a: str,
    label_b: str,
) -> "ReconciliationResult":
    """Fold per-test report comparisons into the one result a job case returns.

    RunExecutor gives each job case exactly one ReconciliationResult, but a
    report-shaped compare produces one per test name. Per-test detail is kept
    under mismatch_summary["report_tests"] so Reports can still show which
    test differed. No results at all is a failure, not a pass: two sources
    that parsed to nothing is a broken job, and a scheduled job should go red
    rather than silently green.
    """
    from etl_framework.reconciliation.models import ReconciliationResult
    from etl_framework.runner.state import TestStatus as TS

    failed = [r for r in results if r.status != TS.PASSED]
    return ReconciliationResult(
        query_name=job_name,
        source_env=label_a,
        target_env=label_b,
        source_row_count=sum(r.source_row_count for r in results),
        target_row_count=sum(r.target_row_count for r in results),
        matched_count=len(results) - len(failed),
        missing_in_target_count=0,
        missing_in_source_count=0,
        value_mismatch_count=sum(r.value_mismatch_count for r in results) or (0 if results else 1),
        mismatches=[],
        status=TS.PASSED if (results and not failed) else TS.FAILED,
        executed_at=datetime.now(timezone.utc),
        duration_seconds=0.0,
        mismatch_summary={
            "report_tests": [
                {
                    "test_name": r.query_name,
                    "status": r.status.value,
                    "source_row_count": r.source_row_count,
                    "target_row_count": r.target_row_count,
                    "differing_metrics": sorted((r.mismatch_summary or {}).get("by_column", {})),
                }
                for r in results
            ],
        },
    )


_DEFAULT_COMPARE_MISMATCH_ROW_LIMIT = 5000
_KEY_CANDIDATES = (
    "id",
    "employee id",
    "employee_id",
    "order id",
    "order_id",
    "customer id",
    "customer_id",
    "account id",
    "account_id",
)


def _column_key(column: object) -> str:
    return "".join(ch for ch in str(column).lower() if ch.isalnum())


def _compare_mismatch_row_limit(adv: "AdvancedCompareOptions | None") -> int:
    return getattr(adv, "mismatch_row_limit", _DEFAULT_COMPARE_MISMATCH_ROW_LIMIT)


def _align_frames(df_a: pd.DataFrame, df_b: pd.DataFrame, key_columns: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Oracle's SQLAlchemy dialect lower-cases all-uppercase result names."""
    df_a = _align_column_case(df_a, key_columns + list(df_b.columns))
    return df_a, _align_column_case(df_b, key_columns + list(df_a.columns))


def _build_engine(
    engine_a,
    engine_b,
    key_columns: list[str],
    exclude_columns: list[str],
    mismatch_row_limit: int,
    adv: "AdvancedCompareOptions | None" = None,
) -> "ReconciliationEngine":
    """Construct a ReconciliationEngine, optionally with advanced options."""
    from etl_framework.reconciliation.backends import PandasBackend, PolarsBackend, SamplingBackend

    if adv is None:
        return ReconciliationEngine(
            engine_a, engine_b,
            key_columns=key_columns,
            exclude_columns=exclude_columns,
            mismatch_row_limit=mismatch_row_limit,
        )

    backend_name = adv.comparison_backend or "pandas"
    common_kwargs = dict(
        key_columns=key_columns,
        float_tolerance=adv.float_tolerance,
        mismatch_row_limit=mismatch_row_limit,
        column_tolerances=adv.column_tolerances or None,
        datetime_tolerance_seconds=adv.datetime_tolerance_seconds,
    )

    if backend_name == "polars":
        backend = PolarsBackend(**common_kwargs)
    else:
        backend = PandasBackend(
            **common_kwargs,
            case_insensitive_columns=adv.case_insensitive_columns or None,
            whitespace_normalize_columns=adv.whitespace_normalize_columns or None,
        )

    if adv.sample_frac is not None:
        backend = SamplingBackend(backend, sample_frac=adv.sample_frac)

    return ReconciliationEngine(
        engine_a, engine_b,
        key_columns=key_columns,
        exclude_columns=exclude_columns,
        mismatch_row_limit=mismatch_row_limit,
        float_tolerance=adv.float_tolerance,
        column_tolerances=adv.column_tolerances or None,
        datetime_tolerance_seconds=adv.datetime_tolerance_seconds,
        case_insensitive_columns=adv.case_insensitive_columns or None,
        whitespace_normalize_columns=adv.whitespace_normalize_columns or None,
        parallel_columns=adv.parallel_columns,
        parallel_workers=adv.parallel_workers,
        backend=backend,
        strategy=adv.reconciliation_strategy,
        pushdown_buckets=adv.pushdown_buckets,
        stream_batch_size=adv.stream_batch_size,
        duckdb_memory_limit=adv.duckdb_memory_limit or None,
        auto_stream_rows=adv.auto_stream_rows,
    )


class CompareService:
    def __init__(self, db: Session, config_repo: ConfigRepository) -> None:
        self._db = db
        self._repo = RunRepository(db)
        self._config_repo = config_repo

    # ------------------------------------------------------------------
    # BO Report comparison
    # ------------------------------------------------------------------

    def compare_bo(self, req: BOCompareRequest, run_id: str | None = None) -> "ReconciliationResult":
        """Execute BO comparison and return a result without run bookkeeping."""
        df_a, df_b, pdf_info = self._load_bo_frames(
            req.source_a,
            req.source_b,
            req.doc_id,
            req.report_id,
            run_id=run_id,
            key_columns=req.key_columns,
            exclude_columns=req.exclude_columns,
            rewrap=req.pdf_rewrap,
        )
        if pdf_info is not None:
            key_columns = self._pdf_key_rules(
                df_a,
                df_b,
                req.key_columns,
                req.label_a,
                req.label_b,
            )
        else:
            key_columns = req.key_columns
            if not key_columns:
                try:
                    key_columns = self._infer_key_columns(df_a, df_b)
                except HTTPException:
                    df_a = df_a.copy()
                    df_b = df_b.copy()
                    df_a.insert(0, "__row__", range(1, len(df_a) + 1))
                    df_b.insert(0, "__row__", range(1, len(df_b) + 1))
                    key_columns = ["__row__"]
            self._validate_key_columns(df_a, df_b, key_columns)
        engine_a = FrameEngine(df_a, req.label_a)
        engine_b = FrameEngine(df_b, req.label_b)
        reconciler = _build_engine(
            engine_a, engine_b,
            key_columns=key_columns,
            exclude_columns=req.exclude_columns or [],
            mismatch_row_limit=_compare_mismatch_row_limit(getattr(req, "advanced", None)),
            adv=getattr(req, "advanced", None),
        )
        result = reconciler.reconcile(_SENTINEL_QUERY, req.label_a or "bo_comparison")
        if pdf_info is not None:
            result.mismatch_summary = {
                **(result.mismatch_summary or {}),
                "pdf_sources": pdf_info,
            }
        return result

    def _persist_single_result(self, run_id: str, result: "ReconciliationResult") -> None:
        """Store one result and close out its run as PASSED/FAILED."""
        tr = self._repo.add_test_result(run_id, result)
        if result.mismatches:
            self._repo.add_mismatch_details(tr.id, result.mismatches)
        MetricsWriter(f"logs/metrics_{run_id}.json").write(run_id, [result])
        passed = 1 if result.status == TestStatus.PASSED else 0
        self._repo.update_run_status(
            run_id, "PASSED" if passed else "FAILED",
            completed_at=datetime.now(timezone.utc),
            total_tests=1, passed=passed, failed=0 if passed else 1,
        )

    def run_bo_comparison(self, req: BOCompareRequest, run_id: str) -> None:
        """Execute BO comparison and persist as TestRun/TestResult/MismatchDetail."""
        try:
            self._repo.update_run_status(run_id, "RUNNING", started_at=datetime.now(timezone.utc))
            self._persist_single_result(run_id, self.compare_bo(req, run_id))
        except Exception as exc:
            logger.exception("BO comparison failed for run %s", run_id)
            self._add_error_result(run_id, req.label_a or "bo_comparison", exc)
            self._repo.update_run_status(
                run_id, "ERROR",
                completed_at=datetime.now(timezone.utc),
                total_tests=1,
                error=1,
            )
            raise

    def _add_error_result(self, run_id: str, query_name: str, exc: Exception) -> None:
        from api.services.adapter_service import _friendly_error

        result = TestResult(
            run_id=run_id,
            query_name=query_name,
            status=TestStatus.ERROR.value,
            duration_seconds=0.0,
            source_row_count=0,
            target_row_count=0,
            value_mismatch_count=0,
            missing_in_target_count=0,
            missing_in_source_count=0,
            error_message=_friendly_error(exc),
            executed_at=datetime.now(timezone.utc),
        )
        self._db.add(result)
        self._db.commit()

    def _app_timezone(self) -> str:
        """App timezone used to convert date-only prompts to the UTC instant BO wants."""
        from etl_framework.repository.repository import SettingsRepository

        return SettingsRepository(self._db).get_timezone()

    def _load_pdf_bytes(
        self,
        src: SourceConfig,
        doc_id: str | None,
        report_id: str | None,
    ) -> tuple[bytes, str]:
        """Load raw PDF bytes and a display file name for a PDF SourceConfig."""
        if src.source_type == "path":
            resolved = resolve_allowed_path(src.file_path)
            try:
                raw = resolved.read_bytes()
            except FileNotFoundError:
                raise HTTPException(status_code=404, detail=f"File not found: {src.file_path}")
            name = src.file_name or Path(src.file_path).name
            return raw, name
        if src.source_type == "upload":
            raw = base64.b64decode(src.file_content_b64)
            name = src.file_name or "upload.pdf"
            return raw, name
        if src.source_type == "live":
            raise HTTPException(
                status_code=422,
                detail="PDF export from a live BO source isn't enabled",
            )
        raise HTTPException(
            status_code=422,
            detail="PDF is supported for path and upload sources",
        )

    def _load_pdf_source(
        self,
        src: SourceConfig,
        doc_id: str | None,
        report_id: str | None,
        *,
        timeout_s: int | None = None,
        slot_wait_s: float | None = None,
        side: str | None = None,
    ) -> tuple[pd.DataFrame, PdfSourceInfo]:
        """Load and parse a BO PDF source, mapping PdfReadError to HTTPException."""
        raw, file_name = self._load_pdf_bytes(src, doc_id, report_id)
        options = src.pdf.to_options() if src.pdf else PdfReadOptions()
        try:
            return read_pdf_report(
                raw,
                options,
                file_name=file_name,
                timeout_s=timeout_s,
                slot_wait_s=slot_wait_s,
            )
        except PdfReadError as exc:
            raise _pdf_error_to_http(exc, side) from exc

    def precheck_bo_pdf(self, req: BOCompareRequest) -> None:
        """Synchronously parse, align, and validate keys when either BO source is a PDF."""
        if not (_is_pdf_source(req.source_a) or _is_pdf_source(req.source_b)):
            return
        df_a, df_b, _ = self._load_bo_frames(
            req.source_a,
            req.source_b,
            req.doc_id,
            req.report_id,
            store_responses=False,
            key_columns=req.key_columns,
            exclude_columns=req.exclude_columns,
            rewrap=req.pdf_rewrap,
            timeout_s=_pdf_preview_timeout_s(),
            slot_wait_s=10,
        )
        self._pdf_key_rules(df_a, df_b, req.key_columns, req.label_a, req.label_b)

    def preview_bo_pdf(self, req: BOPdfPreviewRequest) -> dict[str, Any]:
        """Inspect tables, column types, prompts, and a suggested key for a PDF BO source."""
        if not _is_pdf_source(req.source):
            raise HTTPException(status_code=422, detail="source is not a PDF")
        raw, file_name = self._load_pdf_bytes(req.source, req.doc_id, req.report_id)
        options = req.source.pdf.to_options() if req.source.pdf else PdfReadOptions()
        try:
            return preview_pdf_report(
                raw,
                options,
                file_name=file_name,
                timeout_s=_pdf_preview_timeout_s(),
                slot_wait_s=10,
            )
        except PdfReadError as exc:
            raise _pdf_error_to_http(exc) from exc

    def _load_bo_frames(
        self,
        source_a,
        source_b,
        doc_id: str | None,
        report_id: str | None,
        *,
        run_id: str | None = None,
        store_responses: bool = True,
        key_columns: Sequence[str] = (),
        exclude_columns: Sequence[str] = (),
        rewrap: bool = True,
        timeout_s: int | None = None,
        slot_wait_s: float | None = None,
    ) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any] | None]:
        """Load both BO sources, enforcing PDF-vs-PDF symmetry and aligning PDF frames."""
        pdf_a = _is_pdf_source(source_a)
        pdf_b = _is_pdf_source(source_b)
        if pdf_a != pdf_b:
            raise HTTPException(
                status_code=422,
                detail="a PDF compare needs a PDF on both sides",
            )
        if not pdf_a:
            df_a = self._load_bo_source(
                source_a, doc_id, report_id, run_id, store_responses=store_responses
            )
            df_b = self._load_bo_source(
                source_b, doc_id, report_id, run_id, store_responses=store_responses
            )
            return df_a, df_b, None

        # One deadline covers both reads, so a caller's timeout bounds the
        # whole load rather than each PDF separately.
        deadline = time.monotonic() + timeout_s if timeout_s is not None else None
        df_a, info_a = self._load_pdf_source(
            source_a,
            doc_id,
            report_id,
            timeout_s=timeout_s,
            slot_wait_s=slot_wait_s,
            side="a",
        )
        timeout_b = timeout_s
        slot_wait_b = slot_wait_s
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining < 1:
                raise _pdf_error_to_http(
                    PdfReadError("timeout", f"the PDFs could not be read in {timeout_s} s"),
                    "b",
                )
            timeout_b = int(remaining)
            if slot_wait_b is not None:
                slot_wait_b = min(slot_wait_b, timeout_b)
        df_b, info_b = self._load_pdf_source(
            source_b,
            doc_id,
            report_id,
            timeout_s=timeout_b,
            slot_wait_s=slot_wait_b,
            side="b",
        )
        df_a, df_b, meta = align_pdf_frames(
            df_a,
            df_b,
            info_a,
            info_b,
            key_columns=key_columns,
            exclude_columns=exclude_columns,
            rewrap=rewrap,
        )
        pdf_info = {
            "a": info_a.to_dict(),
            "b": info_b.to_dict(),
            "alignment": meta,
            "prompt_differences": self._pdf_prompt_differences(info_a, info_b),
        }
        return df_a, df_b, pdf_info

    @staticmethod
    def _pdf_prompt_differences(
        info_a: PdfSourceInfo,
        info_b: PdfSourceInfo,
    ) -> list[dict[str, str | None]]:
        """Compare prompt values case-insensitively by label after collapsing whitespace."""
        map_a: dict[str, tuple[str, str]] = {}
        for p in info_a.prompts:
            k = p.label.strip().lower()
            if k not in map_a:
                map_a[k] = (p.label, p.value)
        map_b: dict[str, tuple[str, str]] = {}
        for p in info_b.prompts:
            k = p.label.strip().lower()
            if k not in map_b:
                map_b[k] = (p.label, p.value)

        diffs: list[dict[str, str | None]] = []
        for k in dict.fromkeys([*map_a.keys(), *map_b.keys()]):
            label = map_a[k][0] if k in map_a else map_b[k][0]
            val_a = map_a[k][1] if k in map_a else None
            val_b = map_b[k][1] if k in map_b else None
            norm_a = _collapse_ws(val_a) if val_a is not None else None
            norm_b = _collapse_ws(val_b) if val_b is not None else None
            if norm_a != norm_b:
                diffs.append({"label": label, "a": val_a, "b": val_b})
        return diffs

    def _pdf_key_rules(
        self,
        df_a: pd.DataFrame,
        df_b: pd.DataFrame,
        key_columns: Sequence[str],
        label_a: str | None,
        label_b: str | None,
    ) -> list[str]:
        """Resolve and validate unique key columns for a PDF-vs-PDF compare."""
        key = list(key_columns)
        if not key:
            try:
                key = self._infer_key_columns(df_a, df_b)
            except HTTPException:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "message": "set key columns for a PDF compare",
                        "suggested_key": _suggest_pdf_key(df_a, df_b),
                    },
                )
        self._validate_key_columns(df_a, df_b, key)
        for df, label in ((df_a, label_a or "Source A"), (df_b, label_b or "Source B")):
            dup_mask = df.duplicated(subset=key)
            n = int(dup_mask.sum())
            if n > 0:
                row = df.loc[dup_mask].iloc[0]
                example = ", ".join(f"{k}={row[k]}" for k in key)
                raise HTTPException(
                    status_code=422,
                    detail=f"key columns aren't unique in {label}: {n} duplicate rows, for example {example}",
                )
        return key

    def _load_bo_source(
        self,
        src,
        fallback_doc_id: str | None,
        fallback_report_id: str | None,
        run_id: str | None = None,
        *,
        store_responses: bool = True,
    ):
        if _is_pdf_source(src):
            df, _ = self._load_pdf_source(src, fallback_doc_id, fallback_report_id)
            return df
        if src.source_type == "live":
            doc_id = src.doc_id or fallback_doc_id
            # No report named is SAP's whole-document export — every tab in one
            # workbook — not a missing field. The document is still required:
            # without it there is nothing to export.
            report_id = src.report_id or fallback_report_id or ""
            if not doc_id:
                raise HTTPException(
                    status_code=422,
                    detail="doc_id is required for live BO sources",
                )
            cfg = self._config_repo.get(src.config_id)
            if cfg is None:
                raise HTTPException(status_code=404, detail="Config not found")
            from etl_framework.config.models import EnvironmentConfig
            env = EnvironmentConfig(name=cfg.env_name, **cfg.config_json)
            from etl_framework.sap_bo.client import BORestClient
            client = BORestClient(env)
            try:
                # Answer the document's prompts first, on this same session, exactly
                # as AdapterService.download_bo_report and the bo_report/bo_live job
                # paths do — otherwise a run-date prompt is ignored and the export
                # reflects whatever answers the document last held.
                if src.bo_parameters:
                    from etl_framework.sap_bo.parameters import build_parameter_answers
                    client.answer_document_parameters(
                        doc_id,
                        build_parameter_answers(
                            [p.model_dump() for p in src.bo_parameters],
                            self._app_timezone(),
                        ),
                    )
                raw = client.download_report(doc_id, report_id, src.format)
                # A whole-document export carries one sheet per tab, and pandas
                # reads the first alone unless told otherwise — which would diff
                # a fraction of the document the user selected.
                return read_tabular(
                    content_b64=base64.b64encode(raw).decode("ascii"),
                    file_name=(
                        f"bo_report_{doc_id}_{report_id}.{src.format}" if report_id
                        else f"bo_report_{doc_id}.{src.format}"
                    ),
                    combine_sheets=not report_id,
                )
            finally:
                client.logout()
        if src.source_type == "run":
            from api.services.run_data_artifact import load_job_result_frame

            frame = load_job_result_frame(self._repo, src.run_id, src.job_name)
            if frame is None:
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"No comparable data artifact found for job '{src.job_name}' "
                        f"in run {src.run_id}"
                    ),
                )
            return frame
        if src.source_type == "api":
            return self._load_api_source(src, run_id, store_responses=store_responses)
        return read_tabular(
            path=src.file_path,
            content_b64=src.file_content_b64,
            file_name=src.file_name,
        )

    def _load_api_source(
        self,
        src,
        run_id: str | None = None,
        *,
        store_responses: bool = True,
    ) -> pd.DataFrame:
        cfg = self._config_repo.get(src.config_id)
        if cfg is None:
            raise HTTPException(status_code=404, detail="Config not found")
        from etl_framework.config.models import resolve_api_endpoint
        from etl_framework.rest_api.client import APIEndpointClient
        try:
            entry = resolve_api_endpoint(cfg.config_json or {}, src.api_endpoint_name or "")
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        endpoint_name = src.api_endpoint_name or "endpoint"
        # Two separate decisions, so two separate parameters. `store_responses`
        # says whether to keep the bytes at all; `run_id` only picks where they
        # go once we have decided to keep them. A run_id of None means "no run
        # behind this pull" (column stats) and selects the ad-hoc directory —
        # it never means "store nothing", which is what store_responses=False
        # is for. Opting out builds no sink and derives no destination.
        sink = None
        if store_responses:
            dest = (
                run_artifact_dir(run_id) if run_id
                else adhoc_artifact_dir(src.config_id, endpoint_name)
            )
            sink = build_api_response_sink(dest, endpoint_name)
        return APIEndpointClient(entry).fetch_dataframe(on_response=sink)

    @staticmethod
    def _infer_key_columns(df_a, df_b) -> list[str]:
        common_by_lower = {
            str(col).strip().lower(): str(col)
            for col in df_a.columns
            if str(col).strip().lower() in {str(c).strip().lower() for c in df_b.columns}
        }
        for candidate in _KEY_CANDIDATES:
            if candidate in common_by_lower:
                return [common_by_lower[candidate]]
        if len(common_by_lower) == 1:
            return [next(iter(common_by_lower.values()))]
        raise HTTPException(
            status_code=422,
            detail="key_columns are required when no unique common ID column can be inferred",
        )

    @staticmethod
    def _validate_key_columns(df_a, df_b, key_columns: list[str]) -> None:
        missing_a = [col for col in key_columns if col not in df_a.columns]
        missing_b = [col for col in key_columns if col not in df_b.columns]
        if missing_a or missing_b:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "Selected key_columns must exist in both sources",
                    "missing_in_source_a": missing_a,
                    "missing_in_source_b": missing_b,
                },
            )

    @staticmethod
    def _sort_for_positional_compare(
        df_a: "pd.DataFrame",
        df_b: "pd.DataFrame",
        exclude_columns: list[str] | None,
    ) -> tuple["pd.DataFrame", "pd.DataFrame"]:
        """Sort both sides before row-position fallback alignment."""
        excluded = {_column_key(col) for col in (exclude_columns or [])}
        common_columns = [
            col for col in df_a.columns
            if col in df_b.columns and _column_key(col) not in excluded
        ]
        if not common_columns:
            return df_a.reset_index(drop=True), df_b.reset_index(drop=True)

        def _sort_frame(df: "pd.DataFrame") -> "pd.DataFrame":
            try:
                return df.sort_values(
                    by=common_columns,
                    kind="mergesort",
                    na_position="first",
                ).reset_index(drop=True)
            except TypeError:
                sort_keys = pd.DataFrame(index=df.index)
                for idx, col in enumerate(common_columns):
                    sort_keys[f"__sort_{idx}"] = df[col].map(
                        lambda value: "" if pd.isna(value) else str(value)
                    )
                order = sort_keys.sort_values(
                    by=list(sort_keys.columns),
                    kind="mergesort",
                    na_position="first",
                ).index
                return df.loc[order].reset_index(drop=True)

        return _sort_frame(df_a), _sort_frame(df_b)

    def _tabular_file_result(
        self, req: ReconFileCompareRequest,
        df_a: "pd.DataFrame", df_b: "pd.DataFrame",
    ) -> "ReconciliationResult":
        """Reconcile two frames from a recon-file compare and return the result."""
        key_columns = req.key_columns
        if not key_columns:
            try:
                key_columns = self._infer_key_columns(df_a, df_b)
            except HTTPException:
                # No identifiable key column — compare row-by-row using position
                df_a, df_b = self._sort_for_positional_compare(
                    df_a,
                    df_b,
                    req.exclude_columns or [],
                )
                df_a = df_a.copy()
                df_b = df_b.copy()
                df_a.insert(0, "__row__", range(1, len(df_a) + 1))
                df_b.insert(0, "__row__", range(1, len(df_b) + 1))
                key_columns = ["__row__"]
        self._validate_key_columns(df_a, df_b, key_columns)
        engine_a = FrameEngine(df_a, req.label_a)
        engine_b = FrameEngine(df_b, req.label_b)
        reconciler = _build_engine(
            engine_a, engine_b,
            key_columns=key_columns,
            exclude_columns=req.exclude_columns or [],
            mismatch_row_limit=_compare_mismatch_row_limit(getattr(req, "advanced", None)),
            adv=getattr(req, "advanced", None),
        )
        return reconciler.reconcile(_SENTINEL_QUERY, req.label_a or "file_a")

    def _run_tabular_file_compare(
        self, req: ReconFileCompareRequest, run_id: str,
        df_a: "pd.DataFrame", df_b: "pd.DataFrame",
    ) -> None:
        """Compare two DataFrames via ReconciliationEngine and store results."""
        self._persist_single_result(run_id, self._tabular_file_result(req, df_a, df_b))

    # ------------------------------------------------------------------
    # SQL-to-SQL comparison
    # ------------------------------------------------------------------

    def compare_sql(self, req: SQLCompareRequest) -> "ReconciliationResult":
        """Run both queries against their configs and reconcile; returns ONE result."""
        if req.advanced.reconciliation_strategy != "in_memory":
            return self._compare_sql_large(req)
        result, frames = self._compare_sql_if_large(req)
        if result is not None:
            return result
        df_a, df_b = frames or self._load_sql_frames(req)

        recon_req = ReconFileCompareRequest(
            file_a_path="__sql__",
            file_b_path="__sql__",
            label_a=req.label_a,
            label_b=req.label_b,
            key_columns=req.key_columns or None,
            exclude_columns=req.exclude_columns,
            advanced=req.advanced,
        )
        return self._tabular_file_result(recon_req, df_a, df_b)

    def _compare_sql_if_large(
        self, req: SQLCompareRequest,
    ) -> "tuple[ReconciliationResult | None, tuple[pd.DataFrame, pd.DataFrame] | None]":
        """Read both results; compare on disk when one turns out large.

        Returns the comparison or, for small results, the two loaded frames.
        Both are None when the switch does not apply: without key columns the
        rows must be loaded to find the keys."""
        adv = req.advanced
        from etl_framework.reconciliation.pass_rules import current_pass_rules

        if not (
            req.key_columns and adv.auto_stream_rows
            and (adv.comparison_backend == "pandas" or bool(current_pass_rules()))
            and adv.sample_frac is None
        ):
            return None, None
        keys = list(req.key_columns)
        engine_a, engine_b = self._sql_engines(req)
        try:
            reconciler = _build_engine(
                engine_a, engine_b, key_columns=keys, exclude_columns=req.exclude_columns or [],
                mismatch_row_limit=_compare_mismatch_row_limit(adv), adv=adv,
            )
            with reconciler.read_ahead(engine_a, req.query_a, None) as side_a, \
                    reconciler.read_ahead(engine_b, req.query_b, None) as side_b:
                reason = probe_pair(side_a, side_b, allow_parallel=can_read_in_parallel(engine_a, engine_b))
                if reason is None:
                    return None, _align_frames(side_a.frame(), side_b.frame(), keys)
                name = req.label_a or "sql_comparison"
                try:
                    return reconciler.reconcile_on_disk(
                        side_a, side_b, req.query_a, name, None, reason, match_case=True,
                    ), None
                except duckdb.Error as exc:
                    logger.warning("SQL comparison '%s': comparing on disk failed (%s); using memory.", name, exc)
                    return None, None
        finally:
            engine_a.dispose()
            engine_b.dispose()

    def _compare_sql_large(self, req: SQLCompareRequest) -> "ReconciliationResult":
        """SQL compare without loading either result into pandas.

        Streams (or pushes the comparison down to) both databases through
        ReconciliationEngine's large-table strategies. Keys are required: the
        in-memory path infers them from the loaded rows, which is exactly
        what this path avoids.
        """
        if not req.key_columns:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"key columns are required for the '{req.advanced.reconciliation_strategy}' "
                    "large-table strategy (they cannot be inferred without loading the data)"
                ),
            )
        engine_a, engine_b = self._sql_engines(req)
        try:
            reconciler = _build_engine(
                engine_a, engine_b,
                key_columns=list(req.key_columns),
                exclude_columns=req.exclude_columns or [],
                mismatch_row_limit=_compare_mismatch_row_limit(req.advanced),
                adv=req.advanced,
            )
            return reconciler.reconcile(
                req.query_a, req.label_a or "sql_comparison", target_query=req.query_b,
            )
        finally:
            engine_a.dispose()
            engine_b.dispose()

    def _sql_engines(self, req: SQLCompareRequest) -> tuple["DBEngine", "DBEngine"]:
        """Validate both queries are read-only and connect to both configs."""
        from etl_framework.db.engine import DBEngine
        from etl_framework.config.models import resolve_connection
        from etl_framework.db.sql_utils import is_read_only_sql

        for side, query in (("A", req.query_a), ("B", req.query_b)):
            if not is_read_only_sql(query):
                raise ValueError(
                    f"compare job Source {side} query must be a single read-only SELECT or WITH query"
                )

        cfg_a = self._config_repo.get(req.config_id_a)
        if cfg_a is None:
            raise HTTPException(status_code=404, detail="Config A not found")
        cfg_b = self._config_repo.get(req.config_id_b)
        if cfg_b is None:
            raise HTTPException(status_code=404, detail="Config B not found")

        env_a = resolve_connection(cfg_a.config_json or {}, req.connection_a, env_name=cfg_a.env_name or "")
        env_b = resolve_connection(cfg_b.config_json or {}, req.connection_b, env_name=cfg_b.env_name or "")
        return DBEngine(env_a), DBEngine(env_b)

    def _load_sql_frames(self, req: SQLCompareRequest) -> tuple["pd.DataFrame", "pd.DataFrame"]:
        """Run both read-only queries and return frames whose column case agrees."""
        engine_a, engine_b = self._sql_engines(req)
        key_cols = req.key_columns or []
        try:
            df_a, df_b = read_pair(
                lambda: _load_in_chunks(engine_a, req.query_a, key_cols, req.chunk_size),
                lambda: _load_in_chunks(engine_b, req.query_b, key_cols, req.chunk_size),
                allow_parallel=can_read_in_parallel(engine_a, engine_b),
            )
        finally:
            engine_a.dispose()
            engine_b.dispose()

        return _align_frames(df_a, df_b, key_cols)

    def run_sql_comparison(self, req: SQLCompareRequest, run_id: str) -> None:
        """Execute two SQL queries against their respective DB configs and diff the results."""
        try:
            self._repo.update_run_status(run_id, "RUNNING", started_at=datetime.now(timezone.utc))
            self._persist_single_result(run_id, self.compare_sql(req))
        except Exception as exc:
            logger.exception("SQL comparison failed for run %s", run_id)
            self._add_error_result(run_id, req.label_a or "sql_comparison", exc)
            self._repo.update_run_status(
                run_id, "ERROR",
                completed_at=datetime.now(timezone.utc),
                total_tests=1, error=1,
            )
            raise

    # ------------------------------------------------------------------
    # Reconciliation file comparison
    # ------------------------------------------------------------------

    def _require_matching_recon_kinds(self, stats_a, stats_b) -> bool:
        """Reject a tabular-vs-report compare; return True when both are frames."""
        is_df_a = isinstance(stats_a, pd.DataFrame)
        is_df_b = isinstance(stats_b, pd.DataFrame)
        if is_df_a != is_df_b:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Source A resolved to {_recon_kind_label(is_df_a)} and "
                    f"Source B resolved to {_recon_kind_label(is_df_b)}. "
                    "Both sources must be the same type: two tabular files "
                    "(.csv/.xlsx/.xls/.json/.xml/.tsv/.txt), or two report-shaped "
                    "sources (HTML report or stored run)."
                ),
            )
        return is_df_a

    def compare_recon_file(
        self, req: ReconFileCompareRequest, job_name: str | None = None,
    ) -> "ReconciliationResult":
        """Compare two recon-file sources and return exactly ONE result.

        Tabular sources reconcile directly. Report-shaped sources (HTML, or a
        stored run's per-test stats) compare test by test and are folded by
        aggregate_stat_results(), because RunExecutor gives each job case one
        result. The endpoint keeps its own per-test persistence in
        run_recon_file_compare().
        """
        stats_a, stats_b = read_pair(
            lambda: self._load_recon_source(req, "a"),
            lambda: self._load_recon_source(req, "b"),
            allow_parallel=not (req.stored_run_id or req.stored_run_id_b),
        )
        if self._require_matching_recon_kinds(stats_a, stats_b):
            return self._tabular_file_result(req, stats_a, stats_b)
        pairs = _compare_report_stats(stats_a, stats_b, req.label_a, req.label_b)
        return aggregate_stat_results(
            job_name or req.label_a or "recon_file",
            [result for result, _ in pairs],
            req.label_a,
            req.label_b,
        )

    def run_recon_file_compare(self, req: ReconFileCompareRequest, run_id: str) -> None:
        """Diff a production HTML report against a stored run or another file."""
        try:
            self._repo.update_run_status(run_id, "RUNNING", started_at=datetime.now(timezone.utc))
            stats_a = self._load_recon_source(req, "a")
            stats_b = self._load_recon_source(req, "b")

            if self._require_matching_recon_kinds(stats_a, stats_b):
                self._run_tabular_file_compare(req, run_id, stats_a, stats_b)
                return

            passed = failed = 0
            results = []
            pairs = _compare_report_stats(stats_a, stats_b, req.label_a, req.label_b)
            for result, records in pairs:
                if result.status == TestStatus.PASSED:
                    passed += 1
                else:
                    failed += 1
                tr = self._repo.add_test_result(run_id, result)
                if records:
                    self._repo.add_mismatch_details(tr.id, records)
                results.append(result)

            overall = "PASSED" if failed == 0 else "FAILED"
            self._repo.update_run_status(
                run_id, overall,
                completed_at=datetime.now(timezone.utc),
                total_tests=len(pairs), passed=passed, failed=failed,
            )
            MetricsWriter(f"logs/metrics_{run_id}.json").write(run_id, results)
        except Exception as exc:
            logger.exception("Recon file compare failed for run %s", run_id)
            self._add_error_result(run_id, req.label_a or "recon_file", exc)
            self._repo.update_run_status(
                run_id, "ERROR",
                completed_at=datetime.now(timezone.utc),
                total_tests=1, error=1,
            )
            raise

    def _load_recon_source(self, req: ReconFileCompareRequest, side: str):
        """Load one side of a recon-file compare.

        Returns pd.DataFrame for tabular file sources (.csv, .xlsx, .json, .xml,
        .tsv, .txt) and for stored runs that persisted exactly one tabular data
        artifact (e.g. a bo_report run's downloaded report). Returns
        dict[str, dict] of per-test stats for every other stored run and for HTML.
        """
        stored_run_id = req.stored_run_id if side == "a" else req.stored_run_id_b
        file_path = req.file_a_path if side == "a" else req.file_b_path
        file_content_b64 = req.file_a_content_b64 if side == "a" else req.file_b_content_b64
        file_name = req.file_a_name if side == "a" else req.file_b_name

        if stored_run_id:
            run = self._repo.get_run(stored_run_id)
            if run is None:
                raise HTTPException(status_code=404, detail=f"Stored run for Source {side.upper()} not found")
            frame = load_row_diffable_frame(run)
            if frame is not None:
                return frame
            return {
                r.query_name: {
                    "status": r.effective_status,
                    "source_row_count": r.source_row_count,
                    "target_row_count": r.target_row_count,
                    "total_issues": r.total_issues,
                }
                for r in run.results
            }

        name = file_name or file_path or ""
        ext = Path(name).suffix.lower() if name else ""
        if ext in _TABULAR_EXTS:
            return read_tabular(path=file_path, content_b64=file_content_b64, file_name=name)

        return self._load_recon_html(file_path, file_content_b64)

    @staticmethod
    def _load_recon_html(path: str | None, b64: str | None) -> dict[str, dict]:
        if b64:
            import base64
            html = base64.b64decode(b64).decode("utf-8", errors="replace")
        elif path:
            try:
                html = resolve_allowed_path(path).read_text(encoding="utf-8")
            except FileNotFoundError:
                raise HTTPException(status_code=404, detail=f"File not found: {path}")
        else:
            return {}
        return CompareService._parse_html_report(html)

    @staticmethod
    def _parse_html_report(html: str) -> dict[str, dict]:
        """
        Extract per-test stats from a framework-generated HTML report.
        Returns per-test status, source/target row counts, and mismatch totals.
        """
        try:
            from bs4 import BeautifulSoup
        except ImportError:
            raise HTTPException(
                status_code=500,
                detail="beautifulsoup4 not installed — cannot parse HTML reports",
            )
        soup = BeautifulSoup(html, "html.parser")
        results: dict[str, dict] = {}
        for row in soup.select("table tr"):
            cells = [td.get_text(strip=True) for td in row.find_all("td")]
            if len(cells) >= 2:
                name, status_text = cells[0], cells[1].upper()
                status = next(
                    (candidate for candidate in ("PASSED", "FAILED", "ERROR", "SLOW") if status_text.startswith(candidate)),
                    None,
                )
                if status is not None:
                    def parse_int(index: int) -> int:
                        if len(cells) <= index:
                            return 0
                        try:
                            return int(cells[index].replace(",", ""))
                        except ValueError:
                            return 0

                    results[name] = {
                        "status": status,
                        "source_row_count": parse_int(3),
                        "target_row_count": parse_int(4),
                        "total_issues": parse_int(5),
                    }
        if not results:
            raise HTTPException(
                status_code=422,
                detail="Cannot parse reconciliation report — not a framework-generated report",
            )
        return results

    # ------------------------------------------------------------------
    # Multi-file reconciliation (ad-hoc)
    # ------------------------------------------------------------------

    def _load_multi_file_pairs_from_run(self, run_id: str, job_name: str) -> list[dict]:
        """Look up the per-pair artifact paths a saved multi_file job's run
        already persisted (see Task 7/8: RunExecutor's multi_file path calls
        ``upload_store.persist_pair_artifacts`` per pair and
        ``aggregate_reconciliation_results`` embeds the paths into
        ``mismatch_summary['file_pairs']``), so a run-reference compare can
        re-read those CSVs instead of re-discovering files from source/target
        roots.
        """
        result = self._repo.get_result_for_job(run_id, job_name)
        if result is None:
            raise HTTPException(status_code=404, detail=f"No result for job '{job_name}' in run {run_id}")
        pairs = (result.mismatch_summary or {}).get("file_pairs") or []
        usable = [p for p in pairs if p.get("source_artifact_path") and p.get("target_artifact_path")]
        if not usable:
            raise HTTPException(
                status_code=422,
                detail=f"Job '{job_name}' in run {run_id} has no stored pair artifacts to compare against",
            )
        return usable

    def run_multi_file_compare(self, req: MultiFileCompareRequest, run_id: str) -> None:
        """Ad-hoc multi-file reconciliation: discover, pair, reconcile every
        pair sequentially, then persist ONE aggregate TestResult -- the same
        result shape RunExecutor's saved-job multi_file path already
        produces, so the Reports-tab rendering (Phase 4) works unchanged.

        When req.run_id/req.job_name are set instead of req.file_mapping,
        re-compares the pairs a saved multi_file job's run already persisted
        (Task 7/8), instead of re-discovering files from source/target roots.
        """
        from etl_framework.reconciliation.compare_utils import resolve_key_columns
        from etl_framework.reconciliation.file_mapping import (
            DiscoveredFile, FileGroup, FileMappingResult, FilePair,
            FileMappingSpec, aggregate_reconciliation_results, apply_filters, pair_files, pair_files_automated,
        )
        from etl_framework.reconciliation.matchers import apply_profile
        from etl_framework.reconciliation.profile import ComparisonProfile
        from etl_framework.reconciliation.tabular_read import ReadOptions, read_csv_with_options
        from etl_framework.repository.repository import JobRepository
        from api.services.multi_file_remote import RemoteFileSourceSession

        try:
            self._repo.update_run_status(run_id, "RUNNING", started_at=datetime.now(timezone.utc))

            if req.run_id and req.job_name:
                stored_pairs = self._load_multi_file_pairs_from_run(req.run_id, req.job_name)
                match_on = tuple((stored_pairs[0].get("key") or {}).keys())
                mapping = FileMappingResult(
                    match_on=match_on,
                    pairs=[
                        FilePair(
                            key=tuple((p.get("key") or {}).values()),
                            source=FileGroup(key=(), files=[DiscoveredFile(
                                path=p["source_artifact_path"],
                                file_name=(p.get("source_files") or ["source.csv"])[0],
                                tokens={},
                            )]),
                            target=FileGroup(key=(), files=[DiscoveredFile(
                                path=p["target_artifact_path"],
                                file_name=(p.get("target_files") or ["target.csv"])[0],
                                tokens={},
                            )]),
                        )
                        for p in stored_pairs
                    ],
                    unmatched_sources=[],
                    unmatched_targets=[],
                )
                # The stored artifacts are the files as read, before the job's
                # comparison profile ran (RunExecutor persists them first), so the
                # profile is applied here again or every matcher-suppressed
                # difference and INFO column would show up as a mismatch.
                saved_job = JobRepository(self._db).get(req.job_name)
                profile = ComparisonProfile.from_params(saved_job.params) if saved_job is not None else None
                profile_keys = req.key_columns or (list(saved_job.key_columns or []) if saved_job else [])

                def _read_artifact(path: str) -> pd.DataFrame:
                    if profile is None or not profile.read_as_text:
                        return read_tabular(path=path)
                    # Already a clean CSV with its header on line 1.
                    return read_csv_with_options(
                        resolve_allowed_path(path).read_bytes(), ReadOptions(header_row=None, as_text=True),
                    )

                pair_results = []
                for pair in mapping.pairs:
                    source_df = _read_artifact(pair.source.files[0].path)
                    target_df = _read_artifact(pair.target.files[0].path)
                    if profile is not None:
                        source_df, target_df, _ = apply_profile(source_df, target_df, profile, profile_keys)
                    source_df, target_df, resolved_keys = resolve_key_columns(
                        source_df, target_df, req.key_columns or [], req.exclude_columns or [],
                    )
                    engine_a = FrameEngine(source_df, req.label_a)
                    engine_b = FrameEngine(target_df, req.label_b)
                    reconciler = _build_engine(
                        engine_a, engine_b,
                        key_columns=resolved_keys,
                        exclude_columns=req.exclude_columns or [],
                        mismatch_row_limit=_compare_mismatch_row_limit(req.advanced),
                        adv=req.advanced,
                    )
                    pair_results.append(reconciler.reconcile(_SENTINEL_QUERY, req.label_a or "multi_file_compare"))
                result = aggregate_reconciliation_results(req.label_a or "multi_file_compare", mapping, pair_results)
            else:
                spec = FileMappingSpec.from_params({"file_mapping": req.file_mapping})
                if spec.source.kind != "local" or spec.target.kind != "local":
                    raise ValueError(
                        "Ad-hoc multi-file compare only supports 'local' source/target kinds; "
                        "save a job instead for s3/sftp sources."
                    )

                with RemoteFileSourceSession(self._db) as session:
                    source_files = apply_filters(
                        session.discover(spec.source, recursive=spec.source.recursive), spec.filters)
                    target_files = apply_filters(
                        session.discover(spec.target, recursive=spec.target.recursive), spec.filters)

                    if spec.strategy == "automated":
                        source_frames = {f.path: session.read_file(f, spec.source) for f in source_files}
                        target_frames = {f.path: session.read_file(f, spec.target) for f in target_files}
                        mapping, _ = pair_files_automated(
                            source_files, source_frames, target_files, target_frames, spec.automated,
                        )
                    else:
                        mapping = pair_files(source_files, target_files, spec.match_on)

                    if mapping.unmatched_sources or mapping.unmatched_targets:
                        # NOTE: parenthesize the OR before the AND -- `a or b and c`
                        # evaluates as `a or (b and c)` in Python, which would raise
                        # on ANY unmatched source regardless of policy. Keep this as
                        # two separate ifs (as below), not one combined expression.
                        if spec.unmatched_policy == "fail":
                            raise ValueError(
                                f"multi-file compare has {len(mapping.unmatched_sources)} unmatched source "
                                f"group(s) and {len(mapping.unmatched_targets)} unmatched target group(s)"
                            )
                        if spec.unmatched_policy == "warn":
                            logger.warning(
                                "multi-file compare for run '%s' proceeding with %d unmatched source "
                                "group(s) and %d unmatched target group(s)",
                                run_id, len(mapping.unmatched_sources), len(mapping.unmatched_targets),
                            )
                    if not mapping.pairs:
                        raise ValueError("multi-file compare matched zero file pairs")

                    pair_results = []
                    for pair in mapping.pairs:
                        source_df = pd.concat(
                            [session.read_file(f, spec.source) for f in pair.source.files], ignore_index=True,
                        )
                        target_df = pd.concat(
                            [session.read_file(f, spec.target) for f in pair.target.files], ignore_index=True,
                        )
                        source_df, target_df, resolved_keys = resolve_key_columns(
                            source_df, target_df, req.key_columns or [], req.exclude_columns or [],
                        )
                        engine_a = FrameEngine(source_df, req.label_a)
                        engine_b = FrameEngine(target_df, req.label_b)
                        reconciler = _build_engine(
                            engine_a, engine_b,
                            key_columns=resolved_keys,
                            exclude_columns=req.exclude_columns or [],
                            mismatch_row_limit=_compare_mismatch_row_limit(req.advanced),
                            adv=req.advanced,
                        )
                        pair_results.append(reconciler.reconcile(_SENTINEL_QUERY, req.label_a or "multi_file_compare"))
                result = aggregate_reconciliation_results(req.label_a or "multi_file_compare", mapping, pair_results)

            tr = self._repo.add_test_result(run_id, result)
            if result.mismatches:
                self._repo.add_mismatch_details(tr.id, result.mismatches)
            MetricsWriter(f"logs/metrics_{run_id}.json").write(run_id, [result])
            passed = 1 if result.status == TestStatus.PASSED else 0
            failed = 0 if passed else 1
            self._repo.update_run_status(
                run_id, "PASSED" if passed else "FAILED",
                completed_at=datetime.now(timezone.utc),
                total_tests=1, passed=passed, failed=failed,
            )
        except Exception as exc:
            # Unlike run_sql_comparison/run_bo_comparison, this does NOT
            # re-raise after recording the error: it's called directly (no
            # surrounding try/except) by both the background task and by
            # tests that assert on the persisted ERROR TestResult afterward.
            logger.exception("Multi-file comparison failed for run %s", run_id)
            self._add_error_result(run_id, req.label_a or "multi_file_compare", exc)
            self._repo.update_run_status(
                run_id, "ERROR",
                completed_at=datetime.now(timezone.utc),
                total_tests=1, error=1,
            )

    # ------------------------------------------------------------------
    # Matrix comparison
    # ------------------------------------------------------------------

    _GLUE_INPUT_FORMAT_TO_FMT = {
        "parquet": "parquet",
        "orc": "orc",
        "json": "json",
        "text": "csv",  # Hive's TextInputFormat + LazySimpleSerDe is the CSV-shaped default
    }

    def _glue_object_format(self, input_format: str | None) -> str:
        name = (input_format or "").lower()
        for needle, fmt in self._GLUE_INPUT_FORMAT_TO_FMT.items():
            if needle in name:
                return fmt
        raise HTTPException(status_code=422, detail=f"Unsupported Glue input format: {input_format!r}")

    @staticmethod
    def _parse_s3_uri(uri: str) -> tuple[str, str]:
        if not uri or not uri.startswith("s3://"):
            raise HTTPException(status_code=422, detail=f"Unsupported Glue table location: {uri!r}")
        rest = uri[len("s3://"):]
        bucket, _, prefix = rest.partition("/")
        return bucket, prefix

    def _read_glue_table_df(self, config_id: int, database: str, table: str) -> pd.DataFrame:
        from api.services.aws_glue_service import AwsGlueService
        from api.services.aws_s3_runtime import AwsS3Runtime

        described = AwsGlueService(self._config_repo).describe_table(config_id, database, table)
        fmt = self._glue_object_format(described.input_format)
        bucket, prefix = self._parse_s3_uri(described.location or "")
        client = AwsS3Runtime(self._config_repo).client(config_id)
        data_key = next((obj["Key"] for obj in client.list_objects(bucket, prefix) if not obj["Key"].endswith("/")), None)
        if data_key is None:
            raise HTTPException(status_code=404, detail=f"No objects found under s3://{bucket}/{prefix}")
        raw = client.get_object(bucket, data_key)
        buf = io.BytesIO(raw)
        if fmt == "parquet":
            return pd.read_parquet(buf)
        elif fmt == "orc":
            import pyarrow.orc as orc
            return orc.ORCFile(buf).read().to_pandas()
        elif fmt == "json":
            return pd.read_json(buf, lines=True)
        return pd.read_csv(buf)

    def _read_glue_table_rows(self, config_id: int, database: str, table: str) -> list[dict[str, Any]]:
        return self._read_glue_table_df(config_id, database, table).to_dict(orient="records")

    def _resolve_source_spec(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Turn a config_id-bearing aws_athena/aws_glue/gcp_bigquery DataSourceSpec
        dict into the query_runner/rows/df shape etl_framework.reconciliation.data_sources
        already knows how to consume. A spec that already carries a query_runner
        (or df/data/rows) is left untouched -- this only fills the gap for the
        real, config_id-driven path the Matrix UI actually sends.
        """
        source_type = str(spec.get("source_type") or "").lower()
        if source_type == "sql":
            return self._resolve_sql_source_spec(spec)

        config_id = spec.get("config_id")
        if config_id is None:
            return spec

        if source_type == "aws_athena" and not any(
            k in spec for k in ("query_runner", "athena_service", "athena_runtime", "runner", "df", "data", "rows")
        ):
            from api.services.aws_athena_service import AwsAthenaService

            output_location = spec.get("athena_output_location")
            if not output_location:
                raise HTTPException(
                    status_code=422,
                    detail="athena_output_location is required on an aws_athena Matrix source using config_id",
                )
            query = spec.get("query_or_table") or spec.get("query")
            if not query:
                raise HTTPException(
                    status_code=422,
                    detail="query_or_table is required on an aws_athena Matrix source using config_id",
                )
            expanded_query = _expand_bare_table_query(query, backtick_quote=False)
            service = AwsAthenaService(self._config_repo)
            database = spec.get("athena_database")
            workgroup = spec.get("athena_workgroup")
            max_rows = MATRIX_MAX_ROWS

            class _Runner:
                def run_query(_self, q: str) -> pd.DataFrame:
                    run_q = _expand_bare_table_query(q, backtick_quote=False)
                    results = service.run_query(
                        config_id,
                        database,
                        run_q,
                        output_location,
                        workgroup,
                        poll_interval_seconds=1.0,
                        max_attempts=600,
                        max_rows=max_rows + 1,
                    ).results
                    if len(results.rows) > max_rows:
                        raise HTTPException(
                            status_code=422,
                            detail=f"Athena Matrix source exceeded the {max_rows:,} row limit ({max_rows} rows max)",
                        )
                    coerced = _coerce_athena_rows(results.rows, results.column_types)
                    if not coerced and results.columns:
                        return pd.DataFrame([], columns=results.columns)
                    return _rows_frame(coerced)

            return {**spec, "query_or_table": expanded_query, "query_runner": _Runner()}

        if source_type == "gcp_bigquery" and not any(
            k in spec for k in ("query_runner", "bigquery_service", "runner", "df", "data", "rows")
        ):
            from api.services.bigquery_service import BigQueryService

            query = spec.get("query_or_table") or spec.get("query")
            if not query or not str(query).strip():
                raise HTTPException(
                    status_code=422,
                    detail="query_or_table is required on a gcp_bigquery Matrix source using config_id",
                )
            expanded_query = _expand_bare_table_query(query, backtick_quote=True)
            max_bytes = spec.get("maximum_bytes_billed")
            if max_bytes == "":
                max_bytes = None
            max_rows = MATRIX_MAX_ROWS
            try:
                res = BigQueryService(self._config_repo).run_query(
                    config_id,
                    expanded_query,
                    max_rows=max_rows + 1,
                    maximum_bytes_billed=max_bytes,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if res.state != "SUCCEEDED":
                raise HTTPException(
                    status_code=422,
                    detail=res.error or f"BigQuery query ended with {res.state}",
                )
            if len(res.rows) > max_rows or (res.total_rows is not None and res.total_rows > max_rows):
                raise HTTPException(
                    status_code=422,
                    detail=f"BigQuery Matrix source exceeded the {max_rows:,} row limit ({max_rows} rows max)",
                )
            rows = _coerce_bigquery_rows(res.rows, getattr(res, "column_types", {}) or {})
            if not rows and getattr(res, "columns", None):
                df = pd.DataFrame([], columns=res.columns)
            else:
                df = _rows_frame(rows)
            return {**spec, "query_or_table": expanded_query, "df": df}

        if source_type == "aws_glue" and not any(k in spec for k in ("df", "data", "rows")):
            database = spec.get("glue_database")
            table = spec.get("glue_table")
            if not database or not table:
                raise HTTPException(
                    status_code=422,
                    detail="glue_database and glue_table are required on an aws_glue Matrix source",
                )
            df = self._read_glue_table_df(config_id, database, table)
            return {**spec, "df": df}

        return spec

    def _resolve_sql_source_spec(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Read a config_id SQL source from that config's database.

        A SQL source must name its database. Without this it ran against ATOM's
        own repository, so a config_id was silently ignored and any query could
        read ATOM's tables, API tokens included.
        """
        from etl_framework.config.models import resolve_connection
        from etl_framework.db.engine import DBEngine
        from etl_framework.db.sql_utils import is_read_only_sql

        if any(spec.get(key) for key in ("connection_string", "conn_str", "db_url")):
            return spec

        config_id = spec.get("config_id")
        if config_id is None:
            raise HTTPException(
                status_code=422,
                detail="A SQL Matrix source needs a config_id or a connection_string",
            )
        query = spec.get("query_or_table") or spec.get("query")
        if not query:
            raise HTTPException(status_code=422, detail="query_or_table is required on a SQL Matrix source")
        query = str(query).strip()
        if _BARE_TABLE_NAME.fullmatch(query):
            query = f"SELECT * FROM {query}"
        if not is_read_only_sql(query):
            raise HTTPException(
                status_code=422,
                detail="A SQL Matrix source must be a table name or a single read-only SELECT or WITH query",
            )

        cfg = self._config_repo.get(config_id)
        if cfg is None:
            raise HTTPException(status_code=404, detail=f"Config {config_id} not found")
        config_json = cfg.config_json or {}
        connection_name = spec.get("connection_name")
        if connection_name and connection_name not in (config_json.get("connections") or {}):
            # resolve_connection would quietly fall back to the config's default database.
            raise HTTPException(
                status_code=422,
                detail=f"Connection '{connection_name}' not found in config {config_id}",
            )

        engine = DBEngine(resolve_connection(config_json, connection_name, env_name=cfg.env_name or ""))
        try:
            return {**spec, "df": engine.execute_query(query)}
        finally:
            engine.dispose()

    def _load_matrix_frames(self, req: MatrixCompareRequest) -> tuple["pd.DataFrame", "pd.DataFrame"]:
        spec_a = req.source_a.model_dump() if hasattr(req.source_a, "model_dump") else req.source_a
        spec_b = req.source_b.model_dump() if hasattr(req.source_b, "model_dump") else req.source_b
        df_a, df_b = read_pair(
            lambda: extract_data_source(self._resolve_source_spec(spec_a)),
            lambda: extract_data_source(self._resolve_source_spec(spec_b)),
            allow_parallel=not (spec_a.get("config_id") is not None and spec_b.get("config_id") is not None),
        )
        return _keep_long_decimals_exact(df_a, df_b, req.numeric_tolerance)

    def compare_matrix(self, req: MatrixCompareRequest) -> "ReconciliationResult":
        """Execute matrix comparison between source_a and source_b and return result."""
        df_a, df_b = self._load_matrix_frames(req)

        key_columns = req.key_columns
        if not key_columns:
            try:
                key_columns = self._infer_key_columns(df_a, df_b)
            except HTTPException:
                df_a, df_b = self._sort_for_positional_compare(
                    df_a,
                    df_b,
                    req.exclude_columns or [],
                )
                df_a = df_a.copy()
                df_b = df_b.copy()
                df_a.insert(0, "__row__", range(1, len(df_a) + 1))
                df_b.insert(0, "__row__", range(1, len(df_b) + 1))
                key_columns = ["__row__"]
        self._validate_key_columns(df_a, df_b, key_columns)

        adv = req.to_advanced_options(list(set(df_a.columns).union(set(df_b.columns))))

        engine_a = FrameEngine(df_a, req.label_a)
        engine_b = FrameEngine(df_b, req.label_b)
        reconciler = _build_engine(
            engine_a, engine_b,
            key_columns=key_columns,
            exclude_columns=req.exclude_columns or [],
            mismatch_row_limit=_compare_mismatch_row_limit(adv),
            adv=adv,
        )
        return reconciler.reconcile(_SENTINEL_QUERY, req.label_a or "matrix_comparison")

    def run_matrix_comparison(self, req: MatrixCompareRequest, run_id: str) -> None:
        """Execute matrix comparison and persist into RunRepository for run_id."""
        try:
            self._repo.update_run_status(run_id, "RUNNING", started_at=datetime.now(timezone.utc))
            result = self.compare_matrix(req)
            self._persist_single_result(run_id, result)
        except Exception as exc:
            logger.exception("Matrix comparison failed for run %s", run_id)
            self._add_error_result(run_id, req.label_a or "matrix_comparison", exc)
            self._repo.update_run_status(
                run_id, "ERROR",
                completed_at=datetime.now(timezone.utc),
                total_tests=1, error=1,
            )
            raise

    # ------------------------------------------------------------------
    # Column Stats comparison
    # ------------------------------------------------------------------

    def run_column_stats(self, req: "ColumnStatsRequest") -> "ColumnStatsOut":
        """Compute aggregate column stats for two sources and return drift diffs."""
        from etl_framework.reconciliation.column_stats import ColumnStatsComparer
        from datetime import timezone

        df_a, df_b, _ = self._load_bo_frames(req.source_a, req.source_b, req.doc_id, req.report_id)

        comparer = ColumnStatsComparer(
            float_tolerance=req.float_tolerance,
            row_count_tolerance=req.row_count_tolerance,
        )
        result = comparer.compare(
            df_a, df_b,
            query_name=req.query_name,
            source_env=req.label_a,
            target_env=req.label_b,
        )

        diffs_out = [
            ColumnStatsDiffOut(
                column=d.column,
                metric=d.metric,
                source_value=d.source_value,
                target_value=d.target_value,
                delta=d.delta,
            )
            for d in result.diffs
        ]
        diff_by_col: dict[str, list] = {}
        for d in diffs_out:
            diff_by_col.setdefault(d.column, []).append(d)

        return ColumnStatsOut(
            query_name=result.query_name,
            source_env=result.source_env,
            target_env=result.target_env,
            executed_at=result.executed_at,
            diffs=diffs_out,
            has_diffs=result.has_diffs,
            diff_by_column=diff_by_col,
        )

    # ------------------------------------------------------------------
    # Mismatch Diff (cross-run)
    # ------------------------------------------------------------------

    def run_mismatch_diff(self, req: "MismatchDiffRequest") -> "MismatchDiffOut":
        """Diff the mismatch sets from two stored runs."""
        from etl_framework.reconciliation.mismatch_diff import diff_mismatches
        from etl_framework.reconciliation.models import MismatchRecord

        run_a = self._repo.get_run(req.run_id_a)
        if run_a is None:
            raise HTTPException(status_code=404, detail="Run A not found")
        run_b = self._repo.get_run(req.run_id_b)
        if run_b is None:
            raise HTTPException(status_code=404, detail="Run B not found")

        def _load_mismatches(run, query_name_filter: str | None) -> list[MismatchRecord]:
            records: list[MismatchRecord] = []
            for tr in run.results:
                if query_name_filter and tr.query_name != query_name_filter:
                    continue
                for mm in (tr.mismatches or []):
                    records.append(MismatchRecord(
                        key_values=mm.key_values or {},
                        column_name=mm.column_name or "",
                        source_value=str(mm.source_value) if mm.source_value is not None else None,
                        target_value=str(mm.target_value) if mm.target_value is not None else None,
                        mismatch_type=mm.mismatch_type or "value_diff",
                    ))
            return records

        mismatches_a = _load_mismatches(run_a, req.query_name)
        mismatches_b = _load_mismatches(run_b, req.query_name)

        diff = diff_mismatches(
            mismatches_a, mismatches_b,
            query_name=req.query_name or "",
            run_a_label=req.run_a_label,
            run_b_label=req.run_b_label,
        )

        def _to_out(m: MismatchRecord) -> "MismatchRecordOut":
            return MismatchRecordOut(
                column_name=m.column_name,
                key_values=m.key_values,
                source_value=str(m.source_value) if m.source_value is not None else None,
                target_value=str(m.target_value) if m.target_value is not None else None,
                mismatch_type=m.mismatch_type,
                delta=m.delta,
                relative_delta=m.relative_delta,
            )

        return MismatchDiffOut(
            query_name=diff.query_name,
            run_a_label=diff.run_a_label,
            run_b_label=diff.run_b_label,
            compared_at=diff.compared_at,
            new=[_to_out(m) for m in diff.new],
            resolved=[_to_out(m) for m in diff.resolved],
            persistent=[_to_out(m) for m in diff.persistent],
            summary=diff.summary,
            has_regressions=diff.has_regressions,
        )
