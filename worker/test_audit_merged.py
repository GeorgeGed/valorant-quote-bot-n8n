"""Auditing a MERGED batch — quotes from several VODs in one file.

Two failures this guards against, in order of how badly they hurt:

  1. **Cross-stream verification.** Every VOD starts at t=0, so flattening all
     transcripts into one timeline lets a quote "verify" against a different
     streamer's audio at the same offset. A fabricated quote could pass by
     coincidence. Each quote is checked against the transcript of its OWN
     vodUrl, and a quote with no matching transcript fails.

  2. **False alarm on a merged file.** audit.py read only embedded
     `transcript_segments`, which a merged batch does not have, so all 93 real
     cards failed with "no transcript words found" — indistinguishable from
     fabrication. That noise is what makes a reviewer stop reading failures.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

AUDIT = Path(__file__).parent / "audit.py"

VOD_A = "https://www.twitch.tv/videos/1111"
VOD_B = "https://www.twitch.tv/videos/2222"


def words(text: str, start: float = 100.0):
    """Word timings for a sentence, one word per 0.5s."""
    out = []
    at = start
    for token in text.split():
        out.append({"text": token, "start": round(at, 2), "end": round(at + 0.4, 2)})
        at += 0.5
    return out


def write(tmp_path: Path, name: str, payload: dict) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def run_audit(batch: str, transcripts: list[str]):
    return subprocess.run(
        [sys.executable, str(AUDIT), batch, "--transcripts", *transcripts],
        capture_output=True, text=True, check=False)


def quote(vod: str, text: str, start: float = 100.0):
    span = words(text, start)
    return {
        "vodUrl": vod, "startSeconds": span[0]["start"], "endSeconds": span[-1]["end"],
        "verbatimQuote": text, "tweetDraft": f'🎙️ X on Y:\n\n"{text}"',
        "transcriptConfidence": 1.0, "timestampMatched": True,
        "speakerConfidence": 0.72, "speakerBasis": "test", "corrections": [],
        "leadIn": "Y", "shelfLife": "evergreen", "verify": [],
        "_streamer": "X",
    }


def test_merged_batch_verifies_against_the_right_transcripts(tmp_path):
    said_a = "paper rex have always had the exact same issue"
    said_b = "we made so many individual mistakes today"
    batch = write(tmp_path, "batch.json", {
        "streamer": "multiple", "stream_title": "merged",
        "quotes": [quote(VOD_A, said_a), quote(VOD_B, said_b)],
    })
    ta = write(tmp_path, "ta.json", {"vodUrl": VOD_A, "words": words(said_a)})
    tb = write(tmp_path, "tb.json", {"vodUrl": VOD_B, "words": words(said_b)})

    result = run_audit(batch, [ta, tb])
    assert result.returncode == 0, result.stdout[-2000:]
    assert "verified word-for-word" in result.stdout


def test_a_quote_never_verifies_against_another_streamers_audio(tmp_path):
    """The dangerous one.

    VOD B's transcript contains exactly the claimed words at t=100. VOD A —
    which the quote claims — was silent in that window and has words only far
    later. So a flattened timeline finds VOD B's words at the claimed offset
    and PASSES a quote attributed to the wrong stream; per-VOD scoping finds
    nothing on VOD A and fails it.

    Verified by mutation: flattening `source` makes this test fail.
    """
    claimed = "we made so many individual mistakes today"
    batch = write(tmp_path, "batch.json", {
        "streamer": "multiple", "stream_title": "merged",
        "quotes": [quote(VOD_A, claimed, start=100.0)],
    })
    # VOD A has no words anywhere near t=100 — the quote cannot come from it.
    ta = write(tmp_path, "ta.json",
               {"vodUrl": VOD_A, "words": words("unrelated talk much later", 900.0)})
    # VOD B has precisely those words at precisely that time.
    tb = write(tmp_path, "tb.json",
               {"vodUrl": VOD_B, "words": words(claimed, 100.0)})

    result = run_audit(batch, [ta, tb])
    assert result.returncode == 1, (
        "a quote verified against another VOD's audio at the same timestamp")
    assert "FAIL" in result.stdout


def test_a_quote_with_no_transcript_fails(tmp_path):
    """Missing evidence is a failure, never a pass by default."""
    said = "this vod was never transcribed at all"
    batch = write(tmp_path, "batch.json", {
        "streamer": "multiple", "stream_title": "merged",
        "quotes": [quote("https://www.twitch.tv/videos/9999", said)],
    })
    ta = write(tmp_path, "ta.json", {"vodUrl": VOD_A, "words": words(said)})

    result = run_audit(batch, [ta])
    assert result.returncode == 1


def test_explicit_transcripts_cannot_fall_back_to_embedded_card_evidence(
        tmp_path):
    """Supplying immutable source evidence disables caller-controlled fallback."""
    said = "this embedded evidence was rewritten with the card"
    claimed_vod = "https://www.twitch.tv/videos/9999"
    batch = write(tmp_path, "batch.json", {
        "streamer": "multiple",
        "stream_title": "merged",
        "quotes": [quote(claimed_vod, said)],
        "transcript_segments": [{"words": words(said)}],
    })
    external = write(tmp_path, "external.json", {
        "vodUrl": VOD_A,
        "words": words("different authenticated source words"),
    })

    result = run_audit(batch, [external])

    assert result.returncode == 1
    assert "no transcript words" in result.stdout


def test_duplicate_external_transcripts_do_not_duplicate_words(tmp_path):
    said = "duplicate transcript sources must stay word exact"
    merged = write(tmp_path, "merged.json", {
        "streamer": "multiple", "stream_title": "merged",
        "quotes": [quote(VOD_A, said)],
    })
    transcript = {"vodUrl": VOD_A, "words": words(said)}
    ta = write(tmp_path, "ta.json", transcript)
    tb = write(tmp_path, "tb.json", transcript)

    result = run_audit(merged, [ta, tb])
    assert result.returncode == 0, result.stdout[-2000:]


def test_pipeline_batch_can_supply_external_transcript_evidence(tmp_path):
    said = "pipeline batches keep their own transcript segments"
    merged = write(tmp_path, "merged.json", {
        "streamer": "multiple", "stream_title": "merged",
        "quotes": [quote(VOD_A, said)],
    })
    source_batch = write(tmp_path, "source.json", {
        "quotes": [{"vodUrl": VOD_A}],
        "transcript_segments": [{"words": words(said)}],
    })

    result = run_audit(merged, [source_batch])
    assert result.returncode == 0, result.stdout[-2000:]


def test_transcripts_using_text_or_word_keys_both_load(tmp_path):
    """Transcripts write 'text'; the audit path historically expected 'word'."""
    said = "both key spellings must be accepted here"
    batch = write(tmp_path, "batch.json", {
        "streamer": "s", "stream_title": "t", "quotes": [quote(VOD_A, said)]})
    spelled_word = [
        {"word": w["text"], "text": w["text"], "start": w["start"], "end": w["end"]}
        for w in words(said)
    ]
    ta = write(tmp_path, "ta.json", {"vodUrl": VOD_A, "words": spelled_word})
    assert run_audit(batch, [ta]).returncode == 0
