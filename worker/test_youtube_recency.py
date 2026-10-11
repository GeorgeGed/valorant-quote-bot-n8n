"""A channel listing does not tell you how old a clip is.

The editor caught a run built on three-week-old clips: "these are old - i need
clips from august 31". The scanner listed them under "8 recent" because
YouTube returns a channel newest-first, and nothing ever checked a date.

--flat-playlist is fast but carries no timestamp — the same gap that made the
Twitch VOD scanner report "no VODs in the last 30h" across sixteen live
channels. The fix is the same: a second pass per video.

The safety property: a video whose date cannot be resolved is DROPPED. An
unknown date is indistinguishable from no date, which is the state that let
stale clips through in the first place.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import youtube_sources
from youtube_sources import within_hours

NOW = datetime.now(timezone.utc)


def ts(hours_ago: float) -> int:
    return int((NOW - timedelta(hours=hours_ago)).timestamp())


def video(vid, hours_ago=None):
    return {"id": vid, "title": f"clip {vid}", "durationSeconds": 120,
            "_hours_ago": hours_ago}


def fake_upload_time(mapping):
    def resolve(video_id):
        return mapping.get(video_id, 0)
    return resolve


def test_old_clips_are_dropped(monkeypatch):
    """The exact failure: a listing full of three-week-old clips."""
    videos = [video("fresh"), video("stale")]
    monkeypatch.setattr(youtube_sources, "upload_time",
                        fake_upload_time({"fresh": ts(3), "stale": ts(24 * 21)}))
    kept = within_hours(videos, hours=36, workers=1)
    assert [v["id"] for v in kept] == ["fresh"]


def test_a_clip_just_inside_the_window_is_kept(monkeypatch):
    monkeypatch.setattr(youtube_sources, "upload_time",
                        fake_upload_time({"edge": ts(35)}))
    assert len(within_hours([video("edge")], hours=36, workers=1)) == 1


def test_a_clip_just_outside_the_window_is_dropped(monkeypatch):
    monkeypatch.setattr(youtube_sources, "upload_time",
                        fake_upload_time({"edge": ts(37)}))
    assert within_hours([video("edge")], hours=36, workers=1) == []


def test_an_unresolvable_date_is_dropped_not_kept(monkeypatch):
    """The safety property.

    Keeping unknown-age videos would restore the original bug: the run would
    fill up with clips nobody had dated.
    """
    monkeypatch.setattr(youtube_sources, "upload_time", fake_upload_time({}))
    assert within_hours([video("mystery")], hours=36, workers=1) == []


def test_results_are_newest_first(monkeypatch):
    monkeypatch.setattr(youtube_sources, "upload_time", fake_upload_time({
        "old": ts(30), "new": ts(1), "mid": ts(12)}))
    kept = within_hours([video("old"), video("new"), video("mid")],
                        hours=36, workers=1)
    assert [v["id"] for v in kept] == ["new", "mid", "old"]


def test_each_kept_video_carries_its_date(monkeypatch):
    """The date has to be visible, or the next reader trusts the order again."""
    monkeypatch.setattr(youtube_sources, "upload_time",
                        fake_upload_time({"a": ts(2)}))
    kept = within_hours([video("a")], hours=36, workers=1)
    assert kept[0]["uploadedAt"].startswith("20")
    assert kept[0]["uploadedTs"] > 0


def test_an_empty_listing_is_safe():
    assert within_hours([], hours=36) == []


def test_a_malformed_timestamp_does_not_crash(monkeypatch):
    monkeypatch.setattr(youtube_sources, "upload_time",
                        lambda vid: 0)
    assert within_hours([video("x")], hours=36, workers=1) == []
