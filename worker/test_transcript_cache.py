"""A cache keyed on the wrong window serves stale work and calls it a hit.

Raising section_duration from 2h to 6h changed nothing, because the transcript
cache was keyed by VOD id alone. Later, moving section_start from 30m to zero
exposed the other half of the identity: duration alone cannot prove the cached
transcript contains the opening. Reprocessing johnqt's 4h50m watchparty printed

    [2/2] ok   johnqtcs             1 cards      36s (cached transcript)

and produced the same single card. The extra four hours were never
transcribed, and the run reported success in 36 seconds.

This is the same shape as the deck-identity bug from the same day: identity by
name rather than by content. Both fail silently and look like everything
worked.

The subtlety is the second case. mixwell's VOD is 1h34m; after skipping the
opening half hour there is only ~1.08h to transcribe. That transcript is
COMPLETE, and a naive "covered >= wanted" test would re-transcribe it on every
run forever. So transcripts now record the window they were MADE with, and a
transcript made with a window at least as large is a hit regardless of how
little audio existed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from run_batch import Job, transcript_covers_window  # noqa: E402


def write_transcript(
    path: Path,
    hours: float,
    made_with: int | None = None,
    made_start: int | None = None,
    words: list[dict] | None = None,
    chunk_failures: list[str] | None = None,
) -> Path:
    if words is None:
        words = [{"word": "hello", "start": 29.0, "end": 29.2}]
    payload = {
        "processedHours": hours,
        "words": words,
        "chunkFailures": chunk_failures or [],
    }
    if made_with is not None:
        payload["sectionDuration"] = made_with
    if made_start is not None:
        payload["sectionStart"] = made_start
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_a_cache_that_skipped_the_opening_never_satisfies_a_zero_start_job(
        tmp_path):
    job = Job("johnqtcs", "2872847771")
    cached = write_transcript(
        tmp_path / "t.json", hours=6.5, made_with=23_400, made_start=1_800,
    )

    assert transcript_covers_window(cached, job) is False


def test_a_two_hour_transcript_does_not_satisfy_a_six_and_a_half_hour_window(
        tmp_path):
    """The exact failure: johnqt reprocessed as a 36-second cache hit."""
    job = Job("johnqtcs", "2862901214")       # 6.5h window by default
    cached = write_transcript(
        tmp_path / "t.json", hours=2.0, made_with=7_200, made_start=0,
    )
    assert transcript_covers_window(cached, job) is False


def test_a_six_and_a_half_hour_transcript_satisfies_the_default_window(
        tmp_path):
    job = Job("johnqtcs", "2862901214")
    cached = write_transcript(
        tmp_path / "t.json", hours=6.5, made_with=23_400, made_start=0,
    )
    assert transcript_covers_window(cached, job) is True


def test_requested_window_metadata_cannot_hide_a_missing_opening_chunk(tmp_path):
    job = Job("johnqtcs", "2872847771")
    cached = write_transcript(
        tmp_path / "t.json",
        hours=6.5,
        made_with=23_400,
        made_start=0,
        words=[{"word": "late", "start": 1_800.0, "end": 1_800.2}],
    )
    assert transcript_covers_window(cached, job) is False


def test_any_recorded_chunk_failure_invalidates_the_cache(tmp_path):
    job = Job("johnqtcs", "2872847771")
    cached = write_transcript(
        tmp_path / "t.json",
        hours=6.5,
        made_with=23_400,
        made_start=0,
        chunk_failures=["chunk 0 failed"],
    )
    assert transcript_covers_window(cached, job) is False


def test_missing_chunk_failure_record_fails_closed(tmp_path):
    job = Job("johnqtcs", "2872847771")
    path = tmp_path / "t.json"
    path.write_text(json.dumps({
        "processedHours": 6.5,
        "sectionDuration": 23_400,
        "sectionStart": 0,
        "words": [{"word": "hello", "start": 29.0, "end": 29.2}],
    }), encoding="utf-8")
    assert transcript_covers_window(path, job) is False


def test_timestamp_without_text_is_not_word_evidence(tmp_path):
    job = Job("johnqtcs", "2872847771")
    cached = write_transcript(
        tmp_path / "t.json", hours=6.5, made_with=23_400,
        made_start=0, words=[{"start": 29.0, "end": 29.2}],
    )
    assert transcript_covers_window(cached, job) is False


def test_word_before_a_nonzero_requested_window_is_not_opening_evidence(tmp_path):
    job = Job("x", "1")
    job.section_start = 3_600
    job.section_duration = 7_200
    cached = write_transcript(
        tmp_path / "t.json", hours=2.0, made_with=7_200,
        made_start=3_600,
        words=[{"word": "stale", "start": 29.0, "end": 29.2}],
    )
    assert transcript_covers_window(cached, job) is False


def test_requested_window_without_words_fails_closed(tmp_path):
    job = Job("johnqtcs", "2872847771")
    cached = write_transcript(
        tmp_path / "t.json", hours=6.5, made_with=23_400,
        made_start=0, words=[],
    )
    assert transcript_covers_window(cached, job) is False


def test_a_short_vod_transcribed_fully_is_a_cache_hit(tmp_path):
    """mixwell's VOD is 1h34m — 1.08h of audio IS the whole thing.

    Without this, every run would re-transcribe him for nothing.
    """
    job = Job("mixwell", "2862638337")
    cached = write_transcript(
        tmp_path / "t.json", hours=1.0783, made_with=23_400, made_start=0,
    )
    assert transcript_covers_window(cached, job) is True


def test_a_transcript_made_with_a_bigger_window_is_a_hit(tmp_path):
    job = Job("x", "1")
    job.section_duration = 7200
    cached = write_transcript(
        tmp_path / "t.json", hours=0.5, made_with=23_400, made_start=0,
    )
    assert transcript_covers_window(cached, job) is True


def test_an_old_transcript_without_window_metadata_fails_closed(tmp_path):
    """Pre-existing transcripts may have started after the opening.

    Duration alone cannot prove a zero-start job contains the first half-hour,
    so the safe direction is one re-transcription rather than another miss.
    """
    job = Job("johnqtcs", "2862901214")
    cached = write_transcript(tmp_path / "t.json", hours=6.5)
    assert transcript_covers_window(cached, job) is False


def test_a_missing_transcript_is_not_a_hit(tmp_path):
    assert transcript_covers_window(tmp_path / "gone.json", Job("x", "1")) is False


def test_a_corrupt_transcript_is_not_a_hit(tmp_path):
    path = tmp_path / "t.json"
    path.write_text("{ not json", encoding="utf-8")
    assert transcript_covers_window(path, Job("x", "1")) is False


def test_a_zero_hour_transcript_is_not_a_hit(tmp_path):
    """A failed run can leave a transcript with no audio in it."""
    cached = write_transcript(tmp_path / "t.json", hours=0.0)
    assert transcript_covers_window(cached, Job("x", "1")) is False


@pytest.mark.parametrize("hours,expected", [
    (6.47, True),    # 23,292s — inside the 240s slack
    (5.50, False),   # an hour short is genuinely stale
])
def test_chunk_boundary_rounding_is_tolerated(hours, expected, tmp_path):
    job = Job("x", "1")                        # 6.5h = 23,400s
    cached = write_transcript(
        tmp_path / "t.json", hours=hours, made_start=0,
    )
    assert transcript_covers_window(cached, job) is expected
