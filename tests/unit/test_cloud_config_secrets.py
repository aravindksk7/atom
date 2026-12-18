from __future__ import annotations

import importlib
import json

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from api.main import app
from etl_framework.config.models import ApiEndpointEntry, EnvironmentConfig, SECRET_FIELDS
from etl_framework.repository import database as _db_module
from etl_framework.repository.database import Base
import etl_framework.repository.models  # noqa: F401
from etl_framework.repository.models import AuditEvent, SavedConfig
from etl_framework.repository.repository import ConfigRepository, TokenRepository

NEW_SECRETS = ("airflow_password", "airflow_token", "gcp_credentials_json")


@pytest.fixture
def db_engine(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))
    return engine


@pytest.fixture
def db_session(db_engine):
    with Session(db_engine) as db:
        yield db


@pytest.fixture
def config_repo(db_session):
    return ConfigRepository(db_session)


@pytest.fixture
def client(db_engine):
    with Session(db_engine) as db:
        raw, _ = TokenRepository(db).create("admin", is_admin=True)
    with TestClient(app, headers={"Authorization": f"Bearer {raw}"}) as c:
        yield c


@pytest.fixture
def encryption_key(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("WEBHOOK_ENCRYPTION_KEY", key)
    import api.services.secret_store as secret_store
    importlib.reload(secret_store)
    yield key
    monkeypatch.delenv("WEBHOOK_ENCRYPTION_KEY", raising=False)
    importlib.reload(secret_store)


def create_config(client: TestClient, name: str = "cloud-env", env_name: str = "dev", **overrides) -> dict:
    config_data = {
        "db_host": "localhost",
        "db_password": "dbpw",
        **overrides,
    }
    resp = client.post(
        "/api/configs",
        json={"name": name, "env_name": env_name, "config_data": config_data},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def latest_audit_diff(db_session: Session) -> dict | None:
    db_session.expire_all()
    event = db_session.query(AuditEvent).order_by(AuditEvent.id.desc()).first()
    assert event is not None
    return event.diff


def test_new_secrets_are_registered():
    assert set(NEW_SECRETS) <= SECRET_FIELDS


def test_config_api_masks_new_secrets(client):
    created = create_config(client, **{k: "s3cr3t" for k in NEW_SECRETS})
    data = created["config_data"]
    assert all(data[k] == "********" for k in NEW_SECRETS)

    fetched = client.get(f"/api/configs/{created['id']}")
    assert fetched.status_code == 200
    assert all(fetched.json()["config_data"][k] == "********" for k in NEW_SECRETS)


def test_config_api_does_not_mask_empty_secrets(client):
    created = create_config(client, name="empty-secrets")

    listed = client.get("/api/configs")
    assert listed.status_code == 200
    item = next(c for c in listed.json() if c["id"] == created["id"])
    assert all(item["config_data"][k] == "" for k in NEW_SECRETS)

    fetched = client.get(f"/api/configs/{created['id']}")
    assert fetched.status_code == 200
    assert all(fetched.json()["config_data"][k] == "" for k in NEW_SECRETS)

    explicit_empty = create_config(
        client,
        name="explicit-empty-secrets",
        **{k: "" for k in NEW_SECRETS},
        connections={"src": {"db_host": "h", "db_password": ""}},
        api_endpoints={"ep": {"base_url": "https://api.example.com", "auth_token": ""}},
    )
    assert all(explicit_empty["config_data"][k] == "" for k in NEW_SECRETS)
    assert explicit_empty["config_data"]["connections"]["src"]["db_password"] == ""
    assert explicit_empty["config_data"]["api_endpoints"]["ep"]["auth_token"] == ""


def test_saving_the_mask_keeps_the_stored_secret(client, config_repo):
    created = create_config(client, **{k: "s3cr3t" for k in NEW_SECRETS})
    for key in NEW_SECRETS:
        assert created["config_data"][key] == "********"
    resp = client.put(
        f"/api/configs/{created['id']}",
        json={"config_data": created["config_data"]},
    )
    assert resp.status_code == 200, resp.text
    stored = config_repo.get(created["id"]).config_json
    for key in NEW_SECRETS:
        assert stored[key] == "s3cr3t"


def test_audit_event_for_update_has_no_secret(client, db_session):
    created = create_config(client, **{k: "s3cr3t" for k in NEW_SECRETS})
    resp = client.put(
        f"/api/configs/{created['id']}",
        json={"name": "cloud-env-renamed"},
    )
    assert resp.status_code == 200, resp.text
    diff = latest_audit_diff(db_session)
    dumped = json.dumps(diff)
    assert "s3cr3t" not in dumped
    assert "dbpw" not in dumped
    assert diff["before"]["config_data"]["db_password"] == "********"
    for key in NEW_SECRETS:
        assert diff["before"]["config_data"][key] == "********"


def test_validate_accepts_masked_credentials(client):
    resp = client.post(
        "/api/configs/validate",
        json={
            "env_name": "dev",
            "config_data": {
                "db_host": "localhost",
                "db_password": "********",
                "gcp_auth": "credentials_json",
                "gcp_credentials_json": "********",
            },
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True


def test_old_plaintext_airflow_password_still_readable(db_session, encryption_key):
    cfg = SavedConfig(
        name="legacy-airflow",
        env_name="dev",
        config_json={
            "db_host": "localhost",
            "db_password": "plain-db-password",
            "airflow_password": "plain-airflow-password",
            "airflow_token": "plain-airflow-token",
            "gcp_credentials_json": '{"type":"service_account"}',
        },
    )
    db_session.add(cfg)
    db_session.commit()
    db_session.refresh(cfg)

    fetched = ConfigRepository(db_session).get(cfg.id)
    assert fetched is not None
    assert fetched.config_json["airflow_password"] == "plain-airflow-password"
    assert fetched.config_json["airflow_token"] == "plain-airflow-token"
    assert fetched.config_json["gcp_credentials_json"] == '{"type":"service_account"}'


def test_new_secrets_encrypted_at_rest(db_session, encryption_key):
    repo = ConfigRepository(db_session)
    cfg = repo.create(
        name="enc-cloud",
        env_name="dev",
        config_data={
            "db_host": "localhost",
            "db_password": "dbpw",
            **{k: f"val-{k}" for k in NEW_SECRETS},
        },
    )
    raw = db_session.execute(
        select(SavedConfig.config_json).where(SavedConfig.id == cfg.id)
    ).scalar_one()
    for key in NEW_SECRETS:
        assert raw[key] != f"val-{key}"
        assert repo.get(cfg.id).config_json[key] == f"val-{key}"


def test_environment_config_cloud_and_airflow_defaults():
    cfg = EnvironmentConfig(db_host="localhost", db_password="pw")
    assert cfg.airflow_auth == ""
    assert cfg.airflow_url == ""
    assert cfg.airflow_username == ""
    assert cfg.airflow_password == ""
    assert cfg.airflow_token == ""
    assert cfg.airflow_api_version == ""
    assert cfg.mwaa_environment == ""
    assert cfg.composer_environment == ""
    assert cfg.gcp_auth == "adc"
    assert cfg.gcp_project == ""
    assert cfg.gcp_location == ""
    assert cfg.gcp_credentials_json == ""
    assert cfg.gcp_impersonate_service_account == ""
    assert cfg.gcp_storage_endpoint_url == ""
    assert cfg.gcp_bigquery_endpoint_url == ""
    assert cfg.gcp_max_bytes_billed == 10737418240


def test_environment_config_validates_literals_and_max_bytes_billed():
    cfg = EnvironmentConfig(
        db_host="localhost",
        db_password="pw",
        airflow_auth="google",
        airflow_api_version="v2",
        gcp_auth="credentials_json",
        gcp_project="  my-proj  ",
        gcp_credentials_json="not-parsed-at-model-validation",
        gcp_max_bytes_billed=1024,
    )
    assert cfg.airflow_auth == "google"
    assert cfg.airflow_api_version == "v2"
    assert cfg.gcp_auth == "credentials_json"
    assert cfg.gcp_project == "my-proj"
    assert cfg.gcp_max_bytes_billed == 1024

    with pytest.raises(ValidationError):
        EnvironmentConfig(db_host="localhost", db_password="pw", gcp_max_bytes_billed=0)

    with pytest.raises(ValidationError):
        EnvironmentConfig(db_host="localhost", db_password="pw", gcp_max_bytes_billed=-10)

    with pytest.raises(ValidationError):
        EnvironmentConfig(db_host="localhost", db_password="pw", airflow_auth="invalid")

    with pytest.raises(ValidationError):
        EnvironmentConfig(db_host="localhost", db_password="pw", airflow_api_version="v3")

    with pytest.raises(ValidationError):
        EnvironmentConfig(db_host="localhost", db_password="pw", gcp_auth="iam")


def test_secrets_blanked_by_a_bundle_export_read_as_empty():
    """A bundle import stores null for each secret it left out."""
    secrets = SECRET_FIELDS & set(EnvironmentConfig.model_fields)
    env = EnvironmentConfig(db_host="h", **dict.fromkeys(secrets))
    assert {getattr(env, field) for field in secrets} == {""}

    endpoint_secrets = SECRET_FIELDS & set(ApiEndpointEntry.model_fields)
    endpoint = ApiEndpointEntry(**dict.fromkeys(endpoint_secrets))
    assert {getattr(endpoint, field) for field in endpoint_secrets} == {""}


def test_validation_errors_never_quote_the_rejected_settings():
    with pytest.raises(ValidationError) as err:
        EnvironmentConfig(db_password="hunter2", gcp_credentials_json={"private_key": "hunter2"})
    assert "db_host" in str(err.value)
    assert "hunter2" not in str(err.value)
