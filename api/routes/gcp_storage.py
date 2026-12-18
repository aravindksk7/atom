from __future__ import annotations

import csv

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from api.dependencies import get_session
from api.schemas import (
    FormatValidationOut,
    GcsMetadataRequest,
    GcsPartitionsRequest,
    GcsRowCountRequest,
    GcsValidateFormatRequest,
    ObjectMetadataOut,
    PartitionSchemeOut,
    RowCountOut,
)
from api.services.audit_service import AuditService
from api.services.gcs_service import GcsService
from etl_framework.exceptions import (
    FileFormatValidationError,
    GCPError,
    SchemaValidationError,
    UnsupportedFormatError,
)
from etl_framework.repository.repository import ConfigRepository

router = APIRouter(tags=["gcp-storage"])


def get_gcs_service(db: Session = Depends(get_session)) -> GcsService:
    return GcsService(ConfigRepository(db))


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


def _handle(fn, *args):
    try:
        return fn(*args)
    except SchemaValidationError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error_type": "schema_validation",
                "message": str(exc),
                "missing_in_target": exc.missing_in_target,
                "extra_in_target": exc.extra_in_target,
                "type_mismatches": exc.type_mismatches,
            },
        ) from exc
    except (GCPError, UnsupportedFormatError, FileFormatValidationError) as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error_type": type(exc).__name__,
                "message": str(exc),
                "bucket": getattr(exc, "bucket", None),
                "key": getattr(exc, "key", None),
            },
        ) from exc
    except (ValueError, csv.Error) as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_type": type(exc).__name__, "message": str(exc)},
        ) from exc
    except Exception as exc:
        google_errors = _google_error_types()
        if google_errors and isinstance(exc, google_errors):
            raise HTTPException(
                status_code=400,
                detail={
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                },
            ) from None
        raise


@router.post("/metadata", response_model=ObjectMetadataOut)
def gcs_metadata(
    body: GcsMetadataRequest,
    request: Request,
    service: GcsService = Depends(get_gcs_service),
    db: Session = Depends(get_session),
):
    result = _handle(service.metadata, body.config_id, body.bucket, body.key)
    AuditService(db).log(
        request, "gcp_storage.check", "gcp_storage", body.bucket,
        {"op": "metadata", "key": body.key},
    )
    return result


@router.post("/row-count", response_model=RowCountOut)
def gcs_row_count(
    body: GcsRowCountRequest,
    request: Request,
    service: GcsService = Depends(get_gcs_service),
    db: Session = Depends(get_session),
):
    result = _handle(service.row_count, body.config_id, body.bucket, body.key, body.fmt)
    AuditService(db).log(
        request, "gcp_storage.check", "gcp_storage", body.bucket,
        {"op": "row_count", "key": body.key, "fmt": body.fmt},
    )
    return result


@router.post("/partitions", response_model=PartitionSchemeOut)
def gcs_partitions(
    body: GcsPartitionsRequest,
    request: Request,
    service: GcsService = Depends(get_gcs_service),
    db: Session = Depends(get_session),
):
    result = _handle(service.partitions, body.config_id, body.bucket, body.prefix)
    AuditService(db).log(
        request, "gcp_storage.check", "gcp_storage", body.bucket,
        {"op": "partitions", "prefix": body.prefix},
    )
    return result


@router.post("/validate-format", response_model=FormatValidationOut)
def gcs_validate_format(
    body: GcsValidateFormatRequest,
    request: Request,
    service: GcsService = Depends(get_gcs_service),
    db: Session = Depends(get_session),
):
    result = _handle(
        service.validate_format,
        body.config_id,
        body.bucket,
        body.key,
        body.fmt,
        body.expected_schema,
    )
    AuditService(db).log(
        request, "gcp_storage.check", "gcp_storage", body.bucket,
        {"op": "validate_format", "key": body.key, "fmt": body.fmt},
    )
    return result
