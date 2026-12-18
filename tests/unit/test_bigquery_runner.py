from __future__ import annotations

import ast
import concurrent.futures
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from api.services.aws_athena_service import compute_dq_metrics
from api.services.bigquery_service import BigQueryService
from api.services.gcp_runtime import GcpRuntime
from etl_framework.exceptions import GCPCredentialError
from etl_framework.gcp.bigquery import BigQueryResult, BigQueryRunner
from etl_framework.repository.database import Base
from etl_framework.repository.repository import ConfigRepository


class FakeRowIterator:
    """Mimics BigQuery RowIterator with schema, total_rows, and lazy page tracking."""

    def __init__(self, rows, *, schema_names=None, total_rows=None, fail_after=None):
        self._rows = list(rows)
        self.schema = [SimpleNamespace(name=n) for n in (schema_names or [])]
        self.total_rows = total_rows if total_rows is not None else len(self._rows)
        self._fail_after = fail_after
        self.iterated = 0

    def __iter__(self):
        for idx, row in enumerate(self._rows):
            if self._fail_after is not None and idx >= self._fail_after:
                raise AssertionError(f"iterated past limit ({idx} >= {self._fail_after}); extra pages fetched")
            self.iterated += 1
            yield row

    def to_dataframe(self, *args, **kwargs):
        raise AssertionError("BigQuery Storage API / to_dataframe must not be used")

    def to_arrow(self, *args, **kwargs):
        raise AssertionError("BigQuery Storage API / to_arrow must not be used")


class FakeQueryJob:
    def __init__(
        self,
        *,
        job_id="bq-job-1",
        rows=None,
        schema_names=None,
        total_rows=None,
        total_bytes_processed=2048,
        total_bytes_billed=10485760,
        cache_hit=False,
        error_result=None,
        result_exc=None,
        fail_after=None,
        dry_run=False,
    ):
        self.job_id = job_id
        self._rows = rows if rows is not None else []
        self._schema_names = schema_names
        self._total_rows = total_rows
        self.total_bytes_processed = total_bytes_processed
        self.total_bytes_billed = total_bytes_billed
        self.cache_hit = cache_hit
        self.error_result = error_result
        self._result_exc = result_exc
        self._fail_after = fail_after
        self.dry_run = dry_run
        self.cancelled = False
        self.result_timeouts = []

    def result(self, timeout=None, **kwargs):
        self.result_timeouts.append(timeout)
        if self._result_exc is not None:
            raise self._result_exc
        return FakeRowIterator(
            self._rows,
            schema_names=self._schema_names,
            total_rows=self._total_rows,
            fail_after=self._fail_after,
        )

    def cancel(self):
        self.cancelled = True


class FakeBigQueryClient:
    def __init__(self, job: FakeQueryJob | None = None, query_exc: Exception | None = None):
        self.job = job or FakeQueryJob()
        self.query_exc = query_exc
        self.calls = []

    def query(self, query, job_config=None, location=None, **kwargs):
        self.calls.append({"query": query, "job_config": job_config, "location": location})
        if self.query_exc is not None:
            raise self.query_exc
        return self.job


@pytest.fixture
def config_repo():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield ConfigRepository(db)


def _create_gcp_config(config_repo: ConfigRepository, **overrides):
    data = {
        "db_host": "localhost",
        "db_password": "unused",
        "gcp_auth": "anonymous",
        "gcp_project": "atom-test",
        "gcp_location": "US",
        "gcp_bigquery_endpoint_url": "http://127.0.0.1:19050",
    }
    data.update(overrides)
    return config_repo.create("gcp-bq", "qa", data)


def test_google_imports_are_lazy():
    root = Path(__file__).resolve().parents[2]
    for rel in (
        "etl_framework/gcp/bigquery.py",
        "api/services/bigquery_service.py",
        "api/routes/gcp_bigquery.py",
        "api/services/gcp_runtime.py",
    ):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("google"), f"Top-level google import in {rel}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("google"), f"Top-level google import in {rel}"


def test_maximum_bytes_billed_always_set_from_override_or_config(config_repo):
    cfg = _create_gcp_config(config_repo)
    fake_client = FakeBigQueryClient(FakeQueryJob(rows=[{"id": 1}], schema_names=["id"]))
    svc = BigQueryService(config_repo)
    svc._client_override = fake_client

    svc.run_query(cfg.id, "SELECT 1 AS id")
    assert fake_client.calls[-1]["job_config"].maximum_bytes_billed == 10737418240

    svc.run_query(cfg.id, "SELECT 1 AS id", maximum_bytes_billed=50_000_000)
    assert fake_client.calls[-1]["job_config"].maximum_bytes_billed == 50_000_000


