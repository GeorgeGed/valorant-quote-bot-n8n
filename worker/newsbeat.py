"""What the scene is actually talking about this week, and whether this quote is about it.

George, 28 October 2026: "why are we missing content revolving around s0m and fns' stream team,
thats big news recently, same with the new agent ... ensure you on top of news".

Both misses were real and they failed differently, which is why this module has two halves.

THE RANKING HAD NO IDEA WHAT NEWS WAS.
Every quote in the deck of 28 October scored between 0.78 and 1.25. A scoop and a coaching explainer
landed within thirty per cent of each other, because the only topical nudges in the pipeline were
1.05 for FNS and 1.10 for pro-scene vocabulary. With a flat field and a card cap, what reached George
was close to arbitrary. So the multipliers here are deliberately decisive rather than polite: a quote
about live news has to clear a field that is otherwise featureless.

HALF ONE: TOPICS SOMEBODY HAS ALREADY REPORTED.
Hush shipped, and s0m said "new agent" twice and "Hush" fifty-eight times in one VOD. Nothing in the
desk knew an agent had been released, so the talk read as ranked chatter. Live topics are kept in a
file that the news desk refreshes (see refresh_news_topics.py), so the deck inherits whatever the
news desk already published rather than keeping a second hand-written list in step.

HALF TWO: A STREAMER BREAKING HIS OWN NEWS.
No topic list could have predicted the stream team, because s0m WAS the source: "We had plans for the
stream team. Everyone agreed weeks beforehand", "Why doesn't FNS want to stream?", "when he said he
can't play, I was like, alright, team's dead, bro". The pipeline extracted five of these and the deck
shipped none of them, sending a Hush gameplay mumble instead. So the second half reads the shape of
the speech rather than a list: somebody talking in the first person about who is and is not playing,
naming people, is breaking news whether or not anyone has reported it yet.

Nothing here lets a quote through a gate. Eligibility is decided before this runs; this only decides
what rises once a quote is already publishable, and attaches the flag George asked to see every time.
"""

from __future__ import annotations

import datetime
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

# Against a 0.78-1.25 field these have to be the biggest term in the product, or news sinks under a
# well-formed coaching card again. Reported news is weighted above a streamer's own claim because
# somebody has already stood behind it; the second is still far above every other nudge in the file.
LIVE_TOPIC_BONUS = 1.80
OWN_NEWS_BONUS = 1.55

TOPICS_ENV = "VQD_NEWS_TOPICS"
DEFAULT_TOPICS = Path.home() / "vqd-data" / "news-topics.json"
# A topic nobody has refreshed in this long is no longer news, so the file failing to update degrades
# to "no opinion" rather than to boosting last month's story for ever.
TOPIC_TTL_DAYS = 21

# Roster talk in the first person: who is in, who is out, who will not play. These are the words that
# separate "we had plans for the stream team" from "we should push B". Deliberately about PEOPLE and
# PARTICIPATION, never about a round.
_OWN_NEWS_MOVE = re.compile(
    # "team's dead" is the sentence that ended the story and the possessive made it invisible, so
    # every team word here tolerates one.
    r"\b(?:stream\s*team'?s?|the\s+team'?s?|our\s+team'?s?|my\s+team'?s?|team'?s\b|the\s+roster|"
    r"sign(?:ed|ing)?|pick(?:ed|ing)?\s+up|join(?:ed|ing)?|leav(?:e|ing)|left|"
    r"drop(?:ped|ping)?|replac(?:e|ed|ing)|kick(?:ed)?|benched?|"
    r"qualifier|qualify|tryout|free\s+agent|retir(?:e|ed|ing|ement))\b",
    re.I,
)
# Something has to have HAPPENED or be refused. A team that merely exists is not news.
#
# The negation and the verb are usually separated by whoever is refusing: the line that started all
# of this is "Why doesn't FNS want to stream?", where a pattern wanting "doesn't want" side by side
# finds nothing. Up to three words of subject are allowed between them.
_OWN_NEWS_EVENT = re.compile(
    r"\b(?:won'?t|will\s+not|doesn'?t|does\s+not|didn'?t|can'?t|cannot|refus\w+)"
    r"(?:\s+\w+){0,3}\s+(?:want|play|playing|stream|streaming|join|practi\w+|prac|commit|do\s+it)\b"
    r"|\b(?:not\s+playing|backed?\s+out|fell\s+through|team'?s\s+dead|"
    r"agreed|planned?|plans|decided|announce\w*|confirm\w*|"
    r"go(?:ing)?\s+(?:their\s+)?(?:own\s+)?separate\s+ways|stick\s+together)\b",
    re.I,
)
# First person: the speaker is inside the story rather than commenting on someone else's.
# re.I, or "We had plans for the stream team" — the sentence this was written for — does not match.
_FIRST_PERSON = re.compile(r"\b(?:I|I'?m|I'?ve|we|we'?re|we'?ve|my|our|us)\b", re.I)


