"""The newest VOD is not always the stream you watched.

TenZ streamed 2h06m on 2 Sep (VOD 2863596479). Afterwards two short clips
were published: 7m05s and 9m41s. The watcher asked Twitch for the newest
archive with `first: 1`, got the 9-minute clip, queued THAT, and the two-hour
session it had been watching all evening was never processed.

The failure is invisible. The watcher reports work; the queue reports a VOD;
the run reports success on a 9-minute file with nothing in it. Only the
absence of cards shows anything went wrong, and that is indistinguishable
from a quiet night — the same signature as every other bug found this week.

MIN_STREAM_MINUTES already existed and was applied AFTER this call, so a short
VOD was rejected only once it was too late to look for the right one.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import live_watch  # noqa: E402
from live_watch import MIN_STREAM_MINUTES, newest_vod  # noqa: E402


class FakeClient:
    """Returns a canned /videos payload, newest-first as Twitch does."""

    def __init__(self, videos):
        self.videos = videos
        self.asked_for = None

    def resolve_users(self, logins):
        return {logins[0].lower(): "12345"}, []

    def _get(self, path, params):
        self.asked_for = params
        return {"data": self.videos[:params.get("first", 1)]}


def vod(vid, duration, title="stream"):
    return {"id": vid, "duration": duration, "title": title,
            "created_at": "2026-09-02T21:53:00Z"}


def test_a_short_clip_published_after_the_stream_is_skipped():
    """THE regression, with TenZ's real VOD ids and durations."""
    client = FakeClient([
        vod("2863695721", "9m41s", "Valorant against OP with Giveaways"),
        vod("2863688866", "7m5s", "Valorant against OP with Giveaways"),
        vod("2863596479", "2h5m59s", "FINALLY BACK HOME!!! *LIFE UPDATES*"),
    ])
    chosen = newest_vod(client, "tenz")
    assert chosen["id"] == "2863596479", \
        f"picked the {chosen['duration']} clip over the real stream"


def test_the_newest_long_vod_still_wins():
    client = FakeClient([
        vod("newest", "3h0m0s"),
        vod("older", "5h0m0s"),
    ])
    assert newest_vod(client, "tenz")["id"] == "newest"


def test_all_short_vods_means_nothing_to_process():
    """A night of clips is not a stream. Better nothing than the wrong one."""
    client = FakeClient([vod("a", "9m41s"), vod("b", "7m5s")])
    assert newest_vod(client, "tenz") is None


def test_it_asks_twitch_for_more_than_one():
    """With first=1 the filter can never see past the clip."""
    client = FakeClient([vod("a", "2h0m0s")])
    newest_vod(client, "tenz")
    assert client.asked_for["first"] > 1


def test_a_vod_at_the_boundary_is_kept():
    """MIN_STREAM_MINUTES is a floor, not a target."""
    minutes = int(MIN_STREAM_MINUTES) + 1
    client = FakeClient([vod("edge", f"{minutes}m0s")])
    assert newest_vod(client, "tenz")["id"] == "edge"


def test_an_unparseable_duration_is_kept_not_dropped():
    """Twitch has returned odd duration strings. Err toward processing."""
    client = FakeClient([vod("weird", "")])
    assert newest_vod(client, "tenz")["id"] == "weird"


def test_no_videos_at_all_returns_none():
    assert newest_vod(FakeClient([]), "boaster") is None


def test_a_twitch_error_returns_none_rather_than_raising(monkeypatch):
    """A watcher must survive an API hiccup."""
    class Broken(FakeClient):
        def _get(self, path, params):
            raise live_watch.TwitchError("503")

    assert newest_vod(Broken([]), "tenz") is None
