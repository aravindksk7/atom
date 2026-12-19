"""On-disk comparisons join keys and row hashes first; DQ rules and exports of a
large run must still answer exactly as the in-memory ones do."""
from __future__ import annotations

import datetime
import json
from decimal import Decimal
from types import SimpleNamespace

import duckdb
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import etl_framework.repository.models  # noqa: F401
from api.schemas import DQRule, JobDefinition, RunSettings
from api.services.difference_export import DifferenceWriter, _rebuild_job_rows
from api.services.run_executor import RunExecutor
from etl_framework.reconciliation import large_table, pushdown_sql
from etl_framework.reconciliation.backends.duckdb_backend import DuckDBBackend
from etl_framework.reconciliation.dq_engine import DQEngine, staged_rows_will_do
from etl_framework.reconciliation.engine import ReconciliationEngine
from etl_framework.reconciliation.normalizer import TypeNormalizer
from etl_framework.reconciliation.pass_rules import ActiveRule, ActiveRules, PassRuleDefinition
from etl_framework.repository.database import Base
from etl_framework.runner.state import TestStatus


class Database:
    def __init__(self, frame: pd.DataFrame) -> None:
        self.frame = frame
        self._env = SimpleNamespace(name="db")

    def execute_query(self, query, params=None):
        return self.frame.copy()

    def iter_query_batches(self, query, params=None, *, batch_size):
        for start in range(0, max(1, len(self.frame)), batch_size):
            yield self.frame.iloc[start:start + batch_size].reset_index(drop=True)


def rows(count: int = 60) -> pd.DataFrame:
    return pd.DataFrame({
        "id": range(count),
        "amount": [i / 7 for i in range(count)],
        "name": [None if i % 9 == 0 else f"n{i}" for i in range(count)],
        "at": pd.date_range("2024-01-01", periods=count, freq="h"),
        "whole": [i * 3 for i in range(count)],
    })


def outcome(result) -> tuple:
    summary = dict(result.mismatch_summary or {})
    summary.pop("execution", None)
    cells = sorted((str(m.key_values), m.column_name, str(m.source_value), str(m.target_value), m.mismatch_type)
                   for m in result.mismatches)
    return (result.matched_count, result.missing_in_target_count, result.missing_in_source_count,
            result.value_mismatch_count, result.status, cells, json.dumps(summary, sort_keys=True, default=str))


def run(source, target, **options):
    return ReconciliationEngine(Database(source), Database(target), ["id"], mismatch_row_limit=500, **options).reconcile("q", "n")


@pytest.fixture
def used(monkeypatch):
    """What each comparison got from _candidates."""
    seen = []
    real = large_table.LargeTableReconciler._candidates

    def spy(self, *args):
        seen.append(real(self, *args))
        return seen[-1]

    monkeypatch.setattr(large_table.LargeTableReconciler, "_candidates", spy)
    return seen


def changed_few():
    source, target = rows(), rows()
    target.loc[5, "amount"] += 1
    target.loc[9, "name"] = "not blank"
    target.loc[7, "at"] += pd.Timedelta(days=1)
    target = pd.concat([target.drop(index=[20]), target.iloc[[0]].assign(id=999)], ignore_index=True)
    return source, target


def repeated_keys():
    source, target = changed_few()
    again = pd.DataFrame([source.iloc[5], source.iloc[30]])
    return pd.concat([source, again], ignore_index=True).astype(source.dtypes), \
        pd.concat([target, again], ignore_index=True).astype(source.dtypes)


def blank_keys():
    source, target = (f.astype({"id": "float64"}) for f in changed_few())
    source.loc[40, "id"] = target.loc[target["id"] == 40, "id"] = None
    return source, target


def whole_against_float():
    source, target = changed_few()
    return source, target.astype({"whole": "float64"})


PAIRS = {f.__name__: f for f in (changed_few, repeated_keys, blank_keys, whole_against_float)}
PAIRS["identical"] = lambda: (rows(), rows())


