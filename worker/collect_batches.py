#!/usr/bin/env python3
"""Merge tonight's verified batches into one review file.

Cards arrive one batch per streamer, but review happens across all of them at
once: the question is "what are tonight's ten best cards", not "what did
Zellsis say". Ranks by shelf life and the pipeline's own score, drops
duplicates, and refuses to emit anything the auditor has not passed.

    python worker/collect_batches.py /tmp/final-*.json
    python worker/collect_batches.py --out /tmp/tonight.json --top 12 <files>
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from audit import posting_digest, transcript_manifest_sha256  # noqa: E402
from posted import drop_posted  # noqa: E402
from agents import alternation as _agent_alternation  # noqa: E402
import newsbeat  # noqa: E402
from safety import is_low_value_ranked_play  # noqa: E402
from topic import not_a_card_subject, pub_game_or_cosmetics  # noqa: E402
from tweet_compose import TWEET_LIMIT, card_id, weighted_length as weighted_tweet_length  # noqa: E402
from substance import (  # noqa: E402
    crosses_into_live_comms,
    is_off_topic,
    makes_a_checkable_record_claim,
    names_nobody_real,
    reads_as_garbled,
    repair_names,
    swallowed_question_note,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))

def speaker_has_no_identity(login: str) -> bool:
    """True when the deck cannot put a name or a flag on this login's cards.

    The per-card note for this ("'yayster' is not in roster.json") has been
    firing since 23 October and fired on 146 of the 727 cards in the fourteen
    decks to 2 November — thinkingmansvalo 84, timotino07 37, yayster 25 —
    and those 146 are exactly the cards whose byline carries no flag. Read one
    card at a time it looks like a quibble about one quote. Read once per run it
    is what it is: a monitored channel the desk has no identity for at all, for
    eleven days running.

    Resolution is the whole test. A person who resolves with no VERIFIED flag
    ships flagless on purpose — no flag beats a guessed one — and is not
    this.
    """
    if not isinstance(login, str):
        # A batch is JSON written by another process. The per-streamer tally a
        # few lines below has always tolerated a number here, and this must not
        # become the thing that kills main() after the deck is on disk.
        return False
    # audit.expected_byline() strips a leading "@" before resolving, so a batch
    # written with an X handle still bylines correctly. Calling it nameless
    # would be an accusation about a card that carries both name and flag.
    login = login.strip().lstrip("@")
    if not login or login == "?":
        return False
    from editorial import find_person
    from image_roster import canonical_handle

    return not (find_person(login) or find_person(canonical_handle(login)))


# Shelf life drives ranking: quotes are pulled once a day, so a match-bound
# take is stale before anyone reads it.
SHELF_WEIGHT = {"evergreen": 1.40, "weeks": 1.20, "days": 1.00, "hours": 0.55}

# What the editor actually praised, in his words:
#
#   "perfect example, more like this"  — FNS naming Paper Rex's specific flaw
#   "good, perfect quote"              — dgzin vs aspas, three checkable claims
#
# Both name someone and make a claim you could look up. Shelf life alone does
# not see that: the dgzin card is "weeks" rather than "evergreen", so it
# scored BELOW a broken card ("G2 has never not made. It to a stage finals")
# purely on the 1.4 vs 1.2 multiplier, and a per-speaker cap then dropped it.
#
# Names come from the ROSTER, not from a pattern. A first attempt matched
# handle shapes (caps, embedded digits) and missed "dgzin" and "aspas"
# outright — the two names in the card the editor called perfect — while
# happily matching "It" in the broken one.
#
# These are deliberately small nudges. They reorder within a field of already
# accepted cards; they are not a substitute for substance.py, which decides
# what is admissible in the first place.
CARRIES_A_NUMBER = re.compile(
    r"\b\d+(?:\.\d+)?\s?%|\b\d+-\d+\b|\b\d+\s+(?:kills|rounds|maps|games|"
    r"matches|finals|times|years|seasons)\b|\bplus\s+\d+\b",
    re.I,
)
# A comparison IS a checkable claim even without a digit: "more first kills
# than aspas" is a number you can look up, stated in words.
COMPARES = re.compile(
    r"\b(?:more|less|fewer|better|worse|higher|lower|faster|"
    r"than|versus|vs\.?|compared)\b",
    re.I,
)

NAMED_SUBJECT_BONUS = 1.12
NUMBER_BONUS = 1.15
COMPARISON_BONUS = 1.08

# Source/content priority is a final ordering nudge only. It runs after audit,
# ranked-chatter, topic, substance, duplicate and posted gates, and a zero rank
# remains zero. FNS is the editor's first-choice voice; direct circuit talk is
# more useful than another generic ranked take no matter who says it.
FNS_PRIORITY_BONUS = 1.05
PRO_SCENE_PRIORITY_BONUS = 1.10
PRO_SCENE_TOPIC = re.compile(
    r"\b(?:VCT|Champs?|Champions|Masters|Kickoff|"
    r"LOCK\s*(?://|/|-)?\s*IN|qualifiers?|playoffs?|tournament|LAN|"
    r"pro play|pro scene|competitive scene|roster|contract|free agent|"
    r"bench(?:ed|ing)?|scrims?|practice)\b",
    re.I,
)

# 20 September 2026. Three Coach Mini cards — mid space on Summit, playing against double duelist,
# running a Chamber Sage — got the same verdict from George: "these quotes about the game meta aren't
# really that interesting - it's better when the streamers talk about the meta overall, or if a gun is
# broken or overpowered or bad, or an agent is bad, or useless, or if it's overpowered, or more generally
# about the esports itself, how healthy it is, teams performing, expectations, etc". Of "I don't think PRX
# can keep this roster next year if they can't make top 4 in Shanghai at this moment": "this quote is
# perfect for example".
#
# The split is NOT meta against everything else — the desk is meant to carry meta takes. It is a VERDICT
# the reader can argue with (this gun is broken, this team is finished) against COACHING DETAIL, which is
# instruction for playing the game and reads like a lesson nobody asked for.
BALANCE_VERDICT = re.compile(
    r"\b(?:broken|busted|overpowered|over\s?powered|op|underpowered|"
    r"nerf(?:ed|s|ing)?|buff(?:ed|s|ing)?|useless|overrated|underrated|"
    r"unbalanced|balanc(?:e|ed|ing)|too\s+(?:strong|good|weak)|"
    r"best\s+(?:gun|weapon|agent|duelist|controller|sentinel)|"
    r"worst\s+(?:gun|weapon|agent|duelist|controller|sentinel))\b",
    re.I,
)
SCENE_HEALTH = re.compile(
    r"\b(?:roster|contract|bench(?:ed|ing)?|sign(?:ed|ing)|salar(?:y|ies)|"
    r"expectations?|top\s*\d|playoffs?|make\s+it\s+out|win\s+it\s+all|"
    r"best\s+team|worst\s+team|franchis\w*|viewership|"
    r"(?:scene|region|game|league)\s+is\s+\w+|healthy|dying)\b",
    re.I,
)
COACHING_DETAIL = re.compile(
    r"\b(?:mid\s+space|take\s+space|plant|replant|post\s?plant|retake|"
    r"execut(?:e|es|ing|ion)|lineup|lurk(?:ing)?|anchor|entry\s+path|"
    r"off\s?angle|crosshair\s+placement|util(?:ity)?|smokes?|flashes|molly|"
    r"recon\s+dart|[abc]\s+site|eco\b|force\s?buy|"
    r"how\s+to\s+(?:play\s+against|run|use|deal\s+with)|comps?\b|"
    r"double\s+(?:duelist|controller|sentinel|initiator))\b",
    re.I,
)
# Enough to sink a coaching-detail card below everything else without dropping it: the desk reports what
# it keeps, and a silent delete of a whole class of quote is how a deck quietly shrinks.
COACHING_DETAIL_PENALTY = 0.45
BALANCE_VERDICT_BONUS = 1.15


def topic_multiplier(text: str, lead_in: str = "") -> float:
    """Prefer verdicts about balance and the scene over instruction in how to play."""
    blob = f"{lead_in}. {text}"
    if BALANCE_VERDICT.search(blob) or SCENE_HEALTH.search(blob):
        return BALANCE_VERDICT_BONUS
    if COACHING_DETAIL.search(blob):
        return COACHING_DETAIL_PENALTY
    return 1.0


# s0m's channel is overwhelmingly ranked. For this source, the broad
# equipment/lifestyle exception is not useful: keep circuit discussion and
# durable game-state analysis, or a named pro/team stance, and nothing else.
S0M_PRO_SCENE = re.compile(
    r"\b(?:VCT|Champs?|Champions|Masters|Kickoff|"
    r"LOCK\s*(?://|/|-)?\s*IN|qualifiers?|playoffs?|tournament|LAN|"
    r"pro play|pro scene|competitive scene|roster|contract|free agent|"
    r"bench(?:ed|ing)?|scrims?)\b",
    re.I,
)
# Bare practice and deictic shot language are common in a live ranked queue.
# Practice is eligible only as a durable assessment or recurring named-team
# history; advice and drills remain ineligible even when VCT is name-dropped.
_PRACTICE_WORD = r"practi(?:ce|ces|ced|cing|se|ses|sed|sing)"
_PRACTICE_COMMAND = r"practi(?:ce|cing|se|sing)"
S0M_PRACTICE = re.compile(rf"\b(?:{_PRACTICE_WORD})\b", re.I)
S0M_PRACTICE_IMPERATIVE = re.compile(
    rf"\b(?:(?:(?:need(?:s)?|have|has|had|ought|going)\s+(?:not\s+)?to|"
    rf"should|must|gotta)\b[\s\S]*?\b(?:{_PRACTICE_WORD})|"
    rf"need(?:s)?\s+(?:more|better|extra)\s+(?:{_PRACTICE_WORD})|"
    rf"(?:please\s+)?try\s+[\s\S]*?(?:{_PRACTICE_COMMAND})|"
    rf"please\s+[\s\S]*?(?:{_PRACTICE_COMMAND}))\b|"
    rf"^(?:{_PRACTICE_COMMAND})\b",
    re.I,
)
_PRACTICE_ASSESSMENT_WORDS = (
    r"terribl\w*|awful(?:ly)?|bad(?:ly)?|good|great|better|worse|poor(?:ly)?|"
    r"strong(?:ly)?|weak(?:ly)?|productive|unproductive|structured|unstructured|"
    r"well|improv\w*|quality|environment|results?"
)
S0M_PRACTICE_ASSESSMENT = re.compile(
    rf"\b(?:{_PRACTICE_ASSESSMENT_WORDS})\b.{{0,40}}\b(?:{_PRACTICE_WORD})\b|"
    rf"\b(?:{_PRACTICE_WORD})\b.{{0,40}}\b(?:{_PRACTICE_ASSESSMENT_WORDS})\b",
    re.I,
)
S0M_PRACTICE_GROUP = re.compile(
    r"\b(?:we|our|us|they|their|team|pro(?:fessional)?|structured)\b",
    re.I,
)
S0M_DURABLE_PRACTICE_CONTEXT = re.compile(
    r"\b(?:(?:this|last|past|entire)\s+(?:split|month|year|season)|"
    r"(?:all|every|each)\s+(?:day|week|month|split|season)|daily|weekly|"
    r"throughout|across|over\s+time|"
    r"(?:before|during|for|at)\s+(?:VCT|Champs?|Champions|Masters|Kickoff|"
    r"qualifiers?|playoffs?|tournament|LAN|pro\s+play))\b",
    re.I,
)
S0M_RECURRING_PRACTICE = re.compile(
    r"\b(?:(?:every|each)\s+(?:day|week)|daily|weekly|throughout|across)\b",
    re.I,
)
_SHOT_ACTION_WORD = (
    r"make|makes|made|making|miss|misses|missed|missing|"
    r"hit|hits|hitting|whiff|whiffs|whiffed|whiffing"
)
_DEICTIC_TARGET = r"(?:this|that)(?:\s+(?:shot|round|kill|play))?|the\s+(?:shot|round|kill|play)"
_DEICTIC_FILLER = r"just|only|even|barely|badly|completely|entirely|totally|somehow|really|on|at|in|like"
S0M_DEICTIC_ACTION = re.compile(
    rf"\b(?:{_SHOT_ACTION_WORD})\b\s+(?:(?:{_DEICTIC_FILLER})\s+){{0,3}}"
    rf"(?:{_DEICTIC_TARGET})\b",
    re.I,
)
S0M_CAUSED_MISS = re.compile(
    r"\b(?:make|makes|made|making)\s+(?:me|us|him|her|them)\s+"
    r"miss(?:es|ed|ing)?\b",
    re.I,
)
S0M_SHOT_ACTION = re.compile(
    rf"(?:\b(?:{_SHOT_ACTION_WORD})\b(?:\s+\w+){{0,4}}\s+shots?\b|"
    rf"\bwhiff(?:s|ed|ing)?\b|\b(?:{_SHOT_ACTION_WORD})\b\s*$)",
    re.I,
)
S0M_AGGREGATE_SHOT_SIGNAL = re.compile(
    r"\b(?:all|every|most|too\s+many|more|fewer|less|consisten\w*|"
    r"inconsisten\w*|overall|throughout|across|than|per\s+(?:map|match|series))\b",
    re.I,
)
S0M_SHOT_DIRECTIVE = re.compile(
    rf"\b(?:need(?:s)?\s+to|should(?!\s+have\b)|must|(?:have|has)\s+to|"
    rf"ought\s+to|gotta)\b(?:\s+\w+){{0,4}}\s+\b(?:{_SHOT_ACTION_WORD})\b",
    re.I,
)
S0M_PRO_CAREER = re.compile(
    r"\b(?:professional\s+VALORANT|pro(?:fessional)?\s+career|"
    r"play(?:ing)?\s+(?:professionally|professional\s+VALORANT)(?:\s+full[ -]?time)?|"
    r"(?:go back to|return to)\s+play(?:ing)?\s+full[ -]?time|"
    r"play(?:ing)?\s+full[ -]?time(?:\s+again)?|"
    r"(?:go|going)(?:\s+back)?\s+pro(?:fessional)?(?:\s+again)?|"
    r"retir(?:e|ed|ing|ement)|come\s+back\s+to\s+(?:pro|competitive)\s+play)\b",
    re.I,
)
S0M_CAREER_SHOT_LINK = re.compile(
    r"\b(?:because|due\s+to|the\s+reason|why|so)\b",
    re.I,
)
S0M_DURABLE_GAME_STATE = re.compile(
    r"\b(?:map pool|map rotation|map design|meta|patch|balance|pick rate|"
    r"ranked system|matchmaking|RR|Elo|nerf\w*|buff\w*|rework\w*|"
    r"team comp|composition|retakes?|executes?|defaults?|rotations?|economy|"
    r"utility (?:usage|management)|trade(?:s|ing)?|anti-eco|"
    r"attack(?:ing)? strateg\w*|defen[cs](?:e|ive) strateg\w*|"
    r"Split|Ascent|Bind|Haven|Lotus|Sunset|Abyss|Icebox|Breeze|Pearl|"
    r"Fracture|Corrode)\b",
    re.I,
)
S0M_NAMED_AGENT = re.compile(
    r"\b(?:Brimstone|Viper|Omen|Killjoy|Cypher|Sova|Sage|Phoenix|Jett|"
    r"Reyna|Raze|Breach|Skye|Yoru|Astra|Kay/?O|Chamber|Neon|Fade|"
    r"Harbor|Gekko|Deadlock|Iso|Clove|Vyse|Tejo|Waylay|Veto|Miks)\b",
    re.I,
)
S0M_ANALYTICAL_STANCE = re.compile(
    r"\b(?:I think|I don't think|should|shouldn't|need(?:s)? to|because|"
    r"better|worse|best|worst|strong|weak|broken|balanced|viable|"
    r"underrated|overrated|always|never)\b",
    re.I,
)
NAMED_PRO_STANCE = re.compile(
    r"\b(?:better|worse|best|worst|top|underrated|overrated|washed|"
    r"sign(?:ed|ing)?|join(?:ed|ing)?|leave|left|bench(?:ed|ing)?|"
    r"qualif\w*|win|lose|beat|make[\s-]+it[\s-]+"
    r"(?:out[\s-]+of|through(?:[\s-]+to)?|to)|"
    r"miss\s+(?:the\s+)?(?:playoffs?|Champs?|Champions|Masters|Kickoff|LAN|"
    r"tournament|event))\b",
    re.I,
)

# Month-audit tuning. These are modest final-deck nudges applied only after the
# transcript, attribution, ranked-chatter and substance gates have passed, so a
# topic signal can reorder eligible cards but can never rescue a bad one.
CONSEQUENTIAL_ROSTER = re.compile(
    r"\b(?:roster|contract|free agent|bench(?:ed|ing)?|salary|buyout|trial|"
    r"partner(?:ed|ship)|retir(?:e|ed|ing|ement)|sign(?:ed|ing)?|rebuild|"
    r"replace(?:d|ment)?|role change|cut from|drop(?:ped)? from|"
    r"(?:got|was|be(?:en)?|getting) kicked|find a team|not keeping [\w.-]+|"
    r"pay(?:ing)? (?:him|her|them|me) \$?\d+(?:\.\d+)?k? per month)\b",
    re.I,
)
GENERIC_SELF_REFLECTION = re.compile(
    r"\b(?:I(?:'m| am) (?:really )?(?:disappointed|frustrated|sad)|"
    r"we (?:just )?need to (?:keep )?improv(?:e|ing)|"
    r"things (?:(?:have|has) )?(?:just |keep |been )?going wrong|"
    r"cannot find a way to fix it)\b",
    re.I,
)
GENERIC_FORM = re.compile(
    r"\b(?:we (?:are|'re) hungry|the vibes (?:are|'re) good|"
    r"we (?:are|'re) focused on the next match|we gave everything|"
    r"they(?:'ve| have) peaked|peaked at the right time)\b",
    re.I,
)
ACTIONABLE_ADVICE = re.compile(
    r"\b(?:(?:you|players?|teams?|pros?) should|I recommend|"
    r"(?:review|watch)(?: your)? VODs?|you (?:just )?(?:need|have) to)\b",
    re.I,
)
ADVICE_METHOD = re.compile(
    r"\b(?:because|by|instead|so that|after every|before every|always|never|"
    r"VODs? of|find a (?:good )?(?:duo|trio))\b",
    re.I,
)
MAP_POOL_SUBJECT = re.compile(r"\b(?:every map|map pool|map rotation)\b", re.I)
MAP_COMPLAINT = re.compile(
    r"\b(?:bad|terrible|awful|worst|hate|feels? (?:genuinely )?bad)\b",
    re.I,
)
NAMED_MAP = re.compile(
    r"\b(?:Split|Ascent|Bind|Haven|Lotus|Sunset|Abyss|Icebox|Breeze|"
    r"Pearl|Fracture|Corrode)\b",
    re.I,
)
GENERIC_PREDICTION = re.compile(
    r"\b(?:I (?:think|expect) )?(?:they|he|she|we)"
    r"(?:'re going to|'ll| will| are going to| is going to| gonna) "
    r"do (?:good|well)\b",
    re.I,
)
VAGUE_PROBLEM = re.compile(
    r"\b(?:this|that|the|a) problem\b[\s\S]{0,180}"
    r"\b(?:always going to be there|never(?:\s+\w+){0,3}\s+disappear)\b",
    re.I,
)


def month_audit_multiplier(text: str, lead_in: str = "") -> float:
    """Small structural nudge learned from the account's published month."""
    combined = f"{lead_in} {text}".strip()
    consequential = bool(CONSEQUENTIAL_ROSTER.search(combined))
    factor = 1.12 if consequential else 1.0
    if ACTIONABLE_ADVICE.search(combined) and ADVICE_METHOD.search(combined):
        factor *= 1.08
    if (MAP_POOL_SUBJECT.search(combined) and MAP_COMPLAINT.search(combined)
            and not NAMED_MAP.search(combined)):
        factor *= 0.84
    if GENERIC_PREDICTION.search(combined) and not consequential:
        factor *= 0.90
    if (VAGUE_PROBLEM.search(combined) and not consequential
            and not CARRIES_A_NUMBER.search(combined)
            and not COMPARES.search(combined) and not names_someone(combined)):
        factor *= 0.82
    if (GENERIC_SELF_REFLECTION.search(combined) or GENERIC_FORM.search(combined)) \
            and not consequential:
        factor *= 0.86
    return round(factor, 4)

