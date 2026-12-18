# Comparison Engine Performance & Memory Reliability Design

**Date:** 2026-12-19
**Status:** Ready for Approval (builder-checked)
**Scope:** Reconciliation & Compare execution pipeline (`etl_framework/reconciliation/`, `api/services/`, `frontend/help-content.js`, `tests/`)

---

## 1. Intent & Why

ATOM's reconciliation engine separates **Comparison Backend** (`pandas` vs. `polars`) from **Large-table Strategy** (`in_memory`, `auto`, `pushdown`, `streaming`), with an automatic on-disk safety switch (`auto_stream_rows`, default `1,000,000` rows or `memory_available() // 64` bytes).

A code-level audit of the entire execution lifecycle—from ingestion through comparison, pass-rule evaluation, DQ rules, and full difference exports—revealed three classes of problems:

1. **Reliability holes that bypass on-disk protection:** A large SQL reconciliation or SQL Compare job that runs safely on disk within `ATOM_COMPARE_MEMORY` still loads both full tables into pandas RAM when a user clicks **Download All Differences** / **Full HTML Report** (`api/services/difference_export.py`), or when post-reconciliation DQ rules run (`api/services/run_executor.py`).
2. **Avoidable CPU, I/O, and memory multipliers inside the engines:**
   - `DuckDBBackend` and `RuleBackend` re-execute an unmaterialized `FULL OUTER JOIN` CTE `3 + N` times per comparison—and `DuckDBBackend` even runs full-join record queries for columns that already had **zero** differences. Longer DuckDB runtimes also hold `ATOM_COMPARE_MEMORY` lock units longer, queueing co-running pipeline jobs.
   - `In-memory` paths read Source A completely before starting Source B, doubling I/O wall-clock latency for small and medium jobs.
   - `PolarsBackend` runs `N` separate `joined.select(...)` calls on wide tables, `TypeNormalizer` copies every frame and allocates `series.dropna()` on every column just to inspect the first non-null value, `PandasBackend` makes an unnecessary extra `.copy()` of matched rows and re-runs string normalization already performed by `ReconciliationEngine`, and AWS Glue Matrix sources round-trip `DataFrame -> list[dict] -> DataFrame`.
3. **Unnecessary OOM trap for Polars + Pass Rules:** When pass rules are attached, `ReconciliationEngine` replaces `PolarsBackend` with `RuleBackend` (DuckDB), yet `comparison_backend == "polars"` still blocks `ReadAhead` from switching to disk—forcing both full results into pandas RAM before copying them into DuckDB anyway.

The goal of this design is to fix these reliability holes and bottlenecks in priority order while preserving **100% semantic parity** and **backward compatibility** for all existing API payloads and saved jobs.

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- **Bounded memory across the full job lifecycle:** Large runs must stay within `ATOM_COMPARE_MEMORY` during reconciliation, uncapped CSV/Parquet/JSON difference exports, full HTML report recomputation (avoiding full-table pandas loads during rebuild), and post-reconcile DQ rule evaluation. *(Our call: `write_full_html_report` and `ReportGenerator` continue reading the streamed mismatch JSONL without redesign; avoiding the full-table pandas load during recomputation is sufficient since browser-viewable HTML reports already warn on estimated size.)*
- **Faster on-disk & wide-table comparisons:** Eliminate repeated `FULL OUTER JOIN` scans in `DuckDBBackend` and `RuleBackend` to cut compare latency and shorten `ATOM_COMPARE_MEMORY` lock hold times for concurrent pipelines.
- **Faster small/medium in-memory jobs:** Parallelize Source A and Source B loading safely (respecting connection pool limits), batch Polars column counts into a single horizontal pass, and eliminate redundant copies in `TypeNormalizer`, `PandasBackend`, and Glue Matrix loading.
- **Eliminate the Polars + Pass Rules OOM trap:** Allow on-disk switching when pass rules are active regardless of whether the user selected `pandas` or `polars`.

