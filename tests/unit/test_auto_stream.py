"""In-memory jobs that turn out large finish on disk with the same result."""
from __future__ import annotations

import datetime as dt
import logging
from decimal import Decimal
from types import SimpleNamespace

import duckdb
import numpy as np
import pandas as pd
import pytest

from etl_framework.exceptions import CompareRowLimitExceeded, SchemaValidationError
from etl_framework.reconciliation import engine as engine_module
from etl_framework.reconciliation.backends import PandasBackend, PolarsBackend
from etl_framework.reconciliation.backends.sampling_backend import SamplingBackend
from etl_framework.reconciliation.engine import ReconciliationEngine
from etl_framework.reconciliation.large_table import LargeTableReconciler
from etl_framework.reconciliation.pass_rules import ActiveRule, ActiveRules, PassRuleDefinition
from etl_framework.reconciliation.read_ahead import ReadAhead
from etl_framework.runner.state import TestStatus


class Database:
    """Reads in batches from a cursor, like DBEngine."""

    def __init__(self, frame: pd.DataFrame, name: str = "dev") -> None:
        self.frame = frame
        self.reads = 0
        self.rows_sent = 0
        self.open = 0
        self._env = SimpleNamespace(name=name)

    def execute_query(self, query, params=None):
        self.reads += 1
        self.rows_sent += len(self.frame)
        return self.frame.copy()

    def iter_query_batches(self, query, params=None, *, batch_size):
        self.reads += 1
        self.open += 1
        try:
            for start in range(0, max(1, len(self.frame)), batch_size):
                batch = self.frame.iloc[start:start + batch_size].reset_index(drop=True)
                self.rows_sent += len(batch)
                yield batch
        finally:
            self.open -= 1


class LoadedFile:
    """A source that is already in memory, like FrameEngine."""

    def __init__(self, frame: pd.DataFrame, name: str = "file") -> None:
        self.frame = frame
        self._env = SimpleNamespace(name=name)

    def execute_query(self, query, params=None):
        return self.frame


def run(source, target, *, limit, engine=Database, batch=40, keys=("id",), backend=True, **options):
    keys = list(keys)
    chosen = PandasBackend(
        keys, **{k: v for k, v in options.items() if k in (
            "float_tolerance", "null_equals_null", "mismatch_row_limit", "column_tolerances", "datetime_tolerance_seconds",
        )},
    ) if backend is True else backend
    source_engine, target_engine = engine if isinstance(engine, tuple) else (engine, engine)
    return ReconciliationEngine(
        source_engine(source), target_engine(target), keys, backend=chosen, auto_stream_rows=limit, stream_batch_size=batch, **options,
    ).reconcile("SELECT * FROM t", "job")


def outcome(result):
    def plain(value):
        if value is None or value is pd.NaT or (isinstance(value, float) and np.isnan(value)):
            return None
        if isinstance(value, (int, float, np.number)) and not isinstance(value, bool):
            return round(float(value), 6)
        return str(value).removesuffix("+00:00").removesuffix(" 00:00:00")  # a date may come back with a time

    summary = {k: v for k, v in result.mismatch_summary.items() if k != "execution"}
    records = sorted(
        (m.mismatch_type, str(m.column_name), str([(k, plain(v)) for k, v in m.key_values.items()]),
         str(plain(m.source_value)), str(plain(m.target_value)))
        for m in result.mismatches
    )
    return (
        result.status, result.source_row_count, result.target_row_count, result.matched_count,
        result.missing_in_target_count, result.missing_in_source_count, result.value_mismatch_count,
        result.schema_diff, summary, records,
    )


def assert_same(source, target, **options):
    """Compared in memory, and after the switch, for two databases and for a file with a database."""
    in_memory = run(source, target, limit=0, **options)
    assert "execution" not in in_memory.mismatch_summary
    for engine in (Database, (LoadedFile, Database)):
        switched = run(source, target, limit=10, engine=engine, **options)
        assert switched.mismatch_summary["execution"] == {
            "strategy": "streaming", "automatic": True, "reason": "more than 10 rows",
        }
        assert outcome(switched) == outcome(in_memory)
    below = run(source, target, limit=10_000, **options)
    assert "execution" not in below.mismatch_summary
    assert outcome(below) == outcome(in_memory)
    return in_memory


