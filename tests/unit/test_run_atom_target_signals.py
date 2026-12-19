"""Pins run-atom-target.sh's two calls into post-gitlab-status.sh.

Runs the real script with stubs for `atom` (canned JSON + chosen exit code),
`curl` (fails the summary fetch so the README/git section is a no-op), and a
fake sibling post-gitlab-status.sh that just records its argv.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "ci" / "run-atom-target.sh"

RECORDER = """#!/usr/bin/env bash
{ printf 'CALL'; for a in "$@"; do printf '\\t%s' "$a"; done; printf '\\n'; } >> "${STUB_LOG}"
exit 0
"""

ATOM_STUB = """#!/usr/bin/env bash
cat "${STUB_DIR}/atom_output"
exit "${STUB_GATE_CODE:-0}"
"""

# The summary fetch must fail so the git/commit/push section never runs in a test.
CURL_STUB = """#!/usr/bin/env bash
exit 22
"""


def _posix(path) -> str:
    text = str(path).replace("\\", "/")
    if len(text) > 1 and text[1] == ":":
        return "/" + text[0].lower() + text[2:]
    return text


def _write_python3(directory: Path) -> None:
    """`python3` for the script: the interpreter of these tests. On Windows the
    name usually belongs to a Microsoft Store placeholder that runs nothing."""
    stub = directory / "python3"
    stub.write_text(f'#!/usr/bin/env bash\nexec "{_posix(sys.executable)}" "$@"\n', newline="\n")
    stub.chmod(0o755)


def _find_bash() -> str | None:
    candidates = []
    if os.name == "nt":
        candidates += [
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files (x86)\Git\bin\bash.exe",
        ]
    found = shutil.which("bash")
    if found:
        candidates.append(found)
    for candidate in candidates:
        if not os.path.exists(candidate):
            continue
        probe = subprocess.run(
            [candidate, "-c", 'test -f "$1" && echo ok', "bash", _posix(SCRIPT)],
            capture_output=True,
            text=True,
        )
        if probe.stdout.strip() == "ok":
            return candidate
    return None


BASH = _find_bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="no bash that can read the repo")


def run_target(tmp_path, args, gate_code=0, atom_output=None):
    """Copy run-atom-target.sh next to a fake post-gitlab-status.sh and run it."""
    work = tmp_path / "ci"
    work.mkdir()
    _write_python3(work)
    shutil.copy(SCRIPT, work / "run-atom-target.sh")
    (work / "post-gitlab-status.sh").write_text(RECORDER, newline="\n")
    (work / "atom").write_text(ATOM_STUB, newline="\n")
    (work / "curl").write_text(CURL_STUB, newline="\n")
    for name in ("post-gitlab-status.sh", "atom", "curl"):
        (work / name).chmod(0o755)
    if atom_output is None:
        atom_output = json.dumps({
            "run_id": "run-1", "verdict": "PASSED", "exit_code": 0,
            "passed": 3, "failed": 0, "error": 0,
        })
    (work / "atom_output").write_text(atom_output, newline="\n")
    log = work / "log"
    log.write_text("")

    env = dict(os.environ)
    env.update({
        "STUB_DIR": _posix(work),
        "STUB_LOG": _posix(log),
        "STUB_GATE_CODE": str(gate_code),
        "ATOM_API_URL": "http://atom.local",
        "ATOM_API_TOKEN": "token",
    })
    proc = subprocess.run(
        [BASH, "-c", 'export PATH="$STUB_DIR:$PATH"; bash "$STUB_DIR/run-atom-target.sh" "$@"',
         "bash"] + list(args),
        capture_output=True,
        text=True,
        env=env,
    )
    calls = [line.split("\t")[1:] for line in log.read_text().splitlines() if line]
    return proc, calls


def test_posts_pending_before_launching(tmp_path):
    proc, calls = run_target(tmp_path, ["selection", "Nightly Regression", "dev"])
    assert calls[0][:3] == ["pending", "selection", "Nightly Regression"]
    assert calls[0][3] == "Running via Atom..."


def test_posts_success_with_counts_after_a_passing_run(tmp_path):
    proc, calls = run_target(tmp_path, ["selection", "Nightly Regression", "dev"], gate_code=0)
    assert proc.returncode == 0
    assert calls[1][:3] == ["success", "selection", "Nightly Regression"]
    assert calls[1][3] == "3 passed, 0 failed, 0 error"


@pytest.mark.parametrize(
    "gate_code,expected_state",
    [(0, "success"), (1, "failed"), (2, "canceled"), (3, "failed"), (4, "failed"),
     (5, "failed"), (6, "failed")],
)
def test_gate_code_maps_to_gitlab_state(tmp_path, gate_code, expected_state):
    proc, calls = run_target(tmp_path, ["sequence", "17"], gate_code=gate_code)
    assert proc.returncode == gate_code, "gate code must pass through untouched"
    assert calls[1][0] == expected_state


def test_non_json_atom_output_falls_back_to_state_as_description(tmp_path):
    """On timeout the CLI prints a bare run id, not JSON (see the comment in the script)."""
    proc, calls = run_target(tmp_path, ["selection", "s1"], gate_code=6, atom_output="run-9\n")
    assert proc.returncode == 6
    assert calls[1][0] == "failed"
    assert calls[1][3] == "failed"


ATOM_ARGV_STUB = """#!/usr/bin/env bash
printf '%s\n' "$@" > "${STUB_DIR}/atom_argv"
cat "${STUB_DIR}/atom_output"
exit "${STUB_GATE_CODE:-0}"
"""


def _run_with_argv_stub(tmp_path, extra_env=None):
    work = tmp_path / "ci"
    work.mkdir(parents=True)
    _write_python3(work)
    shutil.copy(SCRIPT, work / "run-atom-target.sh")
    (work / "post-gitlab-status.sh").write_text(RECORDER, newline="\n")
    (work / "atom").write_text(ATOM_ARGV_STUB, newline="\n")
    (work / "curl").write_text(CURL_STUB, newline="\n")
    for name in ("post-gitlab-status.sh", "atom", "curl"):
        (work / name).chmod(0o755)
    (work / "atom_output").write_text(json.dumps({"run_id": "r", "passed": 1}), newline="\n")
    (work / "log").write_text("")
    env = dict(os.environ)
    env.update({"STUB_DIR": _posix(work), "STUB_LOG": _posix(work / "log"),
                "ATOM_API_URL": "http://atom.local", "ATOM_API_TOKEN": "token"})
    env.update(extra_env or {})
    proc = subprocess.run(
        [BASH, "-c", 'export PATH="$STUB_DIR:$PATH"; bash "$STUB_DIR/run-atom-target.sh" selection s1 dev'],
        capture_output=True, text=True, env=env,
    )
    return proc, (work / "atom_argv").read_text().splitlines()


def test_writes_junit_report_by_default(tmp_path):
    """GitLab's Tests tab needs a JUnit artifact; the wrapper used to write none."""
    proc, argv = _run_with_argv_stub(tmp_path)
    assert proc.returncode == 0
    i = argv.index("--junit-out")
    assert argv[i + 1] == "atom-junit.xml"


