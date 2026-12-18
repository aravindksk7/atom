from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass, field
from decimal import Decimal
import math
import re
from typing import Any

from etl_framework.db.sql_utils import reject_mutating_sql
from etl_framework.utils.serialization import json_safe

_INT_TEXT_RE = re.compile(r"^[+-]?\d+$")


@dataclass
class BigQueryResult:
    job_id: str | None
    state: str
    error: str | None
    total_bytes_processed: int | None
    total_bytes_billed: int | None
    cache_hit: bool | None
    columns: list[str]
    rows: list[dict[str, Any]]
    total_rows: int
    column_types: dict[str, str] = field(default_factory=dict)


def validate_maximum_bytes_billed(value: Any) -> int:
    """Validate maximum_bytes_billed as a positive integer (> 0), rejecting bool/float/text."""
    if isinstance(value, bool) or value is None or isinstance(value, float):
        raise ValueError("maximum_bytes_billed must be a positive integer")
    if isinstance(value, str):
        text = value.strip()
        if not text or not _INT_TEXT_RE.fullmatch(text):
            raise ValueError("maximum_bytes_billed must be a positive integer")
        parsed = int(text)
    elif isinstance(value, int):
        parsed = value
    else:
        raise ValueError("maximum_bytes_billed must be a positive integer")
    if parsed <= 0:
        raise ValueError("maximum_bytes_billed must be a positive integer")
    return parsed


def _validate_max_rows(value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, float) or not isinstance(value, int) or value < 0:
        raise ValueError("max_rows must be a non-negative integer or None")
    return value


