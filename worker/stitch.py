"""Join consecutive takes from one stretch of speech into a single card.

The model proposes quotes one at a time, so a speaker who makes a point over
three sentences produces two or three separate proposals. Each one matches, each
one passes, and each one becomes its own card — shorter than the thought it came
from.

George's deck of 2 October carried this as cards 8 and 11:

    card 8   t=5407   "..."
    card 11  t=5413   "..."

Six seconds apart, same speaker, same breath. He published them as one tweet,
and did the same with cards 24 and 26. His note on the batch:

    "we are missing context from a lot of these quotes to try and make them
    shorter, when really it's better to make them longer to include the full
    context"

So the pipeline now does that join itself. The merged quote is rebuilt from the
transcript's own word tokens across the whole span — including the words in the
gap, which neither proposal asked for — so it stays verbatim in the only sense
that matters: the speaker really said all of it, in that order, at that moment.
Nothing is concatenated and no wording is invented.

A join is refused rather than forced when:

  * the takes are more than `MAX_GAP_SECONDS` apart, or the gap holds more than
    `MAX_GAP_WORDS` words — a longer bridge is reliably somebody else talking,
    measured rather than assumed (see the table below);
  * the bridge crosses a speaker-turn marker, so the merge would put someone
    else's words inside the quotation marks;
  * the rebuilt card does not fit the card's character limit;
  * the rebuilt card trips a hard block that neither original tripped.

The lead-in is the earlier take's. It was written for the first half, so it can
end up narrower than the merged quote — `dangling_subject_note` and the rest of
compose_card's verify list run against the merged text and say so, and the
editor approves every card either way.
"""

from __future__ import annotations

import logging
from typing import Sequence

import editorial as ed
from matching import Word, reconstruct

log = logging.getLogger(__name__)

# Eight seconds of silence is a pause for breath or a sip of a drink; beyond
# that the speaker has moved on.
#
# The word bound is the one that matters, and it is not a guess. Across 22 real
# batches (252 cards) every adjacent pair inside eight seconds had a bridge of
# either 0-2 words or 8 words and up, with nothing in between:
#
#   0 words   silence                             6 pairs
#   2 words   "I'm like,"                         1 pair
#   8 words   "No no I I mean yeah I agree"       <- the co-host
#   8 words   "Tomorrow GE vs EDG. Who you got winning?"  <- the co-host asking
#  12 words   "No, no, no. Disagree. Highly disagree..."  <- the co-host
#  20 words   "Funneling these orbs over Goes for four"   <- the broadcast
#
# Every long bridge was somebody else talking. The transcript carries co-hosts
# and casters with no marker to separate them — that is why each card already
# ships the note "nothing in the audio proves this is the streamer rather than
# the broadcast" — so absorbing a long bridge puts another person's words
# inside this speaker's quotation marks. Three words keeps the silence and the
# filler and refuses the rest.
MAX_GAP_SECONDS = 8.0
MAX_GAP_WORDS = 3

# Three takes is the most that has ever been worth joining; past that the card
# is a monologue, not a quote.
MAX_TAKES_PER_CARD = 3

# The merged card has its own ceiling, and it is not the single-card target.
# On the 2 October deck the median card ran 161 characters and the longest 304,
# so two takes joined land near 330 — above `max_draft_chars` (280) and well
# inside what the acceptance gate already allows for a post (4000, X Premium).
# Capping a merge at the single-card target would refuse exactly the joins the
# editor was making by hand. 600 fits three ordinary takes and still refuses a
# monologue.
STITCH_MAX_CHARS = 600


def _span_indices(words: Sequence[Word], start: float, end: float) -> tuple[int, int]:
    """First and last word index covered by [start, end], inclusive.

    This must be the auditor's own rule, character for character. audit.py
    rebuilds the span as

        [w for w in source if w["start"] >= start - 0.01 and w["end"] <= end + 0.01]

    and then requires `card_tokens == span_tokens` — the card must be exactly
    that span, with nothing added and nothing dropped out of the middle. A
    looser rule here (say, every word that merely starts before `end`) can pull
    in one boundary word the auditor excludes, and the card reads as a
    fabrication to the one check that exists to catch fabrications.
    """
    first = None
    last = None
    for i, word in enumerate(words):
        if word.start >= start - 0.01 and word.end <= end + 0.01:
            if first is None:
                first = i
            last = i
    if first is None or last is None or last < first:
        return (-1, -1)
    return (first, last)


def _bridge_word_count(words: Sequence[Word], after: float, before: float) -> int:
    """Transcript words falling in the gap between two takes."""
    return sum(1 for w in words if w.start >= after - 0.01 and w.end <= before + 0.01)


