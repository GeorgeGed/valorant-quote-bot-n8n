"""A failed night must not disappear quietly.

The first unattended run failed twice over, and the second failure was the
worse one. TenZ's 11-hour VALORANT stream hit a download timeout, and the VOD
was then dropped from state entirely — no record, no retry, nothing in the
DB. One transient failure meant one permanently lost night, and the morning
looked exactly like a night with no streams.

Two rules come out of that:

  * A failure is remembered and retried, with a cap so a deleted VOD cannot
    burn the budget forever.

  * On startup, look back for VODs that ended while nothing was watching. The
    watcher only sees a stream end if it is running at that moment, so a
    closed laptop or a reboot would otherwise cost the whole night.
"""

from __future__ import annotations

import json

import pytest

import live_watch
from live_watch import MAX_ATTEMPTS, process_with_retry, retry_failed


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    # Point the DB at a scratch path. record_vod() and already_processed()
    # now touch SQLite, and these tests use fake ids like "123" — without
    # this they read and WRITE the real desk.db, which is both a wrong test
    # and a way to put junk rows into production data. (It did.)
    monkeypatch.setattr(live_watch, "DB", tmp_path / "scratch.db")
    return {"live": {}, "processed": []}


def test_a_failure_is_remembered(state, monkeypatch):
    """It vanished silently before; TenZ's night was unrecoverable."""
    monkeypatch.setattr(live_watch, "process", lambda *a: (False, "transient"))

    assert process_with_retry("2862730447", "tenz", state) is False

    failed = state["failed"]
    assert len(failed) == 1
    assert failed[0]["vod"] == "2862730447"
    assert failed[0]["login"] == "tenz"
    assert failed[0]["attempts"] == 1


def test_a_success_is_recorded_and_not_retried(state, monkeypatch):
    monkeypatch.setattr(live_watch, "process", lambda *a: (True, ""))

    assert process_with_retry("123", "zellsis", state) is True
    assert [p["vod"] for p in state["processed"]] == ["123"]
    assert state.get("failed", []) == []


def test_a_retry_that_succeeds_clears_the_failure(state, monkeypatch):
    monkeypatch.setattr(live_watch, "process", lambda *a: (False, "transient"))
    process_with_retry("123", "tenz", state)
    assert len(state["failed"]) == 1

    monkeypatch.setattr(live_watch, "process", lambda *a: (True, ""))
    retry_failed(state)

    assert state.get("failed", []) == []
    assert [p["vod"] for p in state["processed"]] == ["123"]


def test_attempts_accumulate_across_retries(state, monkeypatch):
    monkeypatch.setattr(live_watch, "process", lambda *a: (False, "transient"))
    process_with_retry("123", "tenz", state)
    retry_failed(state)
    assert state["failed"][0]["attempts"] == 2


def test_it_gives_up_eventually(state, monkeypatch):
    """A deleted VOD must not be retried until the budget is gone."""
    monkeypatch.setattr(live_watch, "process", lambda *a: (False, "transient"))
    process_with_retry("123", "tenz", state)
    for _ in range(MAX_ATTEMPTS + 2):
        retry_failed(state)
    assert state.get("failed", []) == []


def test_retrying_nothing_is_free(state, monkeypatch):
    calls = []
    monkeypatch.setattr(live_watch, "process",
                        lambda *a: (calls.append(a) or True, ""))
    retry_failed(state)
    assert calls == []


def test_state_survives_a_write(tmp_path, monkeypatch):
    """A crash mid-write must not corrupt the record of the night."""
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    live_watch.save_state({"live": {}, "processed": [{"vod": "1"}]})
    assert live_watch.load_state()["processed"] == [{"vod": "1"}]


def test_a_corrupt_state_file_does_not_stop_the_watcher(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text("{ this is not json")
    monkeypatch.setattr(live_watch, "STATE", path)
    assert live_watch.load_state() == {"live": {}, "processed": []}


def test_catch_up_skips_what_was_already_processed(state, monkeypatch):
    """Re-running a night would re-bill it."""
    state["processed"] = [{"vod": "999"}]
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])
    monkeypatch.setattr(live_watch, "recent_vods", lambda c, l, limit=6: [{
        "id": "999", "created_at": "2026-09-02T02:00:00Z", "duration": "5h"}])
    monkeypatch.setattr(live_watch, "already_processed", lambda v: False)

    ran = []
    monkeypatch.setattr(live_watch, "process",
                        lambda *a: (ran.append(a) or True, ""))
    live_watch.catch_up(object(), state)
    assert ran == []


def test_catch_up_ignores_old_vods(state, monkeypatch):
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])
    monkeypatch.setattr(live_watch, "recent_vods", lambda c, l, limit=6: [{
        "id": "1", "created_at": "2026-08-01T02:00:00Z", "duration": "5h"}])
    monkeypatch.setattr(live_watch, "already_processed", lambda v: False)

    ran = []
    monkeypatch.setattr(live_watch, "process",
                        lambda *a: (ran.append(a) or True, ""))
    live_watch.catch_up(object(), state)
    assert ran == [], "a month-old VOD is not last night's news"


def test_a_subscriber_only_vod_is_not_retried(state, monkeypatch):
    """inspire's Sep 1 stream failed three times in 0.3s each.

    A closed VOD is not slow, and burning retries on it delays the real work.
    """
    monkeypatch.setattr(live_watch, "process",
                        lambda *a: (False, "subscriber-only"))

    assert process_with_retry("2862200450", "inspire", state) is False
    assert state.get("failed", []) == [], "a closed VOD must not queue a retry"
    assert state["skipped"][0]["reason"] == "subscriber-only"


def test_a_transient_failure_still_queues(state, monkeypatch):
    """The distinction has to keep real timeouts retryable."""
    monkeypatch.setattr(live_watch, "process",
                        lambda *a: (False, "transient"))
    process_with_retry("123", "tenz", state)
    assert len(state["failed"]) == 1
    assert state.get("skipped", []) == []


def test_permanent_reasons_are_detected_from_real_yt_dlp_text():
    """The exact string yt-dlp printed for inspire."""
    real = ("yt-dlp failed (exit 1): ERROR: [twitch:vod] 2862200450: "
            "You must be logged into an account that has access to ")
    hit = [r for phrase, r in live_watch.PERMANENT_FAILURES.items()
           if phrase in real]
    assert hit == ["subscriber-only"]


def test_the_catch_up_window_is_configurable(monkeypatch):
    """George asked for 36 hours, and for nothing older than that to reach the deck."""
    import importlib
    monkeypatch.setenv("VQD_CATCH_UP_HOURS", "36")
    importlib.reload(live_watch)
    assert live_watch.CATCH_UP_HOURS == 36
    monkeypatch.delenv("VQD_CATCH_UP_HOURS")
    importlib.reload(live_watch)
    assert live_watch.CATCH_UP_HOURS == 30
