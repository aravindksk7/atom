#!/usr/bin/env python3
"""Live test of Atom's GitLab CI/CD integration against real GitLab CE.

Starts docker-compose.gitlab-live.yml (GitLab CE, GitLab Runner, Atom and every
system an Atom job type talks to: Postgres, SFTP, floci for S3/Glue/Athena,
Airflow, the SAP BO / SAP DS mocks and an Automic + REST mock), seeds one Atom
job and selection per job type (job_catalog.py), creates a GitLab project and
runs real pipelines. Each job type runs through the Launch tab's generated
snippet (CI kit download, clean python image), and the harness asserts what
landed in GitLab and in Atom -- not just the job result, because every
GitLab-signal path in the scripts is best effort and fails soft.

Phases:
  1. push pipeline without ATOM_GITLAB_TOKEN (what a new user gets): gates,
     exit codes, JUnit, clear skip warnings, nothing pushed
  2. ATOM_GITLAB_TOKEN set: every job type through GitLab, Atom verdicts,
     commit statuses, all README blocks landing from concurrent jobs
  3. merge-request pipeline, twice (sticky comment create + update)

Usage:
  python tests/gitlab_live/run_gitlab_live.py [--keep] [--no-up]

--keep leaves containers running for debugging; --no-up reuses a running stack.
Results: reports/gitlab-live/result.json plus a matrix on stdout. Exit 0 only if
every check passed. python tests/gitlab_live/job_catalog.py runs the job-type
catalogue straight through the API (no GitLab) against a running stack.

Standard library only, so it runs from any Python 3.10+.
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import job_catalog  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
COMPOSE = ["docker", "compose", "-f", str(REPO / "docker-compose.gitlab-live.yml")]
GITLAB = "http://localhost:18929"
ATOM = "http://localhost:18930"
GITLAB_CT = "atom-gitlab-live-gitlab"
RUNNER_CT = "atom-gitlab-live-runner"
NETWORK = "atom-gitlab-live"
JOB_IMAGE = "atom-gitlab-live:local"
PROJECT = "atom-ci-live"
RESULT_DIR = REPO / "reports" / "gitlab-live"

PASS_SEL = "GL Live Pass"
FAIL_SEL = "GL Live Fail"
SEQ = "gl-live-seq"
SLOW_SEQ = "gl-live-slow-seq"

checks: list[dict] = []


def log(msg: str) -> None:
    print(f"[gitlab-live] {msg}", flush=True)


def check(feature: str, name: str, ok: bool, detail: str = "") -> bool:
    checks.append({"feature": feature, "check": name, "pass": bool(ok), "detail": detail})
    log(f"{'PASS' if ok else 'FAIL'}  {feature} :: {name}{'  -- ' + detail if detail else ''}")
    return ok


# --------------------------------------------------------------------------- http

def http(method: str, url: str, *, headers: dict | None = None, body=None,
         form: dict | None = None, timeout: float = 30) -> tuple[int, object]:
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    text = raw.decode("utf-8", "replace")
    try:
        return status, json.loads(text) if text else None
    except ValueError:
        return status, text


class GitLab:
    def __init__(self, token: str):
        self.h = {"PRIVATE-TOKEN": token}

    def __call__(self, method: str, path: str, **kw):
        status, data = http(method, f"{GITLAB}/api/v4{path}", headers=self.h, **kw)
        if status >= 400 and not kw.pop("_soft", False):
            raise RuntimeError(f"GitLab {method} {path} -> {status}: {str(data)[:400]}")
        return data

    def soft(self, method: str, path: str, **kw):
        return http(method, f"{GITLAB}/api/v4{path}", headers=self.h, **kw)


class Atom:
    def __init__(self, token: str | None = None):
        self.h = {"Authorization": f"Bearer {token}"} if token else {}

    def __call__(self, method: str, path: str, **kw):
        status, data = http(method, f"{ATOM}{path}", headers=self.h, **kw)
        if status >= 400:
            raise RuntimeError(f"Atom {method} {path} -> {status}: {str(data)[:400]}")
        return data

    def soft(self, method: str, path: str, **kw):
        return http(method, f"{ATOM}{path}", headers=self.h, **kw)


def wait_for(label: str, fn, timeout: float, interval: float = 5):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = fn()
            if last:
                return last
        except Exception as exc:  # noqa: BLE001 - keep polling through boot noise
            last = exc
        time.sleep(interval)
    raise TimeoutError(f"timed out waiting for {label}; last={last!r}")


def run(cmd: list[str], *, check_rc: bool = True, timeout: float = 900) -> str:
    proc = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=timeout)
    if check_rc and proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:6])}... failed ({proc.returncode}): {proc.stderr[-800:]}")
    return proc.stdout


# --------------------------------------------------------------------------- setup

def stack_up() -> None:
    log("building Atom/job image and starting GitLab CE + runner + Atom (GitLab boot takes 3-5 min)")
    run(COMPOSE + ["build", "atom", "api-mock", "sapbo", "sapds"], timeout=1800)
    run(COMPOSE + ["up", "-d", "--wait", "--wait-timeout", "900"], timeout=1000)


def root_pat() -> str:
    log("creating root personal access token via gitlab-rails runner")
    ruby = (
        "u=User.find_by_username('root'); "
        "t=u.personal_access_tokens.create!(scopes: ['api','read_repository','write_repository'], "
        "name: 'atom-live-#{Time.now.to_i}', expires_at: 7.days.from_now); "
        "puts 'PAT=' + t.token"
    )
    out = run(["docker", "exec", GITLAB_CT, "gitlab-rails", "runner", ruby], timeout=600)
    m = re.search(r"PAT=(\S+)", out)
    if not m:
        raise RuntimeError(f"no PAT in rails runner output: {out[-400:]}")
    return m.group(1)


def register_runner(gl: GitLab) -> None:
    existing = gl("GET", "/runners/all?per_page=100")
    if any(r.get("description") == "atom-live" for r in existing):
        return
    created = gl("POST", "/user/runners", form={
        "runner_type": "instance_type", "run_untagged": "true", "description": "atom-live",
    })
    run(["docker", "exec", RUNNER_CT, "gitlab-runner", "register", "--non-interactive",
         "--url", "http://gitlab", "--token", created["token"], "--executor", "docker",
         "--description", "atom-live",
         "--docker-image", JOB_IMAGE, "--docker-network-mode", NETWORK,
         "--docker-pull-policy", "if-not-present", "--clone-url", "http://gitlab"])
    run(["docker", "exec", RUNNER_CT, "sh", "-c",
         "sed -i 's/^concurrent = .*/concurrent = 6/' /etc/gitlab-runner/config.toml"])
    log("runner registered (docker executor, concurrent=6)")


def seed_atom() -> dict:
    admin = Atom()
    status, data = admin.soft("POST", "/api/tokens", body={"name": "gitlab-live-admin"})
    if status != 201:
        raise RuntimeError(f"bootstrap admin token failed ({status}): {data}")
    admin = Atom(data["raw_token"])
    ci = admin("POST", "/api/tokens", body={"name": "gitlab-ci", "role": "ci_trigger"})

    def job(name: str, src: str, tgt: str) -> None:
        admin("POST", "/api/jobs", body={
            "name": name, "job_type": "reconciliation", "key_columns": ["id"],
            "params": {"source_mode": "files", "source_file_path": f"/data/{src}",
                       "target_file_path": f"/data/{tgt}"},
        })

    job("gl-live-pass-job", "gate_ok_source.csv", "gate_ok_target.csv")
    job("gl-live-fail-job", "source.csv", "target.csv")
    pass_sel = admin("POST", "/api/selections", body={"name": PASS_SEL, "job_sequence": ["gl-live-pass-job"]})
    fail_sel = admin("POST", "/api/selections", body={"name": FAIL_SEL, "job_sequence": ["gl-live-fail-job"]})
    seq = admin("POST", "/api/sequences", body={
        "name": SEQ, "steps": [{"step_id": "s1", "job_name": "gl-live-pass-job"}]})
    slow = admin("POST", "/api/sequences", body={
        "name": SLOW_SEQ,
        "steps": [{"step_id": "s1", "job_name": "gl-live-pass-job", "wait_seconds": 45}]})
    log("seeding every job type (Postgres, floci, SFTP, BO/DS/Automic mocks, Airflow)")
    catalog = job_catalog.seed_catalog(admin, exec_in_atom=job_catalog.exec_in_atom)
    if catalog["errors"]:
        raise RuntimeError(f"catalogue jobs rejected by Atom: {catalog['errors']}")
    log(f"Atom seeded: selections {pass_sel['id']}/{fail_sel['id']}, sequences {seq['id']}/{slow['id']}, "
        f"{len(catalog['selections'])} job-type selections")
    return {"admin": admin, "admin_raw": data["raw_token"], "ci_raw": ci["raw_token"],
            "pass_sel_id": pass_sel["id"], "fail_sel_id": fail_sel["id"],
            "seq_id": seq["id"], "slow_seq_id": slow["id"], "catalog": catalog["selections"]}


def ui_snippet(sel_id: int, env_args: str = "dev qa") -> str:
    """The Launch tab's ciYamlSnippet() output for a selection.

    Rebuilt from frontend/features/launch.js rather than typed here, so the test
    breaks if the generator changes shape. The snippet carries its own clean
    image (python:3.12-slim): nothing Atom-specific is preinstalled there, just
    as in a user's pipeline.
    """
    src = (REPO / "frontend" / "features" / "launch.js").read_text(encoding="utf-8")
    body = src[src.index("ciYamlSnippet()"):]
    body = body[body.index("return ["):body.index("].join('\\n')")]
    lines = re.findall(r"`([^`]*)`", body)
    subs = {"${m.targetType}": "selection", "${m.targetId}": str(sel_id), "${envArgs}": env_args}
    out = []
    for line in lines:
        for k, v in subs.items():
            line = line.replace(k, v)
        out.append(line)
    return "\n".join(out)


def catalog_yaml(ids: dict) -> str:
    """One generated-snippet job per job type, push pipelines only (MR pipelines
    re-run just the verbatim snippet, which keeps its own rules)."""
    blocks = []
    by_name = {j["name"]: j for j in job_catalog.jobs()}
    for name, sel_id in ids["catalog"].items():
        snip = ui_snippet(sel_id, "dev qa" if by_name[name]["dual"] else "dev")
        snip = snip[:snip.index("\n  rules:")]
        blocks.append(f"# {by_name[name]['job_type']}: {name}\n{snip}\n  extends: .push_only\n")
    return "\n".join(blocks)


def gitlab_ci_yaml(ids: dict, snippet: str, catalog: str = "") -> str:
    return f"""\
