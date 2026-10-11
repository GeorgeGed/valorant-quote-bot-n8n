"""Every VOD in the window must be accounted for.

The editor: "are you looking across all of the streamers from last night? is
there something checking when they go live? we need to make sure this is
bulletproof."

The desk could not answer that question, which is itself the problem. Running
the audit for the first time found a real hole:

    Wed 19:12  inspire   4h5m10s  UNACCOUNTED FOR
    Thu 09:53  inspire   2h31m47s skipped

inspire streamed TWICE. catch_up() called newest_vod(), which returns ONE, so
it looked at the later stream, found it recorded, and moved on. The earlier
four-hour session was invisible — no queue entry, no skip record, no error.
Two sessions in a night is completely normal.

So catch_up() now walks every recent archive per streamer, and coverage_report()
exists to answer the editor's question directly: every VOD in the window, what
happened to it, and a count of holes.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import live_watch  # noqa: E402


class FakeClient:
    def __init__(self, by_login):
        self.by_login = by_login

    def resolve_users(self, logins):
        return {logins[0].lower(): "1"}, []

    def _get(self, path, params):
        return {"data": []}


def vod(vid, hours_ago, duration, title="stream"):
    created = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return {"id": vid, "duration": duration, "title": title,
            "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ")}


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    # Never let a test touch the real desk.db: these use fake VOD ids, and
    # record_vod() writes. One ad-hoc probe already put a row id "123" into
    # production data.
    monkeypatch.setattr(live_watch, "DB", tmp_path / "scratch.db")
    monkeypatch.setattr(live_watch, "already_processed", lambda v: False)
    return {}


def test_both_of_a_streamers_sessions_are_seen(state, monkeypatch):
    """THE regression: inspire streamed twice and one was invisible."""
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["inspire"])
    monkeypatch.setattr(live_watch, "recent_vods", lambda c, l, limit=6: [
        vod("2864034658", 2, "2h31m47s"),      # this morning
        vod("2863522412", 16, "4h5m10s"),      # last night — was missed
    ])

    live_watch.catch_up(FakeClient({}), state)

    queued = {q["vod"] for q in state.get("queue", [])}
    assert "2863522412" in queued, "the earlier session was invisible again"
    assert "2864034658" in queued


def test_an_already_skipped_vod_is_not_requeued(state, monkeypatch):
    """A permanent skip must survive catch-up, or it retries every restart."""
    state["skipped"] = [{"login": "inspire", "vod": "111",
                         "reason": "subscriber-only"}]
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["inspire"])
    monkeypatch.setattr(live_watch, "recent_vods",
                        lambda c, l, limit=6: [vod("111", 5, "4h")])

    live_watch.catch_up(FakeClient({}), state)
    assert state.get("queue", []) == []


def test_a_queued_vod_is_not_queued_twice(state, monkeypatch):
    state["queue"] = [{"login": "tenz", "vod": "222"}]
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])
    monkeypatch.setattr(live_watch, "recent_vods",
                        lambda c, l, limit=6: [vod("222", 5, "4h")])

    live_watch.catch_up(FakeClient({}), state)
    assert len(state["queue"]) == 1


def test_short_vods_are_not_queued(state, monkeypatch):
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])
    monkeypatch.setattr(live_watch, "recent_vods", lambda c, l, limit=6: [
        vod("a", 3, "9m41s"), vod("b", 4, "7m5s"),
    ])
    live_watch.catch_up(FakeClient({}), state)
    assert state.get("queue", []) == []


# ------------------------------------------------------ coverage report


def test_the_report_names_an_unaccounted_vod(state, monkeypatch):
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["inspire"])
    monkeypatch.setattr(live_watch, "recent_vods",
                        lambda c, l, limit=6: [vod("999", 16, "4h5m10s")])

    report = live_watch.coverage_report(FakeClient({}), state)
    assert "UNACCOUNTED FOR" in report
    assert "999" in report
    assert "holes: 1" in report


def test_a_fully_covered_night_reports_no_holes(state, monkeypatch):
    state["processed"] = [{"vod": "1"}]
    state["skipped"] = [{"vod": "2", "reason": "subscriber-only"}]
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])
    monkeypatch.setattr(live_watch, "recent_vods", lambda c, l, limit=6: [
        vod("1", 5, "4h"), vod("2", 6, "3h"), vod("3", 7, "9m"),
    ])

    report = live_watch.coverage_report(FakeClient({}), state)
    assert "holes: 0" in report
    assert "UNACCOUNTED FOR" not in report


def test_the_report_distinguishes_every_state(state, monkeypatch):
    """processed / queued / retrying / skipped / too short — all visible."""
    state.update({
        "processed": [{"vod": "p"}],
        "queue": [{"login": "tenz", "vod": "q"}],
        "failed": [{"login": "tenz", "vod": "f", "attempts": 1}],
        "skipped": [{"vod": "s", "reason": "subscriber-only"}],
    })
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])
    monkeypatch.setattr(live_watch, "recent_vods", lambda c, l, limit=6: [
        vod("p", 2, "4h"), vod("q", 3, "4h"), vod("f", 4, "4h"),
        vod("s", 5, "4h"), vod("t", 6, "9m"),
    ])

    report = live_watch.coverage_report(FakeClient({}), state)
    for expected in ("processed", "queued", "retrying", "skipped", "too short"):
        assert expected in report, f"{expected} missing from the report"


def test_vods_outside_the_window_are_ignored(state, monkeypatch):
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["zellsis"])
    monkeypatch.setattr(live_watch, "recent_vods",
                        lambda c, l, limit=6: [vod("old", 200, "7h56m")])

    report = live_watch.coverage_report(FakeClient({}), state, hours=30)
    assert "holes: 0" in report


def test_a_live_stream_is_not_reported_as_a_hole(state, monkeypatch):
    """Its VOD is still being written — that is correct, not a gap.

    The first version of this report called live streams UNACCOUNTED FOR, so
    a healthy evening with two people on air read as three holes.
    """
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["s0mcs"])
    monkeypatch.setattr(live_watch, "poll_live",
                        lambda c, l: {"s0mcs": {"game": "VALORANT"}})
    monkeypatch.setattr(live_watch, "recent_vods",
                        lambda c, l, limit=6: [vod("2864081219", 4, "4h15m17s")])

    report = live_watch.coverage_report(FakeClient({}), state)
    assert "live now" in report
    assert "UNACCOUNTED FOR" not in report
    assert "holes: 0" in report


def test_an_offline_streamers_unprocessed_vod_is_still_a_hole(state, monkeypatch):
    """The guard must not hide real misses."""
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])
    monkeypatch.setattr(live_watch, "poll_live", lambda c, l: {})
    monkeypatch.setattr(live_watch, "recent_vods",
                        lambda c, l, limit=6: [vod("999", 8, "4h")])

    report = live_watch.coverage_report(FakeClient({}), state)
    assert "UNACCOUNTED FOR" in report
    assert "holes: 1" in report
