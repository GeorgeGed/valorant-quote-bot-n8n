"""Give a card back the context it was cut off from — one card at a time.

George, 4 October, reading a deck where cards kept landing without their
subject: "feels like some of these fns quotes are still losing context".
Diagnosed across 72 cards of that morning's deck: 34 lost context, 26 read
alone, 12 were probably not the streamer at all.

TWO THINGS WERE TRIED FIRST AND BOTH FAILED. They are recorded because each
looks obviously right until you measure it.

1. ASK THE MODEL FOR LONGER QUOTES.
   A character floor went into the selection prompt: "AIM FOR 170-280
   CHARACTERS". Re-run over the same seven saved transcripts, FNS went from 15
   cards to 3 and `no_transcript_match` went from 4 to 48. What came back was
   not longer transcript spans but invented commentary — "This meta is heavily
   favoring aggressive playstyles... It's a sink or swim situation." Given a
   length target the model writes to the target. The matcher caught all 48,
   which is what it is for, but four fifths of the deck went with them.

2. EXTEND THE SPAN IN CODE UNTIL THE DANGLING REFERENCE CLEARS.
   Deterministic, no model, every added word the speaker's by construction.
   It produced these on real cards:

     "KC 🇫🇷 Are you serious Dude I am mentioning the two teams that I think
      are most likely to win the whole thing"     <- the two teams are NRG and
                                                     100T; this implies KC
     "BABYBAY I feel loosened up I feel like this might be a last ride for
      them"                                       <- "them" is Team Liquid
     "Leverage But you still need a bankroll..."  <- "Leverage" is not a name

   One of nine was usable. A name sitting NEAR a pronoun is not the same as
   that name being its referent, and no amount of regex can tell the
   difference — resolving a reference is a semantic act.

SO THE WORK IS SPLIT ALONG WHAT EACH SIDE IS ACTUALLY GOOD AT. The model reads
a small window and decides, in meaning, where the quote should have started and
stopped. Then `matching.find_quote` locates that span in the word tokens and
REBUILDS IT FROM THE TRANSCRIPT, so the shipped text is the speaker's words
whatever the model typed; a proposal that cannot be located at
MIN_TRANSCRIPT_MATCH is thrown away and the original card ships unchanged. The
model never gets to widen the span past the guard below, and never gets to
decide what the words are.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Sequence

import editorial as ed
from expand import added_text_is_safe
from matching import Word, find_quote
from tweet_compose import fits as tweet_fits, weighted_length

log = logging.getLogger(__name__)

# How much transcript the model is allowed to see and draw from. The missing
# sentence was one sentence away on every card measured; a wider window only
# gives it more rope to wander into the co-host's turn.
WINDOW_BEFORE = 45.0
WINDOW_AFTER = 30.0

# A repair may not add more than this. Beyond it the card stops being a quote.
MAX_ADDED_WORDS = 40

# The repaired card's own ceiling. The deck's median card is 161 characters and
# the acceptance gate already allows 4000 (the X Premium limit), so the
# single-card target of 280 is the wrong bound for a card deliberately carrying
# its own setup.
MAX_CARD_CHARS = 600

REPAIR_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {
            "type": "string",
            "enum": ["reads_alone", "extend", "cannot_fix"],
        },
        "quote": {
            "type": "string",
            "description": (
                "When verdict is extend: the longer quote, copied word for word and "
                "contiguously out of the window, including the original quote. Empty otherwise."
            ),
        },
        "names": {
            "type": "string",
            "description": "What the extension names that the original left unsaid. Empty otherwise.",
        },
        "why": {"type": "string"},
    },
    "required": ["verdict", "quote", "names", "why"],
    "additionalProperties": False,
}

PROMPT = """You are fixing one card for a VALORANT quote desk. Nothing posts automatically; an editor approves every card.

THE TEST, and it is the only test: posted on X with no lead-in, no thread and no screenshot, would a VALORANT fan who did not watch this stream know what is being claimed and who it is about? The lead-in is the desk's own voice. It does NOT count as context.

The editor's words: "we are missing context from a lot of these quotes to try and make them shorter, when really it's better to make them longer to include the full context".

