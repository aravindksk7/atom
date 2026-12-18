from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import etl_framework.repository.models  # noqa: F401
from etl_framework.exceptions import GCPCredentialError
from etl_framework.gcp.bigquery import BigQueryResult
from etl_framework.repository import database as _db_module
from etl_framework.repository.database import Base
from etl_framework.repository.models import AuditEvent
from etl_framework.repository.repository import TokenRepository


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
    from api.routes.gcp_bigquery import get_bigquery_service

    svc = MagicMock()
    svc.run_query.return_value = BigQueryResult(
        job_id="bq-job-1",
        state="SUCCEEDED",
        error=None,
        total_bytes_processed=2048,
        total_bytes_billed=10485760,
        cache_hit=False,
        columns=["id"],
        rows=[{"id": 1}],
        total_rows=5,
    )
    app.dependency_overrides[get_bigquery_service] = lambda: svc
    yield svc
    app.dependency_overrides.clear()


def test_query_route_and_audit(db_and_client, mock_service):
    SessionLocal, client = db_and_client
    r = client.post(
        "/api/gcp/bigquery/query",
        json={"config_id": 1, "query": "SELECT id FROM `proj.ds.orders`", "max_rows": 1},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "SUCCEEDED"
    assert body["total_rows"] == 5
    assert body["rows_sampled"] is True
    assert body["dq_metrics"]["row_count"] == 1
    mock_service.run_query.assert_called_once_with(
        1,
        "SELECT id FROM `proj.ds.orders`",
        max_rows=1,
        maximum_bytes_billed=None,
        timeout_seconds=300.0,
        dry_run=False,
    )
    with SessionLocal() as db:
        logs = db.query(AuditEvent).filter(AuditEvent.action == "gcp_bigquery.query").all()
        assert len(logs) == 1
        assert logs[0].resource_type == "gcp_bigquery"


def test_dry_run_route_and_audit(db_and_client, mock_service):
    SessionLocal, client = db_and_client
    mock_service.run_query.return_value = BigQueryResult(
        job_id=None,
        state="SUCCEEDED",
        error=None,
        total_bytes_processed=4096,
        total_bytes_billed=None,
        cache_hit=None,
        columns=[],
        rows=[],
        total_rows=0,
    )
    r = client.post(
        "/api/gcp/bigquery/dry-run",
        json={"config_id": 1, "query": "SELECT * FROM `proj.ds.orders`", "maximum_bytes_billed": 1000000},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total_bytes_processed"] == 4096
    assert body["rows"] == []
    mock_service.run_query.assert_called_once_with(
        1,
        "SELECT * FROM `proj.ds.orders`",
        max_rows=0,
        maximum_bytes_billed=1000000,
        timeout_seconds=300.0,
        dry_run=True,
    )
    with SessionLocal() as db:
        logs = db.query(AuditEvent).filter(AuditEvent.action == "gcp_bigquery.query").all()
        assert len(logs) == 1


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/api/gcp/bigquery/query", {"config_id": 1, "query": ""}),
        ("/api/gcp/bigquery/query", {"config_id": 1, "query": "   "}),
        ("/api/gcp/bigquery/query", {"config_id": 1, "query": "SELECT 1", "max_rows": -1}),
        ("/api/gcp/bigquery/query", {"config_id": 1, "query": "SELECT 1", "maximum_bytes_billed": 0}),
        ("/api/gcp/bigquery/query", {"config_id": 1, "query": "SELECT 1", "maximum_bytes_billed": -5}),
        ("/api/gcp/bigquery/query", {"config_id": 1, "query": "SELECT 1", "maximum_bytes_billed": "abc"}),
        ("/api/gcp/bigquery/query", {"config_id": 1, "query": "SELECT 1", "maximum_bytes_billed": True}),
        ("/api/gcp/bigquery/query", {"config_id": 1, "query": "SELECT 1", "timeout_seconds": 0}),
        ("/api/gcp/bigquery/dry-run", {"config_id": 1, "query": "SELECT 1", "maximum_bytes_billed": 0}),
    ],
)
def test_bigquery_routes_reject_invalid_request_constraints(db_and_client, mock_service, path, payload):
    _, client = db_and_client
    r = client.post(path, json=payload)
    assert r.status_code == 422
    mock_service.run_query.assert_not_called()


def test_bigquery_routes_preserve_404_and_map_errors_to_400(db_and_client, mock_service):
    from google.api_core.exceptions import Forbidden
    from google.auth.exceptions import RefreshError

    _, client = db_and_client

    mock_service.run_query.side_effect = HTTPException(status_code=404, detail="Config not found")
    r404 = client.post("/api/gcp/bigquery/query", json={"config_id": 404, "query": "SELECT 1"})
    assert r404.status_code == 404

    for exc in (
        ValueError("SQL must be read-only"),
        GCPCredentialError("bad creds"),
        RefreshError("invalid_grant"),
        Forbidden("denied"),
        TimeoutError("timed out"),
    ):
        mock_service.run_query.side_effect = exc
        r = client.post("/api/gcp/bigquery/query", json={"config_id": 1, "query": "SELECT 1"})
        assert r.status_code == 400
        assert r.json()["detail"]["error_type"] == type(exc).__name__
