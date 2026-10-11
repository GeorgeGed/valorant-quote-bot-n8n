"""Deterministic transcript matching.

The language model proposes a quote; it has no authority over the final wording
or the timestamps. This module locates the proposal inside the real transcript
word tokens and derives every timestamp from those tokens. If a proposal cannot
be located above the configured threshold it is rejected outright.

Nothing here calls a network service, so it is fully unit-testable.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Iterable, Sequence

# Straight-apostrophe folding for the usual curly/typographic variants.
_APOSTROPHES = {
    "\u2019": "'",  # right single quotation mark
    "\u2018": "'",  # left single quotation mark
    "\u02bc": "'",  # modifier letter apostrophe
    "\u00b4": "'",  # acute accent
    "\u0060": "'",  # grave accent
}

_KEEP = re.compile(r"[^a-z0-9']+")


@dataclass(frozen=True)
class Word:
    """A transcript word token in absolute VOD seconds."""

    text: str
    start: float
    end: float


@dataclass
class MatchResult:
    """An accepted deterministic match, with evidence-derived timestamps."""

    start_seconds: float
    end_seconds: float
    verbatim_quote: str
    score: float
    first_index: int
    last_index: int
    words: list[Word] = field(default_factory=list)


def normalize_token(raw: str) -> str:
    """Lowercase, fold apostrophes, strip everything but a-z0-9'."""
    text = unicodedata.normalize("NFKC", raw).lower()
    for bad, good in _APOSTROPHES.items():
        text = text.replace(bad, good)
    text = _KEEP.sub("", text)
    return text.strip("'")


def tokenize(text: str) -> list[str]:
    """Normalized comparison tokens for a free-text string."""
    return [t for t in (normalize_token(p) for p in text.split()) if t]


def normalize_words(words: Iterable[Word]) -> list[str]:
    """Normalized comparison tokens for transcript words (index-aligned)."""
    return [normalize_token(w.text) for w in words]


def reconstruct(words: Sequence[Word]) -> str:
    """Join matched word tokens back into readable text.

    Spacing before closing punctuation is tidied, but no word is ever rewritten:
    the output is exactly the transcript's own words in order.
    """
    out = " ".join(w.text.strip() for w in words if w.text.strip())
    out = re.sub(r"\s+([,.!?;:])", r"\1", out)
    out = re.sub(r"\s+", " ", out)
    return out.strip()


# A cut the model asked for: "... " between two parts of the same answer.
_CUT = re.compile(r"\s*(?:\.\s*\.\s*\.+|\u2026)\s*")


def find_quote(
    proposal: str,
    words: Sequence[Word],
    min_score: float = 0.86,
    max_skip_words: int = 30,
) -> MatchResult | None:
    """Locate `proposal` within `words`, in one piece or in two or three.

    George, 23 September, comparing his own post with the card the deck sent:
    "you need to make sure you include the juiciest parts". A streamer reaches
    his best line a sentence or two after the claim, with a shrug in between,
    and a card that can only take one unbroken run either stops short of the
    best line or drags the shrug along with it. So a proposal may mark a cut
    with "...": each piece is located separately, in order, and the card keeps
    the transcript's own words on both sides of it.

    The cut is honest, not free. The pieces must run forwards, the skipped
    stretch may be at most `max_skip_words` words, and the marker is printed, so
    the reader is told something was left out. A wider jump would let two
    different subjects be stitched into one sentence, which is a misquote
    however verbatim each half is. The clip still runs from the first word to
    the last, so whoever checks it hears the part that was cut.
    """
    segments = [seg for seg in _CUT.split(proposal or "") if tokenize(seg)]
    if len(segments) > 1:
        return _find_cut_quote(segments[:3], words, min_score, max_skip_words)
    return _find_span(proposal, words, min_score)


def _find_cut_quote(
    segments: Sequence[str],
    words: Sequence[Word],
    min_score: float,
    max_skip_words: int,
) -> MatchResult | None:
    """Each piece in turn, each one after the last, none of them overlapping."""
    found: list[MatchResult] = []
    offset = 0
    for segment in segments:
        part = _find_span(segment, words[offset:], min_score, base=offset)
        if part is None:
            return None
        found.append(part)
        offset = part.last_index + 1
    for earlier, later in zip(found, found[1:]):
        skipped = later.first_index - earlier.last_index - 1
        if skipped < 0 or skipped > max_skip_words:
            return None

    pieces: list[str] = []
    for i, part in enumerate(found):
        text = part.verbatim_quote
        skipped = found[i + 1].first_index - part.last_index - 1 if i + 1 < len(found) else 0
        if skipped > 0:
            # "...the worst region." becomes "...the worst region..." — the words are
            # the transcript's, the marker says a stretch of them was left out.
            text = re.sub(r"[\s.,;:]+$", "", text) + "..."
        pieces.append(text)

    matched: list[Word] = []
    for part in found:
        matched.extend(part.words)
    return MatchResult(
        start_seconds=found[0].start_seconds,
        end_seconds=found[-1].end_seconds,
        verbatim_quote=" ".join(pieces),
        score=round(min(part.score for part in found), 4),
        first_index=found[0].first_index,
        last_index=found[-1].last_index,
        words=matched,
    )


