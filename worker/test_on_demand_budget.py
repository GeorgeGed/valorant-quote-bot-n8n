"""An hour means an hour.

    "i will need those quotes about 1 hour after i say the word in chat"

The first on-demand run took 87 minutes against a 60-minute budget. Nothing
crashed; the deadline simply was not enforced.

    21:30  johnqt starting (26 min left)
    22:29  johnqt: 19 cards          <- 59 minutes later
    22:30  done in 87 min

Two independent causes:

1. `--timeout` on run_batch bounds each STEP — download, transcribe, select.
   Passing it the remaining 26 minutes permitted 26 per step, up to 78 for the
   job. A per-step timeout cannot express "stop at 22:03"; only the caller
   knows the deadline, so the caller has to hold the axe.

2. Nothing checked whether a VOD could finish before starting it. johnqt's
   4h08m needed ~59 minutes and was started with 26 left, so the remaining
   budget was spent on work that could not land.

The estimator matters more than it looks: under-estimating green-lights work
that gets killed having produced nothing, which is strictly worse than
skipping it. It errs high on purpose.
"""

from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import on_demand  # noqa: E402


# ------------------------------------------------------------- the estimator

# (label, vod minutes, minutes it ACTUALLY took, audio was cached)
MEASURED = [
    ("zellsis", 62, 6, True),
    ("thinkingmansvalo", 181, 16, True),
    ("johnqt", 248, 59, False),
    ("shahzam", 312, 74, False),
]


@pytest.mark.parametrize("label,vod_minutes,actual,cached", MEASURED)
def test_the_estimate_is_never_under_a_measured_run(label, vod_minutes,
                                                    actual, cached):
    """Erring low is the failure mode that costs a whole budget."""
    estimate = on_demand.estimate_minutes(vod_minutes, cached=cached)
    assert estimate >= actual, (
        f"{label}: estimated {estimate:.0f} min for work that took {actual}")


@pytest.mark.parametrize("label,vod_minutes,actual,cached", MEASURED)
def test_the_estimate_is_not_absurdly_high(label, vod_minutes, actual, cached):
    """An estimator that always says "too long" never processes anything."""
    estimate = on_demand.estimate_minutes(vod_minutes, cached=cached)
    assert estimate <= actual * 2.5 + 10, (
        f"{label}: estimated {estimate:.0f} min for work that took {actual}")


def test_the_historical_overrun_would_now_be_skipped():
    """THE regression: johnqt's 4h08m started with 26 minutes left."""
    needed = on_demand.estimate_minutes(248, cached=False)
    assert needed > 26, (
        "a 4h08m VOD would still be started with 26 minutes remaining")


def test_a_longer_vod_always_estimates_longer():
    previous = 0.0
    for minutes in (30, 60, 120, 240, 360):
        estimate = on_demand.estimate_minutes(minutes)
        assert estimate > previous
        previous = estimate


def test_cached_audio_is_cheaper_than_a_fresh_download():
    assert (on_demand.estimate_minutes(240, cached=True)
            < on_demand.estimate_minutes(240, cached=False))


# --------------------------------------------------------- the hard deadline

SLOW_CHILD = """
import sys, time
print("STARTED", flush=True)
time.sleep(600)          # far longer than any budget under test
print("FINISHED", flush=True)
"""


def test_a_run_is_killed_at_the_deadline(tmp_path, monkeypatch):
    """run_one must stop the work itself rather than trusting a step timeout."""
    fake = tmp_path / "run_batch.py"
    fake.write_text(SLOW_CHILD)
    monkeypatch.setattr(on_demand, "WORKER", tmp_path)
    # Lower the "not worth starting" floor so the test exercises the kill in
    # seconds rather than waiting out the real 5-minute minimum.
    monkeypatch.setattr(on_demand, "MIN_RUN_SECONDS", 2)

    started = time.monotonic()
    ok, cards = on_demand.run_one("tenz", "123", deadline=started + 5)
    elapsed = time.monotonic() - started

    assert not ok, "a killed run must not report success"
    assert cards == 0
    assert elapsed < 25, f"took {elapsed:.0f}s — the deadline was not enforced"


def test_a_run_with_no_budget_left_does_not_start(tmp_path, monkeypatch):
    fake = tmp_path / "run_batch.py"
    fake.write_text("print('SHOULD NOT RUN')")
    monkeypatch.setattr(on_demand, "WORKER", tmp_path)

    monkeypatch.setattr(on_demand, "MIN_RUN_SECONDS", 300)
    ok, cards = on_demand.run_one("tenz", "123",
                                  deadline=time.monotonic() + 60)
    assert not ok and cards == 0


