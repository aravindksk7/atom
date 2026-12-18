"""Grouped (one file, rows grouped by job) and split (zip, one file per job) exports."""
from __future__ import annotations

import csv
import io
import types
import zipfile
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from api.services import difference_export as de
from api.services.difference_export import GroupedDifferenceWriter, JobInfo
from etl_framework.reconciliation.models import MismatchRecord, ReconciliationResult
from etl_framework.repository import database as _db_module
from etl_framework.repository.database import Base
from etl_framework.repository.models import TestResult, TestRun
from etl_framework.repository.repository import RunRepository
from etl_framework.runner.state import TestStatus

GROUPED_HEADER = (
    "job_seq,job_name,job_status,row_type,source_rows,target_rows,difference_count,"
    "value_mismatches,missing_in_target,missing_in_source,key_values,column_name,"
    "source_value,target_value,mismatch_type,delta,relative_delta,"
    "passed_by_rules,rule_violations,pass_rules"
)
SUMMARY_HEADER = (
    "job_seq,job_name,job_status,source_rows,target_rows,difference_count,"
    "value_mismatches,missing_in_target,missing_in_source,file,passed_by_rules,rule_violations,pass_rules"
)

JOBS = [
    JobInfo(name="orders", status="FAILED", source_rows=10, target_rows=9),
    JobInfo(name="customers", status="PASSED", source_rows=5, target_rows=5),
    JobInfo(name="gl", status="ERROR", source_rows=0, target_rows=0),
]


def _diff(test_name, mismatch_type="value_diff", key=1, column="amount"):
    return {
        "test_name": test_name, "key_values": {"id": key}, "column_name": column,
        "source_value": 1, "target_value": 2, "mismatch_type": mismatch_type,
        "delta": 1.0, "relative_delta": 1.0,
    }


def _write(path, layout, jobs, rows):
    with GroupedDifferenceWriter(path, layout, jobs) as writer:
        for row in rows:
            writer.write(row)
    return writer


def _read_csv(text):
    return list(csv.DictReader(io.StringIO(text)))


# ── grouped ────────────────────────────────────────────────────────────────


def test_grouped_csv_groups_rows_by_job_with_a_summary_row_first(tmp_path):
    path = tmp_path / "out.csv"
    writer = _write(path, "grouped", JOBS, [
        _diff("orders", key=1),
        _diff("gl", de.JOB_ERROR_TYPE, column=de.JOB_NOTE_COLUMN),
        _diff("orders", "missing_in_target", key=2),
        _diff("orders", "stat_diff", key=3),
        _diff("orders", "missing_in_source", key=4),
    ])
    text = path.read_text(encoding="utf-8")
    assert text.splitlines()[0] == GROUPED_HEADER
    rows = _read_csv(text)
    assert [(r["job_seq"], r["job_name"], r["row_type"]) for r in rows] == [
        ("1", "orders", "SUMMARY"),
        ("1", "orders", "DIFF"),
        ("1", "orders", "DIFF"),
        ("1", "orders", "DIFF"),
        ("1", "orders", "DIFF"),
        ("2", "customers", "SUMMARY"),
        ("3", "gl", "SUMMARY"),
        ("3", "gl", "NOTE"),
    ]
    orders = rows[0]
    assert orders["job_status"] == "FAILED"
    assert (orders["source_rows"], orders["target_rows"]) == ("10", "9")
    assert orders["difference_count"] == "4"
    assert orders["value_mismatches"] == "2"
    assert orders["missing_in_target"] == "1"
    assert orders["missing_in_source"] == "1"
    assert orders["mismatch_type"] == "" and orders["key_values"] == ""
    diff = rows[1]
    assert diff["job_status"] == "FAILED"
    assert diff["difference_count"] == ""
    assert diff["key_values"] == '{"id": 1}'
    assert diff["mismatch_type"] == "value_diff"
    customers = rows[5]
    assert customers["difference_count"] == "0" and customers["job_status"] == "PASSED"
    gl = rows[6]
    assert gl["difference_count"] == "0"
    assert rows[7]["mismatch_type"] == de.JOB_ERROR_TYPE
    assert writer.row_count == 5


