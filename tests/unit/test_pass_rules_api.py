"""Pass rules through the API, the run executor, exports, bundles and reports."""
from __future__ import annotations

import csv
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.schemas import JobDefinition, RunSettings
from api.services.run_executor import RunExecutor
from etl_framework.repository.repository import (
    JobRepository, PassRuleRepository, RunRepository, TokenRepository,
)

DATES = {"scope": "value", "columns": ["run_date"], "check": {"type": "date"}}
ALWAYS_V = {"scope": "value", "columns": ["value"], "check": {"type": "always"}}


@pytest.fixture
def sessions(monkeypatch):
    from etl_framework.repository import database
    from etl_framework.repository.database import Base
    import etl_framework.repository.models  # noqa: F401

    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "SessionLocal", factory)
    return factory


@pytest.fixture
def client(sessions):
    from api.main import app

    with sessions() as db:
        raw, _ = TokenRepository(db).create("test-runner")
    return TestClient(app, headers={"Authorization": f"Bearer {raw}"})


@pytest.fixture
def files(tmp_path, monkeypatch):
    from api.services import file_source

    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))
    (tmp_path / "a.csv").write_text("id,value\n1,alpha\n2,same\n", encoding="utf-8")
    (tmp_path / "b.csv").write_text("id,value\n1,beta\n2,same\n", encoding="utf-8")
    return tmp_path