def test_the_killed_run_leaves_no_orphans(tmp_path, monkeypatch):
    """The child spawns a grandchild; both must die with the deadline.

    run_batch spawns pipeline.py which spawns yt-dlp which spawns ffmpeg.
    Killing only the direct child leaves those holding the VOD's locks and
    racing the next run — a bug this system has already had twice.
    """
    fake = tmp_path / "run_batch.py"
    fake.write_text("""
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
print("STARTED", child.pid, flush=True)
time.sleep(600)
""")
    monkeypatch.setattr(on_demand, "WORKER", tmp_path)
    monkeypatch.setattr(on_demand, "MIN_RUN_SECONDS", 2)

    before = subprocess.run(["pgrep", "-f", "time.sleep(600)"],
                            capture_output=True, text=True).stdout.split()
    on_demand.run_one("tenz", "123", deadline=time.monotonic() + 5)
    time.sleep(3)
    after = subprocess.run(["pgrep", "-f", "time.sleep(600)"],
                           capture_output=True, text=True).stdout.split()

    leaked = set(after) - set(before)
    assert not leaked, f"orphaned processes survived the deadline: {leaked}"


def test_dead_wrapper_leader_does_not_hide_its_process_group(tmp_path, monkeypatch):
    """A crashed run_batch leader must not hide its surviving pipeline child."""
    info = tmp_path / "processes.txt"
    fake = tmp_path / "run_batch.py"
    fake.write_text(f"""
import os, pathlib, subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
pathlib.Path({str(info)!r}).write_text(f"{{os.getpgrp()}} {{child.pid}}")
""")
    monkeypatch.setattr(on_demand, "WORKER", tmp_path)
    monkeypatch.setattr(on_demand, "MIN_RUN_SECONDS", 1)

    group = child = None
    try:
        ok, cards = on_demand.run_one(
            "tenz", "123", deadline=time.monotonic() + 2)
        group, child = (int(value) for value in info.read_text().split())
        time.sleep(0.7)
        assert not ok and cards == 0
        with pytest.raises(OSError):
            os.kill(child, 0)
    finally:
        if info.exists():
            group, child = (int(value) for value in info.read_text().split())
            try:
                os.killpg(group, signal.SIGKILL)
            except OSError:
                pass


def test_post_kill_pipe_timeout_is_bounded_and_closed(monkeypatch):
    class StubbornProcess:
        pid = 424242
        returncode = None

        def __init__(self):
            self.stdout = io.StringIO()
            self.stderr = None
            self.stdin = None

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(["run_batch.py"], timeout or 0)

        def kill(self):
            self.returncode = -signal.SIGKILL

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(["run_batch.py"], timeout or 0)

        def poll(self):
            return self.returncode

    proc = StubbornProcess()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(os, "killpg", lambda *a: None)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    monkeypatch.setattr(on_demand, "MIN_RUN_SECONDS", 1)

    assert on_demand.run_one(
        "tenz", "123", deadline=time.monotonic() + 2
    ) == (False, 0)
    assert proc.stdout.closed


