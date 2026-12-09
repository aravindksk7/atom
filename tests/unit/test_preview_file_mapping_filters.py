from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from api.main import app
from api.services import file_source
from etl_framework.repository import database as _db_module
from etl_framework.repository.database import Base
import etl_framework.repository.models  # noqa: F401
from etl_framework.repository.repository import CustomVariableRepository, TokenRepository


@pytest.fixture
def engine(monkeypatch, tmp_path):
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=eng))
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))
    return eng


@pytest.fixture
def client(engine):
    with Session(engine) as db:
        raw, _ = TokenRepository(db).create("admin", is_admin=True)
    with TestClient(app, headers={"Authorization": f"Bearer {raw}"}) as c:
        yield c


def _mapping(tmp_path, **extra):
    base = {
        "strategy": "explicit", "match_on": ["date"],
        "source": {"kind": "local", "root": str(tmp_path / "s"), "pattern": "T_{date:%Y%m%d}.csv"},
        "target": {"kind": "local", "root": str(tmp_path / "t"), "pattern": "T_{date:%Y%m%d}.csv"},
    }
    base.update(extra)
    return base


def _seed(tmp_path, days=("20260101", "20260102")):
    for side in ("s", "t"):
        (tmp_path / side).mkdir(exist_ok=True)
        for day in days:
            (tmp_path / side / f"T_{day}.csv").write_text("id\n1\n")


def test_preview_applies_literal_filter(client, tmp_path):
    _seed(tmp_path)
    resp = client.post("/api/jobs/preview-file-mapping",
                       json={"file_mapping": _mapping(tmp_path, filters={"date": "20260102"})})
    assert resp.status_code == 200, resp.text
    assert resp.json()["pairs_total"] == 1


def test_preview_resolves_variable_filter(client, engine, tmp_path):
    _seed(tmp_path)
    with Session(engine) as db:
        CustomVariableRepository(db).create(
            name="business_date", var_type="date", default_value="2026-01-01", description="")
    resp = client.post("/api/jobs/preview-file-mapping",
                       json={"file_mapping": _mapping(tmp_path, filters={"date": "{{business_date:%Y%m%d}}"})})
    assert resp.status_code == 200, resp.text
    assert resp.json()["pairs"][0]["key"] == {"date": "20260101"}


def test_preview_reports_unresolved_variable(client, tmp_path):
    _seed(tmp_path)
    resp = client.post("/api/jobs/preview-file-mapping",
                       json={"file_mapping": _mapping(tmp_path, filters={"date": "{{missing:%Y%m%d}}"})})
    assert resp.status_code == 422
    assert "unresolved variable" in resp.json()["detail"]


def test_preview_honours_recursive(client, tmp_path):
    _seed(tmp_path, days=("20260102",))
    (tmp_path / "s" / "sub").mkdir()
    (tmp_path / "s" / "sub" / "T_20260101.csv").write_text("id\n1\n")
    (tmp_path / "t" / "T_20260101.csv").write_text("id\n1\n")
    mapping = _mapping(tmp_path)
    mapping["source"]["recursive"] = True
    assert client.post("/api/jobs/preview-file-mapping", json={"file_mapping": mapping}).json()["pairs_total"] == 2


def test_preview_resolves_variables_with_the_configs_override(client, engine, tmp_path):
    """A run launched with a Config uses that Config's variable overrides; the
    preview given the same config_id must pick the same files."""
    from etl_framework.repository.repository import ConfigRepository
    _seed(tmp_path)
    with Session(engine) as db:
        CustomVariableRepository(db).create(
            name="business_date", var_type="date", default_value="2026-01-01", description="")
        cfg_id = ConfigRepository(db).create(
            "qa", "qa", {"variables": {"business_date": "2026-01-02"}}).id
    body = {"file_mapping": _mapping(tmp_path, filters={"date": "{{business_date:%Y%m%d}}"})}
    resp = client.post("/api/jobs/preview-file-mapping", json={**body, "config_id": cfg_id})
    assert resp.status_code == 200, resp.text
    assert resp.json()["pairs"][0]["key"] == {"date": "20260102"}
    assert client.post("/api/jobs/preview-file-mapping", json={**body, "config_id": 999}).status_code == 404