@pytest.mark.parametrize("bad_limit", [0, -1, -100, "abc", "", True, False, 1.5])
def test_invalid_maximum_bytes_billed_rejected_before_building_client(config_repo, monkeypatch, bad_limit):
    cfg = _create_gcp_config(config_repo)
    svc = BigQueryService(config_repo)
    monkeypatch.setattr(
        svc._runtime,
        "bigquery_client",
        lambda ref: (_ for _ in ()).throw(AssertionError("client should not be built")),
    )
    with pytest.raises(ValueError, match="maximum_bytes_billed"):
        svc.run_query(cfg.id, "SELECT 1", maximum_bytes_billed=bad_limit)


@pytest.mark.parametrize("bad_limit", [0, -5, "abc", None, True, False, 1.5])
def test_runner_rejects_invalid_maximum_bytes_billed(bad_limit):
    client = FakeBigQueryClient()
    with pytest.raises(ValueError, match="maximum_bytes_billed"):
        BigQueryRunner(client).run("SELECT 1", maximum_bytes_billed=bad_limit)
    assert client.calls == []


@pytest.mark.parametrize(
    "bad_sql",
    [
        "DELETE FROM `proj.ds.table` WHERE id = 1",
        "CREATE TABLE `proj.ds.new_table` (id INT64)",
        "SELECT 1; DROP TABLE `proj.ds.table`",
        "",
    ],
)
def test_mutating_or_multi_statement_sql_rejected_before_building_client(config_repo, monkeypatch, bad_sql):
    cfg = _create_gcp_config(config_repo)
    svc = BigQueryService(config_repo)
    monkeypatch.setattr(
        svc._runtime,
        "bigquery_client",
        lambda ref: (_ for _ in ()).throw(AssertionError("client should not be built")),
    )
    with pytest.raises(ValueError):
        svc.run_query(cfg.id, bad_sql)


def test_backtick_quoted_project_dataset_table_accepted():
    client = FakeBigQueryClient(FakeQueryJob(rows=[{"id": 1}], schema_names=["id"]))
    res = BigQueryRunner(client).run(
        "SELECT id FROM `proj.ds.table` WHERE id > 0",
        maximum_bytes_billed=1024,
    )
    assert res.state == "SUCCEEDED"
    assert res.total_rows == 1


def test_sampling_keeps_max_rows_and_preserves_total_rows_without_full_iteration():
    rows = [{"id": i} for i in range(5000)]
    job = FakeQueryJob(rows=rows, schema_names=["id"], total_rows=5000, fail_after=100)
    client = FakeBigQueryClient(job)

    res = BigQueryRunner(client).run("SELECT id FROM t", maximum_bytes_billed=10_000, max_rows=100)

    assert res.state == "SUCCEEDED"
    assert len(res.rows) == 100
    assert res.total_rows == 5000
    assert res.rows[0] == {"id": 0}
    assert res.rows[-1] == {"id": 99}


def test_bad_request_and_error_result_produce_failed_state():
    from google.api_core.exceptions import BadRequest

    client_bad = FakeBigQueryClient(FakeQueryJob(result_exc=BadRequest("Syntax error near FROM")))
    res1 = BigQueryRunner(client_bad).run("SELECT FROM", maximum_bytes_billed=1024)
    assert res1.state == "FAILED"
    assert "Syntax error" in (res1.error or "")

    client_err = FakeBigQueryClient(
        FakeQueryJob(error_result={"reason": "billingTierLimitExceeded", "message": "Query exceeded limit"})
    )
    res2 = BigQueryRunner(client_err).run("SELECT 1", maximum_bytes_billed=1024)
    assert res2.state == "FAILED"
    assert "Query exceeded limit" in (res2.error or "")


def test_auth_permission_and_network_errors_raise_never_failed():
    from google.api_core.exceptions import Forbidden, ServiceUnavailable
    from google.auth.exceptions import RefreshError

    for exc in (
        GCPCredentialError("bad creds"),
        RefreshError("token expired"),
        Forbidden("access denied"),
        ServiceUnavailable("503"),
        ConnectionError("network down"),
    ):
        client = FakeBigQueryClient(query_exc=exc)
        with pytest.raises(type(exc)):
            BigQueryRunner(client).run("SELECT 1", maximum_bytes_billed=1024)