### Non-Goals
- **No P3 large server-path file streaming (`ChunkedFileEngine`) in this phase** (explicitly deferred to a follow-up so this pass stays tightly focused on P0–P2).
- **No UI redesign collapsing `Backend` and `Large-table Strategy` into one dropdown** (deferred as a separate UX decision once the engine is fast).
- **No replacement of per-batch Parquet spill files** in `LargeTableReconciler`: the existing Parquet + `union_by_name=true` staging is deliberate for heterogeneous batch types and blank-batch handling (`tests/unit/test_auto_stream.py`).
- **No Arrow/ADBC driver rewrite** for Oracle/SQL Server/Netezza/PostgreSQL cursors in this phase.

### Anti-Goals (Must Never Happen)
- **Never silently change a job's verdict as table size grows:**
  - Do **not** auto-escalate `in_memory` runs to `pushdown` (canonical-text hashing can equate a `NUMBER` `5` with a `VARCHAR` `"5000000000"`, whereas in-memory guarantees text never equals a number; it also breaks the single-read contract in `test_auto_stream.py`).
  - Do **not** switch server-path CSV/TSV files to DuckDB's CSV sniffer (DuckDB parses `NA`/`null`, leading zeros, and dates differently from pandas).
- **Never break existing saved jobs, API schemas, or `ATOM_COMPARE_MEMORY` sharing.**
- **Never deadlock single-connection pools (`db_pool_size == 1`)** when parallelizing Source A and Source B reads.

---

## 3. Approaches Considered

| Approach | Description | Trade-offs | Decision |
| :--- | :--- | :--- | :--- |
| **1. Engine-Only Drop-In** | Fix internal bottlenecks (single-pass DuckDB, Polars batching, parallel A/B reads, normalizer/pandas/Glue cleanups, streaming exports/DQ) with zero changes to switching rules or UI help text. | Zero UI/E2E churn, but leaves the Polars + Pass Rules OOM trap open even though DuckDB runs anyway. | Not picked |
| **2. Narrowed Adaptive Engine (Recommended)** | Everything in Approach 1 **plus** allowing Polars + Pass Rules to switch to disk (P0–P2; P3 server-path file streaming deferred). Explicitly drops risky semantic-changing ideas (auto-pushdown, DuckDB CSV sniffing, replacing Parquet staging). | Zero API/saved-job breaking changes; closes every SQL/reconciliation OOM hole; only touches help copy and 1–2 E2E/unit assertions for Polars + Pass Rules; preserves 100% semantic parity. | **Picked** |
| **3. Unified Single-Dropdown UX** | Approach 2 plus retiring the `Backend` vs. `Large-table Strategy` split in the UI in favor of one `Execution Mode` control. | Cleanest UX for new users, but high UI/docs/E2E churn and conflates an engine performance project with a UX redesign. | Deferred |

---

## 4. Constraints

1. **Semantic parity invariants:** Every test in `tests/unit/test_auto_stream.py` (null key pairing, `HUGEINT` >64-bit precision, blank batches, mixed object columns, integer tolerances when source has missing rows, case-only column collisions, segment enrichment, pass-rule parity, `max_compare_rows` enforcement, single-read guarantee) must continue to pass unchanged, except for the explicit update allowing `Polars + Pass Rules` to switch to disk.
2. **DuckDB version compatibility:** `requirements.txt` and `pyproject.toml` declare `duckdb>=0.10` while the local venv runs `2.0.0`. Any SQL introduced (e.g., temp tables, `FILTER`, `HISTOGRAM`) must work on `duckdb>=0.10`, or if a newer feature is required, the version floor must be explicitly bumped in both files. Prefer standard `CREATE TEMP TABLE` SQL that works across all DuckDB `>=0.10` versions.
3. **Memory sharing:** All DuckDB comparison, export, and DQ queries must execute inside `run_with_memory(con, ..., limit)` from `etl_framework/reconciliation/compare_memory.py` so concurrent pipelines share `ATOM_COMPARE_MEMORY` cleanly.
4. **Backward compatibility:** No breaking changes to `AdvancedCompareOptions`, `RunSettings`, `SQLCompareRequest`, `ReconFileCompareRequest`, `MultiFileCompareRequest`, or `MatrixCompareRequest`.

