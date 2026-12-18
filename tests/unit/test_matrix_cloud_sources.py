from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.schemas import DataSourceSpec, MatrixCompareRequest
from api.services import compare_service as compare_service_module
from api.services.compare_service import CompareService
from etl_framework.gcp.bigquery import BigQueryResult
from etl_framework.reconciliation.data_sources import extract_data_source
from etl_framework.reconciliation.pass_rules import ActiveRule, ActiveRules, PassRuleDefinition
from etl_framework.repository.database import Base
from etl_framework.repository.repository import ConfigRepository


def _make_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


class _SlowFakeAthenaClient:
    """Fake Athena boto3 client supporting configurable RUNNING states, >100 rows, and ColumnInfo."""

    def __init__(
        self,
        rows: list[dict[str, str | None]],
        *,
        column_types: dict[str, str] | None = None,
        running_polls: int = 0,
    ) -> None:
        self._rows = rows
        self._column_types = column_types or {}
        self._running_polls = running_polls
        self.status_calls = 0
        self.queries: list[str] = []

    def start_query_execution(self, **kwargs):
        self.queries.append(kwargs["QueryString"])
        return {"QueryExecutionId": "qid-matrix-1"}

    def get_query_execution(self, QueryExecutionId: str):
        self.status_calls += 1
        state = "RUNNING" if self.status_calls <= self._running_polls else "SUCCEEDED"
        return {
            "QueryExecution": {
                "QueryExecutionId": QueryExecutionId,
                "Status": {"State": state},
                "Statistics": {},
            }
        }

    def get_query_results(self, QueryExecutionId: str, MaxResults: int = 100, NextToken: str | None = None):
        cols = list(self._rows[0].keys()) if self._rows else list(self._column_types.keys())
        offset = int(NextToken or "0")
        page_size = MaxResults - (1 if offset == 0 else 0)
        chunk = self._rows[offset : offset + max(page_size, 0)]
        raw_rows = []
        if offset == 0:
            raw_rows.append({"Data": [{"VarCharValue": c} for c in cols]})
        for row in chunk:
            raw_rows.append({
                "Data": [
                    {} if row.get(c) is None else {"VarCharValue": str(row[c])}
                    for c in cols
                ]
            })
        next_offset = offset + len(chunk)
        result: dict = {
            "ResultSet": {
                "Rows": raw_rows,
            }
        }
        if offset == 0 and self._column_types:
            result["ResultSet"]["ResultSetMetadata"] = {
                "ColumnInfo": [
                    {"Name": c, "Type": self._column_types.get(c, "varchar")}
                    for c in cols
                ]
            }
        if next_offset < len(self._rows):
            result["NextToken"] = str(next_offset)
        return result


def test_bigquery_source_reads_every_row(monkeypatch) -> None:
    db = _make_db()
    try:
        repo = ConfigRepository(db)
        cfg = repo.create(
            "gcp-bq",
            "qa",
            {"db_host": "localhost", "db_password": "pw", "gcp_auth": "anonymous", "gcp_project": "proj"},
        )
        rows = [{"id": i, "sku": f"S{i:03d}"} for i in range(250)]
        captured: dict = {}

        def fake_run_query(self, config_ref, query, *, max_rows=100, maximum_bytes_billed=None, timeout_seconds=300, dry_run=False):
            captured["config_ref"] = config_ref
            captured["query"] = query
            captured["max_rows"] = max_rows
            return BigQueryResult(
                job_id="bq-1",
                state="SUCCEEDED",
                error=None,
                total_bytes_processed=1024,
                total_bytes_billed=1024,
                cache_hit=False,
                columns=["id", "sku"],
                rows=rows,
                total_rows=len(rows),
            )

        monkeypatch.setattr("api.services.bigquery_service.BigQueryService.run_query", fake_run_query)

        svc = CompareService(db, repo)
        resolved = svc._resolve_source_spec({
            "source_type": "gcp_bigquery",
            "config_id": cfg.id,
            "query_or_table": "SELECT id, sku FROM `proj.ds.orders`",
        })
        df = extract_data_source(resolved)
        assert len(df) == 250
        assert captured["max_rows"] == compare_service_module.MATRIX_MAX_ROWS + 1
    finally:
        db.close()


