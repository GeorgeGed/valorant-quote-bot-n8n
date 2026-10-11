"""Give a card more of the speaker, so it is not one line on a timeline.

George, 4 October, reading a deck where three quarters of the cards were a
single line: **"we should NEVER be uploading a quote with just one line of text,
there needs to be 3 average each time"**.

Two different things were making cards one line, and only one is about length:

1. THE TRANSCRIBER NEVER PUNCTUATED IT. 48 of that deck's 51 one-liners had no
   ".", "!" or "?" anywhere, so `split_into_beats` had nothing to cut at even
   though the words already held three sentences. That is fixed in
   `editorial.split_unpunctuated`, which changes the layout and not a word, and
   on its own took the deck from 1.44 beats a card to 1.88.

2. THE QUOTE REALLY IS ONE SENTENCE. "They're the best shift holders in the
   game" is 42 characters; there is nothing to re-lay-out. The only way to give
   it body is more of what the speaker actually said, which is what this module
   does — it grows the span over the transcript's word tokens until the card
   breaks into TARGET_BEATS lines.

WHY THIS IS SAFE WHEN TWO EARLIER ATTEMPTS WERE NOT
---------------------------------------------------
Asking the model for longer quotes made it fabricate: a character floor in the
selection prompt took FNS from 15 cards to 3 and `no_transcript_match` from 4 to
48, with invented prose coming back. Growing the span until a dangling pronoun
resolved attached the WRONG subject — "KC Are you serious Dude I am mentioning
the two teams..." when the two teams were NRG and 100T.

This is neither. No model is asked anything, so there is nothing to invent, and
the span grows to the next SENTENCE BOUNDARY rather than hunting for a name, so
it cannot staple an unrelated subject onto the front. What it adds is the
speaker carrying on talking, which is what was asked for.

The risk is the one that runs through this whole repo: these transcripts carry
co-hosts and the broadcast feed with no speaker markers, so every stretch of
added words goes through `added_text_is_safe`.
"""

from __future__ import annotations

import logging
import re
from typing import Sequence

import editorial as ed
from matching import Word, reconstruct

log = logging.getLogger(__name__)

# What George asked for: three lines on average.
TARGET_BEATS = 3

# A card is a quote, not a transcript dump.
MAX_ADDED_WORDS = 45
MAX_ADDED_SECONDS = 25.0
MAX_CARD_CHARS = 600


# FIRST PERSON IS THE STREAMER'S OWN REGISTER.
#
# A streamer narrates their own opinions; a caster narrates the match. Across
# this deck the stretches that turned out to be broadcast audio had no first
# person in them at all, while the streamer's own talk is full of it.
_FIRST_PERSON = re.compile(
    r"\b(?:i|i'm|im|i've|ive|i'd|id|i'll|ill|me|my|mine|we|we're|our|us|myself)\b",
    re.I,
)

# A SECOND VOICE ANSWERING.
#
# Measured from real bridges in this repo's own transcripts: a co-host turn
# opens on agreement or disagreement far more often than on anything else.
_SECOND_VOICE = re.compile(
    r"\b(?:yeah i agree|i agree|no i agree|disagree|highly disagree|"
    r"you'?re right|fair enough|good point|"
    r"what do you reckon|who you got winning|what'?s your)\b",
    re.I,
)

# LIVE MATCH COMMENTARY.
#
# attribution.PLAY_BY_PLAY is a list of set phrases and misses the real thing.
# What actually distinguishes commentary in these transcripts is a player or
# team name sitting next to a live action verb, with no first person anywhere:
# "Trent gets that one", "Pressure right onto Babybay", "Camo's too deep".
_LIVE_ACTION = re.compile(
    r"\b(?:gets? (?:that|this) one|takes? (?:that|this) one|too deep|"
    r"pressure (?:right )?onto|holding it down|continues? to fight|"
    r"straight (?:into|through) the|coming through|"
    r"(?:he|she|they) can'?t|that could have gone|"
    r"plants?|planted|defus(?:e|ing)|the spike|"
    r"on(?:to)? (?:the )?(?:a|b|c) site|retakes?|"
    r"plus one|one away from|goes for (?:four|three|two))\b",
    re.I,
)