workflow:
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH && $CI_OPEN_MERGE_REQUESTS
      when: never
    - if: $CI_COMMIT_BRANCH

stages: [test]

default:
  image: {JOB_IMAGE}

.push_only:
  rules:
    - if: $CI_PIPELINE_SOURCE == "push" || $CI_PIPELINE_SOURCE == "api" || $CI_PIPELINE_SOURCE == "web"

# selection by NAME, dual-env (reconciliation needs target_env)
selection-pass-by-name:
  stage: test
  script:
    - bash scripts/ci/run-atom-target.sh selection "{PASS_SEL}" dev qa
  artifacts:
    when: always
    reports:
      junit: atom-junit.xml

# sequence by ID
sequence-pass-by-id:
  extends: .push_only
  stage: test
  script:
    - bash scripts/ci/run-atom-target.sh sequence {ids['seq_id']} dev qa

selection-fail:
  extends: .push_only
  stage: test
  allow_failure: true
  script:
    - bash scripts/ci/run-atom-target.sh selection {ids['fail_sel_id']} dev qa
  artifacts:
    when: always
    reports:
      junit: atom-junit.xml

missing-target:
  extends: .push_only
  stage: test
  allow_failure: true
  script:
    - bash scripts/ci/run-atom-target.sh selection "gl-live-does-not-exist" dev qa