def test_bigquery_source_over_the_limit_fails(monkeypatch) -> None:
    db = _make_db()
    try:
        repo = ConfigRepository(db)
        cfg = repo.create(
            "gcp-bq-limit",
            "qa",
            {"db_host": "localhost", "db_password": "pw", "gcp_auth": "anonymous", "gcp_project": "proj"},
        )
        monkeypatch.setattr(compare_service_module, "MATRIX_MAX_ROWS", 10)
        rows = [{"id": i} for i in range(11)]

        def fake_run_query(self, config_ref, query, *, max_rows=100, maximum_bytes_billed=None, timeout_seconds=300, dry_run=False):
            assert max_rows == 11
            return BigQueryResult(
                job_id="bq-2",
                state="SUCCEEDED",
                error=None,
                total_bytes_processed=1024,
                total_bytes_billed=1024,
                cache_hit=False,
                columns=["id"],
                rows=rows,
                total_rows=11,
            )

        monkeypatch.setattr("api.services.bigquery_service.BigQueryService.run_query", fake_run_query)

        svc = CompareService(db, repo)
        with pytest.raises(HTTPException) as err:
            svc._resolve_source_spec({
                "source_type": "gcp_bigquery",
                "config_id": cfg.id,
                "query_or_table": "SELECT id FROM `proj.ds.big_table`",
            })
        assert err.value.status_code == 422
        assert "10" in str(err.value.detail)
    finally:
        db.close()


def test_athena_source_reads_every_row(monkeypatch) -> None:
    db = _make_db()
    try:
        repo = ConfigRepository(db)
        cfg = repo.create("aws-athena", "qa", {"aws_region": "us-east-1"})
        rows = [{"id": str(i), "sku": f"S{i:03d}"} for i in range(250)]
        fake_client = _SlowFakeAthenaClient(rows)
        monkeypatch.setattr(
            "api.services.aws_athena_service.AwsAthenaService._client",
            lambda self, config_id: fake_client,
        )

        svc = CompareService(db, repo)
        resolved = svc._resolve_source_spec({
            "source_type": "aws_athena",
            "config_id": cfg.id,
            "query_or_table": "SELECT id, sku FROM e2e_raw.orders",
            "athena_database": "e2e_raw",
            "athena_output_location": "s3://bucket/out/",
        })
        df = extract_data_source(resolved)
        assert len(df) == 250
    finally:
        db.close()


def test_athena_source_over_the_limit_fails(monkeypatch) -> None:
    db = _make_db()
    try:
        repo = ConfigRepository(db)
        cfg = repo.create("aws-athena-limit", "qa", {"aws_region": "us-east-1"})
        monkeypatch.setattr(compare_service_module, "MATRIX_MAX_ROWS", 10)
        rows = [{"id": str(i)} for i in range(11)]
        fake_client = _SlowFakeAthenaClient(rows)
        monkeypatch.setattr(
            "api.services.aws_athena_service.AwsAthenaService._client",
            lambda self, config_id: fake_client,
        )

        svc = CompareService(db, repo)
        resolved = svc._resolve_source_spec({
            "source_type": "aws_athena",
            "config_id": cfg.id,
            "query_or_table": "SELECT id FROM e2e_raw.orders",
            "athena_database": "e2e_raw",
            "athena_output_location": "s3://bucket/out/",
        })
        with pytest.raises(HTTPException) as err:
            extract_data_source(resolved)
        assert err.value.status_code == 422
        assert "10" in str(err.value.detail)
    finally:
        db.close()


