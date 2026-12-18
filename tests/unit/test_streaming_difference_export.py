from __future__ import annotations

import json
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import etl_framework.repository.models  # noqa: F401
from api.schemas import JobDefinition, RunSettings, SQLCompareRequest
from api.services.compare_service import CompareService
from api.services.difference_export import (
    DifferenceWriter,
    _rebuild_job_rows,
    _write_sql_compare,
    _write_tabular_differences,
)
from etl_framework.reconciliation.pass_rules import ActiveRule, ActiveRules, PassRuleDefinition, use_pass_rules
from etl_framework.repository.database import Base
from etl_framework.repository.repository import ConfigRepository


class _StreamingDB:
    def __init__(self, frame: pd.DataFrame, name: str = "dev") -> None:
        self.frame = frame
        self.full_reads = 0
        self.batch_reads = 0
        self.disposed = False
        self._env = SimpleNamespace(name=name)

    def execute_query(self, query, params=None):
        self.full_reads += 1
        return self.frame.copy()

    def iter_query_batches(self, query, params=None, *, batch_size):
        self.batch_reads += 1
        for start in range(0, max(1, len(self.frame)), batch_size):
            yield self.frame.iloc[start:start + batch_size].reset_index(drop=True)

    def dispose(self):
        self.disposed = True


def _session():
    bind = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind)
    return Session(bind)


def _pair():
    n = 100
    src = pd.DataFrame({
        "id": list(range(n)),
        "amount": [float(i) for i in range(n)],
        "name": [f"name_{i}" for i in range(n)],
    })
    tgt = src.copy()
    tgt.loc[:59, "amount"] = tgt.loc[:59, "amount"] + 1.0
    tgt.loc[10:24, "name"] = "changed"
    tgt = tgt.drop(index=[95, 96]).reset_index(drop=True)
    extra = pd.DataFrame({"id": [998, 999], "amount": [1.0, 2.0], "name": ["x", "y"]})
    tgt = pd.concat([tgt, extra], ignore_index=True)
    return src, tgt


def _norm_rows(path):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return sorted(
        (r["mismatch_type"], r["column_name"].lower(), r["key_values"], r["source_value"], r["target_value"])
        for r in rows
    )


def test_sql_compare_export_streams_without_loading_full_frames(tmp_path, monkeypatch):
    src, tgt = _pair()
    dbs = []

    class FakeDBEngine(_StreamingDB):
        def __init__(self, config):
            frame = src.rename(columns=str.upper) if config.db_host == "a" else tgt
            super().__init__(frame, config.db_host)
            dbs.append(self)

    monkeypatch.setattr("etl_framework.db.engine.DBEngine", FakeDBEngine)
    monkeypatch.setattr(CompareService, "_load_sql_frames", lambda *a, **k: pytest.fail("should stream instead"))

    with _session() as db:
        repo = ConfigRepository(db)
        cfg_a = repo.create("a", "a", {"db_type": "postgresql", "db_host": "a", "db_port": 1, "db_name": "d", "db_user": "u", "db_password": "p"}).id
        cfg_b = repo.create("b", "b", {"db_type": "postgresql", "db_host": "b", "db_port": 1, "db_name": "d", "db_user": "u", "db_password": "p"}).id

        baseline = tmp_path / "baseline.jsonl"
        with DifferenceWriter(baseline, "json") as w:
            _write_tabular_differences(
                src, tgt, key_columns=["id"], exclude_columns=[],
                options=SimpleNamespace(float_tolerance=1e-9, null_equals_null=True, column_tolerances={}, datetime_tolerance_seconds=0.0),
                test_name="file_a", writer=w,
            )

        for adv in (
            {"reconciliation_strategy": "streaming", "mismatch_row_limit": 5, "stream_batch_size": 1000},
            {"reconciliation_strategy": "in_memory", "auto_stream_rows": 10, "mismatch_row_limit": 5, "stream_batch_size": 1000},
        ):
            dbs.clear()
            out = tmp_path / f"stream_{adv['reconciliation_strategy']}.jsonl"
            req = SQLCompareRequest(
                config_id_a=cfg_a, config_id_b=cfg_b,
                query_a="SELECT 1", query_b="SELECT 2",
                key_columns=["id"], advanced=adv,
            )
            with DifferenceWriter(out, "json") as w:
                _write_sql_compare(db, req.model_dump(), w)

            assert _norm_rows(out) == _norm_rows(baseline)
            assert all(d.full_reads == 0 and d.batch_reads == 1 and d.disposed for d in dbs)


def test_reconciliation_run_export_streams_on_disk_and_respects_pass_rules(tmp_path):
    src, tgt = _pair()
    src_db = _StreamingDB(src, "src")
    tgt_db = _StreamingDB(tgt, "tgt")
    rules = ActiveRules((
        ActiveRule("IgnoreName", PassRuleDefinition.model_validate({
            "scope": "value", "columns": ["name"], "check": {"type": "always"},
        })),
    ))
    job = JobDefinition(name="orders", query="SELECT * FROM t", key_columns=["id"])
    settings = RunSettings(reconciliation_strategy="streaming", mismatch_row_limit=5, stream_batch_size=1000)

    class FakeExecutor:
        def _build_engines(self, _job):
            return src_db, tgt_db

    out = tmp_path / "recon_stream.jsonl"
    with _session() as db, use_pass_rules(rules), DifferenceWriter(out, "json") as w:
        _rebuild_job_rows(db, job, None, FakeExecutor(), settings, {}, w)

    assert src_db.full_reads == 0 and tgt_db.full_reads == 0
    assert src_db.batch_reads == 1 and tgt_db.batch_reads == 1
    rows = _norm_rows(out)
    # 60 amount diffs (rows 0..59) + 2 missing_in_target (95,96) + 2 missing_in_source (998,999); name diffs suppressed by rule
    assert len(rows) == 64
    assert all(r[1] != "name" for r in rows)
