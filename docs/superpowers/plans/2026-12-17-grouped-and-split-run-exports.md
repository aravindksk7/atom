# Grouped and Split Run Exports Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** History run downloads give reviewers a per-job grouped differences CSV (SUMMARY/DIFF/NOTE rows) or a per-job split zip with a summary.

**Architecture:** A `GroupedDifferenceWriter` with `DifferenceWriter`'s interface buckets rows per job into temp part files, counts as it goes, and assembles a grouped CSV or a zip on close. Two new export formats (`csv_grouped`, `csv_split`) route to it through one writer factory; the existing six recompute paths are untouched.

**Tech Stack:** FastAPI, SQLAlchemy, Python `csv`/`zipfile`, Alpine.js frontend, pytest, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-17-grouped-and-split-run-exports-design.md`

## Global Constraints

- `format=csv`, `parquet`, `json`, `html` output unchanged.
- New format values exactly `csv_grouped` (text/csv, `.csv`) and `csv_split` (application/zip, `.zip`).
- Grouped header exactly: `job_seq,job_name,job_status,row_type,source_rows,target_rows,difference_count,value_mismatches,missing_in_target,missing_in_source,key_values,column_name,source_value,target_value,mismatch_type,delta,relative_delta`.
- Summary header exactly: `job_seq,job_name,job_status,source_rows,target_rows,difference_count,value_mismatches,missing_in_target,missing_in_source,file`.
- `value_mismatches` = `value_diff` + `stat_diff` rows; NOTE = `job_error`/`export_incomplete`.
- No DB migration.

## Review Focus

- Job name containing `/`, `\`, `:` or spaces: zip member must be safe — test in Task 1.
- Two jobs whose names sanitise to the same string: distinct zip members (sequence prefix) — test in Task 1.
- Run with one result whose rows use another `test_name` (ad-hoc compare): rows land under that result — test in Task 1.
- Export fails mid-write: temp part dir removed — test in Task 1.
- Cell values starting with `=`/`+` (CSV injection): same `csv_safe` as flat — covered by reusing `DifferenceWriter`'s normalisation; test in Task 1.

---

### Task 1: GroupedDifferenceWriter

**Files:**
- Modify: `api/services/difference_export.py`
- Test: `tests/unit/test_grouped_difference_export.py` (create)

**Interfaces:**
- Produces: `JobInfo` dataclass (`name: str, status: str, source_rows: int|None, target_rows: int|None`); `GroupedDifferenceWriter(path: Path, layout: Literal["grouped","split"], jobs: list[JobInfo])` with `write(row)`, `row_count`, `close()`, context manager; `GROUPED_FIELDS`, `SUMMARY_FIELDS` lists; `jobs_for_run(run) -> list[JobInfo]` (results sorted by id, status = `effective_status`).

- [ ] Step 1: tests: grouped order/SUMMARY counts/NOTE row_type; zero-row job has SUMMARY with 0; unknown test_name appended with blank status; single-job remap; split zip members `00_summary.csv`, `01_<name>_<STATUS>.csv`, header-only for zero rows; sanitising + collision suffix `_2`; temp dir gone after close and after exception; `=cmd` cell prefixed like flat.
- [ ] Step 2: run, expect ImportError.
- [ ] Step 3: implement. Part files are flat `DIFFERENCE_FIELDS` CSVs via `DifferenceWriter(part, "csv")` so normalisation is shared; temp dir `path.parent / f".{path.name}.parts"`; on `__exit__` with exception, remove temp dir and partial output.
- [ ] Step 4: tests pass. Step 5: commit.

### Task 2: Format plumbing

**Files:**
- Modify: `api/services/difference_export.py` (`validate_difference_format`, `media_type_for`, `export_filename`, `write_stored_differences`, `write_recomputed_differences`, new `open_difference_writer(path, fmt, run)`), `api/schemas.py:1808-1815`, `api/routes/runs.py` (`export_run_csv` gains leading `job_seq`, results sorted by id)
- Test: `tests/unit/test_grouped_difference_export.py`

- [ ] Step 1: tests: validate accepts both; media types; filename suffixes; `write_stored_differences(db, run, "csv_grouped")` on in-memory DB gives grouped file; `DifferenceExportRequest(format="csv_split")` valid; `/export` header starts `job_seq`.
- [ ] Step 2–4: fail, implement, pass; also run `tests/unit/test_difference_export.py tests/unit/test_difference_export_jobs.py tests/unit/test_full_differences_export.py` unchanged-green.
- [ ] Step 5: commit.

### Task 3: History UI

**Files:**
- Modify: `frontend/partials/tab-history.html`, `frontend/index.html` (same block), `frontend/features/compare.js` (poll fallback suffix `.zip` for `csv_split`), `frontend/features/history.js` (popover state + `downloadRunDifferencesCsv(run)`), `frontend/help-content.js`
- Test: `tests/e2e/04-history.spec.ts`

- [ ] Popover with two radios (`data-testid="history-diff-layout-grouped"` / `-split`), Download button `history-diff-download-btn`; trigger `history-all-differences-csv-btn` labelled `'All differences ' + differenceExportLabel(id,'csv_grouped'|'csv_split')`-aware text; one-job runs download `csv_grouped` directly.
- [ ] E2E: choose split → download filename ends `.zip`; grouped → `.csv` with header `job_seq,`. Commit.