def test_athena_source_waits_for_slow_queries(monkeypatch) -> None:
    db = _make_db()
    try:
        repo = ConfigRepository(db)
        cfg = repo.create("aws-athena-slow", "qa", {"aws_region": "us-east-1"})
        fake_client = _SlowFakeAthenaClient([{"id": "1"}], running_polls=60)
        sleeps: list[float] = []
        monkeypatch.setattr("api.services.aws_athena_service.time.sleep", sleeps.append)
        monkeypatch.setattr(
            "api.services.aws_athena_service.AwsAthenaService._client",
            lambda self, config_id: fake_client,
        )

        svc = CompareService(db, repo)
        resolved = svc._resolve_source_spec({
            "source_type": "aws_athena",
            "config_id": cfg.id,
            "query_or_table": "SELECT id FROM e2e_raw.orders",
            "athena_database": "e2e_raw",
            "athena_output_location": "s3://bucket/out/",
        })
        df = extract_data_source(resolved)
        assert len(df) == 1
        assert fake_client.status_calls == 61
        assert len(sleeps) == 60
        assert all(s == 1.0 for s in sleeps)
    finally:
        db.close()


def test_bare_table_name_becomes_select_star(monkeypatch) -> None:
    db = _make_db()
    try:
        repo = ConfigRepository(db)
        bq_cfg = repo.create(
            "gcp-bq-bare",
            "qa",
            {"db_host": "localhost", "db_password": "pw", "gcp_auth": "anonymous", "gcp_project": "proj"},
        )
        athena_cfg = repo.create("aws-athena-bare", "qa", {"aws_region": "us-east-1"})
        captured_bq_queries: list[str] = []

        def fake_run_query(self, config_ref, query, *, max_rows=100, maximum_bytes_billed=None, timeout_seconds=300, dry_run=False):
            captured_bq_queries.append(query)
            return BigQueryResult(
                job_id="bq-bare",
                state="SUCCEEDED",
                error=None,
                total_bytes_processed=0,
                total_bytes_billed=0,
                cache_hit=False,
                columns=["id"],
                rows=[{"id": 1}],
                total_rows=1,
            )

        monkeypatch.setattr("api.services.bigquery_service.BigQueryService.run_query", fake_run_query)

        fake_athena = _SlowFakeAthenaClient([{"id": "1"}])
        monkeypatch.setattr(
            "api.services.aws_athena_service.AwsAthenaService._client",
            lambda self, config_id: fake_athena,
        )

        svc = CompareService(db, repo)
        svc._resolve_source_spec({
            "source_type": "gcp_bigquery",
            "config_id": bq_cfg.id,
            "query_or_table": "proj.ds.table",
        })
        svc._resolve_source_spec({
            "source_type": "gcp_bigquery",
            "config_id": bq_cfg.id,
            "query_or_table": "atom-test.e2e_raw.orders",
        })
        assert captured_bq_queries == [
            "SELECT * FROM `proj.ds.table`",
            "SELECT * FROM `atom-test.e2e_raw.orders`",
        ]

        athena_resolved = svc._resolve_source_spec({
            "source_type": "aws_athena",
            "config_id": athena_cfg.id,
            "query_or_table": "e2e_raw.orders",
            "athena_database": "e2e_raw",
            "athena_output_location": "s3://bucket/out/",
        })
        extract_data_source(athena_resolved)
        assert fake_athena.queries == ["SELECT * FROM e2e_raw.orders"]
    finally:
        db.close()


