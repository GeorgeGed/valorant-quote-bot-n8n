"""Audio cache storage must not duplicate multi-hundred-MB VOD files."""

from pathlib import Path
from collections import namedtuple
import ast
import sys
import threading
import time

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import audio  # noqa: E402
import budget  # noqa: E402
import railway_service  # noqa: E402
import run_batch  # noqa: E402


def test_storing_audio_uses_a_hard_link_on_the_same_volume(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    work = tmp_path / "work"
    work.mkdir()
    source = work / "source.mp4"
    source.write_bytes(b"a" * 200_000)
    monkeypatch.setattr(audio, "AUDIO_CACHE", cache)
    url = "https://www.twitch.tv/videos/2867033974"

    audio._store_audio(url, 1800, 21600, source)

    cached = audio._cached_audio(url, 1800, 21600)
    assert cached is not None
    assert cached.stat().st_ino == source.stat().st_ino


def test_failed_cross_volume_copy_never_publishes_partial_cache(
        tmp_path, monkeypatch):
    source = tmp_path / "source.mp4"
    target = tmp_path / "cache" / "target.mp4"
    source.write_bytes(b"new" * 100_000)
    target.parent.mkdir()
    target.write_bytes(b"old-complete")

    def no_hard_link(_source, _target):
        raise OSError("cross-device link")

    def partial_copy(_source, destination):
        Path(destination).write_bytes(b"partial" * 30_000)
        raise OSError("no space left")

    monkeypatch.setattr(audio.os, "link", no_hard_link)
    monkeypatch.setattr(audio.shutil, "copy2", partial_copy)

    try:
        audio._link_or_copy(source, target)
    except OSError:
        pass
    else:
        raise AssertionError("copy failure should propagate")

    assert target.read_bytes() == b"old-complete"
    assert list(target.parent.iterdir()) == [target]


def test_concurrent_cross_volume_stores_preserve_free_space_reserve(
        tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    sources = []
    for index in range(4):
        source = tmp_path / f"source-{index}.mp4"
        source.write_bytes(b"x" * 200)
        sources.append(source)
    monkeypatch.setattr(audio, "AUDIO_CACHE", cache)
    monkeypatch.setattr(audio, "STORAGE_MIN_FREE_BYTES", 100, raising=False)
    monkeypatch.setattr(
        audio, "_same_volume", lambda _source, _target: False, raising=False)
    monkeypatch.setattr(
        audio, "prune_audio_pressure", lambda *_args, **_kwargs: (0, 0),
        raising=False)

    usage = namedtuple("usage", "total used free")
    free = 500
    active = 0
    most_active = 0
    guard = threading.Lock()

    def disk_usage(_path):
        with guard:
            return usage(1_000, 1_000 - free, free)

    def copy_across_volume(_source, target):
        nonlocal free, active, most_active
        with guard:
            active += 1
            most_active = max(most_active, active)
        time.sleep(0.03)
        Path(target).write_bytes(b"cached")
        with guard:
            free -= 200
            active -= 1

    monkeypatch.setattr(audio.shutil, "disk_usage", disk_usage)
    monkeypatch.setattr(audio, "_link_or_copy", copy_across_volume)
    results = []
    threads = [
        threading.Thread(
            target=lambda i=i: results.append(audio._store_audio(
                f"https://www.twitch.tv/videos/{2867033974 + i}",
                1800, 21600, sources[i])))
        for i in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)

    assert all(not thread.is_alive() for thread in threads)
    assert results.count(True) == 2
    assert results.count(False) == 2
    assert free == 100
    assert most_active == 1


def test_prefetch_requires_durable_cache_admission(tmp_path, monkeypatch):
    job = run_batch.Job("gofns", "2867033974", 1800, 21600)
    seen = {}
    monkeypatch.setattr(audio, "_cached_audio", lambda *_args: None)

    def held_download(_url, _dest, **kwargs):
        seen.update(kwargs)
        raise audio.AudioError("storage capacity held")

    monkeypatch.setattr(audio, "download_audio", held_download)

    ok, note = run_batch.prefetch_audio(job, timeout_seconds=60)

    assert ok is False
    assert note == "storage capacity held"
    assert seen["require_cache"] is True


def test_every_pipeline_download_requires_cache_admission():
    tree = ast.parse((WORKER / "pipeline.py").read_text())
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "download_audio"
    ]

    assert len(calls) == 2
    for call in calls:
        values = {keyword.arg: keyword.value for keyword in call.keywords}
        required = values.get("require_cache")
        assert isinstance(required, ast.Constant) and required.value is True


def test_cache_lookup_treats_concurrent_unlink_as_a_miss(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    url = "https://www.twitch.tv/videos/2867033974"
    monkeypatch.setattr(audio, "AUDIO_CACHE", cache)
    cached = cache / f"{audio._cache_key(url, 1800, 21600)}.mp4"
    cached.write_bytes(b"audio" * 30_000)
    original_exists = audio.Path.exists
    original_stat = audio.Path.stat

    def exists(path):
        return True if path == cached else original_exists(path)

    def disappearing_stat(path, *args, **kwargs):
        if path == cached:
            raise FileNotFoundError(cached)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(audio.Path, "exists", exists)
    monkeypatch.setattr(audio.Path, "stat", disappearing_stat)

    assert audio._cached_audio(url, 1800, 21600) is None


def test_pressure_cannot_evict_cache_during_work_link_creation(
        tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    work = tmp_path / "work"
    cache.mkdir()
    url = "https://www.twitch.tv/videos/2867033974"
    monkeypatch.setattr(audio, "AUDIO_CACHE", cache)
    # The cache hit is measured against the section asked for (worker/audio.py,
    # 18 Dec 2026); these fixtures are bytes, not media, so the probe is faked.
    monkeypatch.setattr(audio, "probe_duration", lambda *_a, **_k: 21600.0)
    cached = cache / f"{audio._cache_key(url, 1800, 21600)}.mp4"
    cached.write_bytes(b"audio" * 30_000)

    linking = threading.Event()
    continue_link = threading.Event()
    original_link = audio.os.link

    def paused_link(source, target):
        if Path(source) == cached:
            linking.set()
            assert continue_link.wait(3)
        return original_link(source, target)

    monkeypatch.setattr(audio.os, "link", paused_link)
    result = []
    errors = []

    def consume():
        try:
            result.append(audio.download_audio(
                url, work, ytdlp_bin="must-not-run",
                section_start=1800, section_duration=21600))
        except Exception as exc:
            errors.append(exc)

    consumer = threading.Thread(target=consume)
    consumer.start()
    assert linking.wait(3)
    removed, _freed = railway_service.prune_audio_pressure(
        cache, max_bytes=0, min_free_bytes=1, free_bytes=0)
    continue_link.set()
    consumer.join(timeout=3)

    assert not consumer.is_alive()
    assert removed == 0
    assert errors == []
    assert result and result[0].exists()


def test_purging_cache_keeps_the_work_hard_link_readable(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    work = tmp_path / "work"
    work.mkdir()
    source = work / "source.mp4"
    source.write_bytes(b"a" * 200_000)
    monkeypatch.setattr(audio, "AUDIO_CACHE", cache)
    url = "https://www.twitch.tv/videos/2867033974"
    audio._store_audio(url, 1800, 21600, source)

    removed, freed = audio.purge_cached_audio(url, 1800, 21600)

    assert (removed, freed) == (1, 200_000)
    assert audio._cached_audio(url, 1800, 21600) is None
    assert source.read_bytes() == b"a" * 200_000


def test_cache_hit_is_hard_linked_into_work_directory(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    work = tmp_path / "work"
    cache.mkdir()
    monkeypatch.setattr(audio, "AUDIO_CACHE", cache)
    # The cache hit is measured against the section asked for (worker/audio.py,
    # 18 Dec 2026); these fixtures are bytes, not media, so the probe is faked.
    monkeypatch.setattr(audio, "probe_duration", lambda *_a, **_k: 21600.0)
    url = "https://www.twitch.tv/videos/2867033974"
    key = audio._cache_key(url, 1800, 21600)
    cached = cache / f"{key}.mp4"
    cached.write_bytes(b"a" * 200_000)

    source = audio.download_audio(
        url, work, section_start=1800, section_duration=21600)

    assert source.suffix == ".mp4"
    assert source.stat().st_ino == cached.stat().st_ino


def test_successful_job_purges_its_audio_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(run_batch, "WORK_DIR", tmp_path)
    job = run_batch.Job("gofns", "2867033974")
    purged = []

    class Ledger:
        def check(self):
            return None

    def run_step(_args, label, _timeout):
        if label == "select":
            job.cards.write_text('{"quotes": []}')
        return True, ""

    monkeypatch.setattr(budget, "default_ledger", lambda: Ledger())
    monkeypatch.setattr(run_batch, "run_step", run_step)
    monkeypatch.setattr(
        audio, "purge_cached_audio",
        lambda url, start, duration: purged.append((url, start, duration)),
        raising=False,
    )

    result = run_batch._process_locked(
        job, timeout=60, force=True, result={}, started=time.monotonic())

    assert result["ok"] is True
    assert purged == [(job.url, job.section_start, job.section_duration)]


def test_failed_job_keeps_audio_cache_for_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(run_batch, "WORK_DIR", tmp_path)
    job = run_batch.Job("gofns", "2867033974")
    purged = []

    class Ledger:
        def check(self):
            return None

    monkeypatch.setattr(budget, "default_ledger", lambda: Ledger())
    monkeypatch.setattr(
        run_batch, "run_step",
        lambda _args, label, _timeout: (False, "transcribe failed")
        if label == "transcribe" else (True, ""),
    )
    monkeypatch.setattr(
        audio, "purge_cached_audio",
        lambda *_args: purged.append(True),
        raising=False,
    )

    result = run_batch._process_locked(
        job, timeout=60, force=True, result={"ok": False},
        started=time.monotonic())

    assert result["ok"] is False
    assert purged == []
