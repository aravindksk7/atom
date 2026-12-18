from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from api.dependencies import get_session
from api.schemas import (
    BigQueryDryRunOut,
    BigQueryDryRunRequest,
    BigQueryQueryOut,
    BigQueryQueryRequest,
)
from api.services.audit_service import AuditService
from api.services.aws_athena_service import compute_dq_metrics
from api.services.bigquery_service import BigQueryService
from etl_framework.exceptions import GCPError
from etl_framework.repository.repository import ConfigRepository

router = APIRouter(tags=["gcp-bigquery"])


def get_bigquery_service(db: Session = Depends(get_session)) -> BigQueryService:
    return BigQueryService(ConfigRepository(db))


def _google_error_types() -> tuple[type[BaseException], ...]:
    types: list[type[BaseException]] = []
    try:
        from google.auth.exceptions import GoogleAuthError
        types.append(GoogleAuthError)
    except ImportError:
        pass
    try:
        from google.api_core.exceptions import GoogleAPIError
        types.append(GoogleAPIError)
    except ImportError:
        pass
    return tuple(types)


def _handle(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except HTTPException:
        raise
    except (GCPError, ValueError, TimeoutError) as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_type": type(exc).__name__, "message": str(exc)},
        ) from exc
    except Exception as exc:
        google_errors = _google_error_types()
        if google_errors and isinstance(exc, google_errors):
            raise HTTPException(
                status_code=400,
                detail={"error_type": type(exc).__name__, "message": str(exc)},
            ) from None
        raise


@router.post("/query", response_model=BigQueryQueryOut)
def bigquery_query(
    body: BigQueryQueryRequest,
    request: Request,
    service: BigQueryService = Depends(get_bigquery_service),
    db: Session = Depends(get_session),
) -> BigQueryQueryOut:
    result = _handle(
        service.run_query,
        body.config_id,
        body.query,
        max_rows=body.max_rows,
        maximum_bytes_billed=body.maximum_bytes_billed,
        timeout_seconds=body.timeout_seconds,
        dry_run=False,
    )
    AuditService(db).log(
        request,
        "gcp_bigquery.query",
        "gcp_bigquery",
        str(body.config_id),
        {"op": "query", "dry_run": False},
    )
    dq_metrics = compute_dq_metrics(result.rows)
    return BigQueryQueryOut(
        job_id=result.job_id,
        state=result.state,
        error=result.error,
        total_bytes_processed=result.total_bytes_processed,
        total_bytes_billed=result.total_bytes_billed,
        cache_hit=result.cache_hit,
        columns=result.columns,
        rows=result.rows,
        total_rows=result.total_rows,
        rows_sampled=result.total_rows > len(result.rows),
        dq_metrics=dq_metrics,
    )


@router.post("/dry-run", response_model=BigQueryDryRunOut)
def bigquery_dry_run(
    body: BigQueryDryRunRequest,
    request: Request,
    service: BigQueryService = Depends(get_bigquery_service),
    db: Session = Depends(get_session),
) -> BigQueryDryRunOut:
    result = _handle(
        service.run_query,
        body.config_id,
        body.query,
        max_rows=0,
        maximum_bytes_billed=body.maximum_bytes_billed,
        timeout_seconds=body.timeout_seconds,
        dry_run=True,
    )
    AuditService(db).log(
        request,
        "gcp_bigquery.query",
        "gcp_bigquery",
        str(body.config_id),
        {"op": "dry_run", "dry_run": True},
    )
    return BigQueryDryRunOut(
        job_id=result.job_id,
        state=result.state,
        error=result.error,
        total_bytes_processed=result.total_bytes_processed,
        total_bytes_billed=result.total_bytes_billed,
        cache_hit=result.cache_hit,
        columns=result.columns,
        rows=result.rows,
        total_rows=result.total_rows,
    )