# Cards the editor has explicitly praised. His verdict beats the model's
# confidence score, which rated the dgzin/aspas card at 0.833 — below average
# — despite him calling it "good, perfect quote".
#
# Matched on a distinctive fragment rather than the whole quote, because a
# recomposed card differs in casing, flags and filler while being the same
# take. Keep these short and specific enough not to collide.
EDITOR_APPROVED = (
    "on paper, is looking better",          # dgzin vs aspas — "perfect quote"
    "which is overheating",                 # PRX flaw — "perfect example"
)
EDITOR_APPROVED_BONUS = 1.35


def editor_approved(text: str) -> bool:
    """True when this is a card the editor has already blessed by hand."""
    low = text.lower()
    return any(fragment.lower() in low for fragment in EDITOR_APPROVED)


# Verified team names can still be ordinary English. These forms require the
# same explicit identity grammar as word-shaped player handles; roster trust
# proves the entity exists, not that every occurrence names it.
_AMBIGUOUS_TEAM_FORMS = frozenset({
    "all gamers",
    "envy",
    "full sense",
    "fur",
    "gen",
    "giants",
    "global esports",
    "heretics",
    "levi",
    "leviathan",
    "liquid",
    "loud",
    "mates",
    "secret",
    "trace",
    "vitality",
    "wolves",
    "zeta",
})


