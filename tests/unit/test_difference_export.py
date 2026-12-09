"""Tests for the DifferenceWriter json (NDJSON) export format and related helpers."""
from __future__ import annotations

import json
import types
import uuid
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


def _fake_run(run_id="run-1", config_name=None):
    return types.SimpleNamespace(
        run_id=run_id,
        started_at=datetime(2026, 8, 28, 14, 30, 5, tzinfo=timezone.utc),
        source_env="dev",
        target_env="prod",
        config_snapshot={"config_name": config_name} if config_name else None,
    )


def test_writer_json_format_writes_one_object_per_line(tmp_path):
    from api.services.difference_export import DifferenceWriter, DIFFERENCE_FIELDS

    path = tmp_path / "diffs.jsonl"
    with DifferenceWriter(path, "json") as writer:
        writer.write({
            "test_name": "orders", "key_values": {"id": 1}, "column_name": "amount",
            "source_value": "10", "target_value": "12", "mismatch_type": "value_diff",
            "delta": 2.0, "relative_delta": 0.2,
        })
        writer.write({
            "test_name": "orders", "key_values": {"id": 2}, "column_name": "amount",
            "source_value": "20", "target_value": "21", "mismatch_type": "value_diff",
            "delta": 1.0, "relative_delta": 0.05,
        })

    assert writer.row_count == 2
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    for line in lines:
        row = json.loads(line)
        assert set(row.keys()) == set(DIFFERENCE_FIELDS)
    first = json.loads(lines[0])
    assert first["test_name"] == "orders"
    assert first["key_values"] == '{"id": 1}'
    assert first["source_value"] == "10"


def test_validate_difference_format_accepts_json():
    from api.services.difference_export import validate_difference_format

    assert validate_difference_format("json") == "json"
    assert validate_difference_format("JSON") == "json"


def test_validate_difference_format_still_rejects_unknown():
    import pytest
    from fastapi import HTTPException
    from api.services.difference_export import validate_difference_format

    with pytest.raises(HTTPException):
        validate_difference_format("xlsx")


def test_media_type_for_json():
    from api.services.difference_export import media_type_for

    assert media_type_for("json") == "application/x-ndjson"


def test_export_filename_json_uses_jsonl_suffix():
    from api.services.difference_export import export_filename

    name = export_filename(_fake_run(), "json", "exp-1")
    assert name.endswith(".jsonl")
    assert "dev_to_prod_2026-08-28_14-30-05" in name and "run-1" in name and "exp-1" in name


def test_export_filename_csv_and_parquet_unaffected():
    from api.services.difference_export import export_filename

    assert export_filename(_fake_run(), "csv").endswith(".csv")
    assert export_filename(_fake_run(), "parquet").endswith(".parquet")


