"""The cloud reads YouTube clips from the Mac's inbox and never calls YouTube itself.

Every yt-dlp client is refused as a bot from Google Cloud, so if any of these paths still reached
yt-dlp the whole YouTube side of the deck would fail silently at 05:30.
"""
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


# Relative to the run, not the day the tests were written.
TODAY = datetime.now(timezone.utc).strftime("%Y%m%d")
LONG_AGO = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y%m%d")


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    folder = tmp_path / "youtube" / "AloneVal"
    folder.mkdir(parents=True)
    (folder / "abc123.webm").write_bytes(b"\0" * 200_000)
    (folder / "abc123.json").write_text(json.dumps({
        "id": "abc123", "channel": "AloneVal", "title": "Zellsis On KC", "seconds": 100,
        "description": "Credits: https://www.twitch.tv/zellsis", "uploadDate": TODAY,
        "audio": "abc123.webm", "fetchedAt": "2026-09-15T22:00:00+00:00"}))
    # Metadata whose audio never arrived is a half-finished upload and must stay invisible.
    (folder / "half.json").write_text(json.dumps({"id": "half", "audio": "half.webm", "seconds": 90}))
    monkeypatch.setenv("VQD_YOUTUBE_INBOX", str(tmp_path / "youtube"))
    monkeypatch.setenv("VQD_AUDIO_CACHE", str(tmp_path / "cache"))
    import audio
    import clip_channels
    importlib.reload(audio)
    importlib.reload(clip_channels)
    monkeypatch.setattr(clip_channels, "ytdlp", lambda *a, **k: pytest.fail("called YouTube"))
    yield clip_channels, audio
    monkeypatch.delenv("VQD_YOUTUBE_INBOX")
    monkeypatch.delenv("VQD_AUDIO_CACHE")
    importlib.reload(audio)
    importlib.reload(clip_channels)


def test_clips_come_from_the_inbox(inbox):
    clip_channels, _ = inbox
    clips = clip_channels.recent_clips("AloneVal")
    assert [c["id"] for c in clips] == ["abc123"]
    assert clips[0]["seconds"] == 100 and clips[0]["channel"] == "AloneVal"


def test_the_speaker_comes_from_the_saved_description(inbox):
    clip_channels, _ = inbox
    login, _ = clip_channels.speaker_from_description("abc123")
    assert login == "zellsis"


def test_the_audio_lands_where_download_audio_looks_first(inbox):
    clip_channels, audio = inbox
    url = "https://www.youtube.com/watch?v=abc123"
    clip_channels.stage_inbox_audio("abc123", url)
    assert audio._cached_audio(url, None, None) is not None


def test_without_an_inbox_the_clip_pass_is_unchanged(monkeypatch):
    monkeypatch.delenv("VQD_YOUTUBE_INBOX", raising=False)
    import clip_channels
    importlib.reload(clip_channels)
    assert clip_channels.INBOX is None
    assert clip_channels.inbox_meta("abc123") == {}


def test_old_uploads_are_not_eligible(inbox, tmp_path):
    """The 16 September deck carried clips of 29 August streams because every recent upload qualified."""
    clip_channels, _ = inbox
    folder = tmp_path / "youtube" / "AloneVal"
    (folder / "old123.webm").write_bytes(b"\0" * 200_000)
    (folder / "old123.json").write_text(json.dumps({
        "id": "old123", "channel": "AloneVal", "title": "Zellsis On NRG", "seconds": 100,
        "description": "Credits: https://www.twitch.tv/zellsis", "uploadDate": LONG_AGO,
        "audio": "old123.webm", "fetchedAt": "2026-09-15T22:00:00+00:00"}))

    assert [c["id"] for c in clip_channels.recent_clips("AloneVal")] == ["abc123"]


def test_a_saved_credits_line_beats_the_title(inbox, tmp_path, monkeypatch):
    """The credits line names who is talking, so the card is verified rather than flagged."""
    clip_channels, _ = inbox
    processed = []

    def process(item, speaker, _deadline, **kwargs):
        processed.append((item["id"], speaker, kwargs))
        return True, 1

    monkeypatch.setattr(clip_channels, "SEEN_PATH", tmp_path / "seen.json")
    monkeypatch.setattr(clip_channels.lw, "watched_logins", lambda: ["zellsis"])
    monkeypatch.setattr(clip_channels, "resolve_speaker", lambda name, is_guest: (name, ""))
    monkeypatch.setattr(clip_channels, "process_clip", process)
    monkeypatch.setattr(sys, "argv", ["clip_channels.py", "--channels", "AloneVal"])

    assert clip_channels.main() == 0
    assert processed == [("abc123", "zellsis", {"host": "", "source_host_unverified": False})]


# ---------------------------------------------------- the Shorts tab (20 Dec 2026)

def _fetcher(monkeypatch, listing: str, metadata: dict):
    import youtube_inbox as yi
    calls = []

    def fake_run(cmd, timeout=600):
        url = cmd[-1]
        calls.append(url)
        if url.endswith("/shorts"):
            if listing is None:
                raise RuntimeError("ERROR: [youtube:tab] @x: This channel does not have a shorts tab")
            return listing
        vid = url.rsplit("/", 1)[-1]
        return metadata[vid]
    monkeypatch.setattr(yi, "run", fake_run)
    return yi, calls