def test_grouped_csv_appends_a_job_no_result_names(tmp_path):
    path = tmp_path / "out.csv"
    _write(path, "grouped", JOBS[:2], [_diff("mystery"), _diff("orders")])
    rows = _read_csv(path.read_text(encoding="utf-8"))
    summaries = [r for r in rows if r["row_type"] == "SUMMARY"]
    assert [(r["job_seq"], r["job_name"], r["job_status"]) for r in summaries] == [
        ("1", "orders", "FAILED"), ("2", "customers", "PASSED"), ("3", "mystery", ""),
    ]
    assert summaries[2]["source_rows"] == "" and summaries[2]["difference_count"] == "1"


def test_single_job_run_takes_every_row_whatever_its_test_name(tmp_path):
    path = tmp_path / "out.csv"
    _write(path, "grouped", [JOBS[0]], [_diff("label_a"), _diff("label_a", key=2)])
    rows = _read_csv(path.read_text(encoding="utf-8"))
    assert {r["job_name"] for r in rows} == {"orders"}
    assert rows[0]["difference_count"] == "2"


def test_grouped_temp_parts_are_removed(tmp_path):
    path = tmp_path / "out.csv"
    _write(path, "grouped", JOBS, [_diff("orders")])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out.csv"]


def test_failed_export_leaves_no_parts_and_no_partial_file(tmp_path):
    path = tmp_path / "out.csv"
    with pytest.raises(RuntimeError):
        with GroupedDifferenceWriter(path, "grouped", JOBS) as writer:
            writer.write(_diff("orders"))
            raise RuntimeError("boom")
    assert list(tmp_path.iterdir()) == []


# ── split ──────────────────────────────────────────────────────────────────


def test_split_zip_holds_a_summary_and_one_file_per_job(tmp_path):
    path = tmp_path / "out.zip"
    _write(path, "split", JOBS, [
        _diff("orders"), _diff("orders", "missing_in_target", key=2),
        _diff("gl", de.JOB_ERROR_TYPE, column=de.JOB_NOTE_COLUMN),
    ])
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        assert names == [
            "00_summary.csv", "01_orders_FAILED.csv", "02_customers_PASSED.csv", "03_gl_ERROR.csv",
        ]
        summary_text = archive.read("00_summary.csv").decode("utf-8")
        orders = archive.read("01_orders_FAILED.csv").decode("utf-8")
        customers = archive.read("02_customers_PASSED.csv").decode("utf-8")
    assert summary_text.splitlines()[0] == SUMMARY_HEADER
    summary = _read_csv(summary_text)
    assert [(r["job_seq"], r["job_name"], r["difference_count"], r["file"]) for r in summary] == [
        ("1", "orders", "2", "01_orders_FAILED.csv"),
        ("2", "customers", "0", "02_customers_PASSED.csv"),
        ("3", "gl", "0", "03_gl_ERROR.csv"),
    ]
    assert summary[0]["missing_in_target"] == "1" and summary[0]["value_mismatches"] == "1"
    assert orders.splitlines()[0] == ",".join(de.DIFFERENCE_FIELDS)
    assert len(_read_csv(orders)) == 2
    assert customers.splitlines() == [",".join(de.DIFFERENCE_FIELDS)]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out.zip"]


def test_split_member_names_are_safe_and_unique(tmp_path):
    path = tmp_path / "out.zip"
    jobs = [
        JobInfo(name="a/b: c", status="FAILED", source_rows=1, target_rows=1),
        JobInfo(name="a\\b: c", status="FAILED", source_rows=1, target_rows=1),
        JobInfo(name="x" * 200, status="", source_rows=None, target_rows=None),
    ]
    _write(path, "split", jobs, [])
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
    assert names[1] == "01_a_b__c_FAILED.csv"
    assert names[2] == "02_a_b__c_FAILED.csv"
    assert names[3] == "03_" + "x" * 80 + ".csv"


