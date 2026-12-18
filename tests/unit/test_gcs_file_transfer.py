"""Unit tests for ``gcs`` discovery, endpoint, transfer, RemoteFileSourceSession,
kind validation, lazy imports, and is_transport_error.
"""
from __future__ import annotations

import ast
import io
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from api.schemas import JobDefinition
from api.services import file_transfer as ft
from api.services.multi_file_remote import RemoteFileSourceSession, build_gcs_client
from etl_framework.exceptions import GCPCredentialError, GcsObjectNotFoundError
from etl_framework.reconciliation.file_mapping import (
    _MAX_RECURSION_DEPTH,
    DiscoveredFile,
    FileMappingSpec,
    FileSourceSpec,
    discover_gcs_files,
)
from etl_framework.reconciliation.file_transfer_spec import (
    LOCATION_KINDS,
    REMOTE_KINDS,
    file_transfer_param_errors,
    parse_file_transfer_params,
)
from etl_framework.repository import database as _db_module
from etl_framework.repository.database import Base
import etl_framework.repository.models  # noqa: F401
from etl_framework.repository.repository import FileServerProfileRepository
from etl_framework.runner.job_validation import _validate_file_watcher


class _FakeGcsClient:
    """In-memory fake matching GcsClient's interface for unit tests."""

    def __init__(self, objects: dict[tuple[str, str], bytes] | None = None, *, truncated_on_read: set[tuple[str, str]] | None = None) -> None:
        self.objects: dict[tuple[str, str], bytes] = dict(objects or {})
        self.truncated_on_read: set[tuple[str, str]] = set(truncated_on_read or set())
        self.open_read_calls: list[tuple[str, str, bool]] = []

    def list_objects(self, bucket: str, prefix: str):
        for (bkt, key), data in sorted(self.objects.items()):
            if bkt == bucket and key.startswith(prefix):
                yield {"Key": key, "Size": len(data), "ETag": "e"}

    def head_object(self, bucket: str, key: str) -> dict:
        if (bucket, key) not in self.objects or key.endswith("/"):
            raise GcsObjectNotFoundError(bucket, key)
        return {"ContentLength": len(self.objects[(bucket, key)]), "ETag": "e"}

    def get_object(self, bucket: str, key: str) -> bytes:
        if (bucket, key) not in self.objects:
            raise GcsObjectNotFoundError(bucket, key)
        return self.objects[(bucket, key)]

    def read_prefix(self, bucket: str, key: str, limit: int) -> bytes:
        data = self.get_object(bucket, key)
        return data[:limit]

    def open_read(self, bucket: str, key: str, *, raw: bool = False):
        self.open_read_calls.append((bucket, key, raw))
        data = self.get_object(bucket, key)
        if (bucket, key) in self.truncated_on_read:
            data = data[: max(1, len(data) // 2)]
        return io.BytesIO(data)

    def upload(self, bucket: str, key: str, stream) -> None:
        self.objects[(bucket, key)] = stream.read()

    def delete(self, bucket: str, key: str) -> None:
        if (bucket, key) not in self.objects:
            raise GcsObjectNotFoundError(bucket, key)
        del self.objects[(bucket, key)]


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))
    with Session(engine) as session:
        yield session


def test_discover_gcs_files_requires_gs_root():
    client = _FakeGcsClient()
    with pytest.raises(ValueError, match="gs://bucket/prefix"):
        discover_gcs_files(client, "s3://bkt/in", "*.csv")
    with pytest.raises(ValueError, match="gs://bucket/prefix"):
        discover_gcs_files(client, "/local/path", "*.csv")


def test_discover_gcs_files_tokens_nesting_placeholders_and_special_chars():
    client = _FakeGcsClient({
        ("bkt", "in/"): b"",  # folder placeholder object
        ("bkt", "in/sub/"): b"",
        ("bkt", "in/sales_eu_20260101.csv"): b"id\n1\n",
        ("bkt", "in/a b#1.csv"): b"id\n2\n",
        ("bkt", "in/sub/sales_us_20260102.csv"): b"id\n3\n",
        ("bkt", "in/" + "/".join(["d"] * (_MAX_RECURSION_DEPTH + 1)) + "/sales_deep_20260103.csv"): b"id\n4\n",
        ("bkt", "in/notes.txt"): b"ignore",
    })

    flat = discover_gcs_files(client, "gs://bkt/in", "sales_{region}_{date:%Y%m%d}.csv")
    assert [(f.path, f.file_name, f.tokens) for f in flat] == [
        ("gs://bkt/in/sales_eu_20260101.csv", "sales_eu_20260101.csv", {"region": "eu", "date": "20260101"}),
    ]

    deep = discover_gcs_files(client, "gs://bkt/in/", "sales_{region}_{date:%Y%m%d}.csv", recursive=True)
    assert [f.file_name for f in deep] == ["sales_eu_20260101.csv", "sales_us_20260102.csv"]

    special = discover_gcs_files(client, "gs://bkt/in", "*.csv")
    paths = [f.path for f in special]
    assert "gs://bkt/in/a%20b%231.csv" in paths
    assert all(not f.path.endswith("/") for f in special)

    src_ep = ft.GcsEndpoint("gs://bkt/in", client, "gcs-prof")
    dst_ep = ft.GcsEndpoint("gs://bkt/out", client, "gcs-prof")
    special_file = next(f for f in special if f.file_name == "a b#1.csv")
    rel = src_ep.relative_of(special_file)
    assert rel == "a b#1.csv"
    dest_uri = dst_ep.destination_for(rel)
    assert dest_uri == "gs://bkt/out/a%20b%231.csv"
    assert dst_ep._split(dest_uri) == ("bkt", "out/a b#1.csv")