def test_bigquery_matches_athena_across_types(monkeypatch) -> None:
    db = _make_db()
    try:
        repo = ConfigRepository(db)
        bq_cfg = repo.create(
            "gcp-bq-types",
            "qa",
            {"db_host": "localhost", "db_password": "pw", "gcp_auth": "anonymous", "gcp_project": "proj"},
        )
        athena_cfg = repo.create("aws-athena-types", "qa", {"aws_region": "us-east-1"})

        bq_rows = [
            {
                "id": 1,
                "sku": "A100",
                "amount": Decimal("25.50"),
                "order_date": date(2026, 9, 15),
                "note": None,
                "code": "007",
                "active": True,
                "ratio": 1.25,
                "created_at": datetime(2026, 9, 15, 8, 30, 0),
            }
        ]

        def fake_bq_run_query(self, config_ref, query, *, max_rows=100, maximum_bytes_billed=None, timeout_seconds=300, dry_run=False):
            return BigQueryResult(
                job_id="bq-types",
                state="SUCCEEDED",
                error=None,
                total_bytes_processed=100,
                total_bytes_billed=100,
                cache_hit=False,
                columns=list(bq_rows[0].keys()),
                rows=bq_rows,
                total_rows=1,
            )

        monkeypatch.setattr("api.services.bigquery_service.BigQueryService.run_query", fake_bq_run_query)

        athena_rows = [
            {
                "id": "1",
                "sku": "A100",
                "amount": "25.5",
                "order_date": "2026-09-15",
                "note": None,
                "code": "007",
                "active": "true",
                "ratio": "1.25",
                "created_at": "2026-09-15 08:30:00.000",
            }
        ]
        athena_types = {
            "id": "integer",
            "sku": "varchar",
            "amount": "decimal(10,2)",
            "order_date": "date",
            "note": "varchar",
            "code": "varchar",
            "active": "boolean",
            "ratio": "double",
            "created_at": "timestamp",
        }
        fake_athena = _SlowFakeAthenaClient(athena_rows, column_types=athena_types)
        monkeypatch.setattr(
            "api.services.aws_athena_service.AwsAthenaService._client",
            lambda self, config_id: fake_athena,
        )

        svc = CompareService(db, repo)
        req = MatrixCompareRequest(
            source_a=DataSourceSpec(
                source_type="gcp_bigquery",
                config_id=bq_cfg.id,
                query_or_table="proj.ds.orders",
            ),
            source_b=DataSourceSpec(
                source_type="aws_athena",
                config_id=athena_cfg.id,
                query_or_table="SELECT * FROM e2e_raw.orders",
                athena_database="e2e_raw",
                athena_output_location="s3://bucket/out/",
            ),
            key_columns=["id"],
        )
        result = svc.compare_matrix(req)
        assert result.value_mismatch_count == 0
        assert result.missing_in_source_count == 0
        assert result.missing_in_target_count == 0

        # Also verify varchar "007" stays string and does NOT coerce to int 7
        athena_resolved = svc._resolve_source_spec({
            "source_type": "aws_athena",
            "config_id": athena_cfg.id,
            "query_or_table": "SELECT * FROM e2e_raw.orders",
            "athena_database": "e2e_raw",
            "athena_output_location": "s3://bucket/out/",
        })
        df_ath = extract_data_source(athena_resolved)
        assert df_ath.iloc[0]["code"] == "007"
        assert isinstance(df_ath.iloc[0]["code"], str)

        # Verify BigQuery "7" vs Athena varchar "007" is a mismatch (string preserved)
        bq_rows_mismatch = [{**bq_rows[0], "code": "7"}]
        monkeypatch.setattr(
            "api.services.bigquery_service.BigQueryService.run_query",
            lambda self, *args, **kwargs: BigQueryResult(
                job_id="bq-str",
                state="SUCCEEDED",
                error=None,
                total_bytes_processed=100,
                total_bytes_billed=100,
                cache_hit=False,
                columns=list(bq_rows_mismatch[0].keys()),
                rows=bq_rows_mismatch,
                total_rows=1,
            ),
        )
        mismatch_res = svc.compare_matrix(req)
        assert mismatch_res.value_mismatch_count == 1
    finally:
        db.close()


