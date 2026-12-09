from __future__ import annotations

import shutil
from pathlib import Path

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
from etl_framework.repository.repository import TokenRepository

# Made-up stand-ins with the layout of real legacy results (synthetic_legacy/make_fixtures.py).
FIX = Path(__file__).resolve().parents[1] / "parity" / "fixtures" / "synthetic_legacy"
PROFILE = {
    "header_row": "auto", "read_as_text": True,
    "default_matcher": {"type": "same", "digits": 3},
    "matchers": {"PV01": {"type": "equals"}},
    "info_columns": ["Trade Id"],
}
KEYS = ["Product Description", "Commodity", "Book"]


@pytest.fixture
def client(monkeypatch, tmp_path):
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=eng))
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))
    for side, fixture in (("s", "EXPECTED_HEDGETRADEFUT_E_20261130.csv"), ("t", "CANDIDATE_HEDGETRADEFUT_E_20261130.csv")):
        (tmp_path / side).mkdir()
        shutil.copy(FIX / fixture, tmp_path / side / "HEDGETRADEFUT_E_20261130.csv")
    with Session(eng) as db:
        raw, _ = TokenRepository(db).create("admin", is_admin=True)
    with TestClient(app, headers={"Authorization": f"Bearer {raw}"}) as c:
        yield c


def _mapping(tmp_path, **extra):
    base = {
        "strategy": "explicit", "match_on": ["date"],
        "source": {"kind": "local", "root": str(tmp_path / "s"), "pattern": "HEDGETRADEFUT_E_{date:%Y%m%d}.csv"},
        "target": {"kind": "local", "root": str(tmp_path / "t"), "pattern": "HEDGETRADEFUT_E_{date:%Y%m%d}.csv"},
    }
    base.update(extra)
    return base


def test_dry_run_with_the_profile_passes_and_reports_info_differences(client, tmp_path):
    resp = client.post("/api/jobs/preview-comparison", json={
        "file_mapping": _mapping(tmp_path), "key_columns": KEYS, "comparison_profile": PROFILE,
    })
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert out["status"] == "PASSED"
    assert out["counts"] == {"matched": 45, "missing_in_source": 0, "missing_in_target": 0, "value_mismatch": 0}
    assert out["pair_key"] == {"date": "20261130"} and out["pairs_total"] == 1
    assert out["source_rows"] == out["target_rows"] == 45
    assert out["source_columns"][:3] == ["Book", "Commodity", "Product Description"]
    assert out["profile"]["info_differences"]["total"] == 45
    assert out["profile"]["applied"]["PV01"] == "equals"


def test_dry_run_without_a_profile_shows_why_the_file_cannot_be_read(client, tmp_path):
    resp = client.post("/api/jobs/preview-comparison", json={"file_mapping": _mapping(tmp_path), "key_columns": KEYS})
    assert resp.status_code == 422
    assert "key_columns" in resp.json()["detail"]


def test_dry_run_samples_are_capped_and_typed(client, tmp_path):
    profile = {**PROFILE, "info_columns": []}      # Trade Id now counts as a difference
    resp = client.post("/api/jobs/preview-comparison", json={
        "file_mapping": _mapping(tmp_path), "key_columns": KEYS, "comparison_profile": profile, "max_samples": 5,
    })
    out = resp.json()
    assert out["status"] == "FAILED" and out["counts"]["value_mismatch"] > 0
    assert len(out["samples"]) == 5
    assert {"type", "key", "column", "source", "target"} <= set(out["samples"][0])


def test_dry_run_pair_index_out_of_range(client, tmp_path):
    resp = client.post("/api/jobs/preview-comparison", json={
        "file_mapping": _mapping(tmp_path), "key_columns": KEYS, "comparison_profile": PROFILE, "pair_index": 3,
    })
    assert resp.status_code == 422 and "pair" in resp.json()["detail"]


def test_dry_run_rejects_the_automated_strategy_and_bad_profiles(client, tmp_path):
    automated = _mapping(tmp_path, strategy="automated", automated_mapping={"similarity_threshold": 0.5})
    automated.pop("match_on")
    resp = client.post("/api/jobs/preview-comparison", json={"file_mapping": automated, "key_columns": KEYS})
    assert resp.status_code == 400 and "explicit" in resp.json()["detail"]
    resp = client.post("/api/jobs/preview-comparison", json={
        "file_mapping": _mapping(tmp_path), "key_columns": KEYS, "comparison_profile": {"matchers": {"A": {"type": "regex"}}},
    })
    assert resp.status_code == 400 and "matcher type" in resp.json()["detail"]


def test_dry_run_with_no_matching_files(client, tmp_path):
    mapping = _mapping(tmp_path, filters={"date": "20990101"})
    resp = client.post("/api/jobs/preview-comparison", json={"file_mapping": mapping, "key_columns": KEYS})
    assert resp.status_code == 422 and "no file pairs" in resp.json()["detail"]


def test_dry_run_requires_key_columns(client, tmp_path):
    resp = client.post("/api/jobs/preview-comparison", json={
        "file_mapping": _mapping(tmp_path), "key_columns": [], "comparison_profile": PROFILE,
    })
    assert resp.status_code == 422 and "key columns" in resp.json()["detail"]
