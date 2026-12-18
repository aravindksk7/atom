"""Unit tests for ``gcs`` file server profiles: schema/DB migration,
encryption-at-rest, masking, validation, config bundle export/import, and
Test Connection behavior.
"""
from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from api.main import app
from api.services.config_bundle import BUNDLE_VERSION, apply_bundle, build_bundle
from api.services.file_server_validation import file_server_profile_errors
from etl_framework.repository import database as _db_module
from etl_framework.repository.database import Base, _ensure_file_server_columns, get_db
import etl_framework.repository.models  # noqa: F401
from etl_framework.repository.models import FileServerProfile
from etl_framework.repository.repository import FileServerProfileRepository, TokenRepository


_FAKE_SA_JSON = json.dumps({
    "type": "service_account",
    "project_id": "proj-1",
    "private_key_id": "k1",
    "private_key": "-----BEGIN PRIVATE KEY-----\nMIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQCtest\n-----END PRIVATE KEY-----\n",
    "client_email": "sa@proj-1.iam.gserviceaccount.com",
    "client_id": "12345",
    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
    "token_uri": "https://oauth2.googleapis.com/token",
})


@pytest.fixture
def encryption_key(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("WEBHOOK_ENCRYPTION_KEY", key)
    import api.services.secret_store as secret_store
    importlib.reload(secret_store)
    yield key
    monkeypatch.delenv("WEBHOOK_ENCRYPTION_KEY", raising=False)
    importlib.reload(secret_store)


@pytest.fixture
def client(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    def override_get_db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    with Session(engine) as db:
        raw, _ = TokenRepository(db).create("test")
    with TestClient(app, headers={"Authorization": f"Bearer {raw}"}) as c:
        c.engine = engine
        yield c
    app.dependency_overrides.clear()


def _db() -> Session:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return Session(engine)


def test_ensure_file_server_columns_adds_gcp_columns_to_existing_db():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE file_server_profiles ("
            "id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL, kind VARCHAR(10) NOT NULL, "
            "description TEXT NOT NULL DEFAULT '', port INTEGER NOT NULL DEFAULT 22, "
            "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        ))

    _ensure_file_server_columns(engine)
    _ensure_file_server_columns(engine)  # idempotent

    cols = {c["name"] for c in inspect(engine).get_columns("file_server_profiles")}
    assert {"gcp_credentials_json", "gcp_project", "gcp_impersonate_service_account"} <= cols


def test_gcs_credentials_json_encrypted_at_rest_and_hidden_from_repr(encryption_key):
    db = _db()
    repo = FileServerProfileRepository(db)
    created = repo.create({
        "name": "gcs_prod",
        "kind": "gcs",
        "auth_method": "gcp_json",
        "gcp_credentials_json": _FAKE_SA_JSON,
        "gcp_project": "proj-1",
        "gcp_impersonate_service_account": "impersonated@proj-1.iam.gserviceaccount.com",
    })

    raw = db.query(FileServerProfile).filter_by(name="gcs_prod").one()
    assert raw.gcp_credentials_json is not None
    assert raw.gcp_credentials_json != _FAKE_SA_JSON
    assert "private_key" not in raw.gcp_credentials_json

    resolved = repo.get_decrypted_by_name("gcs_prod")
    assert resolved is not None
    assert resolved.gcp_credentials_json == _FAKE_SA_JSON
    assert resolved.gcp_project == "proj-1"
    assert resolved.gcp_impersonate_service_account == "impersonated@proj-1.iam.gserviceaccount.com"
    assert "MIIEvgIBADAN" not in repr(resolved)


def test_api_masks_gcp_credentials_json_and_preserves_masked_value_on_update(client, encryption_key):
    resp = client.post("/api/file-servers", json={
        "name": "gcs_sa",
        "kind": "gcs",
        "auth_method": "gcp_json",
        "gcp_credentials_json": _FAKE_SA_JSON,
        "gcp_project": "proj-1",
    })
    assert resp.status_code == 201
    created = resp.json()
    assert created["gcp_credentials_json"] == "********"
    assert created["gcp_project"] == "proj-1"

    listed = client.get("/api/file-servers").json()
    assert listed[0]["gcp_credentials_json"] == "********"

    updated = client.put(f"/api/file-servers/{created['id']}", json={
        "gcp_project": "proj-2",
        "gcp_credentials_json": created["gcp_credentials_json"],
    })
    assert updated.status_code == 200
    assert updated.json()["gcp_credentials_json"] == "********"
    assert updated.json()["gcp_project"] == "proj-2"

    with Session(client.engine) as db:
        resolved = FileServerProfileRepository(db).get_decrypted_by_name("gcs_sa")
    assert resolved is not None
    assert resolved.gcp_credentials_json == _FAKE_SA_JSON
    assert resolved.gcp_project == "proj-2"


def test_config_bundle_blanks_gcp_credentials_json(encryption_key):
    db = _db()
    FileServerProfileRepository(db).create({
        "name": "gcs_sa",
        "kind": "gcs",
        "auth_method": "gcp_json",
        "gcp_credentials_json": _FAKE_SA_JSON,
        "gcp_project": "proj-1",
        "gcp_impersonate_service_account": "imp@proj-1.iam.gserviceaccount.com",
        "endpoint_url": "http://127.0.0.1:14443",
    })

    bundle = build_bundle(db, {"file_servers": ["gcs_sa"]})
    assert bundle["bundle_version"] == BUNDLE_VERSION
    assert len(bundle["file_servers"]) == 1
    entry = bundle["file_servers"][0]
    assert entry["kind"] == "gcs"
    assert entry["gcp_credentials_json"] is None
    assert entry["gcp_project"] == "proj-1"
    assert entry["gcp_impersonate_service_account"] == "imp@proj-1.iam.gserviceaccount.com"
    assert entry["endpoint_url"] == "http://127.0.0.1:14443"

    target_db = _db()
    results = apply_bundle(target_db, bundle)
    assert results[0].status == "created"
    imported = FileServerProfileRepository(target_db).get_decrypted_by_name("gcs_sa")
    assert imported is not None
    assert imported.gcp_credentials_json is None
    assert imported.gcp_project == "proj-1"


@pytest.mark.parametrize("payload, expected_fragment", [
    ({"kind": "gcs", "auth_method": "anonymous"}, "endpoint_url"),
    ({"kind": "gcs", "auth_method": "anonymous", "endpoint_url": "   "}, "endpoint_url"),
    ({"kind": "gcs", "auth_method": "anonymous", "endpoint_url": "http://127.0.0.1:14443", "gcp_impersonate_service_account": "sa@x.iam.gserviceaccount.com"}, "impersonat"),
    ({"kind": "gcs", "auth_method": "gcp_json"}, "gcp_credentials_json"),
    ({"kind": "gcs", "auth_method": "gcp_json", "gcp_credentials_json": "   "}, "gcp_credentials_json"),
    ({"kind": "gcs", "auth_method": "password"}, "auth_method"),
    ({"kind": "gcs", "auth_method": "gcp_adc", "endpoint_url": "ftp://bad"}, "endpoint_url"),
    ({"kind": "gcs", "auth_method": "gcp_adc", "endpoint_url": "http://127.0.0.1:14443"}, "endpoint_url"),
    ({"kind": "gcs", "auth_method": "gcp_adc", "endpoint_url": "https://evil.example"}, "endpoint_url"),
    ({"kind": "gcs", "auth_method": "gcp_json", "gcp_credentials_json": "********", "endpoint_url": "http://127.0.0.1:14443"}, "endpoint_url"),
    ({"kind": "gcs", "auth_method": "gcp_json", "gcp_credentials_json": "********", "endpoint_url": "https://user@storage.googleapis.com"}, "endpoint_url"),
])
def test_gcs_profile_validation_rejects_invalid_combinations(client, payload, expected_fragment):
    errs = file_server_profile_errors(payload)
    assert errs and any(expected_fragment in e for e in errs)

    resp = client.post("/api/file-servers", json={"name": "bad_gcs", **payload})
    assert resp.status_code == 422


def test_gcs_profile_validation_accepts_valid_profiles(client):
    assert file_server_profile_errors({"kind": "gcs", "auth_method": "gcp_adc"}) == []
    assert file_server_profile_errors({
        "kind": "gcs",
        "auth_method": "gcp_adc",
        "endpoint_url": "https://storage.googleapis.com",
    }) == []
    assert file_server_profile_errors({
        "kind": "gcs", "auth_method": "gcp_json", "gcp_credentials_json": "********",
    }) == []
    assert file_server_profile_errors({
        "kind": "gcs", "auth_method": "anonymous", "endpoint_url": "http://127.0.0.1:14443",
    }) == []


def test_build_gcs_client_rejects_non_google_endpoint_for_oauth_profiles(monkeypatch):
    from api.services.multi_file_remote import build_gcs_client
    from etl_framework.exceptions import GCPCredentialError
    from etl_framework.reconciliation.file_mapping import FileSourceSpec

    monkeypatch.setattr(
        "etl_framework.gcp.credentials.build_credentials",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("build_credentials must not run")),
    )
    monkeypatch.setattr(
        "etl_framework.gcp.storage.GcsClient",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("GcsClient must not be built")),
    )

    for auth_method in ("gcp_adc", "gcp_json"):
        profile = SimpleNamespace(
            auth_method=auth_method,
            endpoint_url="http://127.0.0.1:14443",
            gcp_project="proj-1",
            gcp_credentials_json=_FAKE_SA_JSON if auth_method == "gcp_json" else "",
            gcp_impersonate_service_account="",
        )
        with pytest.raises(GCPCredentialError, match=r"googleapis\.com"):
            build_gcs_client(profile, FileSourceSpec(kind="gcs", root="gs://b", pattern="*.csv"))


def test_test_connection_gcs_never_calls_build_s3_client_and_handles_403_bucket_listing(client, monkeypatch):
    from google.api_core.exceptions import Forbidden

    created = client.post("/api/file-servers", json={
        "name": "gcs_adc",
        "kind": "gcs",
        "auth_method": "gcp_adc",
        "gcp_project": "proj-1",
    }).json()

    def _boom_s3(*args, **kwargs):
        raise AssertionError("build_s3_client must not be called for gcs profiles")

    monkeypatch.setattr("api.services.multi_file_remote.build_s3_client", _boom_s3)

    refreshed = []

    class _FakeCreds:
        def refresh(self, request):
            refreshed.append(request)

    class _FakeStorageClient:
        project = "proj-1"

        def list_buckets(self, max_results=None):
            assert max_results == 1
            raise Forbidden("storage.buckets.list denied")

    from etl_framework.gcp.storage import GcsClient

    gcs = GcsClient(_FakeCreds(), project="proj-1")
    monkeypatch.setattr(gcs, "_client", lambda: _FakeStorageClient())
    monkeypatch.setattr("api.services.multi_file_remote.build_gcs_client", lambda profile, spec: gcs)

    resp = client.post(f"/api/file-servers/{created['id']}/test")
    assert resp.status_code == 200
    body = resp.json()
    assert len(refreshed) == 1
    assert body["status"] == "ok"
    assert body["message"] == "Signed in. This account cannot list buckets, which is normal for object-only access."


def test_test_connection_gcs_returns_error_when_credential_refresh_fails(client, monkeypatch):
    from google.auth.exceptions import RefreshError
    from etl_framework.gcp.storage import GcsClient

    created = client.post("/api/file-servers", json={
        "name": "gcs_adc_err",
        "kind": "gcs",
        "auth_method": "gcp_adc",
        "gcp_project": "proj-1",
    }).json()

    class _BadCreds:
        def refresh(self, request):
            raise RefreshError("invalid_grant")

    gcs = GcsClient(_BadCreds(), project="proj-1")
    monkeypatch.setattr("api.services.multi_file_remote.build_gcs_client", lambda profile, spec: gcs)

    resp = client.post(f"/api/file-servers/{created['id']}/test")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "error"
    assert "invalid_grant" in body["message"]


def test_test_connection_gcs_anonymous_skips_refresh_and_lists_one_bucket(client, monkeypatch):
    from google.auth.credentials import AnonymousCredentials
    from etl_framework.gcp.storage import GcsClient

    created = client.post("/api/file-servers", json={
        "name": "gcs_emu",
        "kind": "gcs",
        "auth_method": "anonymous",
        "gcp_project": "atom-test",
        "endpoint_url": "http://127.0.0.1:14443",
    }).json()

    calls = []

    class _FakeStorageClient:
        project = "atom-test"

        def list_buckets(self, max_results=None):
            calls.append(max_results)
            return iter([SimpleNamespace(name="bkt")])

    gcs = GcsClient(AnonymousCredentials(), project="atom-test", endpoint_url="http://127.0.0.1:14443")
    monkeypatch.setattr(gcs, "_client", lambda: _FakeStorageClient())
    monkeypatch.setattr("api.services.multi_file_remote.build_gcs_client", lambda profile, spec: gcs)

    resp = client.post(f"/api/file-servers/{created['id']}/test")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert calls == [1]
