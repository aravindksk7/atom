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


def test_live_matrix_compare_bigquery_vs_athena(live_env):
    """Matrix compare between BigQuery emulator e2e_raw.orders and floci Athena e2e_raw.orders."""
    import boto3
    from api.schemas import DataSourceSpec, MatrixCompareRequest
    from api.services.compare_service import CompareService

    db, bq_config_id = live_env
    floci_endpoint = os.environ.get("AWS_ENDPOINT_URL", "http://127.0.0.1:4566")
    creds = dict(
        aws_access_key_id="test",
        aws_secret_access_key="test",
        region_name="us-east-1",
        endpoint_url=floci_endpoint,
    )
    s3 = boto3.client("s3", **creds)
    glue = boto3.client("glue", **creds)

    deadline = time.monotonic() + 25.0
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            s3.list_buckets()
            break
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5)
    else:
        pytest.skip(f"floci not reachable at {floci_endpoint}: {last_exc}")

    bucket = "atom-e2e-glue"
    existing = {b["Name"] for b in s3.list_buckets().get("Buckets", [])}
    if bucket not in existing:
        s3.create_bucket(Bucket=bucket)

    orders_csv = (
        b"id,sku,amount,order_date\n"
        b"1,A100,25.50,2026-09-15\n"
        b"2,B200,50.00,2026-09-15\n"
        b"3,C300,75.00,2026-09-16\n"
    )
    orders_changed_csv = (
        b"id,sku,amount,order_date\n"
        b"1,A100,25.50,2026-09-15\n"
        b"2,B200,99.99,2026-09-15\n"
        b"3,C300,75.00,2026-09-16\n"
    )
    s3.put_object(Bucket=bucket, Key="raw/orders/part-0.csv", Body=orders_csv)
    s3.put_object(Bucket=bucket, Key="raw/orders_changed/part-0.csv", Body=orders_changed_csv)
    s3.put_object(Bucket=bucket, Key="athena-output/.keep", Body=b"")

    database = "e2e_raw"
    try:
        glue.get_database(Name=database)
    except glue.exceptions.EntityNotFoundException:
        glue.create_database(DatabaseInput={"Name": database})

    columns = [
        {"Name": "id", "Type": "int"},
        {"Name": "sku", "Type": "string"},
        {"Name": "amount", "Type": "double"},
        {"Name": "order_date", "Type": "string"},
    ]
    for table_name, location in (
        ("orders", f"s3://{bucket}/raw/orders/"),
        ("orders_changed", f"s3://{bucket}/raw/orders_changed/"),
    ):
        try:
            glue.delete_table(DatabaseName=database, Name=table_name)
        except glue.exceptions.EntityNotFoundException:
            pass
        glue.create_table(
            DatabaseName=database,
            TableInput={
                "Name": table_name,
                "TableType": "EXTERNAL_TABLE",
                "StorageDescriptor": {
                    "Columns": columns,
                    "Location": location,
                    "InputFormat": "org.apache.hadoop.mapred.TextInputFormat",
                    "OutputFormat": "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat",
                    "SerdeInfo": {
                        "SerializationLibrary": "org.apache.hadoop.hive.serde2.lazy.LazySimpleSerDe",
                        "Parameters": {"field.delim": ",", "skip.header.line.count": "1"},
                    },
                },
                "PartitionKeys": [],
                "Parameters": {"classification": "csv", "skip.header.line.count": "1"},
            },
        )

    aws_cfg = ConfigRepository(db).create(
        "live-floci-athena",
        "qa",
        {
            "db_host": "localhost",
            "db_password": "pw",
            "aws_region": "us-east-1",
            "aws_access_key_id": "test",
            "aws_secret_access_key": "test",
            "aws_endpoint_url": floci_endpoint,
            "aws_verify_ssl": False,
        },
    )

    svc = CompareService(db, ConfigRepository(db))
    match_res = svc.compare_matrix(
        MatrixCompareRequest(
            source_a=DataSourceSpec(
                source_type="gcp_bigquery",
                config_id=bq_config_id,
                query_or_table="atom-test.e2e_raw.orders",
            ),
            source_b=DataSourceSpec(
                source_type="aws_athena",
                config_id=aws_cfg.id,
                query_or_table="SELECT id, sku, amount, order_date FROM e2e_raw.orders",
                athena_database="e2e_raw",
                athena_output_location=f"s3://{bucket}/athena-output/",
            ),
            key_columns=["id"],
        )
    )
    assert match_res.status == TestStatus.PASSED
    assert match_res.source_row_count == 3
    assert match_res.target_row_count == 3
    assert match_res.value_mismatch_count == 0

    mismatch_res = svc.compare_matrix(
        MatrixCompareRequest(
            source_a=DataSourceSpec(
                source_type="gcp_bigquery",
                config_id=bq_config_id,
                query_or_table="atom-test.e2e_raw.orders",
            ),
            source_b=DataSourceSpec(
                source_type="aws_athena",
                config_id=aws_cfg.id,
                query_or_table="SELECT id, sku, amount, order_date FROM e2e_raw.orders_changed",
                athena_database="e2e_raw",
                athena_output_location=f"s3://{bucket}/athena-output/",
            ),
            key_columns=["id"],
        )
    )
    assert mismatch_res.status == TestStatus.FAILED
    assert mismatch_res.value_mismatch_count == 1
