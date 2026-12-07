"""What a quote is ABOUT, and whether that subject is a card at all.

George, 25 November 2026, holding up a Demon1 card about forcing skins in Radiant:

    "quote bot isn't giving me enough quotes and they aren't really that useful for
     80% of them - stuff like this where its pros talking about ranked or skins is
     just useless, we like players talking about whether champions are broken, or
     other players, or other teams, or their own team, etc"

Measured the same day on the 1,005 cards the desk kept from 98 VODs (10 days): 64% were
on a subject he wants (another team 174, another player 90, a balance verdict 84, their
own team 82, a roster move 62, an event 57, the scene 57, their career 34). The rest
were their own ranked games (157), how they played a round (116), stream chatter (32),
another game (20) or nothing nameable (38). On the two decks before he wrote, the ranked
streamers had most of the cards, which is the 80% he saw.

Two rails, because one cannot do it alone:
  * the quote model now labels every proposal's `subject` (quotes.SUBJECTS) and the
    pipeline drops the ones in NOT_A_CARD. Only a reader can tell "how I played that
    round" from "how Sentinels play"; no word list catches the 116 own-play cards.
  * `pub_game_or_cosmetics` below is the deterministic backstop, and the only rail that
    reaches cards already on disk (collect_batches re-runs it on every batch). It drops a
    quote that talks ranked, lobbies, skins or the stream AND names no pro, team, event
    or competition. Replayed over the 1,005 labelled cards: 160 of the 366 off-subject
    cards dropped, 15 of the 639 wanted ones lost, most of those 15 themselves ranked
    talk ("Sage's ranked win rate right now", "Phoenix's strength in ranked").
"""
from __future__ import annotations

import re
from functools import lru_cache

# The subjects a card can carry (the quote model's `subject` enum), and which are not
# cards. Kept in one place so the prompt, the schema and the filter cannot drift.
WANTED_SUBJECTS = (
    "event", "other_player", "other_team", "own_team", "roster", "scene", "balance", "career",
)
NOT_A_CARD = ("ranked", "skins", "own_play", "stream_life", "other_game")
SUBJECTS = WANTED_SUBJECTS + NOT_A_CARD

# Talk about the speaker's own pub games, the store, or the stream itself.
PUB_OR_COSMETICS = re.compile(
    r"\b(?:ranked|radiant|immortal|ascendant|diamond|elo|rr|rank ?ups?|my rank|"
    r"lobb(?:y|ies)|queue|solo ?q|smurf\w*|duo|boost\w*|teammates?|"
    r"skins?|bundles?|battle ?pass|store|cosmetics?|"
    r"stream ?snip\w*|chat|viewers|subs|my game|this game)\b",
    re.I,
)

# What makes it the scene instead: the circuit, an event, a roster, a region. The bare
# words "team", "player" and "pro" are left out on purpose — "my ranked teammates are
# the worst players" would pass on them.
SCENE_WORDS = re.compile(
    r"\b(?:champions|champs|masters|kickoff|vct|qualifiers?|quals|lans?|tournaments?|"
    r"playoffs?|grand ?finals?|finals|bracket|format|ascension|challengers|internationals?|"
    r"franchis\w*|partner(?:ed|ship)?|riot|esports|e-?sports|pro play|pro scene|"
    r"tier ?(?:1|one|2|two)|circuit|offseason|off-season|rosters?|contracts?|signings?|"
    r"signed|sign(?:s|ing)? with|transfers?|free agen\w*|lft|benched|bench|orgs?|"
    r"organi[sz]ations?|coach(?:es|ing|ed)?|igl|scrims?|regions?|emea|americas|pacific|"
    r"china|chinese|korea\w*|japan\w*|brazil\w*|na|eu|latam|apac|casters?|broadcast|"
    r"watch ?party|red bull|home grounds|ewc|stream team)\b",
    re.I,
)

# A balance verdict on an agent, weapon or map counts, unless it is about their lobby.
VERDICT = re.compile(
    r"\b(?:broken|overpowered|op|nerf\w*|buff\w*|useless|busted|unplayable|garbage|"
    r"trash|terrible|worst|best|disgusting|rework\w*|remove\w*|meta)\b",
    re.I,
)
LOBBY = re.compile(
    r"\b(?:ranked|radiant|immortal|ascendant|elo|rr|lobb(?:y|ies)|queue|solo ?q|"
    r"my teammates?|this game|my game)\b",
    re.I,
)


@lru_cache(maxsize=1)
def _team_patterns() -> tuple[re.Pattern, ...]:
    from editorial import team_forms

    forms = sorted({f for f in team_forms() if len(f) >= 3}, key=len, reverse=True)
    return tuple(re.compile(r"(?<![\w])" + re.escape(f) + r"(?![\w])", re.I) for f in forms)


def _names_someone_else(text: str, speaker: str) -> bool:
    from editorial import find_person, named_player_handles

    try:
        named = {h.lower() for h in named_player_handles(text)}
    except Exception:  # a roster read must never decide a card on its own
        named = set()
    me = find_person(speaker or "")
    mine = {(speaker or "").lower()}
    if me:
        mine |= {me.handle.lower(), *(a.lower() for a in me.aliases)}
    return bool(named - mine)


def scene_anchor(text: str, speaker: str = "") -> str:
    """The first thing that makes this quote about the scene, or ''."""
    from substance import VALORANT_TERMS

    if _names_someone_else(text, speaker):
        return "names another person"
    if any(p.search(text) for p in _team_patterns()):
        return "names a team"
    hit = SCENE_WORDS.search(text)
    if hit:
        return f"scene word '{hit.group(0)}'"
    if VALORANT_TERMS.search(text) and VERDICT.search(text) and not LOBBY.search(text):
        return "balance verdict"
    return ""


def pub_game_or_cosmetics(text: str, lead_in: str = "", speaker: str = "") -> tuple[bool, str]:
    """True when the quote is the speaker's ranked games, skins or stream, and nothing else."""
    haystack = f"{lead_in} {text}"
    junk = PUB_OR_COSMETICS.search(haystack)
    if not junk:
        return False, ""
    if scene_anchor(haystack, speaker):
        return False, ""
    return True, (f"'{junk.group(0)}' talk with no pro, team, event or roster in it "
                  "(George, 25 Nov: ranked and skins are not cards)")


def not_a_card_subject(subject: str) -> str:
    """The model's own label, when it says the quote is not a card subject."""
    s = (subject or "").strip().lower()
    return s if s in NOT_A_CARD else ""
