"""Does this card read on its own? Sort the deck by the answer.

George, 4 October, after a deck where cards kept landing without their subject
("feels like some of these fns quotes are still losing context"). Judged card by
card against the transcript, that morning's 87 cards split:

    33  stand alone
    40  lose context
    14  are probably not the streamer at all

He was asked whether the deck should hold the ones that cannot stand alone, and
chose to keep them and lead with the ones that work. So nothing is dropped here:
this module only decides the ORDER and prints the reason on the card.

WHY THIS ASKS A MODEL, WHEN NOTHING ELSE ABOUT A QUOTE DOES
-----------------------------------------------------------
`editorial.dangling_reference` catches the mechanical half — a pronoun with no
antecedent, "the two teams", a quote opening on "But". It is precise (2 false
positives in 87) and it finds 8 of the 40. The other 32 are semantic and no
regex reaches them:

    "I said this in 2023 tarik is unbeatable"        unbeatable at WHAT
    "GSR is a long term project who is also
     better short term"                              better than WHOM
    "I don't even hate Nongshim Where did that
     come from"                                      answering an unseen accusation
    "This opening seems to be working pretty
     well against G2"                                the opening was on screen

The important part: this call returns a VERDICT, never text. Nothing it says
can change a word of a quote, so the fabrication that a length instruction
caused in the selection prompt — FNS 15 cards to 3, `no_transcript_match` 4 to
48 — has no route in here. The worst a wrong verdict can do is sort a card into
the wrong group, and the editor is looking at all of them either way.

A failed or missing call leaves every card unjudged and the deck in its
existing order. The deck is never worse for this being unavailable.
"""

from __future__ import annotations

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Sequence

from editorial import dangling_reference

log = logging.getLogger(__name__)

# Order the deck in: what he can post now, what needs a sentence of setup from
# him, what he should probably not post under a byline at all.
RANK = {"stands_alone": 0, "needs_setup": 1, "voice_doubt": 2, "unjudged": 1}

VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {
            "type": "string",
            "enum": ["stands_alone", "needs_setup", "voice_doubt"],
        },
        "missing": {
            "type": "string",
            "description": "What a reader cannot tell from the quote alone. Empty when it stands alone.",
        },
    },
    "required": ["verdict", "missing"],
    "additionalProperties": False,
}

PROMPT = """One card from a VALORANT quote desk. Judge it, and only judge it.

THE TEST: posted on X with no lead-in, no thread and no screenshot, is this quote SELF-CONTAINED — can a VALORANT fan who did not watch the stream follow it?

Self-contained does NOT mean it names a team. A general claim, or a claim about the speaker's own habits, stands on its own with no names in it at all. The only thing that breaks a card is a SPECIFIC reference the reader cannot resolve: a pronoun or a "this/that X" pointing at something the quote never says, or an answer to a question the reader never saw.

The lead-in below is the desk's own sentence, not the speaker's, so it does not count as context.

These are real cards from this desk, already judged, to calibrate you:

  stands_alone  "I feel like APAC ranked, people try way harder"
                (no team named and none needed — a complete claim)
  stands_alone  "I don't listen to music when I'm playing, just because I think it's distracting"
                (about himself, complete)
  stands_alone  "Nongshim are more PRX than PRX at times"
  stands_alone  "No one's good on Breach these days. It just sucks."
                (a general verdict on an agent; complete)
  needs_setup   "They're the best shift holders in the game"
                ("They" is never said — the team is only in the desk's lead-in)
  needs_setup   "I am mentioning the two teams that I think are most likely to win the whole thing"
                (neither team is named anywhere in the quote)
  needs_setup   "This opening seems to be working pretty well against G2"
                ("this opening" was a thing on screen; it can never be recovered)
  needs_setup   "I don't even hate Nongshim. Where did that come from"
                (he is answering an accusation the reader never saw)
  voice_doubt   a quote whose surrounding words are live match commentary — a player's
                name next to an action ("Trent gets that one", "pressure right onto
                Babybay", "Camo's too deep"), score calls — or a second person
                answering, because the audio is probably the broadcast or a co-host

LEAD-IN: on {lead_in}
QUOTE: "{quote}"

THE TRANSCRIPT AROUND IT, for judging only — the quote sits between >>> and <<<:

{window}

Answer "stands_alone", "needs_setup" or "voice_doubt". For needs_setup, say in "missing" what the reader cannot tell, in under 20 words, naming the thing the quote should have named where the transcript shows it.

Default to stands_alone when you are weighing it up: the editor sees every card either way, and burying a good quote costs him more than leaving a weak one high.

Judge only. Do not rewrite the quote, do not propose a longer one, do not suggest wording. Nothing you write is published.
"""


def window_for(words: Sequence[dict], start: float, end: float,
               before: float = 40.0, after: float = 25.0) -> str:
    """Transcript either side of the quote, with the quote itself marked."""
    pre = [w["text"] for w in words if start - before <= w["start"] < start - 0.01]
    span = [w["text"] for w in words if w["start"] >= start - 0.01 and w["end"] <= end + 0.01]
    post = [w["text"] for w in words if end + 0.01 < w["end"] <= end + after]
    return f"{' '.join(pre)} >>> {' '.join(span)} <<< {' '.join(post)}"