def test_bigquery_runner_schema_types_match_athena_date_and_decimal(monkeypatch) -> None:
    """When BigQueryRunner serializes DATE/NUMERIC via json_safe, column_types restores them for Compare."""
    db = _make_db()
    try:
        repo = ConfigRepository(db)
        bq_cfg = repo.create(
            "gcp-bq-runner-types",
            "qa",
            {"db_host": "localhost", "db_password": "pw", "gcp_auth": "anonymous", "gcp_project": "proj"},
        )
        athena_cfg = repo.create("aws-athena-runner-types", "qa", {"aws_region": "us-east-1"})

        class _FakeBQIter:
            schema = [
                SimpleNamespace(name="id", field_type="INT64"),
                SimpleNamespace(name="amount", field_type="NUMERIC"),
                SimpleNamespace(name="order_date", field_type="DATE"),
            ]
            total_rows = 1

            def __iter__(self):
                yield {"id": 1, "amount": Decimal("25.50"), "order_date": date(2026, 9, 15)}

        class _FakeBQJob:
            job_id = "bq-schema-1"
            error_result = None
            total_bytes_processed = 100
            total_bytes_billed = 100
            cache_hit = False

            def result(self, timeout=None):
                return _FakeBQIter()

        class _FakeBQClient:
            def query(self, *args, **kwargs):
                return _FakeBQJob()

        monkeypatch.setattr(
            "api.services.gcp_runtime.GcpRuntime.bigquery_client",
            lambda self, config_ref: _FakeBQClient(),
        )
        fake_athena = _SlowFakeAthenaClient(
            [{"id": "1", "amount": "25.5", "order_date": "2026-09-15"}],
            column_types={"id": "integer", "amount": "decimal", "order_date": "date"},
        )
        monkeypatch.setattr(
            "api.services.aws_athena_service.AwsAthenaService._client",
            lambda self, config_id: fake_athena,
        )

        svc = CompareService(db, repo)
        res = svc.compare_matrix(
            MatrixCompareRequest(
                source_a=DataSourceSpec(source_type="gcp_bigquery", config_id=bq_cfg.id, query_or_table="proj.ds.orders"),
                source_b=DataSourceSpec(
                    source_type="aws_athena",
                    config_id=athena_cfg.id,
                    query_or_table="e2e_raw.orders",
                    athena_database="e2e_raw",
                    athena_output_location="s3://bucket/out/",
                ),
                key_columns=["id"],
            )
        )
        assert res.value_mismatch_count == 0
    finally:
        db.close()


def test_athena_runtime_registers_json11_bridge_only_for_non_aws_endpoints() -> None:
    from types import SimpleNamespace
    from api.services.aws_athena_runtime import _athena_rest_to_json11, _is_custom_emulator_endpoint

    assert _is_custom_emulator_endpoint("http://127.0.0.1:4566") is True
    assert _is_custom_emulator_endpoint("http://floci:4566") is True
    assert _is_custom_emulator_endpoint("https://athena.us-east-1.amazonaws.com") is False
    assert _is_custom_emulator_endpoint("https://athena.cn-north-1.amazonaws.com.cn") is False
    assert _is_custom_emulator_endpoint("") is False

    req = SimpleNamespace(
        method="GET",
        url="http://127.0.0.1:4566/query-executions/qid-99/results?MaxResults=250&NextToken=tok-2",
        headers={},
        body=b"",
    )
    _athena_rest_to_json11(req)
    assert req.method == "POST"
    assert req.url == "http://127.0.0.1:4566/"
    assert req.headers["X-Amz-Target"] == "AmazonAthena.GetQueryResults"
    assert req.headers["Content-Type"] == "application/x-amz-json-1.1"
    import json
    assert json.loads(req.body.decode("utf-8")) == {
        "QueryExecutionId": "qid-99",
        "MaxResults": 250,
        "NextToken": "tok-2",
    }


@pytest.mark.parametrize("name", ["withdrawals", "selections.daily", "WITH_totals", "select_list"])
def test_table_names_that_start_like_sql_are_still_tables(name) -> None:
    expand = compare_service_module._expand_bare_table_query
    assert expand(name) == f"SELECT * FROM {name}"
    assert expand(name, backtick_quote=True) == f"SELECT * FROM `{name}`"