def test_create_export_job_accepts_json_format(monkeypatch):
    from fastapi.testclient import TestClient

    from api.main import app
    from etl_framework.repository.database import Base, get_db
    from etl_framework.repository import database as _db_module
    import etl_framework.repository.models  # noqa: F401
    from etl_framework.repository.repository import RunRepository, TokenRepository

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr("api.routes.runs.run_difference_export_job", lambda export_id: None)

    def override_get_db():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    try:
        with Session(engine) as db:
            raw, _ = TokenRepository(db).create("test-runner")
            run_id = str(uuid.uuid4())
            RunRepository(db).create_run(run_id, "dev", "qa", {})

        client = TestClient(app, headers={"Authorization": f"Bearer {raw}"})
        resp = client.post(f"/api/runs/{run_id}/exports", json={"format": "json"})
        assert resp.status_code == 202
        data = resp.json()
        assert data["format"] == "json"
        assert data["status"] in ("PENDING", "RUNNING", "COMPLETED", "FAILED")
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_write_reconciliation_run_skips_bo_live_job_instead_of_self_comparing(tmp_path, monkeypatch):
    """A bo_live reconciliation job has no source file -- only a live BO pull and a
    target file. _write_reconciliation_run (used by both the differences export
    and the full HTML report) must exclude it entirely, mirroring the existing
    skip for non-reconciliation job types, rather than falling through to
    _build_engines -- which would self-compare the target file against a copy of
    itself and silently produce a spurious zero-mismatch entry, even for a run
    whose real (live) execution found genuine mismatches."""
    from datetime import datetime, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from api.services import difference_export as de
    from api.services import file_source
    from api.services.run_executor import RunExecutor
    from etl_framework.reconciliation.models import ReconciliationResult
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    from etl_framework.repository.models import TestRun
    from etl_framework.repository.repository import JobRepository, RunRepository
    from etl_framework.runner.state import TestStatus

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    # A real file pair for a normal file-backed reconciliation job, to prove
    # that job is still recomputed and included while the bo_live job is not.
    src = tmp_path / "src.csv"
    tgt = tmp_path / "tgt.csv"
    src.write_text("id,value\n1,alpha\n", encoding="utf-8")
    tgt.write_text("id,value\n1,beta\n", encoding="utf-8")
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))

    calls: list[str] = []
    original_build_engines = RunExecutor._build_engines

    def _spy_build_engines(self, job):
        calls.append(job.name)
        return original_build_engines(self, job)

    monkeypatch.setattr(RunExecutor, "_build_engines", _spy_build_engines)

    with _db_module.SessionLocal() as db:
        JobRepository(db).create({
            "name": "bo_live_job",
            "description": "",
            "tags": [],
            "job_type": "reconciliation",
            "query": "",
            "key_columns": ["id"],
            "exclude_columns": [],
            "source_env": None, "target_env": None,
            "params": {
                "source_mode": "bo_live",
                "report_id": "101",
                "bo_report_id": "1",
                "format": "csv",
                "target_file_path": str(tgt),
            },
            "enabled": True,
        })
        JobRepository(db).create({
            "name": "normal_job",
            "description": "",
            "tags": [],
            "job_type": "reconciliation",
            "query": "",
            "key_columns": ["id"],
            "exclude_columns": [],
            "source_env": None, "target_env": None,
            "params": {
                "source_file_path": str(src),
                "target_file_path": str(tgt),
            },
            "enabled": True,
        })

        repo = RunRepository(db)
        run = repo.create_run(
            run_id="run-bo-live-export",
            source_env="qa",
            target_env="prod",
            config_snapshot={
                "compare_request_type": "unknown",
                "request": {},
                "job_sequence": ["bo_live_job", "normal_job"],
            },
        )
        # The run's own real (live) execution found a genuine mismatch for the
        # bo_live job -- re-exporting must not contradict that with a bogus 0.
        repo.add_test_result(run.run_id, ReconciliationResult(
            query_name="bo_live_job",
            source_env="qa",
            target_env="prod",
            source_row_count=1,
            target_row_count=1,
            matched_count=0,
            missing_in_target_count=0,
            missing_in_source_count=0,
            value_mismatch_count=1,
            mismatches=[],
            status=TestStatus.FAILED,
            executed_at=datetime.now(timezone.utc),
            duration_seconds=0.1,
        ))
        run_id = run.run_id

    out_path = tmp_path / "diffs.jsonl"
    with _db_module.SessionLocal() as db:
        run = db.query(TestRun).filter(TestRun.run_id == run_id).first()
        row_count = de.write_recomputed_differences(db, run, "json", out_path)

    # The bo_live job must never reach _build_engines (which would self-compare
    # the target file against a copy of itself), while the normal job still does.
    assert "bo_live_job" not in calls
    assert "normal_job" in calls

    # Its stored rows are all it can show, and the file says that some are absent.
    lines = out_path.read_text(encoding="utf-8").strip().splitlines()
    assert row_count == len(lines) == 2
    rows = {json.loads(line)["test_name"]: json.loads(line) for line in lines}
    assert rows["normal_job"]["mismatch_type"] == "value_diff"
    assert rows["bo_live_job"]["mismatch_type"] == de.EXPORT_INCOMPLETE_TYPE