def add_rule(client, name="dates", definition=DATES, **extra):
    response = client.post("/api/pass-rules", json={"name": name, "definition": definition, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def file_job(files, rules, name="orders", **params) -> dict:
    return {
        "name": name, "job_type": "reconciliation", "key_columns": ["id"], "pass_rules": rules,
        "params": {"source_mode": "files", "source_file_path": str(files / "a.csv"),
                   "target_file_path": str(files / "b.csv"), **params},
    }


def executor(db, snapshot=None, settings=None) -> RunExecutor:
    return RunExecutor(
        db=db, run_id="run-1", source_env="source", target_env="target", job_sequence=[],
        run_settings=settings or RunSettings(), config_snapshot=snapshot or {},
    )


def run_job(sessions, job: dict, snapshot=None):
    with sessions() as db:
        return executor(db, snapshot)._build_case(JobDefinition(**job))()


# --- routes ------------------------------------------------------------

def test_crud_and_attached_jobs(client, files):
    rule = add_rule(client, description="run dates differ")
    assert rule["enabled"] is True and rule["summary"] == "Any valid date on both sides: run_date"
    assert client.post("/api/pass-rules", json={"name": "dates", "definition": DATES}).status_code == 409

    assert client.post("/api/jobs", json=file_job(files, ["dates"])).status_code == 201
    assert client.get("/api/jobs").json()[0]["pass_rules"] == ["dates"]
    assert client.get("/api/pass-rules").json()[0]["jobs"] == ["orders"]

    refused = client.delete(f"/api/pass-rules/{rule['id']}")
    assert refused.status_code == 409 and "orders" in refused.json()["detail"]

    off = client.put(f"/api/pass-rules/{rule['id']}", json={"enabled": False}).json()
    assert off["enabled"] is False and off["definition"] == rule["definition"]
    assert client.put(f"/api/pass-rules/{rule['id']}", json={"name": "other"}).status_code == 422

    assert client.put("/api/jobs/orders", json=file_job(files, [])).status_code == 200
    assert client.delete(f"/api/pass-rules/{rule['id']}").status_code == 204
    assert client.get(f"/api/pass-rules/{rule['id']}").status_code == 404


@pytest.mark.parametrize("save", ["put", "import"])
def test_a_client_that_omits_pass_rules_does_not_detach_them(client, files, save):
    add_rule(client)
    client.post("/api/jobs", json=file_job(files, ["dates"]))

    def store(job):
        if save == "put":
            return client.put("/api/jobs/orders", json=job)
        return client.post("/api/jobs/import", json=[job])

    old_client = {k: v for k, v in file_job(files, []).items() if k != "pass_rules"}
    assert store({**old_client, "description": "edited"}).status_code in (200, 201)
    job = client.get("/api/jobs").json()[0]
    assert (job["description"], job["pass_rules"]) == ("edited", ["dates"])

    # A job type without a row comparison cannot keep them.
    assert store({"name": "orders", "job_type": "automic_job", "params": {"job_name": "X"}}).status_code in (200, 201)
    assert client.get("/api/jobs").json()[0]["pass_rules"] == []

    store(file_job(files, ["dates"]))
    assert store(file_job(files, [])).status_code in (200, 201)
    assert client.get("/api/jobs").json()[0]["pass_rules"] == []

def test_bad_definition_has_a_plain_message(client):
    body = {"name": "x", "definition": {"scope": "missing_in_target"}}
    response = client.post("/api/pass-rules", json=body)
    assert response.status_code == 422
    assert response.json()["detail"] == "a missing-row rule needs a condition, so lost rows are not hidden"


def _value(check, **extra):
    return {"scope": "value", "columns": ["a"], "check": check, **extra}


@pytest.mark.parametrize("definition,message", [
    ({**_value({"type": "date"}), "columns": [" "]}, "name at least one column"),
    ({**_value({"type": "always"}), "columns": ["*"]}, "needs named columns"),
    (_value({"type": "always"}, check_equal_values=True), "cannot also check equal values"),
    (_value({"type": "date", "mode": "within", "hours": 0}), "'within' needs a number of hours above 0"),
    (_value({"type": "date", "date_format": "dd/mm"}), "uses % codes"),
    (_value({"type": "date", "mode": "offset", "tolerance_minutes": -1}), "tolerance in minutes must be 0 or more"),
    (_value({"type": "mask", "pattern": ""}), "enter the mask pattern"),
    (_value({"type": "mask", "pattern": "[X"}), "could not be evaluated"),
    (_value({"type": "same_text"}), "choose at least one text clean-up option"),
    (_value({"type": "same_text", "max_length": 0}), "maximum length must be 1 or more"),
    (_value({"type": "number"}), "set a factor, a tolerance or a number of decimals"),
    (_value({"type": "number", "factor": 0}), "the factor cannot be 0"),
    (_value({"type": "number", "tolerance_percent": 200}), "tolerance in percent must be 100 or less"),
    (_value({"type": "number", "round_digits": 1.5}), "decimals must be a whole number"),
    (_value({"type": "percent"}), "enter a threshold above 0 percent"),
    (_value({"type": "percent", "percent": -5}), "enter a threshold above 0 percent"),
    (_value({"type": "percent", "percent": 101}), "threshold in percent must be 100 or less"),
    (_value({"type": "value_map", "pairs": []}), "enter at least one pair"),
    (_value({"type": "equivalent_values", "values": ["x"]}), "enter at least 2 values"),
    (_value({"type": "formula", "expression": ""}), "enter the formula"),
    (_value({"type": "formula", "expression": "1 == 1"}), "must use source or target"),
    (_value({"type": "formula", "expression": "source"}), "expected a comparison"),
    (_value({"type": "date"}, condition="source.a = 'x'"), "Use == to compare"),
    ({"scope": "key", "check": {"type": "date"}}, "a key rule needs the 'same text' check"),
    ({"scope": "missing_in_target"}, "needs a condition"),
    ({"scope": "missing_in_source", "condition": "source.a == 1"}, "must use a target column"),
])
def test_every_mistake_has_a_plain_message(client, definition, message):
    checked = client.post("/api/pass-rules/validate", json={"definition": definition}).json()
    assert checked["ok"] is False and message in checked["error"], checked
    refused = client.post("/api/pass-rules", json={"name": "x", "definition": definition})
    assert refused.status_code == 422 and message in refused.json()["detail"]
    assert client.get("/api/pass-rules").json() == []


def test_jobs_refuse_unknown_rules_and_wrong_types(client, files):
    unknown = client.post("/api/jobs", json=file_job(files, ["ghost"]))
    assert unknown.status_code == 422 and "ghost" in unknown.text
    checked = client.post("/api/jobs/validate", json=file_job(files, ["ghost"])).json()
    assert checked["ok"] is False and checked["issues"][0]["field"] == "pass_rules"

    add_rule(client)
    wrong = {"name": "f", "job_type": "freshness", "query": "SELECT 1",
             "params": {"timestamp_column": "t"}, "pass_rules": ["dates"]}
    assert client.post("/api/jobs", json=wrong).status_code == 422


def test_validate_lists_the_cells_to_fill_in(client):
    definition = {**DATES, "condition": "source.region == 'EU'"}
    body = client.post("/api/pass-rules/validate", json={"definition": definition}).json()
    assert body["ok"] and body["inputs"] == [
        {"side": "source", "column": "run_date"}, {"side": "target", "column": "run_date"},
        {"side": "source", "column": "region"}, {"side": "target", "column": "region"},
    ]
    bad = client.post("/api/pass-rules/validate", json={"definition": {**DATES, "columns": []}}).json()
    assert bad["ok"] is False and "at least one column" in bad["error"]


@pytest.mark.parametrize("definition,source,target,outcome", [
    (DATES, {"run_date": "2026-01-01"}, {"run_date": "2026-05-05"}, "pass"),
    (DATES, {"run_date": "2026-01-01"}, {"run_date": "oops"}, "fail"),
    (DATES, {"run_date": "2026-01-01"}, {"run_date": "2026-01-01"}, "equal"),
    ({"scope": "value", "columns": ["*"], "check": {"type": "mask", "pattern": "X+"}, "check_equal_values": True},
     {"value": "Ann"}, {"value": "Ann"}, "fail"),
    ({"scope": "key", "check": {"type": "same_text", "strip_leading_zeros": True}}, {"id": "007"}, {"id": "7"}, "pass"),
    ({"scope": "key", "check": {"type": "same_text", "strip_leading_zeros": True}}, {"id": "007"}, {"id": "8"}, "fail"),
    ({"scope": "missing_in_target", "condition": "source.kind == 'test'"}, {"kind": "test"}, {}, "pass"),
    ({"scope": "missing_in_target", "condition": "source.kind == 'test'"}, {"kind": "live"}, {}, "fail"),
])
def test_try_a_rule(client, definition, source, target, outcome):
    response = client.post("/api/pass-rules/try", json={"definition": definition, "source": source, "target": target})
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == outcome


# --- every job kind ----------------------------------------------------

def _compare(compare_type, request):
    return {"name": "job", "job_type": "compare", "params": {"compare_type": compare_type, "request": request}}


def _jobs(files) -> dict[str, dict]:
    a, b = str(files / "a.csv"), str(files / "b.csv")
    for side, name in (("src", "a"), ("tgt", "b")):
        (files / side).mkdir(exist_ok=True)
        for region in ("east", "west"):
            (files / side / f"s_{region}.csv").write_text((files / f"{name}.csv").read_text(), encoding="utf-8")
    side = lambda folder: {"kind": "local", "root": str(files / folder), "pattern": "s_{region}.csv"}  # noqa: E731
    return {
        "files": file_job(files, []),
        "multi_file": {
            "name": "job", "job_type": "reconciliation", "key_columns": ["id"],
            "params": {"source_mode": "multi_file", "file_mapping": {
                "strategy": "explicit", "match_on": ["region"], "source": side("src"), "target": side("tgt")}},
        },
        "bo": _compare("bo", {"source_a": {"source_type": "path", "file_path": a},
                              "source_b": {"source_type": "path", "file_path": b}, "key_columns": ["id"]}),
        "recon_file": _compare("recon_file", {"file_a_path": a, "file_b_path": b, "key_columns": ["id"]}),
        "matrix": _compare("matrix", {"source_a": {"source_type": "file", "file_path": a},
                                      "source_b": {"source_type": "file", "file_path": b}, "key_columns": ["id"]}),
    }


@pytest.mark.parametrize("kind", ["files", "multi_file", "bo", "recon_file", "matrix"])
def test_attached_rule_decides_the_job(client, sessions, files, kind):
    rule = add_rule(client, "value differs", ALWAYS_V)
    job = _jobs(files)[kind]
    assert run_job(sessions, job).status.value == "FAILED"

    ruled = run_job(sessions, {**job, "pass_rules": ["value differs"]})
    summary = ruled.mismatch_summary["pass_rules"]
    assert ruled.status.value == "PASSED"
    assert summary["total_passed"] == (2 if kind == "multi_file" else 1) and summary["warnings"] == []

    client.put(f"/api/pass-rules/{rule['id']}", json={"enabled": False})
    off = run_job(sessions, {**job, "pass_rules": ["value differs"]})
    assert off.status.value == "FAILED"
    assert off.mismatch_summary["pass_rules"]["disabled"] == ["value differs"]


def test_data_quality_findings_keep_the_rule_report(client, sessions, files):
    add_rule(client, "value differs", ALWAYS_V)
    job = {**file_job(files, ["value differs"]), "rules": [{"type": "row_count_min", "min_value": 99}]}
    result = run_job(sessions, job)
    assert result.status.value == "FAILED"
    assert result.mismatch_summary["pass_rules"]["total_passed"] == 1


def test_variables_are_filled_in_and_must_have_a_value(client, sessions, files):
    add_rule(client, "by variable", {**ALWAYS_V, "condition": "target.value == '{{expected}}'"})
    job = file_job(files, ["by variable"])
    assert run_job(sessions, job, {"variables": {"expected": "beta"}}).status.value == "PASSED"
    assert run_job(sessions, job, {"variables": {"expected": "gamma"}}).status.value == "FAILED"
    with pytest.raises(ValueError, match="without a value: expected"):
        run_job(sessions, job)


def test_missing_rule_stops_the_job(sessions, files):
    with pytest.raises(ValueError, match="'gone' is attached to this job but does not exist"):
        run_job(sessions, file_job(files, ["gone"]))


# --- exports, bundles, reports -----------------------------------------

def test_rebuilt_export_lists_only_what_the_run_reported(client, sessions, files):
    from api.services.difference_export import write_recomputed_differences

    (files / "a.csv").write_text("id,value,n\n1,alpha,1\n2,John,2\n3,x,3\n", encoding="utf-8")
    (files / "b.csv").write_text("id,value,n\n1,XXX,9\n2,John,2\n4,y,4\n", encoding="utf-8")
    mask = {"scope": "value", "columns": ["value"], "check": {"type": "mask", "pattern": "X+"}, "check_equal_values": True}
    masked = add_rule(client, "masked", mask)
    add_rule(client, "new rows", {"scope": "missing_in_source", "condition": "target.n == 4"})
    job = file_job(files, ["masked", "new rows"])
    assert client.post("/api/jobs", json=job).status_code == 201
    result = run_job(sessions, job)
    assert (result.value_mismatch_count, result.missing_in_target_count, result.missing_in_source_count) == (2, 1, 0)

    # A later change to the rule must not change what this run reports.
    client.put(f"/api/pass-rules/{masked['id']}", json={"enabled": False})
    with sessions() as db:
        repo = RunRepository(db)
        run = repo.create_run(run_id="run-1", source_env="s", target_env="t",
                              config_snapshot={"job_sequence": ["orders"], "run_settings": {}})
        repo.add_test_result(run.run_id, result)
        db.refresh(run)
        path = files / "out.csv"
        assert write_recomputed_differences(db, run, "csv", path) == 3
    with path.open(encoding="utf-8-sig", newline="") as handle:
        kinds = sorted((row["mismatch_type"], row["column_name"]) for row in csv.DictReader(handle))
    assert kinds == [("missing_in_target", "<row>"), ("rule_violation", "value"), ("value_diff", "n")]


def test_bundle_carries_the_rules_of_its_jobs(client, sessions, files):
    rule = add_rule(client, enabled=False)
    client.post("/api/jobs", json=file_job(files, ["dates"]))
    bundle = client.post("/api/bundle/export", json={"selection": {"jobs": ["orders"]}}).json()
    assert [r["name"] for r in bundle["pass_rules"]] == ["dates"]

    client.delete("/api/jobs/orders")
    client.delete(f"/api/pass-rules/{rule['id']}")
    without = client.post("/api/bundle/import", json={**bundle, "pass_rules": []}).json()
    assert without[0]["status"] == "error" and "dates" in without[0]["reason"]

    imported = client.post("/api/bundle/import", json=bundle).json()
    assert [(r["type"], r["status"]) for r in imported] == [("pass_rules", "created"), ("jobs", "created")]
    with sessions() as db:
        assert PassRuleRepository(db).get_by_name("dates").enabled is False
        assert JobRepository(db).get("orders").params["pass_rules"] == ["dates"]
    listed = client.get("/api/bundle/list").json()
    assert {"type": "pass_rules", "name": "dates"} in listed


def test_ci_outputs_name_the_rules(client, sessions, files):
    from api.routes.runs import _render_markdown_summary
    from api.services.junit_export import render_junit_xml

    add_rule(client, "value differs", ALWAYS_V)
    add_rule(client, "spare", DATES, enabled=False)
    result = run_job(sessions, file_job(files, ["value differs", "spare"]))
    with sessions() as db:
        repo = RunRepository(db)
        repo.create_run(run_id="run-1", source_env="s", target_env="t", config_snapshot={})
        repo.add_test_result("run-1", result)
    xml = client.get("/api/runs/run-1/junit").text
    output = ElementTree.fromstring(xml).find(".//system-out").text
    assert "pass rule 'value differs': 1 expected difference(s) passed" in output
    assert "pass rule 'spare': turned off" in output
    markdown = client.get("/api/runs/run-1/markdown-summary").text
    assert "### Pass rules for orders" in markdown
    report = client.get("/api/runs/run-1/report").text
    assert "value differs: 1 passed" in report

    plain = SimpleNamespace(run_id="r", started_at=None, completed_at=None, ci_context=None, results=[])
    assert "system-out" not in render_junit_xml(plain) and "Pass rules" not in _render_markdown_summary(plain)
