"""GET /api/ci/kit.tar.gz -- everything a CI job needs to call Atom.

A GitLab job downloads this with its own ATOM_API_TOKEN (a CI Trigger token is
enough) instead of installing a package from PyPI or vendoring scripts into
every repository, so the CLI and wrapper scripts always match the server they
talk to. Layout:

    install.sh                      installs git/curl if missing, then the CLI
    cli/pyproject.toml              "atom-cli": just the `atom` console script
    cli/etl_framework/__init__.py   empty stub (the real package needs pandas etc.)
    cli/etl_framework/cli/*.py      the CLI, unchanged
    scripts/ci/run-atom-target.sh
    scripts/ci/post-gitlab-status.sh
    scripts/ci/splice_readme.py

The CLI imports only typer, requests, tenacity, rich and tabulate, so the kit
installs in seconds on a stock python image. Pins come from constraints.txt.
"""
from __future__ import annotations

import io
import re
import tarfile
import time
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

router = APIRouter(tags=["ci"])

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_DIR = REPO_ROOT / "etl_framework" / "cli"
CI_SCRIPTS_DIR = REPO_ROOT / "scripts" / "ci"
CI_SCRIPTS = ("run-atom-target.sh", "post-gitlab-status.sh", "splice_readme.py")
CLI_DEPENDENCIES = ("typer", "requests", "tenacity", "rich", "tabulate")
_FALLBACK_SPECS = {
    "typer": "typer>=0.12", "requests": "requests>=2.31", "tenacity": "tenacity>=8.2",
    "rich": "rich>=13", "tabulate": "tabulate>=0.9",
}

INSTALL_SH = """#!/bin/sh
# Installs the Atom CLI from this kit and the tools run-atom-target.sh needs.
# Usage (from the repository root of a CI job):  sh .atom-ci/install.sh
set -eu
kit_dir="$(cd "$(dirname "$0")" && pwd)"

missing=""
for tool in git curl; do
  command -v "$tool" >/dev/null 2>&1 || missing="$missing $tool"
done
if [ -n "$missing" ]; then
  echo "atom-ci: installing$missing"
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends $missing ca-certificates >/dev/null
  elif command -v apk >/dev/null 2>&1; then
    apk add --no-cache -q $missing ca-certificates bash
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q $missing
  else
    echo "atom-ci: warning: cannot install$missing (no apt-get/apk/dnf); the README update needs git and curl" >&2
  fi
fi
command -v bash >/dev/null 2>&1 || echo "atom-ci: warning: bash is required by scripts/ci/run-atom-target.sh" >&2

python3 -m pip install -q --disable-pip-version-check --root-user-action=ignore "$kit_dir/cli" \\
  || python3 -m pip install -q --disable-pip-version-check "$kit_dir/cli"
atom --help >/dev/null
echo "atom-ci: atom CLI ready ($(command -v atom))"
"""


def _project_version() -> str:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else "0.0.0"


def _dependency_specs() -> list[str]:
    pins: dict[str, str] = {}
    constraints = REPO_ROOT / "constraints.txt"
    if constraints.exists():
        for line in constraints.read_text(encoding="utf-8").splitlines():
            match = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;#]+)", line.strip())
            if match and match.group(1).lower() in CLI_DEPENDENCIES:
                pins[match.group(1).lower()] = f"{match.group(1).lower()}=={match.group(2)}"
    return [pins.get(name, _FALLBACK_SPECS[name]) for name in CLI_DEPENDENCIES]


def _pyproject() -> str:
    deps = "\n".join(f'    "{spec}",' for spec in _dependency_specs())
    return (
        "[build-system]\n"
        'requires = ["setuptools>=68"]\n'
        'build-backend = "setuptools.build_meta"\n\n'
        "[project]\n"
        'name = "atom-cli"\n'
        f'version = "{_project_version()}"\n'
        'description = "Atom CLI for CI pipelines (served by the Atom API)"\n'
        'requires-python = ">=3.10"\n'
        f"dependencies = [\n{deps}\n]\n\n"
        "[project.scripts]\n"
        'atom = "etl_framework.cli.app:main"\n\n'
        "[tool.setuptools]\n"
        'packages = ["etl_framework", "etl_framework.cli"]\n'
    )


def _lf(text: str) -> bytes:
    # The repo checks out CRLF on Windows (core.autocrlf); one \r breaks bash.
    return text.replace("\r\n", "\n").encode("utf-8")


def _add(tar: tarfile.TarFile, name: str, data: bytes, mode: int, mtime: int) -> None:
    info = tarfile.TarInfo(f".atom-ci/{name}")
    info.size = len(data)
    info.mode = mode
    info.mtime = mtime
    info.uname = info.gname = "atom"
    tar.addfile(info, io.BytesIO(data))


@lru_cache(maxsize=1)
def build_kit() -> bytes:
    missing = [n for n in CI_SCRIPTS if not (CI_SCRIPTS_DIR / n).is_file()]
    if missing or not CLI_DIR.is_dir():
        raise FileNotFoundError(f"CI kit sources missing: {missing or [str(CLI_DIR)]}")
    mtime = int(time.time())
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        _add(tar, "install.sh", _lf(INSTALL_SH), 0o755, mtime)
        _add(tar, "cli/pyproject.toml", _lf(_pyproject()), 0o644, mtime)
        _add(tar, "cli/etl_framework/__init__.py", b"", 0o644, mtime)
        for src in sorted(CLI_DIR.glob("*.py")):
            _add(tar, f"cli/etl_framework/cli/{src.name}",
                 _lf(src.read_text(encoding="utf-8")), 0o644, mtime)
        for name in CI_SCRIPTS:
            mode = 0o755 if name.endswith(".sh") else 0o644
            _add(tar, f"scripts/ci/{name}",
                 _lf((CI_SCRIPTS_DIR / name).read_text(encoding="utf-8")), mode, mtime)
    return buf.getvalue()


@router.get("/kit.tar.gz")
def ci_kit() -> Response:
    try:
        data = build_kit()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return Response(
        content=data,
        media_type="application/gzip",
        headers={"Content-Disposition": 'attachment; filename="atom-ci-kit.tar.gz"'},
    )
