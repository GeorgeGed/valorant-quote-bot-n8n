"""Tests for audit.py — the final gate before anything is posted.

The auditor is what stands between a corrupted quote and a published tweet, so
it must fail loudly on exactly the conditions that matter. These tests are
modelled on a real defect: a VOD run displayed "I did say 6 half" when the
transcript said "I did say 6 .6 half".

Run: python -m pytest worker/test_audit.py -v
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

WORKER_DIR = Path(__file__).resolve().parent
AUDIT = WORKER_DIR / "audit.py"


def build_result(quote_overrides: dict | None = None, words: list[dict] | None = None) -> dict:
    """A minimal pipeline result: one quote backed by four transcript words."""
    words = words or [
        {"text": "we", "start": 100.0, "end": 100.4},
        {"text": "are", "start": 100.5, "end": 100.8},
        {"text": "definitely", "start": 100.9, "end": 101.6},
        {"text": "winning", "start": 101.7, "end": 102.4},
    ]
    quote = {
        "vodUrl": "https://www.twitch.tv/videos/123456",
        "streamTitle": "Test stream",
        "startSeconds": 100.0,
        "endSeconds": 102.4,
        "verbatimQuote": "we are definitely winning",
        "leadIn": "the match",
        "tweetDraft": "",
        "context": "Testing.",
        "speakerConfidence": 0.72,
        "speakerBasis": "heuristic: no diarization",
        "transcriptConfidence": 1.0,
        "timestampMatched": True,
    }
    quote.update(quote_overrides or {})
    if not quote_overrides or "tweetDraft" not in quote_overrides:
        quote["tweetDraft"] = (
            '🎙️ tester on the match:\n\n'
            f'"{quote["verbatimQuote"]}"'
        )
    return {
        "vod_id": "123456",
        "streamer": "tester",
        "stream_title": "Test stream",
        "vod_url": "https://www.twitch.tv/videos/123456",
        "processed_hours": 0.1,
        "quotes": [quote],
        "transcript_segments": [
            {
                "segmentIndex": 0,
                "startSeconds": 100.0,
                "endSeconds": 102.4,
                "text": "we are definitely winning",
                "words": words,
            }
        ],
        "rejections": {},
        "chunk_failures": 0,
        "words_transcribed": len(words),
    }


def run_audit(tmp_path: Path, result: dict) -> subprocess.CompletedProcess:
    path = tmp_path / "result.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(AUDIT), str(path)],
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_clean_result_passes_with_exit_zero(tmp_path):
    proc = run_audit(tmp_path, build_result())
    assert proc.returncode == 0, proc.stdout
    assert "verified word-for-word" in proc.stdout


def test_publishable_draft_cannot_change_the_verified_quote(tmp_path):
    result = build_result({
        "tweetDraft": (
            '🎙️ tester on the match:\n\n'
            '"we are definitely losing"'
        ),
    })
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 1
    assert "draft quote differs" in proc.stdout
    assert "Do not post" in proc.stdout


def test_publishable_draft_cannot_drop_a_filler_from_verbatim_quote(tmp_path):
    words = [
        {"text": "we", "start": 100.0, "end": 100.4},
        {"text": "are", "start": 100.5, "end": 100.8},
        {"text": "um", "start": 100.81, "end": 100.88},
        {"text": "definitely", "start": 100.9, "end": 101.6},
        {"text": "winning", "start": 101.7, "end": 102.4},
    ]
    result = build_result({
        "verbatimQuote": "we are um definitely winning",
        "tweetDraft": (
            '🎙️ tester on the match:\n\n'
            '"we are definitely winning"'
        ),
    }, words=words)

    proc = run_audit(tmp_path, result)

    assert proc.returncode == 1
    assert "draft quote differs" in proc.stdout


def test_post_enrichment_pair_cannot_change_casing_together(tmp_path):
    digest = hashlib.sha256(
        json.dumps(
            ["we are definitely winning", "we are definitely winning"],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    result = build_result({
        "_batch": "c-tester-1.json",
        "_auditedPostingDigest": digest,
        "verbatimQuote": "WE ARE DEFINITELY WINNING",
        "tweetDraft": (
            '🎙️ tester on the match:\n\n'
            '"WE ARE DEFINITELY WINNING"'
        ),
    })

    proc = run_audit(tmp_path, result)

    assert proc.returncode == 1
    assert "posting digest differs" in proc.stdout


def test_publishable_draft_header_must_match_the_card_fields(tmp_path):
    result = build_result({
        "tweetDraft": (
            '🎙️ tester on a fabricated roster move:\n\n'
            '"we are definitely winning"'
        ),
    })

    proc = run_audit(tmp_path, result)

    assert proc.returncode == 1
    assert "draft structure differs" in proc.stdout


def test_publishable_draft_cannot_append_unstructured_claims(tmp_path):
    result = build_result({
        "tweetDraft": (
            '🎙️ tester on the match:\n\n'
            '"we are definitely winning"\n\n'
            'Sources confirm a signing'
        ),
    })

    proc = run_audit(tmp_path, result)

    assert proc.returncode == 1
    assert "draft structure differs" in proc.stdout


def test_auditor_resolves_twitch_login_before_checking_flagged_byline(tmp_path):
    result = build_result({
        "tweetDraft": (
            '🎙️ JohnQT 🇲🇦 on the match:\n\n'
            '"we are definitely winning"'
        ),
    })
    result["streamer"] = "johnqtcs"

    proc = run_audit(tmp_path, result)

    assert proc.returncode == 0, proc.stdout


def test_publishable_draft_credits_must_match_structured_fields(tmp_path):
    result = build_result({
        "streamCredit": "",
        "sourceCredit": "",
        "tweetDraft": (
            '🎙️ tester on the match:\n\n'
            '"we are definitely winning"\n\n'
            '[Sources confirm a signing]'
        ),
    })

    proc = run_audit(tmp_path, result)

    assert proc.returncode == 1
    assert "draft structure differs" in proc.stdout


def test_dropped_word_is_caught(tmp_path):
    """The exact real-world defect: a word missing from the displayed quote."""
    result = build_result({"verbatimQuote": "we are winning"})  # "definitely" dropped
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 1
    assert "MISMATCH" in proc.stdout
    assert "Do not post" in proc.stdout


def test_added_word_is_caught(tmp_path):
    """A quote must not contain words the transcript never had."""
    result = build_result({"verbatimQuote": "we are definitely winning today"})
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 1
    assert "MISMATCH" in proc.stdout


def test_reordered_words_are_caught(tmp_path):
    result = build_result({"verbatimQuote": "definitely we are winning"})
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 1


def test_draft_over_max_chars_is_caught(tmp_path, monkeypatch):
    """The card is the post; the ceiling is the X Premium limit by default."""
    result = build_result({"tweetDraft": "x" * 4001})
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 1
    assert "4000" in proc.stdout or "exceeds" in proc.stdout


def test_low_transcript_confidence_is_caught(tmp_path):
    result = build_result({"transcriptConfidence": 0.5})
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 1
    assert "0.86" in proc.stdout


def test_timestamp_pointing_at_no_words_is_caught(tmp_path):
    """A span outside the transcript must never be reported as verified."""
    result = build_result({"startSeconds": 9000.0, "endSeconds": 9005.0})
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 1
    assert "no transcript words" in proc.stdout


def test_repeated_speech_is_not_read_as_corruption(tmp_path):
    """Real speech repeats for emphasis; that is not a dropped word."""
    words = [
        {"text": "year", "start": 100.0, "end": 100.3},
        {"text": "after", "start": 100.4, "end": 100.7},
        {"text": "year", "start": 100.8, "end": 101.1},
        {"text": "after", "start": 101.2, "end": 101.5},
        {"text": "year", "start": 101.6, "end": 101.9},
    ]
    result = build_result({"verbatimQuote": "year after year after year"}, words=words)
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 0, proc.stdout


def test_audit_rejects_a_dropped_repeated_phrase(tmp_path):
    """A real repeated phrase cannot be erased as a chunk-overlap artefact."""
    words = [
        {"text": "year", "start": 100.0, "end": 100.3},
        {"text": "after", "start": 100.4, "end": 100.7},
        {"text": "year", "start": 100.8, "end": 101.1},
        {"text": "after", "start": 101.2, "end": 101.5},
        {"text": "year", "start": 101.6, "end": 101.9},
    ]
    result = build_result({"verbatimQuote": "year after year"}, words=words)

    proc = run_audit(tmp_path, result)

    assert proc.returncode == 1
    assert "MISMATCH" in proc.stdout


def test_team_flags_are_not_read_as_reworded(tmp_path):
    """A verified flag is an annotation beside a name, not a word change."""
    words = [
        {"text": "lost", "start": 100.0, "end": 100.3},
        {"text": "to", "start": 100.4, "end": 100.5},
        {"text": "BBL", "start": 100.6, "end": 101.0},
        {"text": "again", "start": 101.1, "end": 101.5},
    ]
    result = build_result({"verbatimQuote": "lost to BBL 🇹🇷 again"}, words=words)
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 0, proc.stdout


def test_filler_phrase_removal_is_allowed(tmp_path):
    """'you know' may be stripped; a lone content word may not."""
    words = [
        {"text": "when", "start": 100.0, "end": 100.3},
        {"text": "you", "start": 100.4, "end": 100.5},
        {"text": "know", "start": 100.6, "end": 100.8},
        {"text": "they", "start": 100.9, "end": 101.1},
        {"text": "collapse", "start": 101.2, "end": 101.8},
    ]
    ok = build_result({"verbatimQuote": "when they collapse"}, words=words)
    assert run_audit(tmp_path, ok).returncode == 0

    # Dropping a content word is still corruption.
    bad = build_result({"verbatimQuote": "when you know collapse"}, words=words)
    assert run_audit(tmp_path, bad).returncode == 1


def test_flag_before_punctuation_is_not_an_extra_token(tmp_path):
    """'BBL 🇹🇷.' must reduce to 'bbl.' — not 'bbl' + a stray '.'."""
    words = [
        {"text": "lost", "start": 100.0, "end": 100.3},
        {"text": "a", "start": 100.4, "end": 100.5},
        {"text": "BBL.", "start": 100.6, "end": 101.0},
        {"text": "They", "start": 101.1, "end": 101.4},
        {"text": "didn't", "start": 101.5, "end": 101.9},
    ]
    result = build_result(
        {"verbatimQuote": "lost a BBL 🇹🇷. They didn't"}, words=words
    )
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 0, proc.stdout


def test_declared_correction_is_accepted(tmp_path):
    """A logged caption repair is legitimate and must not read as corruption."""
    words = [
        {"text": "veril", "start": 100.0, "end": 100.4},
        {"text": "are", "start": 100.5, "end": 100.8},
        {"text": "definitely", "start": 100.9, "end": 101.6},
        {"text": "winning", "start": 101.7, "end": 102.4},
    ]
    result = build_result(
        {
            "verbatimQuote": "VARREL are definitely winning",
            "corrections": ["veril → VARREL"],
        },
        words=words,
    )
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 0, proc.stdout


def test_undeclared_substitution_is_still_caught(tmp_path):
    """The same swap WITHOUT a logged correction must fail."""
    words = [
        {"text": "veril", "start": 100.0, "end": 100.4},
        {"text": "are", "start": 100.5, "end": 100.8},
        {"text": "definitely", "start": 100.9, "end": 101.6},
        {"text": "winning", "start": 101.7, "end": 102.4},
    ]
    result = build_result(
        {"verbatimQuote": "VARREL are definitely winning", "corrections": []},
        words=words,
    )
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 1
    assert "MISMATCH" in proc.stdout


def test_declared_semantic_rewrite_is_still_caught(tmp_path):
    """A caller cannot bless a meaning change by inventing a correction."""
    words = [
        {"text": "they", "start": 100.0, "end": 100.3},
        {"text": "won", "start": 100.4, "end": 100.7},
        {"text": "today", "start": 100.8, "end": 101.2},
    ]
    result = build_result(
        {
            "verbatimQuote": "they lost today",
            "corrections": ["won → lost"],
        },
        words=words,
    )

    proc = run_audit(tmp_path, result)

    assert proc.returncode == 1
    assert "MISMATCH" in proc.stdout


def test_inverted_span_is_caught(tmp_path):
    result = build_result({"startSeconds": 102.4, "endSeconds": 100.0})
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 1


def test_punctuation_and_case_differences_are_tolerated(tmp_path):
    """Reconstruction may tidy spacing/case; it must not fail a real match."""
    result = build_result({"verbatimQuote": "We are definitely winning!"})
    proc = run_audit(tmp_path, result)
    assert proc.returncode == 0, proc.stdout


def test_audit_prints_a_verification_link_for_every_quote(tmp_path):
    proc = run_audit(tmp_path, build_result())
    assert "twitch.tv/videos/123456?t=" in proc.stdout
    # Link leads the quote slightly so the reviewer hears the run-up.
    assert "1h39m" in proc.stdout or "?t=0h" in proc.stdout
