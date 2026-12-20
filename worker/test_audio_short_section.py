"""A section download that comes back short is refused, never cached, and never reused.

18 Dec 2026: ffmpeg skipped the HLS segments it could not open (a Twitch VOD's muted runs),
still exited 0, and the short file was cached. Every word after the gap moved earlier, and
17 of Sliggy's 18 cards that morning carried times three minutes off.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audio  # noqa: E402

VOD = "https://www.twitch.tv/videos/2866720987"


def fake_download(monkeypatch, dest: Path, captured: list, printed: str = "16000\n"):
    """yt-dlp stand-in: writes source.mp4 and prints the VOD length, as --print before_dl does."""

    class Done:
        returncode = 0
        pid = 123

        def __init__(self, cmd, **kwargs):
            captured.append(cmd)
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "source.mp4").write_bytes(b"\0" * 200_000)

        def communicate(self, timeout):
            return printed, ""

        def poll(self):
            return self.returncode

    monkeypatch.setattr(audio.subprocess, "Popen", Done)


def fake_probe(monkeypatch, seconds_by_name: dict[str, float]):
    def probe(path, *args, **kwargs):
        return seconds_by_name.get(Path(path).name, seconds_by_name.get("*", 0.0))
    monkeypatch.setattr(audio, "probe_duration", probe)


def cached_audio_files(cache: Path) -> list[Path]:
    return [p for p in cache.glob("*") if p.suffix not in (".lock", ".vodseconds")]


def test_a_short_section_raises_and_is_never_cached(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    monkeypatch.setattr(audio, "AUDIO_CACHE", cache)
    captured: list = []
    fake_download(monkeypatch, tmp_path / "work", captured)
    # The reproduction: 400 s asked for, three refused segments, 369.99 s delivered, exit 0.
    fake_probe(monkeypatch, {"*": 369.99})

    with pytest.raises(audio.AudioError, match=r"30s short: HLS segments were skipped"):
        audio.download_audio(VOD, tmp_path / "work", section_start=1800, section_duration=400)

    assert cached_audio_files(cache) == []


def test_a_whole_section_passes_and_is_cached(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    monkeypatch.setattr(audio, "AUDIO_CACHE", cache)
    captured: list = []
    fake_download(monkeypatch, tmp_path / "work", captured)
    fake_probe(monkeypatch, {"*": 399.5})  # inside the 2 s tolerance

    got = audio.download_audio(VOD, tmp_path / "work", section_start=1800, section_duration=400)

    assert got.name == "source.mp4"
    assert len(cached_audio_files(cache)) == 1
    cmd = captured[0]
    assert cmd[cmd.index("--downloader-args") + 1] == "ffmpeg_i:-seg_max_retry 3 -live_start_index 0"
    assert cmd[cmd.index("--print") + 1] == "before_dl:%(duration)s"


def test_a_section_running_past_the_vod_end_is_measured_to_the_end(tmp_path, monkeypatch):
    """The last window of a VOD is shorter than asked for, and that is not a skipped segment."""
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    fake_download(monkeypatch, tmp_path / "work", [], printed="2150\n")
    fake_probe(monkeypatch, {"*": 349.6})  # VOD ends at 2150: 1800-2150 is all there is

    audio.download_audio(VOD, tmp_path / "work", section_start=1800, section_duration=600)


def test_a_short_copy_already_cached_is_downloaded_again_and_kept(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(audio, "AUDIO_CACHE", cache)
    key = audio._cache_key(VOD, 1800, 400)
    stale = cache / f"{key}.m4a"
    stale.write_bytes(b"\0" * 200_000)
    captured: list = []
    fake_download(monkeypatch, tmp_path / "work", captured)
    fake_probe(monkeypatch, {stale.name: 369.99, "*": 400.0})

    got = audio.download_audio(VOD, tmp_path / "work", section_start=1800, section_duration=400)

    assert captured, "the short cached copy was reused instead of downloading again"
    assert got.name == "source.mp4"
    assert stale.exists(), "the short copy must not be deleted (it lives in George's bucket)"


def test_a_whole_cached_copy_is_reused_without_downloading(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(audio, "AUDIO_CACHE", cache)
    key = audio._cache_key(VOD, 1800, 400)
    (cache / f"{key}.mp4").write_bytes(b"\0" * 200_000)
    captured: list = []
    fake_download(monkeypatch, tmp_path / "work", captured)
    fake_probe(monkeypatch, {"*": 400.0})

    audio.download_audio(VOD, tmp_path / "work", section_start=1800, section_duration=400)

    assert captured == []
