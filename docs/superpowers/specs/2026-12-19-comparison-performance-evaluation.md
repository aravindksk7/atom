# Comparison performance: evaluation of the research and of 1.9.0

**Date:** 2026-12-19
**Evaluates:** the "Questioning Comparison Decisions" research, and release 1.9.0, which implements part of it.

All numbers were measured on one Windows machine (24 logical processors, 46 GB) with synthetic data on DuckDB 2.0.0,
Polars 2.1.0 and pandas 3.1.1. Timings are from one or two runs, so treat small differences as noise. Web research was
cut short by a usage limit and verified nothing; no conclusion here rests on it.

## Conclusion

The research found the right places but misjudged the main problem. On servers with
little memory the wide full join does not run slowly. It fails. Joining keys and row hashes first, then comparing only rows that may differ, fixes that. The largest
speed gain is fetching through Arrow, which 1.9.0 excluded. It now exists for Oracle, switched off by default.

## Verdict on each proposal

| Proposal | Claimed | Found | Verdict |
|---|---|---|---|
| Skip record queries for columns without differences | part of 5–25x | Correct, cheap | Keep (1.9.0) |
| One join into a table of differing rows | 5–25x | Fewer joins, but the first join is still full width and fails at 1 GB | Keep, behind the hash step |
| One Polars `select` for all columns | 4–15x | 0.139 s to 0.096 s at 500k x 150; whole comparison 0.65 s | Harmless, small |
| `first_valid_index` is O(1) | free | It scans the column. With repeated row labels it also left Decimals unconverted | Fixed |
| Boolean filter gives a view of `both` | 35–45% less memory | Always a copy; dropping the second copy is right | Keep |
| Native DuckDB tables instead of Parquet files | 40% less disk I/O | Native load slower (1.30 s against 0.80 s), 16% smaller | Do not do it for speed |
| Parquet cannot hold HUGEINT | – | Confirmed: silently becomes DOUBLE | Keep the text workaround |
| Move large in-memory runs to pushdown | 10–100x | Oracle fails with ORA-01489 at 100 columns of 40 characters; meaning of keys and types also changes | Do not do it |
| Read both sources at once | 40–50% of fetch time | Sound; not measured here | Keep (1.9.0) |

## Full join against hash first

What a job gets, with memory shared between comparisons as in production (1,000,000 rows x 100 columns, 10 rows differ):

| Job limit | Memory for all comparisons | Full join (1.9.0) | Hash first |
|---|---|---|---|
| 1 GB | 8 GB | `CompareMemoryExceeded` | 8.5 s |
| none | 1 GB | `CompareMemoryExceeded` | 15.2 s |
| none | 2 GB | `CompareMemoryExceeded` | 10.6 s |
| none | 8 GB | 1.8 s | 1.9 s |

Unless configured, comparisons share half of the server's memory, so 2 GB is a 4 GB server. At 1 and 2 GB without a job
limit, hash first also needed the second attempt, which takes all comparison memory and makes other comparisons wait.

Effect of the share of differing rows, with a fixed DuckDB limit, 30 columns with differences and no second attempt:

| Memory | Rows that differ | Full join (1.9.0) | Hash first |
|---|---|---|---|
| 1 GB | none | out of memory | 1.97 s |
| 1 GB | 300 | out of memory | 2.49 s |
| 1 GB | 10% | out of memory | 6.32 s |
| 1 GB | 30% | out of memory | out of memory |
| 8 GB | none | 1.56 s | 1.72 s |
| 8 GB | 300 | 3.08 s | 1.98 s |
| 8 GB | 10% | 1.83 s | 2.60 s |
| 8 GB | 30% | 1.82 s | 2.83 s |

With plenty of memory, the hash step costs about 10% when nothing differs and 40–55% when many rows do, and saves about a
third when few rows differ in many columns. Expect the percentages, not the seconds, to carry over to larger tables. Above
20% differing rows the step is wasted, because the full join runs anyway.

The hash only chooses which rows to compare; those rows are compared value by value with the same code. A difference
could be missed only if two different values had the same 64-bit hash, or the row hashes built from them collided. The step is skipped when blanks do not equal
blanks, when a pass rule needs every row, and when column types differ between the sides in a way the hash cannot follow.

