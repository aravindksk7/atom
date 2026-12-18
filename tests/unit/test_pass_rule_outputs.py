"""What each download and report says about pass rules."""
from __future__ import annotations

import csv
import dataclasses
import io
import json
import re
import zipfile
from xml.etree import ElementTree

import openpyxl
import pytest

from etl_framework.repository.repository import RunRepository
from tests.unit.test_pass_rules_api import add_rule, client, file_job, files, run_job, sessions  # noqa: F401

MASK = {"scope": "value", "columns": ["value"], "check": {"type": "mask", "pattern": "X+"}, "check_equal_values": True}
NOTE = {"scope": "value", "columns": ["note", "typo"], "check": {"type": "always"}}


@pytest.fixture
def run(client, sessions, files):  # noqa: F811
    """Job "orders": 3 differences passed by 2 rules, 1 violation, 1 plain
    difference, 1 rule off, 1 warning. Job "plain" has no rules."""
    (files / "a.csv").write_text("id,value,note,qty\n1,John,,1\n2,Anna,a,2\n3,Bob,a,3\n", encoding="utf-8")
    (files / "b.csv").write_text("id,value,note,qty\n1,XXX,b,1\n2,Anna,a,2\n3,XXX,a,9\n", encoding="utf-8")
    add_rule(client, "masked", MASK)
    add_rule(client, "=1+1", NOTE)
    add_rule(client, "spare", NOTE, enabled=False)
    orders = file_job(files, ["masked", "=1+1", "spare"])
    plain = file_job(files, [], name="plain")
    for job in (orders, plain):
        assert client.post("/api/jobs", json=job).status_code == 201
    results = [run_job(sessions, job) for job in (orders, plain)]
    # A database job has no file names; its report must not need them.
    results[0] = dataclasses.replace(results[0], source_file_name=None, target_file_name=None)
    with sessions() as db:
        repo = RunRepository(db)
        repo.create_run(run_id="run-1", source_env="s", target_env="t",
                        config_snapshot={"job_sequence": ["orders", "plain"], "run_settings": {}})
        for result in results:
            stored = repo.add_test_result("run-1", result)
            repo.add_mismatch_details(stored.id, result.mismatches)
    return client


def rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


RULE_TEXT = "2 by masked; 1 by =1+1; off: spare; warning: Rule '=1+1' was not applied to 'typo': the column is not compared"


def assert_rule_cells(orders: dict, plain: dict) -> None:
    assert (orders["passed_by_rules"], orders["rule_violations"], orders["pass_rules"]) == ("3", "1", RULE_TEXT)
    # Blank, not 0: this job has no rules.
    assert (plain["passed_by_rules"], plain["rule_violations"], plain["pass_rules"]) == ("", "", "")


def test_results_csv(run):
    orders, plain = rows(run.get("/api/runs/run-1/export").text)
    assert_rule_cells(orders, plain)
    assert (orders["value_mismatch_count"], plain["value_mismatch_count"]) == ("2", "4")


def test_grouped_csv_counts_violations_as_differences(run):
    found = rows(run.get("/api/runs/run-1/differences/download?format=csv_grouped").text)
    orders, plain = [r for r in found if r["row_type"] == "SUMMARY"]
    assert_rule_cells(orders, plain)
    assert (orders["difference_count"], orders["value_mismatches"]) == ("2", "2")
    listed = {(r["column_name"], r["mismatch_type"]) for r in found if r["row_type"] == "DIFF" and r["job_name"] == "orders"}
    assert listed == {("value", "rule_violation"), ("qty", "value_diff")}
    assert all(r["passed_by_rules"] == "" for r in found if r["row_type"] == "DIFF")


def test_split_zip(run):
    archive = zipfile.ZipFile(io.BytesIO(run.get("/api/runs/run-1/differences/download?format=csv_split").content))
    assert_rule_cells(*rows(archive.read("00_summary.csv").decode()))
    orders = rows(archive.read("01_orders_FAILED.csv").decode())
    assert sorted(r["mismatch_type"] for r in orders) == ["rule_violation", "value_diff"]


@pytest.mark.parametrize("fmt", ["csv", "json", "parquet"])
def test_flat_downloads_list_only_what_is_left(run, fmt):
    response = run.get(f"/api/runs/run-1/differences/download?format={fmt}")
    assert response.status_code == 200
    if fmt == "csv":
        found = rows(response.text)
    elif fmt == "json":
        found = [json.loads(line) for line in response.text.splitlines()]
    else:
        import pyarrow.parquet as pq
        found = pq.read_table(io.BytesIO(response.content)).to_pylist()
    kinds = sorted((r["column_name"], r["mismatch_type"]) for r in found if r["test_name"] == "orders")
    assert kinds == [("qty", "value_diff"), ("value", "rule_violation")]


