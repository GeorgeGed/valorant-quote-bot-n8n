"""Deciding when a stream is worth processing.

The watcher's job is to have the night's cards built before the laptop opens.
Everything that costs money or produces a wrong deck happens in these
decisions, so they are pinned here rather than discovered at 3am.

Three rules, each from something that actually happened:

  * ON TOPIC. Zellsis streamed 7.9 hours of CS2 on Aug 31. The VOD scanner
    found it and it was worth nothing to a Valorant desk — a whole
    transcription budget for a game the desk does not cover.

  * LONG ENOUGH. A 20-minute opener is not a watchparty.

  * FINISHED. Twitch publishes a VOD while the stream is still live.
    Transcribing a moving target means re-downloading it, and the last hour of
    a watchparty is usually the most quotable part.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from live_watch import is_on_topic, stream_minutes

# Evaluated per call, never frozen at import.
#
# This was `NOW = datetime.now(timezone.utc)` at module level, which is fine
# in a fast suite and wrong in a slow one: stream_minutes() reads the real
# clock, so once the suite grew past 20 minutes these tests were comparing a
# live clock against a timestamp captured at import and failing by exactly the
# suite's own runtime. Three tests, all off by ~20 minutes, none of them
# actually about a bug in the code.
def _now() -> datetime:
    return datetime.now(timezone.utc)


def stream(game="VALORANT", minutes_ago=120.0):
    return {
        "game": game,
        "title": "watchparty",
        "viewers": 5000,
        "startedAt": (_now() - timedelta(minutes=minutes_ago)).isoformat(),
    }


@pytest.mark.parametrize("game", ["VALORANT", "valorant", "  Valorant  "])
def test_valorant_streams_are_watched(game):
    assert is_on_topic(stream(game=game)) is True


@pytest.mark.parametrize("game", [
    "Counter-Strike 2",
    "Just Chatting",
    "League of Legends",
    "Grand Theft Auto V",
    "",
])
def test_other_games_are_ignored(game):
    """The Zellsis CS2 case: 7.9 hours that could not produce a card."""
    assert is_on_topic(stream(game=game)) is False


def test_a_missing_game_is_not_watched():
    assert is_on_topic({}) is False
    assert is_on_topic({"game": None}) is False


def test_stream_length_is_measured_from_the_start_time():
    assert 118 <= stream_minutes(stream(minutes_ago=120)) <= 122


def test_a_stream_that_just_started_measures_near_zero():
    assert stream_minutes(stream(minutes_ago=0.5)) < 2


def test_an_unparseable_start_time_is_zero_not_a_crash():
    """A zero here means 'unknown', and the caller treats it as skippable."""
    assert stream_minutes({"startedAt": "not-a-date"}) == 0.0
    assert stream_minutes({}) == 0.0


def test_a_twitch_z_suffix_timestamp_parses():
    """Helix returns 2026-09-01T20:00:00Z, which fromisoformat rejects raw."""
    started = (_now() - timedelta(minutes=90)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert 88 <= stream_minutes({"startedAt": started}) <= 92


@pytest.mark.parametrize("minutes,worth_it", [
    (10, False),
    (44, False),
    (46, True),
    (300, True),
])
def test_only_streams_past_the_minimum_are_processed(minutes, worth_it):
    from live_watch import MIN_STREAM_MINUTES
    assert (minutes >= MIN_STREAM_MINUTES) is worth_it


def test_category_switch_keeps_earlier_valorant_watch_until_offline(monkeypatch):
    import live_watch

    started = stream(game="VALORANT", minutes_ago=180)
    state = {
        "live": {
            "s0mcs": {
                **started,
                "seenAt": _now().isoformat(),
            },
        },
        "queue": [],
    }
    minecraft = {
        **started,
        "game": "Minecraft",
        "title": "VAL AND MINECRAFT WITH SAM",
    }

    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["s0mcs"])
    monkeypatch.setattr(
        live_watch, "poll_live", lambda _client, _logins: {"s0mcs": minecraft})
    monkeypatch.setattr(live_watch, "save_state", lambda _state: None)

    client = object.__new__(live_watch.TwitchClient)
    assert live_watch.tick(client, state, settle_minutes=5) == []
    assert "s0mcs" in state["live"], (
        "the earlier VALORANT segment would be forgotten before the VOD ends")
    assert state["live"]["s0mcs"]["game"] == "VALORANT"
    assert state["live"]["s0mcs"]["currentGame"] == "Minecraft"


def test_retained_mixed_category_stream_queues_when_it_ends(monkeypatch):
    import live_watch

    started = stream(game="VALORANT", minutes_ago=180)
    state = {
        "live": {"shanks_ttv": {**started, "seenAt": _now().isoformat()}},
        "queue": [],
    }
    minecraft = {
        **started,
        "game": "Minecraft",
        "title": "G2 SHANKS | VAL AND MINECRAFT WITH SAM",
    }
    polls = iter(({"shanks_ttv": minecraft}, {}))

    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["shanks_ttv"])
    monkeypatch.setattr(
        live_watch, "poll_live", lambda _client, _logins: next(polls))
    monkeypatch.setattr(
        live_watch, "newest_vod",
        lambda _client, _login: {"id": "2868000000"},
    )
    monkeypatch.setattr(live_watch, "already_processed", lambda _vod: False)
    monkeypatch.setattr(live_watch, "save_state", lambda _state: None)
    client = object.__new__(live_watch.TwitchClient)

    assert live_watch.tick(client, state, settle_minutes=0) == []
    assert live_watch.tick(client, state, settle_minutes=0) == ["shanks_ttv"]
    assert state["queue"][0]["vod"] == "2868000000"
    assert state["queue"][0]["login"] == "shanks_ttv"


def test_the_settle_window_is_not_zero():
    """Asking Twitch for a VOD the instant a stream ends returns a partial one."""
    from live_watch import SETTLE_MINUTES
    assert SETTLE_MINUTES >= 5
