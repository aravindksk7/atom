#!/usr/bin/env python3
"""Splice a markdown block into README.md between marker comments.

Usage:
    python splice_readme.py <readme_path> <markdown_content_path> [key]

Without a key the content replaces everything between the shared markers:

    <!-- ATOM:JOB-STATUS:START -->
    <!-- ATOM:JOB-STATUS:END -->

With a key (run-atom-target.sh passes "<target_type>/<target>") the content
goes into that target's own block, so several selections and sequences on one
pipeline each keep their own summary instead of overwriting each other:

    <!-- ATOM:JOB-STATUS:selection/nightly-regression:START -->
    ...
    <!-- ATOM:JOB-STATUS:selection/nightly-regression:END -->

A keyed block that does not exist yet is inserted just before the shared END
marker; text between the shared markers that is not inside a keyed block (the
placeholder, or an unkeyed summary from an older version) is dropped then. So
the shared markers stay the one thing a README has to contain.

Exits non-zero with a clear message if the shared markers are missing (and the
keyed block does not already exist).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

START_MARKER = "<!-- ATOM:JOB-STATUS:START -->"
END_MARKER = "<!-- ATOM:JOB-STATUS:END -->"
_MARKER_PREFIX = "<!-- ATOM:JOB-STATUS:"
# A keyed block; slug_key() never emits ':' so the key cannot swallow ":START".
_KEYED_BLOCK = re.compile(
    r"<!-- ATOM:JOB-STATUS:([^:\s]+):START -->.*?<!-- ATOM:JOB-STATUS:\1:END -->", re.DOTALL
)


class MarkersNotFoundError(Exception):
    pass


def slug_key(key: str) -> str:
    """Make a key safe inside an HTML comment and stable across runs.

    Mirrors post-gitlab-status.sh's status-context slug: lowercase, anything
    outside [a-z0-9._/-] becomes '-', runs of '-' collapse. '--' can never
    survive, so the key cannot close the comment early.
    """
    text = re.sub(r"[^a-z0-9._/-]", "-", key.lower())
    text = re.sub(r"-+", "-", text).strip("-")
    if not text:
        raise ValueError("README block key is empty after normalisation")
    return text


def keyed_markers(key: str) -> tuple[str, str]:
    k = slug_key(key)
    return f"{_MARKER_PREFIX}{k}:START -->", f"{_MARKER_PREFIX}{k}:END -->"


def splice(original: str, new_content: str, key: str | None = None) -> str:
    if _MARKER_PREFIX in new_content:
        raise MarkersNotFoundError(
            "new_content must not contain the ATOM:JOB-STATUS marker comments"
        )
    if key is None:
        start, end = START_MARKER, END_MARKER
    else:
        start, end = keyed_markers(key)
    block = f"{start}\n{new_content}\n{end}"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    if pattern.search(original):
        # A function replacement: the summary is markdown and may hold
        # backslashes, which a string replacement would read as escapes.
        return pattern.sub(lambda _m: block, original, count=1)
    if key is None or START_MARKER not in original or END_MARKER not in original \
            or original.index(START_MARKER) > original.index(END_MARKER):
        raise MarkersNotFoundError(
            f"Could not find both {START_MARKER} and {END_MARKER} markers in the target file."
        )
    # Rebuild the shared region from its keyed blocks only: anything else in it
    # is the "_no run yet_" placeholder or a summary an older version of this
    # script wrote without a key, which would otherwise sit there, stale, forever.
    head_end = original.index(START_MARKER) + len(START_MARKER)
    at = original.index(END_MARKER)
    kept = [m.group(0) for m in _KEYED_BLOCK.finditer(original[head_end:at])]
    region = "".join(f"{b}\n" for b in kept) + f"{block}\n"
    return f"{original[:head_end]}\n{region}{original[at:]}"


def main() -> int:
    if len(sys.argv) not in (3, 4):
        print("Usage: splice_readme.py <readme_path> <markdown_content_path> [key]", file=sys.stderr)
        return 2
    readme_path = Path(sys.argv[1])
    content_path = Path(sys.argv[2])
    key = sys.argv[3] if len(sys.argv) == 4 else None

    try:
        original = readme_path.read_text(encoding="utf-8")
        new_content = content_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        updated = splice(original, new_content, key)
    except (MarkersNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    readme_path.write_text(updated, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
