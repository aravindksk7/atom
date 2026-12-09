#!/usr/bin/env python3
"""Fail when the repository names the legacy comparison tool or its platform.

The forbidden words are assembled from fragments, so this file does not contain them.
Usage:
    python scripts/check_neutral_naming.py --strict                  # whole repository
    python scripts/check_neutral_naming.py --strict --only api tests  # selected paths
    python scripts/check_neutral_naming.py                            # report only, exit 0
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

FORBIDDEN = ["C" + "ATT", "Cal" + "ypso"]
# Letters on either side mean it is part of another word (for example "scatter").
PATTERN = re.compile(r"(?<![A-Za-z])(?:" + "|".join(FORBIDDEN) + r")(?![A-Za-z])", re.IGNORECASE)

SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
    "test-results", "playwright-report", "logs", "reports", "vendor", ".kiro",
}
SKIP_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".xlsx", ".xls", ".db", ".pyc",
    ".woff", ".woff2", ".ttf", ".gz", ".whl",
}
MAX_BYTES = 5 * 1024 * 1024


def iter_files(base: Path):
    stack = [base]
    while stack:
        current = stack.pop()
        if current.is_dir():
            if current.name in SKIP_DIRS:
                continue
            stack.extend(sorted(current.iterdir(), reverse=True))
        elif current.is_file():
            yield current


def git_ignored(root: Path, paths: list[Path]) -> set[Path]:
    """Files git ignores can never be committed (private local samples live there)."""
    if not paths:
        return set()
    try:
        out = subprocess.run(
            # NUL-separated bytes: text mode on Windows would add \r to every path.
            ["git", "-C", str(root), "check-ignore", "-z", "--stdin"],
            input=b"\0".join(p.relative_to(root).as_posix().encode("utf-8") for p in paths),
            capture_output=True, check=False,
        )
    except OSError:
        return set()
    if out.returncode not in (0, 1):  # not a git work tree: scan everything
        return set()
    return {(root / name.decode("utf-8")).resolve() for name in out.stdout.split(b"\0") if name}


def scan(root: Path, only: list[str]) -> list[str]:
    findings: list[str] = []
    bases = [root / p for p in only] if only else [root]
    for base in bases:
        if not base.exists():
            findings.append(f"{base}: path does not exist")
            continue
        files = list(iter_files(base))
        ignored = git_ignored(root, files)
        for path in files:
            if path.resolve() in ignored:
                continue
            relative = path.relative_to(root)
            if PATTERN.search(str(relative)):
                findings.append(f"path {relative}")
            if path.suffix.lower() in SKIP_SUFFIXES or path.stat().st_size > MAX_BYTES:
                continue
            raw = path.read_bytes()
            if b"\x00" in raw[:4096]:
                continue
            text = raw.decode("utf-8", errors="ignore")
            for number, line in enumerate(text.splitlines(), start=1):
                if PATTERN.search(line):
                    findings.append(f"{relative}:{number}: {line.strip()[:100]}")
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--only", nargs="*", default=[], help="paths (relative to --root) to scan")
    parser.add_argument("--strict", action="store_true", help="exit 1 when anything is found")
    args = parser.parse_args()
    findings = scan(Path(args.root).resolve(), args.only)
    for finding in findings:
        print(finding)
    print(f"{len(findings)} finding(s)")
    return 1 if (findings and args.strict) else 0


if __name__ == "__main__":
    sys.exit(main())