def added_text_is_safe(added: str) -> tuple[bool, str]:
    """Is this stretch of transcript safe to put inside the speaker's quote marks?"""
    text = str(added or "").strip()
    if not text:
        return True, ""
    if ed.crosses_speaker_turn(text):
        return False, "crosses a speaker-turn marker"
    if _SECOND_VOICE.search(text):
        return False, "reads as a second person answering"
    if _LIVE_ACTION.search(text):
        return False, "reads as live match commentary"
    words = text.split()
    # A long stretch with no first person is not recognisably the streamer.
    if len(words) > 12 and not _FIRST_PERSON.search(text):
        return False, "no first-person voice over a long stretch"
    return True, ""


# ADDED TEXT HAS TO BE ABOUT THE SAME THING.
#
# Every gate above asks whether the words are safely the streamer's. None asks
# whether they are still on the subject, and on the ardiis VOD of 10 October
# that is what went wrong: the cards reached three beats and read worse.
#
#   "...BABYBAY might be the best player on this team bro"
#        + "I know you're trolling Diligent a little bit more focus"
#   "...He's one player I don't reckon's good by the way"
#        + "Yeah He's Neonerf actually I probably rate Dabby H more"
#
# Real words, really his, and nothing to do with the quote. A card padded to
# length with the next unrelated thought is worse than the one-liner was,
# because the reader now has to work out which sentence was the point.
_STOP = frozenset({
    "the", "a", "an", "and", "but", "or", "so", "if", "then", "than", "that",
    "this", "these", "those", "is", "are", "was", "were", "be", "been", "am",
    "do", "does", "did", "have", "has", "had", "i", "you", "he", "she", "it",
    "we", "they", "me", "him", "her", "us", "them", "my", "your", "his", "our",
    "their", "its", "to", "of", "in", "on", "at", "for", "with", "from", "by",
    "as", "like", "just", "really", "actually", "even", "also", "very", "too",
    "not", "no", "yes", "yeah", "yep", "okay", "ok", "well", "right", "sure",
    "bro", "man", "dude", "chat", "think", "know", "want", "going", "gonna",
    "get", "got", "would", "could", "should", "can", "will", "there", "here",
    "what", "why", "how", "when", "who", "all", "one", "more", "most", "some",
})


def _content_words(text: str) -> set:
    return {w for w in re.findall(r"[a-z0-9']+", (text or "").lower())
            if len(w) > 2 and w not in _STOP}


def added_text_is_on_topic(original: str, added: str) -> tuple[bool, str]:
    """Does the added stretch still talk about what the quote was about?

    One shared content word is enough. The test is deliberately weak: the
    speaker carrying a thought forward almost always repeats a name, a team,
    an agent or a map, while a change of subject almost never does.
    """
    extra = _content_words(added)
    if not extra:
        return False, "adds nothing but filler"
    if _content_words(original) & extra:
        return True, ""
    return False, "changes the subject"


# A CARD SHOULD NOT END ON A SHRUG.
#
# Growing to the next sentence boundary sometimes lands on one that is only
# discourse — "That is the way That I would put it Yeah okay", "No choke stall
# Interesting I don't hate that". Those are real words the speaker said, so
# they are safe, but they read as the card trailing off. A candidate whose LAST
# line carries no content is skipped in favour of the shorter version.
_NOT_CONTENT = frozenset({
    "yeah", "yep", "no", "okay", "ok", "right", "sure", "well", "so", "and",
    "but", "like", "i", "it", "that", "this", "is", "was", "the", "a", "an",
    "to", "of", "in", "on", "you", "we", "they", "he", "she", "would", "put",
    "say", "said", "think", "interesting", "whatever", "anyway", "hmm", "uh",
    "um", "bro", "man", "dude", "my", "take", "way", "me", "do", "don't",
    "hate", "not", "even", "really", "just", "actually", "there", "here",
})


