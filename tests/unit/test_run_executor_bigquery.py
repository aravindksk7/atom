from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from api.schemas import JobDefinition, RunSettings
from api.services.job_env_validation import SINGLE_ENV_JOB_TYPES
from api.services.run_executor import RunExecutor
from api.services.run_timing import job_family
from etl_framework.exceptions import GCPCredentialError
from etl_framework.gcp.bigquery import BigQueryResult
from etl_framework.repository.database import Base
from etl_framework.runner.job_validation import validate_job_definition
from etl_framework.runner.state import TestStatus


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db


def executor(db_session):
    return RunExecutor(
        db=db_session,
        run_id="run-1",
        source_env="qa",
        target_env="",
        job_sequence=[],
        run_settings=RunSettings(use_live_connections=True),
    )


def job(params=None):
    p = {"config_id": 1, "query": "SELECT id, amount FROM `proj.ds.orders`"}
    if params:
        p.update(params)
    return JobDefinition(name="bq_orders", job_type="bigquery_query", params=p)


def bq_result(
    *,
    state="SUCCEEDED",
    error=None,
    rows=None,
    columns=None,
    total_rows=None,
    total_bytes_processed=2048,
    total_bytes_billed=10485760,
):
    if rows is None:
        rows = [{"id": 1, "amount": 10.5}, {"id": 2, "amount": 20.5}]
    if columns is None:
        columns = list(rows[0].keys()) if rows else []
    if total_rows is None:
        total_rows = len(rows)
    return BigQueryResult(
        job_id="bq-job-1",
        state=state,
        error=error,
        total_bytes_processed=total_bytes_processed,
        total_bytes_billed=total_bytes_billed,
        cache_hit=False,
        columns=columns,
        rows=rows,
        total_rows=total_rows,
    )


def test_bigquery_job_registered_in_validation_timing_and_env():
    assert "bigquery_query" in SINGLE_ENV_JOB_TYPES
    assert job_family("bigquery_query") == job_family("aws_athena_query")
    issues = validate_job_definition(
        {
            "name": "bq_orders",
            "job_type": "bigquery_query",
            "params": {
                "config_id": 1,
                "query": "SELECT * FROM `proj.ds.orders`",
                "min_rows": 1,
                "max_rows_assert": 100,
                "maximum_bytes_billed": 10485760,
                "expected_status": "SUCCEEDED",
            },
        }
    )
    assert issues == []


def test_execute_bigquery_query_passes_with_sampled_rows_and_total_rows(monkeypatch, db_session):
    sampled_rows = [{"id": i, "amount": float(i)} for i in range(100)]
    res = bq_result(rows=sampled_rows, total_rows=5000)
    monkeypatch.setattr(
        "api.services.run_executor.BigQueryService",
        lambda repo: SimpleNamespace(run_query=lambda *a, **k: res),
    )

    result = executor(db_session)._execute_bigquery_query(
        job({"max_rows": 100, "min_rows": 1000, "metric_assertions": {"null_counts.id": 0}})
    )

    assert result.status == TestStatus.PASSED
    assert result.source_row_count == 5000
    metrics = result.mismatch_summary["bigquery"]
    assert metrics["total_rows"] == 5000
    assert metrics["rows_sampled"] is True
    assert metrics["job_id"] == "bq-job-1"


def test_execute_bigquery_query_fails_row_count_and_metric_assertions(monkeypatch, db_session):
    res = bq_result(rows=[{"id": 1, "amount": None}], total_rows=1)
    monkeypatch.setattr(
        "api.services.run_executor.BigQueryService",
        lambda repo: SimpleNamespace(run_query=lambda *a, **k: res),
    )

    result = executor(db_session)._execute_bigquery_query(
        job({"min_rows": 5, "metric_assertions": {"null_counts.amount": 0}})
    )

    assert result.status == TestStatus.FAILED
    assert {m.mismatch_type for m in result.mismatches} == {
        "bigquery_row_count_below_min",
        "bigquery_metric_mismatch",
    }