def test_remote_session_read_file_and_empty_read_text_for_gcs(db, monkeypatch):
    FileServerProfileRepository(db).create({
        "name": "gcs_emu",
        "kind": "gcs",
        "auth_method": "anonymous",
        "gcp_project": "atom-test",
        "endpoint_url": "http://127.0.0.1:14443",
    })
    fake = _FakeGcsClient({
        ("bkt", "in/a b#1.csv"): b"id,name\n1,Alice\n2,Bob\n",
        ("bkt", "in/empty.txt"): b"",
    })
    monkeypatch.setattr("api.services.multi_file_remote.build_gcs_client", lambda profile, spec: fake)

    spec_csv = FileSourceSpec(kind="gcs", root="gs://bkt/in", pattern="*.csv", credentials_ref="gcs_emu")
    spec_empty = FileSourceSpec(kind="gcs", root="gs://bkt/in", pattern="empty.txt", credentials_ref="gcs_emu")

    with RemoteFileSourceSession(db) as session:
        csv_files = session.discover(spec_csv)
        assert len(csv_files) == 1
        df = session.read_file(csv_files[0], spec_csv)
        assert df.to_dict("list") == {"id": [1, 2], "name": ["Alice", "Bob"]}

        empty_files = session.discover(spec_empty)
        assert len(empty_files) == 1
        assert session.read_text(empty_files[0], spec_empty) == ""


def test_two_gcs_profiles_on_same_endpoint_share_location_key_and_catch_self_copy(db, monkeypatch):
    repo = FileServerProfileRepository(db)
    repo.create({
        "name": "gcs_one",
        "kind": "gcs",
        "auth_method": "anonymous",
        "endpoint_url": "http://127.0.0.1:14443/",
    })
    repo.create({
        "name": "gcs_two",
        "kind": "gcs",
        "auth_method": "anonymous",
        "endpoint_url": "http://127.0.0.1:14443",
    })
    repo.create({
        "name": "gcs_other",
        "kind": "gcs",
        "auth_method": "anonymous",
        "endpoint_url": "http://127.0.0.1:24443",
    })
    fake = _FakeGcsClient({("bkt", "data/file.csv"): b"id\n1\n"})
    monkeypatch.setattr("api.services.multi_file_remote.build_gcs_client", lambda profile, spec: fake)

    spec1 = FileSourceSpec(kind="gcs", root="gs://bkt/data", pattern="*.csv", credentials_ref="gcs_one")
    spec2 = FileSourceSpec(kind="gcs", root="gs://bkt/data", pattern="*", credentials_ref="gcs_two")
    spec_other = FileSourceSpec(kind="gcs", root="gs://bkt/data", pattern="*", credentials_ref="gcs_other")

    with RemoteFileSourceSession(db) as session:
        assert session.location_key_for(spec1) == ("gcs", "http://127.0.0.1:14443")
        assert session.location_key_for(spec1) == session.location_key_for(spec2)
        assert session.location_key_for(spec1) != session.location_key_for(spec_other)

        src_ep = ft.build_endpoint(session, spec1)
        dst_ep = ft.build_endpoint(session, spec2)
        assert isinstance(src_ep, ft.GcsEndpoint)
        files = session.discover(spec1)
        with pytest.raises(ft.TransferError, match="same object"):
            ft.plan_transfer(files, src_ep, dst_ep, on_exists="overwrite", preserve_structure=False)


def test_gcs_endpoint_reads_with_raw_true_and_truncated_source_leaves_no_dest():
    src_client = _FakeGcsClient(
        {("src-bkt", "in/data.csv"): b"0123456789"},
        truncated_on_read={("src-bkt", "in/data.csv")},
    )
    dst_client = _FakeGcsClient()
    src_ep = ft.GcsEndpoint("gs://src-bkt/in", src_client, "src")
    dst_ep = ft.GcsEndpoint("gs://dst-bkt/out", dst_client, "dst")

    files = discover_gcs_files(src_client, "gs://src-bkt/in", "*.csv")
    plan = ft.plan_transfer(files, src_ep, dst_ep, on_exists="fail", preserve_structure=False)
    outcome = ft.run_transfer(plan, src_ep, dst_ep)

    assert src_client.open_read_calls == [("src-bkt", "in/data.csv", True)]
    assert isinstance(outcome.failed_exc, ft.TransferError)
    assert "source truncated" in outcome.error
    assert dst_client.objects == {}


