from __future__ import annotations

import base64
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
from etl_framework.repository.repository import (
    CustomVariableRepository, JobRepository, JobSelectionRepository, TokenRepository,
)

# Made-up stand-ins with the layout of real legacy results (synthetic_legacy/make_fixtures.py).
FIX = Path(__file__).resolve().parents[1] / "parity" / "fixtures" / "synthetic_legacy"
HTMLS = ("PASSED_HEDGETRADEFUT_E_20261130.html", "FAILED_TRADE_I2_20261130.html", "FAILED_TRADE_IA_20261130.html")
LAYOUT = {  # report -> (sub-folder, expected fixture, candidate fixture)
    "HEDGETRADEFUT_E": ("INTERNAL/EOD", "EXPECTED_HEDGETRADEFUT_E_20261130.csv", "CANDIDATE_HEDGETRADEFUT_E_20261130.csv"),
    "TRADE_I2": ("INTERNAL/INTRATWO", "EXPECTED_TRADE_I2_20261130.csv", "CANDIDATE_TRADE_I2_20261130.csv"),
    "TRADE_IA": ("INTERNAL/ADHOC", "EXPECTED_TRADE_IA_20261130.csv", "CANDIDATE_TRADE_IA_20261130.csv"),
}


@pytest.fixture
def engine(monkeypatch, tmp_path):
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=eng))
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))
    with Session(eng) as db:
        CustomVariableRepository(db).create(
            name="business_date", var_type="date", default_value="2026-11-30", description="")
    return eng


@pytest.fixture
def client(engine):
    with Session(engine) as db:
        raw, _ = TokenRepository(db).create("admin", is_admin=True)
    with TestClient(app, headers={"Authorization": f"Bearer {raw}"}) as c:
        yield c


@pytest.fixture
def folders(tmp_path):
    for report, (sub, expected, candidate) in LAYOUT.items():
        for side, fixture in (("expected", expected), ("candidate", candidate)):
            target = tmp_path / side / sub
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy(FIX / fixture, target / f"{report}_20261130.csv")
    return tmp_path


def _file(name):
    return {"filename": name, "content_b64": base64.b64encode((FIX / name).read_bytes()).decode()}


def _body(tmp_path, **extra):
    body = {
        "files": [_file(n) for n in HTMLS],
        "expected_root": str(tmp_path / "expected"),
        "candidate_root": str(tmp_path / "candidate"),
        "expected_prefix": "/legacy/ReconFiles/EXPECTED_CSV_RECON/REPORTS",
        "candidate_prefix": "/legacy/ReconFiles/CANDIDATE_CSV_RECON/REPORTS",
        "date_variable": "business_date",
    }
    body.update(extra)
    return body


def test_preview_finds_files_and_saves_nothing(client, engine, folders):
    resp = client.post("/api/jobs/legacy-import/preview", json=_body(folders))
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert (out["valid_count"], out["invalid_count"]) == (3, 0)
    assert out["pinned_date"] == "20261130"
    assert all(r["files"]["source"]["pinned"] == 1 for r in out["rows"])
    with Session(engine) as db:
        assert JobRepository(db).get("TRADE_I2") is None


def test_preview_flags_a_folder_outside_the_allowed_area(client, folders, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    resp = client.post("/api/jobs/legacy-import/preview", json=_body(folders, expected_root=str(outside)))
    out = resp.json()
    assert out["invalid_count"] == 3
    assert out["rows"][0]["errors"], "an out-of-area folder must be reported before anything is saved"


def test_preview_rejects_an_unknown_or_non_date_variable(client, folders):
    resp = client.post("/api/jobs/legacy-import/preview", json=_body(folders, date_variable="nope"))
    assert resp.status_code == 422 and "date variable" in resp.json()["detail"]


def test_preview_rejects_bad_base64_and_too_many_files(client, folders):
    bad = _body(folders)
    bad["files"][0]["content_b64"] = "%%%"
    assert client.post("/api/jobs/legacy-import/preview", json=bad).status_code == 422
    many = _body(folders)
    many["files"] = many["files"] * 101
    assert client.post("/api/jobs/legacy-import/preview", json=many).status_code == 422


def test_preview_with_inventory_sheet(client, folders):
    sheet = ("Report Name,Report Type,Primary Keys,Columns ignored,Timestamp ignored\n"
             'XMARGIN,External,"Member ID, Account",,\n')
    body = _body(folders, inventory={"filename": "inv.csv", "content_b64": base64.b64encode(sheet.encode()).decode()})
    out = client.post("/api/jobs/legacy-import/preview", json=body).json()
    assert out["inventory"]["rows"] == 1 and out["inventory"]["uncovered"] == ["XMARGIN (External)"]


def _previewed_jobs(client, folders):
    return [r["job"] for r in client.post("/api/jobs/legacy-import/preview", json=_body(folders)).json()["rows"]]


def test_commit_saves_jobs_and_a_selection(client, engine, folders):
    jobs = _previewed_jobs(client, folders)
    resp = client.post("/api/jobs/legacy-import/commit", json={"jobs": jobs, "selection_name": "legacy_reports"})
    assert resp.status_code == 201, resp.text
    assert resp.json()["selection"]["name"] == "legacy_reports"
    with Session(engine) as db:
        saved = JobRepository(db).get("TRADE_IA")
        assert saved.params["comparison_profile"]["info_columns"]
        selection = JobSelectionRepository(db).get_by_name("legacy_reports")
        version = JobSelectionRepository(db).latest_version(selection.id)
        assert version.job_sequence == ["HEDGETRADEFUT_E", "TRADE_I2", "TRADE_IA"]


def test_commit_requires_confirmation_to_overwrite(client, folders):
    jobs = _previewed_jobs(client, folders)
    assert client.post("/api/jobs/legacy-import/commit", json={"jobs": jobs}).status_code == 201
    again = client.post("/api/jobs/legacy-import/commit", json={"jobs": jobs})
    assert again.status_code == 409 and "already exist" in again.json()["detail"]
    ok = client.post("/api/jobs/legacy-import/commit", json={"jobs": jobs, "confirm_overwrite": True})
    assert ok.status_code == 201


def test_commit_rejects_foreign_jobs(client):
    job = {"name": "x", "job_type": "reconciliation", "query": "select 1", "key_columns": ["id"], "params": {}}
    resp = client.post("/api/jobs/legacy-import/commit", json={"jobs": [job]})
    assert resp.status_code == 422


def test_commit_rejects_an_existing_selection_name_before_saving(client, engine, folders):
    jobs = _previewed_jobs(client, folders)
    client.post("/api/jobs/legacy-import/commit", json={"jobs": jobs, "selection_name": "dup"})
    resp = client.post("/api/jobs/legacy-import/commit",
                       json={"jobs": jobs, "selection_name": "dup", "confirm_overwrite": True})
    assert resp.status_code == 409 and "selection" in resp.json()["detail"]


def test_preview_reads_non_utf8_result_files(client, folders):
    html = (FIX / HTMLS[0]).read_text(encoding="utf-8").replace(
        "<td>INFO</td><td>Trade Id</td>", "<td>INFO</td><td>Libellé</td>")
    body = _body(folders)
    body["files"] = [{"filename": HTMLS[0], "content_b64": base64.b64encode(html.encode("cp1252")).decode()}]
    out = client.post("/api/jobs/legacy-import/preview", json=body).json()
    assert out["rows"][0]["job"]["params"]["comparison_profile"]["info_columns"] == ["Libellé"]
