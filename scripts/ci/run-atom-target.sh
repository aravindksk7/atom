#!/usr/bin/env bash
# Launch an Atom Job Selection or Execution Sequence from GitLab CI via the
# `atom` CLI, gate the pipeline on its result, write a JUnit report for
# GitLab's test tab, and keep a per-target status block in README.md current.
#
# Usage: run-atom-target.sh <selection|sequence> <id_or_name> [environment] [target_env]
#
# Required:  ATOM_API_URL, ATOM_API_TOKEN (an Atom CI Trigger token)
# Optional:
#   ATOM_GITLAB_TOKEN           GitLab project access token (api + write_repository
#                               scopes, Developer role; Maintainer if the branch is
#                               protected). Turns on the commit status, the sticky MR
#                               comment, and pushes the README update. GitLab's own
#                               CI_JOB_TOKEN can do none of the first two.
#   ATOM_JUNIT_OUT              JUnit path (default atom-junit.xml; "" turns it off)
#   ATOM_README_UPDATE          "false" skips the README update
#   ATOM_README_PUSH_ATTEMPTS   default 6; push retries when parallel jobs race
#   ATOM_COMMIT_STATUS          "false" skips the commit status (use on allow_failure jobs)
#   ATOM_POLL_TIMEOUT_SECONDS   default 1800
#   ATOM_POLL_INTERVAL_SECONDS  default 10
#
# The README update runs on branch pipelines only (never tags or MR pipelines)
# and needs either ATOM_GITLAB_TOKEN or the project setting
# Settings > CI/CD > Job token permissions > "Allow Git push requests to the
# repository". Without either it warns and carries on: the pipeline verdict is
# always atom's own exit code (docs/cli.md), nothing else.
set -euo pipefail

TARGET_TYPE="${1:?Usage: run-atom-target.sh <selection|sequence> <id_or_name> [environment] [target_env]}"
TARGET="${2:?Usage: run-atom-target.sh <selection|sequence> <id_or_name> [environment] [target_env]}"
ENVIRONMENT="${3:-prod}"
# Optional: only Execution Sequences fall back to a stored default (SequenceDefaults.
# target_env) when this is omitted -- a Job Selection has no such stored default, so
# any job whose type isn't single-environment (api/services/job_env_validation.py's
# SINGLE_ENV_JOB_TYPES) needs this passed explicitly or its launch 422s.
TARGET_ENV="${4:-}"
JUNIT_OUT="${ATOM_JUNIT_OUT-atom-junit.xml}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

: "${ATOM_API_URL:?ATOM_API_URL must be set}"
: "${ATOM_API_TOKEN:?ATOM_API_TOKEN must be set}"

echo "Launching ${TARGET_TYPE} ${TARGET} against ${ENVIRONMENT} via atom CLI..."

# Tell GitLab a run is starting. Best effort: post-gitlab-status.sh handles all
# of its own errors and always exits 0, so this cannot affect the pipeline.
bash "${script_dir}/post-gitlab-status.sh" pending "${TARGET_TYPE}" "${TARGET}" \
  "Running via Atom..."

stdout_file=$(mktemp)
summary_file=$(mktemp)
trap 'rm -f "${stdout_file}" "${summary_file}"' EXIT

junit_args=()
if [ -n "${JUNIT_OUT}" ]; then
  junit_args=(--junit-out "${JUNIT_OUT}")
fi

set +e
# --output is a top-level `atom` option (etl_framework/cli/app.py's @app.callback()),
# not an option of the `run` subcommand -- it must precede `run`, not trail it.
atom --output json run "${TARGET}" --target-type "${TARGET_TYPE}" --source-env "${ENVIRONMENT}" \
  --target-env "${TARGET_ENV}" \
  --ci-commit-sha "${CI_COMMIT_SHA:-unknown}" \
  --ci-pipeline-url "${CI_PIPELINE_URL:-}" \
  --ci-ref "${CI_COMMIT_REF_NAME:-unknown}" \
  --timeout "${ATOM_POLL_TIMEOUT_SECONDS:-1800}" \
  --poll-interval "${ATOM_POLL_INTERVAL_SECONDS:-10}" \
  ${junit_args[@]+"${junit_args[@]}"} \
  > "${stdout_file}"