poll-timeout:
  extends: .push_only
  stage: test
  allow_failure: true
  variables:
    ATOM_POLL_TIMEOUT_SECONDS: "5"
    ATOM_POLL_INTERVAL_SECONDS: "1"
    # non-blocking job: a failed atom/... status would still turn the pipeline red
    ATOM_COMMIT_STATUS: "false"
  script:
    - bash scripts/ci/run-atom-target.sh sequence "{SLOW_SEQ}" dev qa

junit-direct:
  extends: .push_only
  stage: test
  allow_failure: true
  script:
    - atom run "{FAIL_SEL}" --target-type selection --source-env dev --target-env qa --ci-commit-sha "$CI_COMMIT_SHA" --ci-pipeline-url "$CI_PIPELINE_URL" --ci-ref "$CI_COMMIT_REF_NAME" --junit-out direct-junit.xml
  artifacts:
    when: always
    reports:
      junit: direct-junit.xml

# ---- Launch tab "CI/CD" snippet, verbatim (frontend/features/launch.js ciYamlSnippet) ----
{snippet}

# ---- every Atom job type, each through the generated snippet ----
{catalog}"""


def readme_seed() -> str:
    return ("# Atom CI live test project\n\n## Atom job status\n\n"
            "<!-- ATOM:JOB-STATUS:START -->\n_no run yet_\n<!-- ATOM:JOB-STATUS:END -->\n")


def create_project(gl: GitLab, ids: dict) -> dict:
    for p in gl("GET", f"/projects?search={PROJECT}&owned=true"):
        if p["path"] == PROJECT:
            gl("DELETE", f"/projects/{p['id']}")
            wait_for("project delete", lambda: not any(
                q["path"] == PROJECT for q in gl("GET", f"/projects?search={PROJECT}&owned=true")), 120)
            time.sleep(5)
    proj = gl("POST", "/projects", body={
        "name": PROJECT, "path": PROJECT, "initialize_with_readme": False,
        "default_branch": "main", "visibility": "private"})
    pid = proj["id"]
    gl("POST", f"/projects/{pid}/variables", body={"key": "ATOM_API_URL", "value": "http://atom:8080"})
    gl("POST", f"/projects/{pid}/variables", body={
        "key": "ATOM_API_TOKEN", "value": ids["ci_raw"], "masked": True})
    return proj


def add_gitlab_token(gl: GitLab, pid: int) -> str:
    """What the docs tell users to do: a project access token (api +
    write_repository; Maintainer, since main is protected) in a masked
    ATOM_GITLAB_TOKEN variable."""
    expires = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 7 * 86400))
    tok = gl("POST", f"/projects/{pid}/access_tokens", body={
        "name": "atom-ci", "scopes": ["api", "write_repository"], "access_level": 40,
        "expires_at": expires})["token"]
    gl("POST", f"/projects/{pid}/variables", body={
        "key": "ATOM_GITLAB_TOKEN", "value": tok, "masked": True})
    return tok


def file_action(path: str, content: str, *, action: str = "create", executable: bool = False) -> dict:
    a = {"action": action, "file_path": path,
         "content": base64.b64encode(content.encode()).decode(), "encoding": "base64"}
    if executable:
        a["execute_filemode"] = True
    return a


def initial_commit(gl: GitLab, pid: int, ci_yaml: str) -> str:
    actions = [file_action(".gitlab-ci.yml", ci_yaml), file_action("README.md", readme_seed())]
    for name in ("run-atom-target.sh", "post-gitlab-status.sh", "splice_readme.py"):
        actions.append(file_action(f"scripts/ci/{name}",
                                   (REPO / "scripts" / "ci" / name).read_text(encoding="utf-8"),
                                   executable=name.endswith(".sh")))
    commit = gl("POST", f"/projects/{pid}/repository/commits", body={
        "branch": "main", "commit_message": "ci: wire Atom live test", "actions": actions})
    return commit["id"]


# --------------------------------------------------------------------------- polling helpers

TERMINAL = {"success", "failed", "canceled", "skipped"}


def wait_pipeline(gl: GitLab, pid: int, *, sha: str | None = None, pipeline_id: int | None = None,
                  source: str | None = None, timeout: float = 900) -> dict:
    def find():
        if pipeline_id:
            p = gl("GET", f"/projects/{pid}/pipelines/{pipeline_id}")
        else:
            q = f"/projects/{pid}/pipelines?sha={sha}&per_page=20"
            if source:
                q += f"&source={source}"
            ps = gl("GET", q)
            if not ps:
                return None
            p = ps[0]
        return p if p["status"] in TERMINAL else None
    return wait_for(f"pipeline {pipeline_id or sha}", find, timeout, 10)


def jobs_of(gl: GitLab, pid: int, pipeline_id: int) -> dict[str, dict]:
    return {j["name"]: j for j in gl("GET", f"/projects/{pid}/pipelines/{pipeline_id}/jobs?per_page=100")}


def trace(gl: GitLab, pid: int, job_id: int) -> str:
    _, data = gl.soft("GET", f"/projects/{pid}/jobs/{job_id}/trace")
    return data if isinstance(data, str) else json.dumps(data)


def run_ids_in(text: str) -> list[str]:
    return re.findall(r"Run ([0-9a-f-]{36}) finished", text)


def atom_statuses(gl: GitLab, pid: int, sha: str) -> list[dict]:
    st = gl("GET", f"/projects/{pid}/repository/commits/{sha}/statuses?all=true&per_page=100")
    return [s for s in st if s.get("name", "").startswith("atom/")]


# --------------------------------------------------------------------------- phases

def assert_gates(F: str, jobs: dict, traces: dict) -> None:
    exp = {"selection-pass-by-name": "success", "sequence-pass-by-id": "success",
           "selection-fail": "failed", "missing-target": "failed", "poll-timeout": "failed",
           "junit-direct": "failed"}
    for name, want in exp.items():
        got = jobs.get(name, {}).get("status")
        check(f"{F} gate", f"{name} job -> {want}", got == want, f"got {got}")
    for name, code in (("selection-fail", 1), ("missing-target", 4), ("poll-timeout", 6)):
        check(f"{F} gate", f"{name} exits {code}",
              f"exit code {code}" in traces.get(name, ""),
              (re.findall(r"exit code \d+", traces.get(name, "")) or ["no exit line"])[-1])
    check(f"{F} timeout", "timeout path still captures run_id (bare-line fallback)",
          bool(run_ids_in(traces.get("poll-timeout", ""))),
          "warning: no run_id captured" if "no run_id captured" in traces.get("poll-timeout", "") else "")


def assert_snippet(F: str, jobs: dict, traces: dict, ids: dict) -> None:
    name = f"atom-selection-{ids['pass_sel_id']}"
    snip = jobs.get(name)
    tx = traces.get(name, "")
    check(f"{F} ui-snippet", "Launch-tab snippet job (clean python image, kit install) succeeds",
          snip is not None and snip["status"] == "success",
          f"status={snip and snip['status']}; {tx[-300:].strip()}")


def assert_no_leaks(F: str, traces: dict, secrets: dict) -> None:
    bad = []
    for n, tx in traces.items():
        leaks = [k for k, v in secrets.items() if v and v in tx]
        leaks += ["CI job token"] if re.search(r"glcbt-[A-Za-z0-9_-]{10,}", tx) else []
        leaks += ["glpat token"] if re.search(r"glpat-[A-Za-z0-9_-]{10,}", tx) else []
        if leaks:
            bad.append(f"{n}: {', '.join(leaks)}")
    check(f"{F} secrets", "no raw tokens in any job trace", not bad, "; ".join(bad[:5]))


def assert_junit(F: str, gl: GitLab, pid: int, pipe: dict, at_least: int) -> None:
    rep = wait_for("test report", lambda: (lambda r: r if isinstance(r, dict) and r.get("total_count") else None)(
        gl.soft("GET", f"/projects/{pid}/pipelines/{pipe['id']}/test_report")[1]), 60, 5) \
        if at_least else {}
    total = rep.get("total_count", 0)
    check(f"{F} junit", f"GitLab test report has >= {at_least} Atom test cases (wrapper + CLI JUnit)",
          total >= at_least, f"total={total} failed={rep.get('failed_count')} suites="
          f"{[s.get('name') for s in rep.get('test_suites', [])][:6]}")


def phase_no_token(gl: GitLab, pid: int, sha: str, ids: dict) -> None:
    F = "P1 no-token"
    pipe = wait_pipeline(gl, pid, sha=sha)
    jobs = jobs_of(gl, pid, pipe["id"])
    traces = {n: trace(gl, pid, j["id"]) for n, j in jobs.items()}
    log(f"{F}: pipeline {pipe['id']} {pipe['status']} jobs=" + ", ".join(f"{n}:{j['status']}" for n, j in jobs.items()))
    assert_gates(F, jobs, traces)
    assert_snippet(F, jobs, traces, ids)
    t = traces.get("selection-pass-by-name", "")
    check(f"{F} signals", "without ATOM_GITLAB_TOKEN: clear warning, job stays green",
          "ATOM_GITLAB_TOKEN is not set" in t and jobs.get("selection-pass-by-name", {}).get("status") == "success",
          t[-300:].strip())
    check(f"{F} signals", "no commit statuses posted without a token", not atom_statuses(gl, pid, sha))
    head = gl("GET", f"/projects/{pid}/repository/branches/main")["commit"]
    check(f"{F} readme", "README not pushed without push rights (fails soft)",
          not head["title"].startswith("chore: update"), head["title"])
    assert_junit(F, gl, pid, pipe, 3)
    assert_no_leaks(F, traces, {"ATOM ci token": ids["ci_raw"], "ATOM admin token": ids["admin_raw"]})


def phase_all_job_types(gl: GitLab, pid: int, ids: dict, gl_token: str, ci_yaml: str) -> None:
    F = "P2 all-types"
    c = gl("POST", f"/projects/{pid}/repository/commits", body={
        "branch": "main", "commit_message": "ci: run every Atom job type",
        "actions": [file_action(".gitlab-ci.yml", ci_yaml, action="update")]})
    sha = c["id"]
    pipe = wait_pipeline(gl, pid, sha=sha, timeout=3600)
    jobs = jobs_of(gl, pid, pipe["id"])
    traces = {n: trace(gl, pid, j["id"]) for n, j in jobs.items()}
    log(f"{F}: pipeline {pipe['id']} {pipe['status']} ({len(jobs)} jobs)")
    assert_gates(F, jobs, traces)
    assert_snippet(F, jobs, traces, ids)
    admin: Atom = ids["admin"]
    by_name = {j["name"]: j for j in job_catalog.jobs()}

    # every job type: GitLab job green, Atom verdict PASSED, status posted
    st = atom_statuses(gl, pid, sha)
    contexts = {s["name"]: s["status"] for s in st}
    for name, sel_id in ids["catalog"].items():
        jt = by_name[name]["job_type"]
        gj = jobs.get(f"atom-selection-{sel_id}")
        tx = traces.get(f"atom-selection-{sel_id}", "")
        rid = (run_ids_in(tx) or [None])[0]
        verdict = admin("GET", f"/api/runs/{rid}/status").get("status") if rid else None
        ok = gj is not None and gj["status"] == "success" and verdict == "PASSED"
        hint = "" if ok else (re.findall(r"(?:error|Error|warning)[^\n]{0,200}", tx) or [tx[-300:]])[-1]
        check(f"{F} job-type", f"{jt:<26} ({name}) GitLab job success + Atom PASSED", ok,
              f"gitlab={gj and gj['status']} atom={verdict} {hint}".strip())
        check(f"{F} commit-status", f"atom/selection/{sel_id} status success ({jt})",
              contexts.get(f"atom/selection/{sel_id}") == "success",
              f"got {contexts.get(f'atom/selection/{sel_id}')}")
    check(f"{F} commit-status", "core targets post their own namespaced statuses",
          contexts.get("atom/selection/gl-live-pass") == "success"
          and contexts.get(f"atom/sequence/{ids['seq_id']}") == "success"
          and contexts.get(f"atom/selection/{ids['fail_sel_id']}") == "failed",
          json.dumps(contexts)[:400])
    check(f"{F} commit-status", "ATOM_COMMIT_STATUS=false job posts no status",
          f"atom/sequence/{SLOW_SEQ}" not in contexts and "ATOM_COMMIT_STATUS=false" in traces.get("poll-timeout", ""),
          json.dumps(sorted(contexts))[:300])

    # README: every target's keyed block landed despite concurrent pushes
    time.sleep(5)
    raw = str(gl("GET", f"/projects/{pid}/repository/files/README.md/raw?ref=main"))
    keys = [f"selection/{v}" for v in ids["catalog"].values()] + ["selection/gl-live-pass", f"sequence/{ids['seq_id']}"]
    missing = [k for k in keys if f"<!-- ATOM:JOB-STATUS:{k}:START -->" not in raw]
    check(f"{F} readme", f"all {len(keys)} README status blocks landed (concurrent pushes, no rebase)",
          not missing, f"missing {missing[:8]}")
    pushed_warn = [n for n, tx in traces.items() if "README push failed" in tx]
    check(f"{F} readme", "no job gave up pushing README", not pushed_warn, ", ".join(pushed_warn))
    head = gl("GET", f"/projects/{pid}/repository/branches/main")["commit"]
    time.sleep(10)
    _, extra = gl.soft("GET", f"/projects/{pid}/pipelines?sha={head['id']}")
    # GitLab records a [skip ci] push as a pipeline with status "skipped" (no jobs).
    ran = [p for p in extra if p.get("status") != "skipped"] if isinstance(extra, list) else ["?"]
    check(f"{F} readme", "README bot commits ([skip ci]) run no jobs",
          not ran, f"head={head['title']}; statuses={[p.get('status') for p in extra or []]}")

    # Atom side: ci_context + ci-summary
    rids = run_ids_in(traces.get("selection-pass-by-name", ""))
    ctx = admin("GET", f"/api/runs/{rids[0]}/status").get("ci_context") if rids else None
    check(f"{F} atom", "run stores ci_context.commit_sha", bool(ctx) and ctx.get("commit_sha") == sha, f"{ctx}")
    detail = admin("GET", f"/api/runs/{rids[0]}") if rids else {}
    check(f"{F} atom", "run detail (/api/runs/{id}) exposes ci_context",
          (detail.get("ci_context") or {}).get("commit_sha") == sha, f"{detail.get('ci_context')}")
    summ = admin("GET", "/api/runs/ci-summary?days=1")
    check(f"{F} atom", "/api/runs/ci-summary lists CI runs", bool(summ), json.dumps(summ)[:200])

    assert_junit(F, gl, pid, pipe, len(ids["catalog"]) + 3)
    assert_no_leaks(F, traces, {"ATOM ci token": ids["ci_raw"], "ATOM admin token": ids["admin_raw"],
                                "ATOM_GITLAB_TOKEN": gl_token})


def phase_mr(gl: GitLab, pid: int, ids: dict, gl_token: str) -> None:
    gl("POST", f"/projects/{pid}/repository/branches", form={"branch": "feature-x", "ref": "main"})
    mr = gl("POST", f"/projects/{pid}/merge_requests", body={
        "source_branch": "feature-x", "target_branch": "main", "title": "Live MR"})
    iid = mr["iid"]
    marker = f"<!-- ATOM:CI-COMMENT:selection:{PASS_SEL} -->"
    snip_job = f"atom-selection-{ids['pass_sel_id']}"
    seen = {}
    for i in (1, 2):
        c = gl("POST", f"/projects/{pid}/repository/commits", body={
            "branch": "feature-x", "commit_message": f"feat: change {i}",
            "actions": [file_action(f"notes/{i}.txt", f"change {i}\n")]})
        pipe = wait_pipeline(gl, pid, sha=c["id"], source="merge_request_event")
        jobs = jobs_of(gl, pid, pipe["id"])
        traces = {n: trace(gl, pid, j["id"]) for n, j in jobs.items()}
        log(f"MR pipeline {i}: {pipe['id']} {pipe['status']} jobs={[(n, j['status']) for n, j in jobs.items()]}")
        check("P3 MR", f"MR pipeline {i}: wrapper job and verbatim snippet both run and pass",
              jobs.get("selection-pass-by-name", {}).get("status") == "success"
              and jobs.get(snip_job, {}).get("status") == "success",
              f"{[(n, j['status']) for n, j in jobs.items()]}")
        notes = gl("GET", f"/projects/{pid}/merge_requests/{iid}/notes?per_page=100")
        sticky = [n for n in notes if marker in (n.get("body") or "")]
        w = re.findall(r"warning: (MR [^\n]*)", traces.get("selection-pass-by-name", ""))
        check("P3 MR", f"after pipeline {i}: exactly one sticky Atom comment", len(sticky) == 1,
              f"found {len(sticky)}; job warnings: {w[:2]}")
        seen[i] = sticky
        assert_no_leaks(f"P3 MR {i}", traces, {"ATOM ci token": ids["ci_raw"], "ATOM_GITLAB_TOKEN": gl_token})
    if seen[1] and seen[2]:
        check("P3 MR", "sticky comment updated in place (same note id)", seen[1][0]["id"] == seen[2][0]["id"])


def scoped_token_checks(ids: dict) -> None:
    ci = Atom(ids["ci_raw"])
    s1, _ = ci.soft("GET", "/api/jobs")
    check("ci_trigger token", "denied GET /api/jobs", s1 == 403, f"HTTP {s1}")
    s2, _ = ci.soft("POST", "/api/tokens", body={"name": "x", "is_admin": True})
    check("ci_trigger token", "cannot mint tokens", s2 in (401, 403), f"HTTP {s2}")
    s3, _ = ci.soft("GET", f"/api/selections/{ids['pass_sel_id']}")
    check("ci_trigger token", "can read selection", s3 == 200, f"HTTP {s3}")
    s4, _ = ci.soft("GET", "/api/ci/kit.tar.gz")
    check("ci_trigger token", "can download the CI kit", s4 == 200, f"HTTP {s4}")


# --------------------------------------------------------------------------- teardown

def teardown() -> None:
    log("teardown: compose down -v, runner job containers, VM cache")
    subprocess.run(COMPOSE + ["down", "-v", "--remove-orphans", "--timeout", "20"], cwd=REPO,
                   capture_output=True, timeout=600)
    ids = subprocess.run(["docker", "ps", "-aq", "--filter", "label=com.gitlab.gitlab-runner.managed=true"],
                         capture_output=True, text=True).stdout.split()
    if ids:
        subprocess.run(["docker", "rm", "-f", "-v", *ids], capture_output=True)
    vols = subprocess.run(["docker", "volume", "ls", "-q", "--filter", "name=runner-"],
                          capture_output=True, text=True).stdout.split()
    if vols:
        subprocess.run(["docker", "volume", "rm", "-f", *vols], capture_output=True)
    subprocess.run(["docker", "run", "--rm", "--privileged", "--pid=host", "alpine:3.20.3", "nsenter",
                    "-t", "1", "-m", "--", "sh", "-c", "sync && echo 3 > /proc/sys/vm/drop_caches"],
                   capture_output=True, timeout=300)


def report() -> int:
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    (RESULT_DIR / "result.json").write_text(json.dumps(checks, indent=2), encoding="utf-8")
    passed = sum(c["pass"] for c in checks)
    print("\n================ GitLab live matrix ================")
    for c in checks:
        print(f"{'PASS' if c['pass'] else 'FAIL'} | {c['feature']:<26} | {c['check']}"
              + (f"  [{c['detail']}]" if c["detail"] and not c["pass"] else ""))
    print(f"---- {passed}/{len(checks)} checks passed ----")
    return 0 if passed == len(checks) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--no-up", action="store_true")
    args = ap.parse_args()
    try:
        if not args.no_up:
            stack_up()
        wait_for("Atom health", lambda: http("GET", f"{ATOM}/api/health")[0] == 200, 300)
        gl = GitLab(root_pat())
        register_runner(gl)
        ids = seed_atom()
        scoped_token_checks(ids)
        snippet = ui_snippet(ids["pass_sel_id"])
        proj = create_project(gl, ids)
        pid = proj["id"]

        log("phase 1: push pipeline, no ATOM_GITLAB_TOKEN (what a new user gets)")
        sha = initial_commit(gl, pid, gitlab_ci_yaml(ids, snippet))
        phase_no_token(gl, pid, sha, ids)

        log(f"phase 2: ATOM_GITLAB_TOKEN set; every job type ({len(ids['catalog'])} jobs) through GitLab")
        gl_token = add_gitlab_token(gl, pid)
        phase_all_job_types(gl, pid, ids, gl_token, gitlab_ci_yaml(ids, snippet, catalog_yaml(ids)))

        log("phase 3: merge request pipelines (sticky comment)")
        phase_mr(gl, pid, ids, gl_token)
    except Exception as exc:  # noqa: BLE001 - report harness failure as a check, then tear down
        check("harness", "harness ran to completion", False, f"{type(exc).__name__}: {exc}")
    finally:
        rc = report()
        if not args.keep:
            teardown()
    return rc


if __name__ == "__main__":
    sys.exit(main())