def test_execute_bigquery_query_max_rows_assert_uses_total_rows(monkeypatch, db_session):
    sampled_rows = [{"id": i} for i in range(100)]
    res = bq_result(rows=sampled_rows, total_rows=5000)
    monkeypatch.setattr(
        "api.services.run_executor.BigQueryService",
        lambda repo: SimpleNamespace(run_query=lambda *a, **k: res),
    )

    result = executor(db_session)._execute_bigquery_query(job({"max_rows": 100, "max_rows_assert": 4000}))

    assert result.status == TestStatus.FAILED
    assert result.mismatches[0].mismatch_type == "bigquery_row_count_above_max"
    assert result.mismatches[0].target_value == 5000


def test_execute_bigquery_query_failed_state_matches_expected_status(monkeypatch, db_session):
    res = bq_result(state="FAILED", error="Syntax error", rows=[], columns=[], total_rows=0)
    monkeypatch.setattr(
        "api.services.run_executor.BigQueryService",
        lambda repo: SimpleNamespace(run_query=lambda *a, **k: res),
    )

    passed = executor(db_session)._execute_bigquery_query(job({"expected_status": "FAILED"}))
    assert passed.status == TestStatus.PASSED
    assert passed.mismatches == []

    failed = executor(db_session)._execute_bigquery_query(job())
    assert failed.status == TestStatus.FAILED
    assert failed.mismatches[0].mismatch_type == "bigquery_status_mismatch"


def test_execute_bigquery_query_auth_network_and_timeout_produce_error_never_failed(monkeypatch, db_session):
    from google.api_core.exceptions import Forbidden
    from google.auth.exceptions import RefreshError

    for exc in (
        GCPCredentialError("missing creds"),
        RefreshError("invalid_grant"),
        Forbidden("permission denied"),
        ConnectionError("connection reset"),
        TimeoutError("timed out"),
    ):
        def fail(*a, _exc=exc, **k):
            raise _exc

        monkeypatch.setattr(
            "api.services.run_executor.BigQueryService",
            lambda repo, _fail=fail: SimpleNamespace(run_query=_fail),
        )
        result = executor(db_session)._execute_bigquery_query(job({"expected_status": "FAILED"}))
        assert result.status == TestStatus.ERROR
        assert result.mismatches[0].mismatch_type == "bigquery_error"


def test_execute_bigquery_query_zero_billing_limit_forwarded_and_errors(monkeypatch, db_session):
    seen = {}

    def spy_run_query(config_ref, query, **kwargs):
        seen.update(kwargs)
        raise ValueError("maximum_bytes_billed must be a positive integer")

    monkeypatch.setattr(
        "api.services.run_executor.BigQueryService",
        lambda repo: SimpleNamespace(run_query=spy_run_query),
    )

    result = executor(db_session)._execute_bigquery_query(job({"maximum_bytes_billed": 0}))
    assert seen["maximum_bytes_billed"] == 0
    assert result.status == TestStatus.ERROR
    assert result.mismatches[0].mismatch_type == "bigquery_error"


def test_execute_bigquery_query_stored_metrics_survive_json_dumps(monkeypatch, db_session):
    rows = [
        {
            "amt": Decimal("12.34"),
            "d": date(2026, 9, 15),
            "dt": datetime(2026, 9, 15, 10, 0, tzinfo=timezone.utc),
            "raw": b"\x01\x02",
            "flt": float("nan"),
            "rec": {"a": 1},
            "arr": [1, 2],
        }
    ]
    res = bq_result(rows=rows, total_rows=1)
    monkeypatch.setattr(
        "api.services.run_executor.BigQueryService",
        lambda repo: SimpleNamespace(run_query=lambda *a, **k: res),
    )

    result = executor(db_session)._execute_bigquery_query(job())
    assert result.status == TestStatus.PASSED
    json.dumps(result.mismatch_summary, allow_nan=False)
