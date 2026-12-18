"""How much memory comparisons may use, and how they share it."""
from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import duckdb
import pandas as pd
import pytest

from etl_framework.exceptions import CompareMemoryExceeded
from etl_framework.reconciliation import compare_memory as memory
from etl_framework.reconciliation.backends.duckdb_backend import DuckDBBackend

GB = 2**30


@pytest.fixture(autouse=True)
def own_locks(tmp_path, monkeypatch):
    """Other tests that run at the same time use the real lock files."""
    monkeypatch.setattr(memory, "_lock_dir", lambda: tmp_path)
    monkeypatch.setattr(memory, "_POLL_SECONDS", 0.005)
    monkeypatch.delenv("ATOM_COMPARE_MEMORY", raising=False)
    monkeypatch.delenv("ATOM_SPILL_DIR", raising=False)
    for cached in (memory._total, memory._warn_if_in_memory):
        cached.cache_clear()
    yield
    memory._total.cache_clear()


@pytest.fixture()
def machine(tmp_path, monkeypatch):
    """A Linux machine with 64 GB and 16 processors; tests add container limits."""
    root = tmp_path / "cgroup"
    root.mkdir()
    monkeypatch.setattr(memory, "_CGROUP_ROOT", root)
    monkeypatch.setattr(memory, "_PROC_CGROUP", tmp_path / "self-cgroup")
    monkeypatch.setattr(memory, "_physical_memory", lambda: 64 * GB)
    monkeypatch.setattr(memory.os, "sched_getaffinity", lambda pid: set(range(16)), raising=False)

    def write(files: dict[str, str], group: str = "0::/"):
        (tmp_path / "self-cgroup").write_text(group + "\n")
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text + "\n")
    return write


@pytest.mark.parametrize("text,size", [
    ("4GB", 4 * 10**9), ("512MiB", 512 * 2**20), ("12.7 GiB", int(12.7 * GB)), ("1024", 1024), ("2g", 2 * 10**9),
    ("", None), (None, None), ("lots", None), ("-1GB", None),
])
def test_parse_size(text, size):
    assert memory.parse_size(text) == size


@pytest.mark.parametrize("files,group,expected", [
    ({}, "0::/", (64 * GB, 16)),
    ({"memory.max": "max", "cpu.max": "max 100000"}, "0::/", (64 * GB, 16)),
    ({"memory.max": str(2 * GB), "cpu.max": "200000 100000"}, "0::/", (2 * GB, 2)),
    ({"memory.max": str(2 * GB), "cpu.max": "50000 100000"}, "0::/", (2 * GB, 1)),
    # The limit is on a parent group, as for a systemd service or a Kubernetes pod.
    ({"pod/memory.max": str(3 * GB), "pod/app/memory.max": "max", "pod/cpu.max": "400000 100000"},
     "0::/pod/app", (3 * GB, 4)),
    # cgroup v1; the huge number is how it writes "no limit".
    ({"memory/job/memory.limit_in_bytes": str(GB), "cpu/cpu.cfs_quota_us": "300000", "cpu/cpu.cfs_period_us": "100000"},
     "5:memory:/job\n3:cpu,cpuacct:/", (GB, 3)),
    ({"memory/memory.limit_in_bytes": "9223372036854771712", "cpu/cpu.cfs_quota_us": "-1",
      "cpu/cpu.cfs_period_us": "100000"}, "5:memory:/", (64 * GB, 16)),
])
def test_finds_the_limit_of_the_container(machine, files, group, expected):
    machine(files, group)
    assert (memory.memory_available(), memory.processors_available()) == expected


def test_this_machine_has_plausible_sizes():
    assert memory._physical_memory() > GB // 2
    assert memory.processors_available() >= 1


def test_half_of_the_memory_unless_set(machine, monkeypatch, caplog):
    machine({"memory.max": str(2 * GB)})
    with caplog.at_level(logging.INFO):
        assert memory.total_memory() == GB
    assert "Comparisons share 1024 MB of the 2048 MB" in caplog.text
    monkeypatch.setenv("ATOM_COMPARE_MEMORY", "1.5GiB")
    assert memory.total_memory() == 1.5 * GB
    monkeypatch.setenv("ATOM_COMPARE_MEMORY", "plenty")
    with caplog.at_level(logging.WARNING):
        assert memory.total_memory() == GB
    assert "not a size" in caplog.text