def test_write_reconciliation_run_recomputes_a_compare_job_instead_of_skipping_it(tmp_path, monkeypatch):
    """A job saved via the Compare tab's "Save as Job" button has job_type
    'compare', not 'reconciliation' -- _write_reconciliation_run's per-job loop
    used to require job_type == 'reconciliation' and silently `continue` past
    anything else (mirroring the bo_live skip above), which meant Full HTML
    Report / differences export produced zero rows for every job-executed
    'compare' run, even though the run itself found real mismatches."""
    from datetime import datetime, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from api.services import difference_export as de
    from api.services import file_source
    from etl_framework.reconciliation.models import ReconciliationResult
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    from etl_framework.repository.models import TestRun
    from etl_framework.repository.repository import JobRepository, RunRepository
    from etl_framework.runner.state import TestStatus

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    src = tmp_path / "src.csv"
    tgt = tmp_path / "tgt.csv"
    src.write_text("id,amount\n1,10\n2,20\n", encoding="utf-8")
    tgt.write_text("id,amount\n1,10\n2,99\n", encoding="utf-8")
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))

    with _db_module.SessionLocal() as db:
        JobRepository(db).create({
            "name": "compare_job",
            "description": "",
            "tags": [],
            "job_type": "compare",
            "query": "",
            "key_columns": ["id"],
            "exclude_columns": [],
            "source_env": None, "target_env": None,
            "params": {
                "compare_type": "recon_file",
                "request": {
                    "file_a_path": str(src),
                    "file_b_path": str(tgt),
                    "label_a": "Source A",
                    "label_b": "Source B",
                    "key_columns": ["id"],
                    "exclude_columns": [],
                },
            },
            "enabled": True,
        })

        repo = RunRepository(db)
        run = repo.create_run(
            run_id="run-compare-job-export",
            source_env="qa",
            target_env="prod",
            config_snapshot={
                "compare_request_type": "unknown",
                "request": {},
                "job_sequence": ["compare_job"],
            },
        )
        # The run's own real execution found a genuine mismatch -- re-exporting
        # must not silently contradict that with zero rows.
        repo.add_test_result(run.run_id, ReconciliationResult(
            query_name="compare_job",
            source_env="qa",
            target_env="prod",
            source_row_count=2,
            target_row_count=2,
            matched_count=1,
            missing_in_target_count=0,
            missing_in_source_count=0,
            value_mismatch_count=1,
            mismatches=[],
            status=TestStatus.FAILED,
            executed_at=datetime.now(timezone.utc),
            duration_seconds=0.1,
        ))
        run_id = run.run_id

    out_path = tmp_path / "diffs.jsonl"
    with _db_module.SessionLocal() as db:
        run = db.query(TestRun).filter(TestRun.run_id == run_id).first()
        row_count = de.write_recomputed_differences(db, run, "json", out_path)

    lines = out_path.read_text(encoding="utf-8").strip().splitlines()
    assert row_count == len(lines) == 1
    row = json.loads(lines[0])
    assert row["test_name"] == "compare_job"
    assert row["column_name"] == "amount"


def test_media_type_for_html():
    from api.services.difference_export import media_type_for

    assert media_type_for("html") == "text/html"


def test_export_filename_html_uses_html_suffix():
    from api.services.difference_export import export_filename

    name = export_filename(_fake_run(), "html", "exp-1")
    assert name.endswith(".html")
    assert "run-1" in name and "exp-1" in name


def test_export_filename_uses_config_name_when_present():
    from api.services.difference_export import export_filename

    name = export_filename(_fake_run(config_name="Nightly Recon"), "csv")
    assert name.startswith("nightly_recon_2026-08-28_14-30-05_run-1")


def test_create_export_job_accepts_html_format(monkeypatch):
    from fastapi.testclient import TestClient

    from api.main import app
    from etl_framework.repository.database import Base, get_db
    from etl_framework.repository import database as _db_module
    import etl_framework.repository.models  # noqa: F401
    from etl_framework.repository.repository import RunRepository, TokenRepository

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr("api.routes.runs.run_difference_export_job", lambda export_id: None)

    def override_get_db():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    try:
        with Session(engine) as db:
            raw, _ = TokenRepository(db).create("test-runner")
            run_id = str(uuid.uuid4())
            RunRepository(db).create_run(run_id, "dev", "qa", {})

        client = TestClient(app, headers={"Authorization": f"Bearer {raw}"})
        resp = client.post(f"/api/runs/{run_id}/exports", json={"format": "html"})
        assert resp.status_code == 202
        data = resp.json()
        assert data["format"] == "html"
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_recomputed_difference_export_handles_multi_file_jobs(tmp_path, monkeypatch):
    from api.services import difference_export as de
    from api.services import file_source
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    from etl_framework.repository.models import TestRun
    from etl_framework.repository.repository import JobRepository, RunRepository

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())

    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    (source_dir / "sales_east.csv").write_text("id,amount,note\n1,10,draft\n", encoding="utf-8")
    (target_dir / "financials_east.csv").write_text("id,amount,note\n1,11,final\n", encoding="utf-8")
    (source_dir / "sales_west.csv").write_text("id,amount,note\n2,20,draft\n", encoding="utf-8")
    (target_dir / "financials_west.csv").write_text("id,amount,note\n2,22,final\n", encoding="utf-8")

    with _db_module.SessionLocal() as db:
        JobRepository(db).create({
            "name": "regional_sales_recon",
            "description": "",
            "tags": [],
            "job_type": "reconciliation",
            "query": "",
            "key_columns": ["id"],
            "exclude_columns": [],
            "source_env": None,
            "target_env": None,
            "params": {
                "source_mode": "multi_file",
                "file_mapping": {
                    "strategy": "explicit",
                    "match_on": ["region"],
                    "source": {"kind": "local", "root": str(source_dir), "pattern": "sales_{region}.csv"},
                    "target": {"kind": "local", "root": str(target_dir), "pattern": "financials_{region}.csv"},
                },
            },
            "enabled": True,
        })
        run = RunRepository(db).create_run(
            run_id="run-multi-file-export",
            source_env="qa",
            target_env="prod",
            config_snapshot={
                "compare_request_type": "unknown",
                "request": {},
                "job_sequence": ["regional_sales_recon"],
                "run_settings": {"exclude_columns": ["note"]},
            },
        )
        run_id = run.run_id

    out_path = tmp_path / "diffs.jsonl"
    with _db_module.SessionLocal() as db:
        run = db.query(TestRun).filter(TestRun.run_id == run_id).first()
        row_count = de.write_recomputed_differences(db, run, "json", out_path)

    lines = out_path.read_text(encoding="utf-8").strip().splitlines()
    assert row_count == len(lines) == 2
    rows = [json.loads(line) for line in lines]
    pairs = {json.loads(row["key_values"])["__pair__"]["region"] for row in rows}
    assert pairs == {"east", "west"}
    assert {row["test_name"] for row in rows} == {"regional_sales_recon"}
    assert {row["column_name"] for row in rows} == {"amount"}