N = 200


def wide(seed=3):
    rng = np.random.default_rng(seed)
    source = pd.DataFrame({
        "id": np.arange(N),
        "amount": rng.normal(1000, 250, N).round(4),
        "qty": rng.integers(0, 50, N),
        "name": [f"name-{i}" for i in range(N)],
        "ts": pd.Timestamp("2026-01-01") + pd.to_timedelta(rng.integers(0, 10_000_000, N), unit="s"),
        "flag": rng.integers(0, 2, N).astype(bool),
    })
    source.loc[rng.choice(N, 20, replace=False), "name"] = None
    source.loc[rng.choice(N, 20, replace=False), "amount"] = None
    target = source.copy()
    target.loc[3:8, "amount"] += 0.5
    target.loc[9:12, "name"] = "other"
    target.loc[13:15, "ts"] += pd.Timedelta(seconds=1)
    target.loc[16, "flag"] = not target.loc[16, "flag"]
    target.loc[17:19, "qty"] += 1
    target = target.drop(index=[30, 31]).reset_index(drop=True)
    extra = source.head(3).assign(id=[9001, 9002, 9003])
    return source, pd.concat([target, extra], ignore_index=True)


def test_same_result_for_every_kind_of_column():
    result = assert_same(*wide())
    assert result.value_mismatch_count >= 15 and result.missing_in_source_count == 3


@pytest.mark.parametrize("options", [
    {"null_equals_null": False},
    {"float_tolerance": 1.0},
    {"column_tolerances": {"amount": 0.6}},
    {"datetime_tolerance_seconds": 5.0},
    {"exclude_columns": ["name", "ts"]},
    {"keys": ("id", "qty")},
    {"case_insensitive_columns": ["name"], "whitespace_normalize_columns": ["name"]},
    {"change_tracking_column": "ts", "since": dt.datetime(2026, 2, 1)},
    {"chunk_size": 30},
], ids=lambda o: next(iter(o)))
def test_same_result_with_options(options):
    assert_same(*wide(), **options)


def test_a_tolerance_applies_to_whole_numbers_as_in_memory():
    source, target = wide()
    assert assert_same(source, target, float_tolerance=1.0).mismatch_summary["by_column"].get("qty") is None
    no_extra = target[target["id"] < N]
    assert assert_same(source, no_extra, float_tolerance=1.0).mismatch_summary["by_column"]["qty"] == 3


def test_same_counts_without_a_backend():
    source, target = wide()
    in_memory, switched = (run(source, target, limit=limit, backend=None) for limit in (0, 10))
    assert outcome(switched)[:-1] == outcome(in_memory)[:-1]


def test_blank_keys_pair_with_each_other():
    source = pd.DataFrame({"id": [*map(str, range(N - 1)), None], "v": range(N)})
    target = source.assign(v=[*range(N - 1), -1])
    result = assert_same(source, target)
    assert (result.matched_count, result.value_mismatch_count) == (N, 1)
    # A blank key next to a number key, where pandas stores numbers with blanks as floats.
    assert_same(source.assign(id=[*range(N - 1), None]), target.assign(id=[*range(N - 1), None]))


def test_text_is_never_equal_to_a_number():
    source = pd.DataFrame({"id": range(N), "code": range(N)})
    result = assert_same(source, source.assign(code=source["code"].astype(str)))
    assert result.value_mismatch_count == N


def test_a_date_is_never_equal_to_a_date_with_time():
    days = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(N)]
    source = pd.DataFrame({"id": range(N), "day": days})
    result = assert_same(source, source.assign(day=pd.to_datetime(days)))
    assert result.value_mismatch_count == N
    assert assert_same(source, source.copy()).status == TestStatus.PASSED