gate_code=$?
set -e

cat "${stdout_file}"
echo
# --output json prints a JSON object on the happy/failed/error/cancelled paths,
# but a bare run_id line (no JSON) on timeout -- WaitTimeoutError in
# etl_framework/cli/app.py prints it unconditionally, ignoring --output. Handle
# both: try JSON first, fall back to the raw first line. Read from stdin: on
# Git-for-Windows bash, mktemp paths are POSIX paths native python can't open.
run_id=$(python3 -c '
import json, sys
content = sys.stdin.read().strip()
try:
    print(json.loads(content).get("run_id", ""))
except Exception:
    print(content.splitlines()[0] if content else "")
' < "${stdout_file}" 2>/dev/null || true)

# --- README status block ------------------------------------------------------
# Each target owns its own keyed block (splice_readme.py), and a rejected push is
# retried by re-applying that block onto the branch's new tip in a throwaway
# worktree -- never by rebasing, because every job edits README.md and a rebase
# of one job's commit onto another's conflicts every time. The job's own
# checkout is never touched.
update_readme() {
  if [ "${ATOM_README_UPDATE:-true}" = "false" ]; then
    echo "README update disabled (ATOM_README_UPDATE=false)."
    return 0
  fi
  if [ -z "${CI_COMMIT_BRANCH:-}" ]; then
    echo "Not a branch pipeline (tag or merge request); skipping README update."
    return 0
  fi
  if [ ! -f README.md ]; then
    echo "warning: no README.md in the repository root; skipping README update" >&2
    return 0
  fi
  if ! command -v git >/dev/null 2>&1; then
    echo "warning: git is not installed in this job image; skipping README update" >&2
    return 0
  fi

  # A runner that reuses its build directory may still hold a half-finished
  # rebase from an older version of this script. It blocks every later push.
  rm -rf .git/rebase-merge .git/rebase-apply 2>/dev/null || true

  local remote="origin"
  if [ -n "${ATOM_GITLAB_TOKEN:-}" ] && [ -n "${CI_SERVER_URL:-}" ] && [ -n "${CI_PROJECT_PATH:-}" ]; then
    # Credential-free URL plus an auth header supplied through the environment,
    # so the token is in neither argv nor any URL git might print.
    # GIT_CONFIG_PARAMETERS is what `git -c` itself uses, read by every git
    # version; GIT_CONFIG_COUNT/KEY/VALUE needs git 2.31+ and older git silently
    # ignores it (then fetch/push go out unauthenticated). base64 output has no
    # single quote, so the quoting below is safe.
    remote="${CI_SERVER_URL}/${CI_PROJECT_PATH}.git"
    local auth_header
    auth_header="Authorization: Basic $(printf 'oauth2:%s' "${ATOM_GITLAB_TOKEN}" | base64 | tr -d '\n')"
    GIT_CONFIG_PARAMETERS="${GIT_CONFIG_PARAMETERS:+${GIT_CONFIG_PARAMETERS} }'http.extraHeader=${auth_header}'"
    export GIT_CONFIG_PARAMETERS
  fi

  local key="${TARGET_TYPE}/${TARGET}"
  local wt attempt attempts="${ATOM_README_PUSH_ATTEMPTS:-6}"
  wt=$(mktemp -d)
  for attempt in $(seq 1 "${attempts}"); do
    if ! git fetch -q "${remote}" "refs/heads/${CI_COMMIT_BRANCH}" 2>/dev/null; then
      echo "warning: could not fetch ${CI_COMMIT_BRANCH}; skipping README update" >&2
      break
    fi
    git worktree remove --force "${wt}" >/dev/null 2>&1 || rm -rf "${wt}"
    # Checked explicitly: this function runs under `|| warn`, where bash ignores
    # `set -e`, so an unchecked failure would carry on and log something false.
    if ! git worktree add -q --detach "${wt}" FETCH_HEAD; then
      echo "warning: could not check out ${CI_COMMIT_BRANCH} into a worktree; skipping README update" >&2
      break
    fi
    if ! python3 "${script_dir}/splice_readme.py" "${wt}/README.md" "${summary_file}" "${key}"; then
      echo "warning: README.md has no ATOM:JOB-STATUS markers; skipping README update" >&2
      break
    fi
    if git -C "${wt}" diff --quiet -- README.md; then
      echo "README already up to date; nothing to commit."
      break
    fi
    if ! git -C "${wt}" -c user.email="atom-ci-bot@localhost" -c user.name="atom-ci-bot" \
        commit -q -m "chore: update ${TARGET_TYPE} status for run ${run_id} [skip ci]" -- README.md; then
      echo "warning: could not commit the README update; skipping it" >&2
      break
    fi
    # "[skip ci]" in the message keeps GitLab from starting a pipeline for this push
    # (a token push otherwise would); no -o ci.skip, which plain git remotes reject.
    if git -C "${wt}" push -q "${remote}" "HEAD:refs/heads/${CI_COMMIT_BRANCH}"; then
      echo "README status block for ${key} pushed to ${CI_COMMIT_BRANCH}."
      break
    fi
    if [ "${attempt}" -ge "${attempts}" ]; then
      echo "warning: README push failed after ${attempt} attempts; continuing (pipeline result unaffected)." \
           "Set ATOM_GITLAB_TOKEN, or allow job-token pushes under Settings > CI/CD > Job token permissions." >&2
      break
    fi
    echo "push rejected (attempt ${attempt}); re-applying onto the latest ${CI_COMMIT_BRANCH}..." >&2
    sleep $(( (RANDOM % 5) + attempt ))
  done
  git worktree remove --force "${wt}" >/dev/null 2>&1 || rm -rf "${wt}"
  git worktree prune >/dev/null 2>&1 || true
}

have_summary=false
if [ -n "${run_id}" ]; then
  echo "Run ${run_id} finished. Fetching markdown summary..."
  if curl -sf "${ATOM_API_URL}/api/runs/${run_id}/markdown-summary" \
      -H "Authorization: Bearer ${ATOM_API_TOKEN}" -o "${summary_file}"; then
    have_summary=true
    # Best effort: a README problem must never change the gate code.
    ( update_readme ) || echo "warning: README update failed; continuing (pipeline result unaffected)" >&2
  else
    echo "warning: could not fetch markdown summary for run ${run_id}; skipping README update" >&2
  fi
else
  echo "warning: no run_id captured (launch likely failed before a run was created); skipping README update" >&2
fi

# Map the CLI's gate code (docs/cli.md) onto GitLab's Commit Status vocabulary.
# GitLab has no error/not-found/timeout state, so everything that isn't a clean
# pass or a cancel reads as failed.
case "${gate_code}" in
  0) gitlab_state=success ;;
  2) gitlab_state=canceled ;;
  *) gitlab_state=failed ;;
esac
# --output json prints counts on the normal paths but a bare run id on timeout,
# so fall back to the state itself when the payload isn't JSON.
description=$(python3 -c '
import json, sys
data = json.load(sys.stdin)
print("{} passed, {} failed, {} error".format(
    data.get("passed") or 0, data.get("failed") or 0, data.get("error") or 0))
' < "${stdout_file}" 2>/dev/null) || description="${gitlab_state}"
note_file=""
if [ "${have_summary}" = true ]; then
  note_file="${summary_file}"
fi
bash "${script_dir}/post-gitlab-status.sh" "${gitlab_state}" "${TARGET_TYPE}" "${TARGET}" \
  "${description}" ${note_file:+"${note_file}"}

exit "${gate_code}"