def _identity_catalog() -> tuple[frozenset[str], frozenset[str]]:
    """Trusted roster forms and the subset requiring identity context.

    Player handles and aliases, team names, codes, and aliases are collected in
    one pass so a form cannot be known without carrying its ambiguity metadata.
    """
    rosters: list[dict] = []
    player_entry_check = None
    word_handles: frozenset[str] | None = None
    try:
        from editorial import HANDLES_THAT_ARE_WORDS, is_player_entry, load_roster
        player_entry_check = is_player_entry
        rosters.append(load_roster())
        try:
            word_handles = frozenset(str(name).lower() for name in HANDLES_THAT_ARE_WORDS)
        except Exception:  # noqa: BLE001 - ambiguity failure must fail closed
            word_handles = None
    except Exception:  # noqa: BLE001 - ranking must not depend on the roster
        pass
    try:
        bundled = Path(__file__).parent / "hermes_images" / "assets" / "roster.json"
        rosters.append(json.loads(bundled.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001 - ranking must not depend on the roster
        pass

    def field(record: object, key: str, default: object) -> object:
        try:
            if isinstance(record, dict):
                return record.get(key, default)
            return getattr(record, key, default)
        except Exception:  # noqa: BLE001 - malformed optional config is skipped
            return default

    names: set[str] = set()
    ambiguous: set[str] = set()
    unambiguous: set[str] = set()

    def add_name(
        value: object,
        minimum: int = 2,
        *,
        alias: bool = False,
        player_handle: bool = False,
        team_form: bool = False,
    ) -> None:
        if not isinstance(value, str) or len(value.strip()) < minimum:
            return
        raw = value.strip()
        normalized = raw.lower()
        names.add(normalized)
        form_tokens = re.findall(r"[^\W_]+", raw, re.UNICODE)
        distinctive_alias_style = any(
            len(token) >= 2
            and (
                token.isupper()
                or (
                    not token.islower()
                    and not token.istitle()
                    and not token.isupper()
                )
            )
            for token in form_tokens
        )
        requires_context = player_handle and (
            word_handles is None
            or normalized in word_handles
            or (raw.isalpha() and (raw.islower() or raw.istitle()))
        )
        requires_context = requires_context or alias and (
            word_handles is None
            or normalized in word_handles
            or (raw.isalpha() and raw.islower())
        )
        requires_context = requires_context or (
            team_form
            and (
                normalized in _AMBIGUOUS_TEAM_FORMS
                or (
                    alias
                    and not distinctive_alias_style
                    and bool(
                        re.fullmatch(
                            r"[^\W\d_]+(?:[\s'-]+[^\W\d_]+)*",
                            raw,
                            re.UNICODE,
                        )
                    )
                )
            )
        )
        if requires_context and normalized not in unambiguous:
            ambiguous.add(normalized)
        elif not requires_context:
            unambiguous.add(normalized)
            ambiguous.discard(normalized)

    def trusted_person(record: object) -> bool:
        if player_entry_check is None or not isinstance(record, dict):
            return False
        try:
            if not player_entry_check(record):
                return False
        except Exception:  # noqa: BLE001 - malformed optional config is skipped
            return False
        verified = field(record, "verified", None)
        if verified is True:
            return True
        source = field(record, "source", "")
        return (
            verified is None
            and field(record, "flag_verified", None) is True
            and isinstance(source, str)
            and bool(source.strip())
        )

    names: set[str] = set()
    for roster in rosters:
        people = field(roster, "people", None) or field(roster, "players", [])
        if isinstance(people, (list, tuple)):
            for person in people:
                if not trusted_person(person):
                    continue
                add_name(field(person, "handle", ""), minimum=3, player_handle=True)
                # A PRO'S REAL NAME IS HOW HIS FRIENDS REFER TO HIM.
                #
                # 28 October 2026. s0m spent an hour on the stream team falling apart and called FNS
                # "John" throughout — Whisper's rendering of Pujan. The catalog held handles and
                # aliases only, so every line naming him read as naming nobody, and the quote scored
                # as anonymous chatter. The full name is distinctive enough to trust outright.
                #
                # Bare FIRST names are not, and are deliberately NOT added here: the roster's real
                # names include Sean, Peter, Matthew, Jordan and Max, and promoting those to player
                # identities would have the desk find a pro in half the sentences on any stream. A
                # first name earns its place only as an explicit alias on its own player, where
                # somebody has looked at it.
                add_name(field(person, "real_name", ""), minimum=5)
                aliases = field(person, "aliases", [])
                if isinstance(aliases, (list, tuple, set)):
                    for alias in aliases:
                        add_name(alias, alias=True)
        teams = field(roster, "teams", {})
        if not isinstance(teams, dict):
            continue
        for code, team in teams.items():
            if field(team, "verified", None) is not True:
                continue
            add_name(code, team_form=True)
            add_name(field(team, "name", ""), minimum=3, team_form=True)
            aliases = field(team, "aliases", [])
            if isinstance(aliases, (list, tuple, set)):
                for alias in aliases:
                    add_name(alias, alias=True, team_form=True)
    if word_handles is None:
        raise RuntimeError("identity ambiguity metadata unavailable")
    return frozenset(names), frozenset(ambiguous)


@functools.lru_cache(maxsize=1)
def _known_names() -> frozenset[str]:
    """Every trusted player/team form configured or bundled, lowercased."""
    try:
        return _identity_catalog()[0]
    except Exception:  # noqa: BLE001 - optional identity data must fail closed
        return frozenset()


@functools.lru_cache(maxsize=1)
def _ambiguous_names() -> frozenset[str] | None:
    """Known forms that require clear competitive identity grammar."""
    try:
        return _identity_catalog()[1]
    except Exception:  # noqa: BLE001 - an incomplete catalog must fail closed
        return None


def _ambiguous_name_plays_like_subject(name: str, text: str) -> bool:
    """Accept a word-shaped identity only from its own clause and grammar."""
    identity = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.I)
    for clause in re.split(r"[.!?;]+", text):
        matches = tuple(identity.finditer(clause))
        if not matches:
            continue
        explicit_identity_styling = any(
            match.group(0).isupper()
            or any(
                len(token) >= 2 and token.isupper()
                for token in re.findall(r"[^\W_]+", match.group(0), re.UNICODE)
            )
            or any(
                not token.islower()
                and not token.istitle()
                and not token.isupper()
                for token in re.findall(r"[^\W_]+", match.group(0), re.UNICODE)
            )
            for match in matches
        )
        clause_without_identity = identity.sub(" ", clause)
        other_explicit_identity_signal = any(
            len(token) >= 2 and (
                token.isupper()
                or (
                    not token.islower()
                    and not token.istitle()
                    and not token.isupper()
                )
            )
            for token in re.findall(
                r"[^\W_]+", clause_without_identity, re.UNICODE
            )
        )
        if re.search(
            rf"\b(?:my|your|his|her|its|our|their|the|a|an|this|that|these|"
            rf"those|every|each|some|any|no|new|next)\s+"
            rf"{re.escape(name)}\b",
            clause,
            re.I,
        ):
            continue
        subject = rf"(?<!\w){re.escape(name)}(?!\w)\s+"
        shot_subject = re.search(
            subject
            + rf"(?:(?:is|was|has|had|have|been|being|keeps?|can|could|will|would|"
            + rf"always|never|often|usually|still|consistently|repeatedly)\s+){{0,4}}"
            + rf"(?:{_SHOT_ACTION_WORD})\b",
            clause,
            re.I,
        )
        if shot_subject and S0M_SHOT_ACTION.search(clause):
            return True
        compared_on_competitive_stats = re.search(
            r"\b(?:matches?|maps?|rounds?|kills?|assists?|deaths?|first\s+bloods?|"
            r"duels?|ACS|K/?D|headshots?)\b",
            clause,
            re.I,
        ) and re.search(
            rf"\b(?:than|versus|vs\.?)\s+{re.escape(name)}(?!\w)",
            clause,
            re.I,
        )
        if compared_on_competitive_stats:
            return True
        competitive_context = bool(
            PRO_SCENE_TOPIC.search(clause)
            or NAMED_MAP.search(clause)
            or re.search(
                r"\b(?:maps?|match(?:es)?|series|rounds?|players?|teams?|"
                r"duelists?|initiators?|controllers?|sentinels?|IGLs?)\b|"
                r"\b\d{1,2}\s*[-:]\s*\d{1,2}\b",
                clause,
                re.I,
            )
        )
        competitive_subject = re.search(
            subject
            + r"(?:(?:has|had|have|is|was|are|were|will|would|can|could)\s+){0,2}"
            + r"(?:beat|beats|beaten|defeat(?:ed|s)?|win(?:s|ning)?|won|"
            + r"lose(?:s)?|lost|qualif(?:y|ies|ied)|eliminat(?:e|es|ed)|"
            + r"sign(?:s|ed)?|drop(?:s|ped)?|bench(?:es|ed)?|release(?:s|d)?|"
            + r"acquire(?:s|d)?|pick(?:s|ed)?\s+up|play(?:s|ed|ing)?|"
            + r"face(?:s|d)?|sweep(?:s|ing)?|swept|upset(?:s|ting)?)\b",
            clause,
            re.I,
        )
        if competitive_context and competitive_subject:
            return True
        object_identity = re.search(
            rf"\b(?:than|versus|vs\.?|against|with)\s+(?:team\s+)?"
            rf"{re.escape(name)}(?!\w)",
            clause,
            re.I,
        )
        if object_identity and (
            explicit_identity_styling
            or other_explicit_identity_signal
            or competitive_context
            or re.search(r"\b(?:practi\w*|scrim\w*|play\w*)\b", clause, re.I)
        ):
            return True
        evaluative_subject = bool(
            re.search(
                subject
                + r"(?:(?:is|was|has|had|been|remains?|always|still)\s+){0,5}"
                + r"(?:the\s+)?(?:better|worse|best|worst|top|underrated|overrated|washed)\b",
                clause,
                re.I,
            )
        )
        universal_comparison = bool(
            re.search(
                r"\bthan\s+(?:everyone|everybody|anyone|all\s+(?:others|teams?))\b",
                clause,
                re.I,
            )
        )
        if evaluative_subject and (
            competitive_context
            or (explicit_identity_styling and universal_comparison)
        ):
            return True
    return False


def names_someone(text: str) -> bool:
    """True when the quote names a real player or team from the roster.

    Handles that are also ordinary English words require unmistakable subject
    grammar, so ``leaf missed every shot`` can identify the player while ``turn
    over a new leaf`` cannot. editorial.py derives the ambiguous set from the
    system dictionary rather than duplicating it here.
    """
    known = _known_names()
    if not known:
        return False
    body = text.lower()
    ambiguous = _ambiguous_names()
    if ambiguous is None:
        return False
    return any(
        (
            name not in ambiguous
            or _ambiguous_name_plays_like_subject(name, text)
        )
        and re.search(
            rf"(?<!\w){re.escape(name)}(?!\w)",
            body,
            re.I,
        )
        for name in known
    )


def evidence_multiplier(text: str, lead_in: str = "") -> float:
    """How checkable and editorially useful this accepted quote is.

    A card that names a player and makes a comparison is the one he called a
    perfect quote. A card that gestures at a feeling is the one he rejected
    for having "no info". The month audit adds small structural nudges without
    bypassing any eligibility gate.
    """
    factor = month_audit_multiplier(text, lead_in)
    if editor_approved(text):
        # A human verdict outranks every heuristic below it.
        factor *= EDITOR_APPROVED_BONUS
    if names_someone(text):
        factor *= NAMED_SUBJECT_BONUS
    if CARRIES_A_NUMBER.search(text):
        factor *= NUMBER_BONUS
    if COMPARES.search(text):
        factor *= COMPARISON_BONUS
    return factor


def final_priority_multiplier(streamer: str, text: str, lead_in: str = "") -> float:
    """Modest post-gate preference for FNS, circuit discussion, and verdicts over coaching.

    Modest everywhere except news. Every card in the deck of 28 October scored between 0.78 and 1.25,
    so the 1.05 and 1.10 below cannot lift a scoop above a tidy coaching card — which is how five
    extracted quotes about s0m's stream team collapsing lost their slots to him mumbling through a
    Hush round. The news term is the one factor here big enough to decide an order.
    """
    factor = FNS_PRIORITY_BONUS if streamer.lower() in {"gofns", "fns"} else 1.0
    if PRO_SCENE_TOPIC.search(text or ""):
        factor *= PRO_SCENE_PRIORITY_BONUS
    factor *= newsbeat.multiplier(text or "", lead_in, names_someone=names_someone)
    return factor * topic_multiplier(text or "", lead_in)


def _s0m_clauses(text: str) -> tuple[str, ...]:
    """Split independently rejectable thoughts without severing causal analysis."""
    return tuple(
        clause.strip()
        for clause in re.split(
            r"(?:[.!?;]+|,\s*(?:and|but|then|right\s+after\s+that)\s+|"
            r"\b(?:but|however)\b)",
            text,
            flags=re.I,
        )
        if clause.strip()
    )


def _s0m_starts_independent_subject(text: str) -> bool:
    """True when a conjunction introduces a fresh speaker/player/team subject."""
    fragment = re.sub(
        r"^\s*(?:(?:somehow\s+)?then|right\s+after\s+that|today\s+in\s+ranked|in\s+ranked)\s+",
        "",
        text,
        flags=re.I,
    ).lstrip()
    if re.match(r"^(?:I|we|he|she|they|you)\b", fragment, re.I):
        return True
    return any(
        re.match(rf"{re.escape(name)}(?!\w)", fragment, re.I)
        for name in sorted(_known_names(), key=len, reverse=True)
    )


def _s0m_independent_clauses(text: str) -> tuple[str, ...]:
    """Split only conjunctions that introduce a fresh explicit subject."""
    result: list[str] = []
    for clause in _s0m_clauses(text):
        cursor = 0
        for conjunction in re.finditer(r"\band\b", clause, re.I):
            after = clause[conjunction.end():]
            if not _s0m_starts_independent_subject(after):
                continue
            before = clause[cursor:conjunction.start()].strip()
            if before:
                result.append(before)
            cursor = conjunction.end()
        tail = clause[cursor:].strip()
        if tail:
            result.append(tail)
    return tuple(result)


def _s0m_practice_clauses(text: str) -> tuple[str, ...]:
    """Split independent practice thoughts without breaking shared subjects."""
    result: list[str] = []
    for clause in _s0m_clauses(text):
        cursor = 0
        for conjunction in re.finditer(r"\band\b", clause, re.I):
            before = clause[cursor:conjunction.start()].strip()
            after = clause[conjunction.end():]
            if not (S0M_PRACTICE.search(before) and S0M_PRACTICE.search(after)):
                continue
            result.append(before)
            cursor = conjunction.end()
        tail = clause[cursor:].strip()
        if tail:
            result.append(tail)
    return tuple(result)



def _s0m_action_clauses(text: str) -> tuple[str, ...]:
    """Also isolate a fresh shot action introduced by a bare conjunction."""
    result: list[str] = []
    shot_after_and = re.compile(
        rf"\s+(?:[A-Za-z0-9'_-]+\s+){{0,4}}(?:{_SHOT_ACTION_WORD})\b",
        re.I,
    )
    shot_word = re.compile(rf"^(?:{_SHOT_ACTION_WORD})$", re.I)
    for clause in _s0m_clauses(text):
        cursor = 0
        for conjunction in re.finditer(r"\band\b", clause, re.I):
            before = clause[cursor:conjunction.start()].strip()
            after = clause[conjunction.end():]
            if not shot_after_and.match(after):
                continue
            if (
                S0M_SHOT_ACTION.search(before)
                and S0M_AGGREGATE_SHOT_SIGNAL.search(before)
                and S0M_SHOT_ACTION.search(after)
                and S0M_AGGREGATE_SHOT_SIGNAL.search(after)
            ):
                continue
            previous = re.search(r"([A-Za-z]+)\W*$", before)
            if previous and shot_word.match(previous.group(1)):
                continue
            if before:
                result.append(before)
            cursor = conjunction.end()
        tail = clause[cursor:].strip()
        if tail:
            result.append(tail)
    return tuple(result)


def _s0m_practice_is_imperative(clause: str) -> bool:
    """Recognize commands, including a roster-named direct addressee."""
    if S0M_PRACTICE_IMPERATIVE.search(clause):
        return True
    direct_address = re.match(
        r"^\s*(?P<addressee>[^,.;!?]{1,80}),\s*(?P<command>.+)$",
        clause,
    )
    return bool(
        direct_address
        and names_someone(direct_address.group("addressee"))
        and re.match(
            rf"(?:{_PRACTICE_COMMAND})\b",
            direct_address.group("command"),
            re.I,
        )
    )


def _s0m_durable_practice_recommendation(clause: str) -> bool:
    """Keep a named pro-to-team recommendation only when its reason is analytical."""
    practice = S0M_PRACTICE.search(clause)
    if not practice or not _s0m_practice_is_imperative(clause):
        return False
    after_practice = clause[practice.end():]
    target_match = re.search(
        r"\bwith\b(?P<target>.*?)(?=\bbecause\b|$)", after_practice, re.I,
    )
    reason_match = re.search(r"\bbecause\b(?P<reason>.+)$", after_practice, re.I)
    if not target_match or not reason_match:
        return False
    return (
        names_someone(clause[:practice.start()])
        and names_someone("with " + target_match.group("target"))
        and bool(S0M_DURABLE_GAME_STATE.search(reason_match.group("reason")))
        and bool(S0M_ANALYTICAL_STANCE.search(reason_match.group("reason")))
    )


def _s0m_substantive_practice(text: str) -> bool:
    """Require each practice thought to be durable named/group analysis."""
    practice_clauses = [
        clause for clause in _s0m_practice_clauses(text) if S0M_PRACTICE.search(clause)
    ]
    if not practice_clauses:
        return False
    for clause in practice_clauses:
        if _s0m_practice_is_imperative(clause):
            if _s0m_durable_practice_recommendation(clause):
                continue
            return False
        has_named_subject = names_someone(clause)
        has_subject = bool(S0M_PRACTICE_GROUP.search(clause)) or has_named_subject
        has_assessment = bool(S0M_PRACTICE_ASSESSMENT.search(clause))
        has_named_pro_history = (
            has_named_subject
            and bool(S0M_PRO_SCENE.search(clause))
            and bool(S0M_RECURRING_PRACTICE.search(clause))
        )
        if not (
            S0M_DURABLE_PRACTICE_CONTEXT.search(clause)
            and has_subject
            and (has_assessment or has_named_pro_history)
        ):
            return False
    return True


def _s0m_durable_shot_assessment(clause: str) -> bool:
    """Distinguish aggregate pro performance analysis from a live shot reaction."""
    if S0M_SHOT_DIRECTIVE.search(clause):
        return False
    if S0M_PRO_CAREER.search(clause):
        return bool(
            S0M_PRO_SCENE.search(clause)
            and S0M_CAREER_SHOT_LINK.search(clause)
        )
    return (
        bool(S0M_AGGREGATE_SHOT_SIGNAL.search(clause))
        and (
            bool(S0M_PRO_SCENE.search(clause))
            or (
                names_someone(clause)
                and (
                    bool(S0M_ANALYTICAL_STANCE.search(clause))
                    or bool(S0M_AGGREGATE_SHOT_SIGNAL.search(clause))
                )
            )
        )
        and (bool(S0M_PRACTICE_GROUP.search(clause)) or names_someone(clause))
    )


def _s0m_has_transient_action(text: str) -> bool:
    """Reject any transient action clause before considering positive signals."""
    for clause in _s0m_action_clauses(text):
        if S0M_CAUSED_MISS.search(clause) or S0M_DEICTIC_ACTION.search(clause):
            return True
        if S0M_SHOT_ACTION.search(clause) and not _s0m_durable_shot_assessment(clause):
            return True
    return False


def _s0m_single_clause_rejection(body: str) -> str:
    """Judge one independent s0m thought without borrowing another's signals."""
    has_practice = bool(S0M_PRACTICE.search(body))
    if has_practice and not _s0m_substantive_practice(body):
        if any(
            _s0m_practice_is_imperative(clause)
            for clause in _s0m_practice_clauses(body)
            if S0M_PRACTICE.search(clause)
        ):
            return "s0m ranked stream: routine practice advice"
        return "s0m ranked stream: generic practice chatter"
    if _s0m_has_transient_action(body):
        return "s0m ranked stream: transient shot reaction"
    if any(
        S0M_SHOT_ACTION.search(clause) and _s0m_durable_shot_assessment(clause)
        for clause in _s0m_action_clauses(body)
    ):
        return ""
    if has_practice:
        return ""
    if S0M_PRO_CAREER.search(body):
        return ""
    if S0M_PRO_SCENE.search(body):
        return ""
    if ((S0M_DURABLE_GAME_STATE.search(body) or S0M_NAMED_AGENT.search(body))
            and S0M_ANALYTICAL_STANCE.search(body)):
        return ""
    if names_someone(body) and NAMED_PRO_STANCE.search(body):
        return ""
    return "s0m ranked stream: not competitive or durable game-state analysis"


def s0m_ranked_rejection(streamer: str, text: str) -> str:
    """Why a s0m ranked card is outside the configured editorial brief."""
    if streamer.lower() not in {"s0m", "s0mcs"}:
        return ""
    clauses = _s0m_independent_clauses(text or "")
    if not clauses:
        return "s0m ranked stream: not competitive or durable game-state analysis"
    for clause in clauses:
        rejection = _s0m_single_clause_rejection(clause)
        if rejection:
            return rejection
    return ""


def collection_score(quote: dict, evidence: float, streamer: str = "") -> float:
    """Base score without reviving zero or applying shelf weight twice.

    Normal pipeline batches already contain shelf-weighted `_rank`. Legacy or
    manually assembled batches do not, so only those receive the fallback
    shelf weight here.
    """
    if "_rank" not in quote:
        rank = SHELF_WEIGHT.get(quote.get("shelfLife", "days"), 1.0)
    else:
        try:
            rank = float(quote["_rank"])
        except (TypeError, ValueError):
            rank = 0.0
        if not math.isfinite(rank):
            rank = 0.0
        rank = max(0.0, rank)
    score = rank * evidence
    if score <= 0:
        return 0.0
    return round(score, 4)


POSTABLE_LIMIT = 700


# A SAME-DAY TOP-UP REBUILDS A DECK THAT HAS ALREADY GONE OUT (nightly.top_up, 20 Dec 2026).
#
# The desk marks the cards George has used by their id, so every card on the published deck has to
# come back unchanged. The dedupe below keeps the stronger of two copies, and a newer batch can carry
# a stronger copy of a published card: an afternoon read of a Twitch stream repeats the YouTube clip
# of that stream which made the morning deck. VQD_DECK_KEEP_IDS names a JSON list of the published
# card ids. Those cards go through the dedupe first, so they keep whatever they share with a newer
# card and the newer copy is the one dropped. Only the dedupe sees this order: apply_final_priority
# sorts the deck again afterwards. Unset (every deck but a top-up), nothing changes.
def keep_card_ids() -> set[str]:
    path = os.environ.get("VQD_DECK_KEEP_IDS", "")
    if not path:
        return set()
    try:
        return {str(item) for item in json.loads(Path(path).read_text(encoding="utf-8"))}
    except (OSError, ValueError, TypeError) as exc:
        print(f"  WARNING VQD_DECK_KEEP_IDS unreadable ({exc}); the published cards are not kept first",
              file=sys.stderr)
        return set()


def apply_final_priority(quotes: list[dict]) -> list[dict]:
    """Order only already-eligible, de-duped, posted-filtered, capped cards."""
    for quote in quotes:
        try:
            base = float(quote.get("_score", 0.0))
        except (TypeError, ValueError):
            base = 0.0
        if not math.isfinite(base) or base <= 0:
            quote["_score"] = 0.0
            continue
        factor = final_priority_multiplier(
            quote.get("_streamer", ""), quote.get("verbatimQuote") or "",
            quote.get("leadIn") or "")
        quote["_score"] = round(base * factor, 4)
    # POSTABILITY IS THE FIRST SORT KEY, AND DELIBERATELY NOT A MULTIPLIER.
    #
    # `final_priority_multiplier` above records that every card on the deck of
    # 28 October scored between 0.78 and 1.25 and that only the news term is
    # big enough to decide an order. Measured across the archive the band is
    # p10 0.653 to p90 1.535, so a multiplier small enough to be honest cannot
    # move an over-limit card, and one large enough to move it would also sink
    # a scoop below a tidy coaching card. A sort key does not touch `_score` at
    # all: the news term keeps its full authority INSIDE each bucket.
    #
    # Measured on the 285 cards of the 46 archived batches: unpostable cards
    # carry a mean `_score` of 1.2112 against 1.0687 for postable ones, so the
    # order George reads today prefers the cards he cannot post by 13%.
    #
    # This does not shorten, drop or reword anything. Every card still ships;
    # the over-limit ones become a contiguous block at the end carrying the
    # note they already had, instead of being scattered through the live ones.
    # Nothing is written onto the card: the length is recomputed here rather
    # than stamped on, because a key persisted into the batch files that no
    # reader ever reads is how the `_warnings` field came to be set and never
    # displayed.
    # 14 Nov 2026: the bar is no longer 280. @PolymarketVAL is Blue-verified and
    # posts long: 38 of George's 44 quote posts (2-13 Nov) ran over 280, his
    # longest 691, and the 280 key pushed 25 of his 41 picks into the bottom
    # block. Only a card longer than anything he has posted sinks now.
    def _unpostable(item: dict) -> bool:
        draft = item.get("tweetDraft") or ""
        return weighted_tweet_length(draft) > POSTABLE_LIMIT

    quotes.sort(key=lambda item: (_unpostable(item), -item.get("_score", 0.0)))
    return quotes

# Words that carry no meaning for comparing two quotes.
STOPWORDS = {
    "the", "a", "an", "and", "but", "or", "so", "that", "this", "is", "are",
    "was", "were", "be", "been", "it", "its", "of", "to", "in", "on", "at",
    "for", "with", "as", "by", "from", "they", "them", "their", "he", "she",
    "his", "her", "i", "you", "we", "us", "my", "me", "like", "just", "think",
    "know", "really", "very", "yeah", "bro", "actually", "some", "not",
}


def _parse_audit_report(
    report_path: Path,
    returncode: int,
    expected_sha256: str,
    expected_count: int,
    expected_transcript_manifest: str | None = None,
) -> set[int] | None:
    """Return failed indices only for a complete report bound to this snapshot."""
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if (
        report.get("version") != 1
        or report.get("inputSha256") != expected_sha256
        or report.get("quoteCount") != expected_count
        or report.get("checked") != expected_count
        or (
            expected_transcript_manifest is not None
            and report.get("transcriptManifestSha256")
            != expected_transcript_manifest
        )
        or type(report.get("failureCount")) is not int
        or not isinstance(report.get("results"), list)
    ):
        return None

    statuses: dict[int, bool] = {}
    for result in report["results"]:
        if not isinstance(result, dict):
            return None
        index = result.get("index")
        passed = result.get("passed")
        if type(index) is not int or type(passed) is not bool or index in statuses:
            return None
        statuses[index] = passed
    if set(statuses) != set(range(1, expected_count + 1)):
        return None

    failed = {index for index, passed in statuses.items() if not passed}
    if report["failureCount"] != len(failed):
        return None
    if returncode != (1 if failed else 0):
        return None
    return failed


def _audited_payload(
    path: Path,
    *,
    transcripts: tuple[Path, ...] = (),
) -> tuple[dict, set[int], bytes] | None:
    """Audit one immutable byte snapshot and return its data and exact bytes."""
    try:
        payload = path.read_bytes()
        data = json.loads(payload)
        quotes = data["quotes"]
        if not isinstance(data, dict) or not isinstance(quotes, list):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None

    digest = hashlib.sha256(payload).hexdigest()
    try:
        transcript_payloads = [Path(path).read_bytes() for path in transcripts]
    except OSError:
        return None
    transcript_manifest = (
        transcript_manifest_sha256(transcript_payloads)
        if transcript_payloads else None
    )
    with tempfile.TemporaryDirectory(prefix="vqd-audit-") as temporary:
        temporary_dir = Path(temporary)
        snapshot = temporary_dir / "batch.json"
        report = temporary_dir / "report.json"
        snapshot.write_bytes(payload)
        transcript_dir = temporary_dir / "transcripts"
        transcript_dir.mkdir()
        transcript_snapshots = []
        for index, transcript_payload in enumerate(transcript_payloads):
            transcript_snapshot = transcript_dir / f"{index:04d}.json"
            transcript_snapshot.write_bytes(transcript_payload)
            transcript_snapshots.append(transcript_snapshot)
        command = [
            sys.executable,
            str(Path(__file__).with_name("audit.py")),
            str(snapshot),
            "--report-json",
            str(report),
        ]
        if transcript_snapshots:
            command.extend([
                "--transcripts", *[str(item) for item in transcript_snapshots]])
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=600,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        failed = _parse_audit_report(
            report,
            proc.returncode,
            digest,
            len(quotes),
            transcript_manifest,
        )
        if failed is None:
            return None
    return data, failed, payload


def _audited_batch(path: Path) -> tuple[dict, set[int]] | None:
    """Audit one immutable byte snapshot and return that same parsed snapshot."""
    audited = _audited_payload(path)
    if audited is None:
        return None
    data, failed, _payload = audited
    return data, failed


def audit_passes(path: Path) -> bool:
    """True only when a complete word-for-word audit accepts the batch."""
    audited = _audited_batch(path)
    return audited is not None and audited[1] == set()


def failing_quotes(path: Path) -> set[int] | None:
    """1-based rejected indices, or None when a complete audit is unavailable."""
    audited = _audited_batch(path)
    return None if audited is None else audited[1]


def fingerprint(text: str) -> frozenset[str]:
    """The meaningful words of a quote, for near-duplicate detection."""
    words = re.findall(r"[a-z0-9']+", text.lower())
    return frozenset(w for w in words if w not in STOPWORDS and len(w) > 2)


def duplicate_owner(
    candidate: frozenset[str],
    seen: list[tuple[frozenset[str], str]],
    threshold: float,
) -> str | None:
    """The card already carrying this take, or None.

    Co-streamers watch the same match and reach the same conclusion minutes
    apart: johnqt and Zellsis both said a player who has been negative for
    twenty games goes plus twenty against them. Different words, same card.
    Exact-match dedup never caught it; overlap on meaningful words does.

    Short quotes are exempt — with four meaningful words a high overlap is
    coincidence, not repetition.
    """
    if len(candidate) < 5:
        return None
    for other, owner in seen:
        if len(other) < 5:
            continue
        overlap = len(candidate & other) / len(candidate | other)
        if overlap >= threshold:
            return owner
    return None


def phrase_shingles(text: str, size: int = 8) -> frozenset[tuple[str, ...]]:
    """Contiguous phrases long enough to represent a repeated claim."""
    words = re.findall(r"[a-z0-9']+", text.lower())
    if len(words) < size:
        return frozenset()
    return frozenset(
        tuple(words[index:index + size])
        for index in range(len(words) - size + 1)
    )


def shared_phrase_owner(
    candidate: str,
    seen: list[tuple[str, str]],
    size: int = 8,
) -> str | None:
    """Owner of a repeated contiguous phrase, or None.

    Set overlap catches paraphrases; this catches the inverse failure where two
    quotes share a complete sentence then diverge. Requiring eight consecutive
    words avoids merging distinct takes that merely share an agent/map vocabulary.
    """
    phrases = phrase_shingles(candidate, size)
    if not phrases:
        return None
    for other, owner in seen:
        if phrases & phrase_shingles(other, size):
            return owner
    return None


# ---------------------------------------------------------------------------
# 15 October 2026. Six of twelve cards, two complaints.
#
# George's deck that morning had johnqt calling the new agent bad four times
# ("This agent is so shit", "playing this Agent ... is like questionable",
# "Who actually made this Agent", "This Agent actually makes me so angry") and
# Subroza saying his ranked lobbies were unwinnable twice ("I have the hardest
# Valorant games of all time", "Just pick your poison brother").
#
# duplicate_owner cannot see that, and no threshold will teach it. Measured on
# the three real batches of that night, the strongest same-speaker word overlap
# inside the agent cluster is 0.200 (shared meaningful words: "agent", "bad")
# against a 0.5 threshold, and the Subroza pair is 0.061 ("every", "game").
# Coming down far enough to catch 0.200 would first merge Subroza's anti-cheat
# card with his Radiant card at 0.122, and those are two different takes. The
# words are not the signal here. The SUBJECT is.
#
# So this gate asks two questions of the speaker's own words and drops only
# when both answer yes:
#
#   SUBJECT  does the quote point at the same thing — a named agent, gun or
#            map, the agent he is playing, the ranked ladder, the map pool,
#            anti-cheat, the servers, eco rounds?
#   VERDICT  does it say the same KIND of thing about it — it is bad, it is
#            overpowered, it is underpowered, it is boring, it is unwinnable,
#            it is the best?
#
# Subject alone is not enough, and that is the whole difficulty. Subroza's
# "ranked is boring, I want to go watch Reels" and his "ranked is the hardest
# it has ever been" are both about ranked and they are two different cards. A
# subject-only version of this was tried first and cut that pair as well: on
# this deck it was 3 right and 2 wrong.
#
# Per speaker, never across speakers. Two streamers both calling the new agent
# bad is a story about the agent; one streamer saying it four times is one card.
#
# MEASURED on every VOD batch in the state bucket — 247 files, the 195 of them
# that produced a card, 2530 quotes. Each batch is judged on its own because a
# deck only ever sees one VOD per speaker. 5 cards dropped, 0.2% of the pool,
# and judged one by one all 5 are the same take as the card that kept the slot:
# the four on this deck plus ardiis predicting the post-Neon-nerf meta twice in
# one stream. 50 other same-speaker same-subject pairs were left alone, and a
# read of 14 of them found no repeat among them. Not one of the 5 drops was
# within reach of the word-overlap gate; the highest overlap was 0.200.
#
# This is NOT the overlap gate that was swept and rejected on 11 October. That
# one judged words the picker had ADDED to a quote and was wrong 81% of the
# time. This one never touches a quote's text. It decides which of two
# finished, audited cards keeps the slot, and it reports the one it dropped.

# A specific name beats a generic one: "Skye is the most broken agent in the
# game" is about Skye, not about agents. SUBJECTS is searched in order and the
# first hit wins, so the named-thing patterns come first.
#
# (?![\w']) is load-bearing. Without it the first run read johnqt's "I'm
# surprised they Haven't buffed him at all" as the map Haven and the card
# escaped the gate.
_SUBJECT_END = r"(?![\w'])"
# Built from agents.py, which exists because this list had been written out
# four times and each copy went stale on its own. This was the FIFTH and it was
# missed: it still lacked Hush, who shipped on 18 October 2026, so every card
# about the newest agent fell through the subject gate with no symptom.
# AGENT_NAME.search("Hush is the most broken agent in the game") was False while
# the same sentence about Gekko or Waylay was True.
#
# ("sky",) is the one spelling this file needs that agents.py does not carry:
# the transcriber writes Skye as "Sky". It is passed as `extra` rather than
# added to AGENT_VARIANTS, because the variants are spellings a PERSON writes
# and this one is a mishearing.
AGENT_NAME = re.compile(
    r"\b(?:" + _agent_alternation(("sky",)) + r")" + _SUBJECT_END,
    re.I,
)
GUN_NAME = re.compile(
    r"\b(?:Vandal|Phantom|Operator|Odin|Ares|Judge|Bucky|Sheriff|Ghost|"
    r"Frenzy|Classic|Shorty|Marshal|Outlaw|Guardian|Bulldog|Spectre|Stinger)"
    + _SUBJECT_END,
    re.I,
)
SUBJECT_MAP_NAME = re.compile(NAMED_MAP.pattern + _SUBJECT_END, re.I)
MAP_POOL_TOPIC = re.compile(
    r"\b(?:map pool|map rotation|map change|map pull|every map)\b", re.I)
# "my games" and "these games" are how a streamer says "the lobbies I am
# getting": Subroza's card reads "I have the hardest Valorant games of all
# time" and never says the word ranked.
RANKED_LADDER_TOPIC = re.compile(
    r"\b(?:ranked|radiant|immortal|ascendant|matchmaking|mmr|elo|lobby|"
    r"lobbies|derank\w*|rank up|climb(?:ing)?)\b"
    r"|\b(?:my|these|those|the)\s+(?:valorant\s+)?(?:games|lobbies|matches)\b"
    r"|\bvalorant games\b",
    re.I,
)
ANTICHEAT_TOPIC = re.compile(
    r"\b(?:anti-?cheat|cheater\w*|cheating|hacker\w*|vanguard)\b", re.I)
SERVER_TOPIC = re.compile(
    r"\b(?:servers?|ping|packet loss|lag(?:gy|ging)?|tick rate)\b", re.I)
ECO_TOPIC = re.compile(
    r"\b(?:ecos?|eco rounds?|save rounds?|force buy)\b", re.I)
# Last in the list: any card that named an actual agent already matched above,
# so reaching this means "the agent", "this character" — the one he is playing.
AGENT_TOPIC = re.compile(r"\b(?:agents?|characters?)\b", re.I)

# (key, pattern, names_the_thing). When the pattern names the thing, the match
# itself goes into the key, so "agent:jett" and "agent:skye" stay apart while
# every unnamed "this agent" lands on the same "agent".
SUBJECTS: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("map", SUBJECT_MAP_NAME, True),
    ("agent", AGENT_NAME, True),
    ("gun", GUN_NAME, True),
    ("map-pool", MAP_POOL_TOPIC, False),
    ("anticheat", ANTICHEAT_TOPIC, False),
    ("servers", SERVER_TOPIC, False),
    ("eco", ECO_TOPIC, False),
    ("ranked-ladder", RANKED_LADDER_TOPIC, False),
    ("agent", AGENT_TOPIC, False),
)
# Whisper writes both. Two cards about the same agent must land on one key.
SUBJECT_ALIAS = {"sky": "skye", "kayo": "kay/o"}