@pytest.mark.parametrize("query", ["SELECT 1", "with x AS (SELECT 1) SELECT * FROM x", "(SELECT 1)", "SELECT", "with"])
def test_queries_are_left_as_written(query) -> None:
    expand = compare_service_module._expand_bare_table_query
    assert expand(query) == query
    assert expand(query, backtick_quote=True) == query


LONG_ID = 9_007_199_254_740_993  # the first whole number a float cannot hold
LONG_AMOUNT = "12345678901234567.89"


@pytest.fixture(params=["pandas", "polars", "pass rule"])
def compare_clouds(request, monkeypatch):
    """Compare column ``v`` of BigQuery with Athena, both read through their real services."""
    db = _make_db()
    repo = ConfigRepository(db)
    bq_cfg = repo.create(
        "gcp", "qa", {"db_host": "h", "db_password": "pw", "gcp_auth": "anonymous", "gcp_project": "proj"},
    )
    athena_cfg = repo.create("aws", "qa", {"aws_region": "us-east-1"})

    def compare(bq_type, bq_values, athena_type, athena_values, *, key="id", **options):
        class Rows:
            schema = [SimpleNamespace(name="id", field_type="INTEGER"), SimpleNamespace(name="v", field_type=bq_type)]
            total_rows = len(bq_values)

            def __iter__(self):
                return iter([{"id": i, "v": v} for i, v in enumerate(bq_values)])

        job = SimpleNamespace(job_id="j", error_result=None, result=lambda timeout=None: Rows())
        monkeypatch.setattr(
            "api.services.gcp_runtime.GcpRuntime.bigquery_client",
            lambda self, config_ref: SimpleNamespace(query=lambda *a, **k: job),
        )
        athena = _SlowFakeAthenaClient(
            [{"id": str(i), "v": v} for i, v in enumerate(athena_values)],
            column_types={"id": "bigint", "v": athena_type},
        )
        monkeypatch.setattr("api.services.aws_athena_service.AwsAthenaService._client", lambda self, config_id: athena)
        req = MatrixCompareRequest(
            source_a=DataSourceSpec(source_type="gcp_bigquery", config_id=bq_cfg.id, query_or_table="ds.t"),
            source_b=DataSourceSpec(
                source_type="aws_athena", config_id=athena_cfg.id, query_or_table="ds.t",
                athena_database="ds", athena_output_location="s3://b/o/",
            ),
            key_columns=[key],
            comparison_backend="polars" if request.param == "polars" else "pandas",
            **options,
        )
        if request.param == "pass rule":
            unused = ActiveRules((ActiveRule("Unused", PassRuleDefinition.model_validate({
                "scope": "value", "columns": ["other"], "check": {"type": "always"},
            })),))
            monkeypatch.setattr("etl_framework.reconciliation.engine.current_pass_rules", lambda: unused)
        return CompareService(db, repo).compare_matrix(req)

    yield compare
    db.close()


@pytest.mark.parametrize("bq_type, bq, athena_type, same, different", [
    ("INTEGER", LONG_ID, "bigint", str(LONG_ID), str(LONG_ID - 1)),
    ("NUMERIC", Decimal(LONG_AMOUNT), "decimal(38,4)", LONG_AMOUNT + "00", "12345678901234567.90"),
    ("NUMERIC", Decimal(LONG_ID), "bigint", str(LONG_ID), str(LONG_ID - 1)),
    ("INTEGER", LONG_ID, "decimal(38,0)", str(LONG_ID), str(LONG_ID - 1)),
    ("BIGNUMERIC", Decimal("1" * 38 + ".5"), "decimal(38,1)", "1" * 38 + ".5", "1" * 38 + ".4"),
], ids=["integer", "decimal", "decimal-integer", "integer-decimal", "wide"])
def test_long_numbers_are_compared_to_the_last_digit(compare_clouds, bq_type, bq, athena_type, same, different) -> None:
    # A blank in the column is what turned whole numbers into floats.
    equal = compare_clouds(bq_type, [bq, None], athena_type, [same, None])
    assert (equal.matched_count, equal.value_mismatch_count) == (2, 0)
    unequal = compare_clouds(bq_type, [bq, None], athena_type, [different, None])
    assert unequal.value_mismatch_count == 1
    shown = unequal.mismatches[0]
    assert str(shown.source_value) != str(shown.target_value)