def test_recomputed_multi_file_export_applies_filters_and_comparison_profile(tmp_path, monkeypatch):
    """The export must compare what the run compared: only files the filters
    keep, read and matched through the job's comparison profile."""
    from api.services import difference_export as de
    from api.services import file_source
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    from etl_framework.repository.models import TestRun
    from etl_framework.repository.repository import JobRepository, RunRepository

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())

    source_dir, target_dir = tmp_path / "source", tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    (source_dir / "sales_east.csv").write_text("id;amount;qty\n1;10.2;1\n", encoding="utf-8")
    (target_dir / "financials_east.csv").write_text("id;amount;qty\n1;10.4;2\n", encoding="utf-8")
    (source_dir / "sales_west.csv").write_text("id;amount;qty\n2;20;5\n", encoding="utf-8")
    (target_dir / "financials_west.csv").write_text("id;amount;qty\n2;99;9\n", encoding="utf-8")

    with _db_module.SessionLocal() as db:
        JobRepository(db).create({
            "name": "profiled_recon", "description": "", "tags": [], "job_type": "reconciliation",
            "query": "", "key_columns": ["id"], "exclude_columns": [], "source_env": None,
            "target_env": None, "enabled": True,
            "params": {
                "source_mode": "multi_file",
                "file_mapping": {
                    "strategy": "explicit", "match_on": ["region"], "filters": {"region": "east"},
                    "source": {"kind": "local", "root": str(source_dir), "pattern": "sales_{region}.csv"},
                    "target": {"kind": "local", "root": str(target_dir), "pattern": "financials_{region}.csv"},
                },
                "comparison_profile": {"matchers": {"amount": {"type": "same", "digits": 0}}},
            },
        })
        run = RunRepository(db).create_run(
            run_id="run-profiled-export", source_env="qa", target_env="prod",
            config_snapshot={"compare_request_type": "unknown", "request": {},
                             "job_sequence": ["profiled_recon"], "run_settings": {}},
        )
        run_id = run.run_id

    out_path = tmp_path / "diffs.jsonl"
    with _db_module.SessionLocal() as db:
        run = db.query(TestRun).filter(TestRun.run_id == run_id).first()
        de.write_recomputed_differences(db, run, "json", out_path)

    rows = [json.loads(line) for line in out_path.read_text(encoding="utf-8").strip().splitlines()]
    assert {json.loads(r["key_values"])["__pair__"]["region"] for r in rows} == {"east"}
    # amount 10.2 vs 10.4 is equal under same(0); qty still differs
    assert {r["column_name"] for r in rows} == {"qty"}


