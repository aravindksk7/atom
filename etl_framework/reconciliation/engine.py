from __future__ import annotations

import dataclasses
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import duckdb
import numpy as np
import pandas as pd

from etl_framework.exceptions import CompareRowLimitExceeded, SchemaValidationError
from etl_framework.reconciliation.backends.base import ComparisonBackend
from etl_framework.reconciliation.backends.pandas_backend import PandasBackend
from etl_framework.reconciliation.compare_utils import lookup_key, normalize_string_columns
from etl_framework.reconciliation.chunker import build_hash_query, hashes_match, load_in_chunks
from etl_framework.reconciliation.large_table import STRATEGIES, LargeTableReconciler
from etl_framework.reconciliation.models import MismatchRecord, ReconciliationResult
from etl_framework.reconciliation.normalizer import TypeNormalizer
from etl_framework.reconciliation.pass_rules import ActiveRules, current_pass_rules
from etl_framework.reconciliation.pushdown_sql import engine_dialect
from etl_framework.reconciliation.read_ahead import (
    ReadAhead, can_read_in_parallel, default_batch_rows, default_byte_limit, probe_pair, read_pair,
)
from etl_framework.runner.state import TestStatus
from etl_framework.utils.tracing import span as _span

logger = logging.getLogger("etl_framework.reconciliation.engine")


def _column_key(column: object) -> str:
    return "".join(ch for ch in str(column).lower() if ch.isalnum())