---

## 5. Detailed Design (Ordered by Priority)

### P0-1: Skip Zero-Difference Column Queries in `DuckDBBackend`
- **Problem:** `DuckDBBackend._fetch_mismatch_records` (`etl_framework/reconciliation/backends/duckdb_backend.py`) iterates over every `(col, src_alias, tgt_alias)` in `value_specs` and runs a `FULL OUTER JOIN` query with `LIMIT remaining` even when `value_counts_by_column.get(str(col), 0) == 0`. Columns with zero mismatches never hit `LIMIT`, forcing a full scan of both sides for every clean column.
- **Design:** Pass `value_counts_by_column` from `_fetch_counts` into `_fetch_mismatch_records`, and `continue` whenever `value_counts_by_column.get(str(col), 0) == 0` (matching what `RuleBackend._records` already does with `if not left.get(idx): continue`).

### P0-2: Bounded-Memory Streaming for Full Difference Exports & Full HTML Reports
- **Problem:** `api/services/difference_export.py` currently ignores `reconciliation_strategy` and `auto_stream_rows` in three places:
  - `_write_sql_compare` calls `CompareService._load_sql_frames(req)`
  - `_write_compare_job` (`compare_type == "sql"`) calls `CompareService._load_sql_frames(req)`
  - `_rebuild_job_rows` calls `src_engine.execute_query(job.query, job.params)` and `tgt_engine.execute_query(job.query, job.params)`
  All three materialize both full tables in pandas RAM and run in-memory `_write_tabular_differences`, causing OOM crashes on large runs whose mismatches exceeded `mismatch_row_limit`.
- **Design:**
  1. Add a streaming mismatch iterator method to `LargeTableReconciler` (e.g., `stream_mismatches(query, query_name, params, target_query=None) -> Iterator[MismatchRecord]`, or a callback sink) that reuses the exact same staging/pushdown/view/rule pipeline as `reconcile()`, but streams **all** unmatched and value-diff rows from DuckDB in cursor batches (e.g., `fetchmany(5000)` / batched `_rows` slices) directly into `DifferenceWriter` without applying `mismatch_row_limit` and without holding all mismatch objects in memory.
  2. In `difference_export.py`, use the on-disk streaming path whenever:
     - the run's `reconciliation_strategy != "in_memory"`, OR
     - the stored `TestResult.mismatch_summary.get("execution", {}).get("automatic")` is `True`, OR
     - `ReadAhead` detects during rebuild that either side exceeds `auto_stream_rows` / `default_byte_limit()` (when key columns are present and `auto_stream_rows > 0`).
  3. Preserve pass-rule filtering (`use_pass_rules(rules)`) and case-aligned column names (`match_case=True` for SQL Compare) during streaming export so exported rows match the run's reported `total_issues` exactly.
  4. `write_full_html_report` continues reading the streamed JSONL temp file; no change needed to triage re-attachment.

