# Comparison profiles and legacy result import

A **comparison profile** tells a multi-file reconciliation job how to read report files and how to
compare their columns. The **legacy result import** builds jobs with profiles from the result files of
a legacy comparison tool.

## When to use a profile

Use one when report files have a banner above the header, when values differ only in formatting
(`4` and `4.000000`), when only the date part of a timestamp should match, or when some columns may
differ without failing the report.

Jobs without a profile behave exactly as before.

## Profile settings

| Setting | Values | Meaning |
|---|---|---|
| Header row | Detect / First line / Skip N lines | Detect skips leading lines where at least half of the cells are blank (a banner). |
| Read every column as text | on / off | Keeps leading zeros, `NA`, and empty cells as text. Recommended for report files. |
| Default matcher | None / Same(N) / Equals | Used for columns that are in both files, are not keys, are not INFO and have no matcher of their own. |
| Column matchers | per column | See below. Column names match ignoring case, spaces and punctuation. |
| INFO columns | list | Removed from the comparison. Their differences are listed in results and never fail a row. |

### Matchers

| Matcher | Compares | Example |
|---|---|---|
| `equals` | the exact text | `4.000000` and `4.0` differ |
| `same(N)` | numbers rounded half-up to N decimals; any other text exactly | `10.1234` and `10.1230` are equal at 3 decimals; `24.1449` and `24.1444` differ |
| `substring(start,end)` | `text[start:end]` | `substring(0,10)` of `30/11/2026 01:10:38 PM` is `30/11/2026` |

Key columns are never transformed. A matcher on a key column is ignored with a warning.

## Discovery options

- **Search sub-folders**: per side, finds files below the folder.
- **Token filters**: `token=value` lines. After files are found, only files whose filename token equals
  the value are kept. A date variable can be formatted: `date={{business_date:%Y%m%d}}`.

`{{name:format}}` works for date variables anywhere variables are accepted; the format is a Python
`strftime` format. Plain `{{name}}` is unchanged.

## Dry run

In the job editor (Settings tab, multi-file) press **Dry run on this pair**. Atom compares the chosen
file pair with the current settings and shows row counts, matched / source-only / target-only /
value differences, the matchers applied, INFO differences, the first differing rows and the columns
that were read. Nothing is saved. Column names such as `Unnamed: 0` mean the header row is wrong.

## Legacy result import

Launch -> Job Catalog -> **Import legacy results**.

1. Choose the result HTML files. Optionally choose the inventory sheet (`.csv` or `.xlsx` with the columns
   Report Name, Report Type, Primary Keys, Columns ignored, Timestamp ignored).
2. Enter the server folders that hold the expected and candidate files, and the legacy folders they
   replace (**Preview** suggests them after the first run).
3. Optionally pin runs to a date variable. Create it first under Config -> Custom Variables.
4. Choose the matcher for columns the result files do not list, and whether to read as text.
5. Press **Preview**. Each row shows the job name, the legacy configuration, how many files were found
   on each side, warnings and differences from the inventory. Folders outside the allowed server
   folders and patterns that match no file are errors.
6. Tick the overwrite confirmation if jobs with the same names exist, optionally create a job
   selection, and press **Import**.

Import uses the jobs from the last preview. If you change a file, folder or option after
**Preview**, the dialog says the preview is out of date and **Import** stays disabled until you
preview again. Importing the same result files again marks the rows **will update**; tick
**Overwrite N existing job(s)** to replace them. Result files with the same configuration (keys,
files and profile) are imported once; the extra copies are listed as skipped.

One job is created per expected file name (`TRADE_I2_20261130.csv` becomes job `TRADE_I2` with the pattern
`TRADE_I2_{date:%Y%m%d}.csv`). A date in the file name is matched as a token; without a date variable
all dates found are compared.

## Reading results

History -> run -> expand "N of M file pair(s) passed": each pair shows its status, the matchers applied,
warnings and INFO differences. The downloadable HTML report shows the same.

Atom's `matched` count includes rows with value differences; a legacy "match" is a fully equal row.

## API

| Route | Purpose |
|---|---|
| `POST /api/jobs/preview-comparison` | dry run of one file pair |
| `POST /api/jobs/legacy-import/preview` | build and validate jobs from result files |
| `POST /api/jobs/legacy-import/commit` | save previewed jobs (`confirm_overwrite` required when jobs exist) |
| `POST /api/jobs/preview-file-mapping` | now honours `recursive` and `filters` |

Job parameters:

```json
{
  "source_mode": "multi_file",
  "file_mapping": {
    "strategy": "explicit", "match_on": ["date"],
    "source": {"kind": "local", "root": "/data/expected/EOD", "pattern": "R_{date:%Y%m%d}.csv", "recursive": false},
    "target": {"kind": "local", "root": "/data/candidate/EOD", "pattern": "R_{date:%Y%m%d}.csv"},
    "filters": {"date": "{{business_date:%Y%m%d}}"}
  },
  "comparison_profile": {
    "header_row": "auto", "read_as_text": true,
    "default_matcher": {"type": "same", "digits": 3},
    "matchers": {"Clearing Date": {"type": "substring", "start": 0, "end": 10}, "PV01": {"type": "equals"}},
    "info_columns": ["Trade Id"]
  }
}
```

## Known limits and unverified behaviour

- The result files observed so far showed three matcher kinds (`Equals`, `Same (n)`, `Substring begin,end`).
  Other kinds make the import report an error naming the matcher.
- The rounding rule of `same(N)`, the text rule of `equals`, the default matcher for unlisted columns and
  the label for an expected-only row are taken from the legacy tool's documentation or inferred; the
  parity tests mark them `assumed`. Run `python -m pytest tests/parity -k assumed` to see them.
- Local folders only; the dry run supports the explicit mapping strategy only; reader options apply to
  `.csv` files only.
- The dry run needs the job's key columns (a run can fall back to the launch settings' keys, which the
  dry run does not know) and uses the default tolerance and null handling, not a launch's overrides.
- Each pair stores both input files for the run (artifacts). Check disk use before scheduling many reports.
