from __future__ import annotations

import gzip
import io
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from etl_framework.aws_s3.formats import validate_format
from etl_framework.aws_s3.metadata import read_object_metadata
from etl_framework.aws_s3.partitions import discover_partitions
from etl_framework.exceptions import (
    FileFormatValidationError,
    GCPError,
    GcsObjectNotFoundError,
    ObjectTooLargeError,
    SchemaValidationError,
)
from etl_framework.gcp.storage import GcsClient
from tests.helpers.s3_fixtures import write_parquet


def test_storage_and_row_count_do_not_import_google_at_import_time():
    code = (
        "import sys; "
        "import etl_framework.gcp.storage; "
        "import etl_framework.gcp.row_count; "
        "assert not any(k == 'google' or k.startswith('google.') for k in sys.modules)"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_gcs_exceptions_inherit_gcp_error():
    assert issubclass(GcsObjectNotFoundError, GCPError)
    assert issubclass(ObjectTooLargeError, GCPError)
    not_found = GcsObjectNotFoundError("my-bucket", "a/b.csv")
    assert not_found.bucket == "my-bucket"
    assert not_found.key == "a/b.csv"
    too_large = ObjectTooLargeError(11, 10)
    assert too_large.size_bytes == 11
    assert too_large.limit_bytes == 10


def _fake_blob(name: str, data: bytes, *, content_type: str = "application/octet-stream", storage_class: str = "STANDARD"):
    blob = MagicMock()
    blob.name = name
    blob.size = len(data)
    blob.updated = datetime(2026, 1, 1, tzinfo=timezone.utc)
    blob.etag = '"etag-123"'
    blob.storage_class = storage_class
    blob.content_type = content_type
    blob.download_as_bytes.return_value = data
    blob.open.side_effect = lambda mode="r", **kw: io.BytesIO(data)
    return blob


def _client_with_blobs(monkeypatch, blobs_by_key: dict[str, MagicMock]):
    raw_client = MagicMock()

    def bucket_fn(bucket_name: str):
        bucket = MagicMock()

        def blob_fn(key: str):
            if key in blobs_by_key:
                return blobs_by_key[key]
            missing = MagicMock()
            from google.api_core.exceptions import NotFound

            missing.reload.side_effect = NotFound("missing")
            missing.download_as_bytes.side_effect = NotFound("missing")
            missing.delete.side_effect = NotFound("missing")
            return missing

        bucket.blob.side_effect = blob_fn
        return bucket

    raw_client.bucket.side_effect = bucket_fn
    raw_client.list_blobs.side_effect = lambda bucket_name, prefix="": iter(
        [b for k, b in blobs_by_key.items() if k.startswith(prefix)]
    )

    monkeypatch.setattr("google.cloud.storage.Client", lambda **kwargs: raw_client)
    from google.auth.credentials import AnonymousCredentials

    return GcsClient(AnonymousCredentials(), project="p1", endpoint_url="http://127.0.0.1:14443"), raw_client


def test_shared_s3_helpers_work_unchanged_with_gcs_client(monkeypatch, tmp_path):
    parquet_bytes = write_parquet(tmp_path / "ok.parquet").read_bytes()
    blobs = {
        "t/dt=2026-01-01/region=us/part-0.parquet": _fake_blob(
            "t/dt=2026-01-01/region=us/part-0.parquet", parquet_bytes, content_type="application/octet-stream"
        ),
        "t/_SUCCESS": _fake_blob("t/_SUCCESS", b""),
        "ok.csv": _fake_blob("ok.csv", b"id,name\n1,alice\n", content_type="text/csv"),
        "bad.parquet": _fake_blob("bad.parquet", b"not-parquet"),
    }
    client, _ = _client_with_blobs(monkeypatch, blobs)

    meta = read_object_metadata(client, "data", "ok.csv")
    assert meta.bucket == "data"
    assert meta.key == "ok.csv"
    assert meta.size_bytes == len(b"id,name\n1,alice\n")
    assert meta.etag == "etag-123"
    assert meta.storage_class == "STANDARD"
    assert meta.content_type == "text/csv"

    scheme = discover_partitions(client, "data", "t/")
    assert scheme.columns == ["dt", "region"]
    assert len(scheme.entries) == 1
    assert scheme.entries[0].object_count == 1

    ok = validate_format(
        client,
        "data",
        "t/dt=2026-01-01/region=us/part-0.parquet",
        "parquet",
        expected_schema={"id": "int64", "name": "string"},
        uri_scheme="gs",
    )
    assert ok.parsed is True
    assert ok.schema_ok is True

    with pytest.raises(FileFormatValidationError) as fmt_exc:
        validate_format(client, "data", "bad.parquet", "parquet", uri_scheme="gs")
    assert "gs://data/bad.parquet" in str(fmt_exc.value)

    with pytest.raises(SchemaValidationError) as schema_exc:
        validate_format(
            client,
            "data",
            "t/dt=2026-01-01/region=us/part-0.parquet",
            "parquet",
            expected_schema={"id": "int64", "email": "string"},
            uri_scheme="gs",
        )
    assert schema_exc.value.query_name == "gs://data/t/dt=2026-01-01/region=us/part-0.parquet"


def test_404_raises_gcs_object_not_found_and_other_errors_propagate(monkeypatch):
    from google.api_core.exceptions import Forbidden

    forbidden_blob = MagicMock()
    forbidden_blob.reload.side_effect = Forbidden("denied")
    forbidden_blob.download_as_bytes.side_effect = Forbidden("denied")
    forbidden_blob.delete.side_effect = Forbidden("denied")

    client, _ = _client_with_blobs(monkeypatch, {"forbidden.csv": forbidden_blob})

    with pytest.raises(GcsObjectNotFoundError) as exc:
        client.head_object("data", "missing.csv")
    assert exc.value.bucket == "data"
    assert exc.value.key == "missing.csv"

    with pytest.raises(GcsObjectNotFoundError):
        client.get_object("data", "missing.csv")

    with pytest.raises(GcsObjectNotFoundError):
        client.read_prefix("data", "missing.csv", 16)

    with pytest.raises(GcsObjectNotFoundError):
        client.open_read("data", "missing.csv")

    with pytest.raises(GcsObjectNotFoundError):
        client.delete("data", "missing.csv")

    with pytest.raises(Forbidden):
        client.head_object("data", "forbidden.csv")

    with pytest.raises(Forbidden):
        client.get_object("data", "forbidden.csv")


def test_thread_local_storage_client_per_thread(monkeypatch):
    created: list[object] = []

    def make_client(**kwargs):
        obj = SimpleNamespace(kwargs=kwargs)
        created.append(obj)
        return obj

    monkeypatch.setattr("google.cloud.storage.Client", make_client)
    from google.auth.credentials import AnonymousCredentials

    gcs = GcsClient(AnonymousCredentials(), project="p1", endpoint_url="http://127.0.0.1:14443")

    assert "STORAGE_EMULATOR_HOST" not in os.environ
    c1 = gcs._client()
    c2 = gcs._client()
    assert c1 is c2
    assert c1.kwargs["client_options"] == {"api_endpoint": "http://127.0.0.1:14443"}

    other: list[object] = []
    t = threading.Thread(target=lambda: other.append(gcs._client()))
    t.start()
    t.join()

    assert len(other) == 1
    assert other[0] is not c1
    assert len(created) == 2


def test_read_prefix_returns_empty_bytes_for_empty_object(monkeypatch):
    from google.api_core.exceptions import RequestRangeNotSatisfiable

    empty_blob = MagicMock()
    empty_blob.download_as_bytes.side_effect = RequestRangeNotSatisfiable("416")
    normal_blob = MagicMock()
    normal_blob.download_as_bytes.return_value = b"abcdef"

    client, _ = _client_with_blobs(monkeypatch, {"empty.csv": empty_blob, "normal.csv": normal_blob})

    assert client.read_prefix("data", "empty.csv", 100) == b""
    assert client.read_prefix("data", "normal.csv", 4) == b"abcd"
    normal_blob.download_as_bytes.assert_called_with(start=0, end=3, checksum=None)


def test_upload_accepts_read_only_stream_and_terminates_on_error(monkeypatch):
    class ReadOnlyStream:
        def __init__(self, chunks: list[bytes], fail_after: int | None = None):
            self._chunks = list(chunks)
            self._idx = 0
            self._fail_after = fail_after

        def read(self, size: int = -1) -> bytes:
            if self._fail_after is not None and self._idx >= self._fail_after:
                raise OSError("mid-stream failure")
            if self._idx >= len(self._chunks):
                return b""
            chunk = self._chunks[self._idx]
            self._idx += 1
            return chunk

    written = bytearray()
    writer_ok = MagicMock()
    writer_ok.write.side_effect = lambda b: written.extend(b)

    blob_ok = MagicMock()
    blob_ok.open.return_value = writer_ok

    blob_fail = MagicMock()
    from google.cloud.storage.fileio import BlobWriter

    fake_upload = MagicMock()
    fake_upload.upload_url = "http://127.0.0.1:14443/upload/resumable/abc"
    fake_transport = MagicMock()
    real_writer = BlobWriter(blob_fail, chunk_size=256 * 1024)
    real_writer._upload_and_transport = (fake_upload, fake_transport)
    blob_fail.open.return_value = real_writer

    client, _ = _client_with_blobs(monkeypatch, {"ok.bin": blob_ok, "fail.bin": blob_fail})

    client.upload("data", "ok.bin", ReadOnlyStream([b"hello ", b"world"]))
    blob_ok.open.assert_called_once_with("wb")
    assert bytes(written) == b"hello world"
    writer_ok.close.assert_called_once()
    writer_ok.terminate.assert_not_called()

    with pytest.raises(OSError, match="mid-stream failure"):
        client.upload("data", "fail.bin", ReadOnlyStream([b"part1", b"part2"], fail_after=1))

    fake_transport.delete.assert_called_once_with("http://127.0.0.1:14443/upload/resumable/abc")
    assert real_writer.closed is True


def test_open_read_raw_true_returns_stored_gzip_bytes_and_is_seekable(monkeypatch):
    raw_gzip = gzip.compress(b"hello world")
    blob = MagicMock()
    blob.size = len(raw_gzip)

    def fake_download_as_bytes(start=None, end=None, raw_download=False, **kwargs):
        assert raw_download is True
        return raw_gzip[start : (None if end is None else end + 1)]

    blob.download_as_bytes.side_effect = fake_download_as_bytes

    from google.cloud.storage.fileio import BlobReader

    blob.open.side_effect = lambda mode="r", raw_download=False, **kw: BlobReader(blob, raw_download=raw_download)

    client, _ = _client_with_blobs(monkeypatch, {"archive.csv.gz": blob})
    stream = client.open_read("data", "archive.csv.gz", raw=True)

    assert stream.seekable() is True
    assert stream.read() == raw_gzip
    assert gzip.decompress(raw_gzip) == b"hello world"
    blob.open.assert_called_once_with("rb", raw_download=True)