def test_mismatch_csv_and_excel(run):
    flat = rows(run.get("/api/runs/run-1/mismatches/download?format=csv").text)
    assert "rule_violation" in {r["mismatch_type"] for r in flat}

    book = openpyxl.load_workbook(io.BytesIO(run.get("/api/runs/run-1/mismatches/download?format=xlsx").content))
    mismatches = book["Mismatches"]
    violation = next(r for r in mismatches.iter_rows(min_row=2) if r[5].value == "rule_violation")
    assert violation[0].fill.fgColor.rgb.endswith("FED7AA")
    summary = {r[0]: r for r in book["Summary"].iter_rows(values_only=True) if r[0] in ("orders", "plain")}
    assert summary["orders"][-2:] == (3, 1)
    assert [v or "" for v in summary["plain"][-2:]] == ["", ""]

    sheet = book["Pass Rules"]
    listed = [tuple(r[:3]) for r in sheet.iter_rows(min_row=2, values_only=True)]
    assert listed == [("orders", "masked", "On"), ("orders", "=1+1", "On"), ("orders", "spare", "Off"),
                      ("orders", None, "Warning")]
    assert sheet["B3"].data_type == "s", "a rule name must never be stored as a formula"
    assert sheet["H2"].value == "value: 2"


def test_excel_without_rules_has_no_rule_sheet(client, sessions, files):  # noqa: F811
    result = run_job(sessions, file_job(files, []))
    with sessions() as db:
        repo = RunRepository(db)
        repo.create_run(run_id="run-2", source_env="s", target_env="t", config_snapshot={})
        repo.add_test_result("run-2", result)
    content = client.get("/api/runs/run-2/mismatches/download?format=xlsx").content
    assert openpyxl.load_workbook(io.BytesIO(content)).sheetnames == ["Mismatches", "Summary"]
    assert 'data-testid="pass-rules-details"' not in client.get("/api/runs/run-2/report").text


def check_html(html: str) -> None:
    block = re.search(r'data-testid="pass-rules-details"(.*?)</details>', html, re.S).group(1)
    assert html.count('data-testid="pass-rules-details"') == 1
    assert block.startswith(" open"), "violations and warnings must not be folded away"
    for text in ("3 expected difference(s) passed", "1 rule violation(s)", "1 rule(s) off", "1 warning(s)",
                 "masked: 2 passed", "=1+1: 1 passed", "id=1 &middot; note: (blank) &rarr; b",
                 "spare: off, not applied", "the column is not compared"):
        assert text in block, text
    assert '<option value="rule_violation">' in html
    assert re.search(r'data-type="rule_violation"', html)
    assert '"rule_violation": 1' in html and '"value_diff": 1' in html


def test_html_report(run, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # the report is written below ./reports
    check_html(run.get("/api/runs/run-1/report").text)
    check_html(run.get("/api/runs/run-1/mismatches/download?format=html").text)


def test_full_html_report(run, sessions, tmp_path):  # noqa: F811
    from api.services.difference_export import write_full_html_report

    path = tmp_path / "full.html"
    with sessions() as db:
        write_full_html_report(db, RunRepository(db).get_run("run-1"), path)
    check_html(path.read_text(encoding="utf-8"))


def test_markdown_keeps_one_status_table(run):
    lines = run.get("/api/runs/run-1/markdown-summary").text.splitlines()
    table = lines.index("|-----|--------|----------|")
    assert lines[table + 1].startswith("| orders |") and lines[table + 2].startswith("| plain |")
    details = lines.index("### Pass rules for orders")
    assert details > table + 2
    assert "- pass rule 'masked': 2 expected difference(s) passed" in lines[details:]
    assert "### Pass rules for plain" not in lines


def test_junit(run):
    cases = ElementTree.fromstring(run.get("/api/runs/run-1/junit").text).iter("testcase")
    output = {c.get("name"): c.findtext("system-out") for c in cases}
    assert output["plain"] is None
    for text in ("'masked': 2 expected", "1 equal value(s) broke a rule", "'spare': turned off", "warning"):
        assert text in output["orders"]


def test_run_detail_and_insights_agree_on_the_types(run):
    detail = run.get("/api/runs/run-1").json()["results"]
    assert detail[0]["mismatch_summary"]["pass_rules"]["total_passed"] == 3
    assert detail[1]["mismatch_summary"].get("pass_rules") is None
    result_id = detail[0]["id"]
    totals = run.get(f"/api/runs/run-1/mismatches/insights?result_id={result_id}").json()["type_totals"]
    assert totals == {"value_diff": 1, "rule_violation": 1, "missing_in_target": 0, "missing_in_source": 0}
    for kind in ("value_diff", "rule_violation"):
        listed = run.get(f"/api/runs/run-1/results/{result_id}/mismatches?mismatch_type={kind}").json()
        assert len(listed) == totals[kind]


def test_repeated_job_adds_up_in_the_grouped_summary():
    from types import SimpleNamespace

    from api.services.difference_export import jobs_for_run
    from api.services.pass_rule_report import pass_rule_cells

    def result(number, passed):
        rule = {"name": "r", "passed_values": passed, "passed_missing_in_target": 0, "passed_missing_in_source": 0}
        summary = {"pass_rules": {"total_passed": passed, "violations": 0, "rules": [rule]}}
        return SimpleNamespace(id=number, query_name="j", status="PASSED", effective_status="PASSED",
                               source_row_count=1, target_row_count=1, mismatch_summary=summary)

    (info,) = jobs_for_run(SimpleNamespace(results=[result(1, 2), result(2, 3)]))
    assert pass_rule_cells(info.pass_rules) == {"passed_by_rules": 5, "rule_violations": 0, "pass_rules": "5 by r"}
