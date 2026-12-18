"""Live-emulator tests for Cloud Storage against fake-gcs.

Gated by RUN_LIVE_GCP_TESTS=1.
Start emulator: docker compose -f docker-compose.integration.yml up -d fake-gcs
"""
from __future__ import annotations

import hashlib
import io
import os
import time
import uuid

import boto3
from botocore.config import Config as BotoConfig
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from api.schemas import JobDefinition, RunSettings
from api.services.run_executor import RunExecutor
from etl_framework.exceptions import GcsObjectNotFoundError
from etl_framework.gcp.config import GcpConfig
from etl_framework.gcp.credentials import build_credentials
from etl_framework.gcp.row_count import count_rows
from etl_framework.gcp.storage import GcsClient
from etl_framework.repository import database as _db_module
from etl_framework.repository.database import Base
from etl_framework.repository.repository import ConfigRepository, FileServerProfileRepository
from etl_framework.runner.state import TestStatus
from tests.helpers.s3_fixtures import SAMPLE_ROWS, write_parquet

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_GCP_TESTS") != "1",
    reason="live GCP tests disabled (set RUN_LIVE_GCP_TESTS=1 to enable)",
)


class _ReadOnlyStream:
    def __init__(self, data: bytes, chunk_size: int = 512 * 1024, fail_after_bytes: int | None = None) -> None:
        self._data = data
        self._offset = 0
        self._chunk_size = chunk_size
        self._fail_after_bytes = fail_after_bytes

    def read(self, size: int = -1) -> bytes:
        if self._fail_after_bytes is not None and self._offset >= self._fail_after_bytes:
            raise OSError("simulated mid-stream failure")
        if self._offset >= len(self._data):
            return b""
        n = self._chunk_size if size < 0 else min(size, self._chunk_size)
        chunk = self._data[self._offset : self._offset + n]
        self._offset += len(chunk)
        return chunk


def _wait_for_emulator(client: GcsClient, bucket_name: str) -> None:
    deadline = time.monotonic() + 20.0
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            raw = client._client()
            raw.create_bucket(bucket_name)
            return
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5)
    raise RuntimeError(f"fake-gcs emulator did not become ready: {last_exc}")