LEAD-IN (the desk's voice, not the speaker's): on {lead_in}

THE QUOTE AS IT SHIPPED:
"{quote}"

THE TRANSCRIPT AROUND IT. The quote itself is between >>> and <<<. Everything else is what was said before and after it:

{window}

Choose one:

- "reads_alone" — a stranger already understands it. Do not touch it.
- "extend" — it does not read alone, and a longer run of this transcript fixes it. Put that longer run in "quote".
- "cannot_fix" — it does not read alone and the window does not contain what is missing, or the missing thing was only ever on screen ("this opening", "that space"), or the surrounding words are somebody else talking.

RULES FOR "quote", and a proposal that breaks any of them is thrown away by a verbatim check afterwards:

1. COPY. Every word must appear in the window above, in the same order, with nothing skipped out of the middle. Do not paraphrase, do not fix grammar, do not finish a sentence for the speaker, do not add punctuation that changes the sense, do not invent. The transcriber's mistakes stay.
2. It must CONTAIN the original quote, extended at the front, the back, or both.
3. It must actually resolve what was missing — name the team, the player, the map or the agent. Longer but still vague is worse than leaving it alone: answer "reads_alone" or "cannot_fix" instead.
4. Stop at {max_added} added words.
5. These transcripts mix the streamer with co-hosts and with the official broadcast, and carry no speaker markers. If reaching the missing context means crossing into a second person answering ("yeah I agree", "no, disagree"), an interviewer's question, or live match commentary (a player's name next to an action — "Trent gets that one", "Camo's too deep", "pressure right onto Babybay"), answer "cannot_fix". Putting another person's words inside this speaker's quotation marks is the worst thing this desk can do.
"""


def window_for(words: Sequence[Word], start: float, end: float) -> str:
    """The transcript around the quote, with the quote itself marked."""
    before = [w.text for w in words if start - WINDOW_BEFORE <= w.start < start - 0.01]
    span = [w.text for w in words if w.start >= start - 0.01 and w.end <= end + 0.01]
    after = [w.text for w in words if end + 0.01 < w.end <= end + WINDOW_AFTER]
    return f"{' '.join(before)} >>> {' '.join(span)} <<< {' '.join(after)}"


def _ask(prompt: str, api_key: str, model: str) -> dict:
    from openai import OpenAI

    client = OpenAI(api_key=api_key)
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "context_repair", "strict": True, "schema": REPAIR_SCHEMA},
        },
        temperature=0.0,
    )
    return json.loads(response.choices[0].message.content or "{}")


def repair_card(
    card: dict,
    words: Sequence[Word],
    speaker: str,
    *,
    api_key: str,
    model: str,
    full_transcript: str = "",
    source_name: str = "",
    is_own_stream: bool = True,
    max_chars: int = MAX_CARD_CHARS,
) -> tuple[dict | None, str]:
    """Return (repaired_card, reason). repaired_card is None when nothing changed."""
    original = str(card.get("verbatimQuote") or "")
    start = float(card.get("startSeconds") or 0.0)
    end = float(card.get("endSeconds") or 0.0)
    if not original or not words:
        return None, "no quote or no transcript"

    window = window_for(words, start, end)
    prompt = PROMPT.format(
        lead_in=card.get("leadIn", ""),
        quote=original,
        window=window,
        max_added=MAX_ADDED_WORDS,
    )
    try:
        answer = _ask(prompt, api_key, model)
    except Exception as exc:  # a failed repair must never lose the card
        log.warning("context repair call failed: %s", type(exc).__name__)
        return None, f"call failed: {type(exc).__name__}"

    verdict = str(answer.get("verdict") or "")
    if verdict != "extend":
        return None, verdict or "no verdict"

    proposal = str(answer.get("quote") or "").strip().strip('"')
    if not proposal or len(proposal.split()) <= len(original.split()):
        return None, "proposal is not longer"

    # THE INVARIANT. The model's text is only a request; what ships is rebuilt
    # from the word tokens, and a proposal that cannot be located is discarded.
    located = find_quote(proposal, words)
    if located is None:
        return None, "could not be located in the transcript"

    # It has to be a superset of what was already verified, not a different
    # moment that happens to match.
    if located.start_seconds > start + 0.01 or located.end_seconds < end - 0.01:
        return None, "located span does not contain the original quote"

    added_words = len(located.verbatim_quote.split()) - len(original.split())
    if added_words > MAX_ADDED_WORDS:
        return None, f"adds {added_words} words"

    added = [
        w.text for w in words
        if (located.start_seconds - 0.01 <= w.start < start - 0.01)
        or (end + 0.01 < w.end <= located.end_seconds + 0.01)
    ]
    safe, why = added_text_is_safe(" ".join(added))
    if not safe:
        return None, f"added words unsafe: {why}"

    rebuilt = located.verbatim_quote
    card_out = ed.compose_card(
        speaker=speaker,
        lead_in=card.get("leadIn", ""),
        quote=rebuilt,
        source_name=source_name,
        is_own_stream=is_own_stream,
        full_transcript=full_transcript,
    )
    if card_out.blocks:
        return None, f"blocked: {','.join(card_out.blocks)}"
    if len(card_out.text) > max_chars:
        return None, f"too long: {len(card_out.text)} chars"

    # 600 is the right ceiling for a card that is deliberately carrying its own
    # setup, and it is the wrong thing to measure alone. What it cannot see is
    # the card the repair started from: of the 50 repaired cards in the fourteen
    # archived decks to 2 November 2026, 41 came out over 280 — the repair makes
    # an unpostable card four times out of five. George's deck of 2 November
    # carried four of them and all four were over.
    #
    # So the ceiling stays, and a second rule sits beside it: a repair may not
    # take a card George could have posted and hand him one he cannot. A card
    # already over the limit has nothing to lose and is repaired as before,
    # because its subject is still missing and the note is still worth having.
    was_postable = tweet_fits(card.get("tweetDraft") or "")
    if was_postable and not tweet_fits(card_out.text):
        return None, (f"repair costs the card its postability: "
                      f"{weighted_length(card_out.text)} characters as X counts "
                      f"them, from {weighted_length(card.get('tweetDraft') or '')}")

    out = dict(card)
    out["startSeconds"] = located.start_seconds
    out["endSeconds"] = located.end_seconds
    out["verbatimQuote"] = card_out.quote
    out["tweetDraft"] = card_out.text
    out["transcriptConfidence"] = located.score
    names = str(answer.get("names") or "").strip()
    out["verify"] = list(card_out.verify) + [
        f"CONTEXT RESTORED: +{added_words} word(s) from the transcript"
        + (f" so the card names {names}" if names else "")
        + ". The longer span was located in the word data and rebuilt from it."
    ]
    history = list(card.get("corrections") or [])
    for fix in card_out.corrections:
        if fix not in history:
            history.append(fix)
    out["corrections"] = history
    return out, "extended"


def repair_batch(
    quotes: list[dict],
    words: Sequence[Word],
    speaker: str,
    *,
    api_key: str = "",
    model: str = "",
    full_transcript: str = "",
    source_name: str = "",
    is_own_stream: bool = True,
    max_chars: int = MAX_CARD_CHARS,
) -> tuple[list[dict], dict]:
    """Repair every card that needs it. Returns (quotes, counts by outcome)."""
    key = api_key or os.environ.get("OPENAI_API_KEY", "")
    name = model or os.environ.get("VQD_REPAIR_MODEL", "") or os.environ.get("VQD_QUOTE_MODEL", "gpt-4o")
    if not key:
        return quotes, {"skipped: no api key": len(quotes)}

    out: list[dict] = []
    counts: dict[str, int] = {}
    for card in quotes:
        repaired, reason = repair_card(
            card, words, speaker,
            api_key=key, model=name,
            full_transcript=full_transcript,
            source_name=source_name,
            is_own_stream=is_own_stream,
            max_chars=max_chars,
        )
        counts[reason] = counts.get(reason, 0) + 1
        out.append(repaired if repaired is not None else card)
    return out, counts
