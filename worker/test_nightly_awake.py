"""The desk cannot work overnight if macOS sleeps after one minute."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import live_watch as lw  # noqa: E402


def test_empty_desk_stays_awake_during_the_overnight_window():
    assert lw.should_hold_awake({}, datetime(2026, 9, 7, 2, 0))
    assert lw.should_hold_awake({}, datetime(2026, 9, 7, 8, 30))



def test_ac_assertion_cannot_wait_for_an_evening_python_timer():
    """A Mac asleep at 10:01 cannot run Python at 18:00 to re-arm itself.

    Without root permission for a scheduled pmset wake, the assertion must
    stay alive whenever the watcher is alive. caffeinate -s is AC-only, so
    this does not prevent battery sleep or deliberately drain the battery.
    """
    assert lw.should_hold_awake({}, datetime(2026, 9, 7, 14, 0))


def test_queued_work_stays_awake_at_any_hour():
    state = {"queue": [{"login": "gofns", "vod": "123"}]}
    assert lw.should_hold_awake(state, datetime(2026, 9, 7, 14, 0))


def test_live_stream_stays_awake_at_any_hour():
    state = {"live": {"gofns": {"seenAt": "now"}}}
    assert lw.should_hold_awake(state, datetime(2026, 9, 7, 14, 0))


def test_ac_only_caffeinate_is_started_for_work(monkeypatch):
    calls = []

    class Proc:
        pid = 4321

        def poll(self):
            return None

    monkeypatch.setattr(lw, "_CAFFEINATE_PROC", None, raising=False)
    monkeypatch.setattr(
        lw.subprocess, "Popen",
        lambda argv, **kw: calls.append((argv, kw)) or Proc())

    assert lw.maintain_wake_assertion(
        {"queue": [{"login": "gofns", "vod": "123"}]},
        datetime(2026, 9, 7, 14, 0))
    argv, kwargs = calls[0]
    assert argv[:2] == ["/usr/bin/caffeinate", "-s"]
    assert "-i" not in argv, "must not deliberately drain the battery"
    assert "-w" in argv



def test_poll_loop_maintains_the_assertion_before_work():
    """Defining a helper is useless unless the unattended entry point calls it."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(lw.main).strip())
    calls = [n.func.id for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    assert "maintain_wake_assertion" in calls
    assert calls.index("maintain_wake_assertion") < calls.index("drain_queue")


def test_linux_cloud_does_not_try_to_launch_macos_caffeinate(monkeypatch):
    monkeypatch.setattr(lw.sys, "platform", "linux")
    monkeypatch.setattr(
        lw.subprocess, "Popen",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("Linux tried to launch /usr/bin/caffeinate")))
    assert not lw.maintain_wake_assertion({})


def test_ac_power_is_detected_from_pmset(monkeypatch):
    class Result:
        stdout = "Now drawing from 'AC Power'\n -InternalBattery-0 100%; charged"

    monkeypatch.setattr(lw.subprocess, "run", lambda *a, **k: Result())
    assert lw.on_ac_power()


def test_battery_power_is_not_ac(monkeypatch):
    class Result:
        stdout = "Now drawing from 'Battery Power'\n -InternalBattery-0 73%"

    monkeypatch.setattr(lw.subprocess, "run", lambda *a, **k: Result())
    assert not lw.on_ac_power()


def test_clip_prepass_waits_for_ac_without_consuming_its_daily_stamp(monkeypatch):
    state = {}
    monkeypatch.setenv("VQD_REQUIRE_AC", "1")
    monkeypatch.setattr(lw, "on_ac_power", lambda: False)
    monkeypatch.setattr(lw, "save_state", lambda *a, **k: None)
    monkeypatch.setattr(
        lw.subprocess, "run",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("clip transcription started on battery")))

    assert lw.run_clip_prepass(state, datetime(2026, 9, 7, 8, 0)) == []
    assert "clipPrepassOn" not in state, "battery skip consumed today's pass"

