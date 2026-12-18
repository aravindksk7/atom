"""Memory and processors that comparisons may use, shared by everything that runs
at the same time.

Pipelines that start at once are separate runs inside one Atom server, so the
limit cannot be worked out per run. Half of the memory this server may use (the
container's limit when it has one) is cut into units, and each unit is a lock
file. A comparison holds its units while it compares and waits when none is
free. The operating system frees the locks of a process that dies, and several
server processes on one machine share the same files.

Environment:
    ATOM_COMPARE_MEMORY   memory for all comparisons together, such as 8GB
    ATOM_SPILL_DIR        where comparisons write temporary data
"""
from __future__ import annotations

import contextlib
import logging
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterator, TypeVar

import duckdb

from etl_framework.bo_layout.slots import _release, _try_acquire
from etl_framework.exceptions import CompareMemoryExceeded

logger = logging.getLogger("etl_framework.reconciliation.compare_memory")

MB = 2**20
SMALLEST_UNIT = 256 * MB
MOST_UNITS = 32
BYTES_PER_THREAD = 128 * MB
_POLL_SECONDS = 0.1
_LOG_WAIT_SECONDS = 60

_CGROUP_ROOT = Path("/sys/fs/cgroup")
_PROC_CGROUP = Path("/proc/self/cgroup")
_PROC_MOUNTS = Path("/proc/mounts")

_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT]?)(i?)B?\s*$", re.IGNORECASE)

T = TypeVar("T")


def parse_size(value: object) -> int | None:
    """Bytes in a size such as ``4GB``, ``512MiB`` or DuckDB's ``12.7 GiB``."""
    match = _SIZE.match(str(value or ""))
    if not match:
        return None
    number, prefix, binary = match.groups()
    return int(float(number) * (1024 if binary else 1000) ** " KMGT".index(prefix.upper() or " "))


# ----------------------------------------------------------------------
# What this process may use
# ----------------------------------------------------------------------

def _cgroup_dirs(controller: str) -> Iterator[Path]:
    """This process's control group and its parents, for cgroup v2 and v1."""
    try:
        lines = _PROC_CGROUP.read_text().splitlines()
    except OSError:
        lines = []
    paths = {"": "/", controller: "/"}
    for line in lines:
        _, names, path = (line.split(":", 2) + ["", ""])[:3]
        for name in names.split(","):
            if name in paths:
                paths[name] = path
    for name, path in paths.items():
        root = _CGROUP_ROOT / name if name else _CGROUP_ROOT
        folder = root / path.strip("/")
        while True:
            yield folder
            if folder == root or root not in folder.parents:
                break
            folder = folder.parent


def _numbers(path: Path) -> list[int | None]:
    """The numbers in a control file; ``max`` and -1 mean no limit (None)."""
    try:
        return [int(part) if part.isdigit() else None for part in path.read_text().split()]
    except OSError:
        return []


def _physical_memory() -> int:
    if sys.platform == "win32":
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in ("total", "free", "a", "b", "c", "d", "e")
            ]

        status = Status(length=ctypes.sizeof(Status))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.total)
        return 4 * 2**30
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        return 4 * 2**30


def memory_available() -> int:
    """Bytes this process may use: the container's limit, or the machine's memory."""
    limits = [_physical_memory()]
    for folder in _cgroup_dirs("memory"):
        for name in ("memory.max", "memory.limit_in_bytes"):
            limits += [n for n in _numbers(folder / name) if n]
    return min(limits)


def processors_available() -> int:
    try:
        count = len(os.sched_getaffinity(0))
    except AttributeError:  # Windows and macOS
        count = os.cpu_count() or 1
    for folder in _cgroup_dirs("cpu"):
        quota = _numbers(folder / "cpu.max") or (
            _numbers(folder / "cpu.cfs_quota_us") + _numbers(folder / "cpu.cfs_period_us")
        )
        if len(quota) == 2 and quota[0] and quota[1]:
            count = min(count, max(1, round(quota[0] / quota[1])))
    return count


@lru_cache(maxsize=8)
def _total(configured: str) -> int:
    available = memory_available()
    total = parse_size(configured)
    if configured and not total:
        logger.warning("ATOM_COMPARE_MEMORY=%r is not a size such as 8GB; ignored.", configured)
    total = total or available // 2
    logger.info(
        "Comparisons share %d MB of the %d MB this server may use, %d processor(s); temporary data goes to %s.",
        total // MB, available // MB, processors_available(), spill_root(),
    )
    return total


def total_memory() -> int:
    """Bytes for all comparisons together."""
    return _total(os.environ.get("ATOM_COMPARE_MEMORY", "").strip())


