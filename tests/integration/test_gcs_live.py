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

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from api.schemas import JobDefinition, RunSettings
from api.services.run_executor import RunExecutor
from etl_framework.exceptions import GcsObjectNotFoundError
from etl_framework.gcp.config import GcpConfig
from etl_framework.gcp.credentials import build_credentials
from etl_framework.gcp.row_count import count_rows
from etl_framework.gcp.storage import GcsClient
from etl_framework.repository.database import Base
from etl_framework.repository.repository import ConfigRepository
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
def live_env(tmp_path):
    endpoint = os.environ.get("GCP_STORAGE_ENDPOINT_URL", "http://127.0.0.1:14443")
    project = os.environ.get("GCP_PROJECT", "atom-test")
    cfg = GcpConfig(auth="anonymous", project=project, storage_endpoint_url=endpoint)
    creds = build_credentials(cfg, endpoint_url=endpoint)
    gcs = GcsClient(creds, project=project, endpoint_url=endpoint)

    bucket_name = f"atom-live-{uuid.uuid4().hex[:10]}"
    _wait_for_emulator(gcs, bucket_name)

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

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
