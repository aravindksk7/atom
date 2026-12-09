"""GET /api/ci/kit.tar.gz: the CLI + scripts/ci a GitLab job downloads and installs.

Pins what a CI job depends on: layout, executable bits, LF line endings (a CRLF
checkout on Windows must not leak a \r into bash), the pip-installable CLI
project, the ci_trigger token's access, and that the CLI really works from the
kit alone, without the server-side etl_framework package.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import tomllib

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from api.routes import ci_kit


@pytest.fixture
def tokens(monkeypatch):
    from api.main import app
    from etl_framework.repository import database as _db_module
    from etl_framework.repository.database import Base
    import etl_framework.repository.models  # noqa: F401
    from etl_framework.repository.repository import TokenRepository

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(_db_module, "SessionLocal", sessionmaker(bind=engine))
    with Session(engine) as db:
        ci_raw, _ = TokenRepository(db).create("ci-bot", role="ci_trigger")
    return TestClient(app), ci_raw


@pytest.fixture(scope="module")
def kit() -> dict[str, tarfile.TarInfo | bytes]:
    ci_kit.build_kit.cache_clear()
    data = ci_kit.build_kit()
    out = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            out[member.name] = (member, tar.extractfile(member).read())
    return out


def test_ci_trigger_token_can_download_the_kit(tokens):
    client, ci_raw = tokens
    resp = client.get("/api/ci/kit.tar.gz", headers={"Authorization": f"Bearer {ci_raw}"})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/gzip"
    with tarfile.open(fileobj=io.BytesIO(resp.content), mode="r:gz") as tar:
        assert ".atom-ci/install.sh" in tar.getnames()


def test_kit_requires_a_token(tokens):
    client, _ = tokens
    assert client.get("/api/ci/kit.tar.gz").status_code == 401


def test_layout(kit):
    names = set(kit)
    for expected in (
        ".atom-ci/install.sh",
        ".atom-ci/cli/pyproject.toml",
        ".atom-ci/cli/etl_framework/__init__.py",
        ".atom-ci/cli/etl_framework/cli/app.py",
        ".atom-ci/cli/etl_framework/cli/client.py",
        ".atom-ci/scripts/ci/run-atom-target.sh",
        ".atom-ci/scripts/ci/post-gitlab-status.sh",
        ".atom-ci/scripts/ci/splice_readme.py",
    ):
        assert expected in names
    assert all(n.startswith(".atom-ci/") for n in names)


def test_shell_scripts_are_executable_and_lf(kit):
    for name, (info, data) in kit.items():
        assert b"\r" not in data, f"{name} has CR line endings"
        if name.endswith(".sh"):
            assert info.mode & 0o111, f"{name} is not executable"


def test_cli_project_pins_only_the_cli_dependencies(kit):
    project = tomllib.loads(kit[".atom-ci/cli/pyproject.toml"][1].decode())
    deps = {d.split("=")[0].split(">")[0] for d in project["project"]["dependencies"]}
    assert deps == {"typer", "requests", "tenacity", "rich", "tabulate"}
    assert project["project"]["scripts"]["atom"] == "etl_framework.cli.app:main"
    assert kit[".atom-ci/cli/etl_framework/__init__.py"][1] == b""


def test_cli_runs_from_the_kit_alone(kit, tmp_path):
    """The stub package must be enough: `atom --help` with only the kit on sys.path."""
    for name, (info, data) in kit.items():
        if name.startswith(".atom-ci/cli/") and name.endswith(".py"):
            dest = tmp_path / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = str(tmp_path / ".atom-ci" / "cli")
    proc = subprocess.run(
        [sys.executable, "-I", "-c",
         "import sys; sys.path.insert(0, sys.argv[1]); "
         "import etl_framework, etl_framework.cli.app as a; "
         "assert etl_framework.__file__.startswith(sys.argv[1]), etl_framework.__file__; "
         "sys.argv=['atom','--help']; a.main()",
         str(tmp_path / ".atom-ci" / "cli")],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert "run" in proc.stdout