@dataclass
class Beat:
    label: str          # what to show George on the card
    multiplier: float
    why: str            # why this quote was lifted, for the deck log

    def warning(self) -> str:
        """The line that appears on the card. George asked to see this every time."""
        return f"🔥 NEWS — {self.label}: {self.why}"


def _load_topics(path: Path | None = None) -> list[dict]:
    source = Path(path or os.environ.get(TOPICS_ENV) or DEFAULT_TOPICS)
    if not source.is_file():
        return []
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    topics = data.get("topics") if isinstance(data, dict) else data
    if not isinstance(topics, list):
        return []
    today = datetime.date.today()
    live = []
    for topic in topics:
        if not isinstance(topic, dict) or not topic.get("terms"):
            continue
        until = str(topic.get("until") or "")
        if until:
            try:
                if datetime.date.fromisoformat(until) < today:
                    continue
            except ValueError:
                pass
        added = str(topic.get("added") or "")
        if added:
            try:
                if (today - datetime.date.fromisoformat(added)).days > TOPIC_TTL_DAYS:
                    continue
            except ValueError:
                pass
        live.append(topic)
    return live


def live_topic(text: str, lead_in: str = "", path: Path | None = None) -> Beat | None:
    """The first live topic this quote is about, if any.

    A topic matches on its own terms only. The terms are written by the refresher as whole words, so
    "Hush" does not fire on "hushed" and a team code does not fire inside another word.
    """
    blob = f"{lead_in}. {text}"
    for topic in _load_topics(path):
        for term in topic.get("terms") or []:
            term = str(term).strip()
            if not term:
                continue
            if re.search(rf"\b{re.escape(term)}\b", blob, re.I):
                return Beat(
                    label=str(topic.get("label") or term),
                    multiplier=LIVE_TOPIC_BONUS,
                    why=f"the desk is covering this now (matched {term!r})",
                )
    return None


def own_news(text: str, lead_in: str = "", names_someone=None) -> Beat | None:
    """A streamer breaking news about their own team, before anyone reports it.

    Needs all three: the first person, roster language, and something that actually happened. Two of
    the three is a man describing a team that exists, which is not news. `names_someone` is passed in
    by the caller so the roster stays the authority on who counts as a person — the same callable the
    evidence scoring uses.
    """
    blob = f"{lead_in}. {text}"
    if not _OWN_NEWS_MOVE.search(blob) or not _OWN_NEWS_EVENT.search(blob):
        return None
    # EITHER the speaker is in it, OR somebody is named. Requiring both lost half the story: "We had
    # plans for the stream team" names nobody, and "Why doesn't FNS want to stream?" is not in the
    # first person. Each on its own is enough once roster language and an event are already present;
    # the pair of those two is what keeps ordinary team-talk out.
    named = bool(names_someone(blob)) if names_someone is not None else False
    if not _FIRST_PERSON.search(blob) and not named:
        return None
    return Beat(
        label="their own roster",
        multiplier=OWN_NEWS_BONUS,
        why="the speaker is in this story, naming who is in and who is out",
    )


def beat(text: str, lead_in: str = "", names_someone=None,
         path: Path | None = None) -> Beat | None:
    """The strongest news reading of this quote, or None.

    Reported news outranks a streamer's own account of it, so a quote that is both is labelled with
    the topic the desk is already covering.
    """
    return live_topic(text, lead_in, path) or own_news(text, lead_in, names_someone)


def multiplier(text: str, lead_in: str = "", names_someone=None,
               path: Path | None = None) -> float:
    found = beat(text, lead_in, names_someone, path)
    return found.multiplier if found else 1.0
