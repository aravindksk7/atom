"""Reconciliation for tables too large to hold in memory.

Two strategies, both ending in the same exact comparison inside an on-disk
DuckDB database:

``streaming``
    Read every row of both sides in cursor batches, normalise each batch and
    write it to a Parquet file, then let DuckDB join the two sides. Memory
    stays near one batch on the Python side; DuckDB spills to disk past its
    memory limit.

``pushdown``
    First ask each database for a per-bucket row count and hash sum (see
    ``pushdown_sql``). Buckets that agree are counted as matched without
    moving a row; only the rows of buckets that differ are streamed into
    DuckDB and compared. Falls back to ``streaming`` when either side is not
    Oracle, PostgreSQL or SQL Server, or when the summary query fails.

``auto`` picks ``pushdown`` where it is available and ``streaming`` elsewhere.
"""
from __future__ import annotations

import dataclasses
import logging
import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import duckdb
import pandas as pd
from sqlalchemy import text

from etl_framework.exceptions import CompareMemoryExceeded, CompareRowLimitExceeded
from etl_framework.reconciliation import pushdown_sql as pd_sql
from etl_framework.reconciliation.backends.duckdb_backend import (
    HUGE_INTEGERS, DuckDBBackend, duckdb_type_kind, physical_names, register_frame,
)
from etl_framework.reconciliation.compare_memory import (
    MB, SMALLEST_UNIT, processors_available, reserve, run_with_memory, set_limits, spill_root, total_memory,
)
from etl_framework.reconciliation.compare_utils import build_mismatch_summary, lookup_key
from etl_framework.reconciliation.models import MismatchRecord, ReconciliationResult
from etl_framework.reconciliation.rule_backend import RuleBackend, _for_duckdb, engine_options
from etl_framework.reconciliation.rule_formula import NUMBER, type_category
from etl_framework.runner.state import TestStatus

if TYPE_CHECKING:  # pragma: no cover
    from etl_framework.reconciliation.engine import ReconciliationEngine

logger = logging.getLogger("etl_framework.reconciliation.large_table")

STRATEGIES = ("in_memory", "streaming", "pushdown", "auto")

SRC_REL = "atom_src"
TGT_REL = "atom_tgt"
SRC_MARKER = "__atom_in_src__"
TGT_MARKER = "__atom_in_tgt__"

# Above this many differing buckets the fetch reads the whole query once and
# drops unwanted buckets client-side, instead of sending a huge IN list.
MAX_SERVER_SIDE_BUCKETS = 5000


# Rows that may differ are compared on their own while they are at most one in
# this many; with more of them, joining the whole tables is as quick.
NARROW_ROW_SHARE = 5
# Every blank key on one side pairs with every blank key on the other. Above this
# many pairs they are reported as missing instead of filling the disk.
MAX_BLANK_KEY_PAIRS = 10_000_000
_CANDIDATES = {SRC_REL: "atom_src_candidates", TGT_REL: "atom_tgt_candidates"}


class PushdownUnavailable(Exception):
    """Pushdown cannot run for this query; the caller streams instead."""


@dataclass
class _Side:
    label: str
    engine: Any
    rel: str
    marker: str
    query: str = ""
    files: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    # Loaded column name -> name used in the comparison, for target columns
    # whose spelling differs from the source's only by case.
    rename: dict[str, str] = field(default_factory=dict)
    fetched_rows: int = 0
    # Column name -> name in the Parquet files, and the types its batches had.
    names: dict[str, str] = field(default_factory=dict)
    types: dict[str, set[str]] = field(default_factory=dict)
    # Columns stored with other values than the database sent, and why.
    changed: dict[str, str] = field(default_factory=dict)

    def stored(self, column: str) -> str:
        """SQL that reads a column back from the files. Parquet has no type for
        whole numbers above 64 bits and would round them, so they are stored
        as text."""
        sql = _q(self.names.get(column, column))
        types = self.types.get(column, set())
        if types.isdisjoint(HUGE_INTEGERS) or any(type_category(t) != NUMBER for t in types):
            return sql
        if any("INT" not in t for t in types):
            return f"CAST({sql} AS DOUBLE)"
        return sql if "UHUGEINT" in types else f"CAST({sql} AS HUGEINT)"


@dataclass
class _Summary:
    buckets: dict[int, tuple[int, int, int]]

    @property
    def row_count(self) -> int:
        return sum(entry[0] for entry in self.buckets.values())