# Bare "shit" is ambient in a Twitch VOD — Subroza's anti-cheat card alone has
# "that shit" twice — so it counts as a verdict only in predicate position,
# where it is the thing being said about the subject.
_VERDICT_PREDICATE = (
    r"(?:is|are|was|were|'s|'re|so|looks?|feels?|plays?|seems?|becomes?)"
    r"\s+(?:so\s+|really\s+|actually\s+|just\s+|fucking\s+|genuinely\s+|"
    r"pretty\s+|kinda\s+|like\s+|that\s+)*"
)
VERDICT_BAD = re.compile(
    r"\b(?:bad|awful|terrible|worst|garbage|trash|useless|horrible|dogshit|"
    r"questionable|unplayable|ruined|dog ?water)\b"
    r"|\b(?:I|we|everyone)\s+(?:fucking\s+|just\s+|really\s+)*hate\b"
    r"|\b" + _VERDICT_PREDICATE + r"shit\b"
    r"|\bfucked\s+(?:it\s+)?up\b"
    r"|\bmakes?\s+me\s+(?:so\s+)?(?:angry|mad)\b",
    re.I,
)
VERDICT_OVERPOWERED = re.compile(
    r"\b(?:broken|busted|overpowered|over ?powered|too strong|too good|"
    r"needs? a nerf|nerf(?:ed|s|ing)?)\b",
    re.I,
)
VERDICT_UNDERPOWERED = re.compile(
    r"\b(?:underpowered|too weak|needs? a buff|buff(?:ed|s|ing)?)\b", re.I)
