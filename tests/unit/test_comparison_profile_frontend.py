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


def test_history_markup_shows_pairs_profile_and_info_differences():
    markup = (ROOT / "frontend" / "partials" / "tab-history.html").read_text(encoding="utf-8")
    for testid in ("run-result-file-pairs-", "run-result-file-pair", "run-result-info-differences"):
        assert testid in markup, testid


def test_variable_hint_mentions_date_formats_and_usage_scan_handles_them():
    config_markup = (ROOT / "frontend" / "partials" / "tab-config.html").read_text(encoding="utf-8")
    assert "{{name:%Y%m%d}}" in config_markup
    config_js = (ROOT / "frontend" / "features" / "config.js").read_text(encoding="utf-8")
    assert "variableUsagePattern" in config_js


def test_help_has_a_comparison_profiles_section():
    help_js = (ROOT / "frontend" / "help-content.js").read_text(encoding="utf-8")
    assert "id: 'comparison-profiles'" in help_js
    assert "Import legacy results" in help_js