def test_shorts_are_read_once_for_length_and_date_and_stop_at_the_first_old_one(monkeypatch):
    listing = "aaa\tValyn Talks About Joining FNATIC\nbbb\tValyn has something to say\nccc\tOld one\nddd\tOlder\n"
    meta = {"aaa": f"31\t{TODAY}\n", "bbb": "67\t20261218\n", "ccc": f"40\t{LONG_AGO}\n"}
    yi, calls = _fetcher(monkeypatch, listing, meta)
    known = {}
    got = yi.shorts({"platform": "youtube", "handle": "Sentinels"}, known, "20261217")
    assert [(c["id"], c["seconds"], c["short"]) for c in got] == [("aaa", 31, True), ("bbb", 67, True)]
    assert got[0]["url"] == "https://www.youtube.com/watch?v=aaa"
    assert "ddd" not in known and sorted(known) == ["aaa", "bbb", "ccc"]
    calls.clear()
    yi.shorts({"platform": "youtube", "handle": "Sentinels"}, known, "20261217")
    assert calls == ["https://www.youtube.com/@Sentinels/shorts"]      # nothing read twice


def test_a_channel_without_a_shorts_tab_has_no_shorts(monkeypatch):
    yi, _ = _fetcher(monkeypatch, None, {})
    assert yi.shorts({"platform": "youtube", "handle": "r1venVAL"}, {}, "20261217") == []


def test_a_short_is_kept_from_thirty_seconds_and_a_video_from_forty_five():
    import youtube_inbox as yi
    assert yi.shortest({"short": True}) == 30 and yi.shortest({}) == 45
    assert yi.wants_shorts({"platform": "youtube", "handle": "AloneVal"})
    assert not yi.wants_shorts({"platform": "youtube", "handle": "AloneVal", "shorts": False})
    assert not yi.wants_shorts({"platform": "tiktok", "handle": "x"})


def test_an_upload_older_than_the_window_is_downloaded_once(monkeypatch, tmp_path):
    """20 Dec 2026: a Heretics video dated 17 Dec by its page and "2 days ago" by the listing was
    downloaded and thrown away every two hours. Its exact date is kept, so it is fetched once."""
    import youtube_inbox as yi
    state = tmp_path / "state.json"
    monkeypatch.setattr(yi, "STATE", state)
    monkeypatch.setattr(yi, "SOURCES", [{"platform": "youtube", "handle": "HereticsValorant",
                                         "folder": "HereticsValorant", "shorts": False}])
    monkeypatch.setattr(yi, "publish_source_list", lambda: None)
    monkeypatch.setattr(yi, "already_uploaded", lambda channel: set())
    monkeypatch.setattr(yi, "uploads", lambda source: [
        {"id": "KMKfKXu6Dcc", "seconds": 1214, "title": "RieNs Pretended to Suck at Valorant",
         "url": "https://www.youtube.com/watch?v=KMKfKXu6Dcc", "date": TODAY}])
    fetches = []
    monkeypatch.setattr(yi, "fetch", lambda channel, clip, workdir, days: fetches.append(clip["id"])
                        or {"tooOld": LONG_AGO})
    monkeypatch.setattr(sys, "argv", ["youtube_inbox.py"])
    yi.main()
    yi.main()
    assert fetches == ["KMKfKXu6Dcc"]
    assert json.loads(state.read_text())["tooOld"] == {"KMKfKXu6Dcc": LONG_AGO}


def test_a_short_from_the_day_before_the_window_is_not_downloaded(monkeypatch, tmp_path):
    """20 Dec 2026, first run with Shorts: two alotalksesports Shorts dated the day before the
    window were downloaded and thrown away. A Short's date comes from its own page, so the
    listing's day of slack is not applied to it."""
    import youtube_inbox as yi
    from datetime import datetime, timedelta, timezone
    day_before = (datetime.now(timezone.utc) - timedelta(days=yi.MAX_AGE_DAYS + 1)).strftime("%Y%m%d")
    state = tmp_path / "state.json"
    hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
    state.write_text(json.dumps({"listedAt": {"alotalksesports": hour_ago}}))   # a 2-day window
    monkeypatch.setattr(yi, "STATE", state)
    monkeypatch.setattr(yi, "SOURCES", [{"platform": "youtube", "handle": "alotalksesports",
                                         "folder": "alotalksesports"}])
    monkeypatch.setattr(yi, "publish_source_list", lambda: None)
    monkeypatch.setattr(yi, "already_uploaded", lambda channel: set())
    monkeypatch.setattr(yi, "uploads", lambda source: [])
    monkeypatch.setattr(yi, "shorts", lambda source, known, cutoff: [
        {"id": "new1", "seconds": 40, "title": "a", "url": "u1", "date": TODAY, "short": True},
        {"id": "old1", "seconds": 40, "title": "b", "url": "u2", "date": day_before, "short": True}])
    fetches = []
    monkeypatch.setattr(yi, "fetch", lambda channel, clip, workdir, days: fetches.append(clip["id"])
                        or {"id": clip["id"], "seconds": 40, "title": "a"})
    monkeypatch.setattr(sys, "argv", ["youtube_inbox.py"])
    yi.main()
    assert fetches == ["new1"]