def test_timeout_cancels_bigquery_job_and_raises_timeout():
    job = FakeQueryJob(result_exc=concurrent.futures.TimeoutError("timed out"))
    client = FakeBigQueryClient(job)

    with pytest.raises(TimeoutError):
        BigQueryRunner(client).run("SELECT 1", maximum_bytes_billed=1024, timeout_seconds=2.5)

    assert job.cancelled is True
    assert job.result_timeouts == [2.5]


def test_dry_run_returns_bytes_processed_and_no_rows():
    job = FakeQueryJob(job_id=None, total_bytes_processed=123456, dry_run=True)
    client = FakeBigQueryClient(job)

    res = BigQueryRunner(client).run("SELECT * FROM `p.d.t`", maximum_bytes_billed=10_000_000, dry_run=True)

    assert client.calls[-1]["job_config"].dry_run is True
    assert res.state == "SUCCEEDED"
    assert res.total_bytes_processed == 123456
    assert res.rows == []
    assert res.total_rows == 0


def test_bigquery_types_survive_compute_dq_metrics_and_json_dumps():
    raw_rows = [
        {
            "dec_col": Decimal("12.34"),
            "date_col": date(2026, 9, 15),
            "dt_col": datetime(2026, 9, 15, 8, 30, tzinfo=timezone.utc),
            "bytes_col": b"\xde\xad\xbe\xef",
            "nan_col": float("nan"),
            "inf_col": float("inf"),
            "bool_col": True,
            "rec_col": {"b": 2, "a": 1},
            "arr_col": [1, "x", {"k": Decimal("2.5")}],
        },
        {
            "dec_col": Decimal("20.00"),
            "date_col": date(2026, 9, 16),
            "dt_col": datetime(2026, 9, 16, 9, 0, tzinfo=timezone.utc),
            "bytes_col": b"\x00\x01",
            "nan_col": 1.5,
            "inf_col": 2.0,
            "bool_col": False,
            "rec_col": {"a": 1, "b": 2},
            "arr_col": [1, "x", {"k": Decimal("2.5")}],
        },
    ]

    metrics = compute_dq_metrics(raw_rows)
    encoded = json.dumps(metrics, allow_nan=False)
    decoded = json.loads(encoded)

    assert decoded["row_count"] == 2
    assert decoded["numeric"]["dec_col"] == {"min": 12.34, "max": 20.0, "avg": 16.17}
    assert "bool_col" not in decoded["numeric"]
    assert "nan_col" not in decoded["numeric"]
    assert "inf_col" not in decoded["numeric"]
    assert decoded["distinct_counts"]["rec_col"] == 1
    assert decoded["distinct_counts"]["arr_col"] == 1

    # Also verify BigQueryRunner sanitizes result.rows cleanly for JSON.
    client = FakeBigQueryClient(FakeQueryJob(rows=raw_rows, schema_names=list(raw_rows[0].keys())))
    res = BigQueryRunner(client).run("SELECT * FROM t", maximum_bytes_billed=1024)
    json.dumps(res.rows, allow_nan=False)
    metrics_from_result = compute_dq_metrics(res.rows)
    json.dumps(metrics_from_result, allow_nan=False)


def test_gcp_runtime_bigquery_client_uses_client_options_not_env_var(config_repo, monkeypatch):
    monkeypatch.delenv("BIGQUERY_EMULATOR_HOST", raising=False)
    cfg = _create_gcp_config(config_repo, gcp_bigquery_endpoint_url="http://127.0.0.1:19050")
    client = GcpRuntime(config_repo).bigquery_client(cfg.id)
    assert client._connection.API_BASE_URL == "http://127.0.0.1:19050"
    import os
    assert "BIGQUERY_EMULATOR_HOST" not in os.environ


def test_gcp_runtime_bigquery_client_rejects_non_google_endpoint_with_oauth(config_repo, monkeypatch):
    import google.cloud.bigquery as bigquery_mod

    monkeypatch.setattr(
        bigquery_mod,
        "Client",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("bigquery.Client must not be instantiated")),
    )
    cfg = _create_gcp_config(
        config_repo,
        gcp_auth="adc",
        gcp_bigquery_endpoint_url="http://127.0.0.1:19050",
    )
    with pytest.raises(GCPCredentialError, match=r"googleapis\.com"):
        GcpRuntime(config_repo).bigquery_client(cfg.id)


