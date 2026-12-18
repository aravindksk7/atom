from __future__ import annotations

import csv
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import etl_framework.repository.models  # noqa: F401
from api.schemas import FormatValidationOut, ObjectMetadataOut, PartitionEntryOut, PartitionSchemeOut, RowCountOut
from api.services.gcp_runtime import GcpRuntime
from api.services.gcs_service import GcsService
from etl_framework.exceptions import (
    FileFormatValidationError,
    GcsObjectNotFoundError,
    ObjectTooLargeError,
    SchemaValidationError,
)
from etl_framework.repository import database as _db_module
from etl_framework.repository.database import Base
from etl_framework.repository.models import AuditEvent
from etl_framework.repository.repository import ConfigRepository, TokenRepository


@pytest.fixture
def db_and_client(monkeypatch):
    from api.main import app

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    monkeypatch.setattr(_db_module, "SessionLocal", SessionLocal)
    with Session(engine) as db:
        raw, _ = TokenRepository(db).create("test")
    with TestClient(app, headers={"Authorization": f"Bearer {raw}"}) as c:
        yield SessionLocal, c


@pytest.fixture(autouse=True)
def mock_service():
    from api.main import app
    from api.routes.gcp_storage import get_gcs_service

    svc = MagicMock()
    svc.metadata.return_value = ObjectMetadataOut(
        bucket="b", key="k", size_bytes=5, last_modified="2026-01-01T00:00:00Z",
        etag="e", storage_class="STANDARD", content_type="text/csv",
    )
    svc.row_count.return_value = RowCountOut(
        bucket="b", key="k", fmt="csv", row_count=3, engine="stream_scan",
    )
    svc.partitions.return_value = PartitionSchemeOut(
        columns=["dt"],
        entries=[PartitionEntryOut(values={"dt": "2026-01-01"}, object_count=2)],
    )
    svc.validate_format.return_value = FormatValidationOut(
        bucket="b", key="k", fmt="csv", parsed=True, schema_ok=True,
    )
    app.dependency_overrides[get_gcs_service] = lambda: svc
    yield svc
    app.dependency_overrides.clear()


def test_metadata_route_and_audit(db_and_client, mock_service):
    SessionLocal, client = db_and_client
    r = client.post("/api/gcp/storage/metadata", json={"config_id": 1, "bucket": "b", "key": "k"})
    assert r.status_code == 200
    assert r.json()["size_bytes"] == 5
    with SessionLocal() as db:
        logs = db.query(AuditEvent).filter(AuditEvent.action == "gcp_storage.check").all()
        assert len(logs) == 1
        assert logs[0].resource_type == "gcp_storage"
        assert logs[0].resource_id == "b"


def test_row_count_partitions_and_validate_routes(db_and_client, mock_service):
    _, client = db_and_client

    r1 = client.post("/api/gcp/storage/row-count", json={"config_id": 1, "bucket": "b", "key": "k", "fmt": "csv"})
    assert r1.status_code == 200
    assert r1.json()["engine"] == "stream_scan"

    r2 = client.post("/api/gcp/storage/partitions", json={"config_id": 1, "bucket": "b", "prefix": "p/"})
    assert r2.status_code == 200
    assert r2.json()["columns"] == ["dt"]

    r3 = client.post("/api/gcp/storage/validate-format", json={"config_id": 1, "bucket": "b", "key": "k", "fmt": "csv"})
    assert r3.status_code == 200
    assert r3.json()["parsed"] is True