def test_sigterm_error_does_not_skip_sigkill(monkeypatch):
    class TimedOutProcess:
        pid = 424242
        returncode = -signal.SIGKILL

        def __init__(self):
            self.calls = 0
            self.stdout = io.StringIO()
            self.stderr = None
            self.stdin = None

        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired(["run_batch.py"], timeout or 0)
            return "", None

        def wait(self, timeout=None):
            return self.returncode

        def poll(self):
            return self.returncode

        def kill(self):
            return None

    process = TimedOutProcess()
    signals = []
    monkeypatch.setattr(on_demand, "MIN_RUN_SECONDS", 1)
    monkeypatch.setattr(on_demand.subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(on_demand.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(on_demand.time, "sleep", lambda seconds: None)

    def killpg(group, sig):
        signals.append(sig)
        if sig == signal.SIGTERM:
            raise OSError("interrupted TERM")

    monkeypatch.setattr(on_demand.os, "killpg", killpg)

    assert on_demand.run_one("tester", "123", time.monotonic() + 2) == (False, 0)
    assert signals == [signal.SIGTERM, signal.SIGKILL]


def test_unreaped_on_demand_wrapper_stays_registered(monkeypatch):
    class StuckProcess:
        pid = 424242
        returncode = None

        def __init__(self):
            self.stdout = io.StringIO("partial")
            self.stderr = None
            self.stdin = None

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(["run_batch.py"], timeout or 0)

        def poll(self):
            return None

        def kill(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(["run_batch.py"], timeout or 0)

    proc = StuckProcess()
    monkeypatch.setattr(on_demand, "MIN_RUN_SECONDS", 1)
    monkeypatch.setattr(on_demand.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(on_demand.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(on_demand.os, "killpg", lambda *args: None)
    monkeypatch.setattr(on_demand.time, "sleep", lambda seconds: None)

    try:
        assert on_demand.run_one("tester", "123", time.monotonic() + 2) == (False, 0)
        assert proc in getattr(on_demand, "_UNREAPED_RUNS", set())
    finally:
        getattr(on_demand, "_UNREAPED_RUNS", set()).clear()


def test_external_interrupt_still_reaps_the_process_group(monkeypatch):
    class InterruptedProcess:
        pid = 424242
        returncode = -signal.SIGKILL

        def __init__(self):
            self.stdout = io.StringIO("partial")
            self.stderr = None
            self.stdin = None
            self.calls = 0

        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise KeyboardInterrupt()
            return "", None

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -signal.SIGKILL

        def wait(self, timeout=None):
            return self.returncode

    proc = InterruptedProcess()
    signals = []
    monkeypatch.setattr(on_demand, "MIN_RUN_SECONDS", 1)
    monkeypatch.setattr(on_demand.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(on_demand.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(
        on_demand.os,
        "killpg",
        lambda group, sig: signals.append(sig),
    )
    monkeypatch.setattr(on_demand.time, "sleep", lambda seconds: None)

    with pytest.raises(KeyboardInterrupt):
        on_demand.run_one("tester", "123", time.monotonic() + 2)
    assert signals == [signal.SIGTERM, signal.SIGKILL]
    assert proc.stdout.closed


def test_on_demand_deck_step_timeout_fails_closed(monkeypatch, tmp_path):
    card = tmp_path / "c-tester-123.json"
    card.write_text('{"quotes": []}')
    deck_dir = tmp_path / "decks"
    monkeypatch.setattr(on_demand.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(on_demand.lw, "DECK_DIR", deck_dir)

    class TimedOut:
        pid = 424242
        returncode = -9

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(["collect_batches.py"], timeout or 1)

    proc = TimedOut()
    cleaned = []

    def old_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1)

    monkeypatch.setattr(on_demand.subprocess, "run", old_timeout)
    monkeypatch.setattr(on_demand.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(
        on_demand,
        "_stop_and_reap",
        lambda candidate: cleaned.append(candidate) or "",
    )
    assert on_demand.build_and_open("bounded", [card]) is None
    assert cleaned == [proc]


def test_on_demand_audits_enriched_artifact_before_render(monkeypatch, tmp_path):
    card = tmp_path / "c-tester-123.json"
    card.write_text('{"quotes": []}')
    deck_dir = tmp_path / "decks"
    calls = []

    monkeypatch.setattr(on_demand.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(on_demand.lw, "DECK_DIR", deck_dir)
    monkeypatch.setattr(on_demand.lw, "deck_card_count", lambda tag: 1)

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(args, **kwargs):
        if str(args[0]) == "open":
            return Done()
        script = Path(str(args[1])).name
        calls.append([str(item) for item in args])
        if "--out" in args:
            output = Path(str(args[args.index("--out") + 1]))
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text("{}" if output.suffix == ".json" else "deck")
        return Done()

    monkeypatch.setattr(
        on_demand,
        "_run_bounded",
        lambda args, deadline: fake_run(args),
    )
    monkeypatch.setattr(on_demand.subprocess, "run", lambda *a, **k: Done())

    assert on_demand.build_and_open("audited", [card]) is not None
    scripts = [Path(call[1]).name for call in calls]
    assert scripts == [
        "collect_batches.py",
        "enrich_cards.py",
        "verified_render.py",
    ]
    verified = calls[-1]
    assert "--transcripts-glob" in verified
    assert "/tmp/n-*.json" in verified
    assert "--transcript" in verified
    assert str(card) in verified


def test_on_demand_refuses_stale_intermediates_when_step_writes_nothing(
    monkeypatch, tmp_path
):
    card = tmp_path / "c-tester-123.json"
    card.write_text('{"quotes": []}')
    batches = tmp_path / "vqd-data" / "batches"
    batches.mkdir(parents=True)
    (batches / "same.json").write_text("stale plain")
    (batches / "same-full.json").write_text("stale full")
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    old_deck = deck_dir / "same.html"
    old_deck.write_text("last known good")
    calls = []

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(on_demand.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(on_demand.lw, "DECK_DIR", deck_dir)
    monkeypatch.setattr(on_demand.lw, "deck_card_count", lambda tag: 1)
    monkeypatch.setattr(
        on_demand,
        "_run_bounded",
        lambda args, deadline: calls.append(Path(str(args[1])).name) or Done(),
    )

    assert on_demand.build_and_open("same", [card]) is None
    assert calls == ["collect_batches.py"]
    assert old_deck.read_text() == "last known good"


def test_the_deck_build_reserve_is_real():
    """The budget must leave time to enrich and render, or the deck is late.

    Enrichment fetches two Flickr images per card and the render writes tens
    of megabytes; the first run took 60s for 41 cards.
    """
    assert on_demand.DECK_BUILD_RESERVE_SECONDS >= 300