def _ends_on_content(text: str) -> bool:
    """Does the card's last line say anything?"""
    beats = ed.split_into_beats(text, max_beats=ed.beat_budget(text))
    if len(beats) < 2:
        return True
    words = [w.strip(".,!?\u2019'").lower() for w in beats[-1].split()]
    content = [w for w in words if w and w not in _NOT_CONTENT]
    return len(content) >= 2


def _span_indices(words: Sequence[Word], start: float, end: float) -> tuple[int, int]:
    """First and last word index covered by [start, end] — the auditor's rule.

    audit.py rebuilds the span as

        [w for w in source if w["start"] >= start - 0.01 and w["end"] <= end + 0.01]

    and then requires the card to BE that span. A looser rule here and the grown
    card reads as a fabrication to the check that exists to catch them.
    """
    first = last = None
    for i, word in enumerate(words):
        if word.start >= start - 0.01 and word.end <= end + 0.01:
            if first is None:
                first = i
            last = i
    if first is None or last is None or last < first:
        return (-1, -1)
    return (first, last)


def sentence_starts(words: Sequence[Word], lo: int, hi: int) -> list[int]:
    """Indices in [lo, hi] where a new spoken sentence begins.

    Punctuation when the transcriber supplied it, capitalisation when it did
    not — the same signal `editorial.split_unpunctuated` reads.
    """
    out = []
    for i in range(max(lo, 1), min(hi, len(words) - 1) + 1):
        if re.search(r"[.!?]$", words[i - 1].text) or ed._starts_a_spoken_sentence(words[i].text):
            out.append(i)
    return out


def beats_of(text: str) -> int:
    return len(ed.split_into_beats(text, max_beats=ed.beat_budget(text)))


def _compose(card, words, speaker, lo, hi, full_transcript, source_name,
             is_own_stream, max_chars):
    """Build the card over words[lo:hi+1], or None if it must not ship."""
    grown = reconstruct(words[lo : hi + 1])
    if not grown:
        return None

    o_lo, o_hi = _span_indices(
        words, float(card.get("startSeconds") or 0.0), float(card.get("endSeconds") or 0.0))
    added = " ".join(
        [w.text for w in words[lo:o_lo]] + [w.text for w in words[o_hi + 1 : hi + 1]]
    )
    safe, why = added_text_is_safe(added)
    if not safe:
        log.debug("expansion refused (%s): %s", why, added[:60])
        return None
    on_topic, drift = added_text_is_on_topic(str(card.get("verbatimQuote") or ""), added)
    if not on_topic:
        log.debug("expansion refused (%s): %s", drift, added[:60])
        return None

    built = ed.compose_card(
        speaker=speaker,
        lead_in=card.get("leadIn", ""),
        quote=grown,
        source_name=source_name,
        is_own_stream=is_own_stream,
        full_transcript=full_transcript,
    )
    if built.blocks or len(built.text) > max_chars:
        return None

    out = dict(card)
    out["startSeconds"] = words[lo].start
    out["endSeconds"] = words[hi].end
    out["verbatimQuote"] = built.quote
    out["tweetDraft"] = built.text
    out["_beats"] = len(built.beats)
    out["_addedWords"] = (o_lo - lo) + (hi - o_hi)
    history = list(card.get("corrections") or [])
    for fix in built.corrections:
        if fix not in history:
            history.append(fix)
    out["corrections"] = history
    out["verify"] = list(built.verify)
    return out