def _ask(prompt: str, api_key: str, model: str) -> dict:
    from openai import OpenAI

    client = OpenAI(api_key=api_key)
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "standalone", "strict": True, "schema": VERDICT_SCHEMA},
        },
        temperature=0.0,
    )
    return json.loads(response.choices[0].message.content or "{}")


def judge(card: dict, words: Sequence[dict], api_key: str, model: str) -> tuple[str, str]:
    """Return (verdict, missing). Falls back to the regex check, then to unjudged."""
    quote = str(card.get("verbatimQuote") or "")
    if not quote:
        return "unjudged", ""

    if words:
        window = window_for(
            words,
            float(card.get("startSeconds") or 0.0),
            float(card.get("endSeconds") or 0.0),
        )
    else:
        window = "(no transcript available for this VOD)"

    if api_key:
        try:
            answer = _ask(
                PROMPT.format(lead_in=card.get("leadIn", ""), quote=quote, window=window),
                api_key, model,
            )
            verdict = str(answer.get("verdict") or "")
            if verdict in RANK:
                missing = str(answer.get("missing") or "").strip()
                # THE REGEX GETS A VOTE AND THE STRICTER ONE WINS.
                #
                # The two find different halves of the same problem. Measured on
                # the 87 cards of 4 October the model called 8 self-contained
                # that were not, and `dangling_reference` had already caught 5
                # of them — "When they face a Neon who's better than them",
                # "But you still need a bankroll". It is precise enough to be
                # trusted here: 2 false positives in 87.
                #
                # This lives inside judge() rather than in the caller because
                # the first version had it in judge_and_order, and re-sorting a
                # deck through judge() alone silently lost it — putting exactly
                # those cards back at the top.
                if verdict == "stands_alone":
                    found = dangling_reference(quote)
                    if found:
                        return "needs_setup", (
                            f"'{found[0]}' is never named in the quote — "
                            f"it needs {found[1]}"
                        )
                return verdict, missing
        except Exception as exc:
            log.warning("standalone judgement failed: %s", type(exc).__name__)

    # No model, or it failed. The regex finds the mechanical cases on its own.
    found = dangling_reference(quote)
    if found:
        return "needs_setup", f"'{found[0]}' is never named in the quote — it needs {found[1]}"
    return "unjudged", ""


# One call per card, so a 90-card deck is 90 calls. Sequentially that added
# about a quarter of an hour to the nightly; the calls are independent and the
# provider is fine with a handful at once.
JUDGE_WORKERS = 8


def judge_and_order(
    cards: list[dict],
    transcripts: dict[str, list[dict]] | None = None,
    *,
    api_key: str = "",
    model: str = "",
    workers: int = JUDGE_WORKERS,
) -> tuple[list[dict], dict[str, int]]:
    """Judge every card, write the verdict onto it, and sort the deck by it.

    Sorting is STABLE within a group, so the existing ranking is preserved
    among cards that read equally well.
    """
    key = api_key or os.environ.get("OPENAI_API_KEY", "")
    name = model or os.environ.get("OPENAI_STANDALONE_MODEL", "") \
        or os.environ.get("OPENAI_QUOTE_MODEL", "gpt-4o-2024-08-06")
    transcripts = transcripts or {}

    def judged(card: dict) -> tuple[str, str]:
        words = transcripts.get(str(card.get("vodUrl") or ""), [])
        return judge(card, words, key, name)

    if cards and workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(judged, cards))
    else:
        results = [judged(card) for card in cards]

    counts: dict[str, int] = {}
    for card, (verdict, missing) in zip(cards, results):
        # A card the voice check already held is a voice doubt whatever the
        # wording looks like: that check reads the audio register.
        if card.get("voiceUnverified"):
            verdict = "voice_doubt"
        card["_standalone"] = verdict
        if missing and verdict == "needs_setup":
            card["_standaloneMissing"] = missing
            note = f"NEEDS SETUP TO POST: {missing}"
            notes = list(card.get("verify") or [])
            if note not in notes:
                card["verify"] = notes + [note]
        counts[verdict] = counts.get(verdict, 0) + 1

    cards.sort(key=lambda c: RANK.get(str(c.get("_standalone")), 1))
    return cards, counts


def rotate_by_streamer(cards: list[dict]) -> list[dict]:
    """Take the deck in turns: every streamer's best card, then every streamer's second.

    George, 8 December 2026: one watch-party host had 47 of the deck's 61 cards,
    so the deck read as one voice for its first four screens. He asked for the
    deck to rotate through every streamer from the top, with nothing dropped.

    Each streamer keeps the order judge_and_order gave their cards (stands alone
    first, then the old ranking), because that order is what put 22 of George's
    41 posted picks in the desk's top 10 on 14 November. Streamers take their
    turn in the order of their best card. Voice doubts stay below everything he
    can post, rotated among themselves. Nothing is dropped or rewritten.
    """
    held = [c for c in cards if c.get("_standalone") == "voice_doubt"]
    ready = [c for c in cards if c.get("_standalone") != "voice_doubt"]
    return _take_turns(ready) + _take_turns(held)


def _take_turns(cards: list[dict]) -> list[dict]:
    lanes: dict[str, list[dict]] = {}
    for card in cards:
        who = str(card.get("_streamer") or "").strip().casefold()
        lanes.setdefault(who, []).append(card)
    out: list[dict] = []
    for turn in range(max((len(lane) for lane in lanes.values()), default=0)):
        out.extend(lane[turn] for lane in lanes.values() if turn < len(lane))
    return out
