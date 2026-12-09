# atom - CI/CD command line client

Thin HTTP client for the Atom API. Install with `pip install -e .` (or the
published package); the `atom` entry point is registered via `[project.scripts]`.

## Configuration

| Option | Env var | Purpose |
|---|---|---|
| `--api-url` | `ATOM_API_URL` | Base URL of the Atom API (required) |
| `--token` | `ATOM_API_TOKEN` | Bearer token |
| `--output text|json` | - | Human vs machine output |

## Commands

### atom run TARGET

Launch a Job Selection or Execution Sequence (by numeric id or exact name), poll
until it finishes, write artifacts, and exit with the gate code.

```bash
atom run "Nightly Regression" --target-type selection --source-env dev --target-env qa \
    --junit-out atom-junit.xml --json-out atom-run.json \
    --ci-commit-sha "$CI_COMMIT_SHA" --ci-pipeline-url "$CI_PIPELINE_URL" \
    --ci-ref "$CI_COMMIT_REF_NAME"
```

Options: `--target-type selection|sequence` (default `selection`, so existing
calls with no flag are unchanged), `--source-env` (required), `--target-env`
(default empty), `--timeout` (default 3600s), `--poll-interval` (default 10s),
`--no-wait` (launch, print run id, exit 0), `--junit-out`, `--json-out`, and
`--html-out`.

In a terminal, `atom run` shows live colored job bars. With `CI` set, or when
output is piped, it prints plain status lines instead. At the end it prints each
job's runtime and the run's start, end, elapsed and held time, all in UTC. The
display never changes the exit code: the gate result comes from the run status
alone. A run that ends `BLOCKED` stops the wait and exits 1.

With `--output json`, the final document also carries `started_at`,
`completed_at`, `elapsed_seconds`, `held_seconds` and `active_seconds` (each
`null` if the timing could not be fetched).

### atom timing RUN_ID

Start, end, elapsed and held time, and each job's runtime for a run, from
`GET /api/runs/{run_id}/timing`.

### atom sequence-runs SEQUENCE [--limit 20]

Start, end and elapsed time for each run of a sequence (id or exact name), newest
first, from `GET /api/sequences/{id}/runs`. `--limit` accepts 1-200.

### atom report RUN_ID

```bash
atom report run-abc123 --format junit --out junit.xml
```

`--format junit|json|csv|html` (default json). `--out` writes to a file
(required for html).

### atom selections / atom runs

Discovery listings. `atom runs --limit N` caps the list (default 20).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Run passed / command succeeded |
| 1 | Run failed or blocked |
| 2 | Run cancelled |
| 3 | Run error |
| 4 | Selection or run not found |
| 5 | Auth or connection failure (after retries) |
| 6 | Timed out waiting for completion (run id printed to stdout) |

## GitLab CI example

There is no PyPI package: a CI job downloads the CLI and the GitLab wrapper scripts from
your Atom server as a kit (`GET /api/ci/kit.tar.gz`, allowed for CI Trigger tokens) and
installs it with `sh .atom-ci/install.sh`, which also adds git and curl when the image
lacks them. The kit always matches the server it came from.

```yaml
atom-tests:
  stage: test
  image: python:3.12-slim
  before_script:
    - |
      python3 - <<'PY'
      import io, os, tarfile, urllib.request
      req = urllib.request.Request(os.environ["ATOM_API_URL"].rstrip("/") + "/api/ci/kit.tar.gz",
                                   headers={"Authorization": "Bearer " + os.environ["ATOM_API_TOKEN"]})
      tarfile.open(fileobj=io.BytesIO(urllib.request.urlopen(req).read())).extractall(filter="data")
      PY
    - sh .atom-ci/install.sh
  script:
    - atom run "Nightly Regression" --target-type selection --source-env dev --target-env qa \
        --ci-commit-sha "$CI_COMMIT_SHA" \
        --ci-pipeline-url "$CI_PIPELINE_URL" \
        --ci-ref "$CI_COMMIT_REF_NAME" \
        --junit-out atom-junit.xml
  artifacts:
    when: always
    reports:
      junit: atom-junit.xml
```

With `curl` available the download is one line:
`curl -sfL -H "Authorization: Bearer $ATOM_API_TOKEN" "$ATOM_API_URL/api/ci/kit.tar.gz" | tar xz`.

To also get the GitLab-native signals below and the README status block, replace the
`atom run` line with the kit's wrapper:
`bash .atom-ci/scripts/ci/run-atom-target.sh <selection|sequence> <id_or_name> [environment]
[target_env]` — e.g. `run-atom-target.sh selection "Nightly Regression" dev qa`. It wraps
the same CLI, writes `atom-junit.xml` too (`ATOM_JUNIT_OUT` changes the path, an empty
value turns it off) and exits with the same code. `target_env` is only needed for a
target containing a dual-env job type (e.g. `reconciliation`). The Launch tab's /
Sequences tab's **CI/CD** button generates this form for either target type.

## GitLab-native signals

GitLab's built-in `CI_JOB_TOKEN` may not post commit statuses or MR comments, so the
wrapper uses `ATOM_GITLAB_TOKEN`: a project access token with the `api` and
`write_repository` scopes and the Developer role (Maintainer to push to a protected
branch), stored as a masked CI/CD variable. With it set:

- **Commit status** on `$CI_COMMIT_SHA`, posted as `pending` before the run and
  `success` / `failed` / `canceled` after it, with a description like
  `3 passed, 1 failed, 0 error`. The status context is namespaced per target
  (`atom/selection/nightly-regression`, `atom/sequence/17`), so several
  selections or sequences on the same commit don't overwrite each other.
- **Merge-request comment**, on merge-request pipelines only: one sticky comment
  per target carrying the run's markdown summary, updated in place on each push
  instead of accumulating.
- **README block**, on branch pipelines only: each target's summary goes between
  `<!-- ATOM:JOB-STATUS:<type>/<slug>:START -->` / `:END -->` markers, created inside
  the README's `<!-- ATOM:JOB-STATUS:START -->` / `END` pair, and pushed with
  `[skip ci]`, so no pipeline starts for it. A rejected push is re-applied onto the newest branch
  tip (never rebased), so concurrent jobs don't conflict. Without `ATOM_GITLAB_TOKEN`
  the push uses the job token, which needs **Settings → CI/CD → Job token
  permissions → Allow Git push requests to the repository**. `ATOM_README_UPDATE=false`
  turns it off; `ATOM_README_PUSH_ATTEMPTS` (default 6) sets how often a rejected push
  is retried.
- A `failed` commit status turns the pipeline red even when the job has
  `allow_failure: true`, because GitLab counts external statuses in the pipeline. Set
  `ATOM_COMMIT_STATUS=false` on non-blocking jobs to skip the status.

All of these are best effort. Without `ATOM_GITLAB_TOKEN` the job logs one warning and
skips the status and comment; if the GitLab API is unreachable or the token lacks
permission, the script warns on stderr and continues — the pipeline's pass/fail verdict
always comes from `atom run`'s exit code alone.

The commit status links back to `$ATOM_API_URL` (Atom's UI root) rather than the
individual run, because there is no per-run deep-link route in the frontend yet.