def test_long_numbers_pair_rows_to_the_last_digit(compare_clouds) -> None:
    ids = [LONG_ID, LONG_ID + 1, LONG_ID + 2]
    for bq_type, athena_type, values in (
        ("INTEGER", "bigint", ids), ("NUMERIC", "decimal(38,0)", [Decimal(i) for i in ids]),
        ("NUMERIC", "bigint", [Decimal(i) for i in ids]),
    ):
        result = compare_clouds(bq_type, values, athena_type, [str(i) for i in ids], key="v")
        assert (result.matched_count, result.value_mismatch_count) == (3, 0)
        assert (result.missing_in_source_count, result.missing_in_target_count) == (0, 0)


def test_short_decimals_next_to_a_long_one_keep_their_small_tolerance(compare_clouds) -> None:
    result = compare_clouds(
        "BIGNUMERIC", [Decimal(LONG_AMOUNT), Decimal("25.50"), Decimal("0.33333333333333333333"), Decimal("0")],
        "decimal(38,10)", [LONG_AMOUNT, "25.5", "0.3333333333", "0.0000000000"],
    )
    assert result.value_mismatch_count == 0


def test_a_chosen_tolerance_still_applies_to_decimals(compare_clouds) -> None:
    short = compare_clouds("NUMERIC", [Decimal("10.00")], "decimal(10,2)", ["10.04"], numeric_tolerance=0.05)
    assert short.value_mismatch_count == 0
    long = compare_clouds(
        "NUMERIC", [Decimal(LONG_AMOUNT)], "decimal(38,2)", ["12345678901234567.91"], numeric_tolerance=0.05,
    )
    assert long.value_mismatch_count == 0


def test_a_decimal_still_equals_the_same_float(compare_clouds) -> None:
    result = compare_clouds("NUMERIC", [Decimal("0.1"), Decimal(LONG_AMOUNT)], "double", ["0.1", LONG_AMOUNT])
    assert result.value_mismatch_count == 0


def test_a_column_of_short_integers_with_blanks_still_compares(compare_clouds) -> None:
    assert compare_clouds("INTEGER", [1, None], "double", ["1.0", None]).value_mismatch_count == 0
    assert compare_clouds("INTEGER", [LONG_ID, None, 3], "bigint", ["5", "6", "3"]).value_mismatch_count == 2


def test_difference_export_reads_the_same_exact_values(compare_clouds, monkeypatch) -> None:
    seen = {}
    original = CompareService._load_matrix_frames

    def record(self, req):
        seen["frames"] = original(self, req)
        return seen["frames"]

    monkeypatch.setattr(CompareService, "_load_matrix_frames", record)
    compare_clouds("NUMERIC", [Decimal(LONG_AMOUNT)], "decimal(38,2)", ["12345678901234567.90"])
    source, target = seen["frames"]
    assert (source["v"][0], target["v"][0]) == (LONG_AMOUNT, "12345678901234567.9")


def test_exact_numbers_survive_unusual_values_and_column_names() -> None:
    values = [Decimal(LONG_AMOUNT), Decimal("9.9E125"), Decimal("Infinity"), None]
    frame = pd.DataFrame({0: pd.Series(values, dtype=object)})
    source, target = compare_service_module._keep_long_decimals_exact(frame, frame.copy(), 0.0)
    assert source[0].tolist() == target[0].tolist()
    assert source[0][0] == LONG_AMOUNT and source[0][2] == "Infinity" and source[0][3] is None
    assert compare_service_module._rows_frame([]).empty