def test_columns_without_values_in_some_batches():
    """Batches are typed one by one; a blank one must not change the column."""
    start = pd.Timestamp("2026-01-01", tz="UTC")
    late = {
        "number": [None] * 100 + list(range(100)),
        "amount": [None] * 100 + [Decimal("1.50")] * 100,
        "when": [None] * 100 + [start + pd.Timedelta(days=i) for i in range(100)],
        "text": [None] * 100 + ["5.0"] * 100,
        "flag": [None] * 100 + [True, False] * 50,
        "never": [None] * N,
    }
    source = pd.DataFrame({"id": range(N), **{k: pd.Series(v, dtype=object) for k, v in late.items()}})
    target = source.copy()
    target.loc[150, "number"] = 1
    target.loc[151, "amount"] = Decimal("1.75")
    target.loc[152, "when"] = start
    target.loc[153, "text"] = "5"
    target.loc[154, "flag"] = False
    target.loc[10, "number"] = 7
    # What a driver returns: typed batches where values exist, objects where none do.
    result = assert_same(source.infer_objects(), target.infer_objects())
    assert result.mismatch_summary["by_column"] == {"number": 2, "amount": 1, "when": 1, "text": 1, "flag": 1}


def test_mixed_values_in_one_column():
    source = pd.DataFrame({"id": range(N), "v": pd.Series([1, "a", 2.5, None] * (N // 4), dtype=object)})
    target = source.copy()
    target.loc[0, "v"] = "b"
    for engine in (Database, (LoadedFile, Database)):
        assert run(source, target, limit=10, engine=engine).value_mismatch_count == 1


def test_ids_with_many_digits_keep_every_digit():
    source = pd.DataFrame({"id": np.arange(N) + 9_007_199_254_740_993, "v": range(N)})
    result = assert_same(source, source.assign(v=[-1, *range(1, N)]))
    assert result.mismatches[0].key_values == {"id": 9_007_199_254_740_993}


def test_duplicate_keys():
    source = pd.DataFrame({"id": [i // 2 for i in range(N)], "v": range(N)})
    assert_same(source, source.copy())


def test_column_names_must_match_exactly_as_in_memory():
    source, target = wide()
    result = assert_same(source, target.rename(columns={"name": "NAME"}))
    assert result.schema_diff == {"missing_in_target": ["name"], "extra_in_target": ["NAME"]}
    with pytest.raises(KeyError):
        run(source, target, limit=10, keys=("ID",), backend=None)
    with pytest.raises(SchemaValidationError):
        run(source, target.drop(columns="name"), limit=10, schema_mismatch_policy="error")


def test_segment_values_are_kept():
    source = pd.DataFrame({"id": range(N), "region": ["eu", "us"] * (N // 2), "v": range(N)})
    target = source.assign(v=source["v"] + 1)
    switched = run(source, target, limit=10, segment_columns=["region"])
    assert {m.key_values["id"] % 2: m.segment_values["region"] for m in switched.mismatches} == {0: "eu", 1: "us"}


def test_pass_rules_give_the_same_result():
    source = pd.DataFrame({"id": [*map(str, range(N - 1)), None], "name": [f"n{i}" for i in range(N)], "v": range(N)})
    target = source.assign(name="***", v=[-1, *range(1, N)])
    rules = ActiveRules((ActiveRule("Masked", PassRuleDefinition.model_validate({
        "scope": "value", "columns": ["name"], "check": {"type": "always"},
    })),))
    in_memory = run(source, target, limit=0, pass_rules=rules)
    switched = run(source, target, limit=10, pass_rules=rules)
    assert switched.mismatch_summary["pass_rules"]["total_passed"] == N
    assert switched.mismatch_summary["execution"]["automatic"] is True
    samples = [s.mismatch_summary["pass_rules"]["rules"][0].pop("samples") for s in (in_memory, switched)]
    assert len(samples[0]) == len(samples[1])
    assert outcome(switched) == outcome(in_memory)


NO_EFFECT = ActiveRules((ActiveRule("Unused", PassRuleDefinition.model_validate({
    "scope": "value", "columns": ["absent"], "check": {"type": "both_present"},
})),))


def assert_same_with_a_rule(source, target, **options):
    """In memory and on disk, without a rule and with one that covers nothing."""
    plain = assert_same(source, target, **options)
    for limit in (0, 10):
        ruled = run(source, target, limit=limit, pass_rules=NO_EFFECT, **options)
        assert ("execution" in ruled.mismatch_summary) is bool(limit)
        assert outcome(ruled)[:8] == outcome(plain)[:8]
        assert ruled.mismatch_summary["by_column"] == plain.mismatch_summary["by_column"]
        assert outcome(ruled)[-1] == outcome(plain)[-1]
    return plain


@pytest.mark.parametrize("names", [("V", "v"), ("v", "V"), ("Id", "v")])
def test_columns_that_differ_only_by_case_are_compared_separately(names):
    source = pd.DataFrame({"id": range(N), names[0]: 1, names[1]: range(N)})
    target = source.assign(**{names[1]: [-1, *range(1, N)]})
    # The other order on the target: names decide, not positions.
    result = assert_same_with_a_rule(source, target[["id", names[1], names[0]]])
    assert result.mismatch_summary["by_column"] == {names[1]: 1}


def test_keys_that_differ_only_by_case():
    source = pd.DataFrame({"id": 1, "ID": range(N), "v": range(N)})
    result = assert_same_with_a_rule(source, source.assign(v=[-1, *range(1, N)]), keys=("id", "ID"))
    assert result.mismatches[0].key_values == {"id": 1, "ID": 0}


@pytest.mark.parametrize("power", [63, 64, 70, 126])
def test_whole_numbers_above_64_bits_keep_every_digit(power):
    """Also when only some batches hold such numbers."""
    big = [*range(N - 1), 2**power + 1]
    source = pd.DataFrame({"id": range(N), "v": pd.Series(big, dtype=object)})
    target = source.assign(v=pd.Series([*big[:-1], 2**power + 2], dtype=object))
    result = assert_same_with_a_rule(source, target)
    assert result.value_mismatch_count == 1
    for rules in (None, NO_EFFECT):
        for limit in (0, 10):
            shown = run(source, target, limit=limit, pass_rules=rules).mismatches[0]
            assert (shown.source_value, shown.target_value) == (2**power + 1, 2**power + 2)
    # A tolerance for whole numbers must not round them either.
    extra = pd.DataFrame({"id": [N], "v": [1]})
    assert_same_with_a_rule(source, pd.concat([target, extra], ignore_index=True), float_tolerance=1e-6)


def test_one_large_number_late_in_a_column():
    """DuckDB picks a type from a sample of the rows, which does not hold it."""
    count = 20_000
    values = list(range(count))
    values[7777] = 2**70 + 1
    source = pd.DataFrame({"id": range(count), "v": pd.Series(values, dtype=object)})
    values[7777] += 1
    target = source.assign(v=pd.Series(values, dtype=object))
    for rules in (None, NO_EFFECT):
        for limit in (0, 10):
            result = run(source, target, limit=limit, batch=count, pass_rules=rules)
            assert result.value_mismatch_count == 1
            assert ("execution" in result.mismatch_summary) is bool(limit)


def test_numbers_too_big_for_any_number_type_still_differ():
    """Above 127 bits DuckDB holds them as text."""
    source = pd.DataFrame({"id": range(N), "v": pd.Series([2**130 + i for i in range(N)], dtype=object)})
    target = source.assign(v=pd.Series([2**130 - 1, *source["v"][1:]], dtype=object))
    for rules in (None, NO_EFFECT):
        for limit in (0, 10):
            assert run(source, target, limit=limit, pass_rules=rules).value_mismatch_count == 1


def test_keys_above_64_bits_stay_apart():
    source = pd.DataFrame({"id": pd.Series([2**70 + i for i in range(N)], dtype=object), "v": range(N)})
    result = assert_same_with_a_rule(source, source.assign(v=[-1, *range(1, N)]))
    assert (result.matched_count, result.mismatches[0].key_values) == (N, {"id": 2**70})
    assert run(source, source.assign(v=-1), limit=10).mismatches[0].key_values["id"] >= 2**70


def test_equal_infinities_match():
    inf = float("inf")
    source = pd.DataFrame({"id": range(N), "v": [inf, -inf, inf, 1.0] * (N // 4)})
    assert assert_same_with_a_rule(source, source.copy()).status == TestStatus.PASSED
    target = source.copy()
    target.loc[[0, 3], "v"] = [-inf, inf]
    assert assert_same_with_a_rule(source, target, float_tolerance=5.0).value_mismatch_count == 2


def test_a_rule_does_not_change_the_tolerance_for_whole_numbers():
    source, target = wide()
    result = assert_same_with_a_rule(source, target, float_tolerance=1.0)
    assert "qty" not in result.mismatch_summary["by_column"]
    no_extra = target[target["id"] < N].reset_index(drop=True)
    assert assert_same_with_a_rule(source, no_extra, float_tolerance=1.0).mismatch_summary["by_column"]["qty"] == 3


def test_segments_with_a_key_rule():
    source = pd.DataFrame({"id": [f"{i:05d}" for i in range(N)], "region": ["eu", "us"] * (N // 2), "v": range(N)})
    target = source.assign(id=[str(i) for i in range(N)], v=source["v"] + 1)
    target.loc[3, ["id", "region"]] = ["9003", "apac"]
    rules = ActiveRules((ActiveRule("Keys", PassRuleDefinition.model_validate({
        "scope": "key", "check": {"type": "same_text", "strip_leading_zeros": True},
    })),))
    for segments in (["region"], ["region", "id"]):
        for limit in (0, 10):
            result = run(source, target, limit=limit, segment_columns=segments, pass_rules=rules)
            assert len(result.mismatches) == N + 1
            for m in result.mismatches:
                key = int(m.key_values["id"])
                expected = "apac" if key == 9003 else ["eu", "us"][key % 2]
                assert m.segment_values["region"] == expected
                assert list(m.segment_values) == segments
        streamed = ReconciliationEngine(
            Database(source), Database(target), ["id"], strategy="streaming", segment_columns=segments, pass_rules=rules,
        ).reconcile("SELECT * FROM t", "job")
        assert all(m.segment_values for m in streamed.mismatches)


# ----------------------------------------------------------------------
# When it switches
# ----------------------------------------------------------------------

def test_a_large_result_is_read_once_and_never_whole():
    source, target = wide()
    databases = []

    def database(frame):
        databases.append(Database(frame))
        return databases[-1]

    run(source, target, limit=10, engine=database)
    assert [(d.reads, d.rows_sent, d.open) for d in databases] == [(1, N, 0), (1, N + 1, 0)]


def test_only_the_second_side_is_large():
    source, target = wide()
    result = run(source.head(5), target, limit=50)
    assert result.mismatch_summary["execution"]["reason"] == "more than 50 rows"
    assert (result.source_row_count, result.target_row_count) == (5, N + 1)


def test_wide_rows_switch_below_the_row_limit(monkeypatch):
    monkeypatch.setattr(engine_module, "default_byte_limit", lambda: 2**20)
    source = pd.DataFrame({"id": range(N), "v": ["x" * 20_000] * N})
    result = run(source, source.copy(), limit=1_000_000)
    assert result.mismatch_summary["execution"]["reason"] == "more than 1 MB of data"
    assert result.status == TestStatus.PASSED


def test_explicit_choices_stay_in_memory(monkeypatch):
    monkeypatch.setattr(LargeTableReconciler, "reconcile", lambda *a, **k: pytest.fail("compared on disk"))
    source, target = wide()
    run(source, target, limit=0)
    run(source, target, limit=10, backend=PolarsBackend(["id"]))
    loaded = run(source, target, limit=10, engine=LoadedFile)  # already in memory: disk would not save any
    assert "execution" not in loaded.mismatch_summary
    run(source, target, limit=10, backend=SamplingBackend(PandasBackend(["id"]), sample_frac=0.5))


def test_row_guard_still_stops_the_job():
    source, target = wide()
    with pytest.raises(CompareRowLimitExceeded) as caught:
        run(source, target, limit=10, max_compare_rows=100)
    assert str(2 * N + 1) in str(caught.value)


def test_falls_back_to_memory_when_the_disk_comparison_fails(monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise duckdb.ConversionException("cannot convert")

    monkeypatch.setattr(LargeTableReconciler, "_compare", broken)
    source, target = wide()
    with caplog.at_level(logging.WARNING):
        result = run(source, target, limit=10)
    assert "cannot convert" in caplog.text
    assert outcome(result) == outcome(run(source, target, limit=0))


def test_an_error_while_reading_closes_the_query():
    class Failing(Database):
        def iter_query_batches(self, query, params=None, *, batch_size):
            self.open += 1
            try:
                yield self.frame.head(5)
                raise ConnectionError("lost")
            finally:
                self.open -= 1

    source, target = Database(wide()[0]), Failing(wide()[1])
    with pytest.raises(ConnectionError):
        ReconciliationEngine(source, target, ["id"], auto_stream_rows=10, stream_batch_size=40).reconcile("q", "job")
    assert (source.open, target.open) == (0, 0)


def test_read_ahead_of_an_empty_result_keeps_the_columns():
    empty = pd.DataFrame({"id": pd.Series([], dtype="int64"), "v": pd.Series([], dtype=object)})
    with ReadAhead(Database(empty), "q", None, batch_rows=10, max_rows=10, max_bytes=2**30) as side:
        assert side.why_large() is None
        assert list(side.frame().columns) == ["id", "v"]


# ----------------------------------------------------------------------
# Run settings and SQL Compare
# ----------------------------------------------------------------------

@pytest.fixture()
def session():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    import etl_framework.repository.models  # noqa: F401
    from etl_framework.repository.database import Base

    bind = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind)
    with Session(bind) as db:
        yield db


def executor(db, **settings):
    from api.schemas import RunSettings
    from api.services.run_executor import RunExecutor

    return RunExecutor(
        db=db, run_id="run-1", source_env="dev", target_env="qa", job_sequence=[],
        run_settings=RunSettings(use_live_connections=True, **settings), config_snapshot={},
    )


@pytest.mark.parametrize("settings,switched", [
    ({"auto_stream_rows": 10}, True), ({}, False), ({"auto_stream_rows": 0}, False),
    ({"auto_stream_rows": 10, "comparison_backend": "polars"}, False),
])
def test_run_setting_reaches_a_database_job(session, settings, switched):
    from api.schemas import JobDefinition

    source, target = wide()
    job = JobDefinition(name="orders", query="SELECT * FROM t", key_columns=["id"])
    result = executor(session, **settings)._run_reconciliation_job(
        job, Database(source), Database(target), query=job.query, params=None, chunk_size=0, use_hash_precheck=False,
    )
    assert ("execution" in result.mismatch_summary) is switched
    assert result.missing_in_source_count == 3


@pytest.fixture()
def sql_request(session, monkeypatch):
    """A SQL compare of two databases that spell column names differently."""
    from api.schemas import SQLCompareRequest
    from etl_framework.repository.repository import ConfigRepository

    source, target = wide()
    databases = []

    class Connection(Database):
        disposed = False

        def __init__(self, config):
            frame = source.rename(columns=str.upper) if config.db_host == "a" else target
            super().__init__(frame, config.db_host)
            databases.append(self)

        def dispose(self):
            self.disposed = True

    monkeypatch.setattr("etl_framework.db.engine.DBEngine", Connection)
    ids = [ConfigRepository(session).create(host, host, {
        "db_type": "postgresql", "db_host": host, "db_port": 1, "db_name": "d", "db_user": "u", "db_password": "p",
    }).id for host in ("a", "b")]

    def build(**advanced):
        return SQLCompareRequest(
            config_id_a=ids[0], config_id_b=ids[1], query_a="SELECT 1", query_b="SELECT 2", key_columns=["id"],
            advanced={"stream_batch_size": 1000, **advanced},
        )
    build.databases = databases
    return build


def sql_compare(session, request):
    from api.services.compare_service import CompareService
    from etl_framework.repository.repository import ConfigRepository

    return CompareService(session, ConfigRepository(session)).compare_sql(request)


def test_sql_compare_switches_with_the_same_result(session, sql_request):
    in_memory = sql_compare(session, sql_request(auto_stream_rows=0))
    below = sql_compare(session, sql_request())
    sql_request.databases.clear()
    switched = sql_compare(session, sql_request(auto_stream_rows=10))
    assert switched.mismatch_summary["execution"]["reason"] == "more than 10 rows"
    assert "execution" not in below.mismatch_summary
    assert outcome(below) == outcome(in_memory)
    assert outcome(switched)[:8] == outcome(in_memory)[:8]
    assert [(d.reads, d.open, d.disposed) for d in sql_request.databases] == [(1, 0, True)] * 2


def test_sql_compare_without_keys_stays_in_memory(session, sql_request):
    request = sql_request(auto_stream_rows=10).model_copy(update={"key_columns": []})
    assert "execution" not in sql_compare(session, request).mismatch_summary


def test_sql_compare_falls_back_to_memory(session, sql_request, monkeypatch):
    def broken(*args, **kwargs):
        raise duckdb.ConversionException("cannot convert")

    monkeypatch.setattr(LargeTableReconciler, "_compare", broken)
    result = sql_compare(session, sql_request(auto_stream_rows=10))
    assert "execution" not in result.mismatch_summary and result.missing_in_source_count == 3


def test_saved_sql_compare_uses_the_run_settings_it_does_not_set(session, sql_request):
    run_wide = executor(session, auto_stream_rows=50, duckdb_memory_limit="2GB")
    plain = run_wide._with_run_strategy(sql_request()).advanced
    assert (plain.auto_stream_rows, plain.duckdb_memory_limit) == (50, "2GB")
    own = run_wide._with_run_strategy(sql_request(auto_stream_rows=0)).advanced
    assert (own.auto_stream_rows, own.duckdb_memory_limit) == (0, "2GB")
    pushed = executor(session, reconciliation_strategy="auto")._with_run_strategy(sql_request()).advanced
    assert pushed.reconciliation_strategy == "auto"


def test_setting_is_checked():
    from pydantic import ValidationError

    from api.schemas import AdvancedCompareOptions, RunSettings

    for model in (RunSettings, AdvancedCompareOptions):
        assert model().auto_stream_rows == 1_000_000
        with pytest.raises(ValidationError):
            model(auto_stream_rows=-1)


def test_polars_with_pass_rules_switches_to_disk(session, sql_request):
    from etl_framework.reconciliation.pass_rules import use_pass_rules

    source, target = wide()
    rules = ActiveRules((ActiveRule("IgnoreName", PassRuleDefinition.model_validate({
        "scope": "value", "columns": ["name"], "check": {"type": "always"},
    })),))

    in_memory = run(source, target, limit=0, backend=PolarsBackend(["id"]), pass_rules=rules)
    switched = run(source, target, limit=10, backend=PolarsBackend(["id"]), pass_rules=rules)
    assert switched.mismatch_summary["execution"]["automatic"] is True
    assert outcome(switched)[:8] == outcome(in_memory)[:8]

    with use_pass_rules(rules):
        sql_mem = sql_compare(session, sql_request(comparison_backend="polars", auto_stream_rows=0))
        sql_disk = sql_compare(session, sql_request(comparison_backend="polars", auto_stream_rows=10))
    assert "execution" not in sql_mem.mismatch_summary
    assert sql_disk.mismatch_summary["execution"]["automatic"] is True
    assert outcome(sql_disk)[:8] == outcome(sql_mem)[:8]