@pytest.mark.parametrize("options", [{"auto_stream_rows": 10}, {"strategy": "streaming"}], ids=["automatic", "streaming"])
@pytest.mark.parametrize("pair", PAIRS)
def test_same_result_as_joining_everything(pair, options, used, monkeypatch):
    source, target = PAIRS[pair]()
    narrow = outcome(run(source, target, **options))
    assert used == [used[0]] and used[0] is not None
    monkeypatch.setattr(large_table, "NARROW_ROW_SHARE", 10**9)
    full = outcome(run(source, target, **options))
    if pair != "identical":
        assert used[1] is None
    assert narrow == full


def test_same_result_with_pass_rules(used, monkeypatch):
    source, target = changed_few()
    rules = ActiveRules((
        ActiveRule("Names", PassRuleDefinition.model_validate({"scope": "value", "columns": ["name"], "check": {"type": "always"}})),
    ))
    narrow = outcome(run(source, target, strategy="streaming", pass_rules=rules))
    monkeypatch.setattr(large_table, "NARROW_ROW_SHARE", 10**9)
    assert narrow == outcome(run(source, target, strategy="streaming", pass_rules=rules))
    assert used[0] is not None and used[1] is None


def test_everything_is_joined_when_many_rows_differ_or_types_do_not_match(used):
    source, target = rows(), rows()
    target["amount"] += 1
    assert run(source, target, strategy="streaming").value_mismatch_count == 60
    run(rows(), rows().astype({"whole": "str"}), auto_stream_rows=10)
    run(rows(), rows(), strategy="streaming", null_equals_null=False)
    assert used == [None, None, None]


def test_wide_tables_compare_in_little_memory(tmp_path):
    """With DuckDB 2.0.0, joining all columns of these tables needs over 600 MB."""
    engine = ReconciliationEngine(Database(rows(1)), Database(rows(1)), ["id"])
    reconciler = large_table.LargeTableReconciler(engine, sides=(None, None))
    columns = ["id", *(f"c{i}" for i in range(60))]
    reconciler._names = {c: c for c in columns}
    con = duckdb.connect(str(tmp_path / "t.duckdb"))
    try:
        con.execute(f"SET temp_directory = '{(tmp_path / 'spill').as_posix()}'")
        con.execute("SET preserve_insertion_order = false")
        cells = ", ".join(f"'text value ' || hash(range * 60 + {i}) AS c{i}" for i in range(60))
        path = (tmp_path / "t.parquet").as_posix()
        con.execute(f"COPY (SELECT range AS id, {cells} FROM range(150000)) TO '{path}' (FORMAT parquet, ROW_GROUP_SIZE 20000)")
        for rel, marker in ((large_table.SRC_REL, large_table.SRC_MARKER), (large_table.TGT_REL, large_table.TGT_MARKER)):
            changed = "" if rel == large_table.SRC_REL else " REPLACE (CASE WHEN id = 77 THEN 'x' ELSE c3 END AS c3)"
            con.execute(f"CREATE VIEW {rel} AS SELECT *{changed}, TRUE AS {marker} FROM '{path}'")
        con.execute("SET threads = 2")
        con.execute("SET memory_limit = '400MiB'")
        result = reconciler._compare(con, None, None, columns)
        assert (result.matched_count, result.value_mismatch_count) == (150000, 1)
    finally:
        con.close()


# ----------------------------------------------------------------------
# DQ rules read the source's own values, however the job ran
# ----------------------------------------------------------------------

