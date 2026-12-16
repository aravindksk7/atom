# Grouped and Split Run Exports — Design

## Intent

A History run holds one result per comparison/reconciliation job. Its CSV
downloads are flat today: "All differences CSV" is one long table whose only job
marker is `test_name`, with no per-job totals. A results reviewer has to filter
or pivot to see which jobs failed and by how much.

Goal: let the reviewer assess each job at a glance, by either

- **Consolidated (grouped)** — one CSV with each job's rows together, led by a
  SUMMARY row holding that job's status and counts (layout "B" picked by the user:
  group columns plus a `row_type` column, so the file stays a proper table that
  Excel filters and pivots work on), or
- **Split** — a `.zip` with `00_summary.csv` plus one CSV per job.

## Goals / non-goals / anti-goals

Goals
- History run detail: "All differences CSV" lets the user choose grouped (default)
  or split (.zip). A run with one job skips the choice and downloads grouped.
- "Export CSV" (one row per job already) gets a `job_seq` column so it lines up
  with the grouped differences file.
- Summary counts always match the rows actually in the file (export recomputes
  from live sources, so stored counts can drift).

Non-goals
- Parquet and JSON (NDJSON) exports stay flat.
- Compare-tab downloads (they use the same `downloadAllDifferences`) keep flat CSV.
- No change to the full HTML report.

Anti-goals
- Breaking API consumers: `format=csv` keeps producing today's flat file byte for
  byte. The Load-all-differences feature (json) and CI scripts are untouched.
- `#` comment/banner rows (layout "A", rejected): not a real table.

## Approaches considered

1. **Writer groups as it writes (picked).** A grouping writer buckets each row by
   job into a temporary flat part file, counts per job as it goes, and on close
   assembles either the grouped CSV or the zip. None of the six recompute paths
   change; counts match rows by construction. Cost: rows are written twice to
   local disk.
2. Post-process the finished flat file. Simpler to bolt on, but reads/writes every
   row twice and only works off CSV.
3. Summary from stored `TestResult` counts written up front. Cheapest, but the
   summary can disagree with the recomputed rows beneath it — rejected because it
   defeats the reviewer's purpose.

## Design

### Formats

Two new export format values, accepted everywhere `csv` is today
(`validate_difference_format`, `DifferenceExportRequest.format`,
`DifferenceExportStatusOut.format`, `GET /differences/download?format=`):

| format        | output                     | media type        | suffix |
|---------------|----------------------------|-------------------|--------|
| `csv_grouped` | one grouped CSV            | `text/csv`        | `.csv` |
| `csv_split`   | zip of per-job CSVs        | `application/zip` | `.zip` |

Encoding the layout in `format` (vs. a new column) needs no DB migration, and the
existing reuse logic in `create_or_reuse_export_job` already keys on `format`, so
a grouped export is never served for a split request. (`format` is `String(20)`;
both values fit.)

### Job identity and order

- Jobs are the run's `TestResult`s in `id` order; `job_seq` is 1-based in that order.
- Rows are matched to a job by `test_name == result.query_name`.
- A run with exactly one result: every row belongs to that job whatever its
  `test_name` (ad-hoc compare runs label rows with `label_a`, not `query_name`).
- A `test_name` matching no result becomes an extra job appended after the known
  ones, status blank. (Builder's call; keeps rows from vanishing.)
- Results sharing a `query_name` (a job that ran twice in one run) cannot be told
  apart from rows, so they are one job: source/target rows summed, worst status
  kept (ERROR > FAILED > CANCELLED > SLOW > PASSED).
- Jobs with zero rows still appear (SUMMARY row / header-only file).

### Grouped CSV columns

```
job_seq,job_name,job_status,row_type,source_rows,target_rows,difference_count,
value_mismatches,missing_in_target,missing_in_source,
key_values,column_name,source_value,target_value,mismatch_type,delta,relative_delta
```

- `row_type`: `SUMMARY` (one per job, first in its group), `DIFF` (a difference),
  `NOTE` (a `job_error` / `export_incomplete` row — explains, is not a difference).
- `job_name`, `job_seq`, `job_status` repeat on every row so filters work.
- `job_status` = the result's `effective_status` (respects overrides); for an
  unknown job: blank.
- Count columns are filled on SUMMARY rows only:
  - `source_rows`, `target_rows`: from the stored result (recompute doesn't track them).
  - `difference_count`: DIFF rows written for the job (excludes NOTE rows).
  - `value_mismatches` = `value_diff` + `stat_diff` rows; `missing_in_target`,
    `missing_in_source` = rows of those types. All from rows written.
- DIFF/NOTE rows carry the existing difference fields (`key_values` JSON text etc.),
  normalized exactly as the flat CSV does (`csv_safe`, blank for NaN).

### Split zip

```
<report-base>_<shortid>[_<export_id>].zip
├─ 00_summary.csv
├─ 01_<job_name>_<STATUS>.csv
└─ ...
```

- `00_summary.csv` columns: `job_seq,job_name,job_status,source_rows,target_rows,
  difference_count,value_mismatches,missing_in_target,missing_in_source,file`.
- Per-job file: today's flat `DIFFERENCE_FIELDS` columns, header always present.
- File name: `NN_` (zero-padded to the job count's width, min 2) + job name made
  filesystem-safe (`[^A-Za-z0-9._-]` → `_`, max 80 chars) + `_STATUS` (omitted when
  blank). The `NN_` prefix keeps names unique after sanitising.

### Writer

`GroupedDifferenceWriter(path, layout, jobs)` in `api/services/difference_export.py`,
same interface as `DifferenceWriter` (`write`, `row_count`, `close`, context manager).
`jobs` = ordered list of `JobInfo(name, status, source_rows, target_rows)` built from
`run.results`. Part files live in a temp dir next to `path` and are removed on close
(also on error). `row_count` counts rows written (as today), so the
`_minimum_export_rows` reuse check keeps working.

`DifferenceWriter` construction is centralised in a factory
`open_difference_writer(path, fmt, run)` used by `write_stored_differences` and
`write_recomputed_differences`, returning the grouped writer for the two new
formats.

### Export CSV

`GET /api/runs/{id}/export` gains a trailing `job_seq` column (results in `id` order). Last, not first, so consumers reading by column position (`atom report --format csv`) keep working.
No other change.

### UI (History run detail)

"All differences CSV" opens a small popover:

```
◉ One file, grouped by job
○ One file per job + summary (.zip)
  3 jobs · 2 failed
                    [ Download ]
```

Download calls the existing `downloadAllDifferences(runId, format)` with
`csv_grouped` or `csv_split`. With one job, clicking downloads `csv_grouped`
directly. Busy/Retry labelling keeps working per format. Fallback file suffix in
the poller learns `.zip`. Help content (`frontend/help-content.js`) mentions the
choice. `frontend/index.html` carries a copy of the History partial and is
updated the same way.

## Testing

- Unit: grouped writer (order, SUMMARY counts, NOTE rows, zero-row jobs, single-
  result remap, unknown job), split writer (zip contents, names, collisions),
  format validation/media/filename, Export CSV `job_seq`, flat CSV unchanged.
- Route: `/differences/download?format=csv_grouped|csv_split` on a stored-complete run.
- E2E (Playwright, History): popover choice downloads a `.csv` / `.zip`.

## Left to the builder

Popover styling consistent with existing History controls; exact test fixtures.
