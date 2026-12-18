# Pass rules for expected differences

A **pass rule** describes a difference you expect between source and target. While the rule is on and
attached to a job, matching differences count as pass on every run of that job: manual, scheduled, or
started from a GitLab pipeline.

Use pass rules when source holds production data and target holds test data, so some columns can never
match: run dates, masked names, generated IDs, recalculated or shortened values.

## Set up a rule

1. Open **Setup > Pass Rules** and choose **Add Pass Rule**. Start from an example if one fits.
2. Choose what differs, name the columns (`*` means every compared column), and choose a check.
3. Enter sample values and use **Try these values**. The answer comes from the same code that runs the job.
4. Save, then attach the rule: **Launch > Edit job > Pass Rules**, or in **Save Compare as Job**.

Pass rules work for reconciliation, api_reconciliation and compare jobs. They do not apply to a one-off
run in the Compare tab; save the comparison as a job first.

## What a rule can cover

| What differs | Effect |
|---|---|
| A value differs | The difference passes when the check passes. |
| Keys are written differently | Key values are cleaned on both sides before rows are paired. |
| A row is missing in target, or in source | The row passes when the condition is true. The condition is required, so lost rows are not hidden. |

| Check | Passes when | Typical use |
|---|---|---|
| Date or time | both sides hold a date: any date, the same day, within N hours, or shifted by N hours | run date, load time, time zone |
| Masked value | target matches a pattern, optionally with the same length | `X+`, `.*@example[.]com` |
| Same text after clean-up | both are equal after trim, spaces, case, leading zeros or a maximum length | padding, shorter target column |
| Same number | both are equal after a factor, rounding or tolerance | rounding, cents to euros |
| Number within a percentage | target is at most N% of source above or below it | recalculated amounts, exchange rates |
| Mapped values | the pair is in your list; an empty side stands for a blank or NULL, and text that contains `=` goes in double quotes | `M = Male` |
| Equivalent values | both values are in your list | blank, `N/A`, `NULL` |
| Both sides have a value | neither side is blank | generated IDs |
| Formula | your expression is true | calculated columns |
| Always pass | always | only when nothing can be checked |

Prefer the check that says the most. "Always pass" also hides a blank or broken value.

### Masked columns

A production value that was copied without masking is equal on both sides, so a normal comparison calls it
a match. Keep **Also check values that are equal** on for masked columns. Such values then count as
differences with the type `rule_violation`.

### Percentage threshold

**Number within a percentage** compares each value, not the column total. With a threshold of 5, a source of
200 passes for any target from 190 to 210, limits included. Both sides must be numbers: text and blanks fail,
and a source of 0 passes only for 0. With `*` the rule covers every numeric column. In the API the check is
`{"type": "percent", "percent": 5}`.

## Formulas and conditions

In a formula, `source` and `target` are the two values of the rule's column. `source.net` reads another
column, and `source['Sales Region']` reads one with a space in its name.

```text
target == round(source.net * 1.2, 2)
target == left(trim(source), 20)
target == add_days(source, 1)
target.status in ['NEW', 'OPEN'] and not is_blank(source)
```

Operators: `+ - * / %`, `== != < <= > >=`, `in`, `and`, `or`, `not`.

Functions: `trim upper lower left right substring replace length strip_zeros digits contains starts_with
ends_with concat matches number round abs floor ceil date datetime add_days add_hours days_between
hours_between minutes_between year month day is_blank coalesce`.

A **condition** uses the same language and limits a rule to some rows, for example
`source.kind == 'live'`. A row-missing rule can read only the side that has the row.

Rules may contain job variables such as `{{run_date}}`. A variable without a value stops the job with an error.

## Read the result

**History > run detail** shows how many differences each rule passed, with samples, plus rules that are
off and warnings. Each download carries the same facts:

| Download | What it says about rules |
|---|---|
| Report, full HTML report | a Pass rules line below each job: counts, samples, rules that are off, warnings |
| Export CSV | columns `passed_by_rules`, `rule_violations`, `pass_rules` at the end of each job's row |
| All differences CSV, grouped or zip | the same three columns on each job's summary row |
| Excel (`/api/runs/{id}/mismatches/download?format=xlsx`) | a Pass Rules sheet, and two columns on the Summary sheet |
| Markdown summary, JUnit | one line per rule |

The columns are blank for a job without rules; `0` means rules ran and passed nothing. Difference rows
list only what is left, so a difference that a rule passed is not among them. A value that is equal on
both sides but breaks a rule is listed as `rule_violation` and counted in `value_mismatches`.

- A rule that is **off** does nothing, and the differences fail again.
- A rule naming a column that is not compared does nothing and adds a warning.
- If several rules fit a difference, the first one in attached order gets the credit.
- A rule that is attached to a job cannot be deleted, and a rule's name cannot change.

## GitLab

No pipeline change is needed. The pipeline starts jobs on the server, the server applies the attached
rules, and the pipeline exits on the resulting status. A `ci_trigger` token can run jobs that use rules,
but it cannot read or change the rules.

## Move rules between servers

**Import/Export** has a Pass Rules type. Exporting a job includes its rules automatically.

## API

| Call | Purpose |
|---|---|
| `GET /api/pass-rules` | List rules and the jobs that use them |
| `POST /api/pass-rules` | Create a rule |
| `GET`, `PUT`, `DELETE /api/pass-rules/{id}` | Read, change or delete a rule |
| `POST /api/pass-rules/validate` | Check a definition |
| `POST /api/pass-rules/try` | Try a definition on sample values |

```json
{
  "name": "Masked customer",
  "enabled": true,
  "definition": {
    "scope": "value",
    "columns": ["customer_name"],
    "check": {"type": "mask", "pattern": "X+", "same_length": true},
    "condition": "source.kind == 'live'",
    "check_equal_values": true
  }
}
```

Attach rules to a job with `"pass_rules": ["Masked customer"]`. Updating a job without
that field keeps its rules; an empty list detaches them.

## Speed with many rules and large tables

Rules run inside DuckDB, only on cells that differ (or on every cell with **Also check values that are
equal**). Comparing 4 million rows of 30 columns, of which 5 differ, took 2.0 s without rules, 2.8 s with 5,
3.4 s with 25, and 4.3 s with 5 plus ten `*` rules (8 threads, without the time to read the databases).

- Name the columns in a rule. `*` tests the rule on every column that differs.
- Exclude a column that never needs a check instead of giving it an "Always pass" rule. It is then not read
  or compared at all, and **pushdown** can skip blocks of rows that agree.
- Pushdown does not help when one compared column differs on every row, such as a run date or a masked name:
  every block differs, so all rows are read anyway. Use **streaming** for such a job.
- Keep **Also check values that are equal** for masked columns. It turns pushdown off for the job.
- Leave the DuckDB memory limit blank. Jobs that run at once share the server's memory, and a query result
  above **Compare on Disk Above (rows)** is compared on disk by itself. See "Server memory" in `docs/cli.md`.

## Limits

- Randomly masked keys cannot be paired. Use a key that is the same on both sides.
- Segment drill-down counts do not apply rules.
- A comparison without key columns pairs rows by position, so rules are unreliable there.
- Conditions and formulas cannot read columns that are excluded or exist on one side only.
- Dates such as `03/04/2026` are read as day/month/year. Set the date format if yours differ.
- Key rules, and rules that also check equal values, need every row. Large database jobs that normally
  skip matching blocks then read all rows and take longer.
