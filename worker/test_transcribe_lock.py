"""One transcription at a time, across PROCESSES — not just threads.

The overnight failure: the machine sat in 18.9GB of swap (of 19.4GB total)
for twelve hours. Two MLX transcriptions were running concurrently, each
burning six minutes of CPU across those twelve hours and producing nothing.
The watcher stopped polling for 734 minutes because the box had no memory
left to run in.

The guard was `threading.Semaphore(1)`, which only exists INSIDE one process.
A manual `run_batch.py` and the watcher's catch-up were two separate
processes, each with its own semaphore, so both happily transcribed at once.

The module docstring had said "concurrent MLX processes on unified memory
thrash rather than parallelise" since the beginning. The rule was known and
written down; the mechanism enforcing it only covered half the cases.

These tests spawn REAL subprocesses. A threading.Semaphore passes any
same-process test, so a same-process test would have proved nothing.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

from run_batch import TRANSCRIBE_LOCKFILE, transcribe_lock  # noqa: E402


def _holder_script(lockfile: Path, hold_seconds: float) -> str:
    """A separate process that grabs the lock and holds it."""
    return textwrap.dedent(f"""
        import sys, time, pathlib
        sys.path.insert(0, {str(WORKER)!r})
        import run_batch
        run_batch.TRANSCRIBE_LOCKFILE = pathlib.Path({str(lockfile)!r})
        with run_batch.transcribe_lock():
            print("ACQUIRED", flush=True)
            time.sleep({hold_seconds})
        print("RELEASED", flush=True)
    """)


@pytest.fixture
def lockfile(tmp_path, monkeypatch):
    path = tmp_path / "vqd-transcribe.lock"
    monkeypatch.setattr("run_batch.TRANSCRIBE_LOCKFILE", path)
    return path


def test_a_second_process_cannot_hold_the_lock_at_the_same_time(tmp_path):
    """THE regression. A threading.Semaphore passes nothing like this."""
    lock = tmp_path / "t.lock"
    holder = subprocess.Popen(
        [sys.executable, "-c", _holder_script(lock, 6)],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "ACQUIRED"

        # A different process asks for the same lock with no patience.
        second = subprocess.run(
            [sys.executable, "-c", textwrap.dedent(f"""
                import sys, pathlib
                sys.path.insert(0, {str(WORKER)!r})
                import run_batch
                run_batch.TRANSCRIBE_LOCKFILE = pathlib.Path({str(lock)!r})
                try:
                    with run_batch.transcribe_lock(timeout=1):
                        print("WRONGLY ACQUIRED")
                except TimeoutError:
                    print("CORRECTLY BLOCKED")
            """)],
            capture_output=True, text=True, timeout=60)
        assert "CORRECTLY BLOCKED" in second.stdout, second.stdout
    finally:
        holder.kill()
        holder.communicate(timeout=30)


def test_the_lock_is_released_for_the_next_process(tmp_path):
    """Serialised, not deadlocked — the second job must eventually run."""
    lock = tmp_path / "t.lock"
    holder = subprocess.Popen(
        [sys.executable, "-c", _holder_script(lock, 2)],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "ACQUIRED"
        started = time.monotonic()
        second = subprocess.run(
            [sys.executable, "-c", _holder_script(lock, 0)],
            capture_output=True, text=True, timeout=90)
        waited = time.monotonic() - started
        assert "ACQUIRED" in second.stdout
        assert waited >= 1.0, "it did not actually wait for the holder"
    finally:
        holder.kill()
        holder.communicate(timeout=30)


def test_a_crashed_holder_does_not_wedge_the_lock_forever(tmp_path):
    """kill -9 must not leave the desk unable to transcribe again.

    flock is held by the OS against the open file description, so it is
    released when the process dies however it dies. This pins that, because
    a lock that survives a crash would turn one bad night into every night.
    """
    lock = tmp_path / "t.lock"
    holder = subprocess.Popen(
        [sys.executable, "-c", _holder_script(lock, 60)],
        stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline().strip() == "ACQUIRED"
    holder.kill()
    holder.communicate(timeout=30)

    after = subprocess.run(
        [sys.executable, "-c", _holder_script(lock, 0)],
        capture_output=True, text=True, timeout=60)
    assert "ACQUIRED" in after.stdout, "the lock outlived its dead holder"


def test_the_lock_records_who_holds_it(lockfile):
    """So a wedged night can be diagnosed instead of guessed at."""
    import os

    with transcribe_lock():
        contents = lockfile.read_text().strip()
    assert str(os.getpid()) in contents


def test_the_lock_is_reentrant_across_sequential_jobs(lockfile):
    """Back-to-back jobs in one process must not deadlock."""
    for _ in range(3):
        with transcribe_lock(timeout=10):
            pass


def test_the_default_lockfile_path_does_not_depend_on_TMPDIR(monkeypatch):
    """launchd and a shell must lock the SAME file.

    tempfile.gettempdir() returns the per-user $TMPDIR (/var/folders/...) in a
    shell but falls back to /tmp when TMPDIR is unset — the launchd case. Two
    processes locking two different paths is not a lock, and it fails the same
    silent way as the threading.Semaphore it replaced.
    """
    import importlib

    monkeypatch.delenv("TMPDIR", raising=False)
    import run_batch
    importlib.reload(run_batch)
    without = run_batch.TRANSCRIBE_LOCKFILE

    monkeypatch.setenv("TMPDIR", "/var/folders/xx/some-per-user-dir/T/")
    importlib.reload(run_batch)
    with_tmpdir = run_batch.TRANSCRIBE_LOCKFILE

    assert without == with_tmpdir, (
        f"lock path moves with TMPDIR: {without} != {with_tmpdir}")
    assert with_tmpdir.is_absolute()
    assert "folders" not in str(with_tmpdir)