## Defects in 1.9.0, now fixed

| Defect | Effect |
|---|---|
| In-memory DQ rules saw converted values | `date_range` on timestamps never reported anything; Decimal sets and UUID patterns gave false violations |
| On-disk DQ rules saw the comparison's rows | Rules on excluded or source-only columns were skipped without a message |
| On-disk `no_whitespace` trimmed spaces only | Tabs and newlines passed |
| On-disk numeric rules on dates | False violation |
| Source could not be read again for DQ rules | Job passed with its rules unchecked; it now ends as ERROR and keeps the comparison |
| Export of an automatically switched run used other rules | Rows with blank keys exported as missing although the run paired them |
| Export of whole numbers above 64 bits | Crashed |
| Export ran out of memory | No second attempt with all memory, unlike the run |
| Tolerance 0 in exports | Read as 1e-9 |

An older defect in pushdown is fixed too: the rows `("a|vb", "c")` and `("a", "b|vc")` gave the same text and so the same
hash, which could hide a real difference. `|` inside a value is now doubled.

## Oracle through Arrow

`ATOM_ORACLE_ARROW=1` makes batched Oracle reads use the driver's Arrow interface (`etl_framework/db/oracle_arrow.py`).
Two tables of 200,000 rows x 41 columns, whole streaming comparison: 10.6 s before, 3.5 s with Arrow, same result.

The frames equal those of `pd.read_sql` in names, types and values, checked against a live database for 48 column types
and value ranges. The driver's own defaults would not have been safe:

- A `NUMBER` without precision, or with more than 18 digits, arrives as DOUBLE and loses digits above 2^53. The query
  therefore also asks for such values as text, and only for those that are too large.
- `TIMESTAMP '9999-12-31'` silently becomes the year 1816 in nanoseconds. Microseconds are requested instead.
- Requesting a decimal or integer type silently corrupts numbers that do not fit. Neither is used for such columns.

One known difference: when one batch of a column holds both fractions and whole numbers above 64 bits, the values are
doubles. The ordinary read keeps `int` and `Decimal` objects there.

Any problem before the first batch falls back to the ordinary read. Reads that are not batched, such as a plain
in-memory comparison with switching to disk turned off, do not use Arrow.

## Oracle time zones, now fixed

The driver drops the offset of `TIMESTAMP WITH TIME ZONE`, so 03:00 +02:00 and 03:00 +00:00 were read as the same time.
Real differences were missed, and the same instant written with another offset was reported as a difference. Named zones
such as `Europe/Paris` failed with DPY-3022, and `WITH LOCAL TIME ZONE` values came in the database's own zone.

Queries with such columns are now wrapped so that Oracle converts them to UTC (`etl_framework/db/oracle_time_zones.py`).
This costs one extra parse per Oracle query. Results change for existing jobs: values show in UTC, hidden differences
appear, and false ones disappear. A data quality rule on such a column now checks the UTC time.

## Blank keys, now the same everywhere

pandas pairs rows with a blank key with each other. Polars and the on-disk strategies did not, so such rows were reported
as missing on both sides. Pushdown did either, depending on whether another row in the same bucket differed. Now all pair
them. With 1,000,000 rows x 30 columns and three kinds of keys this cost nothing measurable, at 1 GB and at 8 GB.

Many blank keys multiply: 100,000 on each side make 10 billion pairs. Above 10 million pairs, Polars and comparisons on
disk keep reporting the rows as missing and log a warning. pandas has no such limit.

## Next, in order

1. **Fetch SQL Server and PostgreSQL through a columnar driver too**, if their fetch time matters. Oracle is done, see below.
2. **Make Oracle pushdown work on wide tables.** Hash groups of columns, then hash those hashes. Today the run falls back
   to streaming with a warning (`pushdown`) or an info message (`auto`).
3. **Read both Matrix sources at once when both use a saved configuration.** 1.9.0 leaves that usual case sequential,
   because both would share one database session. Resolve the configurations first, then read.