VERDICT_BORING = re.compile(
    r"\b(?:boring|stale|snoozefest|nothing happens|walk around)\b", re.I)
VERDICT_UNWINNABLE = re.compile(
    r"\b(?:hardest|impossible|unwinnable|legendary mode|pick your poison|"
    r"rigged|cursed|no chance)\b|\bcan'?no?t win\b",
    re.I,
)
VERDICT_BEST = re.compile(
    r"\b(?:most fun|goated|favou?rite)\b"
    r"|\bbest\s+(?:\w+\s+)?(?:agent|gun|weapon|map|duelist|controller|"
    r"sentinel|in the game)\b",
    re.I,
)

VERDICTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("overpowered", VERDICT_OVERPOWERED),
    ("unwinnable", VERDICT_UNWINNABLE),
    ("boring", VERDICT_BORING),
    ("underpowered", VERDICT_UNDERPOWERED),
    ("bad", VERDICT_BAD),
    ("best", VERDICT_BEST),
)

# A verdict word inside a denial is the opposite verdict. sliggytv's "I don't
# think their map pool's that bad" was read as a map-pool complaint and merged
# with a card about an open group draw; it is a DEFENCE of T1's map pool.
_NEGATED_VERDICT = re.compile(
    r"\b(?:not|never|hardly|barely|isn'?t|aren'?t|wasn'?t|don'?t|doesn'?t|"
    r"didn'?t|no)\b(?:\s+\w+){0,3}\s*$",
    re.I,
)
# "I don't think X is bad" puts the denial five or six words from the verdict,
# past the window above. Kept separate rather than widening that window,
# because widening it to reach this also swallowed johnqt's "when I don't even
# want to play the game is like questionable", where the denial is on "want".
_DENIED_OPINION = re.compile(
    r"\b(?:I|we)\s+(?:really\s+|honestly\s+)?(?:do\s?n'?t|do not)\s+"
    r"(?:think|feel|reckon)\b[^.?!]*$",
    re.I,
)
# ardiis saying "I think I'm bad to my viewers bro" while a top 50 Radiant game
# plays is a verdict on himself, not on the ladder. It was merged with his
# separate card about ranked paranoia over high pings before this.
_SELF_ASSESSMENT = re.compile(
    r"\b(?:I'?m|I am|I was|I look(?:ed)?|I play(?:ed)?|I feel)\b"
    r"(?:\s+(?:so|really|actually|just|pretty|kinda|fucking|genuinely))*\s*$",
    re.I,
)


