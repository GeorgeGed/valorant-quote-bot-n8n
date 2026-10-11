"""A run that drops everything it found must say so.

George named this failure on the news side first — "the copy validator drops
good stories with nobody told" — and the quote desk had the same hole. On 30
September 2026 four passes over the same 83-second FNS clip produced 0, 1, 0
and 1 cards. The reason counts were sitting in the result JSON the whole time:
up to five candidates a pass rejected by one rail, on a transcript whisper had
returned with no punctuation in it. From the outside all of that looked like a
streamer who said nothing worth quoting.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pipeline  # noqa: E402
from matching import Word  # noqa: E402

WORKER = Path(__file__).resolve().parent

# The opening of the real FNS transcript, as whisper-1 returned it: lowercase,
# no commas, no full stops.
UNPUNCTUATED = (
    "deserved is the wrong word you're right i shouldn't say they didn't "
    "deserve to win it if anything i should say paper x choked that map"
)
PUNCTUATED = (
    "Who's your pick to win champs? I think Sentinels, honestly. They have "
    "looked the best all year."
)


def _flat_words(text: str) -> list[Word]:
    """Word tokens with no silence between them, as that clip's really were."""
    return [
        Word(token, i * 0.22, (i + 1) * 0.22)
        for i, token in enumerate(text.split())
    ]


def _paused_words(text: str) -> list[Word]:
    """Word tokens with real gaps in them, as a healthy alignment has."""
    words: list[Word] = []
    clock = 0.0
    for index, token in enumerate(text.split()):
        words.append(Word(token, clock, clock + 0.22))
        clock += 0.22 + (0.6 if token.endswith((".", "?")) else 0.0)
    return words


def _result(**kwargs) -> pipeline.PipelineResult:
    base = dict(
        vod_id="3Vygaw6DaJY",
        streamer="fns",
        stream_title="FNS Talks About G2 & Teams Making Changes For VCT 2027",
        vod_url="https://www.youtube.com/watch?v=3Vygaw6DaJY",
        processed_hours=0.023,
    )
    base.update(kwargs)
    return pipeline.PipelineResult(**base)


def test_a_zero_quote_vod_with_rejections_warns():
    """The FNS run, exactly as it came out: 0 cards, six rejected candidates."""
    result = _result(
        quotes=[],
        rejections={"run_on:no sentence break": 5, "no_transcript_match": 1},
        rejected_samples=[
            {"reason": "no_transcript_match", "quote": "invented line", "leadIn": ""},
            {
                "reason": "run_on:no sentence break",
                "quote": "this is the first time their team is dead so they're "
                         "not dipping in form anymore",
                "leadIn": "why G2 players look freer",
            },
        ],
    )

    notes = pipeline.run_warnings(result, _flat_words(UNPUNCTUATED))
    joined = "\n".join(notes)

    assert "0 cards from 6 candidate(s)" in joined
    # The counts, biggest first, so the dominant rail is obvious.
    assert "run_on:no sentence break=5" in joined
    assert "no_transcript_match=1" in joined
    # And the quote it threw away, because a count cannot say whether the rail
    # was right.
    assert "biggest reason was run_on:no sentence break" in joined
    assert "their team is dead" in joined


def test_the_warning_names_the_transcript_when_that_is_the_real_fault():
    """The root cause of the FNS run, not just its symptom."""
    notes = pipeline.run_warnings(
        _result(quotes=[], rejections={}), _flat_words(UNPUNCTUATED)
    )
    joined = "\n".join(notes)
    assert "no sentence punctuation at all" in joined
    assert "no pauses in it" in joined
    assert "the run-on rail was stood down" in joined


def test_an_unpunctuated_but_timed_transcript_says_where_the_beats_came_from():
    """Where whisper kept the timings, the pauses are the beats and it says so."""
    paced = "he choked that map and i said so at the time and i will say it again"
    words: list[Word] = []
    clock = 0.0
    for index, token in enumerate(paced.split()):
        words.append(Word(token, clock, clock + 0.22))
        clock += 0.22 + (0.6 if index in {4, 9} else 0.0)

    joined = "\n".join(pipeline.run_warnings(_result(quotes=[]), words))
    assert "no sentence punctuation at all" in joined
    assert "the speaker's own pauses" in joined
    assert "stood down" not in joined


def test_a_punctuated_transcript_is_not_warned_about():
    """The TenZ clip, same channel and settings, came back clean."""
    assert pipeline.run_warnings(
        _result(quotes=[{"verbatimQuote": "a card"}]),
        _paused_words(PUNCTUATED),
    ) == []


def test_cards_produced_means_no_zero_quote_warning():
    """Rejections alongside real cards are ordinary selection, not a silence."""
    notes = pipeline.run_warnings(
        _result(
            quotes=[{"verbatimQuote": "a card"}],
            rejections={"running_commentary": 3},
        ),
        _paused_words(PUNCTUATED),
    )
    assert notes == []


def test_a_vod_that_really_had_nothing_is_not_accused_of_dropping_it():
    """No candidates and no rejections is an honest empty run."""
    notes = pipeline.run_warnings(
        _result(quotes=[], rejections={}), _paused_words(PUNCTUATED)
    )
    assert notes == []


def test_show_batch_prints_the_warning_above_the_cards(tmp_path):
    """Whoever reads a finished batch sees it without opening the JSON."""
    batch = tmp_path / "result.json"
    batch.write_text(
        json.dumps(
            {
                "vod_id": "3Vygaw6DaJY",
                "streamer": "fns",
                "stream_title": "FNS Talks About G2",
                "words_transcribed": 298,
                "quotes": [],
                "rejections": {"run_on:no sentence break": 5},
                "warnings": [
                    "0 cards from 5 candidate(s): every one was rejected — "
                    "run_on:no sentence break=5"
                ],
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(WORKER / "show_batch.py"), str(batch)],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "WARNING: 0 cards from 5 candidate(s)" in proc.stdout


def test_the_deck_build_reports_a_batch_that_produced_nothing(tmp_path):
    """An empty batch contributes no card, so it must contribute a line.

    Before this, a VOD whose every candidate was rejected passed through the
    collector without printing anything at all: the deck simply had no cards
    from that streamer and no reason given.
    """
    batch = tmp_path / "fns.json"
    batch.write_text(
        json.dumps(
            {
                "vod_id": "3Vygaw6DaJY",
                "streamer": "fns",
                "stream_title": "FNS Talks About G2",
                "vod_url": "https://www.youtube.com/watch?v=3Vygaw6DaJY",
                "processed_hours": 0.023,
                "quotes": [],
                "rejections": {"run_on:no sentence break": 5},
                "rejected_samples": [],
                "warnings": [
                    "0 cards from 5 candidate(s): every one was rejected — "
                    "run_on:no sentence break=5"
                ],
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(WORKER / "collect_batches.py"),
            str(batch),
            "--out", str(tmp_path / "tonight.json"),
        ],
        capture_output=True, text=True, timeout=600, cwd=str(WORKER),
    )
    assert proc.returncode == 0, proc.stderr
    assert "WARNING fns" in proc.stdout
    assert "run_on:no sentence break=5" in proc.stdout

