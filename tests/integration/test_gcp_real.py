"""Opt-in integration tests against a real Google Cloud project.

Skipped unless ATOM_GCP_LIVE=1. All project, environment, bucket, object key,
DAG, and SQL query values are read strictly from environment variables so no
GCP identifiers, URLs, or credentials are stored or logged in this file.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from api.services.aws_airflow_service import AwsAirflowService
from api.services.bigquery_service import BigQueryService
from api.services.gcp_runtime import GcpRuntime
from etl_framework.gcp.row_count import count_rows
from etl_framework.repository import database as _db_module
from etl_framework.repository.database import Base
from etl_framework.repository.repository import ConfigRepository

pytestmark = pytest.mark.skipif(
    os.environ.get("ATOM_GCP_LIVE") != "1",
    reason="real GCP project tests disabled (set ATOM_GCP_LIVE=1 to enable)",
)


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        pytest.skip(f"required environment variable {name} is not set")
    return value


def _infer_gcs_format(key: str) -> str:
    explicit = os.environ.get("ATOM_GCP_GCS_FMT", "").strip().lower()
    if explicit:
        return explicit
    suffix = Path(key).suffix.lstrip(".").lower()
    if suffix in {"csv", "json", "parquet", "orc"}:
        return suffix
    return "csv"


@pytest.fixture
def gcp_real_env(monkeypatch):
    project = _require_env("ATOM_GCP_PROJECT")
    gcp_auth = os.environ.get("ATOM_GCP_AUTH", "adc").strip() or "adc"
    config_data: dict[str, object] = {
        "db_host": "localhost",
        "db_password": "unused",
        "gcp_auth": gcp_auth,
        "gcp_project": project,
        "airflow_auth": "google",
    }
    location = os.environ.get("ATOM_GCP_LOCATION", "").strip()
    if location:
        config_data["gcp_location"] = location
    impersonate_sa = os.environ.get("ATOM_GCP_IMPERSONATE_SA", "").strip()
    if impersonate_sa:
        config_data["gcp_impersonate_service_account"] = impersonate_sa
    if gcp_auth == "credentials_json":
        config_data["gcp_credentials_json"] = _require_env("ATOM_GCP_CREDENTIALS_JSON")
    composer_env = os.environ.get("ATOM_GCP_COMPOSER_ENV", "").strip()
    if composer_env:
        config_data["composer_environment"] = composer_env
    airflow_url = os.environ.get("ATOM_GCP_AIRFLOW_URL", "").strip()
    if airflow_url:
        config_data["airflow_url"] = airflow_url

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    with Session(engine) as db:
        repo = ConfigRepository(db)
        rec = repo.create("real-gcp-live", "prod", config_data)
        yield repo, rec.id


def test_real_composer_lists_dags_and_triggers_dag(gcp_real_env) -> None:
    repo, config_id = gcp_real_env
    if not os.environ.get("ATOM_GCP_COMPOSER_ENV", "").strip() and not os.environ.get("ATOM_GCP_AIRFLOW_URL", "").strip():
        pytest.skip("neither ATOM_GCP_COMPOSER_ENV nor ATOM_GCP_AIRFLOW_URL is set")
    dag_id = _require_env("ATOM_GCP_COMPOSER_DAG_ID")

    svc = AwsAirflowService(config_repo=repo)
    dags = svc.list_dags(config_id)
    assert isinstance(dags, list)
    assert any(d.get("dag_id") == dag_id for d in dags), "expected configured DAG to be listed by Composer"

    triggered = svc.trigger_dag(config_id, dag_id)
    assert bool(triggered.get("dag_run_id")), "expected Composer trigger to return a dag_run_id"
    assert triggered.get("dag_id") == dag_id


def test_real_gcs_row_count(gcp_real_env) -> None:
    repo, config_id = gcp_real_env
    bucket = _require_env("ATOM_GCP_GCS_BUCKET")
    key = _require_env("ATOM_GCP_GCS_KEY")
    fmt = _infer_gcs_format(key)

    client = GcpRuntime(repo).storage_client(config_id)
    result = count_rows(client, bucket, key, fmt)
    assert result.row_count >= 0
    assert result.fmt == fmt


def test_real_bigquery_dry_run_and_billing_limit(gcp_real_env) -> None:
    repo, config_id = gcp_real_env
    query = _require_env("ATOM_GCP_BQ_QUERY")
    billing_query = os.environ.get("ATOM_GCP_BQ_BILLING_TEST_QUERY", "").strip() or query

    svc = BigQueryService(repo)
    dry = svc.run_query(config_id, query, dry_run=True)
    assert dry.state == "SUCCEEDED", "expected BigQuery dry run to succeed"
    assert dry.total_bytes_processed is not None and dry.total_bytes_processed >= 0
    assert dry.rows == []

    refused = svc.run_query(config_id, billing_query, maximum_bytes_billed=1)
    assert refused.state == "FAILED", "expected Google BigQuery to refuse a query exceeding maximum_bytes_billed=1"
    assert bool(refused.error)