### P0-3: Bounded-Memory Post-Reconciliation DQ Rules
- **Problem:** `RunExecutor._apply_dq_rules` (`api/services/run_executor.py`) unconditionally executes `source_engine.execute_query(job.query, job.params)` after `_run_reconciliation_job`, loading the full source table into pandas RAM even when the job ran on disk.
- **Design:**
  1. When the reconciliation job ran in memory (frames fit in memory), reuse the already-loaded source DataFrame instead of querying the source database a second time.
  2. When the reconciliation job ran on disk (explicit large-table strategy or auto-switched) and `job.rules` is non-empty:
     - **SQL-only rules** (`custom_sql_assert`, `referential_check`): call `DQEngine().evaluate(pd.DataFrame(), [rule], engine=source_engine)` without loading rows.
     - **Aggregate/predicate rules** (`not_null`, `unique`, `row_count_min`, `row_count_max`, `row_count_between`, `column_mean_between`, `column_sum_between`, `column_std_dev_between`, `column_percentile`, `completeness_ratio`, `distinct_count_between`, `positive_values`, `negative_values`, `column_value_between`, `column_max_length`, `column_min_length`, `value_in_set`, `value_not_in_set`, `no_whitespace`, `date_range`, `match_regex`, `column_contains`): evaluate in DuckDB directly against the staged source relation (reusing `SRC_REL` inside `LargeTableReconciler` when streaming already staged all source rows, or staging via `iter_query_batches` into a temporary DuckDB table if pushdown only fetched differing buckets). *(Our call: preserve strict pandas `DQEngine` parity—use `GROUP BY col HAVING COUNT(*) > 1` for `unique` so duplicate NULLs match `duplicated()`, `STDDEV_SAMP` for ddof=1, `QUANTILE_CONT` for linear percentiles, anchored RE2 matching for `match_regex` with automatic fallback to projected-column Python evaluation whenever a regex uses Python-only syntax like lookarounds/backreferences or `date_range` encounters non-ISO formats.)*
     - **Statistical/Python-only rules** (`outlier_*`, `distribution_*`, `hypothesis_test_*`, `anomaly_detection_*`, `pii_mask_check`, `cross_column_consistency`, `column_type_check`): project **only the 1–2 columns** referenced by those rules from DuckDB/source rather than `SELECT *` of the full table. *(Our call: direct 1–2 column projection without sampling or skipping, so verdicts never silently change on large tables.)*

### P1-1: Single-Pass Filtered Diff Table (`atom_diffs`) in `DuckDBBackend` & `RuleBackend`
- **Problem:** Both `DuckDBBackend.compare_relations` and `RuleBackend.compare_relations` build an unmaterialized CTE string (`WITH joined AS (SELECT ... FULL OUTER JOIN ...)` / `flagged AS (...)`) and re-execute it for counts, missing-in-target, missing-in-source, each mismatching column, and pass-rule samples. Every statement re-hashes the build side of the join.
- **Design:**
  1. Execute the `FULL OUTER JOIN` **once** by materializing a temporary DuckDB table inside the connection's spill-backed session (`CREATE TEMP TABLE __atom_diffs__ AS ...` or equivalent):
     - **What goes into `__atom_diffs__`:** Only rows that are **not** completely clean matched rows—specifically rows where `NOT (__in_src__ AND __in_tgt__)`, OR any value column differs, OR (in `RuleBackend`) any rule passed/violated a cell or row.
     - **How matched counts are preserved in the same single pass:** Compute total `source_row_count` and `target_row_count` (or `matched_clean_count`) without a second join:
       - Option A (Preferred for `DuckDBBackend`): Run a single query over `FULL OUTER JOIN` or compute `src_total` / `tgt_total` from the staged relations (already known from `src.fetched_rows` / `tgt.fetched_rows` when no incremental filter is active) and materialize `__atom_diffs__` with `WHERE NOT (__in_src__ AND __in_tgt__) OR (<any_col_differs>)`. Then:
         - `missing_in_target` = `COUNT(*) FILTER (WHERE __in_src__ AND NOT __in_tgt__)` from `__atom_diffs__`
         - `missing_in_source` = `COUNT(*) FILTER (WHERE NOT __in_src__ AND __in_tgt__)` from `__atom_diffs__`
         - `matched_count` = `src_total - missing_in_target` (verified: when keys are duplicate-free, `src_total - mit == matched`; when duplicate keys exist, count matched directly during the single join or detect duplicates first).
         - Wait—because duplicate keys can inflate `matched_count` (`test_duplicate_keys` in `test_auto_stream.py`), **do not derive `matched_count` by subtraction**. Instead, compute exact counts directly in a single pass, OR materialize `__atom_diffs__` only when `mit + mis + value_mismatch_count + total_passed > 0`:
           - **Clean-table fast path (0 differences, 0 rule hits):** 1 join total (the aggregate count query returns 0 issues and returns immediately—zero temp table written!).
           - **Diff-table path (issues or rule samples exist):** If `N_queries_needed >= 2` (i.e., more than 1 mismatching column or missing rows + value diffs or pass-rule samples), materialize `CREATE TEMP TABLE __atom_diffs__ AS <joined/flagged> WHERE <has_diff_or_rule_hit>` **once** (1 join), then run all record-extraction and sample queries against the compact `__atom_diffs__` table! *(Our call for high-diff capped runs: when `mit_count >= mismatch_row_limit`, skip `__atom_diffs__` and run the single `LIMIT` query directly; otherwise cap `__atom_diffs__` via `LIMIT` when total differing rows greatly exceed `mismatch_row_limit` and no pass-rule samples require scanning further, or fall back to direct `LIMIT` queries when differing rows exceed a threshold such as `max(mismatch_row_limit * 10, 100_000)` so a systematic all-rows diff never spills millions of full-width rows to disk just to return `LIMIT 1000`.)*
           - **Result:** Clean tables pay **1 join**; tables with differences across 50 columns pay **2 joins** (1 count + 1 filtered materialization) instead of **53+ joins**, and never materialize clean matched rows (or unbounded high-diff rows on capped runs) to disk.
  2. Drop `__atom_diffs__` in a `finally` block (or let the per-compare connection close clean it up).
  3. Keep `run_with_memory` wrapping the entire compare so DuckDB spills `__atom_diffs__` to `temp_directory` if differing rows are huge.