def _verdict_is_stated(pattern: re.Pattern[str], quote: str) -> bool:
    """True when the quote states this verdict about something other than itself."""
    for hit in pattern.finditer(quote):
        before = quote[: hit.start()]
        if (_NEGATED_VERDICT.search(before) or _DENIED_OPINION.search(before)
                or _SELF_ASSESSMENT.search(before)):
            continue
        return True
    return False


def take_subject(quote: str) -> str:
    """What this card is about, as one key, or "" when nothing recognisable.

    Read from the QUOTE and never from the lead-in. The lead-in is the model's
    paraphrase, and the deck already refuses to let it into evidence scoring
    for the same reason: a lead-in reading "VCT Champions grand final
    historical fact from August" has sat on top of a quote about Clove. A card
    must not lose its slot over a sentence the speaker did not say.

    The cost is real and accepted. Subroza's "What happened to the game I love
    yeah it's just so bad" says nothing about ranked in the speaker's own
    words, so it survives next to his "this is the worst state Ranked has ever
    been" even though the two are one take. Erring toward more cards is the
    house rule.
    """
    for name, pattern, names_the_thing in SUBJECTS:
        hit = pattern.search(quote)
        if not hit:
            continue
        if names_the_thing:
            word = hit.group(0).lower()
            return f"{name}:{SUBJECT_ALIAS.get(word, word)}"
        return name
    return ""


def stated_verdicts(quote: str) -> frozenset[str]:
    """Which kinds of verdict this quote states about its subject."""
    return frozenset(
        name for name, pattern in VERDICTS
        if _verdict_is_stated(pattern, quote)
    )


def take_key(quote: str) -> tuple[str, frozenset[str]]:
    """The (subject, verdicts) pair that identifies this take.

    A card that names a real player or team is exempt, subject left empty. Two
    different criticisms of the same team share a subject and a register and
    are still two cards — "they're overheating individually" and "they play
    70% of the round well and 30% abysmally" are both PRX takes and the deck
    tests already defend them. curry's "NRG are unbelievably good on this map"
    and his "the veto here is just terrible" were merged on map:lotus before
    this exemption; they are a performance read and a veto read.
    """
    if names_someone(quote):
        return "", frozenset()
    return take_subject(quote), stated_verdicts(quote)


def same_take(first: tuple[str, frozenset[str]],
              second: tuple[str, frozenset[str]]) -> bool:
    """One card, said twice: same subject and at least one verdict in common."""
    subject, verdicts = first
    other_subject, other_verdicts = second
    if not subject or subject != other_subject:
        return False
    return bool(verdicts & other_verdicts)


def repeat_take_owner(
    candidate: tuple[str, frozenset[str]],
    streamer: str,
    seen: list[tuple[tuple[str, frozenset[str]], str]],
) -> str | None:
    """The card by this speaker already carrying this take, or None.

    Scoped to one speaker on purpose. Shaped like duplicate_owner and called
    from the same loop, which already runs in score order, so the survivor is
    the speaker's strongest version rather than whichever came first.
    """
    if not candidate[0] or not candidate[1]:
        return None
    for other, owner in seen:
        if owner != streamer:
            continue
        if same_take(other, candidate):
            return owner
    return None


def mark_cross_stream_shared_audio(
    collected: list[dict],
    owner: str,
    duplicate_streamer: str,
    duplicate_text: str,
) -> bool:
    """Voice-hold a retained card whose verbatim line occurs in another VOD."""
    if not owner or owner == duplicate_streamer:
        return False
    duplicate_key = duplicate_text.strip().lower()
    duplicate_phrases = phrase_shingles(duplicate_text)
    for card in reversed(collected):
        if card.get("_streamer") != owner:
            continue
        retained_text = (card.get("verbatimQuote") or "").strip()
        shared = retained_text.lower() == duplicate_key
        if not shared and duplicate_phrases:
            shared = bool(duplicate_phrases & phrase_shingles(retained_text))
        if not shared:
            continue
        card["voiceUnverified"] = True
        warning = (
            f"same words also appear in {duplicate_streamer}'s VOD; "
            "verify the speaker before attribution"
        )
        warnings = card.setdefault("_warnings", [])
        if warning not in warnings:
            warnings.append(warning)
        return True
    return False


# ---------------------------------------------------------------------------
# 28 November 2026. "a lot of random duplicates".
#
# The deck of 28 November had 163 cards and George called a lot of them
# duplicates. They were mostly one stretch of speech cut into two or three
# cards: Yay on Breach at 4:02:17, 4:02:46 and 4:02:56; Marved on player egos at
# 0:38:52 and 0:39:07; Sliggy on Demon1 at 0:00:49 and 0:01:05. Each card's
# "Next in the VOD" box then shows the following card's words, so he read the
# same sentences twice.
#
# Nothing else here can catch them. dedupe_matches drops overlapping spans only,
# stitch.py joins takes only within 8 seconds and 3 bridging words (longer
# bridges were measured to be a co-host), and the word, phrase and take gates
# compare wording. Two halves of one thought share almost no words: the 13
# pairs on that deck scored 0.04 to 0.24 word overlap against a 0.5 threshold.
# They became common on 25 November, when the per-VOD cap went from 40 to 120
# and the prompt stopped asking for only the two best quotes per window.
#
# So this gate asks where the quote sits in the VOD, not what it says. Two cards
# from the same batch whose spans overlap, or sit at most PASSAGE_GAP_SECONDS
# apart with at most PASSAGE_BRIDGE_WORDS transcript words between them, are one
# passage (passage_groups chains them), and only the strongest card of the
# passage keeps the slot. The loop runs in score order, so the survivor is the
# better-ranked cut. When it is the earlier one, the dropped words still show in
# its "Next in the VOD" box.
#
# MEASURED on 139 VOD batches (VOD ids from 2925000000, 1,815 quotes), first as
# pairs judged in rank order:
#
#   gap <= 8s,  bridge <= 10 words    52 dropped  2.9%
#   gap <= 15s, bridge <= 15 words    94 dropped  5.2%
#   gap <= 20s, bridge <= 25 words   142 dropped  7.8%   <- chosen
#   gap <= 30s, bridge <= 40 words   191 dropped 10.5%
#
# Grouped into passages at the chosen line, 158 dropped (8.7%).
#
# A read of 10 random drops from each band found the same passage in about 6,
# 7 and 8 of 10 up to 20s and 25 words, and about 3 of 10 in the 30s band. The
# 30s band is where a streamer moves to the next chat question, so it stays out.
# The cost is real: about a third of the drops are a separate take that
# happened to follow straight on. George asked for fewer duplicates on a deck
# that had grown from about 40 cards to 163, so that cost is accepted. Each
# drop is reported in full in the job log.
PASSAGE_GAP_SECONDS = 20.0
PASSAGE_BRIDGE_WORDS = 25


def transcript_spans(data: dict) -> list[tuple[float, float]]:
    """Every transcribed word in a batch as (start, end), each counted once.

    The stored segments are per chunk, and chunks overlap on purpose, so a word
    near a chunk boundary can appear twice. Rounded starts collapse the copies.
    """
    seen: set[float] = set()
    spans: list[tuple[float, float]] = []
    for segment in data.get("transcript_segments") or []:
        for word in segment.get("words") or []:
            try:
                start = float(word.get("start"))
                end = float(word.get("end"))
            except (TypeError, ValueError):
                continue
            key = round(start, 1)
            if key in seen:
                continue
            seen.add(key)
            spans.append((start, end))
    spans.sort()
    return spans


