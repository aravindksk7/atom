import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
SPEC = Path(__file__).with_suffix(".js")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_legacy_import_frontend_behaviour():
    proc = subprocess.run([shutil.which("node"), str(SPEC)], capture_output=True, text=True, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_legacy_import_is_wired_into_the_page():
    template = (ROOT / "frontend" / "index.template.html").read_text(encoding="utf-8")
    app = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
    launch = (ROOT / "frontend" / "partials" / "tab-launch.html").read_text(encoding="utf-8")
    assert '<script src="features/legacy-import.js"></script>' in template
    assert "ETL_FEATURE_LEGACY_IMPORT()" in app
    for testid in (
        "legacy-import-open-btn", "legacy-import-modal", "legacy-import-files-input", "legacy-import-inventory-input",
        "legacy-import-expected-root", "legacy-import-candidate-root", "legacy-import-expected-prefix",
        "legacy-import-candidate-prefix", "legacy-import-date-variable", "legacy-import-default-matcher",
        "legacy-import-preview-btn", "legacy-import-summary", "legacy-import-import-btn", "legacy-import-error",
    ):
        assert f'data-testid="{testid}"' in launch, testid
