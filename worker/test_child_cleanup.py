"""Stopping the watcher must stop its downloads.

launchd unloading the agent left yt-dlp and ffmpeg running. The restart's
catch-up queued the same VOD, so TWO downloads of s0m's 4h15m stream ran at
once and the run failed:

    ERROR vqd.live: pipeline failed for s0mcs
    WARNING vqd.live: s0mcs VOD 2864081219 failed; queued for retry

`ps` at that moment: two ffmpeg at ~60% CPU, two yt-dlp, and one of the parent
pythons with PPID 1 — orphaned, 4m34s old, from a watcher that no longer
existed.

This is the same shape as the orphaned-ffmpeg bug fixed in audio.py, in a
second place. subprocess kills only the direct child; here the direct child is
a python wrapper and the network work is two levels below it. So the child
gets its own process group and the group is killed on SIGTERM, SIGINT, and
normal exit.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import live_watch  # noqa: E402


def test_a_child_is_started_in_its_own_process_group(monkeypatch):
    """Without start_new_session the group kill hits the watcher itself."""
    captured = {}

    class FakeProc:
        pid = 4242
        returncode = 0

        def communicate(self):
            return ("ok", "")

    def fake_popen(cmd, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(live_watch.subprocess, "Popen", fake_popen)
    live_watch.process("123", "tenz")

    assert captured.get("start_new_session") is True


def test_the_child_is_tracked_then_released(monkeypatch):
    """A finished child must not stay in the kill set forever."""
    class FakeProc:
        pid = 4243
        returncode = 0

        def communicate(self):
            assert any(p.pid == 4243 for p in live_watch._CHILDREN), \
                "the child was never tracked, so shutdown cannot kill it"
            return ("ok", "")

    monkeypatch.setattr(live_watch.subprocess, "Popen",
                        lambda cmd, **kw: FakeProc())
    live_watch.process("123", "tenz")

    assert not any(p.pid == 4243 for p in live_watch._CHILDREN)


def test_terminate_children_survives_a_dead_child():
    """A child that already exited must not raise during shutdown."""
    class Gone:
        pid = 999999

    live_watch._CHILDREN.add(Gone())
    try:
        live_watch._terminate_children()   # must not raise
    finally:
        live_watch._CHILDREN.clear()


def test_a_real_grandchild_dies_with_the_group():
    """The actual mechanism, with real processes.

    A python parent spawns `sleep`, exactly the shape of run_batch spawning
    yt-dlp. Killing the parent's GROUP must take the sleep with it; killing
    only the parent would leave it running, which is the bug.
    """
    script = textwrap.dedent("""
        import subprocess, time
        subprocess.Popen(["sleep", "60"])
        time.sleep(60)
    """)
    parent = subprocess.Popen([sys.executable, "-c", script],
                              start_new_session=True)
    time.sleep(1.5)
    group = os.getpgid(parent.pid)   # capture before the kill: once the group
                                     # is gone, getpgid raises

    grandchildren = subprocess.run(
        ["pgrep", "-g", str(group)],
        capture_output=True, text=True).stdout.split()
    assert len(grandchildren) >= 2, "the test did not create a grandchild"

    os.killpg(group, signal.SIGTERM)
    time.sleep(1.5)

    still_alive = subprocess.run(
        ["pgrep", "-g", str(group)],
        capture_output=True, text=True).stdout.split()
    assert not still_alive, f"orphans survived the group kill: {still_alive}"

    parent.wait(timeout=10)