def expand_to_beats(
    card: dict,
    words: Sequence[Word],
    speaker: str,
    *,
    target_beats: int = TARGET_BEATS,
    full_transcript: str = "",
    source_name: str = "",
    is_own_stream: bool = True,
    max_chars: int = MAX_CARD_CHARS,
) -> dict | None:
    """Grow the quote to `target_beats` lines of the speaker. None if it cannot."""
    quote = str(card.get("verbatimQuote") or "")
    if not quote or not words:
        return None
    if beats_of(quote) >= target_beats:
        return None

    lo, hi = _span_indices(words, float(card.get("startSeconds") or 0.0),
                           float(card.get("endSeconds") or 0.0))
    if lo < 0:
        return None

    ahead = sentence_starts(words, hi + 1, min(len(words) - 1, hi + MAX_ADDED_WORDS + 1))
    behind = sentence_starts(words, max(0, lo - MAX_ADDED_WORDS - 1), lo - 1)

    def ends_of(boundaries: list[int], start: int) -> int:
        """Last word of the sentence beginning at `start`, or -1 if it does not end.

        The old fallback cut at `hi + MAX_ADDED_WORDS` when no later boundary was
        in reach — an arbitrary index, not a sentence end. On the ardiis VOD of
        10 October that shipped "...all time low How does this guy have ghos",
        severed mid-word. A span whose end we cannot find is not a span: refuse
        it and let the shorter candidate win.
        """
        following = [i for i in boundaries if i > start]
        return (following[0] - 1) if following else -1

    def allowed(a: int, b: int) -> bool:
        return (
            (b - hi) <= MAX_ADDED_WORDS
            and (lo - a) <= MAX_ADDED_WORDS
            and words[b].end - words[hi].end <= MAX_ADDED_SECONDS
            and words[lo].start - words[a].start <= MAX_ADDED_SECONDS
        )

    # Each candidate is measured from the ORIGINAL span, never cumulatively — an
    # earlier version advanced a cursor past a candidate that ended on a shrug
    # and then kept appending, which produced "...I don't hate that No choke
    # stall": the shrug twice over.
    best = None

    # Forward first. The speaker carrying on reads better than starting
    # earlier, and the opening line stays the one chosen as the hook.
    for start in ahead[:8]:
        end = ends_of(ahead, start)
        # -1 means the sentence never ends inside our reach. Guard it before
        # allowed(), which would read words[-1] — the last word of the whole
        # transcript — and quietly accept a span running to the end of the VOD.
        if end < 0:
            break
        if not allowed(lo, end):
            break
        trial = _compose(card, words, speaker, lo, end, full_transcript,
                         source_name, is_own_stream, max_chars)
        if trial is None or not _ends_on_content(trial["verbatimQuote"]):
            continue
        if best is None or trial["_beats"] > best["_beats"]:
            best = trial
        if trial["_beats"] >= target_beats:
            return _note(trial, "after")

    # Still short: take the sentence before it too, keeping the best forward
    # reach found above.
    reach = best["endSeconds"] if best else None
    reach_hi = hi if reach is None else _span_indices(
        words, float(card.get("startSeconds") or 0.0), reach)[1]
    for start in reversed(behind):
        if not allowed(start, reach_hi):
            continue
        trial = _compose(card, words, speaker, start, reach_hi, full_transcript,
                         source_name, is_own_stream, max_chars)
        if trial is None or not _ends_on_content(trial["verbatimQuote"]):
            continue
        if best is None or trial["_beats"] > best["_beats"]:
            best = trial
        if trial["_beats"] >= target_beats:
            return _note(trial, "around")

    if best is not None and best["_beats"] > beats_of(quote):
        return _note(best, "after")
    return None


def _note(card: dict, where: str) -> dict:
    card["verify"] = list(card.get("verify") or []) + [
        f"LENGTHENED: +{card.get('_addedWords', 0)} word(s) taken {where} the original "
        f"quote from the transcript, so the card runs to {card.get('_beats')} lines."
    ]
    return card


def expand_batch(
    quotes: list[dict],
    words: Sequence[Word],
    speaker: str,
    *,
    target_beats: int = TARGET_BEATS,
    full_transcript: str = "",
    source_name: str = "",
    is_own_stream: bool = True,
    max_chars: int = MAX_CARD_CHARS,
) -> tuple[list[dict], int]:
    """Expand every card that is under target. Returns (quotes, how many grew)."""
    out: list[dict] = []
    grown = 0
    for card in quotes:
        bigger = expand_to_beats(
            card, words, speaker,
            target_beats=target_beats,
            full_transcript=full_transcript,
            source_name=source_name,
            is_own_stream=is_own_stream,
            max_chars=max_chars,
        )
        if bigger is None:
            out.append(card)
        else:
            out.append(bigger)
            grown += 1
    return out, grown
