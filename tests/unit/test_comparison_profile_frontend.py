import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
SPEC = Path(__file__).with_suffix(".js")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_comparison_profile_frontend_behaviour():
    proc = subprocess.run([shutil.which("node"), str(SPEC)], capture_output=True, text=True, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_job_editor_markup_exposes_the_new_controls():
    markup = (ROOT / "frontend" / "partials" / "tab-launch.html").read_text(encoding="utf-8")
    for testid in (
        "job-modal-mf-source-recursive", "job-modal-mf-target-recursive", "job-modal-mf-filters-input",
        "job-modal-cp-enabled", "job-modal-cp-header-row", "job-modal-cp-read-as-text",
        "job-modal-cp-default-type", "job-modal-cp-add-matcher", "job-modal-cp-info-input",
        "job-modal-cp-preview-btn", "job-modal-cp-preview-result",
    ):
        assert f'data-testid="{testid}"' in markup, testid