def test_split_pads_sequence_to_the_job_count_width(tmp_path):
    path = tmp_path / "out.zip"
    jobs = [JobInfo(name=f"j{i}", status="PASSED", source_rows=0, target_rows=0) for i in range(100)]
    _write(path, "split", jobs, [])
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
    assert names[0] == "00_summary.csv"
    assert names[1] == "001_j0_PASSED.csv"
    assert names[100] == "100_j99_PASSED.csv"


# ── jobs_for_run ───────────────────────────────────────────────────────────


def test_jobs_for_run_uses_result_order_and_effective_status():
    results = [
        types.SimpleNamespace(id=2, query_name="b", effective_status="PASSED",
                              source_row_count=3, target_row_count=4),
        types.SimpleNamespace(id=1, query_name="a", effective_status="FAILED",
                              source_row_count=1, target_row_count=2),
    ]
    jobs = de.jobs_for_run(types.SimpleNamespace(results=results))
    assert jobs == [
        JobInfo(name="a", status="FAILED", source_rows=1, target_rows=2),
        JobInfo(name="b", status="PASSED", source_rows=3, target_rows=4),
    ]


def test_jobs_for_run_merges_results_sharing_a_name_keeping_the_worst_status():
    results = [
        types.SimpleNamespace(id=1, query_name="a", effective_status="PASSED",
                              source_row_count=1, target_row_count=2),
        types.SimpleNamespace(id=2, query_name="b", effective_status="PASSED",
                              source_row_count=0, target_row_count=0),
        types.SimpleNamespace(id=3, query_name="a", effective_status="FAILED",
                              source_row_count=10, target_row_count=20),
    ]
    jobs = de.jobs_for_run(types.SimpleNamespace(results=results))
    assert jobs == [
        JobInfo(name="a", status="FAILED", source_rows=11, target_rows=22),
        JobInfo(name="b", status="PASSED", source_rows=0, target_rows=0),
    ]


# ── format plumbing ────────────────────────────────────────────────────────


def test_new_formats_validate_and_have_media_types_and_suffixes():
    run = types.SimpleNamespace(
        run_id="abcdef12-0000", started_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        source_env="dev", target_env="uat", config_snapshot=None,
    )
    assert de.validate_difference_format("CSV_GROUPED") == "csv_grouped"
    assert de.validate_difference_format("csv_split") == "csv_split"
    assert de.media_type_for("csv_grouped") == "text/csv"
    assert de.media_type_for("csv_split") == "application/zip"
    assert de.export_filename(run, "csv_grouped").endswith(".csv")
    assert de.export_filename(run, "csv_split", "x1").endswith("_x1.zip")


def test_export_request_schema_accepts_new_formats():
    from api.schemas import DifferenceExportRequest, DifferenceExportStatusOut

    assert DifferenceExportRequest(format="csv_split").format == "csv_split"
    assert DifferenceExportRequest(format="csv_grouped").format == "csv_grouped"
    assert "csv_split" in str(DifferenceExportStatusOut.model_fields["format"].annotation)


