"""Cards that have already been posted, so they are never offered again.

The editor asked for a re-run "excluding the tweets I posted". Nothing in the
desk tracked what had gone out: it composes drafts and never presses Post, so
it has no way of knowing which ones the editor chose. Every re-run therefore
risked re-offering a card that was already live on the account.

The list is maintained by hand in posted_cards.json, because the desk has no
read access to the account and guessing would be worse than asking.

Matching is deliberately fuzzy in one direction only: a candidate is dropped
when a long run of its words already appears in a posted quote. The desk
often proposes a slightly different span of the same sentence — a few words
earlier, a few later — and those are the same card to a reader.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

from image_roster import canonical_handle

POSTED_FILE = Path(__file__).with_name("posted_cards.json")

# How many consecutive words must overlap before two quotes are "the same
# card". Eight is long enough that ordinary phrases ("I think they are good")
# do not collide, and short enough to catch a re-cut of the same sentence.
SHINGLE = 8


def _normalise(text: str) -> list[str]:
    """Words only, lowercased. Punctuation and casing are not the card."""
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def _shingles(words: list[str], size: int = SHINGLE) -> set[str]:
    if len(words) < size:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i:i + size]) for i in range(len(words) - size + 1)}


@lru_cache(maxsize=1)
def load_posted() -> list[dict]:
    if not POSTED_FILE.exists():
        return []
    try:
        return json.loads(POSTED_FILE.read_text(encoding="utf-8")).get("posted", [])
    except (OSError, ValueError):
        return []


@lru_cache(maxsize=1)
def _posted_shingles() -> list[tuple[str, str, tuple[str, ...], set[str]]]:
    rows = []
    counts: Counter[str] = Counter()
    for entry in load_posted():
        words = _normalise(entry.get("quote", ""))
        if words:
            shingles = _shingles(words)
            counts.update(shingles)
            rows.append((entry.get("speaker", "?"), entry.get("date", ""),
                         tuple(words), shingles))

    # A phrase shared by distinct published cards does not identify either
    # card. Keeping only corpus-unique shingles prevents generic joins such as
    # "but at the end of the day it" from suppressing unrelated future takes.
    return [
        (speaker, date, words,
         {shingle for shingle in shingles if counts[shingle] == 1})
        for speaker, date, words, shingles in rows
    ]


def _speaker_keys(value: str) -> set[str]:
    words = _normalise(canonical_handle(value or ""))
    if not words:
        return set()
    return {"".join(words), words[-1]}


def _same_speaker(candidate: str, posted: str) -> bool:
    return bool(_speaker_keys(candidate) & _speaker_keys(posted))


def _contains_words(longer: tuple[str, ...], shorter: tuple[str, ...]) -> bool:
    if not shorter or len(shorter) > len(longer):
        return False
    width = len(shorter)
    return any(longer[index:index + width] == shorter
               for index in range(len(longer) - width + 1))


def already_posted(quote: str, *, speaker: str = "") -> str:
    """"" when the quote is new, else a note naming what it duplicates.

    Not an exact-string check. The desk re-cuts the same sentence with
    different boundaries on every run, and "the same card three words longer"
    is still the same card.
    """
    words = _normalise(quote)
    if not words:
        return ""
    candidate = _shingles(words)
    if not candidate:
        return ""

    candidate_words = tuple(words)
    for posted_speaker, date, posted_words, posted in _posted_shingles():
        exact = candidate_words == posted_words
        short_boundary_recut = (
            _same_speaker(speaker, posted_speaker)
            and (
                # A 4-7 word candidate excerpt can identify a longer post.
                (4 <= len(candidate_words) < SHINGLE
                 and _contains_words(posted_words, candidate_words))
                # A published post may itself be only a few words (for
                # example, "Expected win"); surrounding-word padding must not
                # make that complete short post look new.
                or (len(posted_words) < SHINGLE
                    and _contains_words(candidate_words, posted_words))
            )
        )
        if exact or short_boundary_recut or candidate & posted:
            return f"already posted ({posted_speaker}, {date})"
    return ""


def drop_posted(cards: list[dict]) -> tuple[list[dict], list[str]]:
    """Split cards into (fresh, notes-about-what-was-dropped)."""
    fresh, dropped = [], []
    for card in cards:
        why = already_posted(
            card.get("verbatimQuote") or "",
            speaker=(card.get("_streamer") or card.get("speaker")
                     or card.get("streamer") or ""),
        )
        if why:
            lead = (card.get("leadIn") or "")[:44]
            dropped.append(f"{why}: {lead}")
            continue
        fresh.append(card)
    return fresh, dropped