def test_junit_path_override_and_opt_out(tmp_path):
    _, argv = _run_with_argv_stub(tmp_path, {"ATOM_JUNIT_OUT": "out/r.xml"})
    assert argv[argv.index("--junit-out") + 1] == "out/r.xml"
    _, argv = _run_with_argv_stub(tmp_path / "b", {"ATOM_JUNIT_OUT": ""})
    assert "--junit-out" not in argv


# --- README update: real git against a bare origin --------------------------

SUMMARY_CURL_STUB = """#!/usr/bin/env bash
# Serves a canned markdown summary for the summary fetch (-o <file>).
out=""; prev=""
for a in "$@"; do
  if [ "${prev}" = "-o" ]; then out="$a"; fi
  prev="$a"
done
[ -n "${out}" ] && printf '## Atom run %s\n' "${STUB_SUMMARY_TAG:-x}" > "${out}"
exit 0
"""


def _git(cwd, *args):
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


@pytest.fixture
def repo_pair(tmp_path):
    """A bare origin with README markers and a job checkout cloned from it."""
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    origin = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "init", "-q", "-b", "main", str(seed))
    (seed / "README.md").write_text(
        "# R\n<!-- ATOM:JOB-STATUS:START -->\n<!-- ATOM:JOB-STATUS:END -->\n", newline="\n")
    _git(seed, "add", "README.md")
    _git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "seed")
    _git(seed, "push", "-q", str(origin), "HEAD:refs/heads/main")
    job = tmp_path / "job"
    _git(tmp_path, "clone", "-q", str(origin), str(job))
    return origin, job


def _run_readme_job(tmp_path, job_dir, target_type, target, tag, branch="main", extra_env=None):
    work = tmp_path / f"ci-{tag}"
    work.mkdir()
    _write_python3(work)
    for name in ("run-atom-target.sh", "splice_readme.py"):
        shutil.copy(SCRIPT.parent / name, work / name)
    (work / "post-gitlab-status.sh").write_text(RECORDER, newline="\n")
    (work / "atom").write_text(ATOM_STUB, newline="\n")
    (work / "curl").write_text(SUMMARY_CURL_STUB, newline="\n")
    for name in ("post-gitlab-status.sh", "atom", "curl"):
        (work / name).chmod(0o755)
    (work / "atom_output").write_text(json.dumps({"run_id": f"run-{tag}", "passed": 1}), newline="\n")
    (work / "log").write_text("")
    env = dict(os.environ)
    env.update({"STUB_DIR": _posix(work), "STUB_LOG": _posix(work / "log"), "STUB_SUMMARY_TAG": tag,
                "ATOM_API_URL": "http://atom.local", "ATOM_API_TOKEN": "token",
                "CI_COMMIT_BRANCH": branch, "CI_COMMIT_REF_NAME": "main", "ATOM_JUNIT_OUT": ""})
    env.update(extra_env or {})
    return subprocess.run(
        [BASH, "-c", 'export PATH="$STUB_DIR:$PATH"; cd "$1"; bash "$STUB_DIR/run-atom-target.sh" "$2" "$3" dev',
         "bash", _posix(job_dir), target_type, target],
        capture_output=True, text=True, env=env,
    )