@pytest.fixture
def live_env(tmp_path, monkeypatch):
    endpoint = os.environ.get("GCP_STORAGE_ENDPOINT_URL", "http://127.0.0.1:14443")
    project = os.environ.get("GCP_PROJECT", "atom-test")
    cfg = GcpConfig(auth="anonymous", project=project, storage_endpoint_url=endpoint)
    creds = build_credentials(cfg, endpoint_url=endpoint)
    gcs = GcsClient(creds, project=project, endpoint_url=endpoint)

    bucket_name = f"atom-live-{uuid.uuid4().hex[:10]}"
    _wait_for_emulator(gcs, bucket_name)

    # A file, not :memory: with StaticPool: multi_file pairs look up profiles from several
    # threads at once, and one shared connection makes those lookups fail at random.
    engine = create_engine(f"sqlite:///{(tmp_path / 'live.db').as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    try:
        with Session(engine) as db:
            rec = ConfigRepository(db).create(
                "live-gcp",
                "qa",
                {
                    "db_host": "localhost",
                    "db_password": "pw",
                    "gcp_auth": "anonymous",
                    "gcp_project": project,
                    "gcp_storage_endpoint_url": endpoint,
                },
            )
            yield gcs, bucket_name, db, rec.id, tmp_path
    finally:
        engine.dispose()
        try:
            raw = gcs._client()
            for blob in list(raw.list_blobs(bucket_name)):
                blob.delete()
            raw.bucket(bucket_name).delete()
        except Exception:
            pass


def test_live_gcs_checks_through_run_executor(live_env):
    gcs, bucket, db, config_id, tmp_path = live_env

    csv_bytes = b'id,note\n1,"hello\nworld"\n2,ok\n'
    gcs.upload(bucket, "orders/dt=2026-01-01/orders.csv", io.BytesIO(csv_bytes))

    pq_path = write_parquet(tmp_path / "orders.parquet")
    gcs.upload(bucket, "orders/dt=2026-01-02/orders.parquet", io.BytesIO(pq_path.read_bytes()))
    gcs.upload(bucket, "empty.csv", io.BytesIO(b""))

    assert gcs.read_prefix(bucket, "empty.csv", 64) == b""
    assert count_rows(gcs, bucket, "empty.csv", "csv").row_count == 0

    ex = RunExecutor(
        db=db,
        run_id="live-gcs-run",
        source_env="qa",
        target_env="prod",
        job_sequence=[],
        run_settings=RunSettings(use_live_connections=True),
    )

    csv_count_res = ex._execute_gcs_row_count(JobDefinition(
        name="csv_rows",
        job_type="gcs_row_count",
        params={"config_id": config_id, "bucket": bucket, "key": "orders/dt=2026-01-01/orders.csv", "fmt": "csv", "min_rows": 2, "max_rows": 2},
    ))
    assert csv_count_res.status == TestStatus.PASSED
    assert csv_count_res.source_row_count == 2
    assert csv_count_res.mismatch_summary["metrics"]["engine"] == "stream_scan"

    pq_count_res = ex._execute_gcs_row_count(JobDefinition(
        name="pq_rows",
        job_type="gcs_row_count",
        params={"config_id": config_id, "bucket": bucket, "key": "orders/dt=2026-01-02/orders.parquet", "fmt": "parquet"},
    ))
    assert pq_count_res.status == TestStatus.PASSED
    assert pq_count_res.source_row_count == len(SAMPLE_ROWS)
    assert pq_count_res.mismatch_summary["metrics"]["engine"] == "pyarrow_footer"

    fmt_ok = ex._execute_gcs_format_validation(JobDefinition(
        name="pq_fmt_ok",
        job_type="gcs_format_validation",
        params={
            "config_id": config_id,
            "bucket": bucket,
            "key": "orders/dt=2026-01-02/orders.parquet",
            "fmt": "parquet",
            "expected_schema": {"id": "int64", "name": "string"},
        },
    ))
    assert fmt_ok.status == TestStatus.PASSED

    fmt_drift = ex._execute_gcs_format_validation(JobDefinition(
        name="pq_fmt_drift",
        job_type="gcs_format_validation",
        params={
            "config_id": config_id,
            "bucket": bucket,
            "key": "orders/dt=2026-01-02/orders.parquet",
            "fmt": "parquet",
            "expected_schema": {"id": "int64", "email": "string"},
        },
    ))
    assert fmt_drift.status == TestStatus.FAILED
    assert {m.mismatch_type for m in fmt_drift.mismatches} == {"missing_columns", "extra_columns"}

    part_res = ex._execute_gcs_partition_check(JobDefinition(
        name="orders_parts",
        job_type="gcs_partition_check",
        params={"config_id": config_id, "bucket": bucket, "prefix": "orders/", "expected_columns": ["dt"], "min_partitions": 2},
    ))
    assert part_res.status == TestStatus.PASSED
    assert part_res.mismatch_summary["metrics"]["partition_count"] == 2
    assert part_res.mismatch_summary["metrics"]["object_count"] == 2


def test_live_gcs_12mb_upload_download_sha256_and_abort(live_env):
    gcs, bucket, _db, _config_id, _tmp_path = live_env

    payload = (b"0123456789abcdef" * (768 * 1024))  # 12 MiB
    expected_sha256 = hashlib.sha256(payload).hexdigest()

    gcs.upload(bucket, "large/12mb.bin", _ReadOnlyStream(payload))
    head = gcs.head_object(bucket, "large/12mb.bin")
    assert head["ContentLength"] == len(payload)

    h = hashlib.sha256()
    with gcs.open_read(bucket, "large/12mb.bin") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    assert h.hexdigest() == expected_sha256

    with pytest.raises(OSError, match="simulated mid-stream failure"):
        gcs.upload(bucket, "large/aborted.bin", _ReadOnlyStream(payload, fail_after_bytes=2 * 1024 * 1024))

    with pytest.raises(GcsObjectNotFoundError):
        gcs.head_object(bucket, "large/aborted.bin")


def _wait_for_floci_s3(s3_client, bucket_name: str) -> None:
    deadline = time.monotonic() + 30.0
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            s3_client.list_buckets()
            s3_client.create_bucket(Bucket=bucket_name)
            return
        except Exception as exc:
            last_exc = exc
            time.sleep(1.0)
    raise RuntimeError(f"floci S3 emulator did not become ready: {last_exc}")


@pytest.fixture
def live_s3_and_gcs(live_env):
    gcs, gcs_bucket, db, _config_id, tmp_path = live_env
    s3_endpoint = os.environ.get("AWS_S3_ENDPOINT_URL", "http://127.0.0.1:4566")
    s3_client = boto3.client(
        "s3",
        endpoint_url=s3_endpoint,
        aws_access_key_id="test",
        aws_secret_access_key="test",
        region_name="us-east-1",
        config=BotoConfig(s3={"addressing_style": "path"}),
    )
    s3_bucket = f"atom-s3-{uuid.uuid4().hex[:10]}"
    _wait_for_floci_s3(s3_client, s3_bucket)

    profiles = FileServerProfileRepository(db)
    profiles.create({
        "name": "live-s3",
        "kind": "s3",
        "aws_access_key_id": "test",
        "aws_secret_access_key": "test",
        "region_name": "us-east-1",
        "endpoint_url": s3_endpoint,
    })
    profiles.create({
        "name": "live-gcs",
        "kind": "gcs",
        "auth_method": "anonymous",
        "gcp_project": os.environ.get("GCP_PROJECT", "atom-test"),
        "endpoint_url": os.environ.get("GCP_STORAGE_ENDPOINT_URL", "http://127.0.0.1:14443"),
    })

    try:
        yield gcs, gcs_bucket, s3_client, s3_bucket, db, tmp_path
    finally:
        try:
            resp = s3_client.list_objects_v2(Bucket=s3_bucket)
            for item in resp.get("Contents", []) or []:
                s3_client.delete_object(Bucket=s3_bucket, Key=item["Key"])
            s3_client.delete_bucket(Bucket=s3_bucket)
        except Exception:
            pass


def test_live_s3_to_gcs_and_back_watcher_and_multi_file(live_s3_and_gcs):
    gcs, gcs_bucket, s3, s3_bucket, db, _tmp_path = live_s3_and_gcs

    pairs = {
        "eu": b"id,region,amount\n1,eu,100\n2,eu,200\n",
        "us": b"id,region,amount\n3,us,300\n4,us,400\n",
        "apac": b"id,region,amount\n5,apac,500\n",
        "latam": b"id,region,amount\n6,latam,600\n7,latam,700\n",
    }
    for region, payload in pairs.items():
        s3.put_object(Bucket=s3_bucket, Key=f"source/sales_{region}.csv", Body=payload)

    ex = RunExecutor(
        db=db,
        run_id="live-s3-gcs-run",
        source_env="qa",
        target_env="prod",
        job_sequence=[],
        run_settings=RunSettings(use_live_connections=True, max_workers=4),
    )

    # 1. Transfer S3 -> GCS
    s3_to_gcs = ex._execute_file_transfer(JobDefinition(
        name="s3_to_gcs",
        job_type="file_transfer",
        params={
            "source": {"kind": "s3", "root": f"s3://{s3_bucket}/source", "pattern": "sales_*.csv", "credentials_ref": "live-s3"},
            "destination": {"kind": "gcs", "root": f"gs://{gcs_bucket}/source", "credentials_ref": "live-gcs"},
            "on_exists": "fail",
        },
    ))
    assert s3_to_gcs.status == TestStatus.PASSED
    assert s3_to_gcs.mismatch_summary["copied"] == 4
    for region, payload in pairs.items():
        assert gcs.get_object(gcs_bucket, f"source/sales_{region}.csv") == payload

    # 2. Transfer GCS -> S3 (back)
    gcs_to_s3 = ex._execute_file_transfer(JobDefinition(
        name="gcs_to_s3",
        job_type="file_transfer",
        params={
            "source": {"kind": "gcs", "root": f"gs://{gcs_bucket}/source", "pattern": "sales_*.csv", "credentials_ref": "live-gcs"},
            "destination": {"kind": "s3", "root": f"s3://{s3_bucket}/roundtrip", "credentials_ref": "live-s3"},
            "on_exists": "fail",
        },
    ))
    assert gcs_to_s3.status == TestStatus.PASSED
    assert gcs_to_s3.mismatch_summary["copied"] == 4
    for region, payload in pairs.items():
        assert s3.get_object(Bucket=s3_bucket, Key=f"roundtrip/sales_{region}.csv")["Body"].read() == payload

    # 3. File watcher finds a file in GCS
    watcher = ex._execute_file_watcher(JobDefinition(
        name="watch_gcs",
        job_type="file_watcher",
        params={
            "location": {"kind": "gcs", "root": f"gs://{gcs_bucket}/source", "pattern": "sales_eu.csv", "credentials_ref": "live-gcs"},
            "content_match": {"text": "1,eu,100", "is_regex": False},
            "max_tries": 2,
            "poll_interval_seconds": 0.1,
        },
    ))
    assert watcher.status == TestStatus.PASSED
    assert watcher.source_file_name == "sales_eu.csv"

    # 4. Multi-file job comparing S3 source/ with GCS source/ using >= 4 concurrent pairs
    mf = ex._build_case(JobDefinition(
        name="reconcile_s3_vs_gcs",
        job_type="reconciliation",
        key_columns=["id"],
        params={
            "source_mode": "multi_file",
            "file_mapping": {
                "strategy": "explicit",
                "match_on": ["region"],
                "source": {"kind": "s3", "root": f"s3://{s3_bucket}/source", "pattern": "sales_{region}.csv", "credentials_ref": "live-s3"},
                "target": {"kind": "gcs", "root": f"gs://{gcs_bucket}/source", "pattern": "sales_{region}.csv", "credentials_ref": "live-gcs"},
            },
        },
    ))()
    assert mf.status == TestStatus.PASSED
    assert mf.mismatch_summary["pairs_total"] == 4
    assert mf.mismatch_summary["pairs_passed"] == 4
    assert mf.source_row_count == 7
    assert mf.target_row_count == 7
