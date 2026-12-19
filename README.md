# ETL Test Framework

ETL Test Framework is a FastAPI and Alpine.js application for running ETL reconciliation tests, comparing BusinessObjects reports, monitoring execution, reviewing mismatches, accepting known differences, browsing themed reports and metrics, enforcing data quality rules across environments, and managing **Data Contracts** with SLA tracking and automated breach notifications.

The application can run entirely in local simulation mode for development, or it can connect to live SQL Server, SAP BusinessObjects, and Automic environments when configured.

## Quick Start

```powershell
cd C:\atom
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -c constraints.txt -e ".[dev]"
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload
```

Open `http://127.0.0.1:8000`. On first load the UI prompts for a token — follow the [bootstrap steps](#authentication) below.

## CI/CD Job Status

<!-- ATOM:JOB-STATUS:START -->
_No CI-triggered run yet. Open a Job Selection's or Execution Sequence's **CI/CD** button (Launch tab / Sequences tab) for setup instructions and a ready-to-copy `.gitlab-ci.yml` snippet._
<!-- ATOM:JOB-STATUS:END -->

## Table of Contents

- [Executive Summary & Quick Start](#executive-summary--quick-start)
- [CI/CD Job Status](#cicd-job-status)
- [ETL Testing for Dummies — Core Concepts](#etl-testing-for-dummies--core-concepts)
- [Tab-by-Tab & Option-by-Option Deep Dive](#tab-by-tab--option-by-option-deep-dive)
  - [Config](#config-tab)
  - [Launch](#launch-tab)
  - [Monitor](#monitor-tab)
  - [History](#history-tab)
  - [Compare](#compare-deep-dive)
  - [Differences](#differences-tab)
  - [Contracts](#contracts-tab)
  - [Reports](#reports-tab)
  - [Adapters](#adapters-tab)
  - [Logs](#logs-tab)
  - [Sequences](#sequences-tab)
- [Task-Based Scenario Walkthroughs](#task-based-scenario-walkthroughs)
- [Which Option When? Decision Matrices](#which-option-when-decision-matrices)
- [Capabilities](#capabilities)
- [AWS Data Platform Testing](#aws-data-platform-testing)
- [Google Cloud Platform Testing](#google-cloud-platform-testing)
- [Architecture](#architecture)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Development Deployment](#development-deployment)
- [Production Deployment](#production-deployment)
- [On-Premises Deployment](#on-premises-deployment)
- [Docker Or Service Deployment](#docker-or-service-deployment)
- [Database And Storage](#database-and-storage)
- [Using The Web UI](#using-the-web-ui)
- [Reports, Metrics, And Logs](#reports-metrics-and-logs)
- [Compare Tab Reference](#compare-tab)
- [Data Contracts](#data-contracts)
- [Write-Audit-Publish Gate](#write-audit-publish-gate)
- [Rules-As-Code & Schema Compatibility](#rules-as-code--schema-compatibility)
- [API Reference & CLI Options](#api-reference--cli-options)
- [API Usage](#api-usage)
- [ETL Test Capabilities](#etl-test-capabilities)
- [Testing](#testing)
- [Operations](#operations)
- [Troubleshooting](#troubleshooting)
- [Minimal First Run](#minimal-first-run)

## Executive Summary & Quick Start

ETL Test Framework answers a simple question: **did the right data arrive in the right place?** It compares source data with target data, applies quality rules, records explainable differences, and can stop a release when data is unsafe. Start in simulation mode to learn the workflow, then add live connections when you are ready.

```powershell
cd C:\atom
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -c constraints.txt -e ".[dev]"
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload
```

Open `http://127.0.0.1:8000`, complete [token bootstrap](#authentication), leave **Use Live Connections** off, select a seed job in **Launch**, and choose **Run Tests**. Watch it in **Monitor**, inspect it in **History**, and open **Reports** for the human-readable result.

## ETL Testing for Dummies — Core Concepts

### Source vs Target

The **source** is where data starts: an operational database, REST response, SAP BO report, CSV, S3 object, or another upstream system. The **target** is where the pipeline puts the processed data. Testing compares the two sides after accounting for intended transformations. Give the framework stable key columns, such as `order_id`, so it knows which source row belongs with which target row.

### Reconciliation

Reconciliation is an accounting exercise for data. It asks:

1. Are rows missing from either side?
2. Do matching rows contain the same values?
3. Are row counts, schemas, and aggregates sensible?

A pass means the configured conditions were met, not that two systems are magically identical. Excluded columns, numeric tolerance, null behavior, and pass conditions define what “same enough” means.

### Data Quality Rules

A reconciliation compares two datasets; a **DQ rule** checks whether one dataset obeys a promise. Examples include “`customer_id` is never null,” “invoice IDs are unique,” “amount is between 0 and 1,000,000,” and “freshness is under 24 hours.” Use `error` severity for release-blocking promises and `warn` for useful signals that should not block the run.

### Pass Rules

A **pass rule** describes a difference you expect between source and target, such as a run date, a masked name or a trimmed text. While it is on and attached to a job, those differences count as pass on every run, including runs started from GitLab. See [docs/pass-rules.md](docs/pass-rules.md).

### Hash Prechecks

A hash precheck creates a compact fingerprint of each side before doing expensive row-by-row work. Equal fingerprints provide a fast pass path. Different fingerprints do **not** explain the problem; they tell the framework to continue to the detailed comparison. Disable it only while diagnosing hashing behavior or when a backend cannot provide stable hashes.

### Baseline Pinning

A baseline is a known run saved as a reference point. Pin a trusted run after validation, then compare later runs with it to spot regressions. Pinning does not alter data or make future differences acceptable; it gives the team a stable “before” snapshot.

### Data Contracts

A data contract names the producer, owner, consumers, SLA, and expected quality of a job. When its source job fails or becomes overdue, the framework opens a breach and can notify subscribers. Version bumps make changed expectations visible instead of silently redefining success. Contracts can also be actively tested on demand against the Open Data Contract Standard, checking schema conformance, quality invariants, SLA freshness, and consumer compatibility in one pass.

### Write-Audit-Publish (WAP) Gates

WAP protects consumers from partially validated data:

1. **Write** new data to a staging location.
2. **Audit** it with reconciliation, DQ rules, contracts, and required job status.
3. **Publish** only when the gate returns `PUBLISH`; otherwise keep it staged with `HOLD` and reasons.

The framework evaluates the audit decision; your orchestrator or deployment pipeline performs the physical publish.

## Tab-by-Tab & Option-by-Option Deep Dive

The UI is organized by task. The blocks below explain what each control means without keeping every field visible at once.

### Config Tab

Store reusable environment details before creating jobs. Secrets are encrypted at rest; prefer `secret://` references or protected environment variables in automation.

<details><summary>Field & Option Breakdown</summary>

| Field or option | What it does |
|---|---|
| Saved Configs / Name | Selects an existing environment bundle or gives a new bundle a reusable name. |
| Source / Target | Defines the two environment labels and their connection values. |
| DB host, port, name, user, password, driver | Configures live database access. Passwords are secret fields. |
| Named Connections | Adds aliases such as `hr_db` and `finance_db` so one environment can query multiple databases. Jobs select aliases with `source_connection` and `target_connection`. |
| REST API Endpoints | Saves a named URL, HTTP method, headers, parameters, response records path, timeout, and optional auth reference for API jobs. |
| SAP BO / Automic fields | Stores adapter server, repository, authentication, and connection settings. |
| Use SSL / Verify SSL | Enables TLS and controls certificate verification. Keep verification on outside controlled development. |
| File-source credentials | Stores S3/SFTP credential references used by multi-file discovery and preview. |
| Save / Update / Delete / Test | Persists, changes, removes, or checks a configuration. Test before enabling live runs. |
| Custom Variables | Defines global `{{name}}` placeholders (date/text/number/alphanumeric) with a default value, referenced in any job's query or params. Each saved Config can override a variable's value for that environment. See [Custom Variables](#custom-variables-reference). |
| Security Tokens | Creates, lists, activates, or revokes API bearer tokens. Copy a newly created token immediately. Role picks a privilege level: **Standard user** (full read/write, no admin), **Administrator** (also manages tokens/settings), or **CI Trigger** (launch Job Selections/Sequences and read run results only — nothing else, not even Config). See [Scoped CI Trigger Tokens](#cicd-scope-a-token-to-ci-only). |
| Webhooks | Registers event URLs, subscribed event types, active state, and optional HMAC secret. |

</details>

### Launch Tab

Create reusable jobs, select jobs or saved sequences, tune one run, schedule it, and launch it.

<details><summary>Field & Option Breakdown</summary>

| Field or option | What it does |
|---|---|
| Saved Config / Source Env / Target Env | Chooses credentials and the environment pair for this run. |
| Use Live Connections | Off uses deterministic simulation; on queries configured external systems. |
| Job Catalog search / tags / status | Narrows the catalog and selects jobs to run. |
| Name / Description / Tags | Identifies and documents a reusable job. Name must be unique. |
| Job Type | Chooses the executor and reveals type-specific fields; see the matrix below. |
| Source Query / Target Query | SQL used to obtain each side of a reconciliation. |
| Source / Target Connection | Chooses a named connection alias rather than the environment default. |
| Source / Target File or API Endpoint | Chooses file inputs or saved REST endpoint definitions. |
| Key Columns | Stable columns used to match rows one-to-one. |
| Exclude Columns | Ignores volatile or intentionally different fields such as load timestamps. |
| Parameters | Type-specific JSON/settings such as BO IDs, file pairing, API paths, and pass conditions. |
| DQ Rules | Adds rule type, column, thresholds/pattern/operator, and `error` or `warn` severity. |
| Depends On | Requires named upstream jobs and determines topological execution order. |
| Parallel / Sequential | Runs independent jobs concurrently for speed or one at a time for deterministic load. |
| Max Workers | Caps concurrent job or multi-file-pair work. |
| Max Duration | Marks a passing job `SLOW` when it runs longer than the configured seconds; it does not stop the job. `0` disables the check. |
| Max Retries / Retry Delay / Retry On | Retries errors and/or timeouts with backoff. |
| Float Tolerance | Treats small numeric differences inside the threshold as equal. |
| Null Equals Null | Decides whether null on both sides counts as equal. |
| Hash Precheck | Enables the fast fingerprint check before detailed comparison. |
| Chunk Size | Processes large comparisons in bounded batches; `0` uses normal in-memory behavior. |
| Schema Mismatch Policy | `warn` compares common columns and records the mismatch; `error` stops the job. |
| Metrics / HTML Report | Enables generated operational metrics and report artifacts. |
| Fail Fast | Stops scheduling more work after the first blocking failure. |
| Health Check | Tests live connectivity before jobs begin. |
| Save Selection | Saves a reusable set of jobs and run settings. |
| Variable Overrides (launch modal) | One-off `name=value` lines that override a Custom Variable's resolved value for this launch only; nothing is persisted. Leave a line out to inherit the Config's/global value. See [Custom Variables](#custom-variables-reference). |
| Schedule Name / Cron / Enabled | Creates a recurring launch; **Run Now** triggers it outside its cron time. |
| Run Tests | Submits the selected jobs and opens a tracked run. |
| CI/CD button (per Job Selection) | Opens the CI/CD Integration modal: token setup, GitLab CI/CD variables, source/target env, and a ready-to-copy `.gitlab-ci.yml` snippet for that selection. See [Launch a Job Selection or Sequence from GitLab](#cicd-launch-a-job-selection-or-sequence-from-gitlab). |
| Repeat execution (launch modal) | Checkbox in the Job Selection launch modal that turns one launch into a batch: pick a date-type Custom Variable, a start date, iterations, step days, weekend policy, and whether to stop the batch on the first failed iteration. A **Batch progress** panel tracks completed/total and lets you cancel remaining iterations. See [Repeat Execution (Business-Date Batches)](#repeat-execution-business-date-batches). |

</details>

### Monitor Tab

Follow active work through Server-Sent Events (SSE). Use it for live status, not long-term analysis.

<details><summary>Field & Option Breakdown</summary>

| Field or option | What it does |
|---|---|
| Active run cards | Show run ID, environments, start time, overall state, and progress. |
| Job progress | Shows `PENDING`, `RUNNING`, `PASSED`, `FAILED`, `ERROR`, `SKIPPED`, or `CANCELLED` per job. |
| Live event/log stream | Displays incremental SSE messages without browser polling. |
| Cancel | Requests cooperative cancellation; the current executor step may finish first. |
| Run test suite | Starts pytest as a tracked run with collected, passed, failed, and error counters. |

</details>

### History Tab

Investigate completed and in-progress runs, pin trusted baselines, and inspect trends and lineage.

<details><summary>Field & Option Breakdown</summary>

| Field or option | What it does |
|---|---|
| Search / status / run type / date filters | Narrows run history. |
| Run detail | Opens job results, timings, counts, errors, and mismatch summaries. |
| Mismatch rows | Expands differing keys and values; links to acceptance and drill-down workflows. |
| Pin Baseline | Marks the run as the job’s trusted comparison reference. |
| Compare to Baseline | Diffs a selected run against the pinned run. |
| Profile & Schema | Shows column profiles, schema snapshots, and drift history. |
| Trends / flaky score | Displays duration/status trends and jobs whose outcomes frequently flip. |
| Lineage DAG | Visualizes job dependencies and upstream/downstream impact. |
| Segment Drill-down | Re-queries row counts by selected low-cardinality segments. |
| Audit Log / Export / Delete | Reviews actions, downloads results, or removes a run subject to permissions. |
| Restart from failure | Visible when the run is `ERROR`/`BLOCKED` or has a `FAILED`/`CANCELLED` step. Creates a new run that carries forward already-passed steps' results untouched and re-executes only what didn't succeed. See [Restarting A Failed Run](#restarting-a-failed-run). |

</details>

### Compare Deep Dive

Use this tab for an immediate comparison that may not need a saved launch workflow.

<details><summary>Field & Option Breakdown</summary>

| Subtab or field | What it does |
|---|---|
| BO Report | Fetches source and target SAP BO documents/reports and compares exported content. |
| Reconciliation | Runs dual-environment SQL reconciliation with keys, excludes, and tolerance. |
| Recon File | Uploads or references two tabular/report files and compares them. |
| Multi-File | Discovers groups on each side and pairs by tokens or structural similarity. |
| SQL Direct | Executes source and target SQL immediately without first saving a catalog job. |
| Column Stats | Compares counts, nulls, distinct values, and numeric summaries by column. |
| Mismatch Diff | Compares mismatches from two runs to show introduced, resolved, and unchanged issues. |
| Matrix | Compares any source type against any other (SQL, File, Athena, SAP BO, API) with per-side type selection. |
| Config / Environment / Connection | Chooses credentials and source/target locations. |
| Report / Document / Prompt values | Selects BO content and supplies refresh prompts. |
| Query / File / Sheet / Delimiter / Header | Defines the data extracted from each side. |
| Key / Exclude Columns | Controls row matching and omitted fields. |
| Float Tolerance / Null handling | Defines value equality. |
| Backend | Selects the available comparison engine for dataset size and compatibility. |
| Preview Mapping | Shows proposed multi-file pairs before execution. |
| Unmatched Policy | `fail`, `warn`, or `ignore` when a discovered file group exists on only one side. |
| Download / Export | Saves comparison results and mismatch details. |

</details>

### Differences Tab

Search and triage mismatches across runs rather than opening each run separately.

<details><summary>Field & Option Breakdown</summary>

| Field or option | What it does |
|---|---|
| Run / job / status selectors | Defines the mismatch population. |
| Free-text / column / type filters | Finds a value, affected column, or mismatch category. |
| Sort / page size / pagination | Controls result ordering and volume. |
| Row detail | Shows key, source value, target value, and character-level changes. |
| Accept / Reject | Marks a known difference accepted or returns it to unresolved state. |
| Note / Accepted By | Records the reason and reviewer identity for auditability. |
| Bulk Accept / Bulk Reject | Applies the action to the current selected mismatch set. |
| Export | Downloads the filtered differences. |

</details>

### Contracts Tab

Define ownership and SLA expectations, then manage breaches.

<details><summary>Field & Option Breakdown</summary>

| Field or option | What it does |
|---|---|
| Name / Source Job | Identifies the contract and job whose outcomes enforce it. |
| Owner / Consumers | Records accountable producer and downstream users. |
| SLA Hours | Maximum acceptable interval before an overdue breach. |
| Breach Severity | Sets the operational importance of a breach. |
| Active | Soft-enables or disables enforcement while retaining history. |
| Status | Shows `OK`, `BREACHED`, or `OVERDUE`. |
| Breach History | Shows open/resolved times, duration, type, and escalation state. |
| Resolve / note | Closes a breach with an auditable explanation. |
| Minor / Major Version Bump | Records a compatible or breaking expectation change with a note. |
| Rules-as-Code sync | Applies version-controlled expectation suites and reports missing/invalid jobs. |

</details>

### Reports Tab

Turn a run into material for humans, dashboards, and audit records.

<details><summary>Field & Option Breakdown</summary>

| Field or option | What it does |
|---|---|
| Run selector | Chooses the run represented by every report panel. |
| HTML Report | Opens the themed summary and per-job details. |
| PDF / CSV export | Downloads a portable or machine-readable artifact when available. |
| Metrics | Shows counts, durations, status, and comparison measurements. |
| Metric drift | Compares recent metrics with prior observations. |
| Search / filters | Narrows report content and run-scoped logs. |

</details>

### Adapters Tab

Browse external schedulers/reporting systems and import their objects into framework workflows.

<details><summary>Field & Option Breakdown</summary>

| Field or option | What it does |
|---|---|
| Saved Config / adapter type | Chooses SAP BO or Automic connection details. |
| Test / Refresh | Checks connectivity and reloads remote objects. |
| BO folders / documents / reports | Browses repository content and selects an exportable report. |
| BO prompts / format / download | Supplies refresh values and retrieves report output. |
| Automic search / filters | Finds jobs by name, folder, client, or type. |
| Import selected | Creates framework jobs from selected Automic objects. |
| Live connections | Must be enabled for real adapter execution. |

</details>

### Logs Tab

Troubleshoot the service itself. Unlike run logs in Reports, this tab is server-wide.

<details><summary>Field & Option Breakdown</summary>

| Field or option | What it does |
|---|---|
| Search | Filters message text. |
| Level chips | Shows all messages or only `ERROR`, `WARN`, `INFO`, or `DEBUG`. |
| Run ID | Narrows global logs to messages associated with one run. |
| Result limit | Caps returned entries. |
| Auto-refresh | Reloads the latest log entries every five seconds. |

</details>

### Sequences Tab

Build reusable ordered workflows with dependencies and conditions.

<details><summary>Field & Option Breakdown</summary>

| Field or option | What it does |
|---|---|
| Name / Description | Identifies the saved sequence. |
| Add Step / Job | Adds a catalog job to the workflow. |
| Order / dependencies | Defines prerequisites; the DAG must remain acyclic. |
| Require Status | Runs a step only when required upstream statuses are present. |
| Continue / stop behavior | Controls whether later eligible work proceeds after failure. |
| Validate DAG | Detects missing jobs, cycles, and invalid dependencies before saving. |
| Save / Clone / Delete | Manages reusable sequence definitions. |
| Run sequence | Launches the sequence directly from its detail panel — source/target env, one-off variable overrides, and an optional repeat-execution batch (date variable, start date, iterations, step days, weekend policy, stop-on-failure). No need to wrap it in a Job Selection first. `POST /api/sequences/{id}/launch` / `.../launch-batch`. |
| CI/CD button | Same CI/CD Integration modal as a Job Selection's, generating a snippet targeting this sequence. See [Launch a Job Selection or Sequence from GitLab](#cicd-launch-a-job-selection-or-sequence-from-gitlab). |

</details>

## Task-Based Scenario Walkthroughs

### SQL Reconciliation

1. In **Config**, save source and target database details and use **Test** on both.
2. In **Launch**, create a `reconciliation` job and enter source and target SQL.
3. Set stable **Key Columns**, exclude intended technical columns, and add DQ rules.
4. Start with simulation mode; then enable **Use Live Connections** and run the job.
5. Watch **Monitor**, open **History**, and inspect missing/value mismatch rows.
6. Accept only documented business exceptions; fix the pipeline for unexplained differences.
7. Pin the first trusted passing run as the baseline.

### SAP BO Report Compare

1. Save SAP BO credentials, CMS URL, and the correct authentication type in **Config**.
2. Use **Adapters** to test access and identify document/report IDs.
3. Open **Compare > BO Report**, choose source and target configs, reports, export format, and prompt values.
4. Run the comparison and inspect sheets, row counts, schema, and value differences.
5. For recurring checks, create a `bo_report` job in **Launch** with the same IDs and schedule it.

### REST API Data Sources

1. In **Config > REST API Endpoints**, save each endpoint’s URL, method, headers/auth reference, parameters, records path, and timeout.
2. Test endpoints with non-production credentials and confirm the records path returns a list of objects.
3. Create an `api_reconciliation` job in **Launch** and select the source endpoint.
4. Define the target query/endpoint, key columns, pagination/response parameters, and DQ rules.
5. Run live, then inspect request errors in **Logs** and data differences in **History**.
6. Never place bearer tokens directly in job JSON; use saved secret fields or secret references.

### Multi-File Reconciliation

1. Create a `reconciliation` job and choose multi-file source mode; the UI may label this workflow `multi_file_reconciliation`.
2. Define each side as local, S3, or SFTP and provide path/prefix and filename pattern.
3. Choose explicit token matching for predictable names or automated structural matching for inconsistent names.
4. Set readiness polling for live local spools and an unmatched policy (`fail`, `warn`, or `ignore`).
5. Select **Preview Mapping** and verify every proposed pair before saving.
6. Run with a sensible **Max Workers** value, then inspect each pair’s isolated result and unmatched groups.

### CI/CD: Launch a Job Selection or Sequence from GitLab

Gates a GitLab pipeline on a saved Job Selection or Execution Sequence, using the `atom`
CLI and `run-atom-target.sh`, both downloaded by the job from your Atom server — the path
the Web UI itself generates for you.
Works identically for both target types; steps below use a Job Selection, a sequence is
the same with `sequence` swapped in for `selection`.

1. In **Launch**, save a Job Selection (or in **Sequences**, save a sequence) containing
   the jobs you want gated. Run it once manually and resolve any configuration errors
   first — a broken job is easier to fix by hand than to debug from a CI log.
2. Click the selection's/sequence's **CI/CD** button. A modal opens with four steps.
3. **Modal STEP 1 — Create an API token.** Click through to **Config → Security**, create
   one, and pick the **CI Trigger** role — it can launch this selection/sequence and read
   its results, nothing else (not Config, not other tokens, not settings). Copy the raw
   token now; it is shown once. See [Scope a Token to CI Only](#cicd-scope-a-token-to-ci-only)
   for why this role exists and what it can't do.
4. **Modal STEP 2 — Add GitLab CI/CD variables.** In the GitLab project, go to
   **Settings → CI/CD → Variables** and add:
   - `ATOM_API_URL` — your Atom instance's base URL, reachable from the GitLab runner.
   - `ATOM_API_TOKEN` — the token from step 3. Mark it **Masked** and **Protected**.
   - `ATOM_GITLAB_TOKEN` (optional, **Masked**) — a GitLab project access token that turns
     on the commit status, the merge-request comment and the README status block. See
     [GitLab Commit Status and MR Comments](#cicd-gitlab-commit-status-and-mr-comments).
5. **Modal STEP 3 — Environments.** Set **Source env** (defaults `dev`) and, only if the
   selection/sequence contains a dual-env job type (e.g. `reconciliation`), **Target env**
   — leave it blank for single-env-only targets (every type except `reconciliation`,
   `compare`, `api_reconciliation` and `health_check`). The snippet in step 6 updates
   live as you change these.
6. **Modal STEP 4 — Copy the snippet** into `.gitlab-ci.yml`:
   ```yaml
   atom-selection-42:
     stage: test
     image: python:3.12-slim
     before_script:
       - |
         python3 - <<'PY'
         import io, os, tarfile, urllib.request
         req = urllib.request.Request(os.environ["ATOM_API_URL"].rstrip("/") + "/api/ci/kit.tar.gz",
                                      headers={"Authorization": "Bearer " + os.environ["ATOM_API_TOKEN"]})
         kit = tarfile.open(fileobj=io.BytesIO(urllib.request.urlopen(req).read()))
         try:
             kit.extractall(filter="data")
         except TypeError:
             kit.extractall()
         PY
       - sh .atom-ci/install.sh
     script:
       - bash .atom-ci/scripts/ci/run-atom-target.sh selection 42 dev
     artifacts:
       when: always
       reports:
         junit: atom-junit.xml
     rules:
       - if: $CI_PIPELINE_SOURCE == "merge_request_event"
       - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
   ```
   (Your real selection/sequence id is already filled in.) `before_script` downloads the
   CI kit from `GET /api/ci/kit.tar.gz` with `ATOM_API_TOKEN` — the `atom` CLI, the
   wrapper scripts and an `install.sh` that adds git/curl if the image lacks them — so
   there is nothing to publish, install from PyPI or copy into the repository, and the
   CLI always matches the server. Any image with Python 3.10+ works. The rules run it on
   merge-request pipelines and on the default branch; adjust them to taste.
7. Optional: add the two marker lines `<!-- ATOM:JOB-STATUS:START -->` and
   `<!-- ATOM:JOB-STATUS:END -->` to the repository's README.md. Each selection or sequence
   gets its own block between them.
8. Push. The pipeline job launches the run, polls until it finishes, and exits non-zero
   on `FAILED`/`ERROR`/`CANCELLED` — the pipeline stage fails exactly when the run does.
   The run's results appear in the pipeline's **Tests** tab (JUnit). With
   `ATOM_GITLAB_TOKEN` set it also reports the result as a native commit status and MR
   comment and, on default-branch pipelines, updates the README block — see
   [GitLab Commit Status and MR Comments](#cicd-gitlab-commit-status-and-mr-comments).
9. Every `atom run` flag (`--target-type`, `--junit-out`, `--timeout`, exit codes 0–6,
   etc.) is documented in [docs/cli.md](docs/cli.md).
   `atom run` shows live job bars in a terminal and plain status lines in CI or when piped;
   `atom timing <run_id>` and `atom sequence-runs <id or name>` show start, end and
   elapsed time. A `BLOCKED` run ends the wait and exits 1.

### CI/CD: GitLab Commit Status and MR Comments

GitLab's built-in `CI_JOB_TOKEN` is not allowed to post commit statuses or merge-request
comments (GitLab only lets a job token *read* MR notes), so these need one GitLab
credential:

1. In the GitLab project, open **Settings → Access tokens** and create a project access
   token with the **api** and **write_repository** scopes and the **Developer** role —
   **Maintainer** if the README block should be pushed to a protected branch (the default
   branch is protected by default, and Developers cannot push to it).
2. Add it under **Settings → CI/CD → Variables** as `ATOM_GITLAB_TOKEN`, **Masked**.
3. **Every pipeline** (branch or MR): a status check appears on the commit named
   `atom/selection/<slug>` (or `atom/sequence/<slug>`), **pending** when the job launches
   and **success**/**failed**/**canceled** when it finishes, with a description like
   `3 passed, 1 failed, 0 error`. Several selections/sequences on one commit each get
   their own check.
4. **Merge-request pipelines**: the run's markdown summary appears as one sticky comment
   on the MR. Push again and the *same* comment updates in place.
5. **Default-branch pipelines**: the target's block between the README markers is
   replaced with the run summary and pushed with a `[skip ci]` commit, so it never
   triggers another pipeline. Concurrent jobs each own a
   block; a rejected push is re-applied onto the newest branch tip, never rebased, so
   they never conflict. Without `ATOM_GITLAB_TOKEN` the push uses the job token, which
   only works after **Settings → CI/CD → Job token permissions → Allow Git push requests
   to the repository**. Set `ATOM_README_UPDATE=false` to turn the README update off;
   `ATOM_README_PUSH_ATTEMPTS` (default 6) sets how often a rejected push is retried.
   A `failed` Atom commit status turns the pipeline red even on a job with
   `allow_failure: true` (GitLab counts external statuses in the pipeline); set
   `ATOM_COMMIT_STATUS=false` on such non-blocking jobs.
6. Clicking the status check opens your Atom instance (not the specific run — Atom
   doesn't yet have per-run deep links, a known limitation).
7. If nothing shows up, read the job log: `warning: ATOM_GITLAB_TOKEN is not set` means
   the variable is missing (or Protected while the branch is not); an HTTP 401/403
   warning means the token lacks the scope or role above. None of this ever changes the
   pipeline's pass/fail result — it is entirely best-effort on top of it.

### CI/CD: Scope a Token to CI Only

A **CI Trigger** token is the recommended credential for any pipeline calling Atom — a
leaked `full` (or admin) token can read `Config` rows (database/BO connection
credentials); a leaked CI Trigger token cannot.

1. In **Config → Security**, click **+ Add User Access**.
2. Name it for the pipeline that will use it (e.g. `gitlab-nightly-recon`).
3. Set **Role** to **CI Trigger (launch + read-only)**.
4. Optionally set an expiry, then **Create Access**. Copy the raw token now — it is shown
   once and cannot be retrieved again.
5. Store it as `ATOM_API_TOKEN` in GitLab (Masked + Protected), same as any other token —
   see step 4 of [Launch a Job Selection or Sequence from GitLab](#cicd-launch-a-job-selection-or-sequence-from-gitlab).
6. What it can do: list and launch any Job Selection or Execution Sequence; read a run's
   status, JUnit XML, markdown summary, HTML report, and CSV export. What it cannot do:
   anything else — `Config`, `Jobs`, other `Tokens`, `Settings`, `Schedules`, and the
   audit log all return `403`, even though the token itself is valid. This is enforced
   once, centrally, for every request — not per-endpoint, so it can't be silently
   bypassed by a future route someone forgets to lock down.
7. To confirm a token really is CI Trigger–scoped, paste it into the **Use existing
   token** field on any Atom login screen — a valid token (whatever its role) activates
   successfully; if you instead see it rejected as invalid, you likely pasted an expired
   or revoked token, not a scope issue (scope denials only affect specific API calls, not
   login/verification).
8. To revoke access, find the token's row in Config → Security and click **Revoke** — this
   takes effect within 30 seconds (the auth cache's TTL). Rotating a token (via the API's
   `rotate` endpoint) preserves its role, so a rotated CI Trigger token stays CI Trigger–scoped.

### CI/CD Quality Gates (legacy raw-API path)

For CI systems that cannot install the `atom` CLI, or that need to trigger ad-hoc job
combinations a Job Selection/Sequence doesn't cover — the lower-level path underneath
everything above:

1. Save the job or sequence, run it once manually, and resolve configuration failures.
2. Store `ETL_BASE_URL` and `ETL_API_TOKEN` as protected CI secrets.
3. Trigger the run through `POST /api/runs`, retain its run ID, and poll until terminal status.
4. If the runner shares framework storage, execute `python -m etl_framework.runner.cli --gate-run <run_id>`.
5. Treat exit `0` as publish, `1` as failed, `2` as cancelled, `3` as error, and `4` as not found.
6. If CI has HTTP-only access, gate directly on API run/gate status instead of the local CLI.
7. Preserve reports and mismatch exports as build artifacts; do not publish when the decision is `HOLD`.

## Which Option When? Decision Matrices

### Job Types

| Job type | Choose it when | Main inputs | Important note |
|---|---|---|---|
| `reconciliation` | Comparing source and target SQL, files, or multi-file groups as a reusable job | Queries/files, keys, excludes, tolerance | Canonical general-purpose executor. |
| `bo_report` | Refreshing and comparing SAP BusinessObjects report output | Config, report/document IDs, prompts, export format | Requires live SAP BO access. |
| `sql_direct` | Performing a quick ad-hoc two-query comparison | Source/target SQL and connections | Primarily a Compare workflow; save as reconciliation for scheduling. |
| `multi_file_reconciliation` | Pairing and reconciling many files from local/S3/SFTP | Sources, patterns, pairing strategy, unmatched policy | UI/workflow name; persisted jobs use `reconciliation` with `params.source_mode: "multi_file"`. |
| `api_reconciliation` | Reconciling REST API records with a target dataset | Saved endpoint, records path, target, keys | Use secret references for authentication. |

### Compare Subtabs

| Subtab | Choose it when | Avoid it when |
|---|---|---|
| BO Report | Both sides are SAP BO report exports | You only need raw database queries. |
| Reconciliation | You need a full ad-hoc source/target compare | The check must be scheduled; save a job instead. |
| Recon File | You have exactly two local tabular or report files | You have batches requiring pairing. |
| Multi-File | Each side contains many related files | File pairing cannot be reviewed or made deterministic. |
| SQL Direct | You want the shortest path from two SQL statements to a diff | You need reusable catalog metadata and dependencies. |
| Column Stats | Aggregate profile differences are more useful than every row | Exact row-level evidence is required. |
| Mismatch Diff | You need to know which failures are new or resolved between runs | You have not yet produced two comparable run results. |
| Matrix | The two sides live in different technologies (BO vs SQL, file vs Athena, API vs DB) | Both sides are the same kind; a dedicated subtab gives you more type-specific options. |

### Schema Mismatch Policies

The current run API accepts `warn` and `error`. Names such as `strict` and `ignore_extra_target` are common policy vocabulary, but map them explicitly as shown rather than sending unsupported values.

| Policy | Choose it when | Framework setting |
|---|---|---|
| `strict` | Any missing, extra, renamed, or incompatible column must block release | `error` |
| `error` | You want immediate failure on source/target schema mismatch | `error` |
| `warn` | You want the mismatch recorded while common columns are compared | `warn` |
| `ignore_extra_target` | Audit columns intentionally exist only on target | Use `warn`, then document/exclude intentional columns; there is no separate API enum. |
| `ignore_extra_source` | Source carries fields intentionally not loaded | Use `warn`, then document/exclude intentional columns; there is no separate API enum. |
| `ignore` / `coerce` | A different tool uses these labels | Not accepted by current `RunSettings`; normalize to `warn` or `error` before submission. |

### DQ Rule Categories

| Category | Choose it when | Typical rules | Trade-off |
|---|---|---|---|
| Basic | Checking clear row/column promises on every run | `not_null`, `unique`, `row_count_min`, `row_count_max`, `match_regex`, `no_whitespace` | Easy to explain and usually inexpensive. |
| Advanced | Detecting statistical, distribution, relationship, or drift problems | `completeness_ratio`, percentile, z-score, IQR, Grubbs, cross-column, referential, anomaly rules | Needs enough data and carefully tuned thresholds. |
| Custom SQL | Business logic cannot be expressed safely with a built-in rule | `custom_sql`, `custom_sql_assert` | Most flexible, but database-specific and requires review for cost and safety. |

## API Reference & CLI Options

The detailed, copyable endpoint examples remain in [API Usage](#api-usage), including token management, jobs, runs, SSE, cancellation, baselines, mismatches, trends, lineage, profiles, and exports. Complete runner and quality-gate commands are in [Testing](#testing) and [Write-Audit-Publish Gate](#write-audit-publish-gate). The most common automation command is:

```powershell
python -m etl_framework.runner.cli --gate-run <run_id>
```

Do not remove the existing examples below when updating this guide; they are the operational API and CLI reference.


## Capabilities

- Reconcile source and target datasets with configurable key columns, excluded columns, float tolerance, null handling, hash precheck, chunking, and schema mismatch policy.
- Run jobs in parallel or sequential execution mode with optional **retry policy** (max retries, exponential backoff).
- Define **Data Quality (DQ) rules** per job — 20 rule types across two categories:
  - **Basic**: `not_null`, `unique`, `row_count_min`, `row_count_max`, `row_count_between`, `column_mean_between`, `match_regex`, `custom_sql`
  - **Advanced**: `completeness_ratio`, `distinct_count_between`, `column_sum_between`, `column_std_dev_between`, `column_percentile`, `column_type_check`, `column_value_between`, `cross_column_consistency`, `pii_mask_check`, `no_whitespace`, `referential_check`, `custom_sql_assert`
  - Violations are captured as typed mismatches with configurable `error`/`warn` severity.
- Define **job dependencies** (`depends_on`) and resolve execution order with topological sort; jobs with failed upstreams are skipped automatically.
- **Validate job queries** with a dry-run EXPLAIN check before launching a run.
- Store runs as database-backed `TestRun` records with full result history.
- Track mismatch details and accept known mismatches with a note and optional user.
- Compare two stored runs to see improved, regressed, unchanged, added, and removed tests.
- Pin any run as the **baseline** for an environment pair; compare any run against baseline in one click.
- View **mismatch value distribution** (top-N column/source/target triples) for each result.
- Detect metric **drift** with σ-based analysis across a rolling window (`/api/runs/trends`).
- Serve CI/CD **badge SVGs** per run and per job (`/api/runs/{id}/badge`, `/api/runs/latest/badge`).
- Compare SAP BusinessObjects report sources from live BO, file paths, or uploads.
- Launch dual-environment reconciliation runs and compare the paired results.
- Compare a stored reconciliation run or HTML report against a production HTML report.
- Define **multiple named DB connections within a single saved config** (e.g. `hr_db`, `finance_db` sharing one environment's BO/Automic settings) and pick which one a run or SQL compare uses at launch time.
- Define **named REST API endpoints within a saved config** (auth: none/API key/bearer/basic; JSON with dot-path record extraction or CSV; cursor or page/limit pagination) and use them as a job source/target or as either side of a Compare-tab comparison — see [API Endpoints (REST API Data Sources)](#api-endpoints-rest-api-data-sources).
- **`api_reconciliation`** job type — reconcile two REST API endpoints against each other the same way `reconciliation` reconciles two SQL queries, with the same key columns, DQ rules, and pass-condition support.
- Browse generated HTML reports, metrics dashboards, and searchable logs in a dark-themed UI.
- Use SAP BO and Automic adapters from the UI and API.
- Use the REST API directly with OpenAPI documentation at `/docs`.
- Manage **API tokens** (Bearer token auth on all `/api/*` routes).
- Configure **webhook notifications** for run events (`run.failed`, `run.passed`, etc.) with optional HMAC-SHA256 signing.
- Schedule recurring runs with **APScheduler cron expressions**.
- **Scheduler Reporting System** — review telemetry-backed schedule summaries, filtered failures, timelines, metrics, and exports from the Scheduler Reports UI tab, `/api/scheduler-reports/*` endpoints, or the standalone CLI.
- View the **job lineage DAG** (job → job dependency graph) in the History tab.
- **Audit log** — every create, update, delete, and mismatch-accept action is recorded with actor, action, resource type, resource ID, and a JSON diff. Queryable via `GET /api/audit`.
- **SSE run streaming** — subscribe to live progress events with `GET /api/runs/{run_id}/stream`; the Monitor tab uses Server-Sent Events with automatic fallback to 5-second polling. Run timing is available from `GET /api/runs/{run_id}/timing` (start, end, elapsed, held time, per-job runtime) and a sequence's run history from `GET /api/sequences/{id}/runs`.
- **Run cancellation** — send `POST /api/runs/{run_id}/cancel` at any time to cooperatively stop an active ETL run. The executor finishes its current job step, cancels all remaining steps, and sets the run to `CANCELLED`. Safe to call on already-terminal runs (returns `cancel_requested: false`).
- **Pytest suite runner** — trigger the project's pytest suite as a tracked run with `POST /api/runs/test-suite`. Progress (collected count, passed/failed/error counters) streams via the same SSE endpoint; the run appears in History with `run_type=test_suite`. Supports the cancel endpoint to terminate a running test process.
- **Cooperative Cancellation**: A `cancel_requested` flag is added to the `TestRun` model, acting as a shared signal for cancellation. The `RunExecutor` will check this flag between steps.
- **Trend caching** — trend responses are memoised in-process with a short TTL; the cache is invalidated automatically when matching result rows change.
- **dbt artifact adapter** — `dbt_artifact` job type parses `run_results.json` (and optionally `manifest.json`) and maps dbt test statuses to normal run results, with failing/error nodes recorded as mismatch details.
- **Freshness checks** — `freshness` job type queries a timestamp column and fails if the most recent record is older than a configurable `max_age_hours` threshold.
- **Column profiling** — `profile` job type computes per-column statistics (null rate, distinct count, min/max, mean, std dev, p25/p50/p75/p95) and optionally detects metric drift against the previous profile run.
- **Schema snapshots** — `schema_snapshot` job type captures the column names and types for a query result and diffs them against the previous snapshot, flagging added, removed, or type-changed columns.
- **Cross-job assertions** — `cross_job_assertion` job type compares a metric (e.g. row count or distinct count) from one job against another job's metric within a configurable absolute or percentage tolerance.
- **Profile API** — `GET /api/jobs/{job}/profile` returns the latest column profile; `GET /api/jobs/{job}/profile/history?column=<col>` returns the metric history for a column; `POST /api/jobs/{job}/suggest-rules` auto-generates DQ rules from the latest profile.
- **Schema history API** — `GET /api/jobs/{job}/schema-history?environment=source` returns all snapshots with per-snapshot diffs.
- **Profile and Schema sub-tabs** — the History tab includes Profile and Schema sub-tabs for browsing stored statistics and snapshot diffs directly in the UI.
- **Coverage matrix** — `GET /api/coverage` maps every table/column seen by the framework to the jobs and DQ rules covering it, with `tested` / `observed` / `untested` levels and a gap filter in the History → Coverage sub-tab.
- **Flaky-test detection** — `GET /api/coverage/flaky?window=20` scores each job by pass/fail flip-flops across recent runs (transitions ÷ window); scores ≥ 0.3 are flagged.
- **Mismatch segment drill-down** — configure `params.segment_columns` on a reconciliation job (or let the framework auto-pick low-cardinality columns from the latest profile) and each failed result stores a per-segment mismatch summary; `POST /api/runs/{run_id}/results/{result_id}/drilldown` re-queries live per-segment row counts on both sides.
- **Data Contracts** — define named contracts that point at a source job and enforce ownership, SLA, and data quality expectations:
  - Contracts are stored in `/api/contracts` as first-class entities with `name`, `source_job`, `owner`, `sla_hours`, `consumers`, and `breach_severity`.
  - When a source job run **fails**, a breach opens automatically and a `contract.breached` webhook fires to configured endpoints.
  - When the source job **passes**, open breaches auto-resolve with `duration_hours` computed and a `contract.resolved` webhook fires.
  - Breaches that remain open past `sla_hours` are **escalated** by a background APScheduler job (every 15 minutes) and a `contract.escalated` webhook fires.
  - Contracts carry a semantic **version** (`1.0` by default); bump minor or major with `POST /api/contracts/{name}/bump`.
  - The **Contracts tab** in the UI lists all contracts with live OK / BREACHED / OVERDUE status badges, breach history, and inline version bump.
  - Derived endpoints expose the source job's DQ rules (`/rules`) and latest schema snapshot (`/schema`) without duplicating configuration.
- **Write-Audit-Publish gate** — `POST /api/gates/{job}/evaluate` returns a machine-readable `PROMOTE`/`HOLD` verdict (latest result status + open contract breaches) so orchestrators can gate a staging→production swap on data quality.
- **CI gate exit codes** — `python -m etl_framework.runner.cli --gate-run <run_id>` queries the run's status without needing `--config`/`--source-env`/`--target-env`, returning exit code `0` (passed), `1` (failed or blocked), `2` (cancelled), `3` (error), or `4` (not found) so CI pipelines can gate on the result.
- **Shadow run profile** — set `run_settings.run_profile` to `"shadow"` (default `"full"`) to reconcile a `shadow_sample_frac` sample (default `0.02`) of rows instead of the full dataset, wrapping the comparison backend in `SamplingBackend` for cheap, fast per-PR checks.
- **Rules-as-code** — export job DQ rules to versioned YAML suites in `expectations/`, review them in PRs, and sync them back with `POST /api/expectations/sync`. Schema snapshot diffs now include a `compatibility` verdict (`full` / `non_breaking` / `risky` / `breaking`).
- **Multi-file reconciliation** — a `reconciliation` job can compare many files per side (`params.source_mode: "multi_file"`) instead of one query/file: pair files by filename token (`match_on`) or let the framework guess pairs by structural similarity (`strategy: "automated"`), read from local disk, S3, or SFTP, poll for a live spool to finish writing, and run every matched pair in parallel with per-pair failure isolation. See [Multi-File Reconciliation](#multi-file-reconciliation).
- **Pass rules** — reusable rules for expected differences (dates, masking, text clean-up, numbers, mapped values, formulas, missing rows), attached to jobs and applied on every run. See [docs/pass-rules.md](docs/pass-rules.md).
- **Comparison profiles and legacy result import** — compare multi-file report pairs with per-column matchers (equals, same(N), substring), INFO columns, banner-line handling, sub-folder search and date-pinned file filters; import jobs from a legacy tool's result files. See [docs/comparison-profiles.md](docs/comparison-profiles.md).
- **Ad-hoc multi-file compare** — the Compare tab's **Multi-File** sub-tab runs the same file-pairing/reconciliation logic as a one-off comparison, no saved job required — `POST /api/compare/multi-file` (local sources only). See [Multi-File](#multi-file).
- **Encrypted config secrets at rest** — `db_password`, `bo_password`, `automic_password`, and REST API endpoint secrets (`api_key`, `bearer_token`, `basic_password`) are encrypted in the config's stored JSON using the same Fernet key as webhook signing (`WEBHOOK_ENCRYPTION_KEY`); encryption/decryption is transparent to every existing API/UI consumer.
- **App-timezone-aware timestamps everywhere** — every timestamp shown in the UI (including the scheduler grid's next-run time, the Compare tab's run picker, and contract breach/version history) is converted through the DB-configured app timezone instead of showing raw UTC or the browser's local time.
- **AWS S3 storage & schema validation** — read object metadata, count rows across CSV/JSON/Parquet/ORC (S3 Select for row/text formats, pyarrow footer for columnar), discover Hive-style partition schemes, and validate file format with optional schema assertion. See [AWS Data Platform Testing](#aws-data-platform-testing).
- **Direct sequence launch** — a saved Execution Sequence can be launched straight from the Sequences tab (single run or a repeat-execution batch), not only indirectly via a Job Selection or a Schedule. `POST /api/sequences/{id}/launch` / `.../launch-batch`.
- **Restart from failure** — `POST /api/runs/{run_id}/restart` re-runs a failed or blocked run as a new run: steps that already passed are carried forward as-is (no re-execution, their prior results are copied into the new run), and only the failed/never-run steps (and anything downstream of them) actually execute again. Works for ad-hoc job lists, Job Selections, and Execution Sequences alike. Available from the History tab's run detail (**Restart from failure**) whenever a run is `ERROR`/`BLOCKED` or has a `FAILED`/`CANCELLED` step. See [Restarting A Failed Run](#restarting-a-failed-run).
- **Repeat execution / business-date batches** — launch a Job Selection or Execution Sequence N times back-to-back (or on a Schedule, N future cron firings), each iteration advancing a date-type [Custom Variable](#custom-variables-reference) (e.g. `business_date`) by a configurable step, with a `skip`/`shift`/`ignore` policy for what happens when the computed date lands on a weekend. `POST /api/selections/{id}/launch-batch`, `POST /api/sequences/{id}/launch-batch`, and the `batch_*` fields on `POST /api/schedules`. See [Repeat Execution (Business-Date Batches)](#repeat-execution-business-date-batches).

## AWS Data Platform Testing

Native helpers for testing data on AWS. Credentials come from `AWSConfig`
(explicit keys or the default boto3 credential chain); unit tests run offline
against `moto`, and an opt-in live smoke test is gated behind `ATOM_AWS_LIVE=1`.

### AWS S3 (`etl_framework/aws_s3`)

```python
from etl_framework.aws.config import AWSConfig
from etl_framework.aws.session import AWSSession
from etl_framework.aws_s3.client import S3Client
from etl_framework.aws_s3.metadata import read_object_metadata
from etl_framework.aws_s3.row_count import RowCounter
from etl_framework.aws_s3.partitions import discover_partitions
from etl_framework.aws_s3.formats import validate_format
import pyarrow.fs as pafs

session = AWSSession(AWSConfig(region="us-east-1"))
client = S3Client(session)

meta = read_object_metadata(client, "my-bucket", "data/part-0.parquet")

fs = pafs.S3FileSystem(region="us-east-1")
count = RowCounter(client, fs=fs).count("my-bucket", "data/part-0.parquet", "parquet")

scheme = discover_partitions(client, "my-bucket", "table/")

validate_format(client, "my-bucket", "data/part-0.parquet", "parquet",
                expected_schema={"id": "int64", "name": "string"})
```

### AWS in the Web UI

Add AWS credentials to a saved config (`aws_region`, `aws_access_key_id`,
`aws_secret_access_key`, `aws_session_token`, `aws_endpoint_url`,
`aws_verify_ssl`; the secret fields are encrypted at rest). The **AWS** tab
runs ad-hoc S3 checks against a selected config: object metadata, row counts,
Hive-style partition discovery, and format validation. The same operations are
available at `POST /api/aws/s3/{metadata,row-count,partitions,validate-format}`.
The S3 panel can also create tracked row-count, format-validation, and
partition-check jobs so the same checks flow through run history, scheduling,
DQ gates, and reports.

## Google Cloud Platform Testing

Atom supports Google Cloud Storage (`etl_framework/gcp/storage.py`), BigQuery
(`etl_framework/gcp/bigquery.py`), and Cloud Composer via the **Google Cloud**
tab and saved environment configurations (`gcp_*` and `airflow_*` fields, with
`gcp_credentials_json`, `airflow_password`, and `airflow_token` encrypted at
rest).

### Google Cloud Sign-In Options (`gcp_auth`)

| Mode | How it authenticates | When to use |
|---|---|---|
| `adc` (default) | `google.auth.default(...)` (Application Default Credentials) | Atom runs on GCP (GCE, GKE Workload Identity, Cloud Run, Cloud Composer) or locally with `gcloud auth application-default login` — no static keys stored in Atom. |
| `credentials_json` | Pasted JSON (`"type": "service_account"` or `"type": "external_account"`) | Running outside GCP with a service account JSON key, or keyless cross-cloud federation from AWS (see below). |
| `anonymous` | `AnonymousCredentials` | Local GCS / BigQuery emulators only; requires `gcp_storage_endpoint_url` or `gcp_bigquery_endpoint_url` and cannot be combined with impersonation. |

Set `gcp_impersonate_service_account` (with `adc` or `credentials_json`) when
you want the caller identity to mint short-lived tokens for a target service
account via `iamcredentials.googleapis.com`.

### Keyless Sign-In From AWS (Workload Identity Federation)

When Atom runs on AWS (EC2, ECS, or Lambda), you can connect to Google Cloud
without long-lived GCP service account keys by pasting a Google Cloud Workload
Identity Federation **`external_account`** JSON into `gcp_credentials_json`
(`gcp_auth = "credentials_json"`):

- Required `credential_source.environment_id`: `"aws1"` with a regional AWS STS
  `regional_cred_verification_url` (`sts.<region>.amazonaws.com`) and optional
  AWS IMDS endpoints (`169.254.169.254` or `[fd00:ec2::254]`).
- `token_url` must target `sts.googleapis.com` and optional
  `service_account_impersonation_url` must target
  `iamcredentials.googleapis.com`.
- Executable and local file credential sources are rejected by
  `etl_framework/gcp/credentials.py`.

### Airflow & Cloud Composer Sign-In Options (`airflow_auth`)

| Mode | How it authenticates | When to use |
|---|---|---|
| `google` | Google `AuthorizedSession` (`is_composer=True`) using the config's GCP credentials; resolves `composer_environment` (`projects/*/locations/*/environments/*`) via `composer.googleapis.com` or validates `.composer.googleusercontent.com` / `.composer.cloud.google.com` HTTPS URLs | Google Cloud Composer 2 / 3 environments. |
| `jwt` | `POST /auth/token` with `airflow_username` and `airflow_password` | Standalone Apache Airflow 3 deployments. |
| `mwaa` | AWS `mwaa:CreateWebLoginToken` using the config's AWS credentials and `mwaa_environment` | Amazon Managed Workflows for Apache Airflow (MWAA). |
| `basic` | HTTP Basic auth with `airflow_username` and `airflow_password` | Standalone Apache Airflow 2 deployments. |
| `bearer` | Static `Authorization: Bearer <airflow_token>` header | Airflow deployments fronted by a static API bearer token. |

### Required Google Cloud IAM Roles

Grant least-privilege IAM roles matching the features used:

| IAM Role | Used for |
|---|---|
| `roles/storage.objectViewer` | GCS object metadata, row counts, partition discovery, format validation, and read-only GCS file watcher / multi-file sources. |
| `roles/storage.objectAdmin` | Writing or deleting GCS objects (e.g., `file_transfer` destinations). |
| `roles/bigquery.jobUser` | Submitting BigQuery dry-run (`POST /api/gcp/bigquery/dry-run`) and query jobs (`POST /api/gcp/bigquery/query`, `bigquery_query` jobs, Matrix `gcp_bigquery`). |
| `roles/bigquery.dataViewer` | Reading BigQuery datasets and tables queried by BigQuery checks and Compare Matrix. |
| `roles/composer.user` | Looking up Cloud Composer environment metadata (`composer.environments.get`) and calling the Composer Airflow REST API. |
| `roles/iam.serviceAccountTokenCreator` | Required when `gcp_impersonate_service_account` or Workload Identity Federation service account impersonation is configured. |

### Google Cloud in the Web UI

Open the **Google Cloud** tab (`#gcp`) and select a saved config:

- **Cloud Storage**: Run ad-hoc Metadata, Row Count, Partitions, and Validate
  Format checks (`POST /api/gcp/storage/{metadata,row-count,partitions,validate-format}`),
  or create tracked `gcs_row_count`, `gcs_format_validation`, and
  `gcs_partition_check` jobs.
- **BigQuery**: Click **Estimate cost** (`POST /api/gcp/bigquery/dry-run`) to
  inspect `total_bytes_processed` without running the query, run read-only SQL
  (`POST /api/gcp/bigquery/query`), or create tracked `bigquery_query` jobs with
  row-count and DQ `metric_assertions`.
- **Cloud Composer**: Load DAGs, trigger a DAG run, refresh run status and task
  instances, run a DAG to completion, or create `airflow_dag_run` jobs using
  the `/api/aws/airflow/*` routes with Composer-appropriate polling defaults
  (`10` second poll interval, `360` max attempts = 60 minutes).

### Cost, Row, and Size Limits

- **BigQuery billing cap (`gcp_max_bytes_billed`)**: Defaults to **10 GiB**
  (`10737418240` bytes) on every saved config and is always sent as
  `maximum_bytes_billed` unless overridden per query/job. BigQuery rejects
  queries whose estimated bytes billed exceed this limit before executing.
- **CSV / JSON streaming scan limit**: `gcs_row_count` (and S3 streaming scan)
  streams CSV and JSON objects up to **1 GiB** (`1073741824` bytes); larger
  files raise `ObjectTooLargeError`. Parquet and ORC read footer metadata
  instead of scanning the object body.
- **Matrix Compare row limit**: Compare -> Matrix (`MATRIX_MAX_ROWS`) enforces
  a **1,000,000-row** cap per side (including `gcp_bigquery` sources). BigQuery
  ad-hoc/job queries also cap in-memory sampled rows at `max_rows` (default
  `100`) while reporting exact `total_rows`.

### Live GCP & Cross-Cloud Acceptance Tests

- **Local Docker cross-cloud acceptance (`tests/e2e/66-cross-cloud-live.spec.ts`)**:
  Gated by `E2E_LIVE_BACKENDS=1` (with `COMPOSE_PROJECT_NAME=atom` so `floci`'s
  `atom_default` bridge network matches). Exercises UI config and file-server
  setup across AWS (`floci` S3 + Athena), GCP (`fake-gcs` + `bigquery`), and
  Airflow 3 (`airflow3` JWT), a 5-step saved sequence (`airflow_dag_run` ->
  `file_transfer` S3 to GCS -> `gcs_row_count` -> `multi_file` S3 vs GCS ->
  `bigquery_query`), single-cell Cloud Storage mutation detection on re-run, and
  a Matrix BigQuery-vs-Athena comparison from the UI.
- **Opt-in real Google Cloud project test (`tests/integration/test_gcp_real.py`)**:
  Skipped unless `ATOM_GCP_LIVE=1`. Reads all project, environment, bucket,
  object key, DAG, and SQL values from environment variables (never hardcoded or
  logged):

| Variable | Required | Description |
|---|---|---|
| `ATOM_GCP_LIVE` | Yes (`1`) | Enables `tests/integration/test_gcp_real.py`. |
| `ATOM_GCP_PROJECT` | Yes | Google Cloud project ID. |
| `ATOM_GCP_AUTH` | No | `adc` (default) or `credentials_json`. |
| `ATOM_GCP_CREDENTIALS_JSON` | If `credentials_json` | Service account or `external_account` JSON payload. |
| `ATOM_GCP_LOCATION` | No | Optional BigQuery location (e.g. `US`, `EU`). |
| `ATOM_GCP_IMPERSONATE_SA` | No | Optional service account email to impersonate. |
| `ATOM_GCP_COMPOSER_ENV` | Composer test* | `projects/*/locations/*/environments/*` resource name. |
| `ATOM_GCP_AIRFLOW_URL` | Composer test* | Direct Composer `.composer.googleusercontent.com` or `.composer.cloud.google.com` HTTPS URL (alternative to `ATOM_GCP_COMPOSER_ENV`). |
| `ATOM_GCP_COMPOSER_DAG_ID` | Composer test | Existing DAG ID to list and trigger. |
| `ATOM_GCP_GCS_BUCKET` | GCS test | Existing Cloud Storage bucket name. |
| `ATOM_GCP_GCS_KEY` | GCS test | Existing Cloud Storage object key. |
| `ATOM_GCP_GCS_FMT` | No | `csv`, `json`, `parquet`, or `orc` (inferred from key suffix if omitted). |
| `ATOM_GCP_BQ_QUERY` | BigQuery test | Read-only SQL query for dry-run cost estimation. |
| `ATOM_GCP_BQ_BILLING_TEST_QUERY` | No | Read-only query over a real table (> 1 byte processed) to verify Google rejects `maximum_bytes_billed=1`; defaults to `ATOM_GCP_BQ_QUERY`. |

```powershell
$env:ATOM_GCP_LIVE = "1"
$env:ATOM_GCP_PROJECT = "my-gcp-project"
# Set ATOM_GCP_COMPOSER_ENV / ATOM_GCP_COMPOSER_DAG_ID / ATOM_GCP_GCS_* / ATOM_GCP_BQ_QUERY as needed
python -m pytest tests/integration/test_gcp_real.py -v
```

## Architecture

Additional runtime capabilities:

- Trend responses are cached briefly and automatically invalidated when matching result rows change.
- Active run progress can be streamed from `GET /api/runs/{run_id}/stream`; the web UI uses this SSE stream with polling fallback.
- External monitor jobs can be created for SAP BO reports, Automic job/run lookups, and dbt artifact summaries.
- Audit events are visible in the History tab and queryable with `GET /api/audit`.

```text
Browser
  Alpine.js SPA
  Tabs: Config, Launch, Monitor, History, Adapters, Reports, Compare, AWS, Google Cloud, Contracts
      |
      | HTTP / JSON / HTML
      v
FastAPI app  (BearerTokenMiddleware on all /api/* routes)
  api/routes/configs.py
  api/routes/jobs.py          — CRUD, DQ rules, depends_on, EXPLAIN validate
  api/routes/runs.py          — runs, SSE stream, trends, badges, baseline, mismatch-distribution, cancel, test-suite
  api/routes/audit.py         — GET /api/audit event log
  api/routes/tokens.py        — API token CRUD
  api/routes/notifications.py — webhook CRUD + test ping
  api/routes/schedules.py     — cron schedule CRUD + run-now
  api/routes/lineage.py          — job lineage graph
  api/routes/profiles.py         — column profile + suggest-rules endpoints
  api/routes/schema_snapshots.py — schema snapshot history endpoint
  api/routes/contracts.py        — data contract CRUD, status, breaches, versions, rules, schema
  api/routes/adapters.py
  api/routes/compare.py
  api/routes/health.py
      |
      v
Core framework
  etl_framework/reconciliation   — ReconciliationEngine, DQEngine, polars/pandas backends
  etl_framework/runner
  etl_framework/reporting
  etl_framework/repository       — ORM models, repositories (incl. AuditRepository, ContractRepository)
  etl_framework/sap_bo
  etl_framework/automic
  api/services/run_executor.py          — retry, DAG resolution, DQ evaluation, all job types; cooperative cancel check after each step
  api/services/pytest_runner.py         — spawn pytest subprocess, parse output, stream progress, support cancel
  api/services/contract_breach_checker.py — post-run hook: open/resolve contract breaches
  api/services/run_cancel.py            - NEW: handles the logic for run cancellation.
  api/services/audit_service.py         — actor extraction + AuditRepository facade
  api/services/dbt_artifact_parser.py   — parse run_results.json / manifest.json
  api/services/profile_service.py       — compute_profile(), detect_drift()
  api/services/schema_snapshot_service.py — capture_schema(), diff_schemas()
  api/services/notifier.py       — webhook fire-and-forget (incl. contract.breached/resolved/escalated)
  api/services/scheduler.py      — APScheduler wrapper (incl. 15-min contract escalation job)
      |
      v
SQLite by default, or SQLAlchemy-compatible database via ETL_DATABASE_URL
Logs and metric sidecars under ./logs
HTML reports under ./reports
```

The frontend is served by FastAPI from `frontend/`:

- `frontend/index.html`
- `frontend/app.js`
- `frontend/styles.css`
- `frontend/vendor/tailwind.css` — pre-built Tailwind CSS (tree-shaken from actual class usage)
- `frontend/vendor/alpine.min.js` — Alpine.js v3.14.1
- `frontend/vendor/chart.umd.min.js` — Chart.js v4.4.3

All frontend assets are self-contained. The UI makes no requests to CDNs or external hosts and is safe to deploy in air-gapped corporate networks.

The default database is SQLite at `./etl_framework.db`. Existing SQLite databases are updated at startup — new columns and tables are added automatically.

## Requirements

Minimum:

- Python 3.11 or later
- pip
- Windows PowerShell, macOS shell, or Linux shell

Recommended for this workspace:

- Python 3.14
- Microsoft ODBC Driver 17 or 18 for SQL Server if using live SQL Server connections
- Network access to SAP BO RESTful Web Services if using live BO features
- Network access to Automic REST API if using live Automic features

Python dependencies are declared in [pyproject.toml](pyproject.toml).

## Installation

### 1. Clone And Enter The Repository

```powershell
git clone <repo-url>
cd C:\atom
```

On macOS or Linux:

```bash
git clone <repo-url>
cd atom
```

### 2. Create A Virtual Environment

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

macOS or Linux:

```bash
python -m venv .venv
source .venv/bin/activate
```

### 3. Install The Application

Always install with `-c constraints.txt`. It pins every dependency (including
all extras) to the versions the last release was built and tested with.
Without it pip takes the newest release of everything, which an on-prem
package mirror may not serve yet: the on-prem Nexus only allows releases
older than 7 days, so an unpinned install fails on packages such as
`fastapi` or `annotated-doc` a few days after they are published.
`pip install -r requirements.txt` applies the constraints automatically.

Basic install:

```powershell
pip install -c constraints.txt -e .
```

Development install:

```powershell
pip install -c constraints.txt -e ".[dev]"
```

Optional extras:

```powershell
pip install -c constraints.txt -e ".[json-logging]"
pip install -c constraints.txt -e ".[tracing]"
pip install -c constraints.txt -e ".[metrics]"
pip install -c constraints.txt -e ".[netezza]"
```

Updating the pins: regenerate `constraints.txt` with a cut-off at least 8 days
in the past (the command is in the file's header), then run
`python scripts/check_dependency_age.py`. It exits non-zero if any pinned
version is younger than 7 days, so the mirror would block it. CI runs the same
check.

`[netezza]` is required for any environment with `db_type: netezza`, for both
the `nzpy` and the ODBC driver. It pulls in `nzalchemy`, which supplies the
SQLAlchemy dialect itself — the `nzpy` driver alone registers none, and
connecting without it fails with
`Can't load plugin: sqlalchemy.dialects:netezza.nzpy`.

All common extras:

```powershell
pip install -e ".[json-logging,tracing,metrics,dev]"
```

`polars`, `pyarrow`, and `beautifulsoup4` are bundled as core dependencies and are included in the base `pip install -e .`.

## Configuration

### Authentication

All `/api/*` routes (except `/api/health`) require a Bearer token. See [docs/auth.md](docs/auth.md) for the full reference.

#### Bootstrap (first run)

The database starts empty. The first `POST /api/tokens` requires no auth and always creates an admin token.

**Option A — Web UI**

1. Start the server and open `http://127.0.0.1:8000`.
2. The auth modal appears automatically. Enter a name (e.g. `admin`) and click **Create Token**.
3. The raw token is shown once — copy it now.
4. Paste it into the **Use existing token** field and click **Activate**.
5. The token is stored in `sessionStorage` and sent automatically. It clears when the tab closes.

**Option B — curl (scripted or CI)**

```bash
ADMIN_TOKEN=$(curl -sS -X POST http://localhost:8000/api/tokens \
  -H "Content-Type: application/json" \
  -d '{"name": "admin"}' \
  | python -c "import sys,json; print(json.load(sys.stdin)['raw_token'])")

echo "$ADMIN_TOKEN"   # store in a password manager — shown once only
```

After bootstrap, all `POST /api/tokens` calls require an admin `Authorization` header.

#### Create a standard user token

```bash
curl -sS -X POST http://localhost:8000/api/tokens \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "alice", "is_admin": false, "expires_at": "2027-01-01T00:00:00Z"}'
```

#### Verify a token

```bash
curl http://localhost:8000/api/auth/verify \
  -H "Authorization: Bearer $ADMIN_TOKEN"
# → {"ok": true, "actor": "admin", "is_admin": true}
```

API clients: pass `Authorization: Bearer etl_<token>` on every request.

### Application Database

The application database is controlled by `ETL_DATABASE_URL`.

Default:

```text
sqlite:///./etl_framework.db
```

Windows PowerShell examples:

```powershell
# Use default local SQLite database
Remove-Item Env:\ETL_DATABASE_URL -ErrorAction SilentlyContinue

# Use a specific SQLite database
$env:ETL_DATABASE_URL = "sqlite:///C:/atom/etl_framework.db"
```

For non-SQLite deployments, set any SQLAlchemy-supported database URL and ensure the required driver is installed.

### Saved Environment Configs

Environment configs can be created in the Config tab or through `/api/configs`. A config stores values such as:

- `db_type`
- `db_host`
- `db_port`
- `db_name`
- `db_user`
- `db_password`
- `db_driver`
- `db_sslmode` — libpq SSL mode for the Postgres types; defaults to `prefer` for `postgresql` and `require` for `aurora_postgresql`
- `db_connect_timeout`
- `bo_url`
- `bo_user`
- `bo_password`
- `bo_auth_type` — the SAP BO CMS security plugin to authenticate against: `secEnterprise` (default), `secWinAD`, `secLDAP`, or `secSAPR3`. On-premises SAP BO deployments that authenticate users against Active Directory must set this to `secWinAD` — logging on with `secEnterprise` against an AD-only account returns HTTP 401 ("Authentication failed") even with correct credentials.
- `bo_timeout`
- `automic_url`
- `automic_user`
- `automic_password`

`db_type` is one of `mssql`, `netezza`, `oracle`, `postgresql`, or `aurora_postgresql`. The two Postgres types use port `5432` by default (applied when `db_port` is absent or still the SQL Server default `1433`) and driver `psycopg` (applied when `db_driver` is absent or a SQL Server ODBC name); install it with `pip install 'etl-framework[postgres]'`. They add the optional `db_sslmode` field (`disable`, `prefer`, `require`, `verify-ca`, or `verify-full`) described above. For Aurora, set `db_host` to the cluster (writer) or reader endpoint.

`chunk_size` means rows per cursor fetch from a single query: the engine streams one query in server-side cursor batches rather than paging with `ORDER BY`/`OFFSET`, so chunked loads work without key columns and on every supported dialect.

### Config Overlays & Secret Providers (standalone CLI)

The **standalone CLI runner** (`python -m etl_framework.runner.cli --config <file.yml> --source-env dev --target-env prod`) reads its own YAML file — separate from the web app's DB-backed configs above — via `etl_framework.config.loader.ConfigLoader`. That file supports two things worth knowing about:

**1. A `base` overlay** — shared settings merged under every named environment (per-environment keys win on conflict). Keeps multi-environment files from repeating themselves:

```yaml
environments:
  base:                     # not itself an environment — merged into every one below
    db_port: 1433
    db_driver: "ODBC Driver 17 for SQL Server"
    db_password: secret://env/DB_PASSWORD

  dev:
    db_host: dev-sql.internal
    db_name: dev_db

  qa:
    db_host: qa-sql.internal
    db_name: qa_db

  prod:
    db_host: prod-sql.internal
    db_name: prod_db
    db_password: secret://env/PROD_DB_PASSWORD   # overrides base for this env only
```

**2. `secret://<provider>/<name>` values** — resolved at load time instead of being read as a literal string. The built-in `env` provider reads an environment variable (`secret://env/DB_PASSWORD` → `os.environ["DB_PASSWORD"]`); a missing variable raises a clear `ValueError` rather than silently passing through an empty password. Register a custom provider (Vault, Azure Key Vault, ...) once at process startup:

```python
from etl_framework.config.secrets import register_provider

class VaultSecretProvider:
    def get(self, name: str) -> str:
        ...  # fetch `name` from your secret store

register_provider("vault", VaultSecretProvider())
# now usable in YAML as: db_password: secret://vault/prod-db-password
```

`${ENV_VAR}` substitution (the older mechanism) still works unchanged for values that aren't `secret://` URIs.

Example API request:

```powershell
$headers = @{ Authorization = "Bearer etl_<your-token>" }

$body = @{
  name = "dev-sql"
  env_name = "dev"
  config_data = @{
    db_host = "sql-dev.internal"
    db_port = 1433
    db_name = "warehouse_dev"
    db_user = "etl_user"
    db_password = "secret"
    db_driver = "ODBC Driver 17 for SQL Server"
    bo_url = "http://bo-server:6405"
    bo_user = "bo_user"
    bo_password = "secret"
    automic_url = "http://automic:8080"
    automic_user = "automic_user"
    automic_password = "secret"
  }
} | ConvertTo-Json -Depth 6

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/configs" -Body $body -ContentType "application/json" -Headers $headers
```

### Named Connections (Multiple DB Connections Per Environment)

A single saved config can define more than one database connection under a `connections` map, so one environment entry (with one set of BO/Automic settings) can target several databases — e.g. `hr_db` and `finance_db` inside the same `prod` config.

```json
{
  "name": "prod-main",
  "env_name": "prod",
  "config_data": {
    "db_host": "sql-prod.internal",
    "db_name": "default_db",
    "db_user": "etl_user",
    "db_password": "secret",
    "connections": {
      "hr_db": { "db_host": "hr-sql-prod.internal", "db_name": "HR" },
      "finance_db": { "db_host": "fin-sql-prod.internal", "db_name": "FIN" }
    }
  }
}
```

**How it resolves:**

- Each entry under `connections` may override any subset of `db_host`, `db_port`, `db_name`, `db_user`, `db_password`, `db_driver`, `db_pool_size`, `db_pool_overflow`, `db_pool_timeout`, `db_pool_recycle`, `db_connect_timeout`. Fields left out fall back to the top-level config values.
- The merged result is validated as a strict `EnvironmentConfig` — if a required field (e.g. `db_host`, `db_password`) is missing after merging, the request fails with `422` and field-level detail.
- Picking no named connection behaves exactly as before — the run or compare uses the top-level config values directly.
- An unknown connection name is rejected with `422` at request time, before any query runs.

**Where it's used:**

- **Run trigger** (`POST /api/runs`) — `source_connection` / `target_connection` select a named connection from the config used for `source_env` / `target_env` respectively.
- **SQL Direct Compare** (`POST /api/compare/sql`) — `connection_a` / `connection_b` select a named connection from `config_id_a` / `config_id_b` respectively.
- **Web UI** — the Config modal has a **Named Connections** section for adding, editing, and removing connections on a saved config. The Launch tab's Run Settings panel and the Compare tab's SQL Direct Compare cards show a connection picker dropdown whenever the selected config has named connections.
- Secrets in `connections` entries are masked the same way as top-level config fields when a config is read back via the API or UI (`db_password`, etc. are never returned in plaintext after creation).

### API Endpoints (REST API Data Sources)

A saved config can also define named REST API endpoints under an `api_endpoints` map, so a config with DB/BO/Automic settings can also point at one or more HTTP APIs — e.g. an internal microservice or partner API you want to reconcile against a database table.

```json
{
  "name": "prod-main",
  "env_name": "prod",
  "config_data": {
    "api_endpoints": {
      "orders_api": {
        "base_url": "https://api.example.com/v1/orders",
        "method": "GET",
        "auth_type": "bearer",
        "bearer_token": "secret-token",
        "headers": { "Accept": "application/json" },
        "response_format": "json",
        "json_root_path": "data.items",
        "pagination_type": "cursor",
        "pagination_cursor_path": "meta.next_cursor",
        "pagination_cursor_param": "cursor",
        "pagination_max_pages": 50
      }
    }
  }
}
```

**Ingesting multiple endpoints on the same host:** set a top-level `api_base_host` on the config and give each endpoint a `path` instead of repeating the full `base_url`:

```json
{
  "config_data": {
    "api_base_host": "https://api.example.com/v1",
    "api_endpoints": {
      "orders_api":    { "path": "orders",    "auth_type": "bearer", "bearer_token": "secret-token" },
      "customers_api": { "path": "customers", "auth_type": "bearer", "bearer_token": "secret-token" },
      "invoices_api":  { "path": "/invoices",  "auth_type": "bearer", "bearer_token": "secret-token" }
    }
  }
}
```

`api_base_host` and `path` are joined (`/` normalized either way). An endpoint that sets its own `base_url` ignores `api_base_host`/`path` entirely (explicit `base_url` always wins) — handy for the rare endpoint that lives on a different host. Auth, headers, and pagination settings are still per-endpoint; only the host is shared.

**Fields per endpoint:**

| Field | Default | Description |
|---|---|---|
| `base_url` | `""` | Full URL, must include `http://` or `https://` if set. Required unless `path` + config-level `api_base_host` are both set |
| `path` | `""` | Path appended to the config's top-level `api_base_host` when `base_url` is not set; ignored if `base_url` is set |
| `method` | `GET` | `GET` or `POST` |
| `auth_type` | `none` | `none`, `api_key`, `bearer`, or `basic` |
| `api_key_header` / `api_key` | `X-API-Key` / `""` | Header name and value when `auth_type = api_key` |
| `bearer_token` | `""` | Sent as `Authorization: Bearer <token>` when `auth_type = bearer` |
| `basic_username` / `basic_password` | `""` / `""` | HTTP Basic credentials when `auth_type = basic` |
| `headers` / `query_params` | `{}` / `{}` | Extra headers / query string parameters sent on every request |
| `body` | `null` | JSON body sent when `method = POST` |
| `timeout` | `30` | Per-request timeout in seconds |
| `verify_ssl` | `true` | Set `false` to skip TLS certificate verification (trusted internal endpoints only) |
| `response_format` | `json` | `json` or `csv` |
| `json_root_path` | `""` | Dot-path to the array of records inside a JSON response (e.g. `data.items`); empty means the response body itself is the array |
| `pagination_type` | `none` | `none`, `cursor`, or `page` |
| `pagination_cursor_path` / `pagination_cursor_param` | `""` / `cursor` | Dot-path to the next-page cursor/URL in the response, and the query param used to send it back (ignored if the cursor value is itself a full URL — it's followed directly) |
| `pagination_page_param` / `pagination_size_param` / `pagination_page_size` | `page` / `limit` / `100` | Query param names and page size for page/limit-style pagination |
| `pagination_max_pages` | `50` | Safety cap on the number of pages fetched (1–1000) |

**Where it's used:**

- **Compare tab** — both **BO Report Compare** and **Column Stats** accept `source_type: "api"` for either side, referencing `config_id` + `api_endpoint_name`. See [Compare Tab](#compare-tab).
- **Jobs** — the `api_reconciliation` job type reconciles `source_api_endpoint` against `target_api_endpoint`. See [Job Types Reference](#job-types-reference).
- **Adapters tab / API** — `POST /api/adapters/rest-api/test` checks connectivity (one page only); `POST /api/adapters/rest-api/preview` fetches a sample of rows to confirm parsing before wiring it into a job or comparison.
- **Web UI** — the Config modal has an **API Endpoints** section (parallel to Named Connections) for adding, editing, testing, and previewing endpoints on a saved config.
- Secrets (`api_key`, `bearer_token`, `basic_password`) are masked the same way as other config secrets when read back via the API or UI.

### YAML Import

Configs can also be imported as YAML through `/api/configs/import-yaml`. The YAML should describe one or more named environments. Keep secrets out of source control.

### Run Settings

Every run accepts a `run_settings` block. See [Run Settings Reference](#run-settings-reference) for the full table of options and their defaults.

## Development Deployment

Start the server with reload:

```powershell
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload
```

Open:

- Web UI: `http://127.0.0.1:8000`
- OpenAPI: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`
- Health: `http://127.0.0.1:8000/api/health`

If port 8000 is already in use:

```powershell
python -m uvicorn api.main:app --host 127.0.0.1 --port 8004 --reload
```

## Production Deployment

For production, do not use `--reload`.

Single-process production command:

```powershell
python -m uvicorn api.main:app --host 0.0.0.0 --port 8000
```

Multiple worker command:

```powershell
python -m uvicorn api.main:app --host 0.0.0.0 --port 8000 --workers 4
```

Recommended production checklist:

- Use a dedicated virtual environment.
- Pin dependency versions in a lock file or deployment manifest.
- Set `ETL_DATABASE_URL` explicitly.
- Put the app behind a reverse proxy such as IIS, nginx, or a platform load balancer.
- Terminate TLS at the proxy or platform edge.
- Restrict network access to `/docs` if the API is exposed outside a trusted network.
- Back up `etl_framework.db` if using SQLite.
- Back up `logs/` and `reports/` if those artifacts are operationally important.
- Configure log rotation for `logs/etl_framework.log`.
- Store credentials outside Git.
- Prefer a managed database instead of SQLite when multiple app instances write concurrently.
- Create at least one API token before exposing the app to users.

### Windows Service Pattern

One practical Windows deployment is:

1. Create `C:\atom\.venv`.
2. Install with `pip install -e ".[json-logging,dev]"` or your selected extras.
3. Create a service using NSSM, Windows Task Scheduler, or your enterprise process manager.
4. Service command:

```powershell
C:\atom\.venv\Scripts\python.exe -m uvicorn api.main:app --host 0.0.0.0 --port 8000
```

5. Working directory:

```text
C:\atom
```

6. Environment:

```text
ETL_DATABASE_URL=sqlite:///C:/atom/etl_framework.db
```

## On-Premises Deployment

This application is designed to work in air-gapped and corporate network environments where browser access to the internet is blocked. The UI has no runtime dependency on any CDN, external font service, or third-party host.

### What Is Self-Contained

All frontend libraries are vendored and committed to the repository. The browser only ever loads files served by the FastAPI process itself:

| File | Library | Size |
|---|---|---|
| `frontend/vendor/tailwind.css` | Tailwind CSS v3 (tree-shaken) | ~17 KB |
| `frontend/vendor/alpine.min.js` | Alpine.js v3.14.1 | ~44 KB |
| `frontend/vendor/chart.umd.min.js` | Chart.js v4.4.3 | ~201 KB |

There are no Google Fonts requests, no `jsdelivr.net` requests, and no `cdn.tailwindcss.com` requests. The font stack falls back to the OS system font (`system-ui`, `Segoe UI`, `sans-serif`).

The Python API itself has no outbound internet dependencies at runtime. All pip packages are installed from your internal PyPI mirror or from a pre-built wheel cache.

### Server Requirements

No Node.js is required on the deployment server. The vendored files are pre-built and committed. Only Python is needed:

- Python 3.11 or later
- pip (to install the application)
- Microsoft ODBC Driver 17 or 18 for SQL Server (if using live database connections)

### Deployment Steps

**1. Transfer the code to the on-premises server**

Either clone directly from your internal Git mirror, or copy the archive:

```powershell
# From an internal Git mirror
git clone https://git.internal.corp/etl-framework.git C:\atom

# Or copy a zip and extract
Expand-Archive -Path etl-framework.zip -DestinationPath C:\atom
```

**2. Create and activate a virtual environment**

```powershell
cd C:\atom
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**3. Install from a local PyPI mirror or pre-downloaded wheels**

If the server has access to an internal PyPI mirror (Artifactory, Nexus, etc.):

```powershell
pip install -e . --index-url https://pypi.internal.corp/simple/
```

If working completely offline with pre-downloaded wheels:

```powershell
# On a machine with internet access, download all wheels first:
pip download -e . -d ./wheels/

# Transfer ./wheels/ to the server, then install offline:
pip install -e . --no-index --find-links=./wheels/
```

**4. Set required environment variables**

```powershell
$env:ETL_DATABASE_URL = "sqlite:///C:/atom/etl_framework.db"
```

**5. Start the server**

```powershell
C:\atom\.venv\Scripts\python.exe -m uvicorn api.main:app --host 0.0.0.0 --port 8000
```

**6. Open the UI**

Navigate to `http://<server-hostname>:8000` from a browser on the corporate network. The UI loads entirely from the server — no internet access is required on either the server or the client browser.

### Verifying No External Requests

To confirm the browser is not calling any external hosts, open the browser developer tools (F12), go to the **Network** tab, reload the page, and filter by domain. All requests should resolve to your server hostname only. You should see:

- `GET /` → `index.html`
- `GET /vendor/tailwind.css`
- `GET /vendor/alpine.min.js`
- `GET /vendor/chart.umd.min.js`
- `GET /styles.css`
- `GET /app.js`
- `GET /api/health`

No requests to `cdn.tailwindcss.com`, `cdn.jsdelivr.net`, `fonts.googleapis.com`, or any other external host.

### Updating Vendor Files After UI Changes

The vendored files are committed to source control so the server never needs Node.js or internet access. If you modify the HTML or JS and add new Tailwind utility classes, regenerate the CSS on a developer machine that has Node.js:

```powershell
# One-time: install dev dependencies
npm install

# Rebuild Tailwind CSS from current HTML/JS class usage
npm run build:css
# Outputs: frontend/vendor/tailwind.css

# Commit the updated file
git add frontend/vendor/tailwind.css
git commit -m "rebuild tailwind css"
```

The Alpine.js and Chart.js files only need to be regenerated when upgrading their versions. To update them:

```powershell
npm install alpinejs@<version> chart.js@<version> --save-dev
copy node_modules\alpinejs\dist\cdn.min.js frontend\vendor\alpine.min.js
copy node_modules\chart.js\dist\chart.umd.js frontend\vendor\chart.umd.min.js
git add frontend/vendor/
git commit -m "bump alpinejs and chart.js vendor files"
```

### Updating the UI After HTML or JS Changes

`frontend/index.html` is itself a build output, exactly like `frontend/vendor/tailwind.css` above — it is committed to source control so the server never needs Node.js at runtime, but it is generated at dev time from smaller, per-tab source files.

- Each tab's markup lives in its own partial: `frontend/partials/tab-<name>.html` (e.g. `tab-config.html`, `tab-launch.html`, `tab-monitor.html`, ...). Shared shell markup (the `<head>`, nav bar, modals, toast container, and `<script>` tags) lives directly in `frontend/index.template.html`, alongside `<!-- INCLUDE: partials/tab-<name>.html -->` markers showing where each partial is stitched in.
- Each tab's behavior lives in its own module: `frontend/features/<name>.js`, loaded via `<script>` tags in `frontend/index.template.html`.
- Naming exception: `frontend/partials/tab-launch.html` gates on `x-show="currentView === 'jobs'"`, not `'launch'` — the partial name follows `features/launch.js` (Task 2's naming), but the tab's actual `currentView` identity string is the older `'jobs'`. All 10 other partials match their `currentView` value 1:1 with their filename.

To change a tab, edit its partial (`frontend/partials/tab-<name>.html`) and/or its feature module (`frontend/features/<name>.js`), then rebuild the concatenated HTML on a developer machine that has Node.js:

```powershell
# One-time: install dev dependencies
npm install

# Rebuild frontend/index.html from index.template.html + partials/*.html
npm run build:html
# Outputs: frontend/index.html

# Commit the regenerated file alongside the partial you edited
git add frontend/partials/tab-<name>.html frontend/index.html
git commit -m "update <name> tab"
```

CI runs `npm run build:html` and fails the build if the regenerated `frontend/index.html` differs from the committed copy — this guarantees the partials and the committed HTML never drift apart. Never hand-edit `frontend/index.html` directly; edits there will be silently overwritten the next time someone runs `npm run build:html` and will cause CI to fail if committed without also updating the source partial.

### Reverse Proxy Configuration

For production, place the application behind IIS, nginx, or your corporate reverse proxy. Example nginx upstream block:

```nginx
upstream etl_framework {
    server 127.0.0.1:8000;
}

server {
    listen 443 ssl;
    server_name etl.internal.corp;

    location / {
        proxy_pass http://etl_framework;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        # Required for SSE (Server-Sent Events) on the Monitor tab
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600;
    }
}
```

The `proxy_buffering off` setting is required for the **Monitor** tab's live run stream (`GET /api/runs/{run_id}/stream`) to deliver progress events in real time.

### Troubleshooting On-Premises

**UI blank or unstyled after deployment**

Check the browser Network tab for failed requests. If `vendor/tailwind.css`, `vendor/alpine.min.js`, or `vendor/chart.umd.min.js` return 404, the vendor files were not included in the deployment package. Verify `frontend/vendor/` is present on disk:

```powershell
Get-ChildItem C:\atom\frontend\vendor\
```

Expected output:
```
alpine.min.js         44 KB
chart.umd.min.js     201 KB
tailwind.css          17 KB
```

**SSE progress stream not updating (Monitor tab)**

If progress events do not arrive in real time, a reverse proxy is buffering the SSE response. Add `proxy_buffering off` (nginx) or equivalent IIS response buffering configuration. The UI falls back to 5-second polling automatically if the SSE connection drops.

**pip install fails with no network**

Use the offline wheel approach described in step 3 above. Alternatively, install from an internal Artifactory or Nexus PyPI mirror by setting `--index-url`.

**SQL Server connection error**

Install Microsoft ODBC Driver 17 or 18 for SQL Server from your internal software distribution. Verify the installed driver name matches `db_driver` in your saved config (default: `ODBC Driver 17 for SQL Server`).

## Docker Or Service Deployment

There is no committed application Dockerfile in this repository at the time of writing. A minimal container deployment should:

- Use Python 3.11 or later.
- Copy the repository.
- Install the package with required extras.
- Expose the selected uvicorn port.
- Mount persistent volumes for:
  - `/app/etl_framework.db` or the configured database
  - `/app/logs`
  - `/app/reports`

Example container command:

```bash
python -m uvicorn api.main:app --host 0.0.0.0 --port 8000
```

For Kubernetes or container platforms, run one app instance per SQLite database. If scaling horizontally, use a server database through `ETL_DATABASE_URL`.

## Database And Storage

### Database Tables

The repository layer stores:

| Table | Purpose |
|---|---|
| `saved_configs` | Named environment connection configs |
| `saved_jobs` | Job definitions including DQ rules and dependencies in `params` JSON |
| `test_runs` | Run-level records with status, env pair, baseline flag |
| `test_results` | Per-job reconciliation results |
| `mismatch_details` | Row-level mismatch records, acceptance state |
| `api_tokens` | Hashed Bearer tokens |
| `notification_hooks` | Webhook endpoints with event filters |
| `scheduled_runs` | Cron-driven job sequences |
| `job_lineage_edges` | Job-to-job dependency edges (synced from `depends_on`) |
| `audit_events` | Immutable log of all mutating API actions with actor, action, resource, and diff |
| `column_profiles` | Per-column statistics captured by `profile` job runs (null rate, distinct count, percentiles, etc.) |
| `schema_snapshots` | Column-name-and-type snapshots captured by `schema_snapshot` job runs, with environment tag |
| `contracts` | Named data contracts with source job, owner, SLA hours, consumers, version, and active flag |
| `contract_versions` | Immutable version bump history for each contract (minor/major, note, timestamp) |
| `contract_breaches` | Per-contract breach records with open/resolved timestamps, escalation flag, and duration |

Startup calls `init_db()`, creates missing tables, and applies lightweight SQLite column additions for existing local databases.

### Files Written By The App

| Path | Purpose |
|---|---|
| `etl_framework.db` | Default SQLite app database. |
| `logs/etl_framework.log` | Main application log. |
| `logs/metrics_<run_id>.json` | Metrics sidecar for a run. |
| `reports/report_<run_id>.html` | Generated HTML report. |

## Using The Web UI

The web UI has eight tabs.

### Config

Use this tab to:

- Create saved environment configs.
- Edit connection details.
- **Named Connections** — add, expand/collapse, and remove multiple named DB connections within a single config (e.g. `hr_db`, `finance_db`), each overriding only the DB fields it needs while sharing the config's BO/Automic settings. See [Named Connections](#named-connections-multiple-db-connections-per-environment).
- Validate config values.
- Store SAP BO and Automic credentials for adapter workflows.
- **Import YAML** — expand the "Import YAML" card, paste a YAML block defining one or more named environments, and click Import to create all configs in one step.
- **Custom Variables** — define reusable `{{name}}` placeholders and override them per Config. See [Custom Variables Reference](#custom-variables-reference) below.
- **Security** — create and manage API tokens. Created tokens are stored in `sessionStorage` (cleared when the browser tab closes).
- **Notifications** — add webhook endpoints with event filters and optional HMAC-SHA256 secret signing.

### Custom Variables Reference

Custom Variables let you define a named value once and reference it in any job's SQL query, BO/DS/API parameters, or other text fields as `{{name}}`. At run time the placeholder is replaced with the resolved value before the job executes — so a value shared by many jobs (a report date, a batch id) is edited in one place instead of in every job that uses it.

**1. Define a global variable**

- Open **Config** tab → **Custom Variables** card → **+ Add variable**.
- Enter a **Name** (letters, digits, underscore only — this is exactly what you'll type inside `{{ }}`, so `run_date` becomes `{{run_date}}`). The name cannot be changed after creation; delete and recreate it if you need a new name.
- Pick a **Type**: `text`, `number`, `date`, or `alphanumeric` (letters and digits only, no spaces or punctuation). See the type table below for the exact format each expects.
- Optionally set a **Default value**. Leave it blank if every Config/launch should supply its own value.
- Optionally add a **Description** for your own reference.
- Click **Save**.

| Type | Accepted values |
|---|---|
| `text` | Any string. |
| `alphanumeric` | Letters and digits only, e.g. `B17`. |
| `number` | An integer or decimal, e.g. `42` or `3.14`. |
| `date` | A literal `YYYY-MM-DD`, or a dynamic expression: `today`, `today-1`, `today+7`, etc. A dynamic expression is evaluated fresh every time the variable is resolved, so `today-1` always means "yesterday" without ever editing it. |

A date variable can be formatted where it is used: `{{name:%Y%m%d}}` (Python strftime).

**2. (Optional) Override the value for one Config**

- Open **Config** tab → edit (or create) a Config → scroll to the **Variable Overrides** section, which lists every global variable.
- Type a value into any variable's input to override it for runs launched against this Config. Leave it blank to inherit the global default.
- Click **Save**.

**3. Reference the variable inside a job**

- Open **Launch** tab → create or edit a job.
- Anywhere you'd normally type a literal value — the SQL **Query** field, a BO report parameter's value, a DS/API job parameter, a header, a query-string param — type `{{name}}` instead (e.g. `{{run_date}}`). Substitution walks every text field in the job, so it works in nested parameter structures too, not just the main query.
- Save the job normally. Nothing special is required at save time — the placeholder is stored as literal text and only resolved when the job runs.

```sql
SELECT * FROM sales WHERE order_date = '{{run_date}}'
```

**4. (Optional) Override the value for one launch only**

- **Web UI:** When launching a saved Job Selection, expand the launch modal's **Variable overrides** textarea and add one `name=value` line per variable you want to override for this run only (e.g. `run_date=2026-09-08`). Nothing here is saved — it applies to this launch only. Leave a variable out of the textarea to use the Config's value (or the global default if the Config doesn't override it).
- **CLI:** Pass a repeatable `--var name=value` flag to `atom run`, e.g. `atom run my-selection --source-env dev --var run_date=2026-09-08 --var batch_id=B17`.

**Resolution order**

For any given run, each variable's value is resolved once — global default → the launched Config's override (if any) → the launch-time override (if any) — and that same resolved value is used by every job in the run, even a multi-step sequence, so a `today`-style date can't drift mid-run. A launch- or Config-level override left blank falls through to the next value in that order rather than being treated as an empty string.

**Deleting or renaming a variable**

Clicking a variable's **Delete** button warns you if any saved job currently references `{{that_name}}` (a best-effort text scan across the job catalog), but does not block the deletion. There is no rename — to change a name, delete the old variable and create a new one; any Config override stored under the old name becomes inert (silently ignored) rather than being migrated.

### Launch

Use this tab to configure and start ETL test runs, manage the job catalog, and set up recurring schedules.

---

### Job Launcher — Step-By-Step

**1. Set environment labels**

Enter `Source Env` and `Target Env` text labels (e.g. `dev` and `prod`). These labels are stored with each run and appear in History and reports. They are arbitrary strings — they identify the pair, not live connection credentials.

**2. Select a saved config**

Choose a saved config from the dropdown. A config bundles all connection details (SQL Server host, SAP BO URL, Automic URL, and credentials). If no config is selected the run uses simulation data (safe for development). To use live connections, select a config **and** enable `Use Live Connections` in Run Settings.

If the selected config has [named connections](#named-connections-multiple-db-connections-per-environment), a **Source Connection** / **Target Connection** picker appears so you can target a specific named DB connection instead of the config's top-level defaults. Leaving both unset uses the top-level config values.

**3. Configure Run Settings**

Expand the **Run Settings** panel to tune execution behaviour before starting a run. See the [Run Settings Reference](#run-settings-reference) section for all options.

**4. Select jobs**

The **Job Catalog** card lists all saved jobs (or seed jobs if the database is empty). Check the box next to each job you want to include. You can also reorder jobs in the execution sequence by dragging rows or using up/down controls.

- Only `enabled` jobs appear in the catalog by default.
- Use the tag filter to narrow the list by tag (e.g. `daily`, `payments`).

**5. (Optional) Check a job's promotion gate**

Click the **Gate** button on any job row to call `POST /api/gates/{job}/evaluate` and see whether that job is currently safe to promote. A `PROMOTE`/`HOLD` badge appears next to the button (also shown as a toast). See [Write-Audit-Publish Gate](#write-audit-publish-gate) for what drives the verdict and how to call it from an orchestrator.

**6. Start the run**

Click **Run Tests**. The page switches to the **Monitor** tab automatically and streams live progress via Server-Sent Events. When complete, results appear in **History**.

**7. (Optional) Repeat the launch across incrementing business dates**

First save the selected jobs as a **Job Selection** (or use a saved **Execution Sequence** from the Sequences tab), then open its launch modal and check **Repeat execution** instead of clicking Run Tests directly. See [Repeat Execution (Business-Date Batches)](#repeat-execution-business-date-batches).

**Schedules sub-tab**

Create, edit, enable, disable, and manually trigger cron-scheduled runs without opening the Launch form each time. Each schedule stores the full run configuration (env labels, config, job list, run settings) and fires at the configured interval.

| Field | Description |
|---|---|
| Name | Human-readable label for the schedule |
| Cron expression | Standard 5-field cron (`min hour dom month dow`). Examples: `0 6 * * *` (6am daily), `0 6 * * 1-5` (weekdays at 06:00), `*/15 * * * *` (every 15 min). Times adhere to application timezone (**Config** tab). |
| Source / Target Env | Environment pair labels used for every triggered run |
| Config | Saved config to use |
| Job names | Comma-separated or JSON list of jobs |
| Run Settings | Full run settings block |
| Enabled | Toggle without deleting the schedule |
| Run Now | Trigger immediately outside the normal schedule |
| Repeat with date cursor | Checkbox that turns the schedule into a business-date batch: pick a date-type Custom Variable, a start date, step days, max firings, and a weekend policy. Each cron firing advances the variable by one step and injects it into that run; once `firings_completed` reaches the max, the schedule auto-disables itself. A `skip`-policy firing that lands on a weekend doesn't run and doesn't count toward the max. See [Repeat Execution (Business-Date Batches)](#repeat-execution-business-date-batches). |

---

### Creating And Managing Jobs

All job management is available from the **Job Catalog** card in the Launch tab or via the REST API.

#### Create a new job (UI)

1. Click **+ New Job** in the Job Catalog card.
2. Enter a **Name** (unique, required).
3. Enter an optional **Description** and comma-separated **Tags**.
4. Select a **Job Type** — see [Job Types Reference](#job-types-reference) for full details on each type and its required settings.
5. Fill in the type-specific fields that appear (SQL query or file paths, key columns, BO report IDs, etc.). Any of these text fields can contain a `{{name}}` placeholder referencing a [Custom Variable](#custom-variables-reference) instead of a literal value — e.g. `WHERE order_date = '{{run_date}}'` — resolved at run time.
6. Optionally set **Depends On** — enter one or more job names whose results must be available before this job can run. The run executor resolves the execution order with a topological sort; jobs with failed upstreams are skipped automatically.
7. Optionally add **DQ Rules** — click **+ Add Rule**, pick a rule type, and fill in the parameters. Multiple rules can be stacked on a single job.
8. Optionally set a **Pass Condition** — override whether the job is considered passed based on row counts, mismatch thresholds, or a custom SQL assertion (see `PassCondition` fields below).
9. For reconciliation jobs, click **Validate Query** to run a dry-run EXPLAIN against both the source and target databases before saving.
10. Click **Preview** to run the query for real against a selected config's database and see a live sample of rows (`POST /api/configs/{config_id}/preview-query`, capped at 200 rows). Pick which saved config to preview against from the dropdown next to the query field — this can be any saved config, not just the one the job will ultimately run under, so you can sanity-check a query against a different environment (e.g. a smaller dev DB) before wiring it into the job. Requires a valid API token; unlike Validate Query this executes the SQL, so avoid previewing destructive or expensive queries.
11. Click **Save**.

#### Edit or delete a job

Click the pencil icon on any catalog row to open the edit form. Click the trash icon to delete. Deletion is permanent; the job will not appear in future runs but historical run results are retained.

### Job Design, Scheduling, And Automation

Use the same saved job definition everywhere: the UI, REST API, schedules, external pytest suites, and CI/CD pipelines. This keeps the modeled test reviewed once and executed consistently from every entry point.

#### Lifecycle model

| Object | Purpose | Created from | Executed by |
|---|---|---|---|
| Job | Reusable test definition: job type, query or input source, keys, rules, dependencies, and pass condition | UI Job Catalog or `POST /api/jobs` | UI Launch, `POST /api/runs`, schedules, pytest, CI/CD |
| Run | One execution record with status, results, mismatches, reports, logs, and metrics | UI Run Tests, `POST /api/runs`, `POST /api/runs/test-suite`, schedule trigger | Monitor, History, reports, gates |
| Run Batch | N runs launched back-to-back, each with a date-type Custom Variable advanced by a step, stopping early on failure if configured | UI **Repeat execution** checkbox or `POST /api/selections/{id}/launch-batch` / `POST /api/sequences/{id}/launch-batch` | Sequential background loop; `GET /api/run-batches/{batch_id}` for progress, `POST .../cancel` to stop remaining iterations |
| Schedule | Recurring trigger that stores environment labels, config, job sequence, run settings, cron, and enabled state; optionally a business-date batch cursor (see Run Batch) | UI Schedules sub-tab or `POST /api/schedules` | APScheduler cron or `POST /api/schedules/{schedule_id}/run-now` |
| Gate | Machine-readable pass/fail decision for automation | Latest job result or run id | `POST /api/gates/{job}/evaluate` or `python -m etl_framework.runner.cli --gate-run <run_id>` |

#### UI workflow

1. Open **Launch -> Job Catalog -> + New Job**.
2. Pick the job type and model the required inputs:
   - `reconciliation`: query or file inputs plus `key_columns`.
   - `api_reconciliation`: saved REST endpoints plus `key_columns`.
   - `bo_report`: SAP BO document/report parameters.
   - `bo_job`: SAP BO object CUID to schedule and wait on (trigger-only, no comparison).
   - `ds_job`: SAP DS batch job name to trigger and wait on (trigger-only, no comparison).
   - `automic_job`: Automic job name or run id.
   - `dbt_artifact`, `freshness`, `profile`, `schema_snapshot`, or `cross_job_assertion`: fill the type-specific `params`.
3. Add optional DQ rules, dependencies, excluded columns, pass conditions, and tags.
4. Click **Save** so UI runs, API runs, schedules, pytest, and CI/CD all reuse the same definition.
5. Select the saved jobs, order them, tune **Run Settings**, and click **Run Tests**.
6. Watch **Monitor** for live progress, then review **History**, **Reports**, and **Logs**.
7. Open **Launch -> Schedules**, create a cron schedule, enable it, and click **Run Now** to execute the saved schedule immediately.

#### API workflow

Authenticate every `/api/*` request with a Bearer token created in **Config -> Security**.

```powershell
$base = "http://127.0.0.1:8000"
$h = @{ Authorization = "Bearer etl_<token>" }
```

Create or update a saved job:

```powershell
$job = @{
  name = "orders_recon"
  description = "Compare source and target orders"
  tags = @("daily", "orders")
  job_type = "reconciliation"
  query = "SELECT order_id, amount, status FROM orders"
  key_columns = @("order_id")
  exclude_columns = @("updated_at")
  rules = @(
    @{ type = "not_null"; column = "order_id"; severity = "error" },
    @{ type = "row_count_min"; min_value = 1; severity = "error" }
  )
  pass_condition = @{ require_status = @("PASSED"); max_value_mismatches = 0 }
  enabled = $true
} | ConvertTo-Json -Depth 8

Invoke-RestMethod -Method Post -Uri "$base/api/jobs" -Headers $h -ContentType "application/json" -Body $job
# For an existing job, use PUT /api/jobs/{name}:
# Invoke-RestMethod -Method Put -Uri "$base/api/jobs/orders_recon" -Headers $h -ContentType "application/json" -Body $job
```

Trigger a run and poll for completion:

```powershell
$runBody = @{
  source_env = "dev"
  target_env = "prod"
  job_sequence = @("orders_recon")
  run_settings = @{
    use_live_connections = $true
    execution_mode = "sequential"
    max_workers = 2
    metrics_enabled = $true
  }
} | ConvertTo-Json -Depth 8

$run = Invoke-RestMethod -Method Post -Uri "$base/api/runs" -Headers $h -ContentType "application/json" -Body $runBody
$runId = $run.run_id

do {
  Start-Sleep -Seconds 5
  $status = Invoke-RestMethod -Method Get -Uri "$base/api/runs/$runId/status" -Headers $h
  "$($status.run_id) $($status.status)"
} while ($status.status -in @("PENDING", "RUNNING"))

if ($status.status -ne "PASSED") { throw "ETL run $runId finished with $($status.status)" }
```

Create a reusable Job Selection with `POST /api/selections`, create a schedule from that selection with `POST /api/schedules`, then execute the schedule immediately:

```powershell
$selectionBody = @{
  name = "orders-recon-selection"
  description = "Reusable automation selection for orders reconciliation"
  tags = @("daily", "orders")
  job_sequence = @("orders_recon")
  run_settings = @{ use_live_connections = $true; execution_mode = "sequential" }
} | ConvertTo-Json -Depth 8

$selection = Invoke-RestMethod -Method Post -Uri "$base/api/selections" -Headers $h -ContentType "application/json" -Body $selectionBody

$scheduleBody = @{
  name = "weekday-orders-recon"
  cron_expr = "0 6 * * 1-5"
  selection_id = $selection.id
  selection_version = $selection.latest_version
  source_env = "dev"
  target_env = "prod"
  enabled = $true
} | ConvertTo-Json -Depth 8

$schedule = Invoke-RestMethod -Method Post -Uri "$base/api/schedules" -Headers $h -ContentType "application/json" -Body $scheduleBody
Invoke-RestMethod -Method Post -Uri "$base/api/schedules/$($schedule.id)/run-now" -Headers $h
```

#### Restarting A Failed Run

When a run stops partway through — some steps `FAILED`/`ERROR`, others never ran because they were `BLOCKED`/`CANCELLED` behind the failure — restart it instead of re-running the whole thing from scratch. Restart creates a **new run** that references the original: steps that already passed are carried forward as-is (their results copied into the new run, not re-executed); only the failed/never-run steps (and anything downstream of them) actually execute again. Works the same way whether the original run came from an ad-hoc job list, a Job Selection, or an Execution Sequence.

- **UI:** open the run in **History**, and if its status is `ERROR`/`BLOCKED` or any step is `FAILED`/`CANCELLED`, a **Restart from failure** button appears. Click it, and you're taken to the new run — carried-over steps show a "carried over" badge instead of a duration. The original run's detail view gains a "Restarted as `<new_run_id>`" link once a restart exists for it, and the new run shows "Restarted from `<original_run_id>`".
- **API:** `POST /api/runs/{run_id}/restart` → `202` with the new run's `run_id`; the run executes in the background exactly like a fresh launch. `GET /api/runs/{run_id}/restart` returns the restart that was created from that run, or `null` if it hasn't been restarted.

```powershell
# $runId is a run that finished ERROR or BLOCKED
$restart = Invoke-RestMethod -Method Post -Uri "$base/api/runs/$runId/restart" -Headers $h
$restart.run_id          # the new run
$restart.restarted_from_run_id   # == $runId
```

Restart does not re-check the original sequence's preconditions (time window / weekdays / require-run-success) — it's a manual recovery action, not a fresh scheduled launch. A run currently `PENDING`/`RUNNING`, or one where every step already passed, can't be restarted (`422`).

#### Repeat Execution (Business-Date Batches)

Run a Job Selection or Execution Sequence **N times back-to-back**, each iteration advancing a date-type [Custom Variable](#custom-variables-reference) (e.g. `business_date`, commonly wired to a SAP DS job's `$G_BUSINESS_DATE` via its [Job Params](#ds_job)) by a configurable step — a backfill/reprocessing tool for "run this pipeline once per business day for the last two weeks." Two ways to trigger it, sharing the same date-stepping logic:

| Weekend policy | What happens when the computed date lands on Sat/Sun |
|---|---|
| `skip` | That date isn't used at all; the walk moves on to the next date. N **iterations still means N actual runs** — weekend dates don't consume one. |
| `shift` | The date is moved forward to the following Monday before running. Always exactly N runs, one per iteration. |
| `ignore` | Every calendar day counts, weekends included — the variable just increments by `step_days` each time with no adjustment. |

**Ad-hoc batch (Launch tab / Sequences tab):** open the launch modal for a Job Selection or Execution Sequence, check **Repeat execution**, and fill in:

| Field | Description |
|---|---|
| Date variable | Which date-type Custom Variable to advance. Must already exist — see [Custom Variables Reference](#custom-variables-reference). |
| Start date | First iteration's date (defaults to today). |
| Iterations | How many times to run (1–200). |
| Step days | Days between iterations (default 1). |
| Weekend policy | `skip` / `shift` / `ignore`, per the table above. |
| Stop on first failed run | If checked, the batch stops launching further iterations the first time one comes back `FAILED`/`ERROR`/`BLOCKED`; otherwise every iteration runs regardless of earlier failures. |

A **Batch progress** panel appears after launch (`N / M complete`, current date, status) and polls until the batch reaches a terminal state; a **Cancel** button stops any remaining iterations (the current one finishes normally).

```powershell
$varBody = @{ name = "business_date"; var_type = "date"; default_value = "today"; description = "Business date fed to ds_job steps" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$base/api/variables" -Headers $h -ContentType "application/json" -Body $varBody

$batchBody = @{
  source_env = "dev"; target_env = "prod"
  batch = @{
    variable_name = "business_date"; start_value = "2026-09-01"
    iterations = 10; step_days = 1; weekend_policy = "skip"; stop_on_failure = $false
  }
} | ConvertTo-Json -Depth 8

$batch = Invoke-RestMethod -Method Post -Uri "$base/api/selections/$($selection.id)/launch-batch" -Headers $h -ContentType "application/json" -Body $batchBody
# Same shape works for a saved sequence:
# Invoke-RestMethod -Method Post -Uri "$base/api/sequences/{sequence_id}/launch-batch" ...

do {
  Start-Sleep -Seconds 5
  $status = Invoke-RestMethod -Method Get -Uri "$base/api/run-batches/$($batch.batch_id)" -Headers $h
  "$($status.completed) / $($status.iterations) — $($status.status)"
} while ($status.status -notin @("COMPLETED", "STOPPED", "FAILED"))
```

**On a Schedule:** check **Repeat with date cursor** in the schedule form (same `variable_name`/`start_value`/`step_days`/`weekend_policy` fields, plus **Max firings** instead of Iterations). Each cron firing advances the variable by one step; once `firings_completed` reaches `batch_max_firings` the schedule disables itself automatically. This is independent of the schedule's own `weekdays` precondition — that decides whether the cron fires *at all* on a given calendar day; the batch's weekend policy decides what happens to the *date value* it injects, regardless of what day it actually runs on.

```powershell
$scheduleBody = @{
  name = "nightly-orders-backfill"
  cron_expr = "0 6 * * *"
  selection_id = $selection.id
  selection_version = $selection.latest_version
  source_env = "dev"; target_env = "prod"; enabled = $true
  batch_variable_name = "business_date"
  batch_start_value = "2026-09-01"
  batch_step_days = 1
  batch_max_firings = 14
  batch_weekend_policy = "skip"
} | ConvertTo-Json -Depth 8

Invoke-RestMethod -Method Post -Uri "$base/api/schedules" -Headers $h -ContentType "application/json" -Body $scheduleBody
```

### Serial, parallel, and hybrid sequences

A saved sequence runs as serial, parallel, or a mix of stages. In the editor, choose **Serial**, **Parallel**, or **Custom stages**. **Advanced graph** edits the dependencies directly for any shape.

The API takes the same choices, and everything is stored as `depends_on`:

```json
{
  "name": "nightly",
  "stages": [
    {"mode": "serial",   "steps": [{"step_id": "extract", "job_name": "extract"}]},
    {"mode": "parallel", "steps": [{"step_id": "load_x", "job_name": "load_x"},
                                   {"step_id": "load_y", "job_name": "load_y"}]},
    {"mode": "serial",   "steps": [{"step_id": "publish", "job_name": "publish"}]}
  ],
  "defaults": {"run_settings": {"max_workers": 4}}
}
```

- For a flat list, send `steps` with `"flow_mode": "serial"` or `"parallel"`. Without `flow_mode`, `steps` keep their own `depends_on`.
- GET and validate responses return the derived `flow_mode` and `stages`. `stages` is `null` for a graph that does not fit stages.
- `POST /api/sequences/{id}/launch` accepts `max_workers` for one run. `1` runs one step at a time.
- A selection that references a sequence uses its own run settings, not the sequence's.

The next stage starts according to its first steps' `trigger_rule`, by default `all_success`:

| Previous stage | `all_success` | `all_done` | `any_success` |
|---|---|---|---|
| All `PASSED` | Runs | Runs | Runs |
| One `FAILED` or `ERROR` | Blocked | Runs | Runs if another `PASSED` |
| One `SLOW` or hold-skipped | Blocked | Runs | Runs if another `PASSED` |
| One never ran (blocked or cancelled) | Blocked | Blocked | Blocked |

**Restart from failure** skips steps that passed and runs the rest. A passed step that ran after a failed one, under `all_done` or `any_success`, stays carried over, so it does not see the new result. To run those again too, tick **Also re-run later steps**, or send `{"rerun_downstream": true}` to `POST /api/runs/{id}/restart`. This repeats their side effects, such as file transfers, so it is off by default.

A plain job list on the Launch tab always runs in order, one job at a time, and carries on after a failure. A serial sequence defaults to stopping at the first failure.

If a job lists another job in the sequence under `depends_on`, the step running it must come after a step running that job. This is checked when saving and at launch.

Evaluate a job gate after a run has completed:

```powershell
$gate = Invoke-RestMethod -Method Post -Uri "$base/api/gates/orders_recon/evaluate" -Headers $h
if ($gate.verdict -ne "PROMOTE") { throw "Gate held orders_recon: $($gate.reason)" }
```

#### External pytest integration

External pytest suites can treat the ETL service as a black-box quality gate. Keep the service URL and token in environment variables and trigger saved jobs from fixtures or tests.

```python
import os
import time

import requests

BASE_URL = os.environ.get("ETL_BASE_URL", "http://127.0.0.1:8000")
TOKEN = os.environ["ETL_API_TOKEN"]
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
TERMINAL = {"PASSED", "FAILED", "ERROR", "CANCELLED"}


def wait_for_run(run_id: str, timeout_seconds: int = 600) -> dict:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        response = requests.get(f"{BASE_URL}/api/runs/{run_id}/status", headers=HEADERS, timeout=10)
        response.raise_for_status()
        payload = response.json()
        if payload["status"] in TERMINAL:
            return payload
        time.sleep(5)
    raise AssertionError(f"run {run_id} did not finish within {timeout_seconds} seconds")


def test_orders_reconciliation_promotes():
    response = requests.post(
        f"{BASE_URL}/api/runs",
        headers=HEADERS,
        json={
            "source_env": "dev",
            "target_env": "prod",
            "job_sequence": ["orders_recon"],
            "run_settings": {"use_live_connections": True, "execution_mode": "sequential"},
        },
        timeout=10,
    )
    response.raise_for_status()
    status = wait_for_run(response.json()["run_id"])
    assert status["status"] == "PASSED"

    gate = requests.post(f"{BASE_URL}/api/gates/orders_recon/evaluate", headers=HEADERS, timeout=10)
    gate.raise_for_status()
    assert gate.json()["verdict"] == "PROMOTE"
```

To execute the repository's own pytest suite as a tracked framework run, call the suite-runner endpoint and poll the returned run id:

```python
def test_framework_pytest_suite_passes():
    response = requests.post(f"{BASE_URL}/api/runs/test-suite", headers=HEADERS, timeout=10)
    response.raise_for_status()
    status = wait_for_run(response.json()["run_id"], timeout_seconds=900)
    assert status["status"] == "PASSED"
```

#### CI/CD pipeline integration

**Simplest path — the `atom` CLI:** `pip install -e .` gives you the `atom` console
script, a thin HTTP client purpose-built for this (`atom run <selection-or-sequence>
--target-type selection|sequence --source-env ... --junit-out ...`, exit code gates the
pipeline). A CI job does not need this repository: `GET /api/ci/kit.tar.gz` serves the CLI
and `scripts/ci/` as a kit (`sh .atom-ci/install.sh` installs it). `run-atom-target.sh
<selection|sequence> <id> [environment] [target_env]` wraps the CLI further: JUnit for
GitLab's Tests tab and, with an `ATOM_GITLAB_TOKEN` project access token, a commit status,
a sticky merge-request comment and a per-target block in the README's `ATOM:JOB-STATUS`
markers. The Launch tab's and Sequences tab's **CI/CD** button generates a ready
`.gitlab-ci.yml` snippet for either target type. Full CLI reference: `docs/cli.md`.

The rest of this section documents the lower-level path — calling `/api/runs` directly
and gating on the legacy runner CLI — for CI systems that need to trigger jobs Job
Selections/Sequences don't cover, or that can't install the `atom` package.

Use secret variables for `ETL_BASE_URL` and `ETL_API_TOKEN`. A pipeline stage can trigger a run through the API, wait for completion, and then use the CLI gate exit code to fail or pass the pipeline when the CI runner can access the same application database/storage as the ETL service. If CI only has HTTP access to the service, fail the pipeline from the API status or gate response instead of the local CLI gate.

```yaml
etl_quality_gate:
  stage: test
  image: python:3.11
  script:
    - pip install -e ".[dev]"
    - |
      python - <<'PY'
      import os, time, requests
      base = os.environ["ETL_BASE_URL"].rstrip("/")
      headers = {"Authorization": f"Bearer {os.environ['ETL_API_TOKEN']}"}
      run = requests.post(
          f"{base}/api/runs",
          headers=headers,
          json={"source_env": "dev", "target_env": "prod", "job_sequence": ["orders_recon"]},
          timeout=10,
      )
      run.raise_for_status()
      run_id = run.json()["run_id"]
      print(f"RUN_ID={run_id}")
      with open("run_id.txt", "w", encoding="utf-8") as fh:
          fh.write(run_id)
      terminal = {"PASSED", "FAILED", "ERROR", "CANCELLED"}
      while True:
          response = requests.get(f"{base}/api/runs/{run_id}/status", headers=headers, timeout=10)
          response.raise_for_status()
          status = response.json()
          print(status["status"])
          if status["status"] in terminal:
              if status["status"] != "PASSED":
                  raise SystemExit(f"ETL run {run_id} finished with {status['status']}")
              break
          time.sleep(5)
      PY
    - python -m etl_framework.runner.cli --gate-run $(cat run_id.txt)
    - python -m etl_framework.runner.cli --scheduler-stats --fail-on-stopped --min-success-rate 95 --output json > scheduler-stats.json
  artifacts:
    when: always
    paths:
      - run_id.txt
      - scheduler-stats.json
```

For scheduled production checks, let APScheduler trigger the recurring job and have CI/CD enforce scheduler health across the last 30 days:

```powershell
python -m etl_framework.runner.cli --scheduler-stats --days 30 --fail-on-stopped --min-success-rate 95 --output text
```

Generate scheduler reports from telemetry without launching the web server:

```powershell
python -m etl_framework.runner.cli --scheduler-report --summary --days 30
python -m etl_framework.runner.cli --scheduler-report --status failed --exit-code 1 --format json --days 30
python -m etl_framework.runner.cli --scheduler-report --format csv --report-output scheduler-report.csv --days 30
```

Automation notes:

- Store tokens, DB passwords, SAP BO credentials, and Automic credentials in the app config or CI secret store, not in README snippets or committed pipeline files.
- Use saved jobs for automated runs so UI, pytest, and CI/CD share the same reviewed model.
- Make scheduled jobs safe to retry; avoid destructive SQL and non-idempotent external side effects.
- Publish run logs and scheduler stats artifacts such as `scheduler-stats.json`; when your pipeline can reach the app report API, also download `GET /api/runs/{run_id}/report` and publish it as a CI artifact.

#### Bulk import jobs (API)

POST a JSON array to `/api/jobs/import`. Existing jobs with the same name are updated (upsert).

```powershell
$h = @{ Authorization = "Bearer etl_<token>" }
$jobs = @(
  @{ name = "sales_recon"; job_type = "reconciliation"; query = "SELECT * FROM sales"; key_columns = @("id") }
  @{ name = "nightly_load"; job_type = "automic_job"; params = @{ job_name = "ETL_NIGHTLY_LOAD" } }
) | ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/jobs/import" -Body $jobs -ContentType "application/json" -Headers $h
```

#### Pass Condition fields

A `pass_condition` block lets you define custom pass/fail logic that runs after reconciliation. All fields are optional; only the ones you supply are checked.

| Field | Type | Description |
|---|---|---|
| `min_row_count` | int | Fail if source row count is below this threshold |
| `max_row_count` | int | Fail if source row count is above this threshold |
| `max_value_mismatches` | int | Fail if value mismatch count exceeds this |
| `max_missing_in_target` | int | Fail if missing-in-target count exceeds this |
| `max_missing_in_source` | int | Fail if missing-in-source count exceeds this |
| `require_status` | list[str] | Fail if the reconciliation status is not in this list (e.g. `["PASSED"]`) |
| `pass_sql` | str | Custom SQL query; evaluated after reconciliation |
| `pass_sql_mode` | str | `rows_mean_pass` (rows returned = pass) or `rows_mean_fail` (rows returned = fail) |

#### Sequence steps (advanced)

When triggering a run via the API you can specify `job_sequence` as a list of structured `SequenceStep` objects instead of plain job names. This enables step-level gating and controlled pauses.

| Field | Default | Description |
|---|---|---|
| `job_name` | required | Name of the job to run at this step |
| `hold_after` | `false` | Pause execution after this step until released manually via the Monitor tab |
| `condition` | `null` | Gate the **next** step on this step's result (see condition fields below) |
| `wait_seconds` | `0` | Sleep this many seconds before running this step |

**Condition fields** (`StepCondition`):

| Field | Description |
|---|---|
| `require_status` | Proceed only if the previous job had one of these statuses (default `["PASSED"]`) |
| `max_mismatch_count` | Cancel remaining steps if total mismatches exceed this |
| `min_row_count` | Cancel if source row count is below this |
| `max_row_count` | Cancel if source row count exceeds this |
| `max_value_mismatches` | Cancel if value-mismatch count exceeds this |
| `max_missing_in_target` | Cancel if missing-in-target count exceeds this |
| `max_missing_in_source` | Cancel if missing-in-source count exceeds this |

---

### Job Types Reference

The framework supports nine job types. Each type has its own required parameters and behaviour. Choose the job type that matches what you want to test or monitor.

#### `reconciliation` (default)

Compares two SQL queries (one per environment) or two tabular files row-by-row. This is the most common job type for ETL validation.

**Required fields:**

| Field | Description |
|---|---|
| `query` | SQL query executed against both source and target environments when `params.source_mode` is not `files` |
| `key_columns` | One or more columns that uniquely identify a row (used to join the two result sets) |

**Optional fields:**

| Field | Default | Description |
|---|---|---|
| `params.source_mode` | `sql` | Set to `files` to load source/target data from server-side files |
| `params.source_file_path` / `params.target_file_path` | — | CSV/XLSX/XLS/JSON/XML/TSV file paths scoped to `SERVER_FILE_ALLOWED_DIRS` or `UPLOAD_BASE_DIR` |
| `params.source_file_label` / `params.target_file_label` | source/target env | Display labels for file-backed runs |
| `exclude_columns` | `[]` | Columns to ignore during comparison (e.g. `last_updated`, audit timestamps) |
| `rules` | `[]` | DQ rules evaluated against the source result set |
| `depends_on` | `[]` | Job names that must complete (and pass) before this job runs |
| `pass_condition` | `null` | Custom threshold overrides for pass/fail logic |

**How it works:**

1. The query is run against the source and target databases, or file paths are read when `params.source_mode` is `files`.
2. Rows are matched on `key_columns`.
3. Value differences, rows missing from target, and rows missing from source are recorded as mismatch details.
4. DQ rules (if configured) are applied to the source result set and any violations are added as additional mismatches.
5. Status is `PASSED` if there are zero issues (or if `pass_condition` thresholds are all met), otherwise `FAILED`.

Use `Validate Query` in the editor to run a dry-run EXPLAIN before saving; this checks SQL syntax against both environments without fetching any data.

Example file-backed job:

```json
{
  "name": "orders_file_recon",
  "job_type": "reconciliation",
  "key_columns": ["order_id"],
  "params": {
    "source_mode": "files",
    "source_file_path": "C:\\temp\\orders_source.csv",
    "target_file_path": "C:\\temp\\orders_target.csv"
  }
}
```

Set `params.source_mode` to `multi_file` (with a `params.file_mapping` block) instead of `files` when the comparison needs to pair up *several* files per side — e.g. one file per region, or sharded exports that must be concatenated before comparison. See [Multi-File Reconciliation](#multi-file-reconciliation) for the full reference.

---

#### `bo_report`

Monitors a SAP BusinessObjects WebIntelligence report execution status. When `use_live_connections` is enabled, the executor authenticates to the BO REST API and checks the report/document state.

**Required params:**

| Param | Description |
|---|---|
| `report_id` | The BO report or page ID within the document |

**Optional params:**

| Param | Default | Description |
|---|---|---|
| `doc_id` | — | BO document (WebI) ID; overrides any document-level config |
| `format` | `xlsx` | Output format for download: `csv`, `xlsx`, or `xls` |
| `mode` | `api` | `api` = live BO REST call; any other value uses simulation |

**How it works (live mode):**

1. The executor authenticates with the BO RESTful Web Services API at the URL in the saved config (`bo_url`, `bo_user`, `bo_password`).
2. It fetches the report data for the given document and report ID.
3. The report data is converted to a DataFrame and compared against the target environment's equivalent report (or simulation data in offline mode).
4. Mismatches are recorded normally.

**Adding BO jobs from the Adapters tab:**

The **Adapters → SAP BO** section lets you browse documents, expand report tabs, and click **Add to Catalog** to create a `bo_report` job without manually entering IDs.

---

#### `bo_job`

Triggers a SAP BusinessObjects InfoStore object (WebI document, Crystal Report, or Publication) to run now, and waits for it to reach a terminal status. Unlike `bo_report` (which downloads and compares report data), `bo_job` is trigger-and-wait only — it does no data comparison. Chain a `bo_report` (or a `bo_live` reconciliation job) after it via `depends_on` to validate the refreshed data once the trigger completes.

**Required params:**

| Param | Description |
|---|---|
| `object_id` | The BOE InfoStore object CUID to schedule |

**Optional params:**

| Param | Default | Description |
|---|---|---|
| `schedule_params` | — | JSON object passed through as the schedule's run parameters (e.g. prompt values) |
| `poll_interval_s` | `5` | Seconds between status polls |
| `timeout_s` | `600` | Seconds to wait before giving up and marking the run `ERROR` |

**How it works (live mode):**

1. The executor authenticates to the BO REST API (`bo_url`, `bo_user`, `bo_password` from the saved config) and schedules the object to run.
2. It polls the schedule instance's status every `poll_interval_s` seconds.
3. `Success` maps to `PASSED`; `Failed` maps to `FAILED`; still running past `timeout_s` produces `ERROR` rather than a false pass/fail.
4. Requires **Use Live Connections** enabled — otherwise the job fails fast with a clear error instead of silently no-op'ing.

**Job editor fields:** BO Object ID (CUID), Schedule Params (JSON, optional), Poll Interval (seconds), Timeout (seconds).

---

#### `ds_job`

Triggers a SAP Data Services (BODS) batch job by name and waits for it to reach a terminal status, via the SAP DS Administrator/Management Console API. Same trigger-and-wait shape as `bo_job` — no data comparison; chain a validation job after it via `depends_on` if you need to check the loaded data.

**Required params:**

| Param | Description |
|---|---|
| `job_name` | The SAP DS batch job name to trigger |

**Optional params:**

| Param | Default | Description |
|---|---|---|
| `repository` | saved config's `ds_repository` | Overrides which SAP DS repository the job lives in |
| `job_params` | — | JSON object passed through as job substitution/global variables |
| `poll_interval_s` | `5` | Seconds between status polls |
| `timeout_s` | `600` | Seconds to wait before giving up and marking the run `ERROR` |

**How it works (live mode):**

1. The executor logs into SAP Data Services' SOAP web service (`ds_url`, `ds_user`, `ds_password`, `ds_cms_system` from the saved config) and triggers the named batch job in the resolved repository (the job's own `repository` param, falling back to the config's `ds_repository`).
2. It polls the run's status every `poll_interval_s` seconds.
3. `Completed`/`Success`/`Succeeded`/`Warning` maps to `PASSED`; `Error`/`Failed`/`Cancelled`/`Stopped` maps to `FAILED`; still running past `timeout_s` produces `ERROR`.
4. Requires **Use Live Connections** enabled — otherwise the job fails fast rather than silently no-op'ing.

**Job editor fields:** DS Job Name, Repository (optional, falls back to config), Job Params (JSON, optional), Poll Interval (seconds), Timeout (seconds).

> This integration speaks SAP Data Services' native SOAP web service (Logon/Run_Batch_Job/Get_BatchJob_Status), verified against a live on-premises instance. The status lookup is keyed by run id only — there is no job-name-keyed status endpoint in this protocol.

**SAP DS connection setup:** add `ds_url`, `ds_user`, `ds_password`, `ds_repository`, `ds_cms_system` (a reachable CMS host, e.g. the CMS's own hostname — Logon fails without it), and optionally `ds_timeout` / `ds_proxy_url` / `ds_verify_ssl` to a saved config under **Config → SAP DS** — the same section pattern as the existing SAP BO fields.

---

#### `automic_job`

Checks the execution status of an Automic (UC4) job or workflow run. Used to verify that upstream ETL processes completed successfully before running reconciliation.

**Required params (one of):**

| Param | Description |
|---|---|
| `job_name` | Automic job name (e.g. `ETL_NIGHTLY_LOAD`); the executor looks up the most recent run |
| `run_id` | Specific Automic run ID; used when you want to pin the check to a particular execution |

**Optional params:**

| Param | Default | Description |
|---|---|---|
| `run_id` | — | Use alongside `job_name` to check a specific run rather than the latest |

**How it works:**

1. The executor queries the Automic REST API (configured via `automic_url`, `automic_user`, `automic_password` in the saved config).
2. If `job_name` is provided, it fetches the most recent run for that job name.
3. If `run_id` is provided, it fetches that specific run.
4. The job status (`ENDED_OK`, `ENDED_NOT_OK`, `RUNNING`, etc.) is mapped to `PASSED`/`FAILED`.
5. In simulation mode (no live connection), the job returns a simulated PASSED result.

**Bulk import from the Adapters tab:**

- **Import from File** — upload a `.json` array or `.csv` with columns `name, job_type, job_name, run_id, tags, description`.
- **Browse & Import from Automic** — enter a filter pattern (e.g. `ETL_*`) to search for matching jobs and import them in bulk.

---

#### `dbt_artifact`

Parses dbt's `run_results.json` (and optionally `manifest.json`) and maps dbt test outcomes to standard run results. Use this to bring dbt test failures into the same history and mismatch tracking workflow as your other ETL jobs.

**Required params:**

| Param | Description |
|---|---|
| `run_results_path` | Absolute or relative path to dbt's `target/run_results.json` |

**Optional params:**

| Param | Description |
|---|---|
| `manifest_json_path` | Path to `target/manifest.json`; when provided, node names are resolved to friendly model names |

**How it works:**

1. The executor reads `run_results.json` and maps each node's status (`pass`, `fail`, `error`, `skip`) to the framework's status values.
2. Failing or erroring nodes are recorded as mismatch details with the node name and error message.
3. If `manifest.json` is also provided, the unique node ID is resolved to the human-readable model name.
4. The overall job status is `PASSED` only if all nodes passed or were skipped.

---

#### `freshness`

Checks that the most recent timestamp in a table column is within an acceptable age. Use this to verify that source data is being loaded on schedule.

**Required params:**

| Param | Description |
|---|---|
| `timestamp_column` | Name of the column containing the most recent load timestamp |

**Optional params:**

| Param | Default | Description |
|---|---|---|
| `max_age_hours` | `24` | Maximum acceptable age of the most recent record in hours |

**Required fields:**

| Field | Description |
|---|---|
| `query` | SQL query that returns the table to check (the executor finds the MAX of `timestamp_column`) |

**How it works:**

1. The query is run against the source environment.
2. The MAX value of `timestamp_column` is extracted.
3. If the most recent record is older than `max_age_hours` from the run time, the job fails.
4. The result is stored as a standard test result; no row-level mismatches are produced.

---

#### `profile`

Computes per-column statistics (null rate, distinct count, min, max, mean, std dev, p25/p50/p75/p95) for a query result and optionally detects drift against the previous profile run.

**Required fields:**

| Field | Description |
|---|---|
| `query` | SQL query whose result set is profiled |

**Optional params:**

| Param | Default | Description |
|---|---|---|
| `columns` | all | List of column names to profile; leave empty to profile all columns |
| `drift_threshold_pct` | none | If set, drift is flagged when a numeric metric changes by more than this percentage vs the previous run |

**How it works:**

1. The query is run against the source environment.
2. Per-column statistics are computed and stored in `column_profiles`.
3. If a previous profile exists for this job, drift is detected column-by-column.
4. Drift violations are recorded as mismatch details; overall status is `FAILED` if any metric drifts beyond the threshold.

**Profile API:**

```powershell
# Latest profile statistics
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/jobs/my_profile_job/profile"

# History for a specific column
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/jobs/my_profile_job/profile/history?column=amount"

# Auto-suggest DQ rules based on observed distribution
Invoke-RestMethod -Method Post -Headers $h "http://127.0.0.1:8000/api/jobs/my_profile_job/suggest-rules"
```

Profile results are browsable in the **History → Profile** sub-tab.

---

#### `schema_snapshot`

Captures the column names and data types for a query result and diffs them against the previous snapshot. Use this to detect schema drift (added, removed, or type-changed columns) between releases.

**Required fields:**

| Field | Description |
|---|---|
| `query` | SQL query whose schema is captured |

**Required params:**

| Param | Description |
|---|---|
| `environment` | Which side to snapshot: `source`, `target`, or `both` |

**How it works:**

1. The query is executed (or EXPLAINed) against the specified environment(s).
2. Column names and inferred types are stored in `schema_snapshots`.
3. The diff against the previous snapshot is computed: `added`, `removed`, and `changed` (type mismatch) columns.
4. Any schema change causes the job to fail; a clean run (no diff) passes.

**Schema history API:**

```powershell
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/jobs/my_schema_job/schema-history?environment=source"
```

Schema snapshots are browsable in the **History → Schema** sub-tab.

---

#### `cross_job_assertion`

Asserts that a numeric metric from one job's latest result matches another job's metric within a configurable tolerance. Use this to enforce cross-table consistency (e.g. orders count should match payments count within 5%).

**Required params:**

| Param | Description |
|---|---|
| `source_job` | Name of the job whose metric is the left-hand side |
| `source_metric` | Metric to read from the source job: `count`, `mismatch_count`, `missing_in_target`, `missing_in_source` |
| `target_job` | Name of the job whose metric is the right-hand side |
| `target_metric` | Same options as `source_metric` |
| `tolerance` | Numeric tolerance value |
| `tolerance_type` | `absolute` (raw difference) or `pct` (percentage difference) |

**How it works:**

1. The executor reads the latest stored result for `source_job` and `target_job`.
2. The specified metrics are extracted.
3. The absolute or percentage difference is computed.
4. If the difference exceeds `tolerance`, the job fails.
5. No SQL query is needed — the assertion runs purely against stored results.

---

#### `api_reconciliation`

Reconciles two REST API endpoints against each other, row-by-row, the same way `reconciliation` reconciles two SQL queries. Use this to validate a microservice or partner API against another API, or (via the Compare tab instead) against a database table.

**Required fields:**

| Field | Description |
|---|---|
| `key_columns` | One or more columns that uniquely identify a row (used to join the two API responses) |

**Required params:**

| Param | Description |
|---|---|
| `source_api_endpoint` | Name of an endpoint defined in the config's `api_endpoints` map (source side) |

**Optional params:**

| Param | Description |
|---|---|
| `target_api_endpoint` | Name of an endpoint defined in the config's `api_endpoints` map (target side). Leave unset to save the job as a draft — see below |

**Optional fields:**

| Field | Default | Description |
|---|---|---|
| `exclude_columns` | `[]` | Columns to ignore during comparison |
| `rules` | `[]` | DQ rules evaluated against the source result set |
| `depends_on` | `[]` | Job names that must complete (and pass) before this job runs |
| `pass_condition` | `null` | Custom threshold overrides for pass/fail logic |

**How it works (live mode):**

1. When `use_live_connections` is enabled, the executor resolves `source_api_endpoint`/`target_api_endpoint` from the `api_endpoints` map on the config used for the run, fetches both (following any configured pagination), and reconciles the resulting datasets on `key_columns`.
2. Value differences, rows missing from target, and rows missing from source are recorded as mismatch details, exactly like `reconciliation`.
3. Without `use_live_connections`, the job falls back to simulation data like other job types.
4. **`target_api_endpoint` is optional.** A job with only `source_api_endpoint` set saves fine and runs with status `SKIPPED` (no comparison performed) — useful for wiring up the source side first and adding the target once it's ready. Set `target_api_endpoint` later (edit the job) to turn on real reconciliation on the next run.

See [API Endpoints (REST API Data Sources)](#api-endpoints-rest-api-data-sources) for how to define the endpoints an `api_reconciliation` job references.

---

### Multi-File Reconciliation

A `reconciliation` job normally compares one query or one file per side. Set `params.source_mode` to `"multi_file"` and add a `params.file_mapping` block to compare **many** files per side instead — e.g. one export file per region/date, or several sharded files that should be concatenated before comparison. The full quick reference lives in [docs/multi_file_reconciliation.md](docs/multi_file_reconciliation.md); this section covers the same ground.

**Minimal example (explicit token matching):**

```json
{
  "name": "regional_sales_recon",
  "job_type": "reconciliation",
  "key_columns": ["id"],
  "params": {
    "source_mode": "multi_file",
    "file_mapping": {
      "match_on": ["region", "date"],
      "source": {
        "kind": "local",
        "root": "/spool/bo_exports",
        "pattern": "sales_data_{region}_{date:%Y%m%d}.csv"
      },
      "target": {
        "kind": "local",
        "root": "/exports/finance/sales",
        "pattern": "financials_{region}_{date:%Y%m%d}.dat"
      },
      "unmatched_policy": "fail"
    }
  }
}
```

**How pairing works:**

- Every `{token}` in a `pattern` becomes a named capture group; `{date:%Y%m%d}` additionally constrains it to 8 digits. A no-spec token (`{region}`) captures any run of characters up to the next `_`, `.`, `/`, or `\` — give a token an explicit spec if its value can itself contain `_` or `.` (e.g. `north_america`).
- Files are grouped per side by the tuple of `match_on` token values. A key present on both sides becomes one comparison pair; several files sharing a key on one side (e.g. sharded exports) are concatenated into a single dataset for that side. Multiple files on *both* sides sharing a key (many-to-many) works the same way.
- `match_on` can be omitted for jobs that only need dynamic file discovery, not pairing — every matched file on a side collapses into one group.
- `unmatched_policy` controls what happens when a key exists on only one side: `fail` (default) aborts the job, `warn` proceeds and logs it, `ignore` proceeds silently. Unmatched groups are always recorded in `mismatch_summary` regardless of policy.

**Automated mapping (no `match_on` needed):**

Set `"strategy": "automated"` to have the framework guess pairs by structural similarity instead of matching on filename tokens:

```json
{
  "file_mapping": {
    "strategy": "automated",
    "source": { "kind": "local", "root": "/spool/exports", "pattern": "*.csv" },
    "target": { "kind": "local", "root": "/baseline", "pattern": "*.dat" },
    "automated_mapping": {
      "similarity_threshold": 0.7,
      "signals": ["filename_tokens", "column_signature", "row_count_ratio"]
    }
  }
}
```

Every source file is scored against every target file using the selected signals (filename similarity, column-name overlap, row-count ratio) averaged into one score per candidate pair. Pairs are assigned greedily from the highest-scoring candidate down, each file used at most once; anything left over when no remaining candidate clears `similarity_threshold` is reported as unmatched. Automated matching always pairs single files — it does not guess which shards belong together across several files sharing a key on one side (use `strategy: "explicit"` with `match_on` for that).

**Remote sources (S3 and SFTP):** `kind: "s3"` and `kind: "sftp"` are supported alongside `"local"` for `source` and `target`. Add `credentials_ref` to look up credentials from `config_snapshot["file_source_credentials"][credentials_ref]` at run time (an admin-configured mapping, not stored in the job itself):

```json
{ "source": { "kind": "s3", "root": "s3://finance-spool/daily", "pattern": "sales_{region}_{date:%Y%m%d}.csv", "credentials_ref": "aws_finance" } }
```

One client per `(kind, credentials_ref)` is reused for the whole job (discovery and every file read), not reopened per file.

**CrushFTP (on-premises or cloud):** `kind: "crushftp"` works for `file_transfer`, `file_watcher`, and multi-file sources and targets. `credentials_ref` names a **CrushFTP** profile created in the **File Servers** tab, and that profile — not the job — decides how the server is reached, so moving a job between an on-premises and a cloud instance means pointing it at a different profile:

| Profile protocol | Authentication | Notes |
|---|---|---|
| `https` (CrushFTP's web API) | Username and password | Base URL such as `https://files.example.com`. Paste a PEM **CA certificate** for a server signed by a private CA; certificate verification cannot be turned off. |
| `https` | API key in a header you name (for example `X-Api-Key`), optionally with a username and password as well | The header is sent on every request. A login is made only when a username is set. |
| `sftp` | Password or SSH private key | Same host-key review-and-pin step as an SFTP profile (**Test Connection**, then **Accept & Pin**). |

```json
{ "source": { "kind": "crushftp", "root": "/inbound/daily", "pattern": "sales_{region}.csv", "credentials_ref": "crush_cloud" } }
```

`root` is a path on the server for either protocol. Limits and behaviour worth knowing:

- Verified against CrushFTP 11.5.5. The API-key mode depends on how the gateway in front of a cloud instance handles the header and has not been exercised against a real cloud instance — run **Test Connection** and one small transfer before relying on it.
- Destination paths containing `%` are rejected; the server handles that character inconsistently between upload, listing, and rename. Existing files with `%` in the name can still be discovered and read.
- Redirects are never followed. A redirect from the server (it answers an expired or rejected session that way) fails the run with a connection error instead of sending credentials to another address.
- An HTTPS profile and an SFTP profile for the same server are not recognised as the same place, so the same-file guard in `file_transfer` does not apply between them.
- `http://` base URLs are refused unless the server process has `CRUSHFTP_ALLOW_INSECURE_HTTP=1`, which exists for a local test container only.

A live test against the official container: `docker compose -f docker-compose.integration.yml up -d crushftp`, then run `tests/integration/test_crushftp_live.py` with the variables listed at the top of that file.

**Readiness (waiting for a live spool to finish writing):** for a local root a live process is still writing into, add a `readiness` block to either side's source spec:

```json
{
  "source": {
    "kind": "local",
    "root": "/spool/live_exports",
    "pattern": "sales_data_{region}_{date:%Y%m%d}.csv",
    "readiness": { "expected_count": 6, "poll_interval_seconds": 5, "timeout_seconds": 300 }
  }
}
```

Discovery polls that side every `poll_interval_seconds` until at least `expected_count` files match the pattern, or fails the whole job with a clear error once `timeout_seconds` elapses (defaults: 5s / 300s) — so the job doesn't race a partial spool. Readiness only applies to `kind: "local"` sources.

**Parallel execution and failure isolation:** pairs within one job run concurrently, using the run's `max_workers` setting (same setting used elsewhere for job-level parallelism, default 4). If one pair's files can't be read or compared, that pair becomes an `ERROR`-status entry in `mismatch_summary["file_pairs"]` (with the failure under `"error"`) instead of crashing the whole job — every other pair is still computed and reported. The aggregate job status becomes `ERROR` whenever at least one pair errored.

**Lineage manifest:** every multi_file job execution (explicit or automated) writes `logs/file_mapping_manifest_{run_id}_{job_name}.json`, recording each pair's mapping method and (for automated pairs) its similarity score breakdown, plus every unmatched group — an audit trail for why files were or weren't paired.

**Supported file formats:** both sides are read through the framework's tabular reader: `.csv`, `.tsv`, `.txt`, `.xlsx`, `.xls`, `.json`, `.xml`, and `.dat` (parsed as delimited text, sniffing comma/tab/semicolon/pipe).

**Result shape:** the job produces one aggregate `TestResult`, same as any other reconciliation job — no schema change. Top-level counts are sums across all pairs, status is `PASSED` only if every pair passed, and each mismatch row is tagged with its originating pair under a reserved `__pair__` key. `mismatch_summary` carries the per-pair breakdown:

```json
{
  "pairs_total": 2,
  "pairs_passed": 1,
  "pairs_failed": 1,
  "file_pairs": [
    {"key": {"region": "east", "date": "20260101"}, "status": "PASSED", "source_files": ["..."], "target_files": ["..."], "value_mismatch_count": 0},
    {"key": {"region": "west", "date": "20260101"}, "status": "FAILED", "source_files": ["..."], "target_files": ["..."], "value_mismatch_count": 1}
  ],
  "unmatched_sources": [],
  "unmatched_targets": []
}
```

A job can add a comparison profile, recursive discovery and token filters; see [docs/comparison-profiles.md](docs/comparison-profiles.md).

**Job editor UI:** Launch tab → New/Edit Job → Input Source → **Multiple Files** supports creating and editing `multi_file` jobs directly — strategy, `match_on`, automated-mapping threshold/signals, unmatched policy, and source/target kind + root + pattern + `credentials_ref`.

Step by step:

1. Set **Input Source** to **Multiple Files**.
2. Pick a **Strategy**: `explicit` (match on filename tokens) or `automated` (guess by structural similarity).
3. For `explicit`, fill in **Match On** tokens (e.g. `region, date`). For `automated`, set the **Similarity Threshold** and toggle which signals to score (`filename`, `columns`, `row count`).
4. Set **Unmatched Policy** (`fail` / `warn` / `ignore`).
5. For **Source** and **Target**, pick a **Kind** (`local`, `s3`, or `sftp`), then fill in **Root** and **Pattern**. For `s3`/`sftp`, also set **`credentials_ref`** — the name the *saved job* will look up at real run time in `config_snapshot["file_source_credentials"][credentials_ref]` (see [Remote sources](#multi-file-reconciliation) above; this is admin-configured separately, not entered here).
6. Click **Preview Mapping** to run real discovery + pairing and see the resulting pairs and unmatched groups before saving — this works for `local`, `s3`, and `sftp` sources. For `s3`/`sftp`, extra **preview-only credential fields** appear (AWS access key/secret/region/endpoint for s3; host/port/username/password for sftp) — fill those in to let the preview call actually connect. These preview credentials are sent inline for that one call only and are **never saved** with the job; they are separate from the `credentials_ref` typed in step 5, which is what the saved job uses for its own real execution later.
7. Save the job once the preview looks right (or skip preview and save directly if you already trust the mapping).

For running a one-off multi-file comparison without saving a job first, see [Multi-File](#multi-file) in the Compare tab.

**Current limitations:**

- The Compare tab's Multi-File sub-tab (ad-hoc, no saved job) is still `kind: "local"`-only for both preview and running — the job editor's Preview Mapping supports `s3`/`sftp` (via inline, non-persisted credentials, see step 6 above), but ad-hoc *running* a comparison against remote sources remains unsupported, and the Compare tab's form has no kind selector at all.
- There's no admin UI yet for populating a saved job's real `config_snapshot["file_source_credentials"]` — attach it to a Saved Config's JSON directly via `/api/configs`.
- No SSH-key auth for SFTP (preview or real execution) — username/password only.
- Readiness polling only applies to `kind: "local"` sources; `bo_live` isn't a supported multi_file source kind yet.
- Automated matching pairs single files only; shard-collapsing (many files on one side sharing a key) is `strategy: "explicit"` only.

---

### Run Settings Reference

Run settings are configured in the **Run Settings** panel in the Launch tab or passed as `run_settings` in the API payload. All fields are optional; defaults are shown.

| Setting | Default | Description |
|---|---:|---|
| `use_live_connections` | `false` | When `true`, the run connects to the actual SQL Server, SAP BO, and Automic systems using the selected config. When `false`, the run uses built-in simulation data (safe for development and testing). |
| `execution_mode` | `parallel` | `parallel` runs all jobs concurrently up to `max_workers`; `sequential` runs jobs one at a time in the listed order. |
| `max_workers` | `4` | Number of parallel threads when `execution_mode` is `parallel`. Increase for large job sets; reduce if database connections are limited. |
| `max_duration_seconds` | `0` | SLO threshold in seconds per job. A job that passes but takes longer than this is marked `SLOW`, which still counts as a pass for gates. A job with differences stays `FAILED` however long it takes. `0` disables the threshold. |
| `float_tolerance` | `1e-9` | Floating-point comparison tolerance. Two numeric values are considered equal if their absolute difference is less than this. Increase for currency columns with rounding differences. |
| `schema_mismatch_policy` | `warn` | `warn` records column count or name differences as a warning and compares only common columns. `error` immediately fails the job when schemas differ. |
| `null_equals_null` | `true` | When `true`, a null in source and a null in target are treated as equal. Set to `false` to flag null-to-null pairs as mismatches. |
| `chunk_size` | `0` | Chunk large tables by fetching `chunk_size` rows at a time. `0` fetches the entire result set in one query. Useful for very large tables to reduce peak memory. |
| `use_hash_precheck` | `true` | Before comparing values column-by-column, hash the entire source and target rows. If the hashes match, the row is immediately marked clean. Speeds up runs with many passing rows. |
| `comparison_backend` | `pandas` | Data comparison engine: `pandas` (default, broad compatibility) or `polars` (compares about 2-4 times faster, usually with more memory; reading the data takes as long). Both are included in the base install. |
| `run_profile` | `full` | `full` compares every row. `shadow` wraps the backend in `SamplingBackend`, comparing only a `shadow_sample_frac` sample — rows missing on either side are always kept regardless of sampling. Set in the Launch tab's **Run Profile** dropdown or via the API; use `shadow` for cheap, fast per-PR checks and `full` for the nightly/authoritative run. |
| `shadow_sample_frac` | `0.02` | Fraction of rows (0-1) sampled per key when `run_profile` is `shadow`. Ignored when `run_profile` is `full`. |
| `mismatch_row_limit` | `1000` | Maximum number of mismatch rows stored per job result. Rows beyond this limit are still counted but not stored in detail. |
| `exclude_columns` | `[]` | Global list of column names to skip during comparison. Applies to all jobs in the run. Job-level `exclude_columns` are merged with this list. |
| `key_columns` | `[]` | Global key columns used as a fallback when a job does not specify its own `key_columns`. Job-level `key_columns` take precedence. |
| `health_check` | `false` | When `true`, the source and target databases are opened before any job runs, and the run ends with `ERROR` if either cannot be reached. Applies when `use_live_connections` is on and at least one job queries the run's databases; files, APIs, SAP, Automic, AWS and saved SQL comparisons are not checked. |
| `metrics_enabled` | `true` | Write a per-run metrics JSON sidecar to `logs/metrics_<run_id>.json`. |
| `notes` | `""` | Free-form text attached to the run record; visible in History. |
| `max_retries` | `0` | Retry a failed job up to this many times using exponential backoff. Maximum is `10`. |
| `retry_delay_seconds` | `30` | Initial delay before the first retry. Doubles on each subsequent attempt (30s, 60s, 120s, …). |
| `retry_on` | `["error"]` | Which failure conditions trigger a retry. Options: `"error"` (exception during execution) and/or `"timeout"` (job exceeded `max_duration_seconds`). |

Default seed jobs are returned if the database has no saved jobs.

### Monitor

Use this tab to:

- Watch active runs, including pytest test suite runs (`run_type=test_suite`).
- View run progress: each job has a progress bar, estimated from that job's recent results, and **Timeline** shows the jobs as a Gantt chart.
- See passed, failed, slow, and error counters.
- Track the current job where progress data is available.
- Receive live updates through `GET /api/runs/{run_id}/stream`; the browser falls back to 5-second polling if SSE is unavailable.
- **Cancel** an active ETL run or pytest suite run, with a confirmation dialog to prevent accidental clicks.

### History

Use this tab to:

- **Runs sub-tab** — browse previous runs with status and run-type filters (includes `test_suite` runs from the pytest runner).
  - Open run details with per-test results.
  - Expand mismatch rows with Load More paging.
  - Accept mismatches with a note.
  - Compare two runs.
  - **Pin as Baseline ★** — mark a run as the baseline for its environment pair.
  - **Badge URL** — copy the SVG badge URL for use in CI/CD pipelines or dashboards.
  - **Value Distribution** — click "Load Value Distribution" inside an expanded mismatch panel to see the top-N column/value patterns.
  - Export run results as CSV.
  - Delete a run.
  - **Restart from failure** — when a run is `ERROR`/`BLOCKED` or has a `FAILED`/`CANCELLED` step, a **Restart from failure** button creates a new run: already-passed steps are carried over (their results copied, not re-executed) and only the failed/never-run steps re-run. See [Restarting A Failed Run](#restarting-a-failed-run).
- **Trends sub-tab** — select a job and metric (`mismatch_rate`, `row_count_delta`, `duration_seconds`, `total_issues`), choose a rolling window, and view a line chart. Drift is flagged in red when the latest point is more than 2σ above the mean.
- **Lineage sub-tab** — view the job dependency DAG as an SVG diagram. Nodes are job boxes; arrows show `depends_on` relationships.
- **Audit sub-tab** — filter audit events by resource type and resource ID.
- **Profile sub-tab** — select a job that has run a `profile` job type to view the latest column statistics table (null rate, distinct count, min/max, mean, std dev, p25–p95). Click **Suggest DQ Rules** to auto-generate rule JSON from the observed distribution.
- **Schema sub-tab** — select a job and environment to browse all schema snapshots with per-snapshot diffs showing added, removed, and type-changed columns.

### Adapters

Use this tab for external systems.

SAP BO:

- Test a BO config.
- List documents.
- Expand document report tabs.
- Download report content as PDF, XLSX, or CSV.
- Add BO reports to the job catalog.

Automic:

- Look up a job by job name or run ID.
- Review recent lookups in browser session storage.
- Add an Automic job to the job catalog with either job-name or run-ID lookup semantics.
- **Import from File** — upload a `.json` array or `.csv` file of Automic job definitions to bulk-import them into the job catalog. CSV columns: `name, job_type, job_name, run_id, tags, description` (`job_type` defaults to `automic_job`).
- **Browse & Import from Automic** — enter a filter pattern (e.g. `ETL_*`) to search the Automic API for matching jobs, select multiple results, and import them to the catalog in one step. Uses `GET /api/adapters/automic/search` backed by `AutomicClient.search_jobs()`.

dbt artifacts:

- Create `dbt_artifact` jobs in the Launch job editor.
- Point the job at `target/run_results.json`; optionally include `target/manifest.json`.
- Execution converts dbt result statuses into normal run results and records failing/error nodes as mismatch details.

REST API endpoints:

- Defined per saved config in the Config modal's **API Endpoints** section — see [API Endpoints (REST API Data Sources)](#api-endpoints-rest-api-data-sources).
- **Test** — `POST /api/adapters/rest-api/test` fetches a single page and reports latency, without pulling the full (possibly paginated) dataset.
- **Preview** — `POST /api/adapters/rest-api/preview` fetches a sample of rows so you can confirm auth, `json_root_path`, and response parsing are correct before wiring the endpoint into a job or comparison.

### Reports

Use this tab to:

- Select a run.
- View the themed HTML report.
- View an improved metrics dashboard.
- Search logs by text, level, and result limit.

### Compare

Use this tab for first-class comparison workflows.

BO Report, Reconciliation, SQL, Column Stats, Mismatch Diff, and Multi-File workflows — see the [Compare Tab](#compare-tab) section.

### Contracts

Use this tab to manage data contracts.

- **Contract list** on the left shows all active contracts with a live status badge: **OK**, **BREACHED**, or **OVERDUE**.
- Click a contract to open its detail panel:
  - **Header** — name, source job, owner, SLA hours, version, and consumers.
  - **Breach History** — full breach log with type, opened timestamp, resolved timestamp, duration, and escalation flag.
  - **Version Bump** — choose minor or major, add an optional note, and click Bump to increment the semantic version and record the history.
- **+ New Contract** button opens a modal to create a contract; select source job, set owner, SLA hours, and consumers.
- Editing a contract updates owner, SLA hours, consumers, and breach severity.
- Deleting soft-deletes the contract (sets `active = false`); breach history is retained.

## Reports, Metrics, And Logs

### Report

```text
GET /api/runs/{run_id}/report
```

### Metrics

```text
GET /api/runs/{run_id}/metrics
GET /api/runs/{run_id}/metrics?format=json
```

### Logs

```text
GET /api/runs/{run_id}/logs
GET /api/runs/{run_id}/logs?format=json&q=schema_check&level=ERROR&limit=500
```

### Global Logs Tab

The **Logs** tab in the UI shows the server-wide application log — not scoped to any single run — and auto-refreshes every 5 seconds. Use it for troubleshooting things that aren't tied to a specific run: startup errors, scheduler activity, auth failures, unhandled exceptions, and uvicorn request errors (uvicorn's own logger is routed into the same log file, so tracebacks that used to only appear on the console now show up here too).

It supports the same search box, level chips (ALL/ERROR/WARN/INFO/DEBUG), and an optional "Filter to a run ID" field to narrow down to one run without leaving the tab.

Backing endpoint:

```text
GET /api/logs
GET /api/logs?run_id=<run_id>&q=schema_check&level=ERROR&limit=500
```

`run_id` is optional — omit it to see everything.

## Compare Tab

The **Compare** tab provides ad-hoc comparison workflows that do not need to start from the standard job-driven Launch flow. Most compare modes create a durable `TestRun` record visible in History with mismatch details, exports, and baseline support; lighter analysis modes return focused diff views directly in the Compare tab.

| Subtab | Use when | Primary output |
|---|---|---|
| **BO Report** | You need to compare SAP BusinessObjects exports, uploaded report files, server-side report files, API rows, or a previously stored run side-by-side. | Row-level compare run with mismatch details. |
| **Reconciliation** | You need to launch the same saved jobs against two environment/config pairs and compare run outcomes. | Paired runs linked by `pair_id`. |
| **SQL** | You need an ad-hoc row diff between two SQL queries without saving a reconciliation job. | Row-level compare run with mismatch details. |
| **Column Stats** | You need fast distribution/aggregate drift checks for large tables where full row diffs are too expensive. | Per-column metric diffs. |
| **Mismatch Diff** | You need to compare mismatch sets between two historical runs. | New, resolved, and persistent mismatch groups. |
| **Multi-File** | You need a one-off local folder-to-folder file reconciliation without saving a job first. | Persisted multi-file run with per-pair breakdown. |
| **Matrix** | You need to compare two datasets that live in *different* technologies, such as a SAP BO report against a SQL table. | Row-level compare run with mismatch details. |

---

### Bulk Import Compare Jobs

The Jobs view toolbar has a **Bulk import compares** button that opens the **Bulk import compare jobs** modal. Use it to create many table-to-table SQL compare jobs in one go from a CSV or Excel mapping sheet — one row per compare job, with optional per-column mapping between differently named columns, across any mix of supported DB types.

**Mapping sheet** — CSV (UTF-8, header row) or XLSX (first sheet). Fetch a sample from the modal's **Download template** link.

| Column | Required | Meaning |
|---|---|---|
| `job_name` | yes | Saved job name; unique within the file. |
| `source_config` | yes | Saved config name for side A. |
| `source_connection` | no | Named connection inside that config. |
| `source_table` | yes | `schema.table`, or a full `SELECT`/`WITH` query. |
| `target_config` | yes | Saved config name for side B. |
| `target_connection` | no | Named connection inside that config. |
| `target_table` | yes | `schema.table`, or a full `SELECT`/`WITH` query. |
| `key_columns` | no | `;`-separated; each `src:tgt` or a bare name. |
| `compare_columns` | no | `;`-separated; each `src:tgt` or a bare name. Blank means all columns. |
| `exclude_columns` | no | `;`-separated target-side names. |
| `source_where` | no | Filter appended as `WHERE` on side A. |
| `target_where` | no | Filter appended as `WHERE` on side B. |
| `numeric_tolerance` | no | Float, default 0. |
| `ignore_case` | no | `true`/`false`, default false. |
| `chunk_size` | no | Int, default 10000 (0 disables chunking). |
| `tags` | no | `;`-separated job tags. |
| `description` | no | Job description. |

Header names are matched case-insensitively with surrounding whitespace trimmed. Unknown headers are a file-level error.

- **`src:tgt` mapping and `;` lists** — `key_columns` and `compare_columns` are `;`-separated, and each entry is either `src:tgt` (the source column mapped to the target column) or a bare name used for both sides. `exclude_columns` and `tags` are `;`-separated lists; `exclude_columns` names target-side columns.
- **Query in a table cell** — `source_table` / `target_table` accept either `schema.table` or a full `SELECT`/`WITH` query. A cell that is a query is used as is, so column mapping for that side and its matching `_where` cell must be blank; otherwise the row is an error.
- **`source_where` / `target_where`** — the filter cells are embedded into the generated query verbatim: they must pass `reject_mutating_sql`, but are otherwise injected exactly as authored.
- **Preview** — pick a file and the modal previews every row: row number, job name, source, target, status, a "will update" flag, and an expandable cell with errors or the two generated queries. Preview saves nothing; file-level problems (unreadable file, unknown headers, no rows, over 1000 rows) return HTTP 422.
- **All-or-nothing import** — the **Import** button stays disabled until every row is valid. Commit re-validates server-side and returns 422 with per-job errors if anything changed since preview, and nothing is written when any job is invalid.
- **Optional selection** — tick **Create a job selection with these jobs** and name it to also create a Job Selection containing the imported jobs in file order. An existing selection name is rejected with a 409 before any job is saved. Bulk commit validates every row before any write; if the selection name is created concurrently after validation, the jobs are still saved and the request returns a 409 for the selection only. The generated jobs are `job_type: "compare"` with `compare_type: "sql"` and, like the other live compare types, run with **Use Live Connections** on.
- **Save SQL compares as jobs** — SQL compares can also be saved as jobs from the Compare tab's **SQL** sub-tab via its **Save as Job** button, so an ad-hoc SQL diff can be persisted, scheduled, and reopened in the job editor.

---

### Matrix Compare

Matrix comparison is the any-to-any compare mode. Every other compare subtab pairs two sources of the *same* kind; Matrix lets you choose the source type for each side independently and reconcile across the boundary. Both sides are normalized into a common tabular frame before the row-level diff runs, which is what makes cross-technology comparison possible.

**Supported source types (per side)**

| `source_type` | Required inputs | Notes |
|---|---|---|
| `sql` | `config_id`, `query_or_table`, optional `connection_name` | Any supported relational backend; accepts a query or a bare table name. |
| `file` | `file_path`, **or** `file_b64` + `file_name` | Server-side path or direct browser upload. Supports `.csv`, `.xlsx`, `.xls`, `.json`, `.xml`, `.tsv`, `.txt`, `.parquet`. |
| `aws_athena` | `config_id`, `query_or_table` | Runs the query through the config's Athena settings. |
| `sap_bo` | `config_id`, `bo_doc_id`, `bo_report_id` | Fetches the report from a live SAP BO server. |
| `api` | `config_id`, `endpoint_url`, `http_method` (`GET` or `POST`) | REST endpoint returning tabular JSON. |

Any combination of the two sides is valid. Common pairings include SAP BO vs SQL (does the BI report agree with the warehouse?), file vs Athena (does the vendor drop match what landed in the lake?), and API vs SQL (does the service expose what the database holds?).

**Comparison options**

| Option | Default | Description |
|---|---|---|
| `key_columns` | `[]` | Columns used to match rows one-to-one across the two sides. |
| `exclude_columns` | `[]` | Columns dropped before comparison, for volatile fields such as `created_at` or `etl_ts`. |
| `numeric_tolerance` | `0.0` | Absolute delta within which two numeric values count as equal. Essential when systems round differently. |
| `ignore_case` | `false` | Compare strings case-insensitively. |
| `trim_whitespace` | `true` | Strip leading/trailing whitespace before comparing. |
| `label_a` / `label_b` | `"Source A"` / `"Source B"` | Display names carried into the run record, mismatch drawer, and reports. |

> **Note:** browser-uploaded files (`file_b64`) are embedded in the request rather than referenced by path, so they cannot be replayed by a schedule. Use a server-side `file_path` if you intend to **Save as Job**.

**Execution model**

`POST /api/compare/matrix` returns `202 Accepted` with a `run_id` and executes in the background as a `matrix_comparison` run. The UI polls run status every 3 seconds until it reaches a terminal state, then loads the full result. The run appears in History like any other execution, and its mismatches feed the standard Differences tooling: mismatch search, column stats, bulk accept/reject, and HTML report download.

Click **Save as Job** to persist the configuration as a reusable, schedulable compare job (`params.compare_type = "matrix"`).

**API:**

```powershell
$body = @{
  source_a = @{
    source_type    = "sap_bo"
    config_id      = 1
    bo_doc_id      = "12345"
    bo_report_id   = "Sales Summary"
  }
  source_b = @{
    source_type    = "sql"
    config_id      = 2
    query_or_table = "SELECT order_id, amount, status FROM dbo.orders"
  }
  label_a           = "BO Sales Report"
  label_b           = "Warehouse Orders"
  key_columns       = @("order_id")
  exclude_columns   = @("etl_ts")
  numeric_tolerance = 0.01
  ignore_case       = $false
  trim_whitespace   = $true
} | ConvertTo-Json -Depth 6
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/compare/matrix" -Body $body -ContentType "application/json" -Headers $h
```

---

### BO Report Compare

Compare two SAP BusinessObjects report outputs side-by-side. Use this when you want to verify that a report produces identical data in two different environments (or between two report versions) without setting up a full reconciliation job.

**Source types**

Each side (Source A, Source B) can be any combination of:

| Source Type | When to use | Required inputs |
|---|---|---|
| `live` | Fetch the report directly from a live SAP BO server | Saved config with BO URL/credentials, Document ID, Report/Page selection or **All tabs (whole document)**, and export format (`csv`/`xlsx`/`xls`) |
| `path` | Read a previously downloaded file from a server-side file path | Absolute file path allowed by the server file policy (`.csv`, `.xlsx`, `.xls`, `.json`, `.xml`, `.tsv`, `.txt`, or `.pdf` for PDF-vs-PDF) |
| `upload` | Upload a file directly from your browser | File contents (`.csv`, `.xlsx`, `.xls`, `.json`, `.xml`, `.tsv`, `.txt`, or `.pdf` for PDF-vs-PDF) |
| `api` | Fetch data from a named REST API endpoint defined on a saved config | Saved config and endpoint name from the config's `api_endpoints` map; see [API Endpoints (REST API Data Sources)](#api-endpoints-rest-api-data-sources) |
| `run` | Reuse comparable data from a previous run selected in the Compare UI | Run ID plus the selected job/result context (`job_name`) so the service can load that run's stored comparable artifact |

**Steps (UI):**

1. Open the **Compare** tab and select **BO Report**.
2. For **Source A**: select `Live`, `Path`, `Upload`, `API`, or `Run`, then fill in the fields shown for that mode.
   - For `live`: pick a saved config, select a document, then choose a specific report tab or **All tabs (whole document)**.
   - For `path`: enter the full server-side path to the report file.
   - For `upload`: click **Browse** and select a supported tabular file from your computer.
   - For `api`: select the config and named API endpoint to fetch rows from.
   - For `run`: select a previous run/result from the UI picker when comparing against stored output.
3. Repeat for **Source B**; source types can be mixed, such as live QA BO vs uploaded prod export.
4. Enter **Key Columns** when the row identity is known. If left blank, the engine attempts to infer a key column from common ID-like column names (`id`, `employee_id`, `order_id`, etc.). If no key can be inferred automatically, key columns are required.
5. Enter **Exclude Columns** for values that should not participate in value comparison, such as extract timestamp, report runtime, batch ID, or sheet label columns.
6. Open **Advanced Options** when you need tolerance, normalization, sampling, backend, or storage-volume controls; see [Advanced Compare Options](#advanced-compare-options).
7. Optionally set **Label A** and **Label B** so History and mismatch details show meaningful names.
8. Click **Run BO Compare**. The comparison runs and the result is stored as a run with `run_type = bo_comparison`.

**Compare across all BO tabs:**

Choose **All tabs (whole document)** in the live report selector when the business question is document-level parity: every tab/page in the BO document should match between environments or versions. This is useful for multi-tab WebI documents where downstream users consume the whole workbook, not one report tab.

Use a specific report tab instead when you only need one page, when the document export is too large for an ad-hoc check, or when different tabs have unrelated schemas that would make a whole-document row diff noisy.

All-tabs exports can be larger and slower than single-tab exports. They can also include tab-specific columns, blank sections, or differently ordered sheets, so set **Key Columns**, **Exclude Columns**, and string normalization deliberately before treating mismatches as defects.

In the UI, **All tabs (whole document)** is distinct from leaving the report selector blank. Blank means no report was selected and the UI should warn you. **All tabs (whole document)** intentionally requests the document-level export. API callers should only omit or send an empty `report_id` when they intentionally want the whole-document export.

**Options:**

| Option | Description |
|---|---|
| `source_a` / `source_b` | Source descriptors for each side; each side chooses one source type and its required fields. |
| `source_type` | One of `live`, `path`, `upload`, `api`, or `run`, depending on the UI/API path in use. |
| `key_columns` | Join columns; auto-inferred from well-known names if omitted. |
| `exclude_columns` | Columns to skip during value comparison. |
| `label_a` / `label_b` | Display names for each source in mismatch details. |
| `doc_id` | Document-level BO ID for live BO sources. |
| `report_id` | Report/page-level BO ID; omit or send empty only when intentionally comparing **All tabs (whole document)**. |
| `api_endpoint_name` | Endpoint name from the config's `api_endpoints` map when a side uses `source_type: "api"`. |
| `advanced` | Optional [Advanced compare options](#advanced-compare-options) block. |

**API:**

```powershell
$h = @{ Authorization = "Bearer etl_<token>" }
$body = @{
  source_a = @{
    source_type = "live"
    config_id   = 1
    doc_id      = "FI_DOC_001"
    report_id   = "RPT_SALES_SUMMARY_001"
    format      = "xlsx"
  }
  source_b = @{
    source_type = "path"
    file_path   = "C:\reports\sales_prod_20240101.xlsx"
  }
  key_columns     = @("region", "product_category")
  exclude_columns = @("report_generated_at")
  label_a         = "Dev BO"
  label_b         = "Prod File"
} | ConvertTo-Json -Depth 6
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/compare/bo-report" -Body $body -ContentType "application/json" -Headers $h
```

For a live BO whole-document comparison, intentionally request the all-tabs export by leaving `report_id` empty on the live source:

```powershell
$body = @{
  source_a = @{ source_type = "live"; config_id = 1; doc_id = "FI_DOC_001"; report_id = ""; format = "xlsx" }
  source_b = @{ source_type = "live"; config_id = 2; doc_id = "FI_DOC_001"; report_id = ""; format = "xlsx" }
  key_columns = @("account_id", "period")
  exclude_columns = @("refresh_time", "sheet_name")
} | ConvertTo-Json -Depth 6
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/compare/bo-report" -Body $body -ContentType "application/json" -Headers $h
```

**PDF-vs-PDF Compare (`as printed`):**

Both Source A and Source B can also be SAP BO PDF exports (`path` or `upload` with `format: "pdf"` or a `.pdf` filename/path). PDF compares evaluate values **as printed** (`compared_as: "printed"`, shown in UI status badges such as `PASSED (as printed)`) — differences smaller than the printed decimals cannot be seen. Prompts are extracted and diffed separately rather than compared as data rows.

- **Supported:** bordered BO data tables (plus small borderless fallback tables), multi-page continuation stitching, and one chosen data table per compare.
- **Unsupported:** PDF vs. `.xlsx`/`.csv`, live BO PDF exports, `api`/`run` PDF sources, section reports (including one section per page), scanned PDFs (no OCR), encrypted PDFs, and large borderless PDFs.
- **Options:** per-source `pdf` settings (`table`, `number_locale`: `"en"`/`"eu"`, `date_order`: `"dmy"`/`"mdy"`, `fill_down`, allow-listed `table_settings`), top-level `pdf_rewrap` (reconciles line wrapping when column widths differ), and required unique `key_columns`. Use `POST /api/compare/bo-report/pdf-preview` (or **Preview PDF** in the UI) to inspect tables, types, warnings, and a suggested key first.

See [docs/bo-pdf-compare.md](docs/bo-pdf-compare.md) for printed-format warnings, wrap reconciliation, all `ATOM_PDF_*` environment limits, cache/Diagnostics details, complete error guidance, and the `ATOM_REQUIRE_REAL_SAMPLES=1` release-gate command.

---

### Reconciliation Dual-Environment Compare

Launch two reconciliation runs (each against a different config/environment pair) simultaneously and compare their results side-by-side. Use this when you want to validate that the same job produces equivalent outcomes across two entirely different database environments (e.g. two staging instances, or a staging-vs-DR pair).

**Steps (UI):**

1. Open the **Compare** tab and select **Dual-Environment Reconciliation**.
2. For **Environment A**: select the saved config, enter Source Env label and Target Env label.
3. For **Environment B**: select a different saved config, enter its Source Env and Target Env labels.
4. Select the shared job list — only jobs present in the catalog are available.
5. Optionally adjust **Run Settings** (same options as the main Launch tab).
6. Click **Run Dual Compare**. Two runs are created in parallel and linked by a `pair_id`.

**Options:**

| Option | Description |
|---|---|
| `config_id_a` / `config_id_b` | Saved config IDs for the two environment pairs |
| `source_env_a` / `target_env_a` | Env pair labels for run A |
| `source_env_b` / `target_env_b` | Env pair labels for run B |
| `job_names` | Shared job list; both runs execute the same jobs |
| `run_settings` | Full run settings block (applied to both runs) |

**Viewing results:**

After both runs complete, the **Pair** view shows:

- Status of each run side-by-side.
- Per-job comparison: which tests improved, regressed, stayed the same, were added, or were removed.
- Links to each individual run for full mismatch drill-down.

**API:**

```powershell
# Launch a dual-environment run
$body = @{
  config_id_a   = 1
  config_id_b   = 2
  source_env_a  = "staging-a"
  target_env_a  = "prod-a"
  source_env_b  = "staging-b"
  target_env_b  = "prod-b"
  job_names     = @("orders_reconciliation", "customers_reconciliation")
  run_settings  = @{ execution_mode = "parallel"; max_workers = 4 }
} | ConvertTo-Json -Depth 6
$resp = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/compare/dual-env" -Body $body -ContentType "application/json" -Headers $h
# $resp.pair_id, $resp.run_id_a, $resp.run_id_b

# List all paired runs
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/compare/pairs"

# Get a specific pair result
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/compare/pairs/$($resp.pair_id)"
```

---

### Recon File Compare

Compare a stored reconciliation run result (or an HTML report file) against a production HTML report or any other tabular file. Use this to validate a historical run against a new production extract, or to compare two external files (CSV/XLSX) without running a live query.

**Source types for each side:**

| Source | How to specify |
|---|---|
| Stored run | `stored_run_id` — a run ID from History |
| File on disk | `file_a_path` / `file_b_path` — server-side path scoped to `SERVER_FILE_ALLOWED_DIRS` or `UPLOAD_BASE_DIR`; on local Windows installs, `C:\temp` is allowed by default |
| Browser upload | `file_a_content_b64` / `file_b_content_b64` — base64-encoded file content (set `file_a_name` / `file_b_name` for format detection) |

Exactly one source must be provided for each side.

**Steps (UI):**

1. Open the **Compare** tab and select **Recon File Compare**.
2. For **Source A**: choose a stored run from the dropdown, or upload/path a file.
3. For **Source B**: choose a stored run, or upload/path a production file.
4. Optionally specify **Key Columns**. If omitted, the engine tries to auto-detect an ID column; if no key column is identifiable, it falls back to positional (row-number) comparison.
5. Optionally specify **Exclude Columns**.
6. Optionally set display **Labels** for both sides.
7. Click **Compare**.

**Options:**

| Option | Description |
|---|---|
| `stored_run_id` / `stored_run_id_b` | IDs of previously stored runs to use as input |
| `file_a_path` / `file_b_path` | Server file paths scoped to `SERVER_FILE_ALLOWED_DIRS` or `UPLOAD_BASE_DIR`; on local Windows installs, `C:\temp` is allowed by default |
| `file_a_content_b64` / `file_b_content_b64` | Base64-encoded file contents for browser uploads |
| `file_a_name` / `file_b_name` | File names (used for format detection, e.g. `.xlsx`, `.csv`) |
| `key_columns` | Join columns; falls back to row-position if none are found |
| `exclude_columns` | Columns to skip; matching ignores case, spaces, hyphens, and underscores (for example `sequence_number` also matches `Sequence Number`) |
| `label_a` / `label_b` | Display names |

**Supported file formats:** CSV (auto-delimited), XLSX, XLS, JSON, XML, TSV/TXT.

For on-prem server paths outside `C:\temp`, configure allowed roots before starting the API. On Windows, separate multiple roots with `;`, for example:

```powershell
$env:SERVER_FILE_ALLOWED_DIRS = 'D:\TDS\XML;D:\TDS\Reports'
```

If a compare uses a server path outside these folders, the UI opens a **file path setup** panel instead of a short error toast. It names the report's folder and gives the exact `SERVER_FILE_ALLOWED_DIRS` command, which keeps the folders already configured, with a Copy button. Set it in the environment that starts the API (or as a System environment variable for a service) and restart the API: the allowlist is read at startup. Uploading the file instead needs no server change.

**Positional fallback:** When no key column can be inferred and `key_columns` is not specified, the engine inserts a synthetic `__row__` column (1-based row number) and uses it as the key. This ensures every row is compared even for files without a natural identifier (e.g. summary reports).

**API:**

```powershell
# Compare a stored run against a file upload
$fileBytes = [System.IO.File]::ReadAllBytes("C:\reports\prod_export.xlsx")
$fileB64   = [Convert]::ToBase64String($fileBytes)

$body = @{
  stored_run_id      = "abc123"
  file_b_content_b64 = $fileB64
  file_b_name        = "prod_export.xlsx"
  key_columns        = @("order_id")
  exclude_columns    = @("export_timestamp")
  label_a            = "Stored Run"
  label_b            = "Production Extract"
} | ConvertTo-Json -Depth 6
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/compare/recon-file" -Body $body -ContentType "application/json" -Headers $h
```

---

### Multi-File

Run a one-off, multi-file reconciliation (see [Multi-File Reconciliation](#multi-file-reconciliation)) without creating a saved job first. Use this to sanity-check a file-pairing strategy or run a single ad-hoc comparison across several files per side.

**Steps (UI):**

1. Open the **Compare** tab and select **Multi-File**.
2. Optionally set **Label A** / **Label B** — display names shown in the result view.
3. Pick a **Strategy**: `Explicit (match on tokens)` or `Automated (guess by similarity)`.
4. For `explicit`, enter **Match On** tokens (comma-separated, e.g. `region, date`). For `automated`, set the **Similarity Threshold** (0–1) and toggle which signals to use (`filename`, `columns`, `row count`).
5. Set **Unmatched Policy** (`Fail` / `Warn and proceed` / `Ignore silently`), and optional **Key Columns** / **Exclude Columns**.
6. Fill in **Source** and **Target** root + pattern (`local` only — see limitations below).
7. Click **Preview Mapping** to see the resulting pairs and unmatched groups before running anything.
8. Click **Run Comparison** to execute it for real.

**How it works:**

- **Preview Mapping** calls the same `POST /api/jobs/preview-file-mapping` endpoint the job editor's Preview Mapping button uses — same discovery/pairing logic, no job needs to exist first. The endpoint itself also supports `s3`/`sftp` (job editor only, via inline credentials), but this Compare-tab form is `local`-only by design — it has no kind selector.
- **Run Comparison** calls `POST /api/compare/multi-file`, which creates a real `TestRun` row and runs the comparison in a background task, exactly like the `bo`/`sql`/`recon-file` ad-hoc flows above (not a stateless preview — a persisted run you can revisit later in History). Every matched pair is reconciled **sequentially** (not through the parallel path saved `multi_file` jobs use), then rolled up into one aggregate `TestResult` with the same `mismatch_summary` shape a saved multi_file job produces.
- The result view renders the per-pair breakdown (status, row counts, mismatch counts, errors) and any unmatched source/target groups directly in the Compare tab.

**Limitations:** only `kind: "local"` source/target is supported (a synchronous `400` from the route before any `TestRun` row is created); pairs run sequentially, not in parallel; and the Compare tab's Save/Load Template feature does not yet capture Multi-File sub-tab fields (a pre-existing gap shared with the `sql`/`recon`/`colstats`/`mmdiff` sub-tabs).

**API:**

```powershell
$body = @{
  label_a      = "Regional Exports"
  label_b      = "Finance Baseline"
  key_columns  = @("id")
  file_mapping = @{
    match_on = @("region", "date")
    source   = @{ kind = "local"; root = "/spool/exports"; pattern = "sales_{region}_{date:%Y%m%d}.csv" }
    target   = @{ kind = "local"; root = "/baseline/finance"; pattern = "financials_{region}_{date:%Y%m%d}.dat" }
    unmatched_policy = "warn"
  }
} | ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/compare/multi-file" -Body $body -ContentType "application/json" -Headers $h
```

---

### SQL Direct Compare

Compare two SQL queries run against two different saved configs and diff the result sets directly. This mode is useful for ad-hoc cross-database queries without creating a saved job.

**Options:**

| Option | Description |
|---|---|
| `config_id_a` / `config_id_b` | Saved config IDs for the two databases |
| `query_a` / `query_b` | SQL queries; may differ (different table names, filters, etc.) |
| `key_columns` | Join columns for the diff |
| `exclude_columns` | Columns to skip |
| `label_a` / `label_b` | Display names |
| `connection_a` / `connection_b` | Optional [named connection](#named-connections-multiple-db-connections-per-environment) on `config_id_a` / `config_id_b` to use instead of the config's top-level DB values |
| `advanced` | Optional [Advanced compare options](#advanced-compare-options) block |

If `config_id_a` or `config_id_b` has named connections, the UI shows a connection picker on the corresponding Source A / Source B card.

**API:**

```powershell
$body = @{
  config_id_a     = 1
  config_id_b     = 2
  query_a         = "SELECT id, amount, status FROM orders WHERE created_date = '2024-01-01'"
  query_b         = "SELECT id, amount, status FROM dbo.orders WHERE created_date = '2024-01-01'"
  key_columns     = @("id")
  exclude_columns = @()
  label_a         = "Dev DB"
  label_b         = "Prod DB"
  connection_a    = "hr_db"
  connection_b    = "hr_db"
} | ConvertTo-Json -Depth 6
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/compare/sql" -Body $body -ContentType "application/json" -Headers $h
```

---

### Advanced Compare Options

Tabular compare modes that run row-level diffs, including BO Report, Recon File, and SQL Direct, accept an optional `advanced` block that controls the comparison engine in detail. In the UI these options appear in an **Advanced Options** accordion on each compare panel. Use them when the default strict row comparison is too noisy, too slow, or stores more mismatch detail than you need.

| Option | Default | Description |
|---|---|---|
| `comparison_backend` | `"pandas"` | Which backend computes the row diff. `"pandas"` — vectorised Pandas merge (default). `"polars"` — Polars FULL OUTER JOIN; compares about 2-4 times faster on large data, but rows with a blank key never match and large results are not moved to disk. Both packages are installed by `requirements.txt`. |
| `float_tolerance` | `1e-9` | Global floating-point tolerance. Two numeric values are considered equal when `abs(a - b) <= float_tolerance`. |
| `column_tolerances` | `{}` | Per-column tolerance overrides. Supersedes `float_tolerance` for the named column. Example: `{"price": 0.01, "weight_kg": 0.001}`. |
| `datetime_tolerance_seconds` | `0.0` | Maximum allowed difference (in seconds) between two datetime values before they are flagged as mismatched. Useful when comparing timestamps that may differ by sub-second rounding. |
| `case_insensitive_columns` | `[]` | String columns where comparison is case-insensitive. Values are lowercased before diffing. Example: `["status", "country_code"]`. |
| `whitespace_normalize_columns` | `[]` | String columns where leading/trailing whitespace is stripped and runs of internal whitespace are collapsed to a single space before comparison. |
| `mismatch_row_limit` | `5000` | Maximum number of mismatch detail rows stored for the compare result. Counts still include all mismatches. |
| `sample_frac` | `null` | When set (0.01–1.0) both source and target DataFrames are randomly sampled to this fraction before comparison. Useful for quick smoke-tests on very large datasets. |
| `parallel_columns` | `false` | When `true`, value comparison is distributed across `parallel_workers` threads — one thread per column. Speeds up wide tables (100+ columns). |
| `parallel_workers` | `4` | Thread-pool size used when `parallel_columns` is `true`. |

**Which advanced option should I use?**

| Situation | Option(s) to use | Guidance |
|---|---|---|
| You want the safest default compare. | `comparison_backend: "pandas"` | Use Pandas unless comparing itself is slow. It pairs rows with blank keys, accepts columns of mixed types and lets large query results move to disk. |
| Large row counts make Pandas slow. | `comparison_backend: "polars"` | Use Polars when the data fits in memory, every key is filled in and columns have one type each. Reading the data is usually the larger part and does not get faster. Re-run a known sample before making it the default for a workflow. |
| Numeric values differ by harmless rounding. | `float_tolerance` | Set a global tolerance such as `1e-6` for general floating-point noise. Keep it as small as the business rule allows. |
| Different numeric columns have different precision rules. | `column_tolerances` | Use per-column overrides for currency, percentages, weights, rates, or tax fields. Example: `price:0.01, tax:0.005`. |
| Timestamps differ by rounding or extract timing. | `datetime_tolerance_seconds` | Set the allowed seconds of drift, such as `1` for sub-second rounding or `60` for minute-bucketed exports. |
| Human-entered text differs only by casing. | `case_insensitive_columns` | Enable only for columns where `Open`, `OPEN`, and `open` mean the same business value. |
| Vendor exports add inconsistent spaces. | `whitespace_normalize_columns` | Enable for names, descriptions, or status labels where leading/trailing or repeated internal spaces are not material. |
| A large compare produces too many stored detail rows. | `mismatch_row_limit` | Lower this to cap stored detail volume. Aggregate mismatch counts still report the full issue count. |
| You need a quick smoke check before a full compare. | `sample_frac` | Use a fraction from `0.01` to `1.0`. Sampling is not a full reconciliation and should not be used as final evidence for high-risk releases. |
| A table has hundreds of columns. | `parallel_columns`, `parallel_workers` | Enable parallel column comparison for wide tables. Leave it off for small or narrow compares to avoid thread overhead. |

**Mismatch delta fields**

When the comparison produces numeric value mismatches, each mismatch record now carries:

| Field | Description |
|---|---|
| `delta` | `target_value − source_value` (numeric columns only; `null` for non-numeric or structural mismatches) |
| `relative_delta` | `delta / abs(source_value)` — relative difference as a fraction (e.g. `0.02` = 2%) |

Both fields are visible in the **mismatch drawer**, the **History** mismatch detail table, and the SQL/File compare expanded diff tables.

**API example with advanced options:**

```powershell
$body = @{
  source_a = @{ source_type = "upload"; file_content_b64 = $fileB64a; file_name = "source.csv" }
  source_b = @{ source_type = "upload"; file_content_b64 = $fileB64b; file_name = "target.csv" }
  key_columns = @("order_id")
  advanced = @{
    comparison_backend          = "polars"
    float_tolerance             = 1e-6
    column_tolerances           = @{ price = 0.01; tax = 0.005 }
    datetime_tolerance_seconds  = 1.0
    case_insensitive_columns    = @("status", "region")
    whitespace_normalize_columns = @("product_name")
    sample_frac                 = 0.25
    parallel_columns            = $true
    parallel_workers            = 8
  }
} | ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/compare/bo-report" -Body $body -ContentType "application/json" -Headers $h
```

---

### Column Stats

The **Column Stats** sub-tab computes aggregate statistics for each column (row count, null count, distinct count, min, max, mean, std dev, sum) in two data sources and reports which metrics have drifted beyond tolerance. This is useful for very large tables where a full row-level diff is too expensive but distribution-level drift still needs to be detected.

**Steps (UI):**

1. Open the **Compare** tab and select **Column Stats**.
2. Configure **Source A** and **Source B** (same Upload / Path / Live / API options as BO Report).
3. Set **Float Tolerance** (default `1e-9`) and **Row Count Tolerance** (default `0`, meaning exact row counts are required).
4. Optionally set a **Query/Report name** for labelling.
5. Click **Compute Column Stats**.

**Result:** A table of differing metrics grouped by column, with the source value, target value, and numeric delta for each.

**API:**

```powershell
$body = @{
  source_a = @{ source_type = "upload"; file_content_b64 = $fileB64a; file_name = "source.csv" }
  source_b = @{ source_type = "upload"; file_content_b64 = $fileB64b; file_name = "target.csv" }
  label_a              = "Source"
  label_b              = "Target"
  query_name           = "orders_stats"
  float_tolerance      = 1e-6
  row_count_tolerance  = 0
} | ConvertTo-Json -Depth 6
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/compare/column-stats" -Body $body -ContentType "application/json" -Headers $h
```

**Response shape:**

```json
{
  "query_name": "orders_stats",
  "source_env": "Source",
  "target_env": "Target",
  "executed_at": "2026-07-02T06:00:00Z",
  "has_diffs": true,
  "diffs": [
    { "column": "amount", "metric": "mean",  "source_value": 152.4, "target_value": 154.1, "delta": 1.7 },
    { "column": "amount", "metric": "sum",   "source_value": 15240.0, "target_value": 15410.0, "delta": 170.0 },
    { "column": "status", "metric": "distinct_count", "source_value": 3, "target_value": 4, "delta": null }
  ],
  "diff_by_column": { "amount": [...], "status": [...] }
}
```

---

### Mismatch Diff

The **Mismatch Diff** sub-tab compares the mismatch sets of two previously stored runs and classifies each mismatch into one of three categories:

| Category | Meaning |
|---|---|
| **New** (regressions) | Mismatches present in Run B but not Run A — something broke |
| **Resolved** (fixes) | Mismatches present in Run A but not Run B — something was fixed |
| **Persistent** | Mismatches present in both runs — still unresolved |

**Steps (UI):**

1. Open the **Compare** tab and select **Mismatch Diff**.
2. Enter **Run A** (baseline run ID — e.g. yesterday's run) and **Run B** (current run ID — e.g. today's).
3. Optionally set labels and a query name filter.
4. Click **Run Mismatch Diff**.

**Result:** Three collapsible tables (New, Resolved, Persistent) with a summary counter row.

**API:**

```powershell
$body = @{
  run_id_a    = "uuid-of-baseline-run"
  run_id_b    = "uuid-of-current-run"
  run_a_label = "2026-07-01 run"
  run_b_label = "2026-07-02 run"
  query_name  = "orders_reconciliation"   # optional — filter to one test
} | ConvertTo-Json -Depth 4
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/compare/mismatch-diff" -Body $body -ContentType "application/json" -Headers $h
```

**Response shape:**

```json
{
  "query_name": "orders_reconciliation",
  "run_a_label": "2026-07-01 run",
  "run_b_label": "2026-07-02 run",
  "compared_at": "2026-07-02T06:05:00Z",
  "summary": { "new": 3, "resolved": 7, "persistent": 12 },
  "has_regressions": true,
  "new": [...],
  "resolved": [...],
  "persistent": [...]
}
```

---

### Comparison Backends

All backends implement the same `ComparisonBackend` protocol: `compare(df_source, df_target) -> list[MismatchRecord]`. Two are selectable from jobs and the compare UI; the other two are internal.

| Backend | Class | When to use | Selectable |
|---|---|---|---|
| **Pandas** | `PandasBackend` | Default — pairs blank keys, accepts mixed types, lets large query results move to disk | Yes |
| **Polars** | `PolarsBackend` | Large data that fits in memory, with every key filled in; compares about 2-4 times faster | Yes |
| **DuckDB** | `DuckDBBackend` | Internal — the comparison engine behind `TransformCase` (see *Transform Testing*). Not exposed via `comparison_backend`. | No |
| **Sampling** | `SamplingBackend` | Wraps any backend and samples N% of rows before comparison (quick smoke-tests). Applied automatically by `sample_frac` / shadow runs. | Indirect |

All required packages (`pandas`, `polars`, `pyarrow`, `duckdb`) are installed by `requirements.txt` and `pyproject.toml`.

**Using backends programmatically:**

```python
from etl_framework.reconciliation.backends import PandasBackend, PolarsBackend, SamplingBackend
from etl_framework.reconciliation.engine import ReconciliationEngine

# Polars backend with per-column tolerances
backend = PolarsBackend(
    key_columns=["order_id"],
    column_tolerances={"price": 0.01, "tax": 0.005},
    datetime_tolerance_seconds=1.0,
)

# Wrap with sampling for quick checks
sampled = SamplingBackend(backend, sample_frac=0.10, seed=42)

engine = ReconciliationEngine(
    source_engine, target_engine,
    key_columns=["order_id"],
    backend=sampled,
    parallel_columns=True,
    parallel_workers=8,
)
result = engine.reconcile("SELECT * FROM orders", "orders")
print(result.mismatch_by_column)  # {'price': 12, 'status': 3}
```

**Column stats (aggregate drift detection):**

```python
from etl_framework.reconciliation.column_stats import ColumnStatsComparer

comparer = ColumnStatsComparer(float_tolerance=1e-6, row_count_tolerance=0)
result = comparer.compare(df_source, df_target, query_name="orders", source_env="dev", target_env="prod")
if result.has_diffs:
    for diff in result.diffs:
        print(f"{diff.column}.{diff.metric}: {diff.source_value} vs {diff.target_value}  (Δ {diff.delta})")
```

**Cross-run mismatch diff:**

```python
from etl_framework.reconciliation.mismatch_diff import diff_mismatches

result = diff_mismatches(
    mismatches_a,  # list[MismatchRecord] from run A
    mismatches_b,  # list[MismatchRecord] from run B
    query_name="orders_reconciliation",
    run_a_label="yesterday",
    run_b_label="today",
)
print(result.summary)          # {'new': 3, 'resolved': 7, 'persistent': 12}
print(result.has_regressions)  # True
```

## Data Contracts

Data Contracts are a governance layer that links a named contract to a source ETL job and enforces ownership, SLA, and breach notifications automatically.

### Breach lifecycle

```text
source job run FAILS
  → ContractBreachChecker opens a breach (idempotent)
  → webhook fires: contract.breached

source job run PASSES
  → ContractBreachChecker resolves all open breaches for that job
  → duration_hours computed; webhook fires: contract.resolved

breach remains open ≥ sla_hours
  → APScheduler (every 15 min) escalates the breach
  → webhook fires: contract.escalated
```

### Webhook event types

| Event | When |
|---|---|
| `contract.breached` | Source job fails and a breach is opened |
| `contract.resolved` | Source job passes and a breach is closed |
| `contract.escalated` | Breach open time exceeds the contract SLA |

Contracts reuse the existing webhook notification hooks. Add `contract.breached` (and/or the other two events) to any hook's event filter in **Notifications** to receive alerts.

### Contract Testing & Verification (ODCS)

Beyond passive breach tracking, a contract can be actively tested on demand. **Contracts → select a contract → Run Contract Test** executes a validation suite modeled on the Open Data Contract Standard (ODCS / Bitol) and returns a structured report. The same suite is available programmatically at `POST /api/contracts/{name}/test`.

**The four pillars**

| Pillar | Category | What it validates | Evidence source |
|---|---|---|---|
| Schema Conformance | `schema` | Every column the source job declares (`null_check_columns` + `key_columns`) is present in the captured schema. | Latest `SchemaSnapshot` for `source_job`. |
| Data Quality Invariants | `quality` | Row count is non-zero; not-null completeness; unique-key constraints. | Latest `TestResult` for `source_job`. |
| SLA & Freshness | `sla` | Hours elapsed since the last **successful** run against `sla_hours`; count of open and escalated breaches. | `TestResult` timestamps and `ContractBreach` records. |
| Consumer Compatibility | `consumers` | At least one downstream consumer is declared; version follows `major.minor` semantics. | Contract `consumers` and `version` fields. |

**Check outcomes**

Each individual check reports one of three statuses:

- **`PASS`** — the assertion held.
- **`FAIL`** — the assertion was definitively violated (missing column, zero rows, SLA exceeded, open breach).
- **`WARN`** — the assertion could not be verified rather than definitively failing, for example uniqueness that cannot be confirmed because the underlying run itself failed.

**Overall verdict**

| `overall_status` | Condition |
|---|---|
| `PASSED` | No failures and no warnings. |
| `WARNING` | At least one warning, no failures. |
| `FAILED` | At least one failing check. |

Every check carries `category`, `name`, `target`, `expected`, `actual`, and a diagnostic `message`, so a failure identifies the exact column, job, or hour count responsible. The report also includes `summary` counts (`total`, `passed`, `failed`, `warnings`, `pass_rate`) and `duration_ms`.

In the UI, the status banner shows the verdict, pass rate, and counts; category tabs (All, Schema, Data Quality, SLA & Freshness, Consumers) filter the checks table; and **Export ODCS Report (JSON)** downloads the full machine-readable payload for audit archives or external governance tooling.

```powershell
# Run the contract test suite
$report = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/contracts/orders_v1/test" -Headers $h
$report.overall_status          # PASSED | WARNING | FAILED
$report.summary.pass_rate       # e.g. 83.3
$report.checks | Where-Object { $_.status -eq 'FAIL' } | Format-Table category, name, target, expected, actual
```

Because the endpoint returns a machine-readable verdict, it can gate a deployment in CI the same way the [Write-Audit-Publish gate](#write-audit-publish-gate) does — fail the build when `overall_status` is `FAILED`.

### Contracts API quick reference

```powershell
$h = @{ Authorization = "Bearer etl_<token>" }

# List all contracts
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/contracts

# Create a contract
$body = @{
  name            = "orders_v1"
  source_job      = "orders_reconciliation"
  owner           = "data-platform@co.com"
  sla_hours       = 4.0
  consumers       = @("finance", "ops")
  breach_severity = "error"
} | ConvertTo-Json -Depth 4
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/contracts" -Body $body -ContentType "application/json" -Headers $h

# Get a contract
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/contracts/orders_v1

# Update a contract
$body = @{ owner = "new-team@co.com"; sla_hours = 6.0 } | ConvertTo-Json
Invoke-RestMethod -Method Put -Uri "http://127.0.0.1:8000/api/contracts/orders_v1" -Body $body -ContentType "application/json" -Headers $h

# Check contract status (OK / BREACHED / OVERDUE)
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/contracts/orders_v1/status

# List breach history
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/contracts/orders_v1/breaches

# Bump version (minor or major)
$body = @{ bump_type = "minor"; note = "added freshness rule" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/contracts/orders_v1/bump" -Body $body -ContentType "application/json" -Headers $h

# List version history
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/contracts/orders_v1/versions

# Derived: DQ rules from source job
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/contracts/orders_v1/rules

# Derived: latest schema snapshot from source job
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/contracts/orders_v1/schema?environment=source"

# Run the ODCS contract test suite (schema + quality + SLA + consumers)
Invoke-RestMethod -Method Post -Headers $h http://127.0.0.1:8000/api/contracts/orders_v1/test

# Delete (soft)
Invoke-RestMethod -Method Delete -Headers $h http://127.0.0.1:8000/api/contracts/orders_v1
```

## Write-Audit-Publish Gate

The gate answers one question for one job: **is it safe to promote?** It never publishes or moves data itself — it only returns a verdict for your orchestrator (Automic, Airflow, a CI job, a deploy script) to act on.

**Typical Write-Audit-Publish flow:**

```text
1. WRITE  — load new/changed data into a staging table or schema
2. AUDIT  — run the job's reconciliation/DQ checks against staging
3. GATE   — call POST /api/gates/{job}/evaluate
4. PUBLISH — only if the verdict is PROMOTE: swap staging into production
             (e.g. SQL Server schema swap, table rename, or synonym repoint)
```

**Verdict logic** (`api/services/gate_service.py`): `PROMOTE` requires **both** of:

- The job's most recent `TestResult` has status `PASSED`.
- No unresolved `ContractBreach` exists on an active [Data Contract](#data-contracts) whose `source_job` is this job.

Anything else returns `HOLD` with a `reasons` list explaining exactly why (e.g. `"Latest result for 'orders_reconciliation' is FAILED"` or `"1 open contract breach(es) on 'orders_reconciliation'"`).

**From the UI:** Launch tab → click **Gate** on any job row. A `PROMOTE`/`HOLD` badge appears next to the button and as a toast.

**From the API / an orchestrator:**

```powershell
$h = @{ Authorization = "Bearer etl_<token>" }
$verdict = Invoke-RestMethod -Method Post -Headers $h `
  "http://127.0.0.1:8000/api/gates/orders_reconciliation/evaluate"
$verdict.verdict   # "PROMOTE" or "HOLD"
$verdict.reasons   # [] when PROMOTE, else a list of strings
```

```bash
curl -s -X POST -H "Authorization: Bearer etl_<token>" \
  http://127.0.0.1:8000/api/gates/orders_reconciliation/evaluate | jq
```

**From the CLI (no server round trip needed once you have a `run_id`):**

```powershell
python -m etl_framework.runner.cli --gate-run "$RUN_ID" --output json
# exit codes: 0 passed, 1 failed, 2 cancelled, 3 error, 4 not found
```

Both paths are audited: every gate evaluation is logged as a `gate.evaluated` audit event, queryable via `GET /api/audit`.

## Rules-As-Code & Schema Compatibility

Job DQ rules normally live in the database, edited through the Jobs UI or API. **Rules-as-code** lets you keep those same rules as versioned YAML files instead — reviewed in pull requests, synced into the database on demand.

### Expectation suites

One YAML file per job under `expectations/` (see [expectations/README.md](expectations/README.md)). The file's `rules` list **replaces** the job's DQ rules on sync:

```yaml
# expectations/orders_reconciliation.yml
job: orders_reconciliation
rules:
  - type: not_null
    column: id
    severity: error
  - type: row_count_min
    min_value: 1
```

**Export** current job rules to YAML (useful the first time you adopt this, or to snapshot rules for review):

```powershell
$h = @{ Authorization = "Bearer etl_<token>" }
Invoke-RestMethod -Method Post -Headers $h -ContentType "application/json" `
  -Body (@{ directory = "expectations" } | ConvertTo-Json) `
  http://127.0.0.1:8000/api/expectations/export
```

**Sync** YAML files back into job rules (run this in CI after merging a PR that touched `expectations/`):

```powershell
$h = @{ Authorization = "Bearer etl_<token>" }
$report = Invoke-RestMethod -Method Post -Headers $h -ContentType "application/json" `
  -Body (@{ directory = "expectations" } | ConvertTo-Json) `
  http://127.0.0.1:8000/api/expectations/sync
$report.synced        # job names successfully updated
$report.missing_jobs   # suite files whose `job` doesn't exist yet — create the job first
$report.errors         # suites with an invalid rule type/field — that job's rules are left untouched
```

A suite naming a job that doesn't exist yet is reported in `missing_jobs`, not treated as an error — create the job (UI or API), then re-run sync. A suite with an invalid rule is reported in `errors` and skipped; every other suite in the same sync call still applies.

Every sync is audited as an `expectations.synced` event (`GET /api/audit`).

### Schema-drift compatibility

Schema snapshot diffs (`schema_snapshot` job type, and `GET /api/jobs/{job}/schema-history`) now include a `compatibility` verdict alongside `added`/`removed`/`changed`:

| Verdict | Meaning |
|---|---|
| `full` | No schema change at all. |
| `non_breaking` | Only additive/widening changes — a new column, or a numeric type getting wider (e.g. `int32` → `int64`, `int64` → `float64`). Existing consumers keep working. |
| `risky` | A type change that isn't a clean widening or narrowing (e.g. anything to/from `object`, datetime unit/tz changes) — review before promoting. |
| `breaking` | A column was removed, or a numeric type narrowed (e.g. `int64` → `int32`, `float64` → `int64`) — likely to break downstream consumers. |

The overall `compatibility` on a diff is always the worst individual change (`breaking` > `risky` > `non_breaking` > `full`). See `etl_framework/expectations/schema_compat.py` for the exact rules.

## API Usage

All API calls require `Authorization: Bearer <token>` except `/api/health`.

### Health

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
```

### Token Management

All token endpoints except bootstrap require an admin Bearer token.

```powershell
$h = @{ Authorization = "Bearer etl_<ADMIN_TOKEN>" }

# Bootstrap — no auth needed, first call only
$body = @{ name = "admin" } | ConvertTo-Json
$resp = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/tokens" -Body $body -ContentType "application/json"
# $resp.raw_token — store this now, shown once only

# Create a standard user token (90-day expiry)
$body = @{ name = "alice"; is_admin = $false; expires_at = "2027-01-01T00:00:00Z" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/tokens" -Body $body -ContentType "application/json" -Headers $h

# List tokens (hints only — raw token never returned after creation)
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/tokens

# Update expiry or disable a token
$body = @{ expires_at = "2028-01-01T00:00:00Z" } | ConvertTo-Json
Invoke-RestMethod -Method Patch -Uri "http://127.0.0.1:8000/api/tokens/2" -Body $body -ContentType "application/json" -Headers $h

$body = @{ enabled = $false } | ConvertTo-Json
Invoke-RestMethod -Method Patch -Uri "http://127.0.0.1:8000/api/tokens/2" -Body $body -ContentType "application/json" -Headers $h

# Revoke a token permanently
Invoke-RestMethod -Method Delete -Headers $h "http://127.0.0.1:8000/api/tokens/2"

# Rotate — atomically revoke old token and issue replacement with same name/role/expiry
# Use during planned credential rotation to avoid any access gap
Invoke-RestMethod -Method Post -Headers $h "http://127.0.0.1:8000/api/tokens/2/rotate"
# Returns new raw_token — old token is immediately invalid

# Verify the active token
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/auth/verify
```

### List Jobs

```powershell
$h = @{ Authorization = "Bearer etl_<token>" }
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/jobs
```

### Import Jobs (Bulk)

Import multiple job definitions in one request. Existing jobs with the same name are updated (upsert).

```powershell
$jobs = @(
  @{ name = "etl_nightly"; job_type = "automic_job"; params = @{ job_name = "ETL_NIGHTLY_LOAD" }; query = ""; key_columns = @(); tags = @("automic", "nightly"); enabled = $true }
  @{ name = "etl_weekly";  job_type = "automic_job"; params = @{ job_name = "ETL_WEEKLY_LOAD"  }; query = ""; key_columns = @(); tags = @("automic", "weekly"); enabled = $true }
) | ConvertTo-Json -Depth 8

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/jobs/import" -Body $jobs -ContentType "application/json" -Headers $h
```

### Search Automic Jobs

Search the Automic API for jobs matching a filter pattern and return their names and statuses.

```powershell
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/adapters/automic/search?config_id=1&filter=ETL_*"
# Returns: [{ "name": "ETL_NIGHTLY_LOAD", "status": "ENDED_OK" }, ...]
```

### Bulk Import Automic Jobs

Import multiple Automic jobs from the live API into the job catalog in one request.

```powershell
$body = @{
  config_id = 1
  job_names = @("ETL_NIGHTLY_LOAD", "ETL_WEEKLY_LOAD", "ETL_MONTHLY_CLOSE")
} | ConvertTo-Json

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/adapters/jobs/from-automic/bulk" -Body $body -ContentType "application/json" -Headers $h
# Returns: { "imported": [...], "errors": {} }
```

### Create A Job With DQ Rules

```powershell
$job = @{
  name = "payments_reconciliation"
  description = "Reconcile payments"
  tags = @("payments", "daily")
  job_type = "reconciliation"
  query = "SELECT * FROM payments"
  key_columns = @("id")
  exclude_columns = @("last_updated")
  enabled = $true
  depends_on = @()
  rules = @(
    @{ type = "not_null"; column = "amount"; severity = "error" }
    @{ type = "row_count_min"; min_value = 100; severity = "warn" }
  )
} | ConvertTo-Json -Depth 8

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/jobs" -Body $job -ContentType "application/json" -Headers $h
```

### Trigger A Run

```powershell
$run = @{
  source_env = "dev"
  target_env = "prod"
  job_sequence = @("orders_reconciliation", "customers_reconciliation")
  config_data = @{}
  config_id = 1
  source_connection = "hr_db"
  target_connection = "hr_db"
  run_settings = @{
    execution_mode = "parallel"
    max_workers = 4
    comparison_backend = "pandas"
    metrics_enabled = $true
    max_retries = 2
    retry_delay_seconds = 10
  }
} | ConvertTo-Json -Depth 8

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/runs" -Body $run -ContentType "application/json" -Headers $h
```

`source_connection` / `target_connection` are optional — set them to pick a [named connection](#named-connections-multiple-db-connections-per-environment) from the config instead of its top-level DB values. Omit them to use the config's defaults (unchanged behavior).

### Check Run Status

```powershell
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/runs/<run_id>/status
```

### Trends Endpoint

```powershell
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/runs/trends?job_name=orders_reconciliation&metric=mismatch_rate&window=30"
```

Response includes `drift_detected: true` when the last point is more than 2σ above the 30-day mean.

Trend responses are cached for a short TTL and invalidated when matching result rows change.

### SSE Run Progress

```text
GET /api/runs/{run_id}/stream
```

Returns a `text/event-stream` response with `progress` events while the run is active and a final `done` event when it reaches a terminal status.

### Cancel A Run

```powershell
Invoke-RestMethod -Method Post -Headers $h "http://127.0.0.1:8000/api/runs/<run_id>/cancel"
# → { "run_id": "...", "cancel_requested": true }
```

Cooperative cancellation: the executor finishes its current job step, then stops and sets the run to `CANCELLED`. Calling cancel on a run that is already in a terminal status (`PASSED`, `FAILED`, `ERROR`, `CANCELLED`, etc.) returns `cancel_requested: false` with HTTP 202 (not an error).

### Trigger A Pytest Suite Run

```powershell
$body = @{ pytest_args = @("tests/unit/", "-q") } | ConvertTo-Json
$resp = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/runs/test-suite" -Body $body -ContentType "application/json" -Headers $h
# $resp.run_id — stream progress with GET /api/runs/{run_id}/stream
```

The run appears in History with `run_type=test_suite`. `pytest_args` is optional; omitting it runs the full suite. Progress events include collected test count and rolling passed/failed/error counters. Exit codes map to: `0 → PASSED`, `1 → COMPLETED` (some tests failed), anything else `→ ERROR`. Send `POST /api/runs/{run_id}/cancel` to terminate the subprocess early.

### Audit Events

```powershell
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/audit?resource_type=job&limit=100"
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/audit?resource_type=run&resource_id=<run_id>"
```

Each event includes `actor`, `action`, `resource_type`, `resource_id`, `diff`, and `created_at`.

### Badge SVG

```text
GET /api/runs/{run_id}/badge
GET /api/runs/latest/badge?job_name=orders_reconciliation
```

Returns an inline SVG shield. Colors: green=PASSED, red=FAILED/ERROR, yellow=SLOW, grey=RUNNING/PENDING.

### Pin Baseline

```powershell
Invoke-RestMethod -Method Post -Headers $h "http://127.0.0.1:8000/api/runs/<run_id>/set-baseline"
```

### Compare Run Vs Baseline

```powershell
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/runs/<run_id>/vs-baseline"
```

### Mismatch Distribution

```powershell
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/runs/<run_id>/results/<result_id>/mismatch-distribution"
```

### Job Lineage

```powershell
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/lineage/jobs
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/lineage/jobs/orders_reconciliation/upstream"
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/lineage/jobs/orders_reconciliation/downstream"
```

### Column Profile

```powershell
# Latest profile for a job
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/jobs/payments_reconciliation/profile"

# Column metric history
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/jobs/payments_reconciliation/profile/history?column=amount"

# Auto-suggest DQ rules from the latest profile
Invoke-RestMethod -Method Post -Headers $h "http://127.0.0.1:8000/api/jobs/payments_reconciliation/suggest-rules"
```

### Schema Snapshot History

```powershell
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/jobs/payments_reconciliation/schema-history?environment=source"
```

Returns a list of snapshots, each with `columns` (`[{name, dtype}]`) and a `diff` showing `added`, `removed`, and `changed` column names since the previous snapshot.

### Create A Freshness Job

```powershell
$job = @{
  name = "payments_freshness"
  job_type = "freshness"
  query = "SELECT * FROM payments"
  params = @{ timestamp_column = "updated_at"; max_age_hours = 6 }
  key_columns = @(); tags = @("freshness"); enabled = $true
} | ConvertTo-Json -Depth 8

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/jobs" -Body $job -ContentType "application/json" -Headers $h
```

### Create A Profile Job

```powershell
$job = @{
  name = "payments_profile"
  job_type = "profile"
  query = "SELECT * FROM payments"
  params = @{ columns = @("amount", "status", "created_at"); drift_threshold_pct = 20 }
  key_columns = @(); tags = @("profile"); enabled = $true
} | ConvertTo-Json -Depth 8

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/jobs" -Body $job -ContentType "application/json" -Headers $h
```

### Create A Cross-Job Assertion

```powershell
$job = @{
  name = "orders_payments_count_check"
  job_type = "cross_job_assertion"
  params = @{
    source_job = "orders_reconciliation"
    source_metric = "count"
    target_job = "payments_reconciliation"
    target_metric = "count"
    tolerance = 5
    tolerance_type = "pct"
  }
  key_columns = @(); tags = @("assertion"); enabled = $true
} | ConvertTo-Json -Depth 8

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/jobs" -Body $job -ContentType "application/json" -Headers $h
```

### Other Run Endpoints

```powershell
# Get full run detail
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/runs/<run_id>

# List mismatches
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/runs/<run_id>/results/<result_id>/mismatches?limit=100&offset=0"

# Accept a mismatch
$body = @{ note = "Known rounding difference"; accepted_by = "analyst" } | ConvertTo-Json
Invoke-RestMethod -Method Patch -Headers $h -Uri "http://127.0.0.1:8000/api/runs/<run_id>/results/<result_id>/mismatches/<mismatch_id>/accept" -Body $body -ContentType "application/json"

# Compare two runs
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/runs/compare?run_a=<run_a>&run_b=<run_b>"

# Filter runs
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/runs?status=FAILED&run_type=bo_comparison"

# Export CSV
Invoke-WebRequest -Headers $h "http://127.0.0.1:8000/api/runs/<run_id>/export" -OutFile "results.csv"

# Delete run
Invoke-RestMethod -Method Delete -Headers $h "http://127.0.0.1:8000/api/runs/<run_id>"
```

### Coverage Matrix And Flaky Tests

```powershell
# Table/column coverage matrix (tested / observed / untested)
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/coverage"

# Flaky-test report (status flip-flop score over the last N runs)
Invoke-RestMethod -Headers $h "http://127.0.0.1:8000/api/coverage/flaky?window=20"
```

### Segment Drilldown

```powershell
# Live re-query of source vs target counts for a segment column
$body = @{ segment_column = "region" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Headers $h -Uri "http://127.0.0.1:8000/api/runs/<run_id>/results/<result_id>/drilldown" -Body $body -ContentType "application/json"
```

Requires `params.segment_columns` set on the job (or auto-picked low-cardinality columns from the latest profile) — see [Mismatch Segment Drill-Down](#capabilities). Only valid for `reconciliation` job type; returns `400` otherwise.

## ETL Test Capabilities

The following DQ rule types are supported in job definitions:

| Rule Type | Parameters | Description |
|---|---|---|
| `not_null` | `column` | Fails if any value in the column is null |
| `unique` | `column` | Fails if the column has duplicate values |
| `row_count_min` | `min_value` | Fails if total row count is below threshold |
| `row_count_max` | `max_value` | Fails if total row count is above threshold |
| `row_count_between` | `min_value`, `max_value` | Fails if row count is outside the range |
| `column_mean_between` | `column`, `min_value`, `max_value` | Fails if column mean is outside the range |
| `match_regex` | `column`, `pattern` | Fails if any value does not match the pattern |
| `custom_sql` | `column`, `pattern` (SQL fragment) | Custom WHERE condition; fails if any row matches |
| `completeness_ratio` | `column`, `min_value` | Fails if non-null ratio is below threshold (0–1) |
| `distinct_count_between` | `column`, `min_value`, `max_value` | Fails if distinct count is outside the range |
| `column_sum_between` | `column`, `min_value`, `max_value` | Fails if column sum is outside the range |
| `column_std_dev_between` | `column`, `min_value`, `max_value` | Fails if standard deviation is outside the range |
| `column_percentile` | `column`, `percentile`, `min_value`, `max_value` | Fails if the Nth percentile value is outside the range |
| `column_type_check` | `column`, `expected_type` | Fails if any value does not parse as `int`/`float`/`date`/`uuid` |
| `column_value_between` | `column`, `min_value`, `max_value` | Fails if any value is outside the numeric range |
| `cross_column_consistency` | `column`, `column_b`, `operator` | Fails if `column <op> column_b` is not universally true |
| `pii_mask_check` | `column`, `pattern` | Fails if any value matches the pattern (detects unmasked PII) |
| `no_whitespace` | `column` | Fails if any value has leading or trailing whitespace |
| `referential_check` | `column`, `lookup_query` | Fails if any value is not in the lookup query result set (DB engine required) |
| `custom_sql_assert` | `column`, `operator`, `min_value` | Runs a custom SQL query; fails if result is not a single `(1, 1)` true assertion |
| `outlier_zscore` | `column`, `threshold` | Fails if any value exceeds the absolute z-score threshold |
| `outlier_iqr` | `column`, `iqr_multiplier`, `fence_type` | Fails if any value falls outside the computed IQR fence |
| `outlier_grubbs` | `column`, `alpha` | Runs a single-outlier Grubbs test and fails when an outlier is detected |
| `distribution_ks_test` | `column`, `distribution`, `alpha` | Uses a Kolmogorov-Smirnov test to reject a configured reference distribution |
| `distribution_chi_square` | `column`, `bins`, `expected_frequencies`, `alpha` | Uses chi-square goodness-of-fit against expected bin frequencies |
| `distribution_anderson_darling` | `column`, `alpha` | Uses Anderson-Darling to reject normality |
| `hypothesis_test_proportion` | `column`, `condition`, `expected_proportion`, `alpha` | Fails if observed ratio of a target value differs significantly from the expected proportion |
| `anomaly_detection_sigma` | `column`, `threshold`, `window` | Fails if rolling sigma analysis detects anomalous spikes against prior observations |

The following special job types are supported in addition to the standard `reconciliation` type:

| Job Type | Required Params | Description |
|---|---|---|
| `freshness` | `timestamp_column`, `max_age_hours` | Checks that the most recent timestamp in the column is within `max_age_hours` of the run time |
| `profile` | (optional) `columns`, `drift_threshold_pct` | Computes column statistics and compares with the previous profile run to detect drift |
| `schema_snapshot` | `environment` | Captures column names and types; diffs against the previous snapshot |
| `cross_job_assertion` | `source_job`, `source_metric`, `target_job`, `target_metric`, `tolerance`, `tolerance_type` | Asserts that a metric from one job matches another within a tolerance |

## Testing

### CI quality gate

    # trigger a run via API, capture RUN_ID, then:
    python -m etl_framework.runner.cli --gate-run "$RUN_ID" --output json
    # exit codes: 0 passed, 1 failed, 2 cancelled, 3 error, 4 not found

For cheap per-PR shadow runs, launch with `run_settings: {"run_profile": "shadow", "shadow_sample_frac": 0.02}` — every reconciliation samples ~2% of rows (missing rows always kept). Nightly runs use the default `full` profile.

Run the suite in parallel: `python -m pytest tests/unit -n auto`. Most of the suite is parallel-safe and the pass count matches the serial run. A small number of route tests (`test_mismatch_search.py`, `test_selections_routes.py`) occasionally fail only under `-n auto` and only when run alongside the full suite (they pass standalone) — this is shared module-level/singleton state (e.g. `SessionLocal` monkeypatching, in-memory SQLite) racing across xdist workers, not a bug in the tests themselves. Known follow-up; if you hit it, re-run serially or scope `-n auto` to a subset of files.

### Isolated Transform Testing (TransformCase)

Reconciliation jobs test data *at rest* (source vs. target). `TransformCase` tests business logic *in isolation*: it runs a transform SQL statement against small, in-memory DuckDB fixture tables and reconciles the output against an expected DataFrame — no live database, no network, no fixtures beyond plain `pandas.DataFrame` objects.

```python
# tests/transforms/test_daily_revenue.py
import pandas as pd
from etl_framework.transform_testing.harness import TransformCase

TRANSFORM_SQL = """
    SELECT order_date, SUM(amount) FILTER (WHERE status <> 'CANCELLED') AS revenue
    FROM orders
    GROUP BY order_date
"""

def test_cancelled_orders_excluded_from_revenue():
    mismatches = TransformCase(
        transform_sql=TRANSFORM_SQL,
        inputs={"orders": pd.DataFrame({
            "order_date": ["2026-07-01", "2026-07-01"],
            "amount": [100.0, 50.0],
            "status": ["COMPLETE", "CANCELLED"],
        })},
        expected=pd.DataFrame({"order_date": ["2026-07-01"], "revenue": [100.0]}),
        key_columns=["order_date"],
    ).run()
    assert mismatches == []
```

`inputs` accepts one or more named tables (each a `DataFrame`) — pass multiple to test transforms that join across tables. `TransformCase` runs its diff through `DuckDBBackend`, which implements the same `ComparisonBackend` protocol and mismatch semantics as the production reconciliation backends, so a passing `TransformCase` test and a passing production job mean the same thing. See `tests/transforms/test_example_daily_revenue.py` for a complete example, and add new transform tests under `tests/transforms/`.

Run just the transform tests:

```powershell
python -m pytest tests/transforms -v
```

Run all tests:

```powershell
python -m pytest
```

Run unit tests:

```powershell
python -m pytest tests/unit/ -q
```

Run integration tests:

```powershell
python -m pytest tests/integration/ -q
```

Run the test suites in Docker:

```powershell
docker compose -f docker-compose.test.yml build test-py
npm run test:py:docker            # pytest -n auto, one worker per CPU
npm run test:e2e:docker
npm run test:py:postgres:docker
```

Each `npm run test:*:docker` removes its containers, volumes and network when it
finishes, even when tests fail, and releases the memory the Docker VM cached.
Playwright live-backend runs (`E2E_LIVE_BACKENDS=1`) do the same in
`tests/e2e/global-teardown.ts`, including the containers floci starts itself. Run
`npm run docker:cleanup` to do it by hand, or set `ATOM_KEEP_DOCKER=1` to keep
everything running for debugging.

The source is bind-mounted, so code changes need no rebuild. Rebuild after changing `requirements.txt` or `package-lock.json`. Tests known to fail in this environment are listed in `docs/superpowers/plans/2026-11-03-docker-test-baseline.md`.

Run the live SQL Server integration test with Docker Compose:

```powershell
docker compose -f docker-compose.integration.yml up -d sqlserver
$env:RUN_LIVE_SQLSERVER_TESTS = "1"
$env:LIVE_SQLSERVER_ODBC_DRIVER = "SQL Server"
python -m pytest tests/integration/test_sqlserver_live_reconciliation.py -q
docker compose -f docker-compose.integration.yml down -v
```

Run the SAP BO mock integration test with Docker Compose:

```powershell
docker compose -f docker-compose.integration.yml up -d --build sapbo
$env:RUN_LIVE_SAPBO_TESTS = "1"
python -m pytest tests/integration/test_sapbo_mock_container.py -q
docker compose -f docker-compose.integration.yml down -v
```

The `sapbo` service is a local HTTPS mock of the SAP BO RESTful Web Services endpoints used by this project. It is not a SAP BusinessObjects distribution. Use `https://127.0.0.1:18443` with username `administrator`, password `Password1`, and SSL verification disabled for the mock's self-signed certificate.

`docker-compose.integration.yml` also has `minio` (S3-compatible object storage, for live multi-file S3 coverage — API at `http://127.0.0.1:29000`, credentials `minioadmin`/`minioadmin`) and `sftp` (`atmoz/sftp`, for live multi-file SFTP coverage — `127.0.0.1:12222`, user `e2euser`/password `e2epass`, chrooted to `/upload`) services, covered by the same `E2E_LIVE_BACKENDS=1` flag and `up -d --wait` / `down -v` lifecycle as `sqlserver`/`sapbo` above — see `tests/e2e/17b-multi-file-live-remote.spec.ts` below.

`docker-compose.integration.yml` also runs `floci` ([floci-io/floci](https://github.com/floci-io/floci) — a free, MIT-licensed local AWS emulator; API at `http://127.0.0.1:4566`, no auth token required) for live AWS Glue Catalog and Athena coverage. It replaced `localstack/localstack:3`, whose Community edition doesn't implement the Glue or Athena APIs at all without a paid Pro token — floci implements both for real, so `tests/e2e/global-setup.ts` seeds real Glue Catalog tables (a matching pair and several deliberately mismatched ones) and the live specs assert against genuine query/compare results instead of mocks.

### End-to-end (Playwright) tests

```powershell
npx playwright test                      # full UI suite against a throwaway DB, including mocked AWS Glue/Athena UI coverage without E2E_LIVE_BACKENDS
$env:E2E_LIVE_BACKENDS = "1"; npx playwright test  # also covers live SAP BO / SQL Server / S3 (MinIO) / AWS Glue+Athena (floci) / SFTP paths (requires Docker + ODBC Driver 17 for SQL Server; boto3/paramiko installed via requirements.txt)
npx playwright show-report               # view the last HTML report
```

For the live AWS S3 tab flow against MinIO:

```powershell
$env:E2E_LIVE_BACKENDS = "1"; npx playwright test tests/e2e/18-aws-s3-tab-live.spec.ts
```

For the live AWS Glue Catalog and Athena tab flows against floci:

```powershell
$env:E2E_LIVE_BACKENDS = "1"; npx playwright test tests/e2e/19-aws-glue-tab-live.spec.ts tests/e2e/20-aws-athena-tab-live.spec.ts
```

For the live cross-cloud (AWS + GCP + Airflow 3) acceptance spec:

```powershell
$env:E2E_LIVE_BACKENDS = "1"; $env:COMPOSE_PROJECT_NAME = "atom"; npx playwright test tests/e2e/66-cross-cloud-live.spec.ts
```

If your machine only has ODBC Driver 18 installed, add `$env:LIVE_SQLSERVER_ODBC_DRIVER = "ODBC Driver 18 for SQL Server"` before the command.

`tests/e2e/17b-multi-file-live-remote.spec.ts` (gated behind `E2E_LIVE_BACKENDS=1`, same convention as `05-adapters.spec.ts`) creates a real `multi_file` job through the job editor UI with one side pointed at the live `minio`/`sftp` container, runs **Preview Mapping** against it for real (Phase 8's preview-only credential fields), saves the job, then triggers a real run — resolving `credentials_ref` against a `SavedConfig`'s `config_data.file_source_credentials` (the same mechanism a real production S3/SFTP job uses) — and asserts the run reaches the same deterministic `FAILED` (region=east passes, region=west doesn't) outcome every other multi-file test in this repo relies on.

Run property-based tests (requires `hypothesis`):

```powershell
python -m pytest tests/property/ -q
```

Run cancellation and pytest-runner tests:

```powershell
# Unit: repository cancel methods, cancel endpoint (9 tests)
python -m pytest tests/unit/test_run_cancel.py -q

# Unit: PytestRunExecutor output parsing and cancel (10 tests)
python -m pytest tests/unit/test_pytest_runner.py -q

# Integration: two-thread cancel flow (1 test)
python -m pytest tests/integration/test_cancel_flow.py -q
```

Run focused tests:

```powershell
python -m pytest tests/unit/test_compare_api.py -q
python -m pytest tests/unit/test_dq_engine.py -q
python -m pytest tests/unit/test_dag_retry_trends.py -q
python -m pytest tests/unit/test_p2_features.py -q
python -m pytest tests/unit/test_lineage.py -q
python -m pytest tests/unit/test_audit.py -q
python -m pytest tests/unit/test_dbt_artifact_parser.py -q
python -m pytest tests/unit/test_api.py -q
python -m pytest tests/unit/test_new_schemas.py -q
python -m pytest tests/unit/test_runs_extensions.py -q
python -m pytest tests/integration/test_api_frontend_smoke.py -q
```

Data Contracts test suite:

```powershell
# Unit: ContractRepository CRUD + breach lifecycle (20 tests)
python -m pytest tests/unit/test_contracts.py -q

# Unit: contract webhook event types (4 tests, extends test_notifier.py)
python -m pytest tests/unit/test_notifier.py -q

# Unit: ContractBreachChecker + RunExecutor wiring (3 tests, extends test_run_executor.py)
python -m pytest tests/unit/test_run_executor.py -q

# Integration: CRUD lifecycle, breach lifecycle, version bump (3 tests)
python -m pytest tests/integration/test_contracts_integration.py -q

# Property-based: breach math invariants via Hypothesis (5 tests)
python -m pytest tests/property/test_contracts_property.py -q
```

Check JavaScript syntax:

```powershell
node --check frontend/app.js
```

Compile a Python module:

```powershell
python -m py_compile api/routes/runs.py
```

Coverage example:

```powershell
python -m pytest --cov=etl_framework --cov=api --cov-report=term-missing
```

## Operations

### Logs

Main log:

```text
logs/etl_framework.log
```

This file contains both the application's own logging (`etl_framework.*` loggers) and uvicorn's logging (`uvicorn`, `uvicorn.error`, `uvicorn.access`) — unhandled exceptions, request errors, and startup/shutdown/reload messages all land here regardless of how the server is launched. View it in-app via the **Logs** tab (see [Global Logs Tab](#global-logs-tab)), or tail it directly on disk.

### Metrics

```text
logs/metrics_<run_id>.json
```

### Reports

```text
reports/report_<run_id>.html
```

### Backup

For SQLite deployments, back up:

```text
etl_framework.db
logs/
reports/
```

### Upgrades

Recommended upgrade flow:

1. Stop the service.
2. Back up `etl_framework.db`, `logs/`, and `reports/`.
3. Pull or deploy the new code.
4. Activate the virtual environment.
5. Run `pip install -e .` or your deployment install command.
6. Start the service.
7. Open `/api/health`.
8. Run a small smoke reconciliation.

## Troubleshooting

### Port Already In Use

```powershell
Get-NetTCPConnection -LocalPort 8000 -State Listen
python -m uvicorn api.main:app --port 8004 --reload
```

### 401 Unauthorized

- No token created yet, token revoked, or token expired.
- Open the Security section in the Config tab, create a new token, and paste it into **Use existing token**.
- Tokens are stored in `sessionStorage` — re-entering is required after closing the browser tab.
- For API clients, pass `Authorization: Bearer etl_<token>` on every request (except `/api/health`).
- See [docs/auth.md](docs/auth.md) for bootstrap and token management reference.

### Metrics Not Found

- The run did not complete.
- `metrics_enabled` was false.
- The metrics file was deleted.

### Report Not Found Or Empty

Confirm the run exists:

```powershell
Invoke-RestMethod -Headers $h http://127.0.0.1:8000/api/runs/<run_id>
```

### Schema Mismatch Error

Change `schema_mismatch_policy` to `warn`, exclude the column, or fix the target schema.

### Polars Backend Error

```powershell
pip install -e .
```

### pyodbc Or SQL Server Driver Error

Install Microsoft ODBC Driver for SQL Server and ensure `db_driver` exactly matches the installed driver name.

### Runs Stuck In PENDING

Background execution happens in the API process. If the process exits mid-run, status can remain `PENDING` or `RUNNING`. Restart the server and trigger a new run.

### UI Does Not Load (On-Premises / Air-Gap Networks)

The API works but the browser shows a blank or unstyled page when deployed behind a corporate firewall that blocks internet access. This happens when an older deployment still references CDN URLs.

Check your `frontend/index.html` — the `<head>` should contain only local paths:

```html
<link rel="stylesheet" href="vendor/tailwind.css" />
<script defer src="vendor/alpine.min.js"></script>
<script src="vendor/chart.umd.min.js"></script>
<link rel="stylesheet" href="styles.css" />
```

If it still has `https://cdn.tailwindcss.com`, `cdn.jsdelivr.net`, or `fonts.googleapis.com` references, pull the latest code — the vendor files have been committed and CDN references removed. See [On-Premises Deployment](#on-premises-deployment) for the full checklist.

### Static UI Not Updating

Hard-refresh the browser or open dev tools and disable cache.

### Where To Look First When Something Breaks

Open the **Logs** tab — it shows the live, server-wide log (including uvicorn tracebacks and request errors), auto-refreshing every 5 seconds, with search and level filtering. See [Global Logs Tab](#global-logs-tab). No need to shell into the server or tail `logs/etl_framework.log` by hand unless the UI itself is unreachable.

## Minimal First Run

1. Complete [bootstrap](#authentication) to create and activate a token.
2. Open **Launch** — keep `use_live_connections` off for a local simulation run.
3. Select one or more seed jobs and click **Run Tests**.
4. Open **Monitor** to watch progress.
5. Open **History** for per-test results and mismatch details.
6. Open **Reports** for the HTML report, metrics dashboard, and searchable logs.
7. Open **Compare** to diff two runs or compare BO report sources.