def _origin_readme(origin):
    return _git(origin, "--git-dir", str(origin), "show", "main:README.md")


def test_readme_blocks_from_stale_checkouts_all_land(tmp_path, repo_pair):
    """Two jobs cloned at the same commit (a pipeline's parallel jobs): the second
    one's push is rejected and must be re-applied, not rebased into a conflict."""
    origin, job = repo_pair
    job2 = tmp_path / "job2"
    _git(tmp_path, "clone", "-q", str(origin), str(job2))
    p1 = _run_readme_job(tmp_path, job, "selection", "Nightly", "one")
    p2 = _run_readme_job(tmp_path, job2, "sequence", "17", "two")
    assert p1.returncode == 0 and p2.returncode == 0, p1.stderr + p2.stderr
    readme = _origin_readme(origin)
    assert "ATOM:JOB-STATUS:selection/nightly:START" in readme
    assert "ATOM:JOB-STATUS:sequence/17:START" in readme
    assert "## Atom run one" in readme and "## Atom run two" in readme
    log = _git(origin, "--git-dir", str(origin), "log", "--format=%s", "main")
    assert log.count("[skip ci]") == 2
    # The job's own checkout is never modified.
    assert "Atom run" not in (job2 / "README.md").read_text()


def test_stale_rebase_directory_does_not_block_the_push(tmp_path, repo_pair):
    origin, job = repo_pair
    (job / ".git" / "rebase-merge").mkdir()
    proc = _run_readme_job(tmp_path, job, "selection", "Nightly", "one")
    assert proc.returncode == 0
    assert "## Atom run one" in _origin_readme(origin)


def test_readme_update_skipped_outside_branch_pipelines(tmp_path, repo_pair):
    """MR and tag pipelines have no CI_COMMIT_BRANCH: never push a bot commit there."""
    origin, job = repo_pair
    before = _origin_readme(origin)
    proc = _run_readme_job(tmp_path, job, "selection", "s", "mr", branch="")
    assert proc.returncode == 0
    assert "Not a branch pipeline" in proc.stdout
    assert _origin_readme(origin) == before


def _hook(job, name, body):
    hook = job / ".git" / "hooks" / name
    hook.write_text("#!/bin/sh\n" + body, newline="\n")
    hook.chmod(0o755)


def test_failed_commit_is_reported_not_pushed(tmp_path, repo_pair):
    """update_readme runs under `|| warn`, where bash ignores set -e: a failing
    step must be checked explicitly or the job claims a push that never happened."""
    origin, job = repo_pair
    before = _origin_readme(origin)
    _hook(job, "pre-commit", "exit 1\n")
    proc = _run_readme_job(tmp_path, job, "selection", "Nightly", "one")
    assert proc.returncode == 0
    assert "could not commit the README update" in proc.stderr
    assert "pushed to" not in proc.stdout
    assert _origin_readme(origin) == before


def test_gitlab_token_reaches_git_as_header_on_any_git_version(tmp_path, repo_pair):
    """GIT_CONFIG_COUNT/KEY/VALUE needs git 2.31+; the header goes through
    GIT_CONFIG_PARAMETERS, which every git reads, and never through argv or a URL."""
    import base64
    origin, job = repo_pair
    seen = tmp_path / "header"
    _hook(job, "pre-push", f'git config --get-all http.extraheader > "{_posix(seen)}"\n')
    proc = _run_readme_job(tmp_path, job, "selection", "Nightly", "one", extra_env={
        "ATOM_GITLAB_TOKEN": "glpat-s3kr1t", "CI_SERVER_URL": _posix(tmp_path),
        "CI_PROJECT_PATH": "origin", "GIT_CONFIG_PARAMETERS": "'user.useconfigonly=false'"})
    assert proc.returncode == 0, proc.stderr
    assert "## Atom run one" in _origin_readme(origin)
    expected = "Authorization: Basic " + base64.b64encode(b"oauth2:glpat-s3kr1t").decode()
    assert seen.read_text().strip() == expected
    assert "glpat-s3kr1t" not in proc.stdout + proc.stderr
