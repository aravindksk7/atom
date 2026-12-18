"""Live-emulator tests for BigQuery against goccy/bigquery-emulator.

Gated by RUN_LIVE_GCP_TESTS=1.
Start emulator: docker compose -f docker-compose.integration.yml up -d bigquery
"""
from __future__ import annotations

import os
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from api.schemas import JobDefinition, RunSettings
from api.services.bigquery_service import BigQueryService
from api.services.gcp_runtime import GcpRuntime
from api.services.run_executor import RunExecutor
from etl_framework.repository import database as _db_module
from etl_framework.repository.database import Base
from etl_framework.repository.repository import ConfigRepository
from etl_framework.runner.state import TestStatus

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_GCP_TESTS") != "1",
    reason="live GCP tests disabled (set RUN_LIVE_GCP_TESTS=1 to enable)",
)


def _wait_for_bigquery(client) -> None:
    deadline = time.monotonic() + 25.0
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            list(client.query("SELECT 1").result(timeout=5))
            return
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5)
    raise RuntimeError(f"bigquery emulator did not become ready: {last_exc}")


@pytest.fixture
def live_env(monkeypatch):
    endpoint = os.environ.get("GCP_BIGQUERY_ENDPOINT_URL", "http://127.0.0.1:19050")
    project = os.environ.get("GCP_PROJECT", "atom-test")

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    with Session(engine) as db:
        rec = ConfigRepository(db).create(
            "live-bq",
            "qa",
            {
                "db_host": "localhost",
                "db_password": "pw",
                "gcp_auth": "anonymous",
                "gcp_project": project,
                "gcp_bigquery_endpoint_url": endpoint,
            },
        )
        client = GcpRuntime(ConfigRepository(db)).bigquery_client(rec.id)
        _wait_for_bigquery(client)
        yield db, rec.id


def test_live_bigquery_pass_too_few_rows_and_invalid_sql(live_env):
    db, config_id = live_env
    ex = RunExecutor(
        db=db,
        run_id="live-bq-1",
        source_env="qa",
        target_env="",
        job_sequence=[],
        run_settings=RunSettings(use_live_connections=True),
    )

    passed = ex._execute_bigquery_query(
        JobDefinition(
            name="bq_orders_pass",
            job_type="bigquery_query",
            params={
                "config_id": config_id,
                "query": "SELECT id, sku, amount FROM `atom-test.e2e_raw.orders` ORDER BY id",
                "min_rows": 3,
                "max_rows_assert": 3,
                "metric_assertions": {
                    "null_counts.id": 0,
                    "numeric.amount.min": 25.5,
                    "numeric.amount.max": 75.0,
                },
            },
        )
    )
    assert passed.status == TestStatus.PASSED
    assert passed.source_row_count == 3

    too_few = ex._execute_bigquery_query(
        JobDefinition(
            name="bq_orders_min_fail",
            job_type="bigquery_query",
            params={
                "config_id": config_id,
                "query": "SELECT id FROM `atom-test.e2e_raw.orders`",
                "min_rows": 10,
            },
        )
    )
    assert too_few.status == TestStatus.FAILED
    assert too_few.mismatches[0].mismatch_type == "bigquery_row_count_below_min"

    invalid_sql = ex._execute_bigquery_query(
        JobDefinition(
            name="bq_invalid_sql",
            job_type="bigquery_query",
            params={
                "config_id": config_id,
                "query": "SELECT * FROM `atom-test.e2e_raw.does_not_exist`",
            },
        )
    )
    assert invalid_sql.status == TestStatus.FAILED
    assert invalid_sql.mismatches[0].mismatch_type == "bigquery_status_mismatch"

    expected_fail = ex._execute_bigquery_query(
        JobDefinition(
            name="bq_expected_fail",
            job_type="bigquery_query",
            params={
                "config_id": config_id,
                "query": "SELECT * FROM `atom-test.e2e_raw.does_not_exist`",
                "expected_status": "FAILED",
            },
        )
    )
    assert expected_fail.status == TestStatus.PASSED


def test_live_bigquery_dry_run(live_env):
    db, config_id = live_env
    svc = BigQueryService(ConfigRepository(db))
    try:
        res = svc.run_query(
            config_id,
            "SELECT id, amount FROM `atom-test.e2e_raw.orders`",
            dry_run=True,
        )
    except Exception as exc:
        pytest.skip(f"bigquery-emulator unsupported gap: dry_run raised {type(exc).__name__}: {exc}")
    if res.state != "SUCCEEDED" or res.total_bytes_processed is None:
        pytest.skip(
            f"bigquery-emulator unsupported gap: dry_run did not report bytes processed (state={res.state}, bytes={res.total_bytes_processed})"
        )
    assert res.rows == []
    assert res.total_bytes_processed >= 0


def test_live_bigquery_bytes_processed(live_env):
    db, config_id = live_env
    svc = BigQueryService(ConfigRepository(db))
    res = svc.run_query(config_id, "SELECT id, amount FROM `atom-test.e2e_raw.orders`")
    assert res.state == "SUCCEEDED"
    if res.total_bytes_processed is None:
        pytest.skip("bigquery-emulator unsupported gap: total_bytes_processed is None on query result")
    assert res.total_bytes_processed >= 0


def test_live_bigquery_billing_limit(live_env):
    db, config_id = live_env
    svc = BigQueryService(ConfigRepository(db))
    res = svc.run_query(
        config_id,
        "SELECT id, sku, amount FROM `atom-test.e2e_raw.orders`",
        maximum_bytes_billed=1,
    )
    if res.state == "SUCCEEDED":
        pytest.skip("bigquery-emulator unsupported gap: maximum_bytes_billed is not enforced by emulator")
    assert res.state == "FAILED"