def test_shares_get_smaller_and_never_exceed_the_total(machine):
    machine({"memory.max": str(4 * GB)})  # 2 GB for comparisons, 8 units
    with memory.reserve() as first, memory.reserve() as second, memory.reserve() as third, memory.reserve() as fourth:
        sizes = [s.memory // memory.MB for s in (first, second, third, fourth)]
        assert sizes == [1024, 512, 256, 256]
        assert [s.threads for s in (first, second, third, fourth)] == [8, 4, 2, 2]
    with memory.reserve() as again:
        assert again.memory == GB


def test_many_at_once_stay_within_the_total(machine):
    machine({"memory.max": str(2 * GB)})
    lock, now, highest = threading.Lock(), 0, 0

    def compare(index):
        nonlocal now, highest
        with memory.reserve("400MiB" if index % 5 == 0 else None) as share:
            with lock:
                now += share.memory
                highest = max(highest, now)
            time.sleep(0.01)
            with lock:
                now -= share.memory

    with ThreadPoolExecutor(12) as pool:
        list(pool.map(compare, range(40)))
    assert now == 0
    assert GB // 2 < highest <= GB


def test_waits_until_memory_is_free(machine):
    machine({"memory.max": str(GB // 2)})  # one unit
    entered = threading.Event()

    def second():
        with memory.reserve():
            entered.set()

    with memory.reserve() as share:
        assert share.everything
        thread = threading.Thread(target=second)
        thread.start()
        assert not entered.wait(0.15)
    assert entered.wait(5)
    thread.join()


def test_two_that_need_everything_do_not_block_each_other(machine):
    machine({"memory.max": str(4 * GB)})
    done = []

    def whole(_):
        for _ in range(5):
            with memory.reserve(everything=True) as share:
                assert share.memory == 2 * GB
                done.append(1)

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(whole, range(3)))
    assert len(done) == 15


def test_a_fixed_limit_is_used_as_given(machine):
    machine({"memory.max": str(4 * GB)})
    with memory.reserve("600MiB") as share:
        assert share.memory == 600 * memory.MB
        with memory.reserve() as rest:  # 3 of 8 units are taken
            assert rest.memory == 768 * memory.MB
    with memory.reserve("64GB") as share:
        assert share.memory == 64 * 10**9 and share.everything


def test_memory_is_shared_between_server_processes(machine, tmp_path):
    """Also: a process that dies gives its memory back."""
    machine({"memory.max": str(GB // 2)})
    child = subprocess.Popen(
        [sys.executable, "-c", (
            "import sys, time, pathlib\n"
            "from etl_framework.reconciliation import compare_memory as m\n"
            "m._lock_dir = lambda: pathlib.Path(sys.argv[1])\n"
            "with m.reserve(everything=True):\n"
            "    print('held', flush=True); time.sleep(60)\n"
        ), str(tmp_path)],
        stdout=subprocess.PIPE, text=True,
    )
    entered = threading.Event()

    def mine():
        with memory.reserve():
            entered.set()

    try:
        assert child.stdout.readline().strip() == "held"
        thread = threading.Thread(target=mine)
        thread.start()
        assert not entered.wait(0.2)
    finally:
        child.kill()
        child.wait()
    assert entered.wait(10)
    thread.join()


def test_too_little_memory_is_tried_again_with_all_of_it(machine, caplog):
    machine({"memory.max": str(4 * GB)})
    con, seen = duckdb.connect(), []

    def work():
        seen.append(con.execute("SELECT current_setting('memory_limit')").fetchone()[0])
        if len(seen) == 1:
            raise duckdb.OutOfMemoryException("too small")
        return "result"

    assert memory.run_with_memory(con, work) == "result"
    assert seen == ["1.0 GiB", "2.0 GiB"]
    assert "runs again" in caplog.text


@pytest.mark.parametrize("limit,advice", [("300MiB", "DuckDB Memory Limit"), (None, "ATOM_COMPARE_MEMORY")])
def test_the_error_says_what_to_change(machine, limit, advice):
    machine({"memory.max": str(4 * GB)})

    def work():
        raise duckdb.OutOfMemoryException("too small")

    with pytest.raises(CompareMemoryExceeded, match=advice):
        memory.run_with_memory(duckdb.connect(), work, limit)


def test_in_memory_duckdb_comparisons_take_a_share(monkeypatch):
    limits = []
    original = memory.set_limits
    monkeypatch.setattr(memory, "set_limits", lambda con, *a: (limits.append(a), original(con, *a)))
    frame = pd.DataFrame({"id": [1, 2], "v": [1, 2]})
    assert DuckDBBackend(["id"]).compare_with_counts(frame, frame).matched_count == 2
    assert len(limits) == 1


def test_temporary_folder(monkeypatch, tmp_path, caplog):
    folder = tmp_path / "disk" / "spill"
    monkeypatch.setenv("ATOM_SPILL_DIR", str(folder))
    assert memory.spill_root() == str(folder) and folder.is_dir()
    mounts = tmp_path / "mounts"
    monkeypatch.setattr(memory, "_PROC_MOUNTS", mounts)
    monkeypatch.setattr(memory.os.path, "realpath", lambda p: "/tmp/atom")
    for kind, warned in (("ext4", False), ("tmpfs", True)):
        caplog.clear()
        memory._warn_if_in_memory.cache_clear()
        mounts.write_text(f"overlay / overlay rw 0 0\nx /tmp {kind} rw 0 0\ntmpfs /dev tmpfs rw 0 0\n")
        memory.spill_root()
        assert ("kept in memory" in caplog.text) is warned
