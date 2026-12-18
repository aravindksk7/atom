from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import etl_framework.repository.models  # noqa: F401
from api.schemas import DQRule, JobDefinition, RunSettings
from api.services.run_executor import RunExecutor
from etl_framework.reconciliation.dq_engine import DQEngine
from etl_framework.repository.database import Base
from etl_framework.runner.state import TestStatus


def _sample_df() -> pd.DataFrame:
    return pd.DataFrame({
        "id": [1, 2, 3, 4, 4, 5],
        "num": [10.0, 20.0, -5.0, 0.0, 100.0, None],
        "dup_null": ["a", "a", None, None, "b", "c"],
        "code": ["AB-1", "AB-2", " bad ", "XY-9", None, "AB-3"],
        "iso_dt": ["2026-01-01", "2026-02-01", "2026-05-01", "2026-03-01", None, "2026-04-01"],
        "us_dt": ["01/15/2026", "02/20/2026", "12/31/2026", "03/01/2026", None, "04/05/2026"],
        "tag": ["cat", "dog", "bird", "fish", "cat", "bad"],
        "outlier": [10.0, 10.1, 9.9, 10.2, 9.8, 100.0],
    })


def _compare_violations(v_pd, v_dk):
    def key(v):
        val = round(v.actual_value, 6) if isinstance(v.actual_value, float) else v.actual_value
        return (v.rule_type, v.column, val)

    return [key(v) for v in v_pd] == [key(v) for v in v_dk]


@pytest.mark.parametrize("rule", [
    DQRule(type="not_null", column="num"),
    DQRule(type="unique", column="dup_null"),
    DQRule(type="unique", column="id"),
    DQRule(type="row_count_min", min_value=10),
    DQRule(type="row_count_max", max_value=3),
    DQRule(type="row_count_between", min_value=10, max_value=20),
    DQRule(type="completeness_ratio", column="num", min_value=0.9),
    DQRule(type="distinct_count_between", column="dup_null", min_value=10, max_value=20),
    DQRule(type="column_mean_between", column="num", min_value=0, max_value=5),
    DQRule(type="column_sum_between", column="num", min_value=0, max_value=50),
    DQRule(type="column_std_dev_between", column="num", min_value=0, max_value=5),
    DQRule(type="column_percentile", column="num", percentile=50, min_value=0, max_value=5),
    DQRule(type="positive_values", column="num"),
    DQRule(type="negative_values", column="num"),
    DQRule(type="column_value_between", column="num", min_value=0, max_value=50),
    DQRule(type="column_max_length", column="code", max_value=4),
    DQRule(type="column_min_length", column="code", min_value=5),
    DQRule(type="value_in_set", column="tag", values=["cat", "dog"]),
    DQRule(type="value_not_in_set", column="tag", values=["bad"]),
    DQRule(type="column_contains", column="code", pattern="AB"),
    DQRule(type="no_whitespace", column="code"),
    DQRule(type="match_regex", column="code", pattern=r"AB-\d+"),
    DQRule(type="match_regex", column="code", pattern=r"(?=AB)AB-\d+"),  # Python lookahead fallback
    DQRule(type="date_range", column="iso_dt", min_date="2026-01-15", max_date="2026-04-15"),
    DQRule(type="date_range", column="us_dt", min_date="2026-02-01", max_date="2026-05-01"),  # non-ISO fallback
    DQRule(type="outlier_zscore", column="outlier", threshold=1.5),
], ids=lambda r: f"{r.type}_{r.column or 'table'}_{r.pattern or ''}")
def test_dq_duckdb_matches_pandas_parity(rule):
    df = _sample_df()
    dq = DQEngine()
    expected = dq.evaluate(df, [rule])
    con = duckdb.connect()
    try:
        con.register("src", df)
        actual = dq.evaluate_duckdb(con, "src", [rule])
    finally:
        con.close()
    assert _compare_violations(expected, actual), f"pandas={expected} duckdb={actual}"


def test_run_executor_streaming_dq_rules_never_calls_execute_query():
    df = pd.DataFrame({
        "id": [1, 2, 2, 3],
        "amount": [10.0, None, 20.0, 30.0],
    })

    class StreamingDB:
        def __init__(self, frame, name):
            self.frame = frame
            self.full_reads = 0
            self.batch_reads = 0
            self._env = SimpleNamespace(name=name)

        def execute_query(self, query, params=None):
            self.full_reads += 1
            return self.frame.copy()

        def iter_query_batches(self, query, params=None, *, batch_size):
            self.batch_reads += 1
            yield self.frame.copy()

    src_db = StreamingDB(df, "src")
    tgt_db = StreamingDB(df, "tgt")
    job = JobDefinition(
        name="dq_stream",
        query="SELECT * FROM t",
        key_columns=["id"],
        rules=[
            DQRule(type="not_null", column="amount", severity="error"),
            DQRule(type="unique", column="id", severity="error"),
            DQRule(type="column_mean_between", column="amount", min_value=0, max_value=10, severity="warn"),
        ],
    )

    bind = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind)
    with Session(bind) as db:
        executor = RunExecutor(
            db=db, run_id="r-dq", source_env="src", target_env="tgt",
            job_sequence=[], run_settings=RunSettings(use_live_connections=True, reconciliation_strategy="streaming"),
            config_snapshot={},
        )
        result = executor._run_reconciliation_job(
            job, src_db, tgt_db, query=job.query, params=None, chunk_size=0, use_hash_precheck=False,
        )

    assert src_db.full_reads == 0
    assert src_db.batch_reads == 1
    assert result.status == TestStatus.FAILED
    dq_types = {m.key_values["dq_rule"] for m in result.mismatches if m.mismatch_type == "dq_violation"}
    assert dq_types == {"not_null", "unique", "column_mean_between"}
