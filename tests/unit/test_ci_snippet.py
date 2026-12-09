"""The Launch/Sequences tab's generated .gitlab-ci.yml snippet must be valid YAML
that installs the CLI from this server's CI kit (no PyPI package exists), runs on
merge-request pipelines (the MR comment needs them) and uploads JUnit.

Extracted from frontend/features/launch.js the same way tests/gitlab_live does,
so a change in the generator's shape breaks here first.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

LAUNCH_JS = Path(__file__).resolve().parents[2] / "frontend" / "features" / "launch.js"


def snippet(target_type: str = "selection", target_id: int = 12, env_args: str = "dev qa") -> str:
    src = LAUNCH_JS.read_text(encoding="utf-8")
    body = src[src.index("ciYamlSnippet()"):]
    body = body[body.index("return ["):body.index("].join('\\n')")]
    lines = re.findall(r"`([^`]*)`", body)
    subs = {"${m.targetType}": target_type, "${m.targetId}": str(target_id), "${envArgs}": env_args}
    out = []
    for line in lines:
        for k, v in subs.items():
            line = line.replace(k, v)
        out.append(line)
    return "\n".join(out)


def test_snippet_is_valid_yaml_with_one_job():
    doc = yaml.safe_load(snippet())
    assert list(doc) == ["atom-selection-12"]


def test_snippet_installs_from_the_ci_kit_not_pypi():
    text = snippet()
    job = yaml.safe_load(text)["atom-selection-12"]
    assert "pip install etl-framework" not in text
    before = "\n".join(job["before_script"])
    assert "/api/ci/kit.tar.gz" in before
    assert "ATOM_API_TOKEN" in before
    assert "sh .atom-ci/install.sh" in job["before_script"]
    assert job["image"].startswith("python:3")


def test_snippet_runs_the_wrapper_with_target_and_envs():
    job = yaml.safe_load(snippet("sequence", 7, "dev"))["atom-sequence-7"]
    assert job["script"] == ["bash .atom-ci/scripts/ci/run-atom-target.sh sequence 7 dev"]


def test_snippet_rules_cover_merge_requests_and_default_branch():
    rules = [r["if"] for r in yaml.safe_load(snippet())["atom-selection-12"]["rules"]]
    assert '$CI_PIPELINE_SOURCE == "merge_request_event"' in rules
    assert "$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH" in rules


def test_snippet_uploads_junit_even_on_failure():
    artifacts = yaml.safe_load(snippet())["atom-selection-12"]["artifacts"]
    assert artifacts["when"] == "always"
    assert artifacts["reports"]["junit"] == "atom-junit.xml"


def test_kit_download_script_is_valid_python():
    """The before_script heredoc body must compile once YAML strips its indent."""
    block = yaml.safe_load(snippet())["atom-selection-12"]["before_script"][0]
    body = block.split("<<'PY'\n", 1)[1].rsplit("PY", 1)[0]
    compile(body, "<before_script>", "exec")