def test_gcp_and_google_errors_map_to_400(db_and_client, mock_service):
    from google.api_core.exceptions import Forbidden
    from google.auth.exceptions import RefreshError

    _, client = db_and_client

    mock_service.metadata.side_effect = GcsObjectNotFoundError("b", "missing")
    r = client.post("/api/gcp/storage/metadata", json={"config_id": 1, "bucket": "b", "key": "missing"})
    assert r.status_code == 400
    assert r.json()["detail"]["error_type"] == "GcsObjectNotFoundError"

    mock_service.row_count.side_effect = ObjectTooLargeError(11, 10)
    r = client.post("/api/gcp/storage/row-count", json={"config_id": 1, "bucket": "b", "key": "k", "fmt": "csv"})
    assert r.status_code == 400
    assert r.json()["detail"]["error_type"] == "ObjectTooLargeError"

    mock_service.metadata.side_effect = RefreshError("invalid_grant")
    r = client.post("/api/gcp/storage/metadata", json={"config_id": 1, "bucket": "b", "key": "k"})
    assert r.status_code == 400
    assert r.json()["detail"]["error_type"] == "RefreshError"

    mock_service.metadata.side_effect = Forbidden("permission denied")
    r = client.post("/api/gcp/storage/metadata", json={"config_id": 1, "bucket": "b", "key": "k"})
    assert r.status_code == 400
    assert r.json()["detail"]["error_type"] == "Forbidden"

    mock_service.validate_format.side_effect = FileFormatValidationError("b", "k", "csv", ValueError("bad"), uri_scheme="gs")
    r = client.post("/api/gcp/storage/validate-format", json={"config_id": 1, "bucket": "b", "key": "k", "fmt": "csv"})
    assert r.status_code == 400
    assert r.json()["detail"]["error_type"] == "FileFormatValidationError"


def test_schema_drift_maps_to_400_with_columns(db_and_client, mock_service):
    _, client = db_and_client
    mock_service.validate_format.side_effect = SchemaValidationError(
        "gs://b/k",
        missing_in_target=["email"],
        extra_in_target=["name"],
        type_mismatches=[{"column": "amount", "expected_type": "decimal(12,2)", "actual_type": "string"}],
    )
    r = client.post(
        "/api/gcp/storage/validate-format",
        json={"config_id": 1, "bucket": "b", "key": "k", "fmt": "parquet", "expected_schema": {"id": "int64", "email": "string"}},
    )
    assert r.status_code == 400
    body = r.json()["detail"]
    assert body["error_type"] == "schema_validation"
    assert body["missing_in_target"] == ["email"]
    assert body["extra_in_target"] == ["name"]


def test_gcp_runtime_and_service_missing_config(db_and_client):
    SessionLocal, _ = db_and_client
    with SessionLocal() as db:
        repo = ConfigRepository(db)
        rec = repo.create(
            "qa-gcp",
            "qa",
            {
                "db_host": "h",
                "db_password": "p",
                "gcp_auth": "anonymous",
                "gcp_project": "atom-test",
                "gcp_storage_endpoint_url": "http://127.0.0.1:14443",
            },
        )
        runtime = GcpRuntime(repo)
        assert runtime.config_id(rec.id) == rec.id
        assert runtime.config_id("qa-gcp") == rec.id
        cfg = runtime.config("qa-gcp")
        assert cfg.project == "atom-test"
        client = runtime.storage_client("qa-gcp")
        assert client is not None

        with pytest.raises(HTTPException) as err:
            runtime.env(999)
        assert err.value.status_code == 404

        svc = GcsService(repo)
        with pytest.raises(HTTPException) as svc_err:
            svc.metadata(999, "b", "k")
        assert svc_err.value.status_code == 404


def test_gcp_runtime_storage_client_rejects_non_google_endpoint_with_oauth(db_and_client, monkeypatch):
    from etl_framework.exceptions import GCPCredentialError

    SessionLocal, _ = db_and_client
    monkeypatch.setattr(
        "etl_framework.gcp.storage.GcsClient",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("GcsClient must not be instantiated")),
    )
    with SessionLocal() as db:
        repo = ConfigRepository(db)
        rec = repo.create(
            "bad-gcs-endpoint",
            "qa",
            {
                "db_host": "h",
                "db_password": "p",
                "gcp_auth": "adc",
                "gcp_project": "atom-test",
                "gcp_storage_endpoint_url": "http://127.0.0.1:14443",
            },
        )
        runtime = GcpRuntime(repo)
        with pytest.raises(GCPCredentialError, match=r"googleapis\.com"):
            runtime.storage_client(rec.id)


@pytest.mark.parametrize("exc", [
    UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
    csv.Error("field larger than field limit (131072)"),
    ValueError("bucket is required"),
])
def test_unreadable_files_and_bad_input_give_a_readable_400(db_and_client, mock_service, exc):
    _, client = db_and_client
    mock_service.row_count.side_effect = exc
    r = client.post(
        "/api/gcp/storage/row-count", json={"config_id": 1, "bucket": "b", "key": "k", "fmt": "csv"},
    )
    assert r.status_code == 400
    assert r.json()["detail"] == {"error_type": type(exc).__name__, "message": str(exc)}
