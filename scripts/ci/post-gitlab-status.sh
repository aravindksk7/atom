#!/usr/bin/env bash
# Post GitLab-native CI signals for an Atom run: a Commit Status on the
# pipeline's SHA and, on merge-request pipelines, one sticky MR comment.
#
# Usage: post-gitlab-status.sh <state> <target_type> <target> <description> [note_body_file]
#   state       pending|success|failed|canceled  (GitLab's vocabulary, computed by the caller)
#   target_type selection|sequence
#   target      the selection/sequence id or name passed to `atom run`
#   description short text for GitLab's UI, e.g. "3 passed, 1 failed, 0 error"
#
# Needs ATOM_GITLAB_TOKEN: a project (or group) access token with the `api`
# scope and at least the Developer role, stored as a masked CI/CD variable.
# GitLab's built-in CI_JOB_TOKEN cannot do this -- GitLab only lets a job token
# *read* MR notes and gives it no access to the commit-status API at all, so
# every POST with it is a 401. Without ATOM_GITLAB_TOKEN this script prints one
# warning and does nothing.
#
# Best effort by design: every failure warns to stderr and this script always
# exits 0. GitLab counts a commit status in the pipeline it belongs to, though:
# a "failed" atom/... status turns the pipeline red even when the job itself has
# allow_failure: true. Set ATOM_COMMIT_STATUS=false on such non-blocking jobs to
# skip the status (the MR comment still posts).
#
# The token is never echoed: no `set -x`, no `curl -v`, and it reaches curl via
# a header file rather than argv; errors print only the HTTP status and
# GitLab's own response body.
set -uo pipefail

STATE="${1:?Usage: post-gitlab-status.sh <state> <target_type> <target> <description> [note_body_file]}"
TARGET_TYPE="${2:?Usage: post-gitlab-status.sh <state> <target_type> <target> <description> [note_body_file]}"
TARGET="${3:?Usage: post-gitlab-status.sh <state> <target_type> <target> <description> [note_body_file]}"
DESCRIPTION="${4:-}"
NOTE_BODY_FILE="${5:-}"

# Not a GitLab job (or a misconfigured one): skip entirely. Additive feature --
# never a reason to break a pipeline.
if [ -z "${CI_API_V4_URL:-}" ] || [ -z "${CI_PROJECT_ID:-}" ] \
   || [ -z "${CI_COMMIT_SHA:-}" ]; then
  echo "warning: GitLab CI environment not detected; skipping GitLab status/comment" >&2
  exit 0
fi
if [ -z "${ATOM_GITLAB_TOKEN:-}" ]; then
  echo "warning: ATOM_GITLAB_TOKEN is not set; skipping GitLab commit status and MR comment" \
       "(add a masked CI/CD variable holding a project access token with the api scope" \
       "and at least the Developer role to turn them on)" >&2
  exit 0
fi

api="${CI_API_V4_URL}/projects/${CI_PROJECT_ID}"
# Namespaced per target so a selection and a sequence on the same commit don't
# overwrite each other's status.
slug=$(printf '%s' "${TARGET}" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9._-' '-' \
       | sed 's/--*/-/g; s/^-//; s/-$//')
response=$(mktemp)
payload=$(mktemp)
auth=$(mktemp)
trap 'rm -f "${response}" "${payload}" "${auth}"' EXIT
# curl -H @file keeps the token out of the process list and out of argv.
printf 'PRIVATE-TOKEN: %s\n' "${ATOM_GITLAB_TOKEN}" > "${auth}"

if [ "${ATOM_COMMIT_STATUS:-true}" = "false" ]; then
  echo "Commit status disabled (ATOM_COMMIT_STATUS=false)."
else
  # pipeline_id pins the status to this job's pipeline rather than the newest one
  # on the SHA (a branch and an MR pipeline can share it).
  http=$(curl -sS -o "${response}" -w '%{http_code}' -X POST \
    "${api}/statuses/${CI_COMMIT_SHA}" \
    -H "@${auth}" \
    --data-urlencode "state=${STATE}" \
    --data-urlencode "context=atom/${TARGET_TYPE}/${slug}" \
    --data-urlencode "target_url=${ATOM_API_URL:-}" \
    --data-urlencode "description=${DESCRIPTION}" \
    ${CI_PIPELINE_ID:+--data-urlencode "pipeline_id=${CI_PIPELINE_ID}"} 2>/dev/null) || http=000
  case "${http}" in
    2*) ;;
    *) echo "warning: commit status POST failed (HTTP ${http}): $(head -c 500 "${response}")" >&2 ;;
  esac
fi

# --- Sticky MR comment ------------------------------------------------------
# Nothing to post, or not a merge-request pipeline (GitLab only sets
# CI_MERGE_REQUEST_IID on MR pipelines) -- skip silently, this is the common
# case for a branch push and is not a problem.
[ -n "${NOTE_BODY_FILE}" ] && [ -s "${NOTE_BODY_FILE}" ] || exit 0
[ -n "${CI_MERGE_REQUEST_IID:-}" ] || exit 0

# Invisible in rendered markdown, same convention as README's ATOM:JOB-STATUS.
marker="<!-- ATOM:CI-COMMENT:${TARGET_TYPE}:${TARGET} -->"
notes_url="${api}/merge_requests/${CI_MERGE_REQUEST_IID}/notes"

http=$(curl -sS -o "${response}" -w '%{http_code}' -G "${notes_url}" \
  -H "@${auth}" \
  --data-urlencode "per_page=100" 2>/dev/null) || http=000
case "${http}" in
  2*) ;;
  *) echo "warning: MR notes list failed (HTTP ${http}); skipping MR comment" >&2; exit 0 ;;
esac

# Parsed from stdin, not from a path: on Git-for-Windows bash's mktemp returns a
# POSIX path that native Windows python3 cannot open.
note_id=$(python3 -c '
import json, sys
marker = sys.argv[1]
try:
    notes = json.load(sys.stdin)
except Exception:
    notes = []
for note in notes if isinstance(notes, list) else []:
    if marker in (note.get("body") or ""):
        print(note.get("id"))
        break
' "${marker}" < "${response}" 2>/dev/null) || note_id=""

{ printf '%s\n\n' "${marker}"; cat "${NOTE_BODY_FILE}"; } > "${payload}"

# body@<file> keeps a multi-KB markdown summary out of the shell entirely: no
# escaping of newlines/quotes/backticks, and no ARG_MAX limit.
if [ -n "${note_id}" ]; then
  http=$(curl -sS -o "${response}" -w '%{http_code}' -X PUT "${notes_url}/${note_id}" \
    -H "@${auth}" \
    --data-urlencode "body@${payload}" 2>/dev/null) || http=000
else
  http=$(curl -sS -o "${response}" -w '%{http_code}' -X POST "${notes_url}" \
    -H "@${auth}" \
    --data-urlencode "body@${payload}" 2>/dev/null) || http=000
fi
case "${http}" in
  2*) ;;
  *) echo "warning: MR comment upsert failed (HTTP ${http}): $(head -c 500 "${response}")" >&2 ;;
esac

exit 0