def test_recomputed_difference_export_handles_s3_multi_file_jobs(tmp_path, monkeypatch):
    from api.services import difference_export as de
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    from etl_framework.repository.models import TestRun
    from etl_framework.repository.repository import JobRepository, RunRepository

    class FakeBody:
        def __init__(self, raw: bytes) -> None:
            self._raw = raw

        def read(self) -> bytes:
            return self._raw

    class FakeS3Client:
        objects = {
            "source/sales_east.csv": b"id,amount\n1,10\n",
            "target/financials_east.csv": b"id,amount\n1,11\n",
        }

        def get_paginator(self, name):
            assert name == "list_objects_v2"
            return self

        def paginate(self, **kwargs):
            prefix = kwargs["Prefix"]
            return [{"Contents": [{"Key": key} for key in self.objects if key.startswith(prefix)]}]

        def get_object(self, **kwargs):
            return {"Body": FakeBody(self.objects[kwargs["Key"]])}

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr("api.services.multi_file_remote.build_s3_client", lambda _snapshot, _spec: FakeS3Client())

    with _db_module.SessionLocal() as db:
        JobRepository(db).create({
            "name": "regional_sales_recon",
            "description": "",
            "tags": [],
            "job_type": "reconciliation",
            "query": "",
            "key_columns": ["id"],
            "exclude_columns": [],
            "source_env": None,
            "target_env": None,
            "params": {
                "source_mode": "multi_file",
                "file_mapping": {
                    "strategy": "explicit",
                    "match_on": ["region"],
                    "source": {"kind": "s3", "root": "s3://finance/source", "pattern": "sales_{region}.csv"},
                    "target": {"kind": "s3", "root": "s3://finance/target", "pattern": "financials_{region}.csv"},
                },
            },
            "enabled": True,
        })
        run = RunRepository(db).create_run(
            run_id="run-s3-multi-file-export",
            source_env="qa",
            target_env="prod",
            config_snapshot={"compare_request_type": "unknown", "request": {}, "job_sequence": ["regional_sales_recon"]},
        )
        run_id = run.run_id

    out_path = tmp_path / "diffs.jsonl"
    with _db_module.SessionLocal() as db:
        run = db.query(TestRun).filter(TestRun.run_id == run_id).first()
        row_count = de.write_recomputed_differences(db, run, "json", out_path)

    rows = [json.loads(line) for line in out_path.read_text(encoding="utf-8").strip().splitlines()]
    assert row_count == 1
    assert json.loads(rows[0]["key_values"])["__pair__"] == {"region": "east"}
    assert rows[0]["column_name"] == "amount"


def test_recomputed_difference_export_handles_sftp_multi_file_jobs(tmp_path, monkeypatch):
    """Mirrors test_recomputed_difference_export_handles_s3_multi_file_jobs above --
    the sftp kind had no coverage of _write_multi_file_reconciliation_job's own
    _build_sftp_client/_read_file dispatch before this test was added."""
    from api.services import difference_export as de
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    from etl_framework.repository.models import TestRun
    from etl_framework.repository.repository import JobRepository, RunRepository

    class FakeSFTPFile:
        def __init__(self, raw: bytes) -> None:
            self._raw = raw

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def read(self) -> bytes:
            return self._raw

    class FakeSFTPClient:
        objects = {
            "/source/sales_east.csv": b"id,amount\n1,10\n",
            "/target/financials_east.csv": b"id,amount\n1,11\n",
        }

        def listdir_attr(self, path):
            prefix = path.rstrip("/") + "/"
            names = sorted(
                key[len(prefix):] for key in self.objects
                if key.startswith(prefix) and "/" not in key[len(prefix):]
            )
            return [type("Attr", (), {"filename": name, "st_mode": 0o100644})() for name in names]

        def open(self, path, mode):
            return FakeSFTPFile(self.objects[path])

        def close(self):
            pass

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr("api.services.multi_file_remote.build_sftp_client", lambda _snapshot, _spec: FakeSFTPClient())

    with _db_module.SessionLocal() as db:
        JobRepository(db).create({
            "name": "regional_sales_recon_sftp",
            "description": "",
            "tags": [],
            "job_type": "reconciliation",
            "query": "",
            "key_columns": ["id"],
            "exclude_columns": [],
            "source_env": None,
            "target_env": None,
            "params": {
                "source_mode": "multi_file",
                "file_mapping": {
                    "strategy": "explicit",
                    "match_on": ["region"],
                    "source": {"kind": "sftp", "root": "/source", "pattern": "sales_{region}.csv"},
                    "target": {"kind": "sftp", "root": "/target", "pattern": "financials_{region}.csv"},
                },
            },
            "enabled": True,
        })
        run = RunRepository(db).create_run(
            run_id="run-sftp-multi-file-export",
            source_env="qa",
            target_env="prod",
            config_snapshot={"compare_request_type": "unknown", "request": {}, "job_sequence": ["regional_sales_recon_sftp"]},
        )
        run_id = run.run_id

    out_path = tmp_path / "diffs.jsonl"
    with _db_module.SessionLocal() as db:
        run = db.query(TestRun).filter(TestRun.run_id == run_id).first()
        row_count = de.write_recomputed_differences(db, run, "json", out_path)

    rows = [json.loads(line) for line in out_path.read_text(encoding="utf-8").strip().splitlines()]
    assert row_count == 1
    assert json.loads(rows[0]["key_values"])["__pair__"] == {"region": "east"}
    assert rows[0]["column_name"] == "amount"