def _clock(seconds: object) -> str:
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return "?"
    return f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _quote_span(quote: dict) -> tuple[float, float] | None:
    try:
        start = float(quote.get("startSeconds"))
        end = float(quote.get("endSeconds"))
    except (TypeError, ValueError):
        return None
    if end <= start:
        return None
    return (start, end)


def bridge_words(words: list[tuple[float, float]], after: float, before: float) -> int:
    """Transcribed words wholly inside the gap between two cards."""
    return sum(1 for start, end in words if start >= after - 0.01 and end <= before + 0.01)


def same_passage(
    first: dict,
    second: dict,
    words: list[tuple[float, float]] | None,
    max_gap: float = PASSAGE_GAP_SECONDS,
    max_bridge: int = PASSAGE_BRIDGE_WORDS,
) -> tuple[float, int] | None:
    """(gap, bridge) when two cards from one batch are one stretch of speech.

    Without a transcript to count the bridge, only overlapping spans count.
    """
    a, b = _quote_span(first), _quote_span(second)
    if a is None or b is None:
        return None
    if b[0] < a[0]:
        a, b = b, a
    gap = b[0] - a[1]
    if gap > max_gap:
        return None
    if gap < 0:
        return (gap, 0)
    if not words:
        return None
    bridge = bridge_words(words, a[1], b[0])
    return (gap, bridge) if bridge <= max_bridge else None


def passage_groups(
    pool: list[dict],
    words_by_batch: dict[str, list[tuple[float, float]]],
) -> dict[int, tuple[str, int]]:
    """id(card) -> (batch, passage number), for every card that has a span.

    Walked in VOD order, a card joins the open passage when it is the same
    stretch of speech as ANY card already in it, so a run of cuts is one
    passage even when the two ends are far apart. Yay's Breach rant on
    28 November was cut at 4:02:17, 4:02:46 and 4:02:56: the third starts 27s
    after the first ends, past the line, but 5 words after the second.

    Grouping first and choosing second is what lets the loop keep the
    strongest card of the passage whichever position it holds. Measured on the
    same 139 batches: 1,514 cards alone, 131 pairs, 10 runs of three, one of
    four and one of five (zikz, 92s of one analysis), 158 cards dropped (8.7%).
    """
    by_batch: dict[str, list[dict]] = {}
    for card in pool:
        if _quote_span(card) is not None:
            by_batch.setdefault(card.get("_batch", ""), []).append(card)
    groups: dict[int, tuple[str, int]] = {}
    for batch, cards in by_batch.items():
        words = words_by_batch.get(batch)
        cards.sort(key=lambda c: float(c["startSeconds"]))
        number = 0
        current: list[dict] = []
        for card in cards:
            if current and any(same_passage(m, card, words) for m in current):
                current.append(card)
            else:
                number += 1
                current = [card]
            groups[id(card)] = (batch, number)
    return groups


# The second half of the same complaint. After the passage gate, eleven pairs
# on the 28 November deck were still one take said twice inside a minute or
# so, with somebody else talking in between: Sliggy "a big Jett believer on
# this map" at 4:05:01 and "on Ascent as well" at 4:05:51; Sideshow on Liquid
# and Verno at 1:53:29 and on the Liquid roster at 1:53:50; zikz on Chamber on
# Bind at 3:45:40 and 3:47:04. Their words overlap 0.04 to 0.27.
#
# take_key exempts any card naming a team or player, on purpose: two different
# criticisms of PRX are two cards when they come an hour apart. Inside
# SAME_MINUTE_SECONDS of each other in one VOD, with the same named team,
# player, agent, map or gun in both quotes, they are the speaker still on that
# subject, and the stronger card keeps the slot.
#
# MEASURED on the same 139 batches, after the passage gate: 31 of 1,815 quotes
# dropped (1.7%). A read of 24 random drops found the same take in about 16;
# the rest were a different point about the same subject (Neon unkillable /
# Kankan won Champs on Neon). Each drop is reported in the job log.
SAME_MINUTE_SECONDS = 90.0


def named_things(text: str, speaker: str = "") -> frozenset[str]:
    """Every named team, player, agent, map and gun in a quote, as keys."""
    from editorial import find_person, named_player_handles
    from topic import _team_patterns

    found: set[str] = set()
    for name, pattern, names_the_thing in SUBJECTS:
        if not names_the_thing:
            continue
        for hit in pattern.finditer(text):
            word = hit.group(0).lower()
            found.add(f"{name}:{SUBJECT_ALIAS.get(word, word)}")
    for pattern in _team_patterns():
        hit = pattern.search(text)
        if hit:
            found.add("team:" + hit.group(0).lower())
    try:
        handles = {h.lower() for h in named_player_handles(text)}
        me = find_person(speaker or "")
    except Exception:  # a roster read must never decide a card on its own
        handles, me = set(), None
    mine = {(speaker or "").lower()}
    if me:
        mine |= {me.handle.lower(), *(a.lower() for a in me.aliases)}
    found |= {"player:" + h for h in handles - mine}
    return frozenset(found)


def same_minute_owner(
    quote: dict,
    things: frozenset[str],
    seen: list[tuple[dict, frozenset[str]]],
    window: float = SAME_MINUTE_SECONDS,
) -> tuple[dict, frozenset[str]] | None:
    """The kept card from this VOD, inside `window`, naming the same thing."""
    if not things:
        return None
    try:
        start = float(quote.get("startSeconds"))
    except (TypeError, ValueError):
        return None
    for other, other_things in seen:
        if other.get("_batch") != quote.get("_batch"):
            continue
        try:
            other_start = float(other.get("startSeconds"))
        except (TypeError, ValueError):
            continue
        if abs(other_start - start) > window:
            continue
        shared = things & other_things
        if shared:
            return (other, shared)
    return None


def cap_per_streamer(quotes: list[dict], limit: int,
                     weights: dict[str, float] | None = None) -> tuple[list[dict], list[str]]:
    """Keep at most `limit` cards from any one speaker. Returns (kept, dropped).

    One voice at 40 of 92 cards is not a feed, it is a highlight reel of one
    person — and FNS talks the most, so without a cap he wins every night by
    volume rather than by having the best takes.

    Applied AFTER scoring and deduping, so what survives is each speaker's
    strongest work, not their earliest. Order is otherwise preserved: the deck
    still reads best-first overall.
    """
    # A weighted speaker carries a bigger cap. George, 27 September 2026, asked for more FNS, not for FNS
    # instead of somebody: his ceiling rises and nobody else's moves. In production the cap is off
    # (VQD_DECK_PER_STREAMER=0) and none of this runs, but if it is ever turned back on it must not be the
    # thing that undoes the weighting.
    weights = weights or {}
    seen: dict[str, int] = {}
    kept: list[dict] = []
    dropped: list[str] = []
    for quote in quotes:
        who = quote.get("_streamer", "?")
        # A cap of 0 still means 0: main() guards against calling with it, and the weighting
        # must not quietly turn "drop everything" into "keep one".
        scaled = round(limit * weights.get(str(who).lower(), 1.0))
        mine = max(1, scaled) if limit > 0 else 0
        seen[who] = seen.get(who, 0) + 1
        if seen[who] > mine:
            dropped.append(
                f"{who}: over the {mine}-card cap "
                f"({quote['verbatimQuote'][:40]}…)")
            continue
        kept.append(quote)
    return kept, dropped


