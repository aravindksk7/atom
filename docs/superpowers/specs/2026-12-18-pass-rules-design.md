# Pass rules for reconciliation - Design

## Why

Source often holds production data and target holds test data. Some differences
are expected every time: load timestamps, masked values, generated IDs,
trimmed or recalculated columns, rows the test subset never had. Accepting a
difference applies to one run only, so these jobs fail again on the next run
and in the GitLab pipeline.

A **pass rule** describes an expected difference once. While the rule is
enabled and attached to a job, matching differences count as pass on every run
of that job, however it is launched.

## Goals

- Reusable named rules with an on/off switch, attached to jobs by name.
- Cover dates, masking, generated values, environment values, text shape,
  numbers, blanks, code mappings, calculated columns, conditions, masked or
  reformatted keys, and one-sided rows.
- Same outcome for every comparison strategy, job source and launch route.
- Everything a rule passed stays visible: counted per rule, with samples.

## Non-goals

- Ad-hoc Compare tab runs. Rules attach to jobs; save the comparison as a job.
- Fixing randomly masked keys. Those rows cannot be paired.
- Raw SQL in rules.

## Anti-goals

- A rule silently hiding a defect. A missing rule, an unresolved variable or an
  invalid formula stops the job with an error. A rule whose column is not in
  the data does nothing and adds a warning, so the differences still fail.

## Approaches considered

1. **Filter differences after the comparison.** Small, but only the first
   `mismatch_row_limit` differences are kept, so counts and status are wrong on
   large jobs. Rejected.
2. **Rewrite columns before the comparison** (as comparison profiles do).
   Cannot express checks that need both sides or other columns. Rejected,
   except for key clean-up, which has to happen before rows are paired.
3. **Evaluate rules inside the comparison, in DuckDB.** One implementation
   serves in-memory, streaming and pushdown jobs. Chosen.

## Design

**Rule** = `scope` + `columns` + `check` + optional `condition`.

| Scope | Effect |
|---|---|
| `value` | a differing cell passes when the check passes |
| `key` | clean-up applied to key columns on both sides before pairing |
| `missing_in_target` / `missing_in_source` | a one-sided row passes when the condition is true; the condition is required |

Value checks: `always`, `both_present`, `date`, `mask`, `value_map`,
`same_text`, `number`, `equivalent_values`, `formula`.

**Check equal values too.** Rules normally look at differences only, so an
unmasked production value that is identical on both sides would look like a
match. With `check_equal_values` (default on for `mask` in the UI) equal cells
must satisfy the check as well; failures are reported as `rule_violation`.

**Formula language.** Parsed with Python's `ast`, restricted to an allow-list,
and compiled to DuckDB SQL. No user text reaches SQL except as quoted literals.
A value that cannot be converted gives "not passed", never an error.

**Wiring.** `RunExecutor` resolves the job's rules and activates them in a
context variable around the job; `ReconciliationEngine` reads it. That covers
database, file, multi-file, BO, API and Compare jobs with one hook. Pushdown
still skips matching buckets, except with key rules or `check_equal_values`,
which need every row and therefore stream.

**Evidence.** `mismatch_summary.pass_rules` stores each rule's definition,
counts, by-column counts and up to five samples. The difference export rebuild
uses those stored definitions, so it matches the run even after a rule edit.

**Wiring in the UI.** A Pass Rules tab (list, switch, editor, try-it panel), a
picker in the job editor, and results in run detail and reports.

**GitLab.** The pipeline launches server-side jobs and gates on the stored
status, so rules apply with no pipeline change. The CI trigger token gets no
access to the rule endpoints.

## Defaults chosen without asking

- Missing-row rules need a condition; "always pass" needs explicit columns.
- A rule's name cannot change; a rule attached to a job cannot be deleted.
- Rules are tried in attached order and the first that passes gets the credit.