def test_gcs_endpoint_exists_many_and_idempotent_delete():
    client = _FakeGcsClient({("bkt", "out/a.csv"): b"1", ("bkt", "out/b.csv"): b"2"})
    ep = ft.GcsEndpoint("gs://bkt/out", client, "p")

    assert ep.exists_many(["gs://bkt/out/a.csv", "gs://bkt/out/missing.csv"]) == {"gs://bkt/out/a.csv"}
    ep.delete("gs://bkt/out/missing.csv")  # must not raise
    ep.delete("gs://bkt/out/a.csv")
    assert not ep.exists("gs://bkt/out/a.csv")


def test_is_transport_error_recognizes_google_and_requests_errors():
    from google.api_core.exceptions import GoogleAPICallError, RetryError
    from google.auth.exceptions import GoogleAuthError
    import requests.exceptions

    assert ft.is_transport_error(GoogleAuthError("bad creds")) is True
    assert ft.is_transport_error(GoogleAPICallError("rpc failed")) is True
    assert ft.is_transport_error(RetryError("timed out", cause=RuntimeError("boom"))) is True
    assert ft.is_transport_error(requests.exceptions.ConnectionError("refused")) is True
    assert ft.is_transport_error(GCPCredentialError("missing json")) is True
    assert ft.is_transport_error(GcsObjectNotFoundError("bkt", "k")) is False


def test_a_refused_upload_is_a_transport_error():
    import requests
    from google.cloud.storage.exceptions import InvalidResponse

    refused = requests.Response()
    refused.status_code = 403
    assert ft.is_transport_error(InvalidResponse(refused, "Request failed with status code", 403)) is True


def test_gcs_kind_accepted_in_all_specs_and_validation():
    assert "gcs" in LOCATION_KINDS
    assert "gcs" in REMOTE_KINDS

    xfer_params = {
        "source": {"kind": "gcs", "root": "gs://bkt/in", "pattern": "*.csv", "credentials_ref": "g"},
        "destination": {"kind": "gcs", "root": "gs://bkt/out", "credentials_ref": "g"},
    }
    assert file_transfer_param_errors(xfer_params) == []
    assert parse_file_transfer_params(xfer_params).source.kind == "gcs"

    bad_xfer = file_transfer_param_errors({
        "source": {"kind": "gcs", "root": "gs://bkt/in", "pattern": "*.csv"},
        "destination": {"kind": "local", "root": "/out"},
    })
    assert [field for field, _ in bad_xfer] == ["params.source.credentials_ref"]

    mapping_spec = FileMappingSpec.from_params({"file_mapping": {
        "match_on": [],
        "source": {"kind": "gcs", "root": "gs://bkt/a", "pattern": "*.csv", "credentials_ref": "g"},
        "target": {"kind": "s3", "root": "s3://bkt/b", "pattern": "*.csv", "credentials_ref": "s"},
    }})
    assert mapping_spec.source.kind == "gcs"

    watcher_job = JobDefinition(
        name="watch_gcs",
        job_type="file_watcher",
        params={"location": {"kind": "gcs", "root": "gs://bkt/in", "pattern": "*.csv", "credentials_ref": "g"}, "max_tries": 2},
    )
    assert watcher_job.job_type == "file_watcher"
    issues: list = []
    _validate_file_watcher(watcher_job.params, issues)
    assert issues == []


def test_build_gcs_client_uses_per_profile_endpoint_and_never_sets_env(monkeypatch):
    import os
    from etl_framework.repository.repository import ResolvedFileServerProfile

    monkeypatch.delenv("STORAGE_EMULATOR_HOST", raising=False)
    prof = ResolvedFileServerProfile(
        id=1, name="gcs_emu", kind="gcs", host=None, port=22, username=None,
        auth_method="anonymous", password=None, private_key=None, key_passphrase=None,
        host_key_fingerprint=None, aws_access_key_id=None, aws_secret_access_key=None,
        aws_session_token=None, region_name=None, endpoint_url="http://127.0.0.1:14443",
        gcp_project="atom-test",
    )
    client = build_gcs_client(prof, FileSourceSpec(kind="gcs", root="gs://bkt/in", pattern="*"))
    assert client._endpoint_url == "http://127.0.0.1:14443"
    assert client._project == "atom-test"
    assert "STORAGE_EMULATOR_HOST" not in os.environ


def test_no_top_level_google_imports():
    root = Path(__file__).resolve().parents[2]
    for rel in (
        "api/services/file_transfer.py",
        "api/services/multi_file_remote.py",
        "etl_framework/gcp/storage.py",
    ):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Import):
                assert not any(alias.name.startswith("google") for alias in node.names), f"top-level google import in {rel}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("google"), f"top-level google import in {rel}"