class LargeTableReconciler:
    """Runs one reconciliation for a ``ReconciliationEngine`` whose strategy
    is not ``in_memory``. Reads the engine's settings directly so the two
    paths cannot drift on keys, exclusions, tolerances or schema policy.

    ``sides`` continues an in-memory comparison that turned out large. The
    result then follows the in-memory rules: text never equals a number, column names match exactly (unless
    ``match_case``) and ``max_compare_rows`` applies."""

    def __init__(
        self,
        engine: "ReconciliationEngine",
        *,
        sides: tuple | None = None,
        match_case: bool = True,
        on_source_staged=None,
    ) -> None:
        self._e = engine
        self._sides = sides
        self._match_case = match_case
        self._on_source_staged = on_source_staged
        self._params: dict | None = None
        self._names: dict[str, str] = {}  # compared column -> its name in the views

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def reconcile(
        self,
        query: str,
        query_name: str,
        params: dict | None,
        executed_at: datetime,
        target_query: str | None = None,
    ) -> ReconciliationResult:
        """``target_query`` runs on the target when the two sides need
        different SQL (SQL Compare); otherwise both sides run ``query``."""
        self._params = params
        workdir = tempfile.mkdtemp(prefix="atom-recon-", dir=self._e._spill_dir or spill_root())
        con = duckdb.connect(os.path.join(workdir, "recon.duckdb"))
        try:
            self._configure(con, workdir)
            src_engine, tgt_engine = self._sides or (self._e._source_engine, self._e._target_engine)
            src = _Side("source", src_engine, SRC_REL, SRC_MARKER, query=query)
            tgt = _Side("target", tgt_engine, TGT_REL, TGT_MARKER, query=target_query or query)

            strategy = "streaming" if self._sides else self._e._strategy
            if strategy != "streaming" and self._e._pass_rules.needs_every_row:
                logger.info("Reconciliation '%s': a pass rule needs every row; streaming.", query_name)
                strategy = "streaming"
            if strategy in ("pushdown", "auto"):
                try:
                    return self._pushdown(con, workdir, src, tgt, query, query_name, params, executed_at)
                except PushdownUnavailable as exc:
                    log = logger.warning if strategy == "pushdown" else logger.info
                    log("Reconciliation '%s': pushdown unavailable (%s); streaming instead.", query_name, exc)
            return self._streaming(con, workdir, src, tgt, query, query_name, params, executed_at)
        finally:
            con.close()
            shutil.rmtree(workdir, ignore_errors=True)

    def _configure(self, con, workdir: str) -> None:
        spill = os.path.join(workdir, "spill").replace("\\", "/")
        con.execute("SET TimeZone = 'UTC'")
        con.execute(f"SET temp_directory = '{spill}'")
        con.execute("SET preserve_insertion_order = false")
        # While loading, DuckDB only writes batches to disk, so waiting for a
        # slow database holds no memory that others could use. The comparison
        # itself reserves its share (``_query``).
        set_limits(con, max(SMALLEST_UNIT, total_memory() // 2), min(4, processors_available()))

    def _query(self, con, work):
        return run_with_memory(con, work, self._e._duckdb_memory_limit)

    # ------------------------------------------------------------------
    # Streaming
    # ------------------------------------------------------------------

    def _streaming(self, con, workdir, src, tgt, query, query_name, params, executed_at):
        self._load_sides(con, workdir, src, tgt, lambda side: (side.query, None))
        loaded = src.fetched_rows + tgt.fetched_rows
        if self._sides and self._e._max_compare_rows and loaded > self._e._max_compare_rows:
            raise CompareRowLimitExceeded(query_name, loaded, self._e._max_compare_rows)
        schema_diff, common = self._schema(src, tgt, query_name)
        self._create_views(con, src, tgt, common)
        if self._on_source_staged is not None and not self._incremental_filter(common):
            self._query(con, lambda: self._on_source_staged(con, SRC_REL, self._names, src.changed))
        result, src_count, tgt_count = self._query(con, lambda: (
            self._compare(con, src, tgt, common), self._count(con, SRC_REL), self._count(con, TGT_REL),
        ))
        logger.info(
            "Reconciliation '%s' (streaming): src=%d tgt=%d matched=%d mit=%d mis=%d vmc=%d",
            query_name, src_count, tgt_count, result.matched_count,
            result.missing_in_target_count, result.missing_in_source_count, result.value_mismatch_count,
        )
        return self._result(
            query_name, executed_at, schema_diff,
            src_count, tgt_count,
            result.matched_count, result.missing_in_target_count,
            result.missing_in_source_count, result.value_mismatch_count,
            result.mismatches, result.mismatch_summary,
        )

    # ------------------------------------------------------------------
    # Pushdown
    # ------------------------------------------------------------------

    def _pushdown(self, con, workdir, src, tgt, query, query_name, params, executed_at):
        dialects = {side.label: pd_sql.engine_dialect(side.engine) for side in (src, tgt)}
        unsupported = {k: v for k, v in dialects.items() if v not in pd_sql.SUPPORTED_DIALECTS}
        if unsupported:
            raise PushdownUnavailable(f"unsupported database dialect(s): {unsupported}")

        try:
            described = _parallel(
                lambda side: self._describe(side, dialects[side.label], side.query, params), [src, tgt],
            )
        except Exception as exc:
            raise PushdownUnavailable(f"could not read the query's columns: {exc}") from exc
        src_cols = {c.name: c for c in described[0] if not self._e._is_excluded_column(c.name)}
        tgt.rename = _case_alignment(list(src_cols), [c.name for c in described[1]])
        tgt_cols = {}
        for c in described[1]:
            if self._e._is_excluded_column(c.name):
                continue
            aligned = tgt.rename.get(c.name, c.name)
            tgt_cols[aligned] = pd_sql.ColumnInfo(aligned, c.db_name, c.kind)
        schema_diff = self._e._validate_schemas(
            pd.DataFrame(columns=list(src_cols)), pd.DataFrame(columns=list(tgt_cols)), query_name,
        )
        common = [name for name in src_cols if name in tgt_cols]
        keys = list(self._e._key_columns)
        missing_keys = [k for k in keys if k not in common]
        if missing_keys:
            raise KeyError(f"key column(s) {missing_keys} not in both sides of '{query_name}'")
        for name in common:
            src_cols[name], tgt_cols[name] = pd_sql.align_kinds(src_cols[name], tgt_cols[name])
            for side_cols, label in ((src_cols, "source"), (tgt_cols, "target")):
                if side_cols[name].kind == pd_sql.UNSUPPORTED:
                    raise PushdownUnavailable(f"{label} column {name!r} has a type pushdown cannot hash")
        # Large objects are fetched as their MD5 unless a text option has to
        # see the real text first.
        text_options = self._e._case_insensitive_columns | self._e._whitespace_normalize_columns | {
            name for name in common if self._e._pass_rules.uses_column(name)
        }
        hashed = frozenset(
            name for name in common
            if name not in keys
            and (src_cols[name].kind == pd_sql.BINARY or tgt_cols[name].kind == pd_sql.BINARY
                 or (name not in text_options
                     and src_cols[name].kind in pd_sql.HASHED_KINDS
                     and tgt_cols[name].kind in pd_sql.HASHED_KINDS))
        )

        values = [name for name in common if name not in keys]
        scale = pd_sql.numeric_scale_for_tolerance(self._smallest_tolerance())
        buckets = self._e._pushdown_buckets
        layout = {
            "source": ([src_cols[k] for k in keys], [src_cols[v] for v in values], [src_cols[c] for c in common]),
            "target": ([tgt_cols[k] for k in keys], [tgt_cols[v] for v in values], [tgt_cols[c] for c in common]),
        }

        def summarise(side: _Side) -> _Summary:
            key_info, value_info, _ = layout[side.label]
            dialect = dialects[side.label]
            sql = pd_sql.summary_query(dialect, side.query, key_info, value_info, buckets, scale)
            frame = _execute(side.engine, sql, params)
            frame.columns = [str(c).lower() for c in frame.columns]
            return _Summary({
                int(row.bucket): (int(row.row_count), int(row.hash_a or 0), int(row.hash_b or 0))
                for row in frame.itertuples(index=False)
            })

        try:
            src_summary, tgt_summary = _parallel(summarise, [src, tgt])
        except Exception as exc:
            hint = ""
            if "DBMS_CRYPTO" in str(exc).upper():
                hint = (" (hashing BLOB/CLOB columns on Oracle needs "
                        "GRANT EXECUTE ON SYS.DBMS_CRYPTO to the connecting user)")
            raise PushdownUnavailable(f"bucket summary query failed{hint}: {exc}") from exc

        all_buckets = set(src_summary.buckets) | set(tgt_summary.buckets)
        differing = sorted(
            b for b in all_buckets if src_summary.buckets.get(b) != tgt_summary.buckets.get(b)
        )
        src_count, tgt_count = src_summary.row_count, tgt_summary.row_count
        unchanged_rows = sum(
            entry[0] for b, entry in src_summary.buckets.items() if b not in set(differing)
        )
        logger.info(
            "Reconciliation '%s' (pushdown): src=%d tgt=%d buckets=%d differing=%d",
            query_name, src_count, tgt_count, len(all_buckets), len(differing),
        )
        if not differing:
            return self._result(
                query_name, executed_at, schema_diff, src_count, tgt_count,
                src_count, 0, 0, 0, [], None, compared_columns=values,
            )

        only = differing if len(differing) <= MAX_SERVER_SIDE_BUCKETS else None
        wanted = set(differing)

        def fetch_for(side: _Side) -> tuple[str, set[int] | None]:
            key_info, _, all_info = layout[side.label]
            sql = pd_sql.fetch_query(
                dialects[side.label], side.query, all_info, key_info, buckets, scale, only, hashed,
            )
            return sql, (None if only else wanted)

        self._load_sides(con, workdir, src, tgt, fetch_for)
        self._create_views(con, src, tgt, common)
        result = self._query(con, lambda: self._compare(con, src, tgt, common))

        matched = result.matched_count + unchanged_rows
        by_column = {
            col: count
            for col, count in ((result.mismatch_summary or {}).get("by_column") or {}).items()
            if col != "<row>"
        }
        summary = build_mismatch_summary(
            result.missing_in_target_count,
            result.missing_in_source_count,
            result.value_mismatch_count,
            by_column,
            {str(col): matched for col in values},
        )
        if self._e._pass_rules:
            summary["pass_rules"] = (result.mismatch_summary or {}).get("pass_rules")
        logger.info(
            "Reconciliation '%s' (pushdown): fetched src=%d tgt=%d rows from %d bucket(s); "
            "matched=%d mit=%d mis=%d vmc=%d",
            query_name, src.fetched_rows, tgt.fetched_rows, len(differing), matched,
            result.missing_in_target_count, result.missing_in_source_count, result.value_mismatch_count,
        )
        return self._result(
            query_name, executed_at, schema_diff, src_count, tgt_count,
            matched, result.missing_in_target_count, result.missing_in_source_count,
            result.value_mismatch_count, result.mismatches, summary,
        )

    def _describe(self, side: _Side, dialect: str, query: str, params: dict | None) -> list[pd_sql.ColumnInfo]:
        sql = pd_sql.sample_query(dialect, query, 0)
        with side.engine._engine.connect() as conn:
            result = conn.execute(text(sql), params or {})
            try:
                names = [str(name) for name in result.keys()]
                description = result.cursor.description or []
            finally:
                result.close()
        names = self._configured_names(names)
        return [
            pd_sql.ColumnInfo(name=name, db_name=str(desc[0]), kind=pd_sql.column_kind(dialect, desc[1]))
            for name, desc in zip(names, description)
        ]

    def _configured_names(self, names: list[str]) -> list[str]:
        """Respell columns that match a configured name (key, text option,
        segment, tolerance, change tracking) up to case, as configured.

        Oracle reports upper-case names that SQLAlchemy lower-cases, so a key
        typed as ``CUST_ID`` must still find ``cust_id``. Ambiguous matches
        (two columns differing only by case) are left alone.
        """
        if not self._match_case:
            return names
        e = self._e
        configured = [
            *e._key_columns, *e._case_insensitive_columns, *e._whitespace_normalize_columns,
            *e._segment_columns, *e._column_tolerances,
        ]
        if e._change_tracking_column:
            configured.append(e._change_tracking_column)
        spellings: dict[str, set[str]] = {}
        for name in configured:
            spellings.setdefault(str(name).lower(), set()).add(str(name))
        lowered = [str(n).lower() for n in names]
        out = []
        for name, low in zip(names, lowered):
            options = spellings.get(low)
            if options and len(options) == 1 and lowered.count(low) == 1:
                out.append(next(iter(options)))
            else:
                out.append(str(name))
        return out

    def _smallest_tolerance(self) -> float:
        tolerances = [self._e._float_tolerance, *self._e._column_tolerances.values()]
        positive = [t for t in tolerances if t and t > 0]
        return min(positive) if positive else self._e._float_tolerance

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    def _load_sides(self, con, workdir, src: _Side, tgt: _Side, plan) -> None:
        """Stream both sides into Parquet files concurrently.

        ``plan(side)`` returns ``(sql, keep_buckets)``: the query to stream and,
        when not None, the bucket numbers whose rows are kept.
        """
        def load(side: _Side) -> None:
            sql, keep = plan(side)
            cursor = con.cursor()
            try:
                self._load_side(cursor, workdir, side, sql, keep)
            finally:
                cursor.close()

        _parallel(load, [src, tgt])

    def _load_side(self, cursor, workdir: str, side: _Side, sql: str, keep: set[int] | None) -> None:
        def write(select: str) -> None:
            path = os.path.join(workdir, f"{side.label}_{len(side.files):06d}.parquet").replace("\\", "/")
            cursor.execute(f"COPY ({select}) TO '{path}' (FORMAT parquet)")
            side.files.append(path)

        bucket_col = pd_sql.BUCKET_ALIAS
        written: set[str] = set()
        for batch in _iter_batches(side.engine, sql, self._params, self._e._stream_batch_size):
            if bucket_col in batch.columns:
                if keep is not None:
                    batch = batch[batch[bucket_col].astype("int64").isin(keep)]
                batch = batch.drop(columns=[bucket_col])
            respelled = self._configured_names([str(c) for c in batch.columns])
            if respelled != [str(c) for c in batch.columns]:
                batch = batch.set_axis(respelled, axis=1)
            drop = [c for c in batch.columns if self._e._is_excluded_column(c)]
            if drop:
                batch = batch.drop(columns=drop)
            if not side.columns:
                side.columns = [str(c) for c in batch.columns]
                text_options = self._e._case_insensitive_columns | self._e._whitespace_normalize_columns
                side.changed.update({c: "text" for c in side.columns if c in text_options})
                side.names = physical_names(side.columns)
            if side.files and batch.empty:
                continue
            batch = self._e._preprocess_frame(self._e._normalizer.normalize(batch.reset_index(drop=True), side.changed))
            side.fetched_rows += len(batch)
            # A column without any value in this batch has no real type here;
            # writing one could turn the column of the whole table into text.
            blank = [c for c in batch.columns if batch[c].isna().all()]
            if len(blank) < len(batch.columns):
                batch = batch.drop(columns=blank)
            view = f"atom_batch_{side.label}"
            register_frame(cursor, view, _for_duckdb(batch).rename(columns=side.names))
            try:
                cells = []
                described = cursor.execute(f"DESCRIBE {view}").fetchall()
                for column, (name, kind, *_) in zip(batch.columns, described):
                    side.types.setdefault(str(column), set()).add(kind)
                    cells.append(f"CAST({_q(name)} AS VARCHAR) AS {_q(name)}" if kind in HUGE_INTEGERS else _q(name))
                write(f"SELECT {', '.join(cells)} FROM {view}")
            finally:
                cursor.unregister(view)
            written.update(str(c) for c in batch.columns)
        never = [c for c in side.columns if c not in written]
        if never:
            write("SELECT " + ", ".join(f"CAST(NULL AS VARCHAR) AS {_q(side.names[c])}" for c in never) + " WHERE FALSE")

    # ------------------------------------------------------------------
    # Comparing
    # ------------------------------------------------------------------

    def _schema(self, src: _Side, tgt: _Side, query_name: str) -> tuple[dict | None, list[str]]:
        tgt.rename = _case_alignment(src.columns, tgt.columns) if self._match_case else {}
        tgt_columns = [tgt.rename.get(c, c) for c in tgt.columns]
        schema_diff = self._e._validate_schemas(
            pd.DataFrame(columns=src.columns), pd.DataFrame(columns=tgt_columns), query_name,
        )
        common = [c for c in src.columns if c in tgt_columns]
        missing_keys = [k for k in self._e._key_columns if k not in common]
        if missing_keys:
            raise KeyError(f"key column(s) {missing_keys} not in both sides of '{query_name}'")
        return schema_diff, common

    def _create_views(self, con, src: _Side, tgt: _Side, common: list[str]) -> None:
        self._names = physical_names(common)
        for side in (src, tgt):
            loaded = {aligned: original for original, aligned in side.rename.items()}
            cols = ", ".join(
                f"{side.stored(loaded.get(c, c))} AS {self._col(c)}" for c in common
            )
            files = ", ".join(f"'{f}'" for f in side.files)
            con.execute(
                f"CREATE OR REPLACE VIEW {side.rel} AS "
                f"SELECT {cols}, TRUE AS {_q(side.marker)} "
                f"FROM read_parquet([{files}], union_by_name = true)"
                f"{self._incremental_filter(common)}"
            )

    def _col(self, column: object) -> str:
        return _q(self._names.get(str(column), column))

    def _incremental_filter(self, common: list[str]) -> str:
        col, since = self._e._change_tracking_column, self._e._since
        if col is None or since is None:
            return ""
        if col not in common:
            logger.warning("change_tracking_column '%s' not in result; incremental filter skipped.", col)
            return ""
        since_utc = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        literal = since_utc.astimezone(timezone.utc).isoformat()
        return f" WHERE {self._col(col)} IS NULL OR CAST({self._col(col)} AS TIMESTAMPTZ) >= TIMESTAMPTZ '{literal}'"

    def stream_mismatches(
        self,
        query: str,
        query_name: str,
        params: dict | None,
        target_query: str | None = None,
    ):
        """Stream all mismatches (uncapped) for full difference exports without
        loading either table into pandas memory."""
        self._params = params
        workdir = tempfile.mkdtemp(prefix="atom-recon-", dir=self._e._spill_dir or spill_root())
        con = duckdb.connect(os.path.join(workdir, "recon.duckdb"))
        try:
            self._configure(con, workdir)
            src_engine, tgt_engine = self._sides or (self._e._source_engine, self._e._target_engine)
            src = _Side("source", src_engine, SRC_REL, SRC_MARKER, query=query)
            tgt = _Side("target", tgt_engine, TGT_REL, TGT_MARKER, query=target_query or query)

            strategy = "streaming" if self._sides else self._e._strategy
            if strategy != "streaming" and self._e._pass_rules.needs_every_row:
                strategy = "streaming"

            common: list[str] | None = None
            if strategy in ("pushdown", "auto"):
                try:
                    prepared = self._prepare_pushdown(con, src, tgt, query_name, params)
                except PushdownUnavailable as exc:
                    log = logger.warning if strategy == "pushdown" else logger.info
                    log("Reconciliation '%s' export: pushdown unavailable (%s); streaming instead.", query_name, exc)
                else:
                    if prepared is None:
                        return
                    common, fetch_for = prepared
                    self._load_sides(con, workdir, src, tgt, fetch_for)
            if common is None:
                self._load_sides(con, workdir, src, tgt, lambda side: (side.query, None))
                _, common = self._schema(src, tgt, query_name)

            self._create_views(con, src, tgt, common)
            # As in run_with_memory: too little memory means once more with all
            # of it, as long as no row has been handed out yet.
            limit, everything, started = self._e._duckdb_memory_limit, False, False
            while True:
                with reserve(limit, everything=everything) as share:
                    set_limits(con, share.memory, max(1, share.threads // 2) if everything else share.threads)
                    try:
                        backend, kinds = self._build_backend_and_kinds(con, common)
                        narrow = _with_fewer_threads(con, lambda: self._candidates(con, backend, common))
                        src_rel, tgt_rel = (narrow[0], narrow[1]) if narrow else (SRC_REL, TGT_REL)
                        for mismatch in backend.stream_relation_mismatches(
                            con, src_rel, tgt_rel,
                            source_columns=common, target_columns=common,
                            src_marker=SRC_MARKER, tgt_marker=TGT_MARKER,
                            kinds=kinds, names=self._names,
                        ):
                            started = True
                            yield mismatch
                        return
                    except duckdb.OutOfMemoryException as exc:
                        if started or limit or everything or share.everything:
                            raise CompareMemoryExceeded(share.memory // MB, bool(limit)) from exc
                        logger.warning("The export of '%s' needs more than %d MB; it runs again with all memory "
                                       "for comparisons.", query_name, share.memory // MB)
                everything = True
        finally:
            con.close()
            shutil.rmtree(workdir, ignore_errors=True)

    def _prepare_pushdown(self, con, src, tgt, query_name, params):
        dialects = {side.label: pd_sql.engine_dialect(side.engine) for side in (src, tgt)}
        unsupported = {k: v for k, v in dialects.items() if v not in pd_sql.SUPPORTED_DIALECTS}
        if unsupported:
            raise PushdownUnavailable(f"unsupported database dialect(s): {unsupported}")

        try:
            described = _parallel(
                lambda side: self._describe(side, dialects[side.label], side.query, params), [src, tgt],
            )
        except Exception as exc:
            raise PushdownUnavailable(f"could not read the query's columns: {exc}") from exc
        src_cols = {c.name: c for c in described[0] if not self._e._is_excluded_column(c.name)}
        tgt.rename = _case_alignment(list(src_cols), [c.name for c in described[1]])
        tgt_cols = {}
        for c in described[1]:
            if self._e._is_excluded_column(c.name):
                continue
            aligned = tgt.rename.get(c.name, c.name)
            tgt_cols[aligned] = pd_sql.ColumnInfo(aligned, c.db_name, c.kind)
        self._e._validate_schemas(
            pd.DataFrame(columns=list(src_cols)), pd.DataFrame(columns=list(tgt_cols)), query_name,
        )
        common = [name for name in src_cols if name in tgt_cols]
        keys = list(self._e._key_columns)
        missing_keys = [k for k in keys if k not in common]
        if missing_keys:
            raise KeyError(f"key column(s) {missing_keys} not in both sides of '{query_name}'")
        for name in common:
            src_cols[name], tgt_cols[name] = pd_sql.align_kinds(src_cols[name], tgt_cols[name])
            for side_cols, label in ((src_cols, "source"), (tgt_cols, "target")):
                if side_cols[name].kind == pd_sql.UNSUPPORTED:
                    raise PushdownUnavailable(f"{label} column {name!r} has a type pushdown cannot hash")
        text_options = self._e._case_insensitive_columns | self._e._whitespace_normalize_columns | {
            name for name in common if self._e._pass_rules.uses_column(name)
        }
        hashed = frozenset(
            name for name in common
            if name not in keys
            and (src_cols[name].kind == pd_sql.BINARY or tgt_cols[name].kind == pd_sql.BINARY
                 or (name not in text_options
                     and src_cols[name].kind in pd_sql.HASHED_KINDS
                     and tgt_cols[name].kind in pd_sql.HASHED_KINDS))
        )
        values = [name for name in common if name not in keys]
        scale = pd_sql.numeric_scale_for_tolerance(self._smallest_tolerance())
        buckets = self._e._pushdown_buckets
        layout = {
            "source": ([src_cols[k] for k in keys], [src_cols[v] for v in values], [src_cols[c] for c in common]),
            "target": ([tgt_cols[k] for k in keys], [tgt_cols[v] for v in values], [tgt_cols[c] for c in common]),
        }

        def summarise(side: _Side) -> _Summary:
            key_info, value_info, _ = layout[side.label]
            dialect = dialects[side.label]
            sql = pd_sql.summary_query(dialect, side.query, key_info, value_info, buckets, scale)
            frame = _execute(side.engine, sql, params)
            frame.columns = [str(c).lower() for c in frame.columns]
            return _Summary({
                int(row.bucket): (int(row.row_count), int(row.hash_a or 0), int(row.hash_b or 0))
                for row in frame.itertuples(index=False)
            })

        try:
            src_summary, tgt_summary = _parallel(summarise, [src, tgt])
        except Exception as exc:
            hint = ""
            if "DBMS_CRYPTO" in str(exc).upper():
                hint = (" (hashing BLOB/CLOB columns on Oracle needs "
                        "GRANT EXECUTE ON SYS.DBMS_CRYPTO to the connecting user)")
            raise PushdownUnavailable(f"bucket summary query failed{hint}: {exc}") from exc

        all_buckets = set(src_summary.buckets) | set(tgt_summary.buckets)
        differing = sorted(
            b for b in all_buckets if src_summary.buckets.get(b) != tgt_summary.buckets.get(b)
        )
        if not differing:
            return None
        only = differing if len(differing) <= MAX_SERVER_SIDE_BUCKETS else None
        wanted = set(differing)

        def fetch_for(side: _Side) -> tuple[str, set[int] | None]:
            key_info, _, all_info = layout[side.label]
            sql = pd_sql.fetch_query(
                dialects[side.label], side.query, all_info, key_info, buckets, scale, only, hashed,
            )
            return sql, (None if only else wanted)

        return common, fetch_for

    def _build_backend_and_kinds(self, con, common: list[str]):
        types = {row[0]: row[1] for row in con.execute(f"DESCRIBE {SRC_REL}").fetchall()}
        types = {c: types.get(self._names[c], "") for c in common}
        kinds = {c: duckdb_type_kind(types[c]) for c in common}
        options = {**engine_options(self._e), "null_safe_keys": self._blank_keys_pair(con)}
        if self._sides:
            whole = {c for c in common if "INT" in types[c].upper() and types[c] not in HUGE_INTEGERS}
            kinds = {c: "integer" if c in whole else k for c, k in kinds.items()}
            backend = RuleBackend(
                list(self._e._key_columns), self._e._pass_rules,
                exact_types=not self._e._pass_rules, segment_columns=self._e._segment_columns, **options,
            )
        elif self._e._pass_rules:
            backend = RuleBackend(
                list(self._e._key_columns), self._e._pass_rules, segment_columns=self._e._segment_columns, **options,
            )
        else:
            backend = DuckDBBackend(key_columns=list(self._e._key_columns), **options)
        return backend, kinds

    def _blank_keys_pair(self, con) -> bool:
        keys = [self._col(k) for k in self._e._key_columns]
        blank = " OR ".join(f"{k} IS NULL" for k in keys)
        groups = [
            f"(SELECT {', '.join(keys)}, COUNT(*) AS __n FROM {rel} WHERE {blank} GROUP BY ALL)"
            for rel in (SRC_REL, TGT_REL)
        ]
        same = " AND ".join(f"s.{k} IS NOT DISTINCT FROM t.{k}" for k in keys)
        pairs = con.execute(
            f"SELECT COALESCE(SUM(s.__n * t.__n), 0) FROM {groups[0]} AS s JOIN {groups[1]} AS t ON {same}"
        ).fetchone()[0]
        if pairs <= MAX_BLANK_KEY_PAIRS:
            return True
        logger.warning(
            "Rows with a blank key form %d pairs, too many to compare; they are reported as missing on both "
            "sides. Choose key columns that identify a row.", pairs,
        )
        return False

    def _candidates(self, con, backend, common: list[str]) -> tuple[str, str, int] | None:
        """Tables with only the rows that can differ, and how many row pairs
        the full tables form. None: compare the full tables.

        Joining every column of both tables is what needs memory: at 1 GB, one
        million rows of 100 columns do not fit. This joins the keys and two
        hashes of each row instead. Rows with equal hashes are taken as equal
        (DuckDB hashes each value to 64 bits, and both sides have the same
        types); every other row is still compared value by value."""
        e = self._e
        keys = list(e._key_columns)
        if e._pass_rules.needs_every_row or not e._null_equals_null:
            return None
        types = [
            {row[0]: row[1].upper() for row in con.execute(f"DESCRIBE {rel}").fetchall()} for rel in (SRC_REL, TGT_REL)
        ]
        cells = []
        for column in common:
            kinds = {t.get(self._names[column], "") for t in types}
            cell = self._col(column)
            if len(kinds) > 1:
                whole = {"TINYINT", "SMALLINT", "INTEGER", "BIGINT"}
                if column in keys or not kinds <= whole | {"FLOAT", "DOUBLE"}:
                    return None
                # What the comparison itself converts both sides to.
                cell = f"CAST({cell} AS {'BIGINT' if kinds <= whole else 'DOUBLE'})"
            if column not in keys:
                cells.append(cell)
        if not cells:
            return None

        key_list = ", ".join(self._col(k) for k in keys)
        rows = []
        for rel in (SRC_REL, TGT_REL):
            con.execute(
                f"CREATE OR REPLACE TEMP TABLE {rel}_hashes AS SELECT {key_list}, "
                f"hash({', '.join(cells)}) AS __h1, hash({', '.join(['1', *reversed(cells)])}) AS __h2, TRUE AS __here "
                f"FROM {rel}"
            )
            rows.append(self._count(con, f"{rel}_hashes"))

        def same_key(left: str, right: str, op: str = "IS NOT DISTINCT FROM") -> str:
            return " AND ".join(f"{left}.{self._col(k)} {op} {right}.{self._col(k)}" for k in keys)

        pairs_on = same_key("s", "t", "IS NOT DISTINCT FROM" if backend._null_safe_keys else "=")
        key_values = ", ".join(f"COALESCE(s.{self._col(k)}, t.{self._col(k)}) AS {self._col(k)}" for k in keys)
        hashes = f"{SRC_REL}_hashes AS s FULL OUTER JOIN {TGT_REL}_hashes AS t ON {pairs_on}"
        con.execute(
            f"CREATE OR REPLACE TEMP TABLE atom_candidate_keys AS SELECT {key_values}, "
            f"s.__here AS __in_source, t.__here AS __in_target FROM {hashes} "
            "WHERE s.__h1 IS DISTINCT FROM t.__h1 OR s.__h2 IS DISTINCT FROM t.__h2"
        )
        found = self._count(con, "atom_candidate_keys")
        narrow = found * NARROW_ROW_SHARE <= max(rows)
        if narrow:
            # Every row is in one pair unless keys repeat.
            pairs = con.execute(
                f"SELECT COUNT(*) FROM {SRC_REL}_hashes AS s JOIN {TGT_REL}_hashes AS t ON {pairs_on}"
            ).fetchone()[0]
            for rel, table in _CANDIDATES.items():
                con.execute(
                    f"CREATE OR REPLACE TEMP TABLE {table} AS SELECT * FROM {rel} AS r WHERE EXISTS "
                    f"(SELECT 1 FROM atom_candidate_keys AS k WHERE {same_key('r', 'k')})"
                )
            # A row lost here would be a difference nobody reports.
            for table, present in ((_CANDIDATES[SRC_REL], "__in_source"), (_CANDIDATES[TGT_REL], "__in_target")):
                distinct = con.execute(
                    f"SELECT COUNT(*) FROM (SELECT DISTINCT {key_list} FROM {table})"
                ).fetchone()[0]
                wanted = con.execute(
                    f"SELECT COUNT(*) FROM (SELECT DISTINCT {key_list} FROM atom_candidate_keys "
                    f"WHERE {present})"
                ).fetchone()[0]
                if distinct < wanted:
                    logger.warning("Only %d of %d rows that may differ were found; comparing all rows.", distinct, wanted)
                    narrow = False
        for table in (f"{SRC_REL}_hashes", f"{TGT_REL}_hashes", "atom_candidate_keys"):
            con.execute(f"DROP TABLE {table}")
        if not narrow:
            return None
        logger.info("%d row(s) may differ; only those are compared column by column.", found)
        return _CANDIDATES[SRC_REL], _CANDIDATES[TGT_REL], int(pairs)

    def _compare(self, con, src: _Side, tgt: _Side, common: list[str]):
        self._warn_duplicates(con)
        backend, kinds = self._build_backend_and_kinds(con, common)
        narrow = _with_fewer_threads(con, lambda: self._candidates(con, backend, common))
        src_rel, tgt_rel = (narrow[0], narrow[1]) if narrow else (SRC_REL, TGT_REL)
        result = backend.compare_relations(
            con, src_rel, tgt_rel,
            source_columns=common, target_columns=common,
            src_marker=SRC_MARKER, tgt_marker=TGT_MARKER, kinds=kinds, names=self._names,
        )
        if narrow:
            old = result.mismatch_summary or {}
            summary = build_mismatch_summary(
                result.missing_in_target_count, result.missing_in_source_count, result.value_mismatch_count,
                {c: n for c, n in (old.get("by_column") or {}).items() if c != "<row>"},
                {str(c): narrow[2] for c in common if c not in self._e._key_columns},
            )
            if "pass_rules" in old:
                summary["pass_rules"] = old["pass_rules"]
            result = dataclasses.replace(result, matched_count=narrow[2], mismatch_summary=summary)
        if not self._e._pass_rules:
            (result.mismatch_summary or {}).pop("pass_rules", None)
        if self._e._segment_columns and result.mismatches:
            self._attach_segments(con, result.mismatches, common)
        return result

    def _warn_duplicates(self, con) -> None:
        keys = ", ".join(self._col(k) for k in self._e._key_columns)
        for rel, label in ((SRC_REL, "source"), (TGT_REL, "target")):
            dups = con.execute(
                f"SELECT COALESCE(SUM(n - 1), 0) FROM "
                f"(SELECT COUNT(*) AS n FROM {rel} GROUP BY {keys} HAVING COUNT(*) > 1)"
            ).fetchone()[0]
            if dups:
                logger.warning(
                    "%s has %d duplicate key rows — counts will be inflated. Deduplicate the query.",
                    label, int(dups),
                )

    def _attach_segments(self, con, mismatches: list[MismatchRecord], common: list[str]) -> None:
        try:
            seg_cols = [c for c in self._e._segment_columns if c in common]
            keys = list(self._e._key_columns)
            mismatches = [m for m in mismatches if m.segment_values is None]
            if not seg_cols or not mismatches:
                return
            # As objects: next to a blank, whole numbers would become floats.
            wanted = pd.DataFrame(
                [lookup_key(m.key_values.get(k) for k in keys) for m in mismatches],
                columns=[self._names[k] for k in keys], dtype=object,
            ).drop_duplicates()
            con.register("atom_seg_keys", wanted)
            try:
                lookup: dict[tuple, dict] = {}
                select = ", ".join(f"r.{self._col(c)}" for c in keys + seg_cols)
                join = " AND ".join(f"r.{self._col(k)} IS NOT DISTINCT FROM w.{self._col(k)}" for k in keys)
                for rel in (TGT_REL, SRC_REL):  # source wins: written last
                    rows = DuckDBBackend._rows(
                        con, f"SELECT {select} FROM {rel} r JOIN atom_seg_keys w ON {join}",
                    )
                    for row in rows:
                        lookup[lookup_key(row[:len(keys)])] = dict(zip(seg_cols, row[len(keys):]))
            finally:
                con.unregister("atom_seg_keys")
            for m in mismatches:
                values = lookup.get(lookup_key(m.key_values.get(k) for k in keys))
                if values is not None:
                    m.segment_values = values
        except Exception:  # pragma: no cover - drill-down enrichment must not fail a run
            logger.warning("segment value enrichment failed; skipping", exc_info=True)

    @staticmethod
    def _count(con, rel: str) -> int:
        return int(con.execute(f"SELECT COUNT(*) FROM {rel}").fetchone()[0])

    def _result(
        self, query_name, executed_at, schema_diff, src_count, tgt_count,
        matched, mit, mis, value_count, mismatches, summary, compared_columns=None,
    ) -> ReconciliationResult:
        total = mit + mis + value_count
        if summary is None:
            summary = build_mismatch_summary(
                mit, mis, value_count, {}, {str(c): matched for c in (compared_columns or [])},
            )
            if self._e._pass_rules:
                summary["pass_rules"] = self._e._pass_rules.empty_summary()
        return ReconciliationResult(
            query_name=query_name,
            source_env=getattr(getattr(self._e._source_engine, "_env", None), "name", "source"),
            target_env=getattr(getattr(self._e._target_engine, "_env", None), "name", "target"),
            source_row_count=int(src_count),
            target_row_count=int(tgt_count),
            matched_count=int(matched),
            missing_in_target_count=int(mit),
            missing_in_source_count=int(mis),
            value_mismatch_count=int(value_count),
            mismatches=list(mismatches)[: self._e._mismatch_row_limit],
            status=TestStatus.PASSED if total == 0 else TestStatus.FAILED,
            executed_at=executed_at,
            duration_seconds=0.0,
            schema_diff=schema_diff,
            mismatch_summary=summary,
        )


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------

def _case_alignment(source_names: list[str], target_names: list[str]) -> dict[str, str]:
    """Target column -> source spelling, for names that differ only by case.

    Mirrors the SQL Compare tab's in-memory alignment: skipped when the match
    is ambiguous or the source spelling already exists on the target.
    """
    by_lower: dict[str, list[str]] = {}
    for name in source_names:
        by_lower.setdefault(str(name).lower(), []).append(str(name))
    target_lowered = [str(n).lower() for n in target_names]
    existing = {str(n) for n in target_names}
    rename: dict[str, str] = {}
    for name, low in zip(target_names, target_lowered):
        options = by_lower.get(low)
        if not options or len(options) != 1 or target_lowered.count(low) != 1:
            continue
        wanted = options[0]
        if wanted != str(name) and wanted not in existing:
            rename[str(name)] = wanted
    return rename


def _q(identifier: object) -> str:
    return '"' + str(identifier).replace('"', '""') + '"'


def _execute(engine, sql: str, params: dict | None) -> pd.DataFrame:
    if params is not None:
        return engine.execute_query(sql, params)
    return engine.execute_query(sql)


def _with_fewer_threads(con, work):
    """``work()``, again with half the threads each time memory runs out. Every
    thread that reads a wide table holds a block of all its columns."""
    while True:
        try:
            return work()
        except duckdb.OutOfMemoryException:
            threads = int(con.execute("SELECT current_setting('threads')").fetchone()[0])
            if threads <= 1:
                raise
            con.execute(f"SET threads = {threads // 2}")


def _iter_batches(engine, sql: str, params: dict | None, batch_size: int):
    iter_batches = getattr(engine, "iter_query_batches", None)
    if iter_batches is None:
        yield _execute(engine, sql, params)
        return
    yield from iter_batches(sql, params, batch_size=batch_size)


def _parallel(fn, sides: list) -> list:
    """Run ``fn`` for both sides at once; re-raise the first failure."""
    with ThreadPoolExecutor(max_workers=len(sides)) as pool:
        futures = [pool.submit(fn, side) for side in sides]
        return [f.result() for f in futures]