def spill_root() -> str:
    root = os.environ.get("ATOM_SPILL_DIR", "").strip() or tempfile.gettempdir()
    os.makedirs(root, exist_ok=True)
    _warn_if_in_memory(root)
    return root


@lru_cache(maxsize=8)
def _warn_if_in_memory(root: str) -> None:
    """Temporary files in a tmpfs use the memory they are meant to save."""
    try:
        mounts = [line.split()[1:3] for line in _PROC_MOUNTS.read_text().splitlines()]
    except OSError:
        return
    folder = os.path.realpath(root)
    inside = [(len(point), kind) for point, kind in mounts
              if folder == point or folder.startswith(point.rstrip("/") + "/")]
    if inside and max(inside, key=lambda item: item[0])[1] in ("tmpfs", "ramfs"):
        logger.warning(
            "Temporary folder %s is kept in memory, so large comparisons still use memory. "
            "Set ATOM_SPILL_DIR to a folder on disk.", root,
        )


# ----------------------------------------------------------------------
# Sharing it
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class Share:
    memory: int
    threads: int
    everything: bool  # no other comparison holds memory


def _lock_dir() -> Path:
    user = getattr(os, "getuid", lambda: "")()
    folder = Path(tempfile.gettempdir()) / f"atom_compare_memory{user}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _take_free(folder: Path, count: int, held: list[int]) -> None:
    """Add the locks that are free now to ``held``, up to ``count``."""
    for index in range(count):
        fd = _try_acquire(folder / f"unit-{index}.lock")
        if fd is not None:
            held.append(fd)


@contextlib.contextmanager
def reserve(limit: str | None = None, *, everything: bool = False) -> Iterator[Share]:
    """Hold a share of the memory; waits while other comparisons hold it all.

    A comparison takes half of what is free, so one that runs alone is quick and
    the next ones still find room. ``limit`` asks for a fixed amount.
    """
    total = total_memory()
    unit = max(SMALLEST_UNIT, total // MOST_UNITS)
    count = max(1, total // unit)
    fixed = parse_size(limit)
    wanted = count if everything else min(count, -(-fixed // unit)) if fixed else 0

    folder = _lock_dir()
    held: list[int] = []
    queue: int | None = None
    started = logged = time.monotonic()
    try:
        while True:
            if not wanted:
                _take_free(folder, count, held)
                if held:
                    for fd in held[(len(held) + 1) // 2:]:
                        _release(fd)
                    del held[(len(held) + 1) // 2:]
                    break
            else:
                # One at a time collects several units and keeps them while it
                # waits for the rest. Two would wait for each other forever.
                if queue is None:
                    queue = _try_acquire(folder / "queue.lock")
                if queue is not None:
                    _take_free(folder, count, held)
                    for fd in held[wanted:]:
                        _release(fd)
                    del held[wanted:]
                    if len(held) == wanted:
                        _release(queue)
                        queue = None
                        break
            now = time.monotonic()
            if now - logged >= _LOG_WAIT_SECONDS:
                logged = now
                logger.info("Waiting %.0f s for memory that other comparisons use.", now - started)
            time.sleep(_POLL_SECONDS)
        waited = time.monotonic() - started
        if waited > 1:
            logger.info("Waited %.1f s for memory that other comparisons used.", waited)
        memory = fixed or min(total, len(held) * unit)
        threads = max(1, min(processors_available(), memory // BYTES_PER_THREAD))
        yield Share(memory, threads, len(held) == count)
    finally:
        for fd in held:
            _release(fd)
        if queue is not None:
            _release(queue)


def set_limits(con, memory: int, threads: int) -> None:
    con.execute(f"SET memory_limit = '{max(1, memory // MB)}MiB'")
    con.execute(f"SET threads = {threads}")


def run_with_memory(con, work: Callable[[], T], limit: str | None = None) -> T:
    """``work()`` on ``con`` within a share of the memory. When that is too
    little it runs once more with all of it, unless ``limit`` fixes the amount."""
    with reserve(limit) as share:
        set_limits(con, share.memory, share.threads)
        try:
            return work()
        except duckdb.OutOfMemoryException as exc:
            if limit or share.everything:
                raise CompareMemoryExceeded(share.memory // MB, bool(limit)) from exc
            logger.warning(
                "A comparison needs more than its %d MB; it runs again with all memory for comparisons.",
                share.memory // MB,
            )
    with reserve(everything=True) as share:
        set_limits(con, share.memory, max(1, share.threads // 2))
        try:
            return work()
        except duckdb.OutOfMemoryException as exc:
            raise CompareMemoryExceeded(share.memory // MB, False) from exc