IDS = [1, 2, 3]
DQ_CASES = {
    "column only in source": (pd.DataFrame({"id": IDS, "x": [None, "b", "c"]}), DQRule(type="not_null", column="x"), {}),
    "excluded column": (pd.DataFrame({"id": IDS, "x": [None, "b", "c"]}), DQRule(type="not_null", column="x"), {"exclude": ["x"]}),
    "tab and newline": (pd.DataFrame({"id": IDS, "x": ["a\t", "b\n", "c"]}), DQRule(type="no_whitespace", column="x"), {}),
    "dates out of range": (pd.DataFrame({"id": IDS, "x": pd.to_datetime(["2020-01-01", "2024-01-01", "2024-02-01"])}),
                           DQRule(type="date_range", column="x", min_date="2023-01-01"), {}),
    "decimals in a set": (pd.DataFrame({"id": IDS, "x": pd.Series([Decimal("1.50"), Decimal("2.50"), Decimal("3.50")], dtype=object)}),
                          DQRule(type="value_in_set", column="x", values=["1.50", "2.50"]), {}),
    "lower-case uuid": (pd.DataFrame({"id": IDS, "x": ["6f9619ff-8b86-d011-b42d-00c04fc964ff"] * 3}),
                        DQRule(type="match_regex", column="x", pattern="[0-9a-f-]{36}$"), {}),
    "mean of dates": (pd.DataFrame({"id": IDS, "x": pd.to_datetime(["2020-01-01"] * 3)}),
                      DQRule(type="column_mean_between", column="x", min_value=0), {}),
    **{f"{rule.type} of plain dates": (pd.DataFrame({"id": IDS, "x": [datetime.date(2020, 1, 1), None, datetime.date(2020, 1, 2)]}), rule, {})
       for rule in (DQRule(type="positive_values", column="x"), DQRule(type="negative_values", column="x"),
                    DQRule(type="column_value_between", column="x", min_value=0, max_value=1),
                    DQRule(type="column_type_check", column="x", expected_type="numeric"))},
}


def run_job(source, target, rule, *, chunk_size=0, exclude_columns=(), pass_condition=None, saved=None, **settings):
    job = JobDefinition(name="j", query="SELECT 1", key_columns=["id"], rules=[rule],
                        exclude_columns=list(exclude_columns), pass_condition=pass_condition)
    bind = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind)
    with Session(bind) as db:
        executor = RunExecutor(
            db=db, run_id="r", source_env="a", target_env="b", job_sequence=[], config_snapshot={},
            run_settings=RunSettings(use_live_connections=True, **settings),
        )
        result = executor._run_reconciliation_job(
            job, source, target, query=job.query, params=None, chunk_size=chunk_size, use_hash_precheck=False,
        )
        if saved is not None:
            row = executor._run_repo.add_test_result("r", result)
            saved.update(status=row.status, error_message=row.error_message)
    return result


class ReadableOnce(Database):
    """The connection is lost after the comparison has read its rows."""

    def __init__(self, frame):
        super().__init__(frame)
        self.reads = 0

    def _read(self):
        self.reads += 1
        if self.reads > 1:
            raise RuntimeError("connection lost")

    def execute_query(self, query, params=None):
        self._read()
        return super().execute_query(query, params)

    def iter_query_batches(self, query, params=None, *, batch_size):
        self._read()
        yield from super().iter_query_batches(query, params, batch_size=batch_size)


@pytest.mark.parametrize("condition", [None, {"min_row_count": 100}], ids=["", "with a failed pass condition"])
def test_rules_that_could_not_be_checked_are_an_error(condition):
    """The rule needs a column that the comparison left out, so it reads again."""
    frame, saved = pd.DataFrame({"id": IDS, "x": [None, "b", "c"]}), {}
    result = run_job(ReadableOnce(frame), Database(frame), DQRule(type="not_null", column="x"), exclude_columns=["x"],
                     pass_condition=condition, saved=saved, reconciliation_strategy="streaming")
    assert (result.status, result.matched_count) == (TestStatus.ERROR, 3)
    assert saved["status"] == "ERROR" and "connection lost" in saved["error_message"]


def test_rules_after_a_read_in_chunks_do_not_read_again():
    frame = pd.DataFrame({"id": IDS, "x": [None, "b\t", "c"]})
    source = ReadableOnce(frame)
    result = run_job(source, Database(frame), DQRule(type="no_whitespace", column="x"), chunk_size=2, auto_stream_rows=0)
    assert source.reads == 1
    assert [m.mismatch_type for m in result.mismatches] == ["dq_violation"]


@pytest.mark.parametrize("settings", [
    {"auto_stream_rows": 0}, {"auto_stream_rows": 1000}, {"reconciliation_strategy": "streaming"},
], ids=["memory", "read ahead", "disk"])
@pytest.mark.parametrize("case", DQ_CASES)
def test_dq_rules_see_the_source_as_delivered(case, settings):
    source, rule, options = DQ_CASES[case]
    target = source[["id"]] if case == "column only in source" else source
    expected = [v.message for v in DQEngine().evaluate(source, [rule])]  # on the rows as delivered
    result = run_job(Database(source), Database(target), rule, exclude_columns=options.get("exclude", []), **settings)
    found = [m for m in result.mismatches if m.mismatch_type == "dq_violation"]
    assert [m.source_value for m in found] == [str(v.actual_value) for v in DQEngine().evaluate(source, [rule])], expected