def stitch_adjacent_quotes(
    quotes: list[dict],
    words: Sequence[Word],
    speaker: str,
    max_chars: int = STITCH_MAX_CHARS,
    full_transcript: str = "",
    source_name: str = "",
    is_own_stream: bool = True,
    max_gap_seconds: float = MAX_GAP_SECONDS,
    max_gap_words: int = MAX_GAP_WORDS,
) -> tuple[list[dict], int]:
    """Merge quotes that are consecutive takes on one thought.

    Returns the new quote list (in the order it was given) and the number of
    takes absorbed into an earlier card.
    """
    if len(quotes) < 2 or not words:
        return (quotes, 0)

    # Work in transcript order; the caller's ranking is restored at the end.
    # The position rides along in the dict because every step below copies it,
    # so identity cannot be used to find the way back.
    timeline = sorted(
        ({**q, "_stitch_pos": i} for i, q in enumerate(quotes)),
        key=lambda q: float(q.get("startSeconds") or 0.0),
    )

    merged: list[dict] = []
    absorbed = 0
    current = dict(timeline[0])
    takes = 1

    for nxt in timeline[1:]:
        gap = float(nxt.get("startSeconds") or 0.0) - float(current.get("endSeconds") or 0.0)
        joined = None

        if 0 <= gap <= max_gap_seconds and takes < MAX_TAKES_PER_CARD:
            bridge = _bridge_word_count(
                words,
                float(current.get("endSeconds") or 0.0),
                float(nxt.get("startSeconds") or 0.0),
            )
            if bridge <= max_gap_words:
                joined = _join(
                    current,
                    nxt,
                    words,
                    speaker=speaker,
                    max_chars=max_chars,
                    full_transcript=full_transcript,
                    source_name=source_name,
                    is_own_stream=is_own_stream,
                    gap=gap,
                    takes=takes + 1,
                )

        if joined is None:
            merged.append(current)
            current = dict(nxt)
            takes = 1
        else:
            current = joined
            takes += 1
            absorbed += 1

    merged.append(current)

    # Back to the caller's ranking. A merged card keeps the earlier take's
    # position, which is the better-ranked of the two in almost every case
    # because ranking and recency are only loosely correlated.
    merged.sort(key=lambda q: q.get("_stitch_pos", 0))
    for quote in merged:
        quote.pop("_stitch_pos", None)
    return (merged, absorbed)


def _join(
    first: dict,
    second: dict,
    words: Sequence[Word],
    *,
    speaker: str,
    max_chars: int,
    full_transcript: str,
    source_name: str,
    is_own_stream: bool,
    gap: float,
    takes: int,
) -> dict | None:
    """Rebuild the two takes as one card, or return None if it should not be."""
    start = float(first.get("startSeconds") or 0.0)
    end = float(second.get("endSeconds") or 0.0)
    lo, hi = _span_indices(words, start, end)
    if lo < 0:
        return None

    stitched = reconstruct(words[lo : hi + 1])
    if not stitched:
        return None

    # Someone else's words must never end up inside the quotation marks.
    if ed.crosses_speaker_turn(stitched):
        return None

    card = ed.compose_card(
        speaker=speaker,
        lead_in=first.get("leadIn", ""),
        quote=stitched,
        source_name=source_name,
        is_own_stream=is_own_stream,
        full_transcript=full_transcript,
    )
    if card.blocks:
        return None
    if len(card.text) > max_chars:
        return None

    out = dict(first)
    out["endSeconds"] = end
    # The main path stores the composed quote, not the raw span, and the
    # auditor rebuilds the whole span from startSeconds to endSeconds and
    # requires that nothing meaningful was dropped out of the middle of it.
    # A stitched card satisfies that by construction: its quote IS the span.
    out["verbatimQuote"] = card.quote
    out["tweetDraft"] = card.text
    out["verify"] = list(card.verify) + [
        f"STITCHED FROM {takes} TAKES {gap:.0f}s apart — one stretch of speech, "
        f"rebuilt from the transcript across the gap. Check the lead-in still "
        f"covers all of it."
    ]

    # Corrections accumulate across a merge; dropping one makes an honest card
    # look like a fabrication to the auditor, which replays every declared
    # repair against the original words.
    history = list(first.get("corrections") or []) + list(second.get("corrections") or [])
    for fix in card.corrections:
        if fix not in history:
            history.append(fix)
    out["corrections"] = history

    # The text is now the transcript itself rather than a located proposal, so
    # claim the weaker of the two scores rather than a perfect one.
    scores = [
        float(q.get("transcriptConfidence") or 0.0)
        for q in (first, second)
        if q.get("transcriptConfidence") is not None
    ]
    if scores:
        out["transcriptConfidence"] = min(scores)

    # Keep the stronger editorial rank: the card now carries both takes.
    for key in ("_rank", "_editorial"):
        a, b = first.get(key), second.get(key)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            out[key] = max(a, b)

    # A market tie on either take still applies to the merged card.
    if not out.get("marketTitle") and second.get("marketTitle"):
        for key in ("marketTitle", "marketProbability", "marketAsOf"):
            out[key] = second.get(key)

    # The longer of the two shelf lives: the merged card says at least as much.
    ranking = {"hours": 0, "days": 1, "weeks": 2, "evergreen": 3}
    if ranking.get(str(second.get("shelfLife")), -1) > ranking.get(str(first.get("shelfLife")), -1):
        out["shelfLife"] = second.get("shelfLife")

    log.info(
        "stitched %.0fs–%.0fs (%d takes, %.0fs gap, %d chars)",
        start, end, takes, gap, len(card.text),
    )
    return out
