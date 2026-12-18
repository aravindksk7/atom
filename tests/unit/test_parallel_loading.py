from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool, StaticPool

import etl_framework.repository.models  # noqa: F401
from api.schemas import SQLCompareRequest
from api.services.compare_service import CompareService
from etl_framework.reconciliation.engine import ReconciliationEngine
from etl_framework.repository.database import Base
from etl_framework.repository.repository import ConfigRepository


class _SlowDB:
    def __init__(self, frame: pd.DataFrame, delay: float = 0.2, batches: int = 1, name: str = "db") -> None:
        self.frame = frame
        self.delay = delay
        self.batches = batches
        self.reads = 0
        self.open = 0
        self.disposed = False
        self._env = SimpleNamespace(name=name)

    def execute_query(self, query, params=None):
        self.reads += 1
        time.sleep(self.delay)
        return self.frame.copy()

    def iter_query_batches(self, query, params=None, *, batch_size):
        self.reads += 1
        self.open += 1
        try:
            step = max(1, (len(self.frame) + self.batches - 1) // self.batches)
            for start in range(0, max(1, len(self.frame)), step):
                time.sleep(self.delay)
                yield self.frame.iloc[start:start + step].reset_index(drop=True)
        finally:
            self.open -= 1

    def dispose(self):
        self.disposed = True


def test_parallel_read_ahead_runs_concurrently():
    df = pd.DataFrame({"id": [1, 2, 3], "v": [10, 20, 30]})
    src = _SlowDB(df, delay=0.25, name="src")
    tgt = _SlowDB(df, delay=0.25, name="tgt")

    t0 = time.monotonic()
    result = ReconciliationEngine(src, tgt, ["id"], auto_stream_rows=100).reconcile("SELECT 1", "job")
    elapsed = time.monotonic() - t0

    assert result.matched_count == 3
    assert elapsed < 0.42


def test_parallel_read_ahead_aborts_sibling_early_and_reads_once():
    n = 100
    src_df = pd.DataFrame({"id": list(range(n)), "v": list(range(n))})
    tgt_df = src_df.assign(v=[v + (1 if i == 0 else 0) for i, v in enumerate(range(n))])
    src = _SlowDB(src_df, delay=0.01, batches=10, name="src")
    tgt = _SlowDB(tgt_df, delay=0.01, batches=10, name="tgt")

    result = ReconciliationEngine(src, tgt, ["id"], auto_stream_rows=5, stream_batch_size=10).reconcile("SELECT 1", "job")

    assert result.mismatch_summary["execution"]["automatic"] is True
    assert result.value_mismatch_count == 1
    assert (src.reads, src.open) == (1, 0)
    assert (tgt.reads, tgt.open) == (1, 0)


def test_can_read_in_parallel_respects_shared_pool_size():
    from etl_framework.reconciliation.read_ahead import can_read_in_parallel

    static_sa = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    e1 = SimpleNamespace(_engine=static_sa)
    e2 = SimpleNamespace(_engine=static_sa)
    assert can_read_in_parallel(e1, e2) is False

    tiny_sa = create_engine("sqlite:///:memory:", poolclass=QueuePool, pool_size=1, max_overflow=0)
    assert can_read_in_parallel(SimpleNamespace(_engine=tiny_sa), SimpleNamespace(_engine=tiny_sa)) is False

    ok_sa = create_engine("sqlite:///:memory:", poolclass=QueuePool, pool_size=2, max_overflow=0)
    assert can_read_in_parallel(SimpleNamespace(_engine=ok_sa), SimpleNamespace(_engine=ok_sa)) is True

    other_sa = create_engine("sqlite:///:memory:", poolclass=QueuePool, pool_size=1, max_overflow=0)
    assert can_read_in_parallel(SimpleNamespace(_engine=tiny_sa), SimpleNamespace(_engine=other_sa)) is True

    static_sa.dispose()
    tiny_sa.dispose()
    ok_sa.dispose()
    other_sa.dispose()


def test_parallel_load_sql_frames_runs_concurrently(monkeypatch):
    df = pd.DataFrame({"id": [1, 2], "v": ["a", "b"]})

    class FakeDB(_SlowDB):
        def __init__(self, config):
            super().__init__(df, delay=0.25, name=config.db_host)

    monkeypatch.setattr("etl_framework.db.engine.DBEngine", FakeDB)
    bind = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind)
    with Session(bind) as db:
        repo = ConfigRepository(db)
        cfg_a = repo.create("a", "a", {"db_type": "postgresql", "db_host": "a", "db_port": 1, "db_name": "d", "db_user": "u", "db_password": "p"}).id
        cfg_b = repo.create("b", "b", {"db_type": "postgresql", "db_host": "b", "db_port": 1, "db_name": "d", "db_user": "u", "db_password": "p"}).id
        req = SQLCompareRequest(config_id_a=cfg_a, config_id_b=cfg_b, query_a="SELECT 1", query_b="SELECT 2", key_columns=["id"])

        t0 = time.monotonic()
        a, b = CompareService(db, repo)._load_sql_frames(req)
        elapsed = time.monotonic() - t0

    assert len(a) == 2 and len(b) == 2
    assert elapsed < 0.42