### P1-2: Pool-Safe Parallel Source A & B Reads
- **Problem:** `ReadAhead`, `_load_sql_frames`, `compare_recon_file`, and `_load_matrix_frames` read Source A to completion before starting Source B.
- **Design:**
  1. Introduce a shared helper `_read_pair_parallel(fn_a, fn_b, *, allow_parallel: bool)` using a 2-thread `ThreadPoolExecutor`:
     - **Pool-safety guard:** Before running two DB queries concurrently, check whether `engine_a` and `engine_b` share the same underlying SQLAlchemy pool or target the same host/config with `pool_size <= 1` (`max_overflow == 0`). If `pool_size + max_overflow < 2` on a shared pool, fall back to sequential execution to avoid self-deadlock.
  2. Apply to:
     - `CompareService._compare_sql_if_large` and `ReconciliationEngine.reconcile` (`ReadAhead`): run `side_a.why_large()` and `side_b.why_large()` concurrently, passing a shared `threading.Event` (`abort_read_ahead`). As soon as *either* side exceeds `max_rows` or `max_bytes`, it sets the event so the other side stops buffering immediately and leaves its remaining cursor open for `reconcile_on_disk`—preserving the **read-once** guarantee (`test_a_large_result_is_read_once_and_never_whole`).
     - `CompareService._load_sql_frames`, `ReconciliationEngine.reconcile` (fallback load), `CompareService.compare_recon_file`, and `CompareService._load_matrix_frames`.

### P1-3: Allow `Polars + Pass Rules` to Switch to Disk
- **Problem:** When pass rules are attached, `ReconciliationEngine` replaces `PolarsBackend` with `RuleBackend` (DuckDB), yet `comparison_backend == "polars"` still blocks on-disk switching in `ReconciliationEngine.__init__` and `CompareService._compare_sql_if_large`.
- **Design:**
  1. In `ReconciliationEngine.__init__`: evaluate `self._may_switch` **after** `self._pass_rules` is resolved, allowing auto-switch whenever `backend is None or isinstance(backend, PandasBackend) or bool(self._pass_rules)` (while still keeping `SamplingBackend` in memory).
  2. In `CompareService._compare_sql_if_large`: allow auto-switch when `adv.comparison_backend == "pandas" or bool(current_pass_rules())` (with `key_columns`, `auto_stream_rows > 0`, and `sample_frac is None`).
  3. Update UI help text in `frontend/help-content.js` (and popover copy) and `tests/e2e/61-large-table-strategy.spec.ts` / `tests/unit/test_auto_stream.py` to document and test that jobs with pass rules can switch to disk even when Polars is selected.

