"""Never process a stream that is still on air.

Restarting the watcher at 17:10 queued s0m and shanks, both of whom were four
hours into live streams. It had begun downloading s0m's VOD while he was still
broadcasting.

Twitch publishes the VOD *while* the stream runs and it keeps growing. So
catch-up would have:

  1. downloaded a partial recording,
  2. transcribed whatever existed at that moment,
  3. marked the id processed,
  4. and skipped it for good when he actually signed off.

The rest of the night would have been lost, and the deck would have carried
cards from the first four hours of a session that ran eight — with nothing
anywhere reporting a problem. Silent, and indistinguishable from a normal run.

The live poll already knows who is on air. Catch-up now asks it first.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import live_watch  # noqa: E402


class FakeClient:
    def resolve_users(self, logins):
        return {logins[0].lower(): "1"}, []

    def _get(self, path, params):
        return {"data": []}


def vod(vid, hours_ago, duration):
    created = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return {"id": vid, "duration": duration, "title": "stream",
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


def test_a_live_streamers_vod_is_not_queued(state, monkeypatch):
    """THE regression: s0m was mid-stream and his VOD was queued anyway."""
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["s0mcs"])
    monkeypatch.setattr(live_watch, "poll_live",
                        lambda c, l: {"s0mcs": {"game": "VALORANT"}})
    monkeypatch.setattr(live_watch, "recent_vods",
                        lambda c, l, limit=6: [vod("2864081219", 4, "4h15m17s")])

    live_watch.catch_up(FakeClient(), state)

    assert state.get("queue", []) == [], \
        "queued a recording that is still being written"


def test_the_same_vod_is_queued_once_the_stream_ends(state, monkeypatch):
    """The VOD is not lost — it waits for the stream to finish."""
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["s0mcs"])
    monkeypatch.setattr(live_watch, "poll_live", lambda c, l: {})
    monkeypatch.setattr(live_watch, "recent_vods",
                        lambda c, l, limit=6: [vod("2864081219", 4, "4h15m17s")])

    live_watch.catch_up(FakeClient(), state)

    assert [q["vod"] for q in state["queue"]] == ["2864081219"]


def test_only_the_live_streamer_is_held_back(state, monkeypatch):
    """One person being on air must not stall everyone else's night."""
    monkeypatch.setattr(live_watch, "watched_logins",
                        lambda: ["s0mcs", "tenz"])
    monkeypatch.setattr(live_watch, "poll_live",
                        lambda c, l: {"s0mcs": {"game": "VALORANT"}})
    monkeypatch.setattr(live_watch, "recent_vods", lambda c, l, limit=6: [
        vod("live-one", 4, "4h") if l == "s0mcs" else vod("done-one", 6, "3h")
    ])

    live_watch.catch_up(FakeClient(), state)

    queued = [q["vod"] for q in state.get("queue", [])]
    assert queued == ["done-one"]


def test_a_live_streamers_finished_stream_is_still_queued(state, monkeypatch):
    """subroza was live at 05:30 and last night's finished stream went with it."""
    started = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["subroza"])
    monkeypatch.setattr(live_watch, "poll_live", lambda c, l: {
        "subroza": {"game": "VALORANT", "startedAt": started}})
    monkeypatch.setattr(live_watch, "recent_vods", lambda c, l, limit=6: [
        vod("on-air", 2, "2h"), vod("last-night", 12, "8h26m")])

    live_watch.catch_up(FakeClient(), state)

    assert [q["vod"] for q in state.get("queue", [])] == ["last-night"]


def test_without_a_start_time_only_the_newest_vod_is_held(state, monkeypatch):
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["subroza"])
    monkeypatch.setattr(live_watch, "poll_live",
                        lambda c, l: {"subroza": {"game": "VALORANT"}})
    monkeypatch.setattr(live_watch, "recent_vods", lambda c, l, limit=6: [
        vod("on-air", 1, "1h"), vod("last-night", 12, "3h")])

    live_watch.catch_up(FakeClient(), state)

    assert [q["vod"] for q in state.get("queue", [])] == ["last-night"]


def test_a_deactivated_streamer_is_refused_at_the_queue(state, monkeypatch):
    """mixwell was tracked as live, then dropped, then queued anyway.

    Filtering watched_logins() does not help once someone is already in the
    `live` map: the stale entry fires when they go offline. So the queue
    refuses them too, and clears the tracking entry on the way out.
    """
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz", "s0mcs"])
    state["live"] = {"mixwell": {"game": "VALORANT"}}

    live_watch.enqueue(state, "mixwell", "2864182512")

    assert state.get("queue", []) == []
    assert "mixwell" not in state.get("live", {}), \
        "the stale tracking entry would fire again on the next poll"


def test_a_watched_streamer_still_queues_normally(state, monkeypatch):
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])
    live_watch.enqueue(state, "tenz", "123")
    assert [q["vod"] for q in state["queue"]] == ["123"]


def test_the_refusal_is_case_insensitive(state, monkeypatch):
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["TenZ"])
    live_watch.enqueue(state, "tenz", "123")
    assert [q["vod"] for q in state.get("queue", [])] == ["123"]


def test_a_failed_live_check_does_not_block_catch_up(state, monkeypatch):
    """If Twitch is down, still catch up — the old behaviour is the fallback.

    Being unable to ask who is live is not a reason to process nothing all
    night. The risk it reintroduces is bounded and rare; doing nothing is not.
    """
    def boom(client, logins):
        raise RuntimeError("twitch is down")

    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])
    monkeypatch.setattr(live_watch, "poll_live", boom)
    monkeypatch.setattr(live_watch, "recent_vods",
                        lambda c, l, limit=6: [vod("x", 5, "4h")])

    live_watch.catch_up(FakeClient(), state)

    assert [q["vod"] for q in state.get("queue", [])] == ["x"]
