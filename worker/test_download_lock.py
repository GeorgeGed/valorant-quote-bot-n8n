"""Two downloads of the same VOD is self-inflicted failure.

s0m and shanks failed three times tonight, and the log said only:

    ERROR vqd.live: pipeline failed for s0mcs: 1 VOD(s) — downloads in
    parallel, transcription one at a time:

which is run_batch's BANNER, not an error. The failure was hidden twice over:
`output[-400:]` returns the tail, and on an early crash the banner is nearly
all there is.

`ps` told the real story — two yt-dlp and two ffmpeg, both pulling VOD
2864081219. A watcher retry overlapping its own earlier attempt, and later a
manual run overlapping the watcher. Both write to the same working directory
and the same ffmpeg output path, so both fail, and the "failure" reads like a
bad VOD.

The transcribe lock covers transcription because three MLX processes exhaust
memory. Downloads had no lock at all, on the assumption the cache would make a
duplicate harmless — it does not, because the collision happens while the file
is being written, before anything is cached.
"""

from __future__ import annotations

import multiprocessing
import sys
import time
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import audio  # noqa: E402


def hold_the_lock(cache_dir, url, started, release):
    """Child process: take the download lock and hold it."""
    import sys
    sys.path.insert(0, str(WORKER))
    import audio as a
    a.AUDIO_CACHE = Path(cache_dir)
    with a._download_lock(url, None, None):
        started.set()
        release.wait(timeout=30)


def grab_the_lock(cache_dir, url, acquired):
    """Child process: signal only once the lock is actually held.

    Module level so `spawn` can pickle it — a nested function cannot be.
    """
    import sys
    sys.path.insert(0, str(WORKER))
    import audio as a
    a.AUDIO_CACHE = Path(cache_dir)
    with a._download_lock(url, None, None):
        acquired.set()


def test_a_second_download_of_the_same_vod_waits(tmp_path, monkeypatch):
    """THE regression: two yt-dlp on one VOD, both failing."""
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path)
    url = "https://www.twitch.tv/videos/2864081219"

    ctx = multiprocessing.get_context("spawn")
    started, release = ctx.Event(), ctx.Event()
    holder = ctx.Process(target=hold_the_lock,
                         args=(str(tmp_path), url, started, release))
    holder.start()
    try:
        assert started.wait(timeout=30), "the holder never acquired"

        acquired = ctx.Event()
        waiter = ctx.Process(target=grab_the_lock,
                             args=(str(tmp_path), url, acquired))
        waiter.start()
        time.sleep(2)
        assert not acquired.is_set(), \
            "a second download started while the first was running"

        release.set()
        waiter.join(timeout=30)
        assert acquired.is_set(), "the waiter never got the lock"
    finally:
        release.set()
        holder.join(timeout=30)


def test_a_different_vod_is_not_blocked(tmp_path, monkeypatch):
    """Serialising downloads per VOD, not globally — parallel is the point."""
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path)
    with audio._download_lock("https://twitch.tv/videos/111", None, None):
        # A different URL must be free while the first is held.
        with audio._download_lock("https://twitch.tv/videos/222", None, None):
            pass


def test_different_sections_of_one_vod_are_separate(tmp_path, monkeypatch):
    """The cache key includes the section, so the lock must too."""
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path)
    url = "https://twitch.tv/videos/111"
    with audio._download_lock(url, 0, 3600):
        with audio._download_lock(url, 3600, 3600):
            pass


def test_the_lock_is_released_after_the_block(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path)
    url = "https://twitch.tv/videos/333"
    with audio._download_lock(url, None, None):
        pass
    with audio._download_lock(url, None, None):   # must not hang
        pass


def test_the_lock_survives_an_exception(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path)
    url = "https://twitch.tv/videos/444"
    with pytest.raises(ValueError):
        with audio._download_lock(url, None, None):
            raise ValueError("boom")
    with audio._download_lock(url, None, None):   # must not hang
        pass


def test_the_waiter_uses_the_finished_audio(tmp_path, monkeypatch):
    """The point of waiting: do not re-download what just landed.

    After the lock is acquired the cache is re-checked, so the second caller
    copies the first one's result instead of starting its own yt-dlp.
    """
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path)
    url = "https://www.twitch.tv/videos/555"
    dest = tmp_path / "work"
    dest.mkdir()

    cached = tmp_path / f"{audio._cache_key(url, None, None)}.mp3"
    # Must exceed the cache's minimum-size guard, which exists to reject
    # truncated downloads.
    cached.write_bytes(b"audio" * 40_000)

    def explode(*a, **k):
        raise AssertionError("re-downloaded audio that was already cached")

    monkeypatch.setattr(audio.subprocess, "Popen", explode)
    result = audio.download_audio(url, dest)
    assert result.exists()
    assert result.read_bytes() == b"audio" * 40_000


def test_audio_sections_never_force_video_keyframes(tmp_path, monkeypatch):
    """Forced keyframes re-encode audio that is re-encoded again downstream.

    Same real 10-minute Twitch section:
      --force-keyframes-at-cuts: 13.13s, duration 600.000s
      stream copy:                2.72s, duration 600.004s

    4.8x slower for four milliseconds of difference, inside the downstream
    15-second overlap. The desk downloads audio only; video keyframes cannot
    improve a word timestamp.
    """
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    dest = tmp_path / "work"
    captured = []

    class Done:
        returncode = 0
        pid = 123

        def __init__(self, cmd, **kwargs):
            captured.append(cmd)
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "source.mp4").write_bytes(b"audio")

        def communicate(self, timeout):
            return "", ""

        def poll(self):
            return self.returncode

    monkeypatch.setattr(audio.subprocess, "Popen", Done)
    # The fake file is bytes, not media: the short-section guard measures it (18 Dec 2026).
    monkeypatch.setattr(audio, "probe_duration", lambda *_a, **_k: 600.0)
    audio.download_audio(
        "https://www.twitch.tv/videos/2866720987", dest,
        section_start=1800, section_duration=600)

    cmd = captured[0]
    assert "--download-sections" in cmd
    assert "--force-keyframes-at-cuts" not in cmd