def apply_posted_and_cap(
    quotes: list[dict],
    limit: int,
    posted_filter=None,
) -> tuple[list[dict], list[str]]:
    """Exclude published cards before they can consume a speaker slot."""
    if posted_filter is None:
        posted_filter = drop_posted
    fresh, dropped = posted_filter(quotes)
    if limit:
        fresh, capped = cap_per_streamer(fresh, limit)
        dropped.extend(capped)
    return fresh, dropped


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("batches", nargs="+", help="pipeline output JSON files")
    parser.add_argument("--out", default="/tmp/tonight.json")
    parser.add_argument("--top", type=int, default=0, help="keep only the best N")
    parser.add_argument(
        "--per-streamer", type=int, default=0,
        help="cap how many cards any one speaker contributes (0 = no cap). "
             "Applied after scoring, so each speaker keeps their strongest.")
    parser.add_argument(
        "--dup-threshold",
        type=float,
        default=0.5,
        help="word overlap above which two quotes are the same take",
    )
    args = parser.parse_args()

    # Collect everything first, then dedupe in score order, so the strongest
    # version of a shared take survives rather than whichever was read first.
    pool: list[dict] = []
    skipped: list[str] = []
    # Why a batch produced less than it looks like it should have. Kept apart
    # from `skipped`, which is about individual cards.
    batch_warnings: list[str] = []
    audited_posting_fields: dict[int, tuple[str, str]] = {}
    # Word timings per batch, for the same-passage gate.
    batch_words: dict[str, list[tuple[float, float]]] = {}

    for name in args.batches:
        path = Path(name)
        if not path.exists():
            continue

        # Drop the quotes the auditor rejected, keep the rest. The parsed bytes
        # returned here are the exact immutable snapshot that audit.py checked;
        # never reopen the caller-controlled pathname after verification.
        rejected: set[int] = set()
        audited = _audited_batch(path)
        if audited is None:
            skipped.append(f"{path.name} (auditor could not verify it)")
            continue
        data, rejected = audited

        streamer = data.get("streamer", "?")
        # A batch that came back empty contributes no card and therefore no
        # line, so the deck reads as though the streamer said nothing. The
        # pipeline already recorded why; carry it through.
        for note in data.get("warnings") or []:
            batch_warnings.append(f"{streamer} ({path.name}): {note}")
        batch_words[path.name] = transcript_spans(data)
        for index, quote in enumerate(data.get("quotes", []), 1):
            if index in rejected:
                skipped.append(
                    f"{path.name} #{index} (failed verification): "
                    f"{(quote.get('verbatimQuote') or '')[:48]}")
                continue

            # A card can verify word-for-word and still be unpostable when the
            # TRANSCRIPT is wrong: "double jewelist" for duelist, "Valerant"
            # for Valorant. The audit cannot catch these — the card matches the
            # audio faithfully; the audio was heard wrong.
            body = (quote.get("verbatimQuote") or "").strip()
            garbled, why = reads_as_garbled(body)
            if garbled:
                skipped.append(f"{path.name} #{index} ({why})")
                continue

            # One person saying one thing — checked HERE and not only in
            # pipeline.py, because a batch keeps whatever gates existed on the
            # night it was built and nothing ever looks at it again.
            #
            # That is how the subroza anti-cheat card shipped twice on
            # 15 October 2026. The rail that rejects it went in at 12:50 that
            # day and the image was deployed at 16:16, but the batch had been
            # built that morning, so the deck was assembled from a card no
            # live code had ever been asked about. The fix was in production
            # and could not reach it.
            #
            # Only the comms rail re-runs. Measured over the 2,222 unique card
            # texts in the 58 archived decks, by what each would reject today:
            #
            #   crosses_into_live_comms       3  all three are that night's defects
            #   lacks_substance, all of it   17  the other 14 George shipped
            #   is_one_liner              1,847
            #   the whole rail            1,854  = 83% of everything ever shipped
            #
            # The 83% is not false positives, it is gate drift: MIN_LINES
            # post-dates almost the whole archive, so most of those cards are
            # the one- and two-liners it would now refuse. Re-running the rail
            # here would empty any older batch that was ever re-collected, and
            # re-litigating the editor's decisions a month later is not what
            # this is for. Single-rail is also why this needs no batch-version
            # stamp to be safe: 3 of 2,222 is the whole blast radius.
            comms, comms_why = crosses_into_live_comms(body)
            if comms:
                skipped.append(f"{path.name} #{index} ({comms_why})")
                continue

            low_value_ranked, ranked_why = is_low_value_ranked_play(body)
            if low_value_ranked:
                skipped.append(
                    f"{path.name} #{index} (ranked chatter: {ranked_why})"
                )
                continue
            source_specific_why = s0m_ranked_rejection(streamer, body)
            if source_specific_why:
                skipped.append(
                    f"{path.name} #{index} (ranked chatter: "
                    f"{source_specific_why})"
                )
                continue
            off_topic, off_topic_why = is_off_topic(
                body,
                quote.get("leadIn") or "",
                streamer=streamer,
            )
            if off_topic:
                skipped.append(
                    f"{path.name} #{index} (off topic: {off_topic_why})"
                )
                continue
            # George, 25 Nov 2026: ranked and skins talk is not a card. Re-run on every
            # batch so cards built before the rule never reach a deck either.
            off_subject = not_a_card_subject(quote.get("subject") or "")
            pub, pub_why = pub_game_or_cosmetics(body, quote.get("leadIn") or "", streamer)
            if off_subject or pub:
                skipped.append(
                    f"{path.name} #{index} (off subject: {off_subject or pub_why})"
                )
                continue

            # Names in the lead-in are the model's words, not the stream's, so
            # a mangled one is repaired rather than dropped — and reported, per
            # the rule that a name is never silently rewritten.
            original_lead = quote.get("leadIn") or ""
            fixed, repairs = repair_names(original_lead)
            if repairs:
                draft = quote.get("tweetDraft") or ""
                header, separator, remainder = draft.partition("\n\n")
                suffix = f" on {original_lead}:"
                if not separator or not header.endswith(suffix):
                    skipped.append(
                        f"{path.name} #{index} "
                        "(repaired lead-in did not match audited draft header)"
                    )
                    continue
                quote["leadIn"] = fixed
                quote["tweetDraft"] = (
                    header[:-len(suffix)] + f" on {fixed}:"
                    + separator + remainder
                )
                quote.setdefault("_warnings", []).extend(
                    f"name repaired: {r}" for r in repairs)

            # Everyday words the cloud recased into player handles before 19 September ("CrosshaiR",
            # "people think you're Real"). Repaired here, before the digest below binds the text, and in every
            # field alike, so the audited pair stays exact. Casing is ours, not the speaker's: the auditor
            # compares lower-cased words, so the transcript check is unaffected.
            from card_polish import fix_word_handle_casing
            for field in ("verbatimQuote", "tweetDraft", "leadIn"):
                repaired_text, word_changes = fix_word_handle_casing(quote.get(field) or "")
                if word_changes:
                    quote[field] = repaired_text
                    if field == "tweetDraft":
                        quote.setdefault("_warnings", []).extend(
                            f"word casing: {c}" for c in word_changes)

            # Bind the exact post-audit representation that the collector will
            # emit. Metadata repairs above are allowed only because the quoted
            # body is untouched and the audited header relationship is retained.
            quote["sourceCredit"] = str(quote.get("sourceCredit") or "")
            quote["_auditedPostingDigest"] = posting_digest(
                quote.get("verbatimQuote") or "",
                quote.get("tweetDraft") or "",
            )
            audited_posting_fields[id(quote)] = (
                quote.get("verbatimQuote") or "",
                quote.get("tweetDraft") or "",
            )

            # Record claims are not rejected — a good take often rests on a
            # real record — but they must never go out unchecked. The desk
            # shipped "G2, who have never missed a final here" as evergreen.
            claim, why = makes_a_checkable_record_claim(
                quote.get("verbatimQuote") or "")
            if claim:
                quote.setdefault("verify", []).append(why)

            # A name the transcriber invented reads exactly like a real one.
            # Flagged, not dropped: a player signed last week is not in the
            # roster either, and the editor can tell the difference.
            invented, note = names_nobody_real(quote.get("verbatimQuote") or "")
            if invented:
                quote.setdefault("verify", []).append(note)

            # The comms rail above is re-run here because a batch keeps the
            # gates it was built with. The SAME is true of the notes, and the
            # fix above did not reach them. Two voices in one card is a note
            # rather than a rejection — measured at about a third real, far
            # too thin to drop on — and the route that reads the clauses when
            # whisper left no question mark went in on 15 October 2026, after
            # that morning's batches were written. So three cards on that
            # night's deck crossed a speaker turn and said nothing about it:
            # #2 (subroza), #9 and #12 (zellsis). #9 is two people talking and
            # no other rail touches it at all.
            #
            # Measured over the 2,224 stored cards in the 58 archived decks:
            # the note fires on 67, of which 63 were never computed at build
            # time. A note cannot drop a card, so the only cost is the
            # editor's eye and the only bug is a second copy — which is why
            # this checks before appending. A blind append would have made 4
            # duplicates over the same archive.
            asked = swallowed_question_note(quote.get("verbatimQuote") or "")
            if asked and asked not in (quote.get("verify") or []):
                quote.setdefault("verify", []).append(asked)

            if not body:
                continue
            quote["_streamer"] = streamer
            quote["_batch"] = path.name
            # SAY SO ON THE CARD, EVERY TIME.
            #
            # George, 28 October: "make sure to flag every time they talk about this". A score that
            # quietly lifts a card is not enough — he has to be able to see which cards are the news
            # ones at a glance, and to notice when the desk thinks something is news and he does not.
            found = newsbeat.beat(body, quote.get("leadIn") or "", names_someone=names_someone)
            if found:
                quote["_newsTopic"] = found.label
                note = found.warning()
                if note not in (quote.get("_warnings") or []):
                    quote.setdefault("_warnings", []).append(note)
            evidence = evidence_multiplier(body)
            quote["_score"] = collection_score(quote, evidence, streamer)
            if quote["_score"] <= 0:
                skipped.append(
                    f"{path.name} #{index} (zero editorial rank)"
                )
                continue
            quote["_evidence"] = round(evidence, 3)
            pool.append(quote)

    pool.sort(key=lambda q: -q["_score"])

    # A published copy must not own a duplicate key and then disappear.  Drop
    # published cards before duplicate ownership, then cap the surviving
    # sources after dedupe.
    pool, excluded = drop_posted(pool)
    keep = keep_card_ids()
    if keep:
        # Stable: each group stays in score order.
        pool.sort(key=lambda quote: card_id(quote) not in keep)
        print(f"  {sum(1 for quote in pool if card_id(quote) in keep)} of {len(keep)} published "
              "card(s) go through the dedupe first")

    collected: list[dict] = []
    exact_seen: dict[str, str] = {}
    prints: list[tuple[frozenset[str], str]] = []
    phrase_prints: list[tuple[str, str]] = []
    takes: list[tuple[tuple[str, frozenset[str]], str]] = []
    dropped_dupes: list[str] = list(excluded)
    # Reported apart from dropped_dupes, which prints only its first eight
    # lines. A repeated take is a card George would otherwise have seen, so
    # every one of these is named in full.
    dropped_repeats: list[str] = []
    dropped_passages: list[str] = []
    passages = passage_groups(pool, batch_words)
    passage_keeper: dict[tuple[str, int], dict] = {}
    minute_seen: list[tuple[dict, frozenset[str]]] = []
    dropped_minutes: list[str] = []

    for quote in pool:
        body = quote["verbatimQuote"].strip()
        key = body.lower()
        exact_owner = exact_seen.get(key)
        if exact_owner:
            mark_cross_stream_shared_audio(
                collected, exact_owner, quote["_streamer"], body
            )
            dropped_dupes.append(f"{quote['_streamer']}: exact repeat")
            continue
        fp = fingerprint(body)
        word_owner = duplicate_owner(fp, prints, args.dup_threshold)
        phrase_owner = shared_phrase_owner(body, phrase_prints)
        owner = word_owner or phrase_owner
        if owner:
            if phrase_owner:
                mark_cross_stream_shared_audio(
                    collected, phrase_owner, quote["_streamer"], body
                )
            dropped_dupes.append(f"{quote['_streamer']} repeats {owner}: {body[:44]}")
            continue
        take = take_key(body)
        take_owner = repeat_take_owner(take, quote["_streamer"], takes)
        if take_owner:
            subject, verdicts = take
            dropped_repeats.append(
                f"{quote['_streamer']} already has this take "
                f"({subject}: {'/'.join(sorted(verdicts))}) on a stronger "
                f"card: {body[:80]}"
            )
            continue
        group = passages.get(id(quote))
        keeper = passage_keeper.get(group) if group else None
        if keeper is not None:
            dropped_passages.append(
                f"{quote['_streamer']} {_clock(quote.get('startSeconds'))} is the same "
                f"passage as the stronger card at {_clock(keeper.get('startSeconds'))}: "
                f"{body[:80]}"
            )
            continue
        things = named_things(body, quote["_streamer"])
        minute = same_minute_owner(quote, things, minute_seen)
        if minute:
            keeper, shared = minute
            dropped_minutes.append(
                f"{quote['_streamer']} {_clock(quote.get('startSeconds'))} is the same "
                f"subject ({', '.join(sorted(shared))}) as the stronger card at "
                f"{_clock(keeper.get('startSeconds'))}: {body[:80]}"
            )
            continue
        minute_seen.append((quote, things))
        exact_seen[key] = quote["_streamer"]
        if group:
            passage_keeper[group] = quote
        prints.append((fp, quote["_streamer"]))
        phrase_prints.append((body, quote["_streamer"]))
        takes.append((take, quote["_streamer"]))
        collected.append(quote)

    if args.per_streamer:
        from config import Config, parse_speaker_weights
        collected, capped = cap_per_streamer(
            collected, args.per_streamer, parse_speaker_weights(Config().speaker_weights))
        dropped_dupes.extend(capped)

    collected = apply_final_priority(collected)

    if args.top:
        collected = collected[: args.top]

    for quote in collected:
        expected = audited_posting_fields.get(id(quote))
        actual = (
            quote.get("verbatimQuote") or "",
            quote.get("tweetDraft") or "",
        )
        if expected is None or actual != expected:
            print(
                "ABORT: posting text changed after verbatim audit; "
                "existing output left untouched",
                file=sys.stderr,
            )
            return 1

    out = Path(args.out)
    out.write_text(
        json.dumps(
            {
                "vod_url": "",
                "streamer": "multiple",
                "stream_title": f"{len(collected)} cards from {len(args.batches)} batches",
                "quotes": collected,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    by_streamer: dict[str, int] = {}
    evergreen = 0
    for q in collected:
        by_streamer[q["_streamer"]] = by_streamer.get(q["_streamer"], 0) + 1
        if q.get("shelfLife") == "evergreen":
            evergreen += 1

    print(f"{len(collected)} cards -> {out}")
    print(f"  evergreen: {evergreen}/{len(collected)}")
    for streamer, count in sorted(by_streamer.items(), key=lambda kv: -kv[1]):
        print(f"  {streamer:14} {count}")
    if dropped_dupes:
        print(f"  {len(dropped_dupes)} duplicate(s) dropped:")
        for note in dropped_dupes[:8]:
            print(f"    {note}")
    for note in dropped_repeats:
        print(f"  REPEATED TAKE {note}")
    for note in dropped_passages:
        print(f"  SAME PASSAGE {note}")
    for note in dropped_minutes:
        print(f"  SAME SUBJECT {note}")
    for note in skipped:
        print(f"  SKIPPED {note}")
    for note in batch_warnings:
        print(f"  WARNING {note}")
    nameless = sorted(
        (login for login in by_streamer if speaker_has_no_identity(login)),
        key=lambda login: -by_streamer[login])
    for login in nameless:
        # States the fact and not a remedy. For a channel the desk has retired
        # the remedy is not an alias, and test_editorial forbids a supplement
        # row for one. This line reaches the job log rather than the deck, so
        # it is an operator's signal; the test that reads setup_roster.ROSTER
        # is what catches the next unnameable login before it ships.
        print(f"  NO IDENTITY {login} ({by_streamer[login]} card(s)) — the "
              f"desk cannot name this channel, so every one of those bylines "
              f"carries the raw login and no flag.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