def test_rules_on_cleaned_text_do_not_use_the_rows_of_the_comparison():
    source = pd.DataFrame({"id": IDS, "x": [" a ", "b", None]})
    seen = []
    run(source, source, strategy="streaming", whitespace_normalize_columns=["x"],
        on_source_staged=lambda con, rel, names, changed: seen.append((names, changed)))
    (names, changed), = seen
    assert changed == {"x": "text"}
    assert not staged_rows_will_do([DQRule(type="no_whitespace", column="x")], names, changed)
    assert staged_rows_will_do([DQRule(type="not_null", column="x")], names, changed)


# ----------------------------------------------------------------------
# Exports
# ----------------------------------------------------------------------

def test_export_of_an_automatic_run_has_the_rows_of_the_run(tmp_path):
    source, target = blank_keys()
    result = run(source, target, auto_stream_rows=10)
    assert result.mismatch_summary["execution"]["automatic"]
    executor = SimpleNamespace(_build_engines=lambda job: (Database(source), Database(target)))
    job = JobDefinition(name="j", query="SELECT 1", key_columns=["id"])
    out = tmp_path / "rows.jsonl"
    with DifferenceWriter(out, "json") as writer:
        _rebuild_job_rows(None, job, result, executor, RunSettings(auto_stream_rows=0), {}, writer)
    written = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert sorted((r["mismatch_type"], r["column_name"]) for r in written) == \
        sorted((m.mismatch_type, m.column_name) for m in result.mismatches)


def test_whole_numbers_above_64_bits_can_be_exported():
    con = duckdb.connect()
    try:
        assert list(DuckDBBackend._iter_rows(con, "SELECT 1 AS a, (2::HUGEINT ** 70)::HUGEINT AS b")) == [(1, 2**70)]
    finally:
        con.close()


def test_decimals_are_converted_when_row_labels_repeat():
    frame = pd.DataFrame({"a": pd.Series([Decimal("1.5"), Decimal("2.5")], dtype=object)})
    frame.index = [0, 0]
    assert TypeNormalizer().normalize(frame)["a"].tolist() == [1.5, 2.5]
    assert TypeNormalizer().normalize(frame)["a"].dtype == "float64"


@pytest.mark.parametrize("strategy", ["in_memory", "streaming"])
def test_a_repeated_column_can_start_with_a_blank(strategy):
    frame = pd.DataFrame([[1, 2, None, 4]], columns=["id", "v", "x", "x"])
    result = run(frame, frame, strategy=strategy, exclude_columns=["x"])
    assert (result.matched_count, result.value_mismatch_count) == (1, 0)


def test_repeated_columns_are_each_converted():
    frame = pd.DataFrame([[None, Decimal("1.5")], [Decimal("2.5"), None]], columns=["x", "x"])
    out = TypeNormalizer().normalize(frame)
    assert list(out.columns) == ["x", "x"] and [str(t) for t in out.dtypes] == ["float64", "float64"]
    assert list(frame.columns) == ["x", "x"] and frame.iloc[0, 1] == Decimal("1.5")


def test_pushdown_row_text_differs_when_values_contain_the_separator():
    """Two rows with the same text would have the same hash, and a real
    difference would be reported as a match. DuckDB runs PostgreSQL's form."""
    columns = [pushdown_sql.ColumnInfo(name, name, pushdown_sql.STRING) for name in ("a", "b")]
    text = pushdown_sql.row_text("postgresql", columns, 6)
    values = ["", "a", "|", "||", "a|", "|v", "a|vb", "b|vc", "c", "b", "|n", "n", None]
    con = duckdb.connect()
    try:
        con.register("cells", pd.DataFrame({"x": pd.Series(values, dtype=object)}))
        count, distinct = con.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT {text}) FROM (SELECT l.x AS a, r.x AS b FROM cells l, cells r) AS atom_q"
        ).fetchone()
    finally:
        con.close()
    assert count == distinct == len(values) ** 2