def _find_span(
    proposal: str,
    words: Sequence[Word],
    min_score: float = 0.86,
    base: int = 0,
) -> MatchResult | None:
    """Locate one unbroken `proposal` within `words`.

    Every window between ~0.75N and ~1.25N+1 tokens is scored with
    SequenceMatcher(autojunk=False); the best window wins. Returns None when the
    best score is below `min_score`, or when either side is empty. `base` shifts
    the returned indices back onto the caller's own word list.
    """
    target = tokenize(proposal)
    if not target or not words:
        return None

    norm = normalize_words(words)
    # Index map from normalized-token position -> original word index.
    positions = [i for i, t in enumerate(norm) if t]
    tokens = [norm[i] for i in positions]
    if not tokens:
        return None

    n = len(target)
    min_len = max(1, int(n * 0.75))
    max_len = min(len(tokens), int(n * 1.25) + 1)
    if min_len > len(tokens):
        return None

    best_score = -1.0
    best_span: tuple[int, int] | None = None

    matcher = SequenceMatcher(autojunk=False)
    matcher.set_seq2(target)

    for length in range(min_len, max_len + 1):
        for start in range(0, len(tokens) - length + 1):
            window = tokens[start : start + length]
            matcher.set_seq1(window)
            # Cheap upper bounds first — they skip most windows outright.
            if matcher.real_quick_ratio() <= best_score:
                continue
            if matcher.quick_ratio() <= best_score:
                continue
            score = matcher.ratio()
            if score > best_score:
                best_score = score
                best_span = (start, start + length - 1)

    if best_span is None or best_score < min_score:
        return None

    first_word = positions[best_span[0]]
    last_word = positions[best_span[1]]
    matched = list(words[first_word : last_word + 1])
    if not matched:
        return None

    return MatchResult(
        start_seconds=round(float(matched[0].start), 3),
        end_seconds=round(float(matched[-1].end), 3),
        verbatim_quote=reconstruct(matched),
        score=round(float(best_score), 4),
        first_index=first_word + base,
        last_index=last_word + base,
        words=matched,
    )


def spans_overlap(
    a: tuple[float, float],
    b: tuple[float, float],
    tolerance: float = 0.5,
) -> bool:
    """True when two [start, end] spans overlap by more than `tolerance`."""
    start = max(a[0], b[0])
    end = min(a[1], b[1])
    return (end - start) > tolerance


def dedupe_matches(
    candidates: list[dict],
    text_similarity: float = 0.85,
) -> list[dict]:
    """Drop candidates that repeat a moment or a wording already kept.

    Handles the chunk-overlap case: the same line transcribed in two adjacent
    chunks yields two proposals for one moment, and only the best survives.
    Input must be pre-sorted best-first.
    """
    kept: list[dict] = []
    for cand in candidates:
        span = (cand["start_seconds"], cand["end_seconds"])
        duplicate = False
        for existing in kept:
            if spans_overlap(span, (existing["start_seconds"], existing["end_seconds"])):
                duplicate = True
                break
            ratio = SequenceMatcher(
                None,
                " ".join(tokenize(cand["verbatim_quote"])),
                " ".join(tokenize(existing["verbatim_quote"])),
                autojunk=False,
            ).ratio()
            if ratio >= text_similarity:
                duplicate = True
                break
        if not duplicate:
            kept.append(cand)
    return kept


def merge_overlapping_words(
    chunks: list[tuple[float, list[Word]]],
    boundary_epsilon: float = 0.05,
) -> list[Word]:
    """Merge per-chunk word lists into one absolute-time transcript.

    Chunks are cut with deliberate overlap so a quote spanning a boundary is not
    lost. That overlap re-transcribes audio the previous chunk already covered,
    so for each new chunk we keep only the words that begin after the previous
    chunk's coverage ended.

    Words are NEVER dropped from within a single chunk. Repeated speech ("no no
    no") and distinct tokens that happen to normalize alike ("6" and ".6") must
    survive verbatim — this system's whole promise is that the displayed quote is
    exactly what the transcript said.
    """
    merged: list[Word] = []

    for _, words in sorted(chunks, key=lambda c: c[0]):
        # Freeze the coverage boundary BEFORE this chunk contributes anything,
        # so a chunk can never dedup against its own words.
        covered_until = merged[-1].end if merged else float("-inf")

        for word in sorted(words, key=lambda w: w.start):
            # A word STARTING before the previous chunk's coverage ended was
            # already transcribed. Compare on start, not end: the two passes
            # disagree slightly on boundaries, and an end-based test lets a
            # duplicate through whenever the second pass ran marginally long.
            if word.start < covered_until - boundary_epsilon:
                continue
            merged.append(word)

    return merged
