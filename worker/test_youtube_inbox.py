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
