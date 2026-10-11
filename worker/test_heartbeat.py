"""A watcher that is down looks exactly like a quiet night.

The editor asked why he had seen nothing, having watched zellsis and johnqt
stream. Investigating found the watcher had been UNLOADED during a deploy and
never reloaded — it was down for roughly nine hours, and the only symptom was
the absence of output, which is indistinguishable from having nothing to do.

Both states produce: no log lines, no deck, no error.

The heartbeat separates them. Every poll records a timestamp whether or not
anything happened, so `--status` can say "last poll 4 minutes ago" or "STALE".
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import live_watch  # noqa: E402
from live_watch import status_report, write_heartbeat  # noqa: E402


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    return {}


def test_a_poll_records_a_heartbeat_even_with_nothing_live(state):
    """Nothing live is the COMMON case; it must still prove liveness."""
    write_heartbeat(state, {})
    assert state["heartbeat"]
    assert state["heartbeatLive"] == []


def test_the_heartbeat_records_who_is_live(state):
    write_heartbeat(state, {"tenz": {}, "inspire": {}})
    assert state["heartbeatLive"] == ["inspire", "tenz"]


def test_status_reports_a_fresh_heartbeat_as_ok(state):
    write_heartbeat(state, {"tenz": {}})
    report = status_report(state)
    assert "[OK]" in report
    assert "tenz" in report


def test_status_flags_a_stale_heartbeat(state):
    """This is the whole point: nine hours of silence must be visible."""
    old = datetime.now(timezone.utc) - timedelta(hours=9)
    state["heartbeat"] = old.isoformat()
    report = status_report(state)
    assert "STALE" in report
    assert "agent" in report.lower()


def test_status_says_so_when_it_has_never_polled(state):
    assert "NEVER POLLED" in status_report(state)


def test_status_survives_a_corrupt_timestamp(state):
    state["heartbeat"] = "sometime last tuesday"
    assert "unparseable" in status_report(state)


def test_status_shows_a_deck_that_was_built_but_not_shown(state):
    """The 13:05 failure: 5 cards built, never opened, no complaint."""
    state.update({
        "heartbeat": datetime.now(timezone.utc).isoformat(),
        "lastDeck": "/Users/x/vqd-clips/sep02.html",
        "lastDeckCards": 5,
        "lastDeckAt": "2026-09-02T12:05:56",
    })
    report = status_report(state)
    assert "sep02.html" in report
    assert "5 cards" in report
    assert "NOT SHOWN" in report


def test_status_confirms_a_deck_that_was_shown(state):
    state.update({
        "heartbeat": datetime.now(timezone.utc).isoformat(),
        "lastDeck": "/Users/x/vqd-clips/sep02.html",
        "lastDeckCards": 5,
        "openedFingerprint": "sep02.html:1234:99",
    })
    assert "opened in Chrome: yes" in status_report(state)


def test_status_lists_the_retry_queue_and_skips(state):
    """A VOD stuck in retry is a reason for silence the editor can act on."""
    state.update({
        "heartbeat": datetime.now(timezone.utc).isoformat(),
        "failed": [{"login": "ardiis", "vod": "1", "attempts": 2}],
        "skipped": [{"login": "inspire", "vod": "2", "reason": "subscriber-only"}],
    })
    report = status_report(state)
    assert "ardiis" in report and "attempt 2" in report
    assert "inspire" in report and "subscriber-only" in report


def test_a_busy_watcher_is_not_reported_as_stale(state):
    """A 40-minute transcription blocks the poll loop by design.

    The monitor showed "last poll: 10 min ago [STALE — is the agent loaded?]"
    while the watcher was healthily downloading s0m's stream. A false alarm in
    the one tool built to tell a dead watcher from a quiet night is worse than
    no alarm at all.
    """
    from datetime import datetime, timedelta, timezone

    old = datetime.now(timezone.utc) - timedelta(minutes=25)
    state["heartbeat"] = old.isoformat()
    state["heartbeatWork"] = "s0mcs (2864081219)"

    report = status_report(state)
    assert "BUSY" in report
    assert "s0mcs" in report
    assert "STALE" not in report


def test_a_genuinely_stale_watcher_still_alarms(state):
    """The guard must not swallow the case it was built for."""
    from datetime import datetime, timedelta, timezone

    old = datetime.now(timezone.utc) - timedelta(minutes=90)
    state["heartbeat"] = old.isoformat()
    state.pop("heartbeatWork", None)

    assert "STALE" in status_report(state)


def test_the_work_marker_is_cleared_when_the_job_finishes(state, monkeypatch):
    """A stuck marker would hide a real outage forever."""
    monkeypatch.setattr(live_watch, "process_with_retry", lambda *a, **k: True)
    monkeypatch.setattr(live_watch, "already_processed", lambda v: False)
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])

    live_watch.enqueue(state, "tenz", "1")
    live_watch.drain_queue(state)

    assert "heartbeatWork" not in state


def test_a_stale_busy_claim_reads_as_dead(state):
    """A killed watcher kept saying "BUSY - transcribing s0mcs" for 12 hours.

    heartbeatWork is set when a long transcription starts and cleared when it
    ends, so a watcher killed mid-run leaves it set forever. The fix that
    stopped false STALE warnings then hid a genuinely dead watcher, and no
    deck was built overnight.
    """
    old = (datetime.now(timezone.utc) - timedelta(minutes=737)).isoformat()
    report = live_watch.status_report(
        {"heartbeat": old, "heartbeatWork": "s0mcs (2864081219)"})
    assert "DEAD" in report, report
    assert "BUSY" not in report.split("DEAD")[0], "still claims to be busy"


def test_a_fresh_busy_claim_is_still_trusted(state):
    """Real transcription must not be reported as dead."""
    recent = (datetime.now(timezone.utc) - timedelta(minutes=25)).isoformat()
    report = live_watch.status_report(
        {"heartbeat": recent, "heartbeatWork": "s0mcs (2864081219)"})
    assert "BUSY" in report
    assert "DEAD" not in report


def test_the_busy_window_covers_a_full_queue(state):
    """Two queued VODs at ~40 min each must not trip the dead threshold."""
    assert live_watch.BUSY_CLAIM_MAX_MINUTES > 2 * 40


def test_finishing_work_does_not_rewind_the_heartbeat(state, monkeypatch):
    """The final queue save used a stale dict and erased live heartbeats.

    Reproduced after a successful 64-minute FNS run: the process was alive and
    sleeping normally, but --status immediately said "66 min STALE" because
    save_state(state) rewrote the heartbeat thread's fresh timestamp with the
    one captured when work began.
    """
    during_work = "2099-01-01T00:00:00+00:00"
    state["queue"] = [{"login": "gofns", "vod": "123"}]

    def work(vod, login, old_state):
        fresh = live_watch.load_state()
        fresh["heartbeat"] = during_work
        live_watch.save_state(fresh)
        return True

    monkeypatch.setattr(live_watch, "process_with_retry", work)
    live_watch.drain_queue(state)

    assert live_watch.load_state()["heartbeat"] == during_work


def test_a_long_poll_gap_runs_catch_up(monkeypatch):
    old = datetime.now(timezone.utc) - timedelta(minutes=25)
    state = {"lastPoll": old.isoformat()}
    calls = []
    monkeypatch.setattr(
        live_watch, "catch_up",
        lambda client, st: calls.append(client) or ["gofns"])

    assert live_watch.catch_up_if_poll_gap("client", state) == ["gofns"]
    assert calls == ["client"]


def test_tick_records_a_separate_last_poll_clock(state, monkeypatch):
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["gofns"])
    monkeypatch.setattr(live_watch, "poll_live", lambda client, logins: {})

    live_watch.tick("client", state, settle_minutes=1)

    assert state.get("lastPoll"), "heartbeat exists, but actual poll time was lost"


def test_main_checks_for_a_gap_before_the_next_poll():
    import inspect
    source = inspect.getsource(live_watch.main)
    assert "catch_up_if_poll_gap(client, state)" in source
    assert source.index("catch_up_if_poll_gap(client, state)") < source.index(
        "tick(client, state, args.settle)", source.index("while True"))