def _validate_timeout(value: float) -> float:
    if isinstance(value, bool):
        raise ValueError("timeout_seconds must be a positive number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("timeout_seconds must be a positive number") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise ValueError("timeout_seconds must be a positive number")
    return parsed


def _format_error_result(error_result: Any) -> str:
    if isinstance(error_result, dict):
        msg = error_result.get("message") or ""
        reason = error_result.get("reason") or ""
        if reason and msg:
            return f"{reason}: {msg}"
        return msg or reason or str(error_result)
    return str(error_result)


def _schema_columns(row_iter: Any, job: Any) -> list[str]:
    schema = getattr(row_iter, "schema", None) or getattr(job, "schema", None) or []
    cols: list[str] = []
    for field_obj in schema:
        name = getattr(field_obj, "name", None)
        if name:
            cols.append(str(name))
    return cols


def _schema_column_types(row_iter: Any, job: Any) -> dict[str, str]:
    schema = getattr(row_iter, "schema", None) or getattr(job, "schema", None) or []
    types: dict[str, str] = {}
    for field_obj in schema:
        name = getattr(field_obj, "name", None)
        field_type = getattr(field_obj, "field_type", None)
        if name and field_type:
            types[str(name)] = str(field_type)
    return types


def _long_decimals_as_text(value: Any) -> Any:
    """A decimal with more digits than a float holds stays exact as text."""
    if isinstance(value, Decimal):
        return value if Decimal(repr(float(value))) == value else str(value)
    if isinstance(value, dict):
        return {k: _long_decimals_as_text(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_long_decimals_as_text(v) for v in value]
    return value


def _row_to_dict(row: Any) -> dict[str, Any]:
    if hasattr(row, "items"):
        raw = dict(row.items())
    else:
        raw = dict(row)
    return {str(k): json_safe(_long_decimals_as_text(v)) for k, v in raw.items()}


class BigQueryRunner:
    """Executes read-only BigQuery SQL queries with billing limits and bounded row sampling."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def run(
        self,
        query: str,
        *,
        location: str = "",
        maximum_bytes_billed: int,
        max_rows: int | None = 100,
        timeout_seconds: float = 300,
        dry_run: bool = False,
    ) -> BigQueryResult:
        cleaned_sql = reject_mutating_sql(query, dialect="bigquery")
        billed_limit = validate_maximum_bytes_billed(maximum_bytes_billed)
        row_limit = _validate_max_rows(max_rows)
        timeout = _validate_timeout(timeout_seconds)

        from google.api_core.exceptions import BadRequest, InvalidArgument, NotFound
        from google.cloud import bigquery

        query_failure_types = (BadRequest, InvalidArgument, NotFound)

        job_config = bigquery.QueryJobConfig(
            maximum_bytes_billed=billed_limit,
            dry_run=dry_run,
        )
        job: Any = None
        try:
            job = self._client.query(
                cleaned_sql,
                job_config=job_config,
                location=location or None,
            )
        except query_failure_types as exc:
            return BigQueryResult(
                job_id=None,
                state="FAILED",
                error=str(exc),
                total_bytes_processed=None,
                total_bytes_billed=None,
                cache_hit=None,
                columns=[],
                rows=[],
                total_rows=0,
            )

        error_result = getattr(job, "error_result", None)
        if error_result:
            return BigQueryResult(
                job_id=getattr(job, "job_id", None),
                state="FAILED",
                error=_format_error_result(error_result),
                total_bytes_processed=getattr(job, "total_bytes_processed", None),
                total_bytes_billed=getattr(job, "total_bytes_billed", None),
                cache_hit=getattr(job, "cache_hit", None),
                columns=[],
                rows=[],
                total_rows=0,
            )

        if dry_run:
            return BigQueryResult(
                job_id=getattr(job, "job_id", None),
                state="SUCCEEDED",
                error=None,
                total_bytes_processed=getattr(job, "total_bytes_processed", None),
                total_bytes_billed=getattr(job, "total_bytes_billed", None),
                cache_hit=getattr(job, "cache_hit", None),
                columns=[],
                rows=[],
                total_rows=0,
            )

        try:
            row_iter = job.result(timeout=timeout)
        except (TimeoutError, concurrent.futures.TimeoutError):
            try:
                job.cancel()
            except Exception:
                pass
            raise
        except Exception as exc:
            # Going over the byte limit arrives as a server error; only the job
            # says that the query, not Google, is at fault.
            reason = (getattr(job, "error_result", None) or {}).get("reason")
            if not isinstance(exc, query_failure_types) and reason != "bytesBilledLimitExceeded":
                raise
            return BigQueryResult(
                job_id=getattr(job, "job_id", None),
                state="FAILED",
                error=str(exc),
                total_bytes_processed=getattr(job, "total_bytes_processed", None),
                total_bytes_billed=getattr(job, "total_bytes_billed", None),
                cache_hit=getattr(job, "cache_hit", None),
                columns=[],
                rows=[],
                total_rows=0,
            )

        error_result = getattr(job, "error_result", None)
        if error_result:
            return BigQueryResult(
                job_id=getattr(job, "job_id", None),
                state="FAILED",
                error=_format_error_result(error_result),
                total_bytes_processed=getattr(job, "total_bytes_processed", None),
                total_bytes_billed=getattr(job, "total_bytes_billed", None),
                cache_hit=getattr(job, "cache_hit", None),
                columns=[],
                rows=[],
                total_rows=0,
            )

        columns = _schema_columns(row_iter, job)
        column_types = _schema_column_types(row_iter, job)
        raw_total = getattr(row_iter, "total_rows", None)
        rows: list[dict[str, Any]] = []
        seen_count = 0

        if row_limit != 0 or raw_total is None:
            for raw_row in row_iter:
                seen_count += 1
                if row_limit is None or len(rows) < row_limit:
                    row_dict = _row_to_dict(raw_row)
                    if not columns:
                        columns = list(row_dict.keys())
                    rows.append(row_dict)
                if row_limit is not None and len(rows) >= row_limit and raw_total is not None:
                    break

        total_rows = int(raw_total) if raw_total is not None else seen_count
        return BigQueryResult(
            job_id=getattr(job, "job_id", None),
            state="SUCCEEDED",
            error=None,
            total_bytes_processed=getattr(job, "total_bytes_processed", None),
            total_bytes_billed=getattr(job, "total_bytes_billed", None),
            cache_hit=getattr(job, "cache_hit", None),
            columns=columns,
            rows=rows,
            total_rows=total_rows,
            column_types=column_types,
        )
