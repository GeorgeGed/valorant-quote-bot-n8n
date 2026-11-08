#!/usr/bin/env python3
"""How much a card looks like what @PolymarketVAL actually posts.

This is NOT the same question as safety.rank_score, and the deck shows both.
rank_score asks whether a card is SOUND: is the transcript trustworthy, is
the speaker established, is the thought complete. Every card that survives
the desk is sound. Sixty of them are sound on a normal morning, and George
still has to pick.

This asks the other question — of the sound ones, which look like the ones he
chooses — and it is measured, not guessed. The ground truth is
`posted_cards.json`: 204 posts to the account, audited against the
authenticated timeline, each with its speaker, its date, its wording and its
status id.

What those 204 posts actually are, measured:

    quote body      p10 109   p25 143   median 188   p75 242   p90 305
    beats           2 blocks 97x, 3 blocks 83x, 4 blocks 14x, 1 block 10x
    first person    81% carry I / we / my / me
    superlative     28%        a digit 19%        a question 6%
    speakers        100 distinct, but FNS is 55 of the 204, Zellsis 15,
                    TenZ 9, ardiis 8, Sliggy 4, JohnQT 1

WHAT THIS CANNOT TELL YOU, and the reason it is called fit and not
performance: posted_cards.json records what George CHOSE, not how it did.
There are no impressions, likes or clicks in it. So a high fit score means
"this resembles the cards you post", which is taste, and taste is not the
same as reach. Every post does carry its status id, so the account's real
numbers could be fetched and this retrained on what performed — until then,
do not describe the score as predicting engagement.

A second limit worth stating. The per-speaker counts below are raw posted
totals, not a hit rate, because the rate is not computable from what is on
disk: the 204 posts span an audited month while the local batches hold 274
candidates from a different and overlapping window, which is why a naive
rate put TenZ at 180%. A speaker's count says how often he appears on the
account, and nothing about how often his candidates are chosen.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

POSTED_FILE = Path(__file__).with_name("posted_cards.json")

# Measured from the 204, not chosen. See the docstring.
LENGTH_P10, LENGTH_P25, LENGTH_P75, LENGTH_P90 = 109, 143, 242, 305
GOOD_BEATS = (2, 3)

_FIRST_PERSON = re.compile(r"\b(I|we|my|me|us|our)\b", re.I)
_SUPERLATIVE = re.compile(
    r"\b(best|worst|first|only|most|greatest|never|hardest|biggest)\b", re.I)
_DIGIT = re.compile(r"\d")


@lru_cache(maxsize=1)
def posted_by_speaker() -> dict[str, int]:
    """How many of the 204 posts each speaker has, keyed by lowercase handle.

    The stored speaker is free text written by a human — "100T assistant
    coach d00mbr0s", "Fnatic Boaster", "ardiis" and "Ardiis" both appear — so
    the last whitespace-separated word is taken as the handle and cased down.
    That merges the two ardiis spellings, which is the point; it will not
    rescue a speaker recorded only by real name, and nothing here pretends
    otherwise.
    """
    try:
        posted = json.loads(POSTED_FILE.read_text(encoding="utf-8"))["posted"]
    except (OSError, ValueError, KeyError):
        return {}                      # no history: every speaker scores flat
    counts: dict[str, int] = {}
    for entry in posted:
        speaker = str(entry.get("speaker") or "").strip()
        if not speaker:
            continue
        handle = speaker.split()[-1].lower()
        counts[handle] = counts.get(handle, 0) + 1
    return counts


def beats(quote: str) -> int:
    """Paragraph blocks. A posted quote is nearly always two or three."""
    return len([block for block in re.split(r"\n\s*\n", quote.strip()) if block.strip()])


def fit(quote: str, speaker: str = "") -> tuple[int, list[str]]:
    """Score 0-100, with the reasons that made it.

    The reasons are the point. A bare number George cannot interrogate is a
    number he will not trust, and he has said so about this desk before: drop
    it if there is no plain-English reason.
    """
    quote = (quote or "").strip()
    if not quote:
        return 0, []

    points = 0
    why: list[str] = []

    # Speaker, 0-30. The account is concentrated: FNS is better than a quarter
    # of everything posted. Square-rooted so a frequent speaker is favoured
    # without a single dominant one swamping the other five features.
    handle = (speaker or "").strip().split()[-1].lower() if speaker else ""
    seen = posted_by_speaker().get(handle, 0)
    if seen:
        points += min(30, round(30 * (seen / 55.0) ** 0.5))
        why.append(f"{speaker} posted {seen}x")

    # Length, 0-25. Full marks inside the middle half of what he posts,
    # tapering to nothing outside the tenth and ninetieth percentiles.
    size = len(quote)
    if LENGTH_P25 <= size <= LENGTH_P75:
        points += 25
        why.append(f"{size} chars, his usual length")
    elif LENGTH_P10 <= size <= LENGTH_P90:
        edge = LENGTH_P10 if size < LENGTH_P25 else LENGTH_P90
        near = LENGTH_P25 if size < LENGTH_P25 else LENGTH_P75
        points += round(25 * (size - edge) / (near - edge))
        why.append(f"{size} chars")
    else:
        why.append(f"{size} chars, {'short' if size < LENGTH_P10 else 'long'} for the account")

    # Shape, 0-15. Two or three beats is 88% of everything posted.
    count = beats(quote)
    if count in GOOD_BEATS:
        points += 15
        why.append(f"{count} beats")
    elif count in (1, 4):
        points += 7
        why.append(f"{count} beat{'s' if count > 1 else ''}")

    # Voice, 0-20. Four posts in five are the speaker's own opinion, not a
    # statement of fact about someone else.
    if _FIRST_PERSON.search(quote):
        points += 20
        why.append("first person")

    # Colour, 0-10. A superlative or a number, both over-represented.
    if _SUPERLATIVE.search(quote):
        points += 6
        why.append("superlative")
    if _DIGIT.search(quote):
        points += 4

    # A question is 6% of what he posts, against far more than that in the
    # candidate pool, so it counts against.
    if quote.rstrip().endswith("?"):
        points -= 10
        why.append("ends on a question")

    return max(0, min(100, points)), why


_LEAD_IN = re.compile(r"^\s*🎙️[^\n]*\n")
_CREDIT = re.compile(r"\n\s*\[[^\]]*\]\s*$")


def quote_body(draft: str) -> str:
    """The quote out of a tweet draft, shaped the way a posted quote is.

    Not `verbatimQuote`, which is the transcript run as one unbroken line.
    The blank lines between beats are added when the draft is composed, and
    posted_cards.json stores the quote WITH them — so scoring verbatimQuote
    made every live candidate "1 beat" against a history that is 88% two or
    three, and the shape feature measured nothing at all.

    The desk's own lead-in and credit line come off: they are identical in
    form on every card, so including them would score the format rather than
    the quote.
    """
    body = _CREDIT.sub("", _LEAD_IN.sub("", draft or "")).strip()
    if len(body) > 1 and body[0] == '"' and body[-1] == '"':
        body = body[1:-1].strip()
    return body


def fit_for_card(card: dict) -> tuple[int, list[str]]:
    """fit() for an enriched card.

    `_streamer` is the Twitch login — gofns, sliggytv — while the posted
    history records the handle a reader knows: FNS, Sliggy. Without
    canonical_handle every speaker lookup missed and the largest feature on
    the account's most-posted speaker silently scored zero.
    """
    from image_roster import canonical_handle

    streamer = card.get("_streamer") or ""
    handle = canonical_handle(streamer) or streamer
    body = quote_body(card.get("tweetDraft") or "")
    return fit(body or (card.get("verbatimQuote") or ""), handle)