def test_list_runs_includes_report_name(monkeypatch):
    from fastapi.testclient import TestClient

    from api.main import app
    from etl_framework.repository.database import Base, get_db
    from etl_framework.repository import database as _db_module
    import etl_framework.repository.models  # noqa: F401
    from etl_framework.repository.repository import RunRepository, TokenRepository

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    def override_get_db():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    try:
        with Session(engine) as db:
            raw, _ = TokenRepository(db).create("test-runner")
            run_id = str(uuid.uuid4())
            RunRepository(db).create_run(run_id, "dev", "prod", {"config_name": "Nightly Recon"})

        client = TestClient(app, headers={"Authorization": f"Bearer {raw}"})
        resp = client.get("/api/runs")
        assert resp.status_code == 200
        rows = [r for r in resp.json() if r["run_id"] == run_id]
        assert len(rows) == 1
        assert rows[0]["report_name"].startswith("nightly_recon_")

        detail_resp = client.get(f"/api/runs/{run_id}")
        assert detail_resp.status_code == 200
        assert detail_resp.json()["report_name"].startswith("nightly_recon_")
    finally:
        app.dependency_overrides.pop(get_db, None)


def _seed_completed_run(engine, config_name="Nightly Recon"):
    from etl_framework.repository.repository import RunRepository, TokenRepository

    with Session(engine) as db:
        raw, _ = TokenRepository(db).create("test-runner")
        run_id = str(uuid.uuid4())
        run = RunRepository(db).create_run(run_id, "dev", "prod", {"config_name": config_name})
        run.status = "PASSED"
        run.started_at = datetime(2026, 8, 28, 14, 30, 5, tzinfo=timezone.utc)
        db.commit()
    return raw, run_id


