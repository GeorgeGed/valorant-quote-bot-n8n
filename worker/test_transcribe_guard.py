"""The chunk-overrun guard, which is only worth having if it actually fires.

A johnqt VOD spent two hours on a 90-minute section. Sampling the process
showed mlx alive on the GPU inside eval_impl — not a deadlock, but a repetition
loop it would never leave. The budget check logged a warning and carried on,
which is useless unattended: the run was holding up three more streamers.

These tests assert the guard stops the VOD, and — more importantly — that it
does not fire on a healthy slow-ish run.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pipeline  # noqa: E402
from pipeline import Chunk  # noqa: E402
from transcribe import Word  # noqa: E402


class FakeConfig:
    transcribe_backend = "local"
    openai_api_key = "unused"
    transcribe_model = "whisper-1"
    local_whisper_model = "distil-large-v3"


def _chunks(count: int) -> list[Chunk]:
    return [
        Chunk(
            index=i,
            path=Path(f"/tmp/chunk{i}.wav"),
            offset_seconds=float(i * 600),
            duration_seconds=600.0,
        )
        for i in range(count)
    ]


def _words(offset: float) -> list[Word]:
    return [Word("word", offset, offset + 0.4)]


def test_repeated_overruns_abandon_the_vod(monkeypatch):
    """Three slow chunks stop the run instead of grinding on forever."""
    monkeypatch.setenv("CHUNK_TIMEOUT_SECONDS", "10")
    monkeypatch.setattr(pipeline, "MAX_SLOW_CHUNKS", 3)

    # Every chunk takes 60s against a 10s budget.
    clock = iter(range(0, 100_000, 60))
    with mock.patch.object(pipeline.time, "monotonic", lambda: next(clock)), \
         mock.patch.object(
             pipeline, "transcribe_chunk",
             side_effect=lambda path, off, **kw: ("word", _words(off)),
         ) as fake:
        words, segments, failures = pipeline.transcribe_chunks(_chunks(20), FakeConfig())

    # Stopped early rather than transcribing all twenty.
    assert fake.call_count == 3, f"expected to abandon after 3 overruns, ran {fake.call_count}"
    assert len(segments) == 2, "the chunk that tripped the guard is not kept"
    # Whatever was transcribed before the guard tripped is still returned:
    # partial output beats nothing.
    assert words


def test_a_healthy_run_is_never_abandoned(monkeypatch):
    """A run inside its budget must complete every chunk."""
    monkeypatch.setenv("CHUNK_TIMEOUT_SECONDS", "900")
    monkeypatch.setattr(pipeline, "MAX_SLOW_CHUNKS", 3)

    clock = iter(range(0, 100_000, 30))  # 30s per chunk, well inside budget
    with mock.patch.object(pipeline.time, "monotonic", lambda: next(clock)), \
         mock.patch.object(
             pipeline, "transcribe_chunk",
             side_effect=lambda path, off, **kw: ("word", _words(off)),
         ) as fake:
        words, segments, failures = pipeline.transcribe_chunks(_chunks(8), FakeConfig())

    assert fake.call_count == 8
    assert len(segments) == 8
    assert failures == 0


def test_isolated_slow_chunks_do_not_trip_the_guard(monkeypatch):
    """Two slow chunks in a long run is a hard passage, not a degraded backend."""
    monkeypatch.setenv("CHUNK_TIMEOUT_SECONDS", "100")
    monkeypatch.setattr(pipeline, "MAX_SLOW_CHUNKS", 3)

    # Chunks 0 and 1 overrun; the rest are fast. The guard counts overruns for
    # the whole VOD, so two is under the limit and the run completes.
    durations = [200, 200] + [10] * 8
    stamps: list[int] = []
    now = 0
    for d in durations:
        stamps.extend([now, now + d])
        now += d + 1
    clock = iter(stamps)

    with mock.patch.object(pipeline.time, "monotonic", lambda: next(clock)), \
         mock.patch.object(
             pipeline, "transcribe_chunk",
             side_effect=lambda path, off, **kw: ("word", _words(off)),
         ) as fake:
        words, segments, failures = pipeline.transcribe_chunks(_chunks(10), FakeConfig())

    assert fake.call_count == 10, "two overruns must not abandon a ten-chunk VOD"
