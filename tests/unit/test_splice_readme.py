"""Tests for scripts/ci/splice_readme.py's marker-splice logic."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "ci"))

import pytest
from splice_readme import splice, MarkersNotFoundError

START = "<!-- ATOM:JOB-STATUS:START -->"
END = "<!-- ATOM:JOB-STATUS:END -->"


def test_splice_replaces_content_between_markers():
    original = f"# Title\n\n{START}\nold content\n{END}\n\nmore text\n"
    result = splice(original, "new content")
    assert result == f"# Title\n\n{START}\nnew content\n{END}\n\nmore text\n"


def test_splice_preserves_surrounding_content():
    original = f"before\n{START}\nold\n{END}\nafter\n"
    result = splice(original, "new")
    assert result.startswith("before\n")
    assert result.endswith("after\n")


def test_splice_raises_clear_error_when_markers_missing():
    with pytest.raises(MarkersNotFoundError, match="ATOM:JOB-STATUS"):
        splice("# Title\n\nno markers here\n", "new content")


def test_splice_raises_clear_error_when_only_start_marker_present():
    with pytest.raises(MarkersNotFoundError):
        splice(f"# Title\n\n{START}\nunterminated\n", "new content")


def test_splice_rejects_new_content_containing_marker_strings():
    with pytest.raises(MarkersNotFoundError):
        splice(f"# Title\n\n{START}\nold\n{END}\n", f"malicious {END}")


# --- keyed per-target blocks (run-atom-target.sh passes "<type>/<target>") ---

def _keyed(key):
    from splice_readme import keyed_markers
    return keyed_markers(key)


def test_keyed_block_is_created_inside_shared_markers():
    original = f"# T\n{START}\n_no run yet_\n{END}\ntail\n"
    result = splice(original, "sel summary", key="selection/Nightly Regression")
    ks, ke = _keyed("selection/Nightly Regression")
    assert ks == "<!-- ATOM:JOB-STATUS:selection/nightly-regression:START -->"
    assert f"{ks}\nsel summary\n{ke}\n{END}" in result
    assert result.startswith(f"# T\n{START}\n")
    assert result.endswith("tail\n")


def test_keyed_block_is_replaced_in_place_and_other_targets_survive():
    first = splice(f"{START}\n{END}\n", "old sel", key="selection/a")
    both = splice(first, "seq 1", key="sequence/7")
    updated = splice(both, "new sel", key="selection/a")
    assert "old sel" not in updated
    assert "new sel" in updated and "seq 1" in updated
    assert updated.count(_keyed("selection/a")[0]) == 1


def test_first_keyed_block_drops_unkeyed_summary_from_older_script_versions():
    """Older run-atom-target.sh wrote the summary straight between the shared
    markers; left there it would show a stale status forever next to the keyed
    blocks."""
    legacy = f"# T\n{START}\n## Atom run 41\nold status\n{END}\ntail\n"
    result = splice(legacy, "run 57", key="selection/3")
    assert "old status" not in result and "run 41" not in result
    ks, ke = _keyed("selection/3")
    assert f"{START}\n{ks}\nrun 57\n{ke}\n{END}" in result
    # existing keyed blocks are kept, stray text between them is dropped
    mixed = splice(result.replace(f"{ke}\n", f"{ke}\nstray\n"), "seq", key="sequence/9")
    assert "stray" not in mixed and "run 57" in mixed and "seq" in mixed


def test_keyed_splice_is_idempotent():
    once = splice(f"{START}\n{END}\n", "x", key="sequence/3")
    assert splice(once, "x", key="sequence/3") == once


def test_keyed_block_needs_shared_markers_when_new():
    with pytest.raises(MarkersNotFoundError):
        splice("# no markers\n", "x", key="selection/a")


def test_key_cannot_close_the_html_comment():
    from splice_readme import slug_key
    key = slug_key("selection/evil --> <script>")
    assert key == "selection/evil-script"
    ks, _ = _keyed("selection/evil --> <script>")
    assert ks.count("-->") == 1 and ks.endswith("-->")


def test_backslashes_in_summary_are_kept_verbatim():
    result = splice(f"{START}\nold\n{END}\n", r"path C:\new\1 \g<0>")
    assert r"path C:\new\1 \g<0>" in result
    keyed = splice(f"{START}\n{END}\n", r"a\1b", key="selection/x")
    assert r"a\1b" in keyed


def test_cli_accepts_key_argument(tmp_path):
    import subprocess
    readme = tmp_path / "README.md"
    readme.write_text(f"{START}\n{END}\n", encoding="utf-8")
    summary = tmp_path / "s.md"
    summary.write_text("hello\n", encoding="utf-8")
    script = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "splice_readme.py"
    proc = subprocess.run([sys.executable, str(script), str(readme), str(summary), "sequence/9"],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert "ATOM:JOB-STATUS:sequence/9:START" in readme.read_text(encoding="utf-8")