### P2: Low-Risk In-Memory Cleanups (Polars, Pandas, Normalizer, Glue Matrix)
1. **`PolarsBackend` single horizontal `select` (`etl_framework/reconciliation/backends/polars_backend.py`):**
   - Build all per-column `mismatch_expr` expressions up front and compute `matched_count`, `missing_in_target_count`, `missing_in_source_count`, and every column's mismatch count in **one** `joined.select(...)` call.
   - Skip `joined.filter(mismatch_expr)` for any column whose count is `0`.
   - When multiple columns have mismatches and `remaining > 0`, filter once with `pl.any_horizontal([expr for col in mismatching_cols])` (capped/sliced) or iterate only over `mismatching_cols`.
2. **`TypeNormalizer` zero-copy inspection (`etl_framework/reconciliation/normalizer.py`):**
   - Replace `df = df.copy()` with `df = df.copy(deep=False)` so untouched columns are not deep-copied.
   - Replace `series.dropna()` with `first_idx = series.first_valid_index()` (`O(1)`, zero allocation) before inspecting `series.loc[first_idx]` for `Decimal` or UUID strings.
   - Replace Python `.apply(lambda x: ...)` for `Decimal` columns with `pd.to_numeric(series, errors="coerce").astype(np.float64)` (or fast list comprehension preserving `NaN` semantics) verified against existing normalizer unit tests.
3. **`PandasBackend` copy & double-normalization removal (`etl_framework/reconciliation/backends/pandas_backend.py` & `engine.py`):**
   - Remove the redundant `.copy()` on `both = merged[merged["_merge"] == "both"]` (saves one full matched-DataFrame copy).
   - Avoid running `normalize_string_columns` twice when `ReconciliationEngine._preprocess_for_compare` already normalized `case_insensitive_columns` / `whitespace_normalize_columns` (e.g., pass `already_normalized=True` or have `PandasBackend` only normalize when called standalone).
4. **AWS Glue Matrix direct DataFrame pass-through (`api/services/compare_service.py` & `etl_framework/reconciliation/data_sources.py`):**
   - In `CompareService._read_glue_table_rows` (or `_read_glue_table_df`), return the `pd.DataFrame` directly and set `{"df": df}` instead of `df.to_dict(orient="records")`.
   - Fix the latent DataFrame truthiness bug in `etl_framework/reconciliation/data_sources.py::_extract_glue_source`: replace `spec.get("df") or spec.get("data") or spec.get("rows")` with explicit `is not None` checks (`isinstance(spec.get("df"), pd.DataFrame)`).

---

## 6. Verification & Testing Strategy

- **Strict TDD:** Every change starts with a failing unit test (e.g., asserting query count / join count in `DuckDBBackend` & `RuleBackend`, asserting `difference_export.py` does not call `_load_sql_frames` / `execute_query` on large-table runs, asserting `_apply_dq_rules` does not call `execute_query` on on-disk runs, asserting parallel `ReadAhead` aborts early and reads once, asserting Glue `df` pass-through does not raise `ValueError: The truth value of a DataFrame is ambiguous`).
- **Semantic Parity Gate:** Full `pytest -n auto tests/unit/test_auto_stream.py tests/unit/test_backends.py tests/unit/test_polars_backend.py tests/unit/test_large_table_reconciliation.py tests/unit/test_compare_memory.py` must stay green.
- **Playwright E2E:** Update and run `tests/e2e/61-large-table-strategy.spec.ts` (including updated help popover / Polars+Pass-Rules behavior and large export verification).

---

## 7. Left to the Builder

- Exact SQL layout and temp-table naming for `__atom_diffs__` inside `DuckDBBackend` and `RuleBackend` (so long as it works on `duckdb>=0.10` and runs inside `run_with_memory`).
- Exact helper signature for `LargeTableReconciler.stream_mismatches` and how `difference_export.py` maps each `MismatchRecord` to `DifferenceWriter.write(...)`.
- Exact helper for inspecting SQLAlchemy pool capacity before enabling parallel A/B reads.
- Whether to land P0, P1, and P2 as separate commits/PRs in priority order (recommended) and the micro-benchmark script used to verify real wall-clock and RSS improvements before/after.
