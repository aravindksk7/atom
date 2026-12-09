from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[2] / "scripts" / "check_neutral_naming.py"
# assembled so this test file does not contain the words either
WORD = "C" + "ATT"
OTHER = "Cal" + "ypso"


def _run(root: Path, *args: str):
    return subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), *args], capture_output=True, text=True)


def test_clean_tree_passes(tmp_path):
    (tmp_path / "a.py").write_text("print('scatter plot of cattle')\n")
    out = _run(tmp_path, "--strict")
    assert out.returncode == 0, out.stdout + out.stderr


def test_content_hit_fails_in_strict_mode_and_reports_location(tmp_path):
    (tmp_path / "doc.md").write_text(f"line one\nuses the {WORD} tool\n")
    out = _run(tmp_path, "--strict")
    assert out.returncode == 1
    assert "doc.md:2" in out.stdout


def test_other_forbidden_word_and_case_insensitivity(tmp_path):
    (tmp_path / "x.txt").write_text(f"{OTHER.upper()} platform\n")
    assert _run(tmp_path, "--strict").returncode == 1


def test_path_hit_is_reported(tmp_path):
    folder = tmp_path / f"{WORD}_Samples"
    folder.mkdir()
    (folder / "f.csv").write_text("a,b\n")
    out = _run(tmp_path, "--strict")
    assert out.returncode == 1 and "path" in out.stdout


def test_report_only_mode_exits_zero(tmp_path):
    (tmp_path / "doc.md").write_text(f"{WORD}\n")
    out = _run(tmp_path)
    assert out.returncode == 0 and "doc.md:1" in out.stdout


def test_only_restricts_the_scan(tmp_path):
    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "ok.md").write_text("fine\n")
    (tmp_path / "other.md").write_text(f"{WORD}\n")
    assert _run(tmp_path, "--strict", "--only", "keep").returncode == 0
    assert _run(tmp_path, "--strict").returncode == 1


def test_binary_and_skipped_directories_are_ignored(tmp_path):
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "m.js").write_text(f"{WORD}\n")
    (tmp_path / "img.png").write_bytes(WORD.encode() + b"\x00\xff")
    assert _run(tmp_path, "--strict").returncode == 0


def test_git_ignored_files_are_not_scanned(tmp_path):
    # Ignored files can never be committed (private local samples live there).
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("private/\n")
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "x.html").write_text(f"made by {WORD}\n")
    (tmp_path / "tracked.txt").write_text(f"made by {OTHER}\n")
    out = _run(tmp_path, "--strict")
    assert out.returncode == 1
    assert "tracked.txt" in out.stdout
    assert "private" not in out.stdout
