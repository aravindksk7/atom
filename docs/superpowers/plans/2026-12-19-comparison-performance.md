# Comparison Engine Performance & Memory Reliability — Implementation Plan

> Execute all tasks in order, following strict TDD (failing test first -> confirm fail -> minimal implementation -> confirm pass -> commit), reporting task progress percentages (`%`), and running pytest in parallel via `.venv\Scripts\pytest.exe -n auto`.

**Approved Spec:** `docs/superpowers/specs/2026-12-19-comparison-performance-design.md`

## Global Constraints
- **DuckDB compatibility:** All SQL must work on `duckdb>=0.10` (`CREATE OR REPLACE TEMP TABLE`, `DROP TABLE IF EXISTS`, `FILTER`, `HISTOGRAM`, `STDDEV_SAMP`, `QUANTILE_CONT`). Never call DuckDB `fetchall()` on queries that can return `TIMESTAMPTZ` (`pytz` is not installed); always fetch via pandas (`result.df()` / `result.fetch_df_chunk(...)`) and cast `HUGEINT`/`UHUGEINT` to `VARCHAR` before converting to pandas.
- **Memory sharing:** Every DuckDB compare, streaming export, and DQ query must run inside `run_with_memory(con, work, limit)` (`etl_framework/reconciliation/compare_memory.py`).
- **Semantic parity:** All existing invariants in `tests/unit/test_auto_stream.py` must stay green. Do NOT auto-escalate `in_memory` to `pushdown`, do NOT replace Parquet batch staging in `LargeTableReconciler`, and do NOT implement deferred P3.
- **Git hygiene:** Stage only files belonging to this work; leave unrelated untracked files alone.
- **Shell:** Windows PowerShell 5.1 (`;` not `&&`, `.venv\Scripts\python.exe`, `.venv\Scripts\pytest.exe`).

## Tasks
- **Task 0:** Save this plan and commit `docs/superpowers/specs/2026-12-19-comparison-performance-design.md` + `docs/superpowers/plans/2026-12-19-comparison-performance.md`.
- **Task 1 (P0-1):** Skip zero-difference column and empty missing-row record queries in `DuckDBBackend` (`etl_framework/reconciliation/backends/duckdb_backend.py`, `tests/unit/test_backends.py`).
- **Task 2 (P1-1):** Materialize compact filtered temp table `__atom_diffs__` for multi-query mismatch/sample extraction in `DuckDBBackend` and `RuleBackend`, with clean-table 1-join fast path, single-query fast path, and high-diff capped guard (`duckdb_backend.py`, `rule_backend.py`, `tests/unit/test_backends.py`, `tests/unit/test_auto_stream.py`).
- **Task 3 (P0-2):** Add `DuckDBBackend._iter_rows`, `stream_relation_mismatches`, `RuleBackend.stream_relation_mismatches`, `LargeTableReconciler.stream_mismatches`, and bounded-memory streaming export routing in `api/services/difference_export.py` (`tests/unit/test_streaming_difference_export.py`).
- **Task 4 (P0-3):** Add `DQEngine.evaluate_duckdb` with strict pandas parity (including `unique` duplicate-NULLs, `STDDEV_SAMP`, `QUANTILE_CONT`, RE2 `match_regex` and non-ISO `date_range` projected-column fallbacks, and 1-2 column projection for Python/scipy rules), `on_source_staged` reuse in `LargeTableReconciler`, and in-memory source DataFrame reuse in `RunExecutor._apply_dq_rules` (`tests/unit/test_dq_duckdb.py`).
- **Task 5 (P1-2):** Add pool-safe `can_read_in_parallel`, `read_pair`, and `stop_event` early-abort support in `etl_framework/reconciliation/read_ahead.py`, wired into `ReconciliationEngine` and `CompareService` (`tests/unit/test_parallel_loading.py`).
- **Task 6 (P1-3):** Allow `Polars + Pass Rules` to switch to disk in `ReconciliationEngine.__init__` and `CompareService._compare_sql_if_large`; update help copy in `frontend/app-help.js` and `frontend/help-content.js`; update `tests/unit/test_auto_stream.py` and `tests/e2e/61-large-table-strategy.spec.ts`.
- **Task 7 (P2):** Single-`select` batching in `PolarsBackend`, shallow copy + `first_valid_index` + fast `Decimal` conversion in `TypeNormalizer`, remove extra `.copy()` and double normalization in `PandasBackend` / `ReconciliationEngine`, and direct DataFrame pass-through + truthiness fix for AWS Glue Matrix sources (`compare_service.py`, `data_sources.py`).
- **Final Verification Gate:** Run targeted unit tests via `.venv\Scripts\pytest.exe -n auto`, run Playwright E2E `tests/e2e/61-large-table-strategy.spec.ts`, and verify `git status -s` and `git log`.
