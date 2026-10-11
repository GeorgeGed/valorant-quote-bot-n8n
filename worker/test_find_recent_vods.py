"""Finding last night's VODs across every channel.

Two bugs worth keeping caught:

  * `--flat-playlist` is the only fast way to list a Twitch channel, but it
    returns `timestamp: NA`. Requiring a digit there silently discarded every
    VOD, and the scan cheerfully reported "no VODs in the last 30h" across
    sixteen live channels.
  * The date cache is written from six threads at once. An unlocked
    read-modify-write drops whichever entry loses the race, which surfaces
    much later as a card with no credit line.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

import source_credit
from find_recent_vods import YOUTUBE_CHANNELS, channel_url


def test_twitch_channel_url():
    assert channel_url("gofns") == "https://www.twitch.tv/gofns/videos"


def test_youtube_channels_are_not_treated_as_twitch():
    url = channel_url("alotalksesports")
    assert url == YOUTUBE_CHANNELS["alotalksesports"]
    assert "twitch.tv" not in url


def test_flat_playlist_rows_parse_without_a_timestamp(monkeypatch):
    """Twitch gives id/duration/title and NO timestamp in flat mode.

    The original parser required a numeric timestamp in that row and dropped
    everything, reporting an empty night for sixteen active channels.
    """
    import subprocess
    from find_recent_vods import list_vods

    class Fake:
        returncode = 0
        stdout = ("v2861009750\t19789.0\tEG FNS | LEV vs G2\n"
                  "v2860701368\t15895.0\tEG FNS | MIBR vs EG\n")

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Fake())
    found = list_vods("gofns", 5, 30)

    assert len(found) == 2, "flat-playlist rows were discarded"
    assert found[0]["id"] == "2861009750"
    assert found[0]["url"] == "https://www.twitch.tv/videos/2861009750"
    assert found[0]["duration"] == 19789.0
    assert found[0]["timestamp"] == 0        # resolved in a second pass


def test_a_failing_channel_yields_no_vods_not_an_exception(monkeypatch):
    """One dead channel must not take down a sixteen-channel scan."""
    import subprocess
    from find_recent_vods import list_vods

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("yt-dlp", 30)

    monkeypatch.setattr(subprocess, "run", boom)
    assert list_vods("whoever", 5, 30) == []


# ------------------------------------------------------- the cache under load

def test_concurrent_cache_writes_keep_every_entry(tmp_path, monkeypatch):
    """Six threads resolve dates at once during a scan.

    Without the lock this loses entries at random, and the loss is invisible
    until a card ships with no credit line.
    """
    cache = tmp_path / "vod_dates.json"
    monkeypatch.setattr(source_credit, "CACHE_PATH", cache)
    monkeypatch.setattr(source_credit, "LEGACY_CACHE_PATH", tmp_path / "legacy-missing.json")

    def write(n: int) -> None:
        source_credit._save_cache({f"https://example.invalid/{n}":
                                   {"timestamp": 1788000000 + n, "uploader": f"u{n}"}})

    threads = [threading.Thread(target=write, args=(i,)) for i in range(24)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    saved = json.loads(cache.read_text())
    assert len(saved) == 24, f"lost {24 - len(saved)} entries to a write race"


def test_cache_merge_does_not_clobber_existing_entries(tmp_path, monkeypatch):
    cache = tmp_path / "vod_dates.json"
    monkeypatch.setattr(source_credit, "CACHE_PATH", cache)
    monkeypatch.setattr(source_credit, "LEGACY_CACHE_PATH", tmp_path / "legacy-missing.json")
    source_credit._save_cache({"a": {"timestamp": 1, "uploader": "x"}})
    source_credit._save_cache({"b": {"timestamp": 2, "uploader": "y"}})
    saved = json.loads(cache.read_text())
    assert set(saved) == {"a", "b"}
