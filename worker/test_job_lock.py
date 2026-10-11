"""Two runs on one VOD, and the good result was destroyed.

johnqt produced 5 cards from a manual run. The watcher had been working the
same VOD independently and finished at 20:13 with 0 cards, writing the same
path — /tmp/c-johnqtcs-2864635774.json — so the 5 cards were simply gone. The
deck built minutes later carried FNS and ShahZaM only, and nothing anywhere
said johnqt had been dropped.

Both runs did their work correctly. The bug is that the cards path is derived
from login+vod, so concurrent runs collide and the last writer wins.

The download lock does not cover this: it is released as soon as audio lands,
while quote selection and card writing happen afterwards. This lock spans the
whole job.

Non-blocking on purpose. If another process owns the VOD, waiting to redo the
same 40 minutes of GPU work helps nobody — the second run stands down and
says so.
"""

from __future__ import annotations

import multiprocessing
import sys
import time
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import run_batch  # noqa: E402


def hold_job_lock(lock_file, started, release):
    """Child process: hold a VOD's job lock."""
    import fcntl
    h = open(lock_file, "a+")
    fcntl.flock(h, fcntl.LOCK_EX)
    started.set()
    release.wait(timeout=30)
    fcntl.flock(h, fcntl.LOCK_UN)
    h.close()


def test_the_lock_path_is_per_vod(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    a = run_batch.Job(login="johnqtcs", vod_id="111")
    b = run_batch.Job(login="johnqtcs", vod_id="222")
    c = run_batch.Job(login="shahzam", vod_id="111")
    assert a.lock_path != b.lock_path, "same streamer, different VOD"
    assert a.lock_path != c.lock_path, "same VOD id, different streamer"


def test_a_second_run_stands_down_instead_of_overwriting(tmp_path, monkeypatch):
    """THE regression: two runs, one cards file, five cards lost."""
    monkeypatch.setenv("HOME", str(tmp_path))
    job = run_batch.Job(login="johnqtcs", vod_id="2864635774")
    lock_file = job.lock_path

    ctx = multiprocessing.get_context("spawn")
    started, release = ctx.Event(), ctx.Event()
    holder = ctx.Process(target=hold_job_lock,
                         args=(str(lock_file), started, release))
    holder.start()
    try:
        assert started.wait(timeout=30), "holder never acquired"

        result = {"login": "johnqtcs", "vod": "2864635774",
                  "ok": False, "why": "", "cards": 0}
        with run_batch.job_lock(job, result):
            pass

        assert result["why"], "second run proceeded and would overwrite"
        assert "another process" in result["why"]
        assert not result["ok"], "standing down must not be reported as success"
    finally:
        release.set()
        holder.join(timeout=30)


def test_the_lock_is_released_for_the_next_run(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    job = run_batch.Job(login="tenz", vod_id="999")

    first = {"why": ""}
    with run_batch.job_lock(job, first):
        pass
    assert not first["why"]

    second = {"why": ""}
    with run_batch.job_lock(job, second):
        pass
    assert not second["why"], "lock was not released"


def test_an_exception_releases_the_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    job = run_batch.Job(login="tenz", vod_id="888")

    with pytest.raises(ValueError):
        with run_batch.job_lock(job, {"why": ""}):
            raise ValueError("boom")

    after = {"why": ""}
    with run_batch.job_lock(job, after):
        pass
    assert not after["why"], "a crash left the lock held"


def test_different_vods_do_not_block_each_other(tmp_path, monkeypatch):
    """Serialising per VOD, not globally — the queue must keep moving."""
    monkeypatch.setenv("HOME", str(tmp_path))
    a = run_batch.Job(login="gofns", vod_id="111")
    b = run_batch.Job(login="shahzam", vod_id="222")

    ra, rb = {"why": ""}, {"why": ""}
    with run_batch.job_lock(a, ra):
        with run_batch.job_lock(b, rb):
            pass
    assert not ra["why"] and not rb["why"]