def test_report_route_uses_report_name_convention(monkeypatch):
    from fastapi.testclient import TestClient

    from api.main import app
    from etl_framework.repository.database import Base, get_db
    from etl_framework.repository import database as _db_module
    import etl_framework.repository.models  # noqa: F401
    from etl_framework.repository.repository import RunRepository, TokenRepository

    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    def override_get_db():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    try:
        raw, run_id = _seed_completed_run(engine)
        client = TestClient(app, headers={"Authorization": f"Bearer {raw}"})

        resp = client.get(f"/api/runs/{run_id}/report")
        assert resp.status_code == 200
        disposition = resp.headers["content-disposition"]
        assert "nightly_recon_2026-08-28_14-30-05" in disposition
        assert disposition.endswith('.html"')

        resp2 = client.get(f"/api/runs/{run_id}/mismatches/download", params={"format": "html"})
        assert resp2.status_code == 200
        assert "nightly_recon_2026-08-28_14-30-05" in resp2.headers["content-disposition"]
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_exports_download_route_uses_report_name_convention(monkeypatch):
    from fastapi.testclient import TestClient

    from api.main import app
    from etl_framework.repository.database import Base, get_db
    from etl_framework.repository import database as _db_module
    import etl_framework.repository.models  # noqa: F401
    from etl_framework.repository.repository import RunRepository, TokenRepository
    from api.services import difference_export as de

    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))
    # run_difference_export_job() opens its own session via a module-level
    # `SessionLocal` name bound at import time (not routed through the
    # FastAPI get_db dependency override), so it must be patched separately
    # or the background export job hits the real on-disk database.
    monkeypatch.setattr(de, "SessionLocal", sessionmaker(bind=engine))

    def override_get_db():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    try:
        raw, run_id = _seed_completed_run(engine)
        client = TestClient(app, headers={"Authorization": f"Bearer {raw}"})

        create_resp = client.post(f"/api/runs/{run_id}/exports", json={"format": "csv"})
        assert create_resp.status_code == 202
        export_id = create_resp.json()["export_id"]

        status_resp = client.get(f"/api/runs/{run_id}/exports/{export_id}")
        assert status_resp.json()["status"] == "COMPLETED"

        download_resp = client.get(f"/api/runs/{run_id}/exports/{export_id}/download")
        assert download_resp.status_code == 200
        assert "nightly_recon_2026-08-28_14-30-05" in download_resp.headers["content-disposition"]
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_write_reconciliation_run_recomputes_a_matrix_compare_job_instead_of_skipping_it(tmp_path, monkeypatch):
    """Same regression class as the recon_file case above, for compare_type
    'matrix': without a matrix branch in _write_compare_job, a matrix job's
    Full HTML Report / differences export produces zero rows even when the
    run itself found real mismatches."""
    from datetime import datetime, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from api.services import difference_export as de
    from api.services import file_source
    from etl_framework.reconciliation.models import ReconciliationResult
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    from etl_framework.repository.models import TestRun
    from etl_framework.repository.repository import JobRepository, RunRepository
    from etl_framework.runner.state import TestStatus

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    src = tmp_path / "src.csv"
    tgt = tmp_path / "tgt.csv"
    src.write_text("id,amount\n1,10\n2,20\n", encoding="utf-8")
    tgt.write_text("id,amount\n1,10\n2,99\n", encoding="utf-8")
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))

    with _db_module.SessionLocal() as db:
        JobRepository(db).create({
            "name": "matrix_compare_job",
            "description": "",
            "tags": [],
            "job_type": "compare",
            "query": "",
            "key_columns": ["id"],
            "exclude_columns": [],
            "source_env": None, "target_env": None,
            "params": {
                "compare_type": "matrix",
                "request": {
                    "source_a": {"source_type": "file", "file_path": str(src)},
                    "source_b": {"source_type": "file", "file_path": str(tgt)},
                    "label_a": "Source A",
                    "label_b": "Source B",
                    "key_columns": ["id"],
                    "exclude_columns": [],
                },
            },
            "enabled": True,
        })

        repo = RunRepository(db)
        run = repo.create_run(
            run_id="run-matrix-compare-job-export",
            source_env="qa",
            target_env="prod",
            config_snapshot={
                "compare_request_type": "unknown",
                "request": {},
                "job_sequence": ["matrix_compare_job"],
            },
        )
        repo.add_test_result(run.run_id, ReconciliationResult(
            query_name="matrix_compare_job",
            source_env="qa",
            target_env="prod",
            source_row_count=2,
            target_row_count=2,
            matched_count=1,
            missing_in_target_count=0,
            missing_in_source_count=0,
            value_mismatch_count=1,
            mismatches=[],
            status=TestStatus.FAILED,
            executed_at=datetime.now(timezone.utc),
            duration_seconds=0.1,
        ))
        run_id = run.run_id

    out_path = tmp_path / "matrix_diffs.jsonl"
    with _db_module.SessionLocal() as db:
        run = db.query(TestRun).filter(TestRun.run_id == run_id).first()
        row_count = de.write_recomputed_differences(db, run, "json", out_path)

    lines = out_path.read_text(encoding="utf-8").strip().splitlines()
    assert row_count == len(lines) == 1
    row = json.loads(lines[0])
    assert row["test_name"] == "matrix_compare_job"
    assert row["column_name"] == "amount"


def test_write_recomputed_differences_handles_adhoc_matrix_compare_run(tmp_path, monkeypatch):
    """Ad-hoc (never-saved) Matrix runs must recompute differences instead of
    falling through to _write_reconciliation_run and producing empty output."""
    from datetime import datetime, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from api.services import difference_export as de
    from api.services import file_source
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    from etl_framework.repository.models import TestRun
    from etl_framework.repository.repository import RunRepository

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    src = tmp_path / "adhoc_src.csv"
    tgt = tmp_path / "adhoc_tgt.csv"
    src.write_text("id,val\n1,alpha\n2,beta\n", encoding="utf-8")
    tgt.write_text("id,val\n1,alpha\n2,gamma\n", encoding="utf-8")
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))

    with _db_module.SessionLocal() as db:
        repo = RunRepository(db)
        run = repo.create_run(
            run_id="run-adhoc-matrix-diffs",
            source_env="Source A",
            target_env="Source B",
            config_snapshot={
                "compare_request_type": "matrix",
                "request": {
                    "source_a": {"source_type": "file", "file_path": str(src)},
                    "source_b": {"source_type": "file", "file_path": str(tgt)},
                    "label_a": "Adhoc Matrix Test",
                    "label_b": "Source B",
                    "key_columns": ["id"],
                    "exclude_columns": [],
                },
            },
        )
        run_id = run.run_id

    out_path = tmp_path / "adhoc_matrix_diffs.jsonl"
    with _db_module.SessionLocal() as db:
        run = db.query(TestRun).filter(TestRun.run_id == run_id).first()
        row_count = de.write_recomputed_differences(db, run, "json", out_path)

    lines = out_path.read_text(encoding="utf-8").strip().splitlines()
    assert row_count == len(lines) == 1
    row = json.loads(lines[0])
    assert row["test_name"] == "Adhoc Matrix Test"
    assert row["column_name"] == "val"
    assert row["source_value"] == "beta"
    assert row["target_value"] == "gamma"