class ReconciliationEngine:
    def __init__(
        self,
        source_engine,
        target_engine,
        key_columns: list[str],
        exclude_columns: list[str] | None = None,
        float_tolerance: float = 1e-9,
        mismatch_row_limit: int = 1000,
        schema_mismatch_policy: str = "warn",   # "warn" | "error"
        null_equals_null: bool = True,
        chunk_size: int = 0,
        use_hash_precheck: bool = True,
        backend: ComparisonBackend | None = None,
        column_tolerances: dict[str, float] | None = None,
        datetime_tolerance_seconds: float = 0.0,
        case_insensitive_columns: list[str] | None = None,
        whitespace_normalize_columns: list[str] | None = None,
        change_tracking_column: str | None = None,
        since: datetime | None = None,
        parallel_columns: bool = False,
        parallel_workers: int = 4,
        segment_columns: list[str] | None = None,
        max_compare_rows: int = 0,
        strategy: str = "in_memory",            # "in_memory" | "streaming" | "pushdown" | "auto"
        pushdown_buckets: int = 16384,
        stream_batch_size: int = 100_000,
        duckdb_memory_limit: str | None = None,
        spill_dir: str | None = None,
        pass_rules: ActiveRules | None = None,  # None: the rules active in this context
        auto_stream_rows: int = 0,              # in_memory only: above this, compare on disk; 0 = never
        on_source_staged=None,                  # optional callback(con, rel, names, changed) for streaming DQ
    ):
        if strategy not in STRATEGIES:
            raise ValueError(f"strategy must be one of {STRATEGIES}, got {strategy!r}")
        self._source_engine = source_engine
        self._target_engine = target_engine
        self._key_columns = key_columns
        self._exclude_columns = set(exclude_columns or [])
        self._exclude_column_keys = {_column_key(col) for col in self._exclude_columns}
        self._float_tolerance = float_tolerance
        self._mismatch_row_limit = mismatch_row_limit
        self._schema_mismatch_policy = schema_mismatch_policy
        self._null_equals_null = null_equals_null
        self._chunk_size = chunk_size
        self._use_hash_precheck = use_hash_precheck
        self._backend = backend
        self._column_tolerances: dict[str, float] = column_tolerances or {}
        self._datetime_tolerance = timedelta(seconds=datetime_tolerance_seconds)
        self._normalizer = TypeNormalizer()
        self._case_insensitive_columns: frozenset[str] = frozenset(case_insensitive_columns or [])
        self._whitespace_normalize_columns: frozenset[str] = frozenset(whitespace_normalize_columns or [])
        self._change_tracking_column: str | None = change_tracking_column
        self._since: datetime | None = since
        self._parallel_columns: bool = parallel_columns
        self._parallel_workers: int = parallel_workers
        self._segment_columns: list[str] = segment_columns or []
        self._max_compare_rows = max_compare_rows
        self._strategy = strategy
        self._pushdown_buckets = max(1, int(pushdown_buckets))
        self._stream_batch_size = max(1, int(stream_batch_size))
        self._duckdb_memory_limit = duckdb_memory_limit or None
        self._spill_dir = spill_dir or None
        self._pass_rules = current_pass_rules() if pass_rules is None else pass_rules
        self._auto_stream_rows = max(0, int(auto_stream_rows))
        self._on_source_staged = on_source_staged
        # The source as delivered, for rules on its values. Kept only for a
        # caller that has such rules, and only when it was loaded whole.
        self.last_source_frame: pd.DataFrame | None = None
        from etl_framework.reconciliation.backends.sampling_backend import SamplingBackend

        # Polars (without pass rules) and sampling are explicit choices with their
        # own results. Pass rules replace Polars with DuckDB anyway, so they may
        # switch to disk too. Two already-loaded sources stay in memory.
        self._may_switch = bool(
            self._auto_stream_rows and key_columns and strategy == "in_memory"
            and not isinstance(backend, SamplingBackend)
            and (backend is None or isinstance(backend, PandasBackend) or bool(self._pass_rules))
            and any(hasattr(e, "iter_query_batches") for e in (source_engine, target_engine))
        )
        if self._pass_rules:
            from etl_framework.reconciliation.rule_backend import rule_backend_for

            self._backend = rule_backend_for(self, self._pass_rules, sample_from=backend)
            # The pre-check skips the comparison, and with it the rules.
            self._use_hash_precheck = False

    def reconcile(
        self,
        query: str,
        query_name: str,
        params: dict | None = None,
        max_duration_seconds: float | None = None,
        target_query: str | None = None,
    ) -> ReconciliationResult:
        """``target_query``, when given, runs on the target instead of ``query``
        (two databases whose SQL differs); otherwise both run ``query``."""
        target_query = target_query or query
        with _span("reconciliation.reconcile", attributes={"query_name": query_name}):
            t0 = time.monotonic()
            executed_at = datetime.now(timezone.utc)

            if self._strategy != "in_memory":
                # Large-table path: rows go to an on-disk DuckDB database instead
                # of pandas, so max_compare_rows and the pluggable backend do not
                # apply.
                result = LargeTableReconciler(self, on_source_staged=self._on_source_staged).reconcile(
                    query, query_name, params, executed_at, target_query=target_query,
                )
                result = dataclasses.replace(result, duration_seconds=time.monotonic() - t0)
                return self._apply_slo(result, max_duration_seconds)

            df_source = df_target = None
            if self._chunk_size > 0:
                # Hash pre-check: if enabled, run a lightweight hash query first;
                # if hashes match, return an early PASSED result. The query uses
                # SQL Server's CHECKSUM, so other databases skip it.
                if self._use_hash_precheck and self._hash_precheck_supported():
                    hash_q_src = build_hash_query(query, self._key_columns)
                    hash_q_tgt = build_hash_query(target_query, self._key_columns)
                    hash_src = self._normalizer.normalize(
                        self._source_engine.execute_query(hash_q_src, params)
                    )
                    hash_tgt = self._normalizer.normalize(
                        self._target_engine.execute_query(hash_q_tgt, params)
                    )
                    if hashes_match(hash_src, hash_tgt):
                        row_count = len(hash_src)
                        logger.info(
                            "Reconciliation '%s': hash pre-check matched — skipping full compare.",
                            query_name,
                        )
                        # schema validation skipped in hash pre-check; full compare catches it
                        early_result = ReconciliationResult(
                            query_name=query_name,
                            source_env=self._source_engine._env.name,
                            target_env=self._target_engine._env.name,
                            source_row_count=row_count,
                            target_row_count=row_count,
                            matched_count=row_count,
                            missing_in_target_count=0,
                            missing_in_source_count=0,
                            value_mismatch_count=0,
                            mismatches=[],
                            status=TestStatus.PASSED,
                            executed_at=executed_at,
                            duration_seconds=time.monotonic() - t0,
                        schema_diff=None,
                        mismatch_summary=self._build_mismatch_summary(0, 0, 0),
                        )
                        return self._apply_slo(early_result, max_duration_seconds)

            if self._may_switch:
                with self.read_ahead(self._source_engine, query, params) as source, \
                        self.read_ahead(self._target_engine, target_query, params) as target:
                    reason = probe_pair(
                        source, target,
                        allow_parallel=can_read_in_parallel(self._source_engine, self._target_engine),
                    )
                    if reason:
                        try:
                            result = self.reconcile_on_disk(source, target, query, query_name, params, reason)
                            result = dataclasses.replace(result, duration_seconds=time.monotonic() - t0)
                            return self._apply_slo(result, max_duration_seconds)
                        except duckdb.Error as exc:
                            logger.warning(
                                "Reconciliation '%s': comparing on disk failed (%s); reading again to compare in memory.",
                                query_name, exc,
                            )
                    else:
                        raw_source = source.frame()
                        if self._on_source_staged is not None:
                            self.last_source_frame = raw_source
                        df_source = self._normalizer.normalize(raw_source)
                        del raw_source
                        df_target = self._normalizer.normalize(target.frame())

            if df_source is None:
                def _load(engine, side_query):
                    keep = engine is self._source_engine and side_query is query and self._on_source_staged is not None
                    if self._chunk_size > 0 and not keep:
                        return load_in_chunks(
                            engine, side_query, self._key_columns, self._chunk_size, params, self._normalizer.normalize,
                        )
                    if self._chunk_size > 0:
                        raw = load_in_chunks(engine, side_query, self._key_columns, self._chunk_size, params)
                    else:
                        raw = engine.execute_query(side_query, params)
                    if keep:
                        self.last_source_frame = raw
                    return self._normalizer.normalize(raw)

                df_source, df_target = read_pair(
                    lambda: _load(self._source_engine, query),
                    lambda: _load(self._target_engine, target_query),
                    allow_parallel=can_read_in_parallel(self._source_engine, self._target_engine),
                )

            total_rows = len(df_source) + len(df_target)
            if self._max_compare_rows and total_rows > self._max_compare_rows:
                raise CompareRowLimitExceeded(query_name, total_rows, self._max_compare_rows)

            df_source, df_target = self._filter_incremental(df_source, df_target)
            schema_diff = self._validate_schemas(df_source, df_target, query_name)
            df_source_norm, df_target_norm = self._align_columns(df_source, df_target, schema_diff)

            df_source_norm, df_target_norm = self._preprocess_for_compare(df_source_norm, df_target_norm)

            if self._backend is not None:
                compare_with_counts = getattr(self._backend, "compare_with_counts", None)
                if callable(compare_with_counts):
                    if isinstance(self._backend, PandasBackend):
                        backend_result = compare_with_counts(df_source_norm, df_target_norm, already_normalized=True)
                    else:
                        backend_result = compare_with_counts(df_source_norm, df_target_norm)
                    mismatch_list = backend_result.mismatches
                    matched_count = backend_result.matched_count
                    mit_count = backend_result.missing_in_target_count
                    mis_count = backend_result.missing_in_source_count
                    value_count = backend_result.value_mismatch_count
                    mismatch_summary = backend_result.mismatch_summary
                else:
                    mismatch_list = self._backend.compare(df_source_norm, df_target_norm)
                    matched_count, mit_count, mis_count, value_count = self._count_mismatches(
                        df_source_norm,
                        df_target_norm,
                    )
                    _, _, value_counts_by_column = self._find_value_mismatches(
                        pd.merge(
                            df_source_norm,
                            df_target_norm,
                            on=self._key_columns,
                            how="outer",
                            indicator=True,
                            suffixes=("_src", "_tgt"),
                        ).query("_merge == 'both'"),
                        df_source_norm,
                    )
                    compared_rows_by_column = {
                        str(col): int(matched_count)
                        for col in df_source_norm.columns
                        if col not in self._key_columns and not self._is_excluded_column(col)
                    }
                    mismatch_summary = self._build_mismatch_summary(
                        mit_count,
                        mis_count,
                        value_count,
                        value_counts_by_column,
                        compared_rows_by_column,
                    )
                total_issues = mit_count + mis_count + value_count
                result = ReconciliationResult(
                    query_name=query_name,
                    source_env=getattr(getattr(self._source_engine, "_env", None), "name", "source"),
                    target_env=getattr(getattr(self._target_engine, "_env", None), "name", "target"),
                    source_row_count=len(df_source),
                    target_row_count=len(df_target),
                    matched_count=matched_count,
                    missing_in_target_count=mit_count,
                    missing_in_source_count=mis_count,
                    value_mismatch_count=value_count,
                    mismatches=mismatch_list,
                    status=TestStatus.PASSED if total_issues == 0 else TestStatus.FAILED,
                    executed_at=executed_at,
                    duration_seconds=0.0,
                    schema_diff=schema_diff,
                    mismatch_summary=mismatch_summary or self._build_mismatch_summary(
                        mit_count,
                        mis_count,
                        value_count,
                    ),
                )
            else:
                result = self._compare(df_source_norm, df_target_norm, query_name, executed_at,
                                       schema_diff)
            if self._segment_columns and result.mismatches:
                self._attach_segment_values(result.mismatches, df_source_norm, df_target_norm)
            result = dataclasses.replace(result, duration_seconds=time.monotonic() - t0)
            return self._apply_slo(result, max_duration_seconds)

    def read_ahead(self, engine, query: str, params: dict | None) -> ReadAhead:
        return ReadAhead(
            engine, query, params, batch_rows=self._chunk_size or default_batch_rows(self._stream_batch_size),
            max_rows=self._auto_stream_rows, max_bytes=default_byte_limit(),
        )

    def reconcile_on_disk(
        self, source: ReadAhead, target: ReadAhead, query: str, query_name: str, params: dict | None,
        reason: str, *, match_case: bool = False,
    ) -> ReconciliationResult:
        """Finish a comparison that turned out large on disk, with the result
        the in-memory comparison gives. ``match_case`` pairs column names that
        differ only by case, for a caller that does so in memory too."""
        t0 = time.monotonic()
        logger.info("Reconciliation '%s': %s; comparing on disk.", query_name, reason)
        result = LargeTableReconciler(
            self, sides=(source, target), match_case=match_case, on_source_staged=self._on_source_staged,
        ).reconcile(
            query, query_name, params, datetime.now(timezone.utc),
        )
        summary = {
            **(result.mismatch_summary or {}),
            "execution": {"strategy": "streaming", "automatic": True, "reason": reason},
        }
        return dataclasses.replace(result, mismatch_summary=summary, duration_seconds=time.monotonic() - t0)

    # ------------------------------------------------------------------
    # Incremental filtering
    # ------------------------------------------------------------------

    def _filter_incremental(
        self,
        df_source: pd.DataFrame,
        df_target: pd.DataFrame,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Keep only rows modified at or after ``self._since``.

        Filters both sides by ``change_tracking_column >= since`` so the
        comparison only covers recently changed data.  Rows where the
        change-tracking column is NULL are always included (conservative).
        """
        col = self._change_tracking_column
        since = self._since
        if col is None or since is None:
            return df_source, df_target

        def _apply(df: pd.DataFrame) -> pd.DataFrame:
            if col not in df.columns:
                logger.warning(
                    "change_tracking_column '%s' not in DataFrame; incremental filter skipped.", col
                )
                return df
            dt_col = pd.to_datetime(df[col], errors="coerce", utc=True)
            since_utc = pd.Timestamp(since, tz="UTC") if since.tzinfo is None else pd.Timestamp(since).tz_convert("UTC")
            mask = dt_col.isna() | (dt_col >= since_utc)
            return df[mask].reset_index(drop=True)

        src_filtered = _apply(df_source)
        tgt_filtered = _apply(df_target)
        logger.info(
            "Incremental filter since %s: source %d→%d rows, target %d→%d rows",
            since.isoformat(), len(df_source), len(src_filtered),
            len(df_target), len(tgt_filtered),
        )
        return src_filtered, tgt_filtered

    # ------------------------------------------------------------------
    # Pre-compare normalisation (case / whitespace)
    # ------------------------------------------------------------------

    def _preprocess_for_compare(
        self,
        df_source: pd.DataFrame,
        df_target: pd.DataFrame,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        return self._preprocess_frame(df_source), self._preprocess_frame(df_target)

    def _preprocess_frame(self, df: pd.DataFrame) -> pd.DataFrame:
        return normalize_string_columns(
            df,
            self._case_insensitive_columns,
            self._whitespace_normalize_columns,
        )

    def _hash_precheck_supported(self) -> bool:
        """The pre-check SQL is SQL Server's; DB engines on other dialects skip it.

        Engines without a SQLAlchemy dialect (pre-loaded frames) keep the old
        behaviour: their hash frame lacks ``hash_value``, so it never matches.
        """
        for engine in (self._source_engine, self._target_engine):
            dialect = engine_dialect(engine)
            if dialect is not None and dialect != "mssql":
                return False
        return True

    # ------------------------------------------------------------------
    # Schema helpers
    # ------------------------------------------------------------------

    def _is_excluded_column(self, column: object) -> bool:
        return _column_key(column) in self._exclude_column_keys

    def _validate_schemas(
        self,
        df_source: pd.DataFrame,
        df_target: pd.DataFrame,
        query_name: str,
    ) -> dict[str, list[str]] | None:
        src_cols = {col for col in df_source.columns if not self._is_excluded_column(col)}
        tgt_cols = {col for col in df_target.columns if not self._is_excluded_column(col)}
        missing_in_target = sorted(src_cols - tgt_cols)
        extra_in_target = sorted(tgt_cols - src_cols)

        if not missing_in_target and not extra_in_target:
            return None

        diff = {
            "missing_in_target": missing_in_target,
            "extra_in_target": extra_in_target,
        }

        if self._schema_mismatch_policy == "error":
            raise SchemaValidationError(query_name, missing_in_target, extra_in_target)

        logger.warning(
            "Schema mismatch in '%s': missing_in_target=%s, extra_in_target=%s. "
            "Comparing on common columns only.",
            query_name, missing_in_target, extra_in_target,
        )
        return diff

    def _align_columns(
        self,
        df_source: pd.DataFrame,
        df_target: pd.DataFrame,
        schema_diff: dict | None,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        if schema_diff:
            common = [
                c for c in df_source.columns
                if c in df_target.columns and not self._is_excluded_column(c)
            ]
            df_source = df_source[common]
            df_target = df_target[common]
        else:
            drop_src = [c for c in df_source.columns if self._is_excluded_column(c)]
            drop_tgt = [c for c in df_target.columns if self._is_excluded_column(c)]
            df_source = df_source.drop(columns=drop_src)
            df_target = df_target.drop(columns=drop_tgt)
        return df_source, df_target

    # ------------------------------------------------------------------
    # Comparison core
    # ------------------------------------------------------------------

    def _compare(
        self,
        df_source: pd.DataFrame,
        df_target: pd.DataFrame,
        query_name: str,
        executed_at: datetime,
        schema_diff: dict | None,
    ) -> ReconciliationResult:
        src_dups = df_source.duplicated(subset=self._key_columns).sum()
        tgt_dups = df_target.duplicated(subset=self._key_columns).sum()
        if src_dups > 0:
            logger.warning(
                "Query '%s': source DataFrame has %d duplicate key rows — "
                "merge counts will be inflated. Deduplicate the query.",
                query_name, src_dups,
            )
        if tgt_dups > 0:
            logger.warning(
                "Query '%s': target DataFrame has %d duplicate key rows — "
                "merge counts will be inflated. Deduplicate the query.",
                query_name, tgt_dups,
            )

        src_count = len(df_source)
        tgt_count = len(df_target)

        merged = pd.merge(
            df_source,
            df_target,
            on=self._key_columns,
            how="outer",
            indicator=True,
            suffixes=("_src", "_tgt"),
        )

        missing_in_target = merged[merged["_merge"] == "left_only"]
        missing_in_source = merged[merged["_merge"] == "right_only"]
        both = merged[merged["_merge"] == "both"]

        mit_count = len(missing_in_target)
        mis_count = len(missing_in_source)

        mit_records = self._rows_to_mismatch_records(
            missing_in_target, "missing_in_target"
        )
        mis_records = self._rows_to_mismatch_records(
            missing_in_source, "missing_in_source"
        )
        value_records, value_count, value_counts_by_column = self._find_value_mismatches(
            both,
            df_source,
        )
        compared_rows_by_column = {
            str(col): int(len(both))
            for col in df_source.columns
            if col not in self._key_columns and not self._is_excluded_column(col)
        }

        all_mismatches = (mit_records + mis_records + value_records)[: self._mismatch_row_limit]
        total_issues = mit_count + mis_count + value_count

        status = TestStatus.PASSED if total_issues == 0 else TestStatus.FAILED

        logger.info(
            "Reconciliation '%s': src=%d tgt=%d matched=%d mit=%d mis=%d vmc=%d",
            query_name, src_count, tgt_count, len(both),
            mit_count, mis_count, value_count,
        )

        return ReconciliationResult(
            query_name=query_name,
            source_env=self._source_engine._env.name,
            target_env=self._target_engine._env.name,
            source_row_count=src_count,
            target_row_count=tgt_count,
            matched_count=len(both),
            missing_in_target_count=mit_count,
            missing_in_source_count=mis_count,
            value_mismatch_count=value_count,
            mismatches=all_mismatches,
            status=status,
            executed_at=executed_at,
            duration_seconds=0.0,
            schema_diff=schema_diff,
            mismatch_summary=self._build_mismatch_summary(
                mit_count,
                mis_count,
                value_count,
                value_counts_by_column,
                compared_rows_by_column,
            ),
        )

    @staticmethod
    def _build_mismatch_summary(
        missing_in_target_count: int,
        missing_in_source_count: int,
        value_mismatch_count: int,
        value_counts_by_column: dict[str, int] | None = None,
        compared_rows_by_column: dict[str, int] | None = None,
    ) -> dict[str, dict[str, int]]:
        by_column = {
            str(column): int(count)
            for column, count in (value_counts_by_column or {}).items()
            if int(count) > 0
        }
        compared = {
            str(column): int(count)
            for column, count in (compared_rows_by_column or {}).items()
            if int(count) >= 0
        }
        missing_row_count = int(missing_in_target_count or 0) + int(missing_in_source_count or 0)
        if missing_row_count > 0:
            by_column["<row>"] = by_column.get("<row>", 0) + missing_row_count
            compared["<row>"] = compared.get("<row>", 0) + missing_row_count
        return {
            "by_column": by_column,
            "compared_rows_by_column": compared,
            "by_type": {
                "value_diff": int(value_mismatch_count or 0),
                "missing_in_target": int(missing_in_target_count or 0),
                "missing_in_source": int(missing_in_source_count or 0),
            },
        }

    def _rows_to_mismatch_records(
        self,
        df: pd.DataFrame,
        mismatch_type: str,
    ) -> list[MismatchRecord]:
        records = []
        for _, row in df.head(self._mismatch_row_limit).iterrows():
            key_values = {k: row.get(k) for k in self._key_columns}
            records.append(MismatchRecord(
                key_values=key_values,
                column_name="<row>",
                source_value=None,
                target_value=None,
                mismatch_type=mismatch_type,
            ))
        return records

    def _count_mismatches(
        self,
        df_source: pd.DataFrame,
        df_target: pd.DataFrame,
    ) -> tuple[int, int, int, int]:
        merged = pd.merge(
            df_source,
            df_target,
            on=self._key_columns,
            how="outer",
            indicator=True,
            suffixes=("_src", "_tgt"),
        )
        missing_in_target = int((merged["_merge"] == "left_only").sum())
        missing_in_source = int((merged["_merge"] == "right_only").sum())
        both = merged[merged["_merge"] == "both"]
        value_count = self._count_value_mismatches(both, df_source)
        return len(both), missing_in_target, missing_in_source, value_count

    def _count_value_mismatches(
        self,
        both: pd.DataFrame,
        df_source: pd.DataFrame,
    ) -> int:
        count = 0
        compare_cols = [
            c for c in df_source.columns
            if c not in self._key_columns and not self._is_excluded_column(c)
        ]
        for col in compare_cols:
            src_col = f"{col}_src" if f"{col}_src" in both.columns else col
            tgt_col = f"{col}_tgt" if f"{col}_tgt" in both.columns else col
            if src_col not in both.columns or tgt_col not in both.columns:
                continue

            src_na = both[src_col].isna()
            tgt_na = both[tgt_col].isna()
            both_na = src_na & tgt_na
            neither_na = ~src_na & ~tgt_na
            col_tol = self._column_tolerances.get(col, self._float_tolerance)

            if pd.api.types.is_datetime64_any_dtype(df_source[col]) and self._datetime_tolerance.total_seconds() > 0:
                val_eq = pd.Series(False, index=both.index, dtype=bool)
                if neither_na.any():
                    delta_ns = (both.loc[neither_na, src_col] - both.loc[neither_na, tgt_col]).abs()
                    tol_ns = int(self._datetime_tolerance.total_seconds() * 1e9)
                    val_eq[neither_na] = delta_ns <= pd.Timedelta(nanoseconds=tol_ns)
            elif pd.api.types.is_float_dtype(df_source[col]):
                val_eq = pd.Series(False, index=both.index, dtype=bool)
                if neither_na.any():
                    val_eq[neither_na] = np.isclose(
                        both.loc[neither_na, src_col].to_numpy(dtype=float),
                        both.loc[neither_na, tgt_col].to_numpy(dtype=float),
                        rtol=0,
                        atol=col_tol,
                    )
            else:
                val_eq = both[src_col].eq(both[tgt_col]).fillna(False)

            mismatch_mask = ~((both_na & self._null_equals_null) | (neither_na & val_eq))
            count += int(mismatch_mask.sum())
        return count

    def _attach_segment_values(
        self,
        mismatches: list[MismatchRecord],
        df_source: pd.DataFrame,
        df_target: pd.DataFrame,
    ) -> None:
        """Set MismatchRecord.segment_values from source rows (target fallback).

        Never raises — drill-down enrichment must not fail a run.
        """
        try:
            seg_cols = [
                c for c in self._segment_columns
                if c in df_source.columns or c in df_target.columns
            ]
            if not seg_cols:
                return

            def build_lookup(df: pd.DataFrame) -> dict:
                cols = [c for c in seg_cols if c in df.columns]
                if not cols or df.empty or not all(k in df.columns for k in self._key_columns):
                    return {}
                lut = {}
                n_keys = len(self._key_columns)
                for row in df[self._key_columns + cols].itertuples(index=False, name=None):
                    lut[lookup_key(row[:n_keys])] = dict(zip(cols, row[n_keys:]))
                return lut

            src_lut = build_lookup(df_source)
            tgt_lut = build_lookup(df_target)
            for m in mismatches:
                if m.segment_values is not None:  # a key rule: the backend set them
                    continue
                key = lookup_key(m.key_values.get(k) for k in self._key_columns)
                vals = src_lut.get(key) or tgt_lut.get(key)
                if vals is not None:
                    m.segment_values = {c: vals.get(c) for c in seg_cols if c in vals}
        except Exception:  # pragma: no cover - defensive
            logger.warning("segment value enrichment failed; skipping", exc_info=True)

    def _compare_column(
        self,
        col: str,
        both: pd.DataFrame,
        df_source: pd.DataFrame,
    ) -> tuple[list[MismatchRecord], int]:
        """Return (mismatch_records, total_count) for a single value column."""
        src_col = f"{col}_src" if f"{col}_src" in both.columns else col
        tgt_col = f"{col}_tgt" if f"{col}_tgt" in both.columns else col
        if src_col not in both.columns or tgt_col not in both.columns:
            return [], 0

        src_na = both[src_col].isna()
        tgt_na = both[tgt_col].isna()
        both_na = src_na & tgt_na
        neither_na = ~src_na & ~tgt_na
        col_tol = self._column_tolerances.get(col, self._float_tolerance)

        if pd.api.types.is_datetime64_any_dtype(df_source[col]) and self._datetime_tolerance.total_seconds() > 0:
            val_eq = pd.Series(False, index=both.index, dtype=bool)
            if neither_na.any():
                delta_ns = (both.loc[neither_na, src_col] - both.loc[neither_na, tgt_col]).abs()
                tol_ns = int(self._datetime_tolerance.total_seconds() * 1e9)
                val_eq[neither_na] = delta_ns <= pd.Timedelta(nanoseconds=tol_ns)
        elif pd.api.types.is_float_dtype(df_source[col]):
            val_eq = pd.Series(False, index=both.index, dtype=bool)
            if neither_na.any():
                val_eq[neither_na] = np.isclose(
                    both.loc[neither_na, src_col].to_numpy(dtype=float),
                    both.loc[neither_na, tgt_col].to_numpy(dtype=float),
                    rtol=0,
                    atol=col_tol,
                )
        else:
            val_eq = both[src_col].eq(both[tgt_col]).fillna(False)

        mismatch_mask = ~((both_na & self._null_equals_null) | (neither_na & val_eq))
        col_count = int(mismatch_mask.sum())
        records: list[MismatchRecord] = []
        if col_count:
            for _, row in both.loc[mismatch_mask].head(self._mismatch_row_limit).iterrows():
                sv, tv = row[src_col], row[tgt_col]
                delta: float | None = None
                rel_delta: float | None = None
                try:
                    delta = float(tv) - float(sv)
                    rel_delta = delta / float(sv) if float(sv) != 0 else None
                except (TypeError, ValueError):
                    pass
                records.append(MismatchRecord(
                    key_values={k: row.get(k) for k in self._key_columns},
                    column_name=col,
                    source_value=sv,
                    target_value=tv,
                    mismatch_type="value_diff",
                    delta=delta,
                    relative_delta=rel_delta,
                ))
        return records, col_count

    def _find_value_mismatches(
        self,
        both: pd.DataFrame,
        df_source: pd.DataFrame,
    ) -> tuple[list[MismatchRecord], int, dict[str, int]]:
        compare_cols = [
            c for c in df_source.columns
            if c not in self._key_columns and not self._is_excluded_column(c)
        ]

        if self._parallel_columns and len(compare_cols) > 1:
            indexed: list[tuple[list[MismatchRecord], int] | None] = [None] * len(compare_cols)
            with ThreadPoolExecutor(max_workers=self._parallel_workers) as pool:
                futures = {
                    pool.submit(self._compare_column, col, both, df_source): i
                    for i, col in enumerate(compare_cols)
                }
                for fut in as_completed(futures):
                    indexed[futures[fut]] = fut.result()
            col_results = indexed
        else:
            col_results = [self._compare_column(col, both, df_source) for col in compare_cols]

        records: list[MismatchRecord] = []
        count = 0
        counts_by_column: dict[str, int] = {}
        for col, (col_records, col_count) in zip(compare_cols, col_results):  # type: ignore[misc]
            count += col_count
            if col_count:
                counts_by_column[str(col)] = col_count
            remaining = self._mismatch_row_limit - len(records)
            if remaining > 0:
                records.extend(col_records[:remaining])
        return records, count, counts_by_column

    def _apply_slo(
        self,
        result: ReconciliationResult,
        max_duration_seconds: float | None,
    ) -> ReconciliationResult:
        if max_duration_seconds and result.duration_seconds > max_duration_seconds:
            # SLOW counts as a success for gates and dependent steps, so it may
            # only replace PASSED. A slow job with differences stays FAILED.
            if result.status == TestStatus.PASSED:
                result = dataclasses.replace(result, status=TestStatus.SLOW)
            logger.warning(
                "Reconciliation '%s' took %.1fs, exceeding SLO of %.1fs",
                result.query_name, result.duration_seconds, max_duration_seconds,
            )
        return result


def _is_na(val: object) -> bool:
    if val is None:
        return True
    try:
        return bool(pd.isna(val))
    except (TypeError, ValueError):
        return False
