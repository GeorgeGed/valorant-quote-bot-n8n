"""The credit line is the reader's route back to the source.

If the date is wrong, or the credit names a clip channel instead of the person
who actually said it, the line is worse than useless — it sends someone to the
wrong VOD. These tests hold both.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

import source_credit
from source_credit import (
    credit_line_from_timestamp,
    format_date,
    pacific_date,
    source_label,
    strip_existing_credit,
)

# FNS's 2026-08-29 stream: 20:55 UTC, which is 13:55 the same day in Pacific.
FNS_STREAM = 1788036947
# johnqt's stream: 15:04 UTC on the 30th -> 08:04 Pacific, still the 30th.
JOHNQT_STREAM = 1788102245


def test_mutable_vod_date_cache_is_outside_read_only_code():
    module_dir = Path(source_credit.__file__).parent.resolve()
    assert source_credit.CACHE_PATH.parent.resolve() != module_dir
    assert source_credit.CACHE_PATH.name == "vod_dates.json"


def test_cache_save_creates_persistent_parent(tmp_path, monkeypatch):
    cache = tmp_path / "nested" / "vod_dates.json"
    monkeypatch.setattr(source_credit, "CACHE_PATH", cache)
    monkeypatch.setattr(source_credit, "LEGACY_CACHE_PATH", tmp_path / "none.json")

    source_credit._save_cache({"vod": {"timestamp": 123}})

    assert json.loads(cache.read_text()) == {"vod": {"timestamp": 123}}


def test_date_is_the_streams_date_in_pacific():
    assert format_date(pacific_date(FNS_STREAM)) == "Aug 29"
    assert format_date(pacific_date(JOHNQT_STREAM)) == "Aug 30"


def test_utc_evening_is_still_the_same_pacific_day():
    """A 20:55 UTC stream is 13:55 Pacific — the same date, not the next one."""
    assert pacific_date(FNS_STREAM) == datetime.date(2026, 8, 29)


def test_utc_early_morning_is_the_previous_pacific_day():
    """03:00 UTC on the 30th is 20:00 Pacific on the 29th.

    This is the case a naive UTC-only implementation gets wrong, and it is not
    rare: a US streamer going live in the evening lands here every night.
    """
    # 2026-08-30 03:00 UTC
    timestamp = int(
        datetime.datetime(2026, 8, 30, 3, 0, tzinfo=datetime.timezone.utc).timestamp()
    )
    assert pacific_date(timestamp) == datetime.date(2026, 8, 29)


def test_day_is_not_zero_padded():
    day = datetime.date(2026, 9, 3)
    assert format_date(day) == "Sep 3"


def test_credit_names_the_streamer():
    line = credit_line_from_timestamp("FNS", FNS_STREAM)
    assert line == "[FNS Stream, Aug 29]"


@pytest.mark.parametrize("uploader", ["AloneVal", "ValoCook", "newsval"])
def test_clip_channel_never_takes_the_credit(uploader):
    """A re-upload is still the streamer's material.

    The editor: 'if you take it from youtube, again use the streamer since the
    youtuber takes it from the streamer.'
    """
    line = credit_line_from_timestamp("Zellsis", FNS_STREAM, uploader=uploader)
    assert line == "[Zellsis Stream, Aug 29]"
    assert uploader.lower() not in line.lower()


def test_interview_show_is_named_alongside_the_speaker():
    """An interview is not a re-cut stream — the show made it, and is credited."""
    line = credit_line_from_timestamp("JoshRT", JOHNQT_STREAM, uploader="Pedro Romero")
    assert line == "[JoshRT, Pedro Romero interview, Aug 30]"


def test_source_label_defaults_to_stream():
    assert source_label("ARDIIS") == "ARDIIS Stream"


def test_recomposing_does_not_stack_two_credits():
    card = '🎙️ FNS 🇨🇦 on something:\n\n"A quote."\n\n[FNS Stream, Aug 29]'
    stripped = strip_existing_credit(card)
    assert stripped.endswith('"A quote."')
    assert "[" not in stripped.split('"A quote."')[-1]
    # And it is idempotent — stripping twice does not eat the quote.
    assert strip_existing_credit(stripped) == stripped


def test_an_interview_clip_is_credited_to_the_show_not_a_stream():
    """ALO Talks interviews went out as "[Nbs Stream, Sep 14]".

    The uploader cache holds "alo | Esports Content Creator", which matches no
    key in INTERVIEW_SHOWS. The channel the clip was fetched from does.
    """
    from source_credit import source_label
    assert source_label("Nbs", "alotalksesports") == "Nbs, ALO Talks interview"
    assert source_label("FNS", "aloneval") == "FNS Stream"