def test_backtick_quoted_keywords_and_dashes_accepted_by_bigquery_runner():
    client = FakeBigQueryClient(FakeQueryJob(rows=[{"delete": 1}], schema_names=["delete"]))
    res = BigQueryRunner(client).run(
        "SELECT `delete`, `create` FROM `proj-1.update.tbl--name`",
        maximum_bytes_billed=1024,
    )
    assert res.state == "SUCCEEDED"

    with pytest.raises(ValueError, match="read-only"):
        BigQueryRunner(client).run(
            "SELECT * FROM `unclosed",
            maximum_bytes_billed=1024,
        )


@pytest.mark.parametrize("bad_sql", [
    "SELECT 1 # '\n; DELETE FROM t WHERE true; SELECT 1 # '",
    "SELECT '''a'b'''; DELETE FROM t WHERE true; SELECT '''a'b'''",
])
def test_statements_hidden_by_bigquery_syntax_never_reach_google(config_repo, monkeypatch, bad_sql):
    from etl_framework.runner.job_validation import validate_job_definition

    cfg = _create_gcp_config(config_repo)
    built = []
    monkeypatch.setattr(GcpRuntime, "bigquery_client", lambda self, ref: built.append(ref))
    with pytest.raises(ValueError, match="read-only"):
        BigQueryService(config_repo).run_query(cfg.id, bad_sql)
    client = FakeBigQueryClient()
    with pytest.raises(ValueError, match="read-only"):
        BigQueryRunner(client).run(bad_sql, maximum_bytes_billed=1)
    assert built == []
    issues = validate_job_definition(
        {"name": "j", "job_type": "bigquery_query", "params": {"config_id": cfg.id, "query": bad_sql}}
    )
    assert any(i.field == "params.query" for i in issues)


def test_missing_project_names_the_field_to_fill(config_repo, monkeypatch):
    import google.auth
    from google.auth.exceptions import DefaultCredentialsError

    def no_adc(*args, **kwargs):
        raise DefaultCredentialsError("no ADC")

    monkeypatch.setattr(google.auth, "default", no_adc)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    cfg = _create_gcp_config(
        config_repo, gcp_auth="anonymous", gcp_project="", gcp_bigquery_endpoint_url="http://127.0.0.1:19050",
    )
    with pytest.raises(GCPCredentialError, match="gcp_project"):
        GcpRuntime(config_repo).bigquery_client(cfg.id)


class _JobFailingWhileRunning(FakeQueryJob):
    """Like the library: the job's error is known only once result() raises."""

    def __init__(self, reason, exc):
        super().__init__(result_exc=exc)
        self._reason = reason

    def result(self, timeout=None, **kwargs):
        self.error_result = {"reason": self._reason, "message": str(self._result_exc)}
        return super().result(timeout=timeout, **kwargs)


def test_query_over_its_byte_limit_fails_instead_of_erroring():
    from google.api_core.exceptions import InternalServerError

    job = _JobFailingWhileRunning(
        "bytesBilledLimitExceeded", InternalServerError("Query exceeded limit for bytes billed: 10"),
    )
    result = BigQueryRunner(FakeBigQueryClient(job)).run("SELECT 1", maximum_bytes_billed=10)
    assert result.state == "FAILED"
    assert "bytes billed" in result.error


def test_a_google_outage_still_raises():
    from google.api_core.exceptions import InternalServerError

    job = _JobFailingWhileRunning("backendError", InternalServerError("try again"))
    with pytest.raises(InternalServerError):
        BigQueryRunner(FakeBigQueryClient(job)).run("SELECT 1", maximum_bytes_billed=10)


def test_long_decimals_keep_every_digit():
    long = Decimal("12345678901234567.89")
    job = FakeQueryJob(rows=[{"amount": long, "parts": [{"v": long}], "short": Decimal("12.34")}])
    row = BigQueryRunner(FakeBigQueryClient(job)).run("SELECT 1", maximum_bytes_billed=10).rows[0]
    assert row == {"amount": str(long), "parts": [{"v": str(long)}], "short": 12.34}