@pytest.fixture
def session(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'repo.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", lambda connection, _: connection.execute("PRAGMA synchronous=OFF"))
    Base.metadata.create_all(engine)
    monkeypatch.setattr(de, "EXPORT_ROOT", tmp_path / "exports")
    db = sessionmaker(bind=engine)()
    yield db
    db.close()
    engine.dispose()


def _seed_run(db) -> TestRun:
    repo = RunRepository(db)
    repo.create_run(run_id="run-g", source_env="dev", target_env="uat", config_snapshot={})
    result = repo.add_test_result("run-g", ReconciliationResult(
        query_name="orders", source_env="dev", target_env="uat",
        source_row_count=3, target_row_count=3, matched_count=1,
        missing_in_target_count=0, missing_in_source_count=0, value_mismatch_count=2,
        mismatches=[], status=TestStatus.FAILED,
        executed_at=datetime.now(timezone.utc), duration_seconds=0.1,
    ))
    repo.add_mismatch_details(result.id, [
        MismatchRecord(key_values={"id": i}, column_name="amount", source_value=i,
                       target_value=i + 1, mismatch_type="value_diff")
        for i in range(2)
    ])
    db.add(TestResult(
        run_id="run-g", query_name="gl", status="ERROR", duration_seconds=0.0,
        source_row_count=0, target_row_count=0, value_mismatch_count=0,
        missing_in_target_count=0, missing_in_source_count=0, error_message="bad join",
        executed_at=datetime.now(timezone.utc),
    ))
    db.commit()
    return db.query(TestRun).filter(TestRun.run_id == "run-g").one()


def test_stored_grouped_export_groups_the_runs_jobs(session):
    run = _seed_run(session)
    path, count = de.write_stored_differences(session, run, "csv_grouped")
    assert path.suffix == ".csv"
    rows = _read_csv(path.read_text(encoding="utf-8"))
    assert [(r["job_name"], r["row_type"]) for r in rows] == [
        ("orders", "SUMMARY"), ("orders", "DIFF"), ("orders", "DIFF"),
        ("gl", "SUMMARY"), ("gl", "NOTE"),
    ]
    assert rows[0]["difference_count"] == "2"
    assert rows[3]["job_status"] == "ERROR"
    assert count == 3


def test_stored_split_export_is_a_zip(session):
    run = _seed_run(session)
    path, _ = de.write_stored_differences(session, run, "csv_split")
    assert path.suffix == ".zip"
    with zipfile.ZipFile(path) as archive:
        assert archive.namelist() == ["00_summary.csv", "01_orders_FAILED.csv", "02_gl_ERROR.csv"]


def test_stored_flat_csv_is_unchanged(session):
    run = _seed_run(session)
    path, _ = de.write_stored_differences(session, run, "csv")
    assert path.read_text(encoding="utf-8").splitlines()[0] == ",".join(de.DIFFERENCE_FIELDS)


def test_run_export_csv_leads_with_job_seq(session, monkeypatch):
    from api.routes import runs as runs_route

    _seed_run(session)
    response = runs_route.export_run_csv("run-g", db=session)
    body = "".join(
        chunk if isinstance(chunk, str) else chunk.decode()
        for chunk in response.body_iterator  # type: ignore[attr-defined]
    ) if not hasattr(response.body_iterator, "__aiter__") else None
    if body is None:
        import asyncio

        async def _collect():
            parts = []
            async for chunk in response.body_iterator:
                parts.append(chunk if isinstance(chunk, str) else chunk.decode())
            return "".join(parts)

        body = asyncio.run(_collect())
    rows = _read_csv(body)
    assert body.splitlines()[0].startswith("run_id,query_name,")
    assert body.splitlines()[0].endswith(",executed_at,job_seq,passed_by_rules,rule_violations,pass_rules")
    assert [(r["job_seq"], r["query_name"]) for r in rows] == [("1", "orders"), ("2", "gl")]


def test_export_job_writes_a_split_zip_and_serves_it_as_a_zip(session, monkeypatch, tmp_path):
    from api.routes import runs as runs_route
    from etl_framework.repository.models import DifferenceExportJob

    run = _seed_run(session)
    monkeypatch.setattr(de, "SessionLocal", sessionmaker(bind=session.get_bind()))
    # Both jobs fall back to stored rows (neither is a saved job), so the export
    # needs no live source.
    job, created = de.create_or_reuse_export_job(session, run.run_id, "csv_split")
    assert created
    de.run_difference_export_job(job.export_id)
    session.expire_all()
    job = session.query(DifferenceExportJob).filter_by(export_id=job.export_id).one()
    assert job.status == "COMPLETED", job.error_message

    response = runs_route.download_difference_export(run.run_id, job.export_id, db=session)
    assert response.media_type == "application/zip"
    assert response.headers["content-disposition"].endswith('.zip"')
    with zipfile.ZipFile(response.path) as archive:
        assert archive.namelist() == ["00_summary.csv", "01_orders_FAILED.csv", "02_gl_ERROR.csv"]
        summary = _read_csv(archive.read("00_summary.csv").decode("utf-8"))
    assert summary[0]["difference_count"] == "2"