def test_write_reconciliation_run_saved_matrix_job_respects_use_live_connections_gate(tmp_path, monkeypatch):
    """When a saved Matrix compare job uses non-file sources and use_live_connections is False,
    recompute must fail-fast with ValueError rather than hitting external connections."""
    import pytest
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from api.services import difference_export as de
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    from etl_framework.repository.models import TestRun
    from etl_framework.repository.repository import JobRepository, RunRepository

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    with _db_module.SessionLocal() as db:
        JobRepository(db).create({
            "name": "matrix_sql_job",
            "description": "",
            "tags": [],
            "job_type": "compare",
            "query": "",
            "key_columns": ["id"],
            "exclude_columns": [],
            "source_env": None, "target_env": None,
            "params": {
                "compare_type": "matrix",
                "request": {
                    "source_a": {"source_type": "sql", "query_or_table": "SELECT 1"},
                    "source_b": {"source_type": "sql", "query_or_table": "SELECT 2"},
                    "label_a": "Source A",
                    "label_b": "Source B",
                    "key_columns": ["id"],
                    "exclude_columns": [],
                },
            },
            "enabled": True,
        })

        repo = RunRepository(db)
        run = repo.create_run(
            run_id="run-matrix-gated-recompute",
            source_env="qa",
            target_env="prod",
            config_snapshot={
                "job_sequence": ["matrix_sql_job"],
                "run_settings": {"use_live_connections": False},
            },
        )
        run_id = run.run_id

    out_path = tmp_path / "matrix_gated_diffs.jsonl"
    with _db_module.SessionLocal() as db:
        run = db.query(TestRun).filter(TestRun.run_id == run_id).first()
        de.write_recomputed_differences(db, run, "json", out_path)
    row = json.loads(out_path.read_text(encoding="utf-8").strip())
    assert row["mismatch_type"] == de.EXPORT_INCOMPLETE_TYPE
    assert "require live connections" in row["source_value"]


def test_write_reconciliation_run_saved_bo_job_respects_use_live_connections_gate(tmp_path, monkeypatch):
    """When a saved BO compare job uses live/api sources and use_live_connections is False,
    recompute must fail-fast with ValueError rather than making live API calls."""
    import pytest
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from api.services import difference_export as de
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    from etl_framework.repository.models import TestRun
    from etl_framework.repository.repository import JobRepository, RunRepository

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))

    with _db_module.SessionLocal() as db:
        JobRepository(db).create({
            "name": "bo_live_job",
            "description": "",
            "tags": [],
            "job_type": "compare",
            "query": "",
            "key_columns": ["id"],
            "exclude_columns": [],
            "source_env": None, "target_env": None,
            "params": {
                "compare_type": "bo",
                "request": {
                    "source_a": {"source_type": "live", "config_id": 1},
                    "source_b": {"source_type": "live", "config_id": 1},
                    "label_a": "Source A",
                    "label_b": "Source B",
                    "doc_id": "doc123",
                    "report_id": "1",
                    "key_columns": ["id"],
                    "exclude_columns": [],
                },
            },
            "enabled": True,
        })

        repo = RunRepository(db)
        run = repo.create_run(
            run_id="run-bo-gated-recompute",
            source_env="qa",
            target_env="prod",
            config_snapshot={
                "job_sequence": ["bo_live_job"],
                "run_settings": {"use_live_connections": False},
            },
        )
        run_id = run.run_id

    out_path = tmp_path / "bo_gated_diffs.jsonl"
    with _db_module.SessionLocal() as db:
        run = db.query(TestRun).filter(TestRun.run_id == run_id).first()
        de.write_recomputed_differences(db, run, "json", out_path)
    row = json.loads(out_path.read_text(encoding="utf-8").strip())
    assert row["mismatch_type"] == de.EXPORT_INCOMPLETE_TYPE
    assert "require live connections" in row["source_value"]

