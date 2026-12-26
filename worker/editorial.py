"""Code-enforced editorial rules, per RULES_ANNOTATED.

The governing principle from that document:

    The card is assembled in code, not by the model. The model returns a quote
    and a lead-in; it never returns a formatted card. This is why the format has
    never drifted across 320 cards.

So the model's output here is deliberately narrow — `exact_quote`, `lead_in`,
`reason` — and everything mechanical happens below: speaker, flag, casing,
paragraph beats, credit, and every hard block.

Assets are read from ~/quotes-pipeline/config (roster.json, lexicon.json,
credits.json). They are the source of truth for names and flags; nothing here
guesses either.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

# substance.py holds the editorial judgements about whether a quote says
# anything; editorial.py holds the formatting. Keeping them apart means a
# rejection rule can be tested without composing a whole card.
import sys as _sys

_sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents import AGENT_NAMES  # noqa: E402
from agents import misheard_thing  # noqa: E402
from spoken_forms import repair_spoken_forms  # noqa: E402
from substance import (  # noqa: E402
    VALORANT_TERMS,
    makes_a_checkable_record_claim,
    repeated_sentence_note,
)

# Where the hand-verified assets live. An empty override must not become Path("")
# and silently trust a roster.json from the process working directory.
_DEFAULT_CONFIG_DIR = Path.home() / "quotes-pipeline" / "config"
_config_override = os.environ.get("EDITORIAL_CONFIG_DIR", "").strip()
CONFIG_DIR = Path(_config_override).expanduser() if _config_override else _DEFAULT_CONFIG_DIR

LEAD_IN_MAX_WORDS = 12
LEAD_IN_TARGET_WORDS = 6
MAX_ELISION_TOKENS = 30

# Filler and discourse markers. Removing these is explicitly permitted: they
# carry no meaning and reading them back slows the quote down.
FILLER = {
    "uh", "um", "er", "ah", "erm", "hmm", "mm",
}
# NOT filler: "actually", "obviously", "basically", "literally". Those are
# stance markers that carry meaning — "does anyone ACTUALLY think VARREL is a
# bad team" is a different sentence without it. Stripping them is rewording,
# and the approved cards keep them.
FILLER_PHRASES = [
    "i mean", "you know", "kind of", "sort of", "like i said",
]

# Speaker-turn marker in press-conference captions. A quote spanning one has
# swallowed somebody else's words — usually the interviewer's question.
SPEAKER_TURN = ">>"


@dataclass
class Person:
    handle: str
    flag: str | None
    flag_verified: bool
    team: str | None
    aliases: list[str] = field(default_factory=list)

    def flag_for_card(self) -> str:
        """A flag is emitted only when that person's nationality was read
        individually. No flag beats a guessed one."""
        return self.flag if (self.flag_verified and self.flag) else ""


_NON_PLAYER_ROLE = re.compile(
    r"\b(?:coach|manager|analyst|caster|commentator|staff|owner|observer|"
    r"director|relations|development|operations)\b",
    re.I,
)
_PLAYER_ROLE = re.compile(
    r"\b(?:player|igl|duelist|initiator|sentinel|controller|flex|sub(?:stitute)?|"
    r"stand-in|inactive|loan)\b",
    re.I,
)


def is_player_entry(entry: dict) -> bool:
    """True only when trusted metadata denotes a current or former player."""
    role = str(entry.get("role") or "").strip()
    if role:
        if _NON_PLAYER_ROLE.search(role):
            return False
        return bool(_PLAYER_ROLE.search(role))
    source = str(entry.get("source") or "")
    return bool(re.search(r"\bCategory:[^#\n]*\bPlayers\b", source, re.I))


def merge_team_flags(base: dict, extra: dict) -> dict:
    """Lay the supplement's cited team flags over the roster's placeholders, never over a decision."""
    for code, override in (extra.get("teams") or {}).items():
        team = (base.get("teams") or {}).get(code)
        if team is not None and override.get("flag_verified") and not team.get("flag_decided"):
            team["flag"] = override["flag"]
    return base


@lru_cache(maxsize=1)
def load_roster() -> dict:
    """The roster, with local additions layered underneath.

    config/roster.json is built from active competitive rosters, so retired
    players and full-time streamers are missing from it — their cards shipped
    with no flag. roster_supplement.json carries those people, each researched
    and cited individually. The source asset always wins on a conflict, so a
    later refresh of the real roster silently supersedes the local entry.
    """
    path = CONFIG_DIR / "roster.json"
    base = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else {"players": [], "teams": {}}
    )

    supplement = Path(__file__).with_name("roster_supplement.json")
    if not supplement.exists():
        return base

    extra = json.loads(supplement.read_text(encoding="utf-8"))
    by_handle = {p.get("handle", "").lower(): p for p in base.get("players", [])}
    for person in extra.get("players", []):
        handle = person.get("handle", "").lower()
        existing = by_handle.get(handle)
        if existing is None:
            # Stamp `verified` on the way in. Every supplement entry was
            # researched and cited by hand, which is a higher bar than the
            # base asset's — that one is scraped from vlr's flag CSS class.
            # But the body flag path filters on `verified` (see the by_handle
            # build in annotate_named_players), and the supplement schema
            # never carried the key, so 11 people with hand-checked flags —
            # Shanks 🇨🇦, s0m 🇺🇸, Subroza 🇲🇦, ardiis 🇱🇻 among them — could
            # not be flagged in a quote body however they were spelled. They
            # are exactly the streamers this desk quotes most.
            #
            # Only an entry that carries its citation is promoted, so an
            # uncited addition still has to earn it.
            if person.get("flag_verified") and str(person.get("source") or "").strip():
                person = {**person, "verified": True}
            base.setdefault("players", []).append(person)
        else:
            if (not existing.get("flag_verified")
                    and person.get("flag_verified")):
                # The person is known but their nationality was never verified,
                # so their card ships flagless. A cited supplement entry fills
                # only that gap; every other source-owned field stays intact.
                existing["flag"] = person["flag"]
                existing["flag_verified"] = True
            if not existing.get("role") and person.get("role"):
                # Role is editorial trust metadata, not display copy. Keep the
                # source's value when present; otherwise retain the supplement's
                # explicit player/non-player classification in slim containers.
                existing["role"] = person["role"]
            # Aliases ADD, because the thing a supplement entry most often
            # knows that the competitive roster cannot is what the person's
            # Twitch channel is called. valyn is in the source asset as
            # "valyn" with four transcriber manglings; nothing there says he
            # streams as "valynfps", and until this merge existed a supplement
            # entry for a person already on the roster was read for two fields
            # and silently dropped on the rest — so the login stayed
            # unresolvable and his cards bylined the channel. Never removes a
            # source alias and never rewrites one; new spellings only.
            known = {a.lower() for a in existing.get("aliases", [])}
            known.add(handle)
            fresh = [a for a in person.get("aliases", [])
                     if a.lower() not in known]
            if fresh:
                existing["aliases"] = list(existing.get("aliases", [])) + fresh

    # Team flag corrections. The shared asset stores a region placeholder for
    # some orgs — Karmine Corp carries country "Europe" and a 🇪🇺 flag — which
    # renders as "KC 🇪🇺" on a card and reads as wrong to anyone who follows
    # the team. A cited override replaces the flag only; the org's name,
    # aliases, and region stay with the source asset.
    #
    # A flag George decided is not a placeholder, and nothing here may override it. FNATIC and
    # Team Liquid carry 🇪🇺 by his call of 19 Dec 2026; this loop still put the supplement's 🇬🇧
    # and 🇳🇱 over roster.json's 🇪🇺, so the 18-19 Dec decks read "FNATIC 🇬🇧". A team whose
    # roster.json entry carries `flag_decided` keeps its own flag.
    merge_team_flags(base, extra)

    # Nationalities imported from Liquipedia's own category pages. The shared
    # roster only carries ~350 currently-rostered players, so a card naming
    # anyone else — a retired player, an academy player, a caster — shipped
    # flagless. This adds people the roster does not have and fills flags it
    # left blank; it never overrides a hand-verified entry.
    flags_file = Path(__file__).with_name("player_flags.json")
    if flags_file.exists():
        imported = json.loads(flags_file.read_text(encoding="utf-8"))
        known = {p.get("handle", "").lower() for p in base.get("players", [])}
        for key, entry in imported.get("players", {}).items():
            if key in known:
                existing = by_handle.get(key)
                if existing is not None and not existing.get("flag_verified"):
                    existing["flag"] = entry["flag"]
                    existing["flag_verified"] = True
                continue
            base.setdefault("players", []).append(
                {
                    "handle": entry["handle"],
                    "flag": entry["flag"],
                    "flag_verified": True,
                    "team": None,
                    "aliases": [],
                    "source": entry.get("source", "liquipedia"),
                }
            )
    # The compact nationality import intentionally carries no role metadata.
    # Reattach any known role from the bundled image roster so a slim Railway
    # container does not turn managers/staff/coaches into players merely because
    # the laptop-only config directory is absent.
    role_file = Path(__file__).with_name("hermes_images") / "assets" / "roster.json"
    if role_file.exists():
        try:
            role_source = json.loads(role_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            role_source = {"players": []}
        roles: dict[str, str] = {}
        for source_entry in role_source.get("players", []):
            role = (source_entry.get("role") or "").strip()
            if not role:
                continue
            identities = [
                source_entry.get("handle", ""),
                *source_entry.get("aliases", []),
            ]
            for identity in identities:
                key = (identity or "").strip().casefold()
                if key:
                    roles.setdefault(key, role)
        for person in base.get("players", []):
            if person.get("role"):
                continue
            role = roles.get((person.get("handle") or "").strip().casefold())
            if role:
                person["role"] = role
    return base


@lru_cache(maxsize=1)
def load_lexicon() -> dict:
    path = CONFIG_DIR / "lexicon.json"
    if not path.exists():
        return {"always": {}, "if_confirmed": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        "always": data.get("always", {}),
        "if_confirmed": data.get("if_confirmed", {}),
    }


@lru_cache(maxsize=1)
def load_credits() -> dict:
    path = CONFIG_DIR / "credits.json"
    if not path.exists():
        return {"credits": {}, "clip_channels": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    # The real list is top-level; _meta.clip_channels is prose documentation.
    # Only accept an actual list, never the explanatory string.
    channels = data.get("clip_channels")
    if not isinstance(channels, list):
        meta_channels = (data.get("_meta") or {}).get("clip_channels")
        channels = meta_channels if isinstance(meta_channels, list) else []
    return {
        "credits": data.get("credits", {}),
        "clip_channels": channels,
    }


@lru_cache(maxsize=512)
def find_person(name: str) -> Person | None:
    """Resolve a handle or alias to a roster person. Never fuzzy — an unknown
    name must stay unknown rather than become the nearest match."""
    if not name:
        return None
    needle = name.strip().lower()
    for entry in load_roster().get("players", []):
        handle = entry.get("handle", "")
        candidates = {handle.lower()} | {a.lower() for a in entry.get("aliases", [])}
        if needle in candidates:
            return Person(
                handle=handle,
                flag=entry.get("flag"),
                flag_verified=bool(entry.get("flag_verified")),
                team=entry.get("team") or None,
                aliases=entry.get("aliases", []),
            )
    return None


@lru_cache(maxsize=1)
def team_forms() -> dict[str, str]:
    """Every accepted spelling of a team -> its canonical display name.

    Used only to CHECK a team reference, never to rewrite one: whether a speaker
    says PRX or Paper Rex is his wording.
    """
    forms: dict[str, str] = {}
    for code, team in load_roster().get("teams", {}).items():
        canonical = team.get("name", code)
        forms[code.lower()] = canonical
        forms[canonical.lower()] = canonical
        for alias in team.get("aliases", []):
            forms[alias.lower()] = canonical
    return forms


@lru_cache(maxsize=1)
def _team_self_spellings() -> dict[str, str]:
    """Lowercased team form -> that same form's own correct casing.

    This is what casing uses. Each form maps to ITSELF, properly cased, so
    "prx" -> "PRX" and "paper rex" -> "Paper Rex", but neither ever becomes the
    other. Accent-folded so "leviatan" reaches LEVIATÁN.

    The roster code and display name win over aliases: VARREL lists the alias
    "Varrel", and letting that claim the key would downcase the org's own name.
    """
    spellings: dict[str, str] = {}
    for code, team in load_roster().get("teams", {}).items():
        canonical = team.get("name", code)
        # Aliases first, so the authoritative forms overwrite them below.
        for alias in team.get("aliases", []):
            if alias:
                spellings[alias.lower()] = alias
                spellings.setdefault(_fold_accents(alias.lower()), alias)
        for form in (code, canonical):
            if not form:
                continue
            spellings[form.lower()] = form
            spellings[_fold_accents(form.lower())] = form
    return spellings


def _fold_accents(text: str) -> str:
    """Strip diacritics so LEVIATÁN and KRÜ match their ASCII captions."""
    import unicodedata

    return "".join(
        c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn"
    )


@lru_cache(maxsize=512)
def _canonical_spelling_of(form: str) -> str | None:
    """The correctly cased version of this exact team form, or None."""
    return _team_self_spellings().get(form.lower())


# Agent, weapon, and role words the captions mangle. These are game vocabulary,
# not people, so repairing them is unambiguous: "Asteroon B" is never a name, it
# is Astra. A card that says "doulas players" reads as a transcription failure
# to anyone who plays the game, which costs more credibility than it saves.
VOCAB_MANGLINGS = {
    "asteroon": "Astra",
    "astro": "Astra",
    "doulas": "duelists",
    "doula": "duelist",
    "dualist": "duelist",
    "dualists": "duelists",
    "kayo": "KAY/O",
    "kay o": "KAY/O",
    "brimstone's": "Brimstone's",
    "harbor": "Harbor",
    "clove": "Clove",
    "operator": "Operator",
    "odin": "Odin",
    "outlaw": "Outlaw",
    "judge": "Judge",
    "vandal": "Vandal",
    "phantom": "Phantom",
    "sheriff": "Sheriff",
}

# Homophones the transcriber picks wrong in VALORANT context. Unlike the
# vocabulary above these change a real English word into a different real
# English word, so each is bound to a phrase where only one reading makes
# sense: "lost to some bums" (weak teams) is never "lost to some bombs".
# Every substitution is declared as a correction and replayed by the auditor.
HOMOPHONE_FIXES = [
    (re.compile(r"\b(lost\s+(?:like\s+)?(?:in|to)\s+some\s+)bombs\b", re.I), r"\1bums",
     "bombs → bums"),
    # "Who's roster we should look to after roster mania?" (26 Dec 2026). "Who is" never stands
    # straight in front of one of these nouns, so only the possessive fits.
    (re.compile(r"\b([Ww])ho['’]s(?=\s+(?:roster|team|fault|idea|turn|job|aim|crosshair|comp|lineup|"
                r"contract|playstyle)\b)"), r"\1hose", "who's → whose"),
]


def repair_homophones(text: str) -> tuple[str, list[str]]:
    """Fix same-sounding words the transcriber chose wrongly.

    Only where the surrounding phrase makes the intended word unambiguous. A
    bare "bombs" is left alone; "lost to some bombs" is not a sentence anyone
    says about a VALORANT match.
    """
    corrections: list[str] = []
    out = text
    for pattern, replacement, note in HOMOPHONE_FIXES:
        new = pattern.sub(replacement, out)
        if new != out:
            corrections.append(note)
            out = new
    return out, corrections


# Agents the speech-to-text writes as another word. The newer the agent, the worse it hears the
# name: in the streams of 20-25 December 2026 it never once wrote "Miks" or "Tejo", and cards went
# out reading "They should buff Mix", "Remember when Teho had brim ult" and "Gecko is better than Teo".
#
# Three tiers, by how likely the written word is to mean something else (none is a player's handle):
#   no word at all        always the agent
#   a name, or an animal  the agent when the text is about agents
#   an ordinary word      the agent only where the transcriber gave it a capital inside a sentence AND
#                         an agent's verb or noun stands right beside it: "buff Mix", "Vice ult", never
#                         "a bit of a mix up", "Miami Vice" or "vice versa"
AGENT_NONWORDS = {"teho": "Tejo", "tayho": "Tejo"}
AGENT_NAMELIKE = {"Teo": "Tejo", "Gecko": "Gekko"}
AGENT_WORDS = {"Mix": "Miks", "Vice": "Vyse"}
_AGENT_TALK = re.compile(
    r"\b(?:agents?|meta|buff\w*|nerf\w*|rework\w*|ults?|ultimates?|abilit(?:y|ies)|comps?|"
    r"initiators?|controllers?|duelists?|smokers?|instalock\w*|one[- ]trick\w*|"
    r"jett|raze|yoru|phoenix|reyna|waylay|omen|brim(?:stone)?|astra|clove|viper|sova|breach|skye|"
    r"kay/?o|gekko|tejo|killjoy|cypher|deadlock|vyse|miks)\b", re.I)
_AGENT_BEFORE = (r"(?:buff|nerf|rework|play|pick|main|lock|instalock|one[- ]trick)"
                 r"(?:s|ed|ing)?(?:\s+(?:more|some|a|the))?\s+")
_AGENT_AFTER = (r"(?:['’]s)?\s+(?:ults?|ultimate|mains?|players?|flash(?:es)?|smokes?|wall|kit|util\w*|"
                r"buffs?|nerfs?|comps?|meta|in\s+ranked|(?:first\s+)?came\s+out)\b")


def repair_agent_names(text: str, context: str = "") -> tuple[str, list[str]]:
    """Put right an agent's name the transcriber wrote as another word.

    `context` is more of the same card (the quote, already repaired, for its lead-in): it can show
    the text is about agents, and is never changed.
    """
    corrections: list[str] = []
    out = text
    around = f"{text}\n{context}"
    for wrong, right in AGENT_NONWORDS.items():
        new = re.sub(rf"(?<![\w-]){wrong}(?![\w-])", right, out, flags=re.I)
        if new != out:
            corrections.append(f"{wrong} → {right}")
            out = new
    if _AGENT_TALK.search(around):
        for wrong, right in AGENT_NAMELIKE.items():
            new = re.sub(rf"(?<![\w-]){wrong}(?![\w-])", right, out)
            if new != out:
                corrections.append(f"{wrong} → {right}")
                out = new
    for wrong, right in AGENT_WORDS.items():
        beside = re.compile(rf"\b{_AGENT_BEFORE}{wrong}\b|(?<=[a-z,] ){wrong}{_AGENT_AFTER}")
        if not beside.search(around) and not re.search(rf"\b{right}\b", context):
            continue
        new = re.sub(rf"(?<![\w-])(?<!Miami ){wrong}(?![\w-])(?!\s+(?:up|it|of|versa|City|President)\b)", right, out)
        if new != out:
            corrections.append(f"{wrong} → {right}")
            out = new
    return out, corrections


def repair_vocabulary(text: str) -> tuple[str, list[str]]:
    """Fix mangled agent, weapon, and role words.

    Unlike player names these need no corroboration: they are fixed game
    vocabulary with no ambiguity. "Asteroon" is not a person anywhere, so
    reading it as Astra cannot put a name in someone's mouth.

    Casing-only changes are applied silently — presentation, not word choice —
    while real word changes are logged so the auditor replays them.
    """
    corrections: list[str] = []
    out = text
    for wrong, right in sorted(VOCAB_MANGLINGS.items(), key=lambda kv: -len(kv[0])):
        pattern = re.compile(rf"(?<![\w-]){re.escape(wrong)}(?![\w-])", re.I)
        if not pattern.search(out):
            continue
        new = pattern.sub(right, out)
        if new != out:
            # Only log when the letters changed, not merely their case.
            if new.lower() != out.lower():
                corrections.append(f"{wrong} → {right}")
            out = new
    out, agent_notes = repair_agent_names(out)
    corrections.extend(agent_notes)
    return out, corrections


def team_flag(name: str) -> str:
    """Confirmed flag for a team form, or empty.

    Same rule as people: a flag is emitted only when the roster verified it.
    VARREL is a Yokohama org, so it carries 🇯🇵 even with a Korean roster —
    the flag belongs to the organisation, not the players.
    """
    needle = _fold_accents((name or "").strip().lower())
    for code, team in load_roster().get("teams", {}).items():
        forms = {code.lower(), (team.get("name") or "").lower()} | {
            a.lower() for a in team.get("aliases", [])
        }
        forms = {_fold_accents(f) for f in forms if f}
        if needle in forms and team.get("verified"):
            return team.get("flag") or ""
    return ""


_FLAG_PAIR = "[\U0001F1E6-\U0001F1FF]{2}"


def correct_decided_team_flags(text: str) -> str:
    """Put a decided team flag where an older card carries another one.

    Cards keep the text they were cut with, so a batch cut before a flag decision still reads
    "Team Liquid 🇳🇱" on the next deck. Only teams whose roster.json entry carries
    `flag_decided` are touched, and only a flag sitting right after the team's name.
    """
    if not text or not re.search(_FLAG_PAIR, text):
        return text
    for code, team in load_roster().get("teams", {}).items():
        flag = team.get("flag") or ""
        if not team.get("flag_decided") or not flag:
            continue
        forms = {code, team.get("name") or ""} | set(team.get("aliases") or [])
        for form in sorted((f for f in forms if f), key=len, reverse=True):
            pattern = re.compile(
                rf"(\b{re.escape(form)}\b(?:\s+(?:Esports|Esport|Gaming))?\s*)({_FLAG_PAIR})",
                re.IGNORECASE)
            text = pattern.sub(lambda m: m.group(1) + (flag if m.group(2) != flag else m.group(2)), text)
    return text


def annotate_players_with_flags(
    text: str, already_flagged: set[str] | None = None
) -> tuple[str, list[str], set[str]]:
    """Append a confirmed flag after each roster player named in the text.

    Team flags were annotated from the start but player flags never were, so a
    lead-in read "on Verno copying strategies" while the roster had known him
    as 🇺🇸 all along. Same rules as teams: verified flags only, one flag per
    person per card, longest form first, and a name already followed by an
    emoji is left alone.

    Handles that are ordinary English are skipped entirely here — flagging
    "leaf 🇺🇸" inside "turn over a new leaf" would be worse than no flag.
    """
    notes: list[str] = []
    flagged: set[str] = set(already_flagged or set())
    out = text
    flagged_spans: list[tuple[int, int]] = []

    candidates: list[tuple[str, str]] = []
    word_handles: list[tuple[str, str]] = []
    for entry in load_roster().get("players", []):
        handle = entry.get("handle", "")
        if len(handle) < 3:
            continue
        if not entry.get("flag_verified") or not entry.get("flag"):
            continue
        if handle.lower() in HANDLES_THAT_ARE_WORDS:
            word_handles.append((handle, entry["flag"]))
        else:
            candidates.append((handle, entry["flag"]))

    # A handle that is also an English word only earns a flag where THIS text
    # uses it like a name: "leaf is popping off" yes, "turn over a new leaf" no.
    for handle, flag in word_handles:
        if re.search(
            rf"(?<![\w-]){re.escape(handle)}(?![\w-])\s*"
            rf"(?:['\u2019]s\b|is\b|was\b|has\b|had\b|played\b|went\b|goes\b|"
            rf"popped\b|plays\b|with\b|and\b|vs\b|versus\b)",
            text,
            re.I,
        ):
            candidates.append((handle, flag))

    for handle, flag in sorted(candidates, key=lambda hf: -len(hf[0])):
        if handle in flagged:
            continue
        pattern = re.compile(
            rf"(?<![\w-]){re.escape(handle)}(?![\w-])"
            rf"(?!\s*['\u2019]?s?\s*[\U0001F1E6-\U0001F1FF])",
            re.I,
        )
        match = pattern.search(out)
        if not match:
            continue
        if any(s <= match.start() < e for s, e in flagged_spans):
            continue

        start, end = match.span()
        replacement = f"{match.group(0)} {flag}"
        out = out[:start] + replacement + out[end:]
        flagged_spans.append((start, start + len(replacement)))
        flagged.add(handle)

    return out, notes, flagged


def _edit_distance_one(left: str, right: str) -> bool:
    """True when one insertion, deletion or substitution separates the two."""
    if left == right or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) == 1
    short, long = (left, right) if len(left) < len(right) else (right, left)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


@lru_cache(maxsize=1)
def _ambiguous_name_forms() -> frozenset[str]:
    """Spoken forms that cannot be pinned to one nationality.

    A form goes ambiguous two ways, and the second is the one that bit us:

    1. Two rostered people answer to the same form. Exactly one does —
       `rose` is Rose 🇮🇳 and also BBL's Rosé 🇹🇷.

    2. The form matches one person EXACTLY while sitting one character away
       from an ACTIVE pro carrying a different flag. An exact lookup calls
       these unambiguous and flags them with full confidence, which is how
       "they have king Sato" earns 🇨🇦: the roster's only `king` is a teamless
       Canadian, and the speaker means LEV's Chilean kiNgg. 148 forms are in
       this class — david/DaviH, hato/Sato, exy/OXY, goaster/Boaster,
       athan/Ethan, cender/C1ndeR.

    Case 2 only counts when the exact match has NO current team and the near
    neighbour has one. Where the exact match is itself an active pro the
    speaker is taken at their word: `Ethan` is Ethan, never Athan. The cost of
    being wrong here is a real person's nationality on someone else's quote,
    so an ambiguous form earns no flag and a VERIFY note instead of a guess.
    """
    flagged = [
        entry for entry in load_roster().get("players", [])
        if is_player_entry(entry)
        and entry.get("flag_verified") and entry.get("flag")
    ]
    by_form: dict[str, list[dict]] = {}
    for entry in flagged:
        forms = {(entry.get("handle") or "").strip().lower()}
        forms |= {a.strip().lower() for a in (entry.get("aliases") or [])}
        for form in forms:
            if form:
                by_form.setdefault(form, []).append(entry)

    active = [entry for entry in flagged if (entry.get("team") or "").strip()]
    ambiguous: set[str] = set()
    for form, owners in by_form.items():
        if len(form) < 3:
            continue
        flags = {owner["flag"] for owner in owners}
        if len(flags) > 1:
            ambiguous.add(form)
            continue
        if any((owner.get("team") or "").strip() for owner in owners):
            continue  # an active pro answers to this exactly; believe them
        for pro in active:
            handle = (pro.get("handle") or "").strip().lower()
            if pro["flag"] not in flags and _edit_distance_one(form, handle):
                ambiguous.add(form)
                break
    return frozenset(ambiguous)


def annotate_named_players(
    text: str, already_flagged: set[str] | None = None
) -> tuple[str, list[str], set[str]]:
    """Append a confirmed flag after each player the text actually names.

    George's complaint, 20 October: "we need to make sure the ai knows when the
    streamers are talking about players with their correct spelling and
    nationality". Teams had carried flags inside the quote since the start and
    players never had, because nothing called `annotate_players_with_flags` —
    it had no caller in the whole history of this repo. So `Sato` shipped bare
    while `LEV` beside him shipped 🇦🇷.

    Detection is `named_player_handles`' grammar, not that function's own
    candidate loop. Replaying the loop over the 2,712 stored cards put flags on
    267 of them and 59% of the insertions landed on handles the repo itself
    classifies as ordinary English: "Let 🇧🇷's just face it", "lie to you 🇭🇰",
    "people have ever 🇰🇷 played", "moved to Val 🇲🇽" (Valorant), and 🇦🇷 on the
    AGENT Neon. Widening the word lists only blocks a fifth of that, so the
    gate is the grammar one casing already uses — the house rule is to bound
    these rails by grammar, never by esports vocabulary.

    Three further exclusions, each measured rather than assumed:
      * agent names, because Neon 🇦🇷 LEV and skye 🇸🇬 TS are real current-team
        players AND game characters, so no word list can separate them;
      * ambiguous forms, see `_ambiguous_name_forms`;
      * a form touching `*`, because the lookbehind that shipped treats an
        asterisk as a word boundary and turned "he was f**king with me" into
        "f**king 🇨🇦 with me" — 139 censored tokens across 51 of 402 VODs.

    One flag per person per card, longest form first, and a name already
    followed by a flag is left alone. `already_flagged` chains lead-in to body
    so one card never carries the same person's flag twice.
    """
    notes: list[str] = []
    flagged: set[str] = set(already_flagged or set())
    out = text or ""
    if not out.strip():
        return out, notes, flagged

    named = named_player_handles(out)
    ambiguous = _ambiguous_name_forms()
    # Candidates are the HAND-VERIFIED people only, never the bulk import.
    #
    # player_flags.json layers 3,337 Liquipedia nationality rows under the 456
    # people in config/roster.json, and its own header says why it exists:
    # to fill in a flag for somebody the roster already knows. It was never a
    # list of people to go looking for. Detecting against all 3,793 is what
    # produced "everyone was like, hype 🇱🇹", "Cuz 🇰🇷", "China Or Asia 🇵🇪" and
    # "add like a Lucio 🇫🇷 character" — hype, cuz, asia and lucio are all
    # import-only rows with no team, no role and no verification, while every
    # name George actually wants flagged (valyn, Sato, OXY, Jamppi, Asuna,
    # TenZ, stax) is hand-verified. The split is clean, which no dictionary or
    # word-frequency threshold managed: asuna appears in 20% of VODs and cuz
    # in 22%, so usage cannot tell them apart. Provenance can.
    #
    # `verified` rather than a current team, because TenZ and FNS carry no
    # team and are two of the most-named people on the deck.
    by_handle = {
        (entry.get("handle") or "").strip(): entry
        for entry in load_roster().get("players", [])
        if entry.get("verified")
    }

    flagged_spans: list[tuple[int, int]] = []
    for handle in sorted(named, key=len, reverse=True):
        if handle in flagged:
            continue
        entry = by_handle.get(handle) or {}
        flag = entry.get("flag") or ""
        if not entry.get("flag_verified") or not flag:
            continue
        lowered = handle.lower()
        if lowered in AGENT_NAMES:
            # Riot named a character after a player, or the other way round.
            # Say so rather than dropping the person silently.
            notes.append(
                f"'{handle}' is both a player and an agent — no flag added; "
                f"confirm which one the speaker meant"
            )
            continue
        if lowered in ambiguous:
            notes.append(
                f"'{handle}' could be more than one player — no flag added; "
                f"confirm the nationality before posting"
            )
            continue
        # `*` is not \w, so the shipped lookbehind matched inside masked
        # profanity. Require plain word edges on both sides.
        pattern = re.compile(
            rf"(?<![\w*-]){re.escape(handle)}(?![\w*-])"
            rf"(?!\s*['’]?s?\s*[\U0001F1E6-\U0001F1FF])",
            re.I,
        )
        match = pattern.search(out)
        if not match:
            continue
        if any(s <= match.start() < e for s, e in flagged_spans):
            continue
        start, end = match.span()
        replacement = f"{match.group(0)} {flag}"
        out = out[:start] + replacement + out[end:]
        flagged_spans.append((start, start + len(replacement)))
        flagged.add(handle)

    return out, notes, flagged


def roster_reference(text: str, limit: int = 40) -> list[dict]:
    """The people plausibly discussed in this transcript, for the model to read.

    The model has never been told who exists. That is why a card could ship
    "they have king Sato": the transcriber heard LEV's Chilean kiNgg as "king",
    and nothing downstream can safely tell that from the teamless Canadian
    `King` one letter away. A model reading the surrounding conversation can.

    Selection is narrow on purpose. 456 hand-verified people is far too many to
    paste into a prompt, and supplying names is not free: BASE_PROMPT carries a
    measured warning that giving the model material makes it write to the
    material instead of copying the transcript. So this offers only

      * people this chunk already names, and
      * people on a team this chunk names,

    and never an ordinary-English handle unless the text uses it like a name,
    because handing the model "something" and "nothing" as rostered players is
    how a reference list becomes a fabrication source.
    """
    haystack = text or ""
    if not haystack.strip():
        return []
    lowered = haystack.lower()
    present_words = {w for w in re.findall(r"[a-z0-9_]+", lowered)}

    teams_named: set[str] = set()
    for code, team in load_roster().get("teams", {}).items():
        forms = {code.lower(), (team.get("name") or "").lower()} | {
            a.lower() for a in (team.get("aliases") or [])
        }
        for form in forms:
            if form and len(form) >= 2 and re.search(
                rf"(?<![\w*-]){re.escape(form)}(?![\w*-])", lowered
            ):
                teams_named.add(code)
                break

    people = [
        entry for entry in load_roster().get("players", [])
        if entry.get("verified") and is_player_entry(entry)
        and len((entry.get("handle") or "").strip()) >= 3
        and entry.get("flag_verified") and entry.get("flag")
        and (entry.get("handle") or "").strip().lower() not in AGENT_NAMES
    ]

    def row_for(entry: dict) -> dict:
        handle = (entry.get("handle") or "").strip()
        return {
            "handle": handle,
            "flag": entry.get("flag") or "",
            "team": (entry.get("team") or "").strip(),
            # Said plainly rather than withheld. Dropping these hid the real
            # OXY — `oxy` is an English word, so "and OXY separate" failed the
            # grammar gate and the model was never offered the one person
            # George asked about. Handing the model the ambiguity is the point:
            # judging "OXY" against "they've done nothing" is exactly what it
            # can do and a regex cannot.
            "also_a_word": handle.lower() in HANDLES_THAT_ARE_WORDS,
        }

    named: list[dict] = []
    named_teams: set[str] = set()
    for entry in people:
        forms = {(entry.get("handle") or "").strip().lower()}
        forms |= {a.lower() for a in (entry.get("aliases") or [])}
        if present_words & forms:
            named.append(row_for(entry))
            if (entry.get("team") or "").strip():
                named_teams.add((entry.get("team") or "").strip())

    # Teammates of anybody named, and of any team named. A mangled handle is
    # most often resolved by the company it keeps: "king" beside Sato is LEV's
    # kiNgg, and without LEV's roster in front of it the model cannot say so.
    # Sato's team is never written in George's sentence, so keying only on
    # team names withheld the one row that answers it.
    wanted_teams = named_teams | teams_named
    already = {row["handle"] for row in named}
    teammates = [
        row_for(entry) for entry in people
        if (entry.get("team") or "").strip() in wanted_teams
        and (entry.get("handle") or "").strip() not in already
    ]

    out = named[:limit]
    if len(out) < limit:
        out += teammates[: limit - len(out)]
    return out


# A place, not a person. "in Berlin", "for Shanghai", "to Iceland" — the frame
# a preposition of place puts a capitalised word in, which is the one shape that
# separates a venue from a handle without asking what the word means.
#
# Only ever consulted for handles that are ordinary English words, so the cost is
# bounded by that list and not by the roster. Measured over the 727 cards of the
# fourteen archived decks to 2 November 2026: four occurrences, every one of them
# a place rather than a person — "from Neon prison", "go for something", "talk to
# nobody", and the Berlin card below.
_PLACE_FRAME = re.compile(r"\b(?:in|at|for|to|from)\s+$", re.I)


def _reads_as_a_place(spoken: str, body: str) -> bool:
    """True when every mention of `spoken` in the body sits in a place frame.

    Every mention, not the first: a quote that says "Berlin" twice and uses it as
    a name once is naming a person, and the flag belongs on it.
    """
    mentions = list(re.finditer(
        rf"(?<![\w-]){re.escape(spoken)}(?![\w-])", body or "", re.I))
    if not mentions:
        return False
    return all(_PLACE_FRAME.search((body or "")[:m.start()]) for m in mentions)


def validated_identifications(
    people: object, body: str
) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Keep only the model's identifications the roster and the text support.

    The model IDENTIFIES; it never edits. `trusted_quote_repairs` puts it
    plainly — "The card's corrections field is untrusted input. It may document
    a repair, but it cannot authorize one" — and that property is the auditor's
    whole value, so an identification buys a FLAG on the speaker's own word and
    nothing else. The word stays as said, which is also what the verbatim
    contract requires: a model that rewrites "king" to "kiNgg" in the quote
    fails the token compare, while the card that keeps "king" and adds 🇨🇱
    passes, because audit.meaningful strips flags.

    Returns the accepted (spoken, handle, flag) triples and a note for each
    one, so every identification is visible on the card rather than applied
    behind the reader's back.
    """
    if not isinstance(people, (list, tuple)):
        return [], []
    by_handle = {
        (entry.get("handle") or "").strip().lower(): entry
        for entry in load_roster().get("players", [])
        if entry.get("verified")
    }
    accepted: list[tuple[str, str, str]] = []
    notes: list[str] = []
    seen: set[str] = set()
    for item in people:
        if len(accepted) >= 4:
            break  # a quote naming five mangled people is not a quote
        if not isinstance(item, dict):
            continue
        spoken = str(item.get("spoken") or "").strip()
        handle = str(item.get("handle") or "").strip()
        if not spoken or not handle or len(spoken) < 3:
            continue
        # A handle is ONE word. On two of thirty measured windows the model
        # returned a whole sentence here — "Okay, you know what, the gun is
        # like randomly really good..." mapped to TenZ — and because that
        # sentence really is in the body, every other check passed and the
        # card would have carried 🇨🇦 after a full stop.
        if not re.fullmatch(r"[\w'’./-]{3,24}", spoken):
            continue
        entry = by_handle.get(handle.lower())
        if entry is None:
            continue  # not a hand-verified person; the model invented or guessed
        flag = entry.get("flag") or ""
        if not entry.get("flag_verified") or not flag:
            continue
        if handle.lower() in AGENT_NAMES or spoken.lower() in AGENT_NAMES:
            continue
        if spoken.lower() in _FUNCTION_WORD_HANDLES:
            continue  # "who", "you", "her" are never a person on this desk
        # A handle that is also ordinary English is gated in
        # annotate_players_with_flags — "leaf 🇺🇸" inside "turn over a new leaf"
        # would be worse than no flag — and that gate was simply missing here, so
        # this rail published what the deterministic rail had already refused.
        # George's deck of 2 November 2026, card 3, under Sliggy's byline:
        #
        #     "Probably the qualifier for Berlin 🇹🇼."
        #
        # BerLIN is a real, hand-verified Taiwanese player on JDG. The quote is
        # about the qualifier for Masters Berlin, and the card carried no other
        # note at all, because the spoken form and the handle agree once case is
        # folded, so even the "confirm the person" note below was skipped. A
        # German city went out carrying a stranger's nationality inside a
        # verbatim quote.
        #
        # Refusing every ordinary-word handle here would cost the rail the cases
        # it exists for: "and OXY separate" is a bare list position with no
        # grammatical signal, which is precisely what the model is asked for. So
        # the refusal is the narrowest shape that tells them apart, and it is a
        # note rather than a silence, because a model identification the desk
        # overrules is the kind of thing George should see.
        if spoken.lower() in HANDLES_THAT_ARE_WORDS and _reads_as_a_place(spoken, body):
            notes.append(
                f"the model read '{spoken}' as the player "
                f"{display_handle(entry.get('handle') or handle)} {flag}, but the "
                f"quote uses it as a place — no flag was added; if it really is "
                f"the player, add the flag by hand")
            continue
        if spoken.lower() in seen:
            continue
        # The spoken form has to be in the words the transcript authenticated.
        if not re.search(rf"(?<![\w*-]){re.escape(spoken)}(?![\w*-])", body, re.I):
            continue
        seen.add(spoken.lower())
        canonical = display_handle(entry.get("handle") or handle)
        accepted.append((spoken, canonical, flag))
        if spoken.lower() != canonical.lower():
            # Two different notes, because they carry different certainty and
            # the decision differs. "tens" is a hand-verified ALIAS of TenZ in
            # roster.json — 90 of the roster's 188 aliases are transcriber
            # manglings recorded on purpose — so for card 4 of the 4 November
            # deck the desk KNEW who was meant and still said "confirm the
            # person before posting", which names no action. Where the spelling
            # is not a registered alias the identification is the model's word
            # alone, and that has to read differently.
            #
            # Both branches keep the phrase "read it as":
            # test_identified_players.py:92 asserts it, and it is the clause
            # that tells George the model touched this card at all.
            registered = {
                str(alias).strip().lower()
                for alias in (entry.get("aliases") or []) if alias
            }
            if spoken.lower() in registered:
                notes.append(
                    f"the speaker said '{spoken}' and the model read it as "
                    f"{canonical} {flag} — roster.json lists '{spoken}' as a known "
                    f"mis-spelling of {canonical}, so the person is not in doubt, "
                    f"only the spelling is. The quote keeps '{spoken}': post it as "
                    f"it stands if the mis-spelling reads, and drop or re-cut the "
                    f"card if it does not. Do not edit the quote."
                )
            else:
                notes.append(
                    f"the speaker said '{spoken}' and the model read it as "
                    f"{canonical} {flag} on its own word — roster.json does not "
                    f"list '{spoken}' as a spelling of {canonical}. Listen to the "
                    f"clip and confirm it is {canonical} before posting; if it is, "
                    f"the quote still keeps '{spoken}', so drop or re-cut the card "
                    f"rather than correcting it. Do not edit the quote."
                )
    return accepted, notes


def annotate_identified_players(
    text: str,
    identifications: list[tuple[str, str, str]],
    already_flagged: set[str] | None = None,
) -> tuple[str, set[str]]:
    """Flag the people the model identified, without touching a single word.

    This is the half of George's request the deterministic rails cannot reach.
    "and OXY separate" is a bare list position with no grammatical signal, and
    "king" is a mangling that collides with a different nationality — both are
    invisible to a regex and obvious to anybody reading the conversation.
    """
    out = text or ""
    flagged: set[str] = set(already_flagged or set())
    spans: list[tuple[int, int]] = []
    for spoken, canonical, flag in identifications:
        if canonical in flagged:
            continue
        # A pronoun is not a name. 18 Dec 2026: the model identified valyn's "someone like
        # myself" as valyn, and the card read "myself 🇺🇸".
        if (spoken or "").strip().lower() in CLOSED_CLASS_WORDS:
            continue
        pattern = re.compile(
            rf"(?<![\w*-]){re.escape(spoken)}(?![\w*-])"
            rf"(?!\s*['’]?s?\s*[\U0001F1E6-\U0001F1FF])",
            re.I,
        )
        match = pattern.search(out)
        if not match:
            continue
        if any(s <= match.start() < e for s, e in spans):
            continue
        start, end = match.span()
        replacement = f"{match.group(0)} {flag}"
        out = out[:start] + replacement + out[end:]
        spans.append((start, start + len(replacement)))
        flagged.add(canonical)
    return out, flagged


def annotate_teams_with_flags(
    lead_in: str, already_flagged: set[str] | None = None
) -> tuple[str, list[str], set[str]]:
    """Append a confirmed flag after each team named in the text.

    "PRX vs VARREL" -> "PRX 🇸🇬 vs VARREL 🇯🇵". Only verified flags are added,
    a team already followed by an emoji is left alone, and the longest matching
    form wins so "Gen.G Esports" is flagged once rather than twice.

    Teams in `already_flagged` are skipped — the lead-in flags a team first, and
    the quote body should not repeat the same flag on the same card. Returns the
    annotated text, any notes, and the set of teams flagged (including the ones
    passed in), so a caller can chain lead-in then body.
    """
    notes: list[str] = []
    flagged: set[str] = set(already_flagged or set())
    # Longest form first so "Gen.G Esports" is considered before "Gen.G", and
    # the flag lands after the full org name rather than mid-phrase.
    forms = sorted(_team_self_spellings(), key=len, reverse=True)
    out = lead_in
    seen: set[str] = set()
    flagged_spans: list[tuple[int, int]] = []

    for form in forms:
        canonical = _canonical_spelling_of(form)
        if not canonical or canonical in seen:
            continue
        # "(?![.\-]\w)": a team code inside a longer name is not the team. Whisper writes
        # "GEN.G", the code "GEN" matched inside it, and the card read "GEN 🇰🇷.G" (18 Dec 2026).
        pattern = re.compile(
            rf"\b{re.escape(canonical)}\b(?![.\-]\w)(?:\s+(?:Esports|Esport|Gaming|Team))?"
            rf"(?!\s*[\U0001F1E6-\U0001F1FF])"
        )
        match = pattern.search(out)
        if not match:
            continue
        if any(s <= match.start() < e for s, e in flagged_spans):
            seen.add(canonical)
            continue
        if canonical in flagged:
            seen.add(canonical)
            continue

        flag = team_flag(canonical)
        if not flag:
            notes.append(f"{canonical} has no confirmed flag — none shown")
            seen.add(canonical)
            continue

        replacement = f"{match.group(0)} {flag}"
        out = out[: match.start()] + replacement + out[match.end():]
        # A flag inserted before punctuation leaves "BBL 🇹🇷." reading as
        # "BBL . " once the emoji is stripped; keep punctuation attached.
        out = re.sub(r"([\U0001F1E6-\U0001F1FF]{2})\s+([,.!?;:])", r"\1\2", out)
        flagged_spans = [
            (s if s < match.start() else s + len(replacement) - len(match.group(0)),
             e if e < match.start() else e + len(replacement) - len(match.group(0)))
            for s, e in flagged_spans
        ]
        flagged_spans.append((match.start(), match.start() + len(replacement)))
        flagged.add(canonical)
        seen.add(canonical)

    # A flag inserted before punctuation leaves "BBL 🇹🇷." reading as "BBL ."
    # once the emoji is stripped; keep punctuation attached to the name.
    out = re.sub(r"\s+([,.!?;:])", r"\1", out)
    return out, notes, flagged


def is_client(team_code_or_name: str) -> bool:
    """Sentinels and Polymarket are clients; their news gets warm framing."""
    needle = (team_code_or_name or "").strip().lower()
    if "polymarket" in needle:
        return True
    for code, team in load_roster().get("teams", {}).items():
        if not team.get("client"):
            continue
        names = {code.lower(), team.get("name", "").lower()} | {
            a.lower() for a in team.get("aliases", [])
        }
        if needle in names:
            return True
    return False


# ---------------------------------------------------------------- lexicon


def apply_lexicon(text: str, full_transcript: str = "") -> tuple[str, list[str]]:
    """Repair VALORANT vocabulary the captions destroyed.

    `always` entries are not English words, so a hit can only be the mangling.
    `if_confirmed` entries ARE ordinary English, so they only fire when the
    correct spelling appears elsewhere in the same transcript — the document
    itself proves the subject. No proof, no rewrite.
    """
    lexicon = load_lexicon()
    corrections: list[str] = []
    out = text

    for wrong, right in lexicon["always"].items():
        pattern = re.compile(rf"\b{re.escape(wrong)}\b", re.I)
        if pattern.search(out):
            out = pattern.sub(right, out)
            corrections.append(f"{wrong} → {right}")

    haystack = (full_transcript or "").lower()
    for wrong, right in lexicon["if_confirmed"].items():
        pattern = re.compile(rf"\b{re.escape(wrong)}\b", re.I)
        if not pattern.search(out):
            continue
        # Only repair when the correct spelling is proven present elsewhere.
        if re.search(rf"\b{re.escape(right.lower())}\b", haystack):
            out = pattern.sub(right, out)
            corrections.append(f"{wrong} → {right} (confirmed in transcript)")

    return out, corrections


# Caption manglings of PLAYER names, measured from real transcripts rather than
# guessed. Each entry was observed in a VOD, counted, and checked against the
# roster before being added — see worker/find_name_manglings.py.
#
# Split by risk, because the two failure modes are not symmetric:
#   - Writing a player's name where he said an ordinary word is FABRICATION.
#     It survives a verbatim check, because every word on the card really was
#     spoken; only the meaning changed.
#   - Leaving a mangled name alone is merely untidy, and the Verify note tells
#     a human to listen.
# So an ambiguous form is only repaired when the transcript proves that player
# was under discussion.
PLAYER_MANGLINGS = {
    # Unambiguous: not English words, and not any other player's handle.
    "ospas": "aspas",
    "aspaz": "aspas",
    "ospaz": "aspas",
    "digizine": "dgzin",
    "digizin": "dgzin",
    "zekin": "zekken",
    "zeken": "zekken",
    "zekkin": "zekken",
    "mazzino": "Mazino",
    "zexi": "Zexie",
    "jogamo": "jawgemo",
    "sadhak": "saadhak",
    "sadak": "saadhak",
    "kanzin": "cauanzin",
    "cauanzine": "cauanzin",
    "twoease": "tuyz",
    "pancata": "pancada",
    "primmy": "primmie",
    "monyette": "Monyet",
    "jing": "Jinggg",
    "forsaken": "f0rsakeN",
    "patman": "PatMen",
    "cinder": "C1ndeR",
    # Measured in George's deck of 28 September 2026. None of these is an English word or another
    # player's handle, and each appeared as a name in a real card.
    "cryosellz": "Cryocells",
    "cryosells": "Cryocells",
    "boosteo": "Boostio",
    "longship": "Nongshim RedForce",
    "doombro": "d00mbr0s",
    "doom bro": "d00mbr0s",
    "nlg": "NRG",
    "alphier": "Alfajer",
    "yampy": "Jamppi",
    # 27 September 2026, ardiis on Vitality: whisper heard Jamppi as "Yampii" and the card named
    # a player who does not exist. None of these spellings is an English word or another handle.
    "yampii": "Jamppi",
    "yampi": "Jamppi",
    "yamppi": "Jamppi",
    "jampi": "Jamppi",
    "jampii": "Jamppi",
    # 23 October 2026, sliggytv on NRG's roster: the card read "Kiko played
    # well" about a player of that name who does not exist. "kiko" was already
    # here, pointing at Hiko — who left the scene years ago and is on no
    # roster, so corroboration could never arrive and the mangling shipped
    # untouched. keiko is the current NRG player, the only roster handle the
    # form resembles, and "kiko" is not English, so this is the unambiguous
    # tier. A genuine mention of Hiko is unaffected: it is spelled Hiko.
    "kiko": "keiko",
    # 29 October 2026, FNS on the 2027 partnership cascade: "the EU's and like
    # the zekken's, the Oxi, the Crash's". zekken carried a flag because his
    # roster entry lists ASR aliases; OXY and crashies carry `aliases: []`, so
    # both resolved to nobody and shipped flagless on a card that named three
    # players. George: "zekken is correct, but we're missing OXY, crashies".
    #
    # The fix belongs here rather than on the roster entries: OXY and crashies
    # live in config/roster.json, which refresh_roster.py rewrites from vlr, so
    # an alias added there is deleted on the next refresh. The supplement
    # cannot carry it either — load_roster() merges only `flag` and `role` onto
    # a handle the base already has, never aliases.
    #
    # "oxi" is not an English word and no other handle resembles it. Bare
    # "crash" is deliberately NOT here: a crashed game or a crashed server
    # would become a 🇺🇸 flag and pull his photo. The possessive is safe
    # because nothing else in this corpus writes it.
    "oxi": "OXY",
    "oxie": "OXY",
    "crash's": "crashies",
    # 29 October 2026, Sideshow on the LOUD exodus: "There was only a report 24
    # hours ago that Lucho said no to MIBR. I didn't realize he was going to
    # decline loud so quickly as well." George: "he's talking about lukxo".
    #
    # This is the kiko case again, and it belongs in the unconditional tier for
    # the same reason. The ambiguous tier needs the canonical name somewhere in
    # the transcript, and across 32,792 words of that stream "lukxo" appears
    # ZERO times — whisper never once wrote the word a corroborated rule would
    # have been waiting for, so the repair could never fire and the card would
    # keep shipping a player who does not exist.
    #
    # Unambiguous by this table's standard: not English, and no roster handle
    # is "Lucho". It is deliberately NOT a distance rule — "Lucho" sits at edit
    # distance 2 from lukxo 🇧🇷, lucas 🇨🇳 and echo 🇹🇷 alike, so anything
    # tuned on distance would be a coin flip between three nationalities.
    "lucho": "lukxo",
    # 29 October 2026, ardiis comparing two free agents: "i think you'd rather
    # have brawk than veno ... veno always has issues like on his teams whether
    # he's scrapping FNS ... whether MIBR is getting disbanded". George: "veno
    # instead of verno".
    #
    # Unconditional, but NOT because the distance table is clean — an earlier
    # version of this comment claimed Verno was alone at edit distance 1 and
    # that was simply wrong. Zeno 🇸🇬 is also at distance 1. What justifies the
    # entry is everything except the distance: Verno plays for MIBR and the
    # card is about MIBR being disbanded, Zeno is a teamless Liquipedia import
    # nobody on this desk has ever quoted, and v/z is not a mishearing whisper
    # makes. Never cite this entry as evidence that a distance rule would work.
    "veno": "Verno",
    # 29 October 2026. Swept the whole corpus for this bug class rather than
    # waiting to be shown a fifth card. 95 verified players carry aliases the
    # flag path never reads — it iterates handles only — so an alias spelling
    # gets no flag AND no "not in roster.json" note, because roster_name_forms
    # DOES read aliases and silences the warning. A silent miss.
    #
    # Bounded to aliases of 5+ characters with no spaces (the same bar
    # enrich_cards.py already uses), that is 62 candidates, of which exactly
    # three ever appear in 370 cards without their handle beside them. Listing
    # the three by hand beats widening the flag path: it keeps the table
    # auditable and leaves "sac", "tens", "tick" and "mix well" out of it.
    #
    # brock: brawk's real name is Brock Somerhalder, and it is his own roster
    # alias. brawk sits at distance 2 with nothing nearer than 3.
    # valen: valyn's own alias, distance 1, nothing nearer than 3.
    "brock": "brawk",
    "valen": "valyn",
}

def _corroborated(canonical: str, evidence: str) -> bool:
    """Did the transcript name this person somewhere, in any verified form?

    The check used to demand the canonical spelling and nothing else, which is
    how the kiko repair sat dead for weeks: whisper never once wrote the word
    it was waiting for. The same trap caught s0m. Across the 28 October Shanks
    VOD whisper wrote "Sam" 31 times, "Som" twice and "s0m" **zero** times, so
    a rule keyed to "s0m" could never fire on the one stream that needed it.

    A verified alias is the same person, so it corroborates just as well — but
    only when it is written like a name. "Som" is capitalised in both of its
    appearances there ("Fluorescent and Som want me to play Stage 2"), whereas
    a lowercase "som" is whisper mis-splitting "some" or "somewhat". Requiring
    the capital keeps the short aliases from turning sentence noise into a
    person, which is the failure that gives a card the wrong face.
    """
    if re.search(rf"\b{re.escape(canonical)}\b", evidence, re.I):
        return True
    person = find_person(canonical)
    for alias in (person.aliases if person else []):
        alias = (alias or "").strip()
        if len(alias) < 3 or not alias[0].isalpha():
            continue
        # Case-sensitive on the first letter: a name, not a stray fragment.
        if re.search(rf"\b{re.escape(alias[0].upper())}{re.escape(alias[1:])}\b", evidence):
            return True
    return False


# Ambiguous: also ordinary English, or a legitimate short form. Repaired only
# when the wider transcript mentions the canonical name too.
AMBIGUOUS_PLAYER_MANGLINGS = {
    "david": "d4v41",   # "David" is a name in its own right
    "foxy": "Foxy9",    # a real nickname, and an ordinary adjective
    "neri": "N4RRATE",  # johnqt listing SEN teammates; "Neri" is also a surname
    # NOTE: corroboration requires the canonical spelling somewhere in the
    # transcript. When a name is ALWAYS mangled — whisper never once wrote
    # "N4RRATE" in this VOD — the gate correctly refuses, and the card ships
    # with a Verify note instead. That is the right trade: loosening the gate
    # to catch this would let every ambiguous word through on no evidence.
    "narrate": "N4RRATE",  # the ordinary verb, so corroboration is required
    "leif": "leaf",
    "come": "C0M",
    "shy": "Shyy",
    "less": "Less",
    "heat": "heat",
    # Also from the 28 September deck, but each is an ordinary word too, so these are only repaired
    # when the transcript shows the real name as well.
    "suna": "Asuna",       # "Suna" is a name in its own right
    "texture": "t3xture",  # the English word
    "karen": "Karon",      # a common first name
    "divide": "d4v41",     # the verb
    "general mates": "Gentle Mates",
    "reigns": "RieNs",    # the English word, and a wrestler
    # "kiko" moved to PLAYER_MANGLINGS on 23 October 2026 — see the note there.
    "nitro": "nitr0",     # the ordinary word
    # 28 October 2026. s0m spent an hour on the stream team coming apart and called FNS "John" all
    # the way through — "Why doesn't FNS want to stream?", then "But John also wants to take it
    # somewhat seriously", then "Don't stream, John." FNS is Pujan Mehta, and Pujan is what Whisper
    # heard as John. George: "add the real names as aliases so john matches fns".
    #
    # It stays in the AMBIGUOUS table and nowhere else. John is one of the commonest names in the
    # language; repairing it on sight would rewrite every John any streamer ever mentions. With
    # corroboration it costs nothing and catches the case: s0m said FNS in the same breath.
    "john": "FNS",
    "pujan": "FNS",
    # 29 October 2026, the same shape one streamer over. Shanks spent his
    # "WTF HAPPENED" stream explaining the stream team and called s0m "Sam"
    # throughout — "Sam already messaged me", "I am the one who asked Sam to
    # play", "if Sam wanted to be a pro player, he'd probably be on NRG right
    # now". George: "sam in context is s0m".
    #
    # Ambiguous for two reasons, either of which would be enough. Sam is an
    # ordinary given name, and it is also a roster handle in its own right —
    # find_person("Sam") returns a Mexican player, so an unconditional repair
    # would not merely over-fire, it would hand cards another man's flag and
    # his face. Corroboration is what separates them: this VOD names Som, the
    # Mexican Sam's stream does not.
    "sam": "s0m",
    # Whisper has three spellings for yay and writes the real one only when
    # chat says it: across the 28 October Shanks VOD he is "Ye" in speech
    # ("it's kind of fucked for Ye", "Ye's the GOAT"), "Yei" on the card that
    # shipped, and "Yacer" once. Corroborated rather than unconditional
    # because the crowd here is dense — "Yei" sits at edit distance 2 from
    # Bai 🇨🇳, Beni 🇩🇪, KEY 🇹🇷, Kai 🇨🇳 and Meiy 🇯🇵 alike, and none of them
    # is further away than the right answer. Bare "ye" is left out at any
    # tier: two letters of ordinary English is not a name.
    "yei": "yay",
    "yacer": "yay",
    # skuba's own roster alias, found by the same 29 October sweep. It is here
    # rather than the unconditional tier for one reason: unlike brock and
    # valen, "scuba" is an ordinary English word, and a streamer saying they
    # went scuba diving must not acquire an American flag and his face.
    "scuba": "skuba",
}


def repair_player_names(
    text: str, full_transcript: str = ""
) -> tuple[str, list[str]]:
    """Restore player names the captions destroyed.

    Casing is preserved from the roster's own spelling, so f0rsakeN keeps its
    form. Ambiguous forms need the canonical name to appear elsewhere in the
    stream before they are touched.
    """
    corrections: list[str] = []
    out = text
    evidence = f"{text}\n{full_transcript}"

    for wrong, right in sorted(PLAYER_MANGLINGS.items(), key=lambda kv: -len(kv[0])):
        pattern = re.compile(rf"\b{re.escape(wrong)}\b", re.I)
        if pattern.search(out):
            out = pattern.sub(right, out)
            corrections.append(f"{wrong} → {right}")

    for wrong, right in sorted(
        AMBIGUOUS_PLAYER_MANGLINGS.items(), key=lambda kv: -len(kv[0])
    ):
        if wrong == right.lower():
            continue  # already correct; nothing to repair
        if not _corroborated(right, evidence):
            continue  # no corroboration — the speaker's word stands
        pattern = re.compile(rf"\b{re.escape(wrong)}\b", re.I)
        if pattern.search(out):
            out = pattern.sub(right, out)
            corrections.append(f"{wrong} → {right} (corroborated)")

    return out, corrections


# Caption manglings of team names. These forms are not ordinary English, so a
# hit can only be the mangling — the same standard as the lexicon's `always`
# tier. Every substitution is logged and surfaced in the card's corrections.
TEAM_MANGLINGS = {
    "paper x": "PRX",
    "paperx": "PRX",
    "paper ex": "PRX",
    "paperex": "PRX",
    "paper rex's": "PRX",
    "varyl": "VARREL",
    "varel": "VARREL",
    "varrell": "VARREL",
    "veril": "VARREL",
    "barrel's": "VARREL's",
    "varyl's": "VARREL's",
    "veril's": "VARREL's",
    "sentinel's": "Sentinels",
    "gen g": "Gen.G",
    "geng": "Gen.G",
    "non shim": "Nongshim RedForce",
    # Leviatán. The transcriber reliably writes the English sea-monster
    # spelling, and the accent is dropped by nearly every caption. Both are
    # impossible spellings of the org, so both are repaired — including in
    # quote bodies, where "Leviathan" survived until it was noticed in a
    # published card.
    "leviathan": "Leviatán",
    "leviathan's": "Leviatán's",
    "leviatan": "Leviatán",
    "leviatan's": "Leviatán's",
    "levitan": "Leviatán",
    "leviotan": "Leviatán",
    "leviot": "Leviatán",
    # Spoken team shorthand the captions render phonetically. "100 Thieves" is
    # said "hundred thieves", and whisper writes what it hears.
    "100thies": "100T",
    "100 thies": "100T",
    "hundred thieves": "100T",
    "a hundred thieves": "100T",
    "100 thieves'": "100T",
    "nongshim red force": "Nongshim RedForce",
    "detonation focus me": "DetonatioN FocusMe",
    "zeta division": "ZETA DIVISION",
}


# "energy" is the transcriber's reading of NRG, and it is also an ordinary
# English word, so neither tier above can hold it: putting it in the
# unambiguous list would rewrite "the energy in the building", and leaving it
# to corroboration misses the streams where NRG is never spelled correctly at
# all. Across the 2,712-card archive it went out wrong repeatedly — "Still
# probably Energy", "100 Thieves and Energy", and a Coach Mini card on NRG's
# retake habits whose own lead-in said NRG while the quote said Energy.
#
# Two tiers, both narrower than a bare word match:
#   structural — "energy dropping <player>", "and Energy", "versus Energy":
#       positions where the ordinary noun does not fit, so no corroboration
#       is required.
#   corroborated — any other standing use, only when the stream demonstrably
#       talked about NRG, and never after a determiner or possessive, which
#       is where the ordinary noun lives ("their energy", "crowd energy").
_NRG_ROSTER_VERB = (
    r"drop|drops|dropping|dropped|bench|benched|benching|sign|signs|signed|"
    r"signing|releas\w*|cut|cuts|cutting|pick\w*\s+up"
)
_NRG_NOUN_AFTER = r"shift|shifts|drink|drinks|level|levels|bar|bars"
_NRG_STRUCTURAL = re.compile(
    rf"\benergy\b(?=\s+(?:{_NRG_ROSTER_VERB})\b)"
    rf"|(?<=\band\s)\benergy\b(?!\s+(?:{_NRG_NOUN_AFTER}))"
    rf"|(?<=\bprobably\s)\benergy\b(?!\s+(?:{_NRG_NOUN_AFTER}))"
    rf"|(?<=\bversus\s)\benergy\b|(?<=\bvs\s)\benergy\b"
    rf"|(?<=\bagainst\s)\benergy\b",
    re.I,
)
# A determiner, possessive or quantifier in front means the ordinary noun.
_NRG_ORDINARY_BEFORE = (
    r"the|their|his|her|its|our|your|my|this|that|these|those|crowd|"
    r"much|more|less|some|any|no|low|high|good|bad|great|positive|negative|just"
)
_NRG_CORROBORATED = re.compile(
    rf"(?:(\w+)\s+)?\benergy(\'s)?\b(?!\s+(?:{_NRG_NOUN_AFTER}))", re.I
)


def _nrg_corroborated_sub(match: "re.Match[str]") -> str:
    """Rewrite a standing "energy" unless the word before it makes it a noun."""
    before, possessive = match.group(1), match.group(2) or ""
    if before and before.lower() in _NRG_ORDINARY_BEFORE_SET:
        return match.group(0)
    lead = f"{before} " if before else ""
    return f"{lead}NRG{possessive}"


_NRG_ORDINARY_BEFORE_SET = frozenset(_NRG_ORDINARY_BEFORE.split("|"))


def repair_nrg(text: str, evidence: str) -> tuple[str, list[str]]:
    """Rewrite the transcriber's "energy" as NRG where it can only be the org."""
    corrections: list[str] = []
    out, n = _NRG_STRUCTURAL.subn("NRG", text)
    if n:
        corrections.append("energy → NRG")
    if _team_context(evidence, "NRG"):
        out, n = _NRG_CORROBORATED.subn(_nrg_corroborated_sub, out)
        if n and not corrections:
            corrections.append("energy → NRG (corroborated)")
    return out, corrections


# The transcriber styles a team's name the way players style a handle: "L0ud" five times and "Loud"
# never in one Timotino stream, and three cards of 26 December 2026 read "L0ud's ceiling after
# losses". A digit inside a team's name is never how the team spells it, so any one-word team name of
# four letters or more is read back through its digits. A real player's handle (L0udly) and a team
# with a digit of its own (100T, G2, T1, Cloud9) are left alone.
_DIGIT_WORD = re.compile(r"(?<![\w-])(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{4,}(?![\w-])")
_DIGIT_LETTERS = {"0": "o", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b"}


@lru_cache(maxsize=1)
def _plain_team_words() -> dict[str, str]:
    """{letters only, lowercase: published spelling} for the one-word team names."""
    return {form: spelling for form, spelling in _team_self_spellings().items()
            if len(form) >= 4 and form.isalpha() and form.isascii()}


@lru_cache(maxsize=1)
def _known_handles() -> frozenset[str]:
    return frozenset(str(p.get("handle") or "").lower() for p in load_roster().get("players", []))


def repair_digit_teams(text: str) -> tuple[str, list[str]]:
    """L0ud → LOUD, S3ntinels → Sentinels."""
    corrections: list[str] = []

    def right(match: "re.Match[str]") -> str:
        word = match.group(0)
        if word.lower() in _known_handles() or word.lower() in _team_self_spellings():
            return word
        plain = "".join(_DIGIT_LETTERS.get(ch, ch) for ch in word.lower())
        for one in ("i", "l"):
            team = _plain_team_words().get(plain.replace("1", one))
            if team:
                note = f"{word} → {team}"
                if note not in corrections:
                    corrections.append(note)
                return team
        return word

    return _DIGIT_WORD.sub(right, text), corrections


def repair_team_names(text: str, full_transcript: str = "") -> tuple[str, list[str]]:
    """Restore team names the captions destroyed.

    Only mangled forms are repaired. A speaker's own shorthand is never
    expanded: "PRX" stays PRX and "Paper Rex" stays Paper Rex, because which
    one he said is his wording.

    `full_transcript` corroborates ambiguous forms: "barrel's" is ordinary
    English, so it is only read as VARREL when the stream demonstrably talked
    about VARREL. Without that evidence the speaker's word stands.
    """
    out, corrections = repair_digit_teams(text)
    evidence = f"{text}\n{full_transcript}"
    for wrong, right in sorted(TEAM_MANGLINGS.items(), key=lambda kv: -len(kv[0])):
        if wrong in AMBIGUOUS_MANGLINGS and not _team_context(evidence, right):
            continue
        pattern = re.compile(rf"\b{re.escape(wrong)}\b", re.I)
        if pattern.search(out):
            out = pattern.sub(right, out)
            corrections.append(f"{wrong} → {right}")
    out, nrg_notes = repair_nrg(out, evidence)
    corrections.extend(nrg_notes)
    return out, corrections


# Forms that are also ordinary English. Repairing these blindly would put a
# team name where the speaker used a common word, so they need corroboration.
#
# "leviathan" is the sea monster as well as the org. On a VALORANT stream it
# is almost always the team, but "almost always" is how a quote gets a word
# its speaker did not say — so it is repaired only when the surrounding
# transcript also talks about Leviatán.
AMBIGUOUS_MANGLINGS = {"barrel's", "leviathan", "leviathan's"}

# How many uses of an ambiguous form make it a subject rather than a passing
# word. Five is comfortably above conversational use of "leviathan" as English
# and well below mixwell's eleven.
_REPEAT_IS_EVIDENCE = 5


# Handles whose PUBLISHED casing differs from the roster's stored spelling.
# The roster is scraped and lowercases some handles; the editor's shipped cards
# are the reference for how a name is written. @PolymarketVAL publishes
# "JohnQT", not "johnqt".
DISPLAY_CASING = {
    "johnqt": "JohnQT",
    "tenz": "TenZ",
}


def display_handle(handle: str) -> str:
    """The name as the desk publishes it."""
    return DISPLAY_CASING.get(handle.lower(), handle)


def _team_context(text: str, canonical: str) -> bool:
    """True when the text elsewhere clearly refers to this team.

    Corroboration cannot look only for the CORRECT spelling: the reason we are
    here is that the transcriber never produces it. mixwell's Spanish stream
    said "Leviathan" throughout and "Leviatán" never once, so the check could
    not fire and three published cards carried the wrong org name — the exact
    thing the editor corrected by hand.

    So an UNAMBIGUOUS mangling counts as evidence too. "leviotan" or "leviot"
    cannot be anything but the org, and their presence proves the stream is
    talking about the team rather than the sea monster. The ambiguous form
    itself never counts as its own evidence — that would make the check
    vacuous.

    Repetition also counts. mixwell's transcript says "leviathan" eleven times
    and no other variant: there is no unambiguous form to corroborate with,
    but nobody mentions the sea monster eleven times on a VCT watchparty. One
    or two mentions stay ambiguous; a run of them is a subject.
    """
    base = canonical.rstrip("'s")
    if re.search(rf"\b{re.escape(base)}\b", text, re.I):
        return True

    for wrong, right in TEAM_MANGLINGS.items():
        if wrong in AMBIGUOUS_MANGLINGS:
            continue
        if right.rstrip("'s") != base:
            continue
        if re.search(rf"\b{re.escape(wrong)}\b", text, re.I):
            return True

    # Repeated use of the ambiguous form itself, but only in bulk.
    for wrong, right in TEAM_MANGLINGS.items():
        if wrong not in AMBIGUOUS_MANGLINGS or right.rstrip("'s") != base:
            continue
        if len(re.findall(rf"\b{re.escape(wrong)}\b", text, re.I)) >= _REPEAT_IS_EVIDENCE:
            return True
    return False


# Spoken scorelines. Casters and streamers say "two nil" / "two-o"; esports
# copy writes 2-0. This is notation, not word choice — the same class as
# casing — so it does not violate the never-rewrite rule.
_NUMBER_WORDS = {
    "zero": "0", "oh": "0", "o": "0", "nil": "0", "nothing": "0",
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
}
_SCORE_WORD = "|".join(_NUMBER_WORDS)


def normalize_scorelines(text: str) -> tuple[str, list[str]]:
    """'two-o' -> '2-0', 'two nil' -> '2-0', '13 11' stays as written."""
    corrections: list[str] = []
    out = text

    def replace(match: re.Match) -> str:
        left = _NUMBER_WORDS[match.group(1).lower()]
        right = _NUMBER_WORDS[match.group(2).lower()]
        fixed = f"{left}-{right}"
        corrections.append(f"{match.group(0).strip()} → {fixed}")
        return fixed

    # "two-o", "two - o", "two o", "two nil"
    out = re.sub(
        rf"\b({_SCORE_WORD})\s*[-–]\s*({_SCORE_WORD})\b", replace, out, flags=re.I
    )
    out = re.sub(
        rf"\b(two|three|one)\s+(nil|nothing|oh|zero)\b", replace, out, flags=re.I
    )
    # Digit form with a stray space or missing hyphen: "2 - 0" -> "2-0".
    out = re.sub(r"\b(\d{1,2})\s*[-–]\s*(\d{1,2})\b", r"\1-\2", out)
    # A bare "2 0" is only a scoreline in scoreline context — next to a verb of
    # winning/losing, or before a map/series word. "2 3 things" is not a score.
    score_context = (
        r"won|win|winning|lost|lose|losing|beat|up|down|it|"
        r"take|took|going|go|make|made|led|leading|tied"
    )
    out = re.sub(
        rf"\b({score_context})\s+([0-3])\s+([0-3])\b(?!\s*\d)",
        r"\1 \2-\3",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b(1[0-9]|[0-9])\s+(1[0-9]|[0-9])\b(?=\s*(?:on|in|at|map|series)\b)",
        r"\1-\2",
        out,
    )
    return out, corrections


# ------------------------------------------------------------------ casing


def _capitalize_sentences(text: str) -> str:
    """Capitalise the first word of every sentence.

    Casing is presentation, not word choice, so this does not violate the
    never-rewrite rule.
    """
    def fix(match: re.Match) -> str:
        return match.group(1) + match.group(2).upper()

    out = re.sub(r"(^|[.!?]\s+)([a-z])", fix, text)
    return out


# "i", "i'm", "i've", never "i.e." or a letter inside a handle, a link or an "A-i" list.
_LONE_I = re.compile(r"(?<![\w.@/'’-])i(?=(?:['’](?:m|ll|ve|d|ma)\b)?(?![\w@/'’-]|\.\w))")


def capital_i(text: str) -> str:
    """The pronoun as a capital. The transcriber sometimes returns a stretch of speech with no capitals at
    all, and "i don't know how prepared they were" reached the desk that way (Timotino, 26 Dec 2026).
    Only on the finished quote: the rules before it read a capital as the transcriber's own
    (casing_is_dead)."""
    return _LONE_I.sub("I", text or "")


# Player handles that are also ordinary English words. Casing one of these on
# sight turns "he played less matches" into "he played Less matches", which
# reads as a player reference the speaker never made. They are only cased when
# the surrounding text shows that player was actually under discussion.
# Handles that are also ordinary English. Hand-maintaining this list missed 65
# of 81 real collisions — Boaster, Happy, Neon, Chronicle, Cloud, Autumn — so it
# is derived from the system dictionary against the live roster instead, with
# these kept as a floor for handles a dictionary would not carry.
_MANUAL_WORD_HANDLES = {
    # 28 October 2026, added with the player. "yay" is one of the commonest interjections in a
    # stream — "yay we won", "yay, finally" — and the roster now holds a pro called yay. Without
    # this, every cheer in a transcript would be cased and flagged as Jaccob Whiteaker.
    "yay",
    "less", "something", "heat", "shy", "boo", "nats", "may", "will",
    "chore", "mag", "art", "life", "purp", "rain", "sky", "text",
    "leaf", "derke", "crashies", "victor",
    # python:3.11-slim has no system dictionary. These all appeared in one
    # production deck as ordinary words rewritten into stylised player handles:
    # you→YoU, soon→SoOn, ever→EveR, never→NeveR, armor→ArMor,
    # sick→SicK, dark→DarK.
    "you", "who", "soon", "ever", "never", "armor", "esport", "sick", "dark",
    # 19 September: the root cause was the missing dictionary (wamerican is now installed in the image), but
    # these are pinned here too. Each is a roster handle that is an everyday VALORANT word, and the first three
    # are in no dictionary at all. A deck shipped "CrosshaiR", "people think you're Real", "spam is King",
    # "anything can Happen" and "having a Duo".
    "crosshair", "fragger", "nerf", "real", "king", "happen", "duo", "gold", "flash", "spike", "drone",
    "outlaw", "bot",
}


_FUNCTION_WORD_HANDLES = {
    "you", "who", "ever", "never", "soon", "will", "may", "something",
}


@lru_cache(maxsize=1)
def _ordinary_english_floor() -> frozenset[str]:
    """Ordinary English that is never an unverified name.

    unknown_capitalised_names decided this against a hand vocabulary of 628
    words, so every ordinary word missing from it became "'X' is not in
    roster.json — confirm it is a real name" on a card. George's deck of
    4 November 2026 carried 53 of those notes and 32 were words — Instead,
    Quite, Hoping, Acceptable, Shooting, Percentage, Relates, Watching,
    Nowadays, People, States, Road, Fight, Live, Unlucky, Contact — which he
    has to read past to reach the 21 that are real.

    This is a VENDORED list and deliberately not the host dictionary, which is
    the one decision here worth keeping. _handles_that_are_words reads
    /usr/share/dict/words and has to carry a frozen floor beside it because the
    host decides what that file is: web2 on the dev Mac has 234,291 entries,
    wamerican in the production image 104,334, and they disagree about 166
    handles. The same hazard bites harder here, in the opposite direction —
    web2 contains "fluorescence", so a host-dictionary rule would go quiet on
    the Game Changers player the transcriber rendered as "Fluorescence" on the
    dev Mac and keep the note in production. A rare English word standing
    capitalised mid-sentence is usually a name; a common one is usually the
    transcriber's stray capital. Only the common ones belong here, by hand,
    each one measured off a real deck.
    """
    vendored = Path(__file__).with_name("english_floor.json")
    if not vendored.exists():
        return frozenset()
    try:
        return frozenset(
            w.lower() for w in
            json.loads(vendored.read_text(encoding="utf-8")).get("words", [])
            if w
        )
    except (ValueError, OSError):
        return frozenset()  # a damaged floor degrades to the hand vocabulary


# A capital standing in a name's grammatical slot is a name even when it spells
# an ordinary word, so the floor must not clear it. This is the guard for the
# day a player is handled "Contact" or "Live" — both are on the floor, and both
# are plausible handles.
#
# Bound by shape, not by vocabulary. A bare comma is NOT a name slot: it is a
# clause break far more often, and admitting it reported Sunset, Breach and
# Chamber off "For instance, Sunset Gecko" and "Like, Breach was never good".
# "like" is absent for the same reason — these speakers use it as filler several
# times a sentence.
_NAME_SLOT = re.compile(
    r"\b(?:from|about|against|versus|vs|beat|beating|replacing|signed|signing)"
    r"\s+([A-Z][a-zA-Z0-9]{2,})\b"
)
_NAME_POSSESSIVE = re.compile(r"\b([A-Z][a-zA-Z0-9]{2,})['\u2019]s\b")
# A capital joined to another capital by "and" or a comma is a roster being
# listed: "Crashy, Saucy, and Tens", "on OP and Razor". The left-hand token may
# be two characters, because team and agent short names are ("OP", "T1", "G2").
_NAME_LIST = re.compile(
    r"\b[A-Z][a-zA-Z0-9]{1,}\b\s*(?:,\s*|\s+and\s+)([A-Z][a-zA-Z0-9]{2,})\b"
)


def names_in_name_slots(text: str) -> set[str]:
    """Capitalised tokens standing where only a name can stand."""
    out: set[str] = set()
    for pattern in (_NAME_SLOT, _NAME_POSSESSIVE, _NAME_LIST):
        for match in pattern.finditer(text or ""):
            out.add(match.group(1))
    return out


@lru_cache(maxsize=1)
def _never_a_word() -> frozenset[str]:
    """Handles the host dictionary calls English and this corpus does not.

    Listing a handle in `handles` raises the floor; listing it here lowers the
    ceiling. Both are needed because the gate is the file UNION the dictionary,
    so a handle only one host's word list carries can only be settled here.
    """
    vendored = Path(__file__).with_name("word_handles.json")
    try:
        data = json.loads(vendored.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return frozenset()
    return frozenset(h.lower() for h in data.get("not_words", []) if h)


@lru_cache(maxsize=1)
def _roster_player_handles() -> tuple[str, ...]:
    """Every lowercased handle the roster actually spells, malformed rows dropped.

    A hand-edited roster can carry a null row or an integer handle, and this
    gate used to raise on the first one it met. That exception travelled: it
    emptied collect_batches._identity_catalog, which fails closed, so one bad
    line in roster.json made the desk know NOBODY — every player and team form
    gone, with nothing logged. A row that cannot be read is skipped instead.
    """
    out = []
    for entry in load_roster().get("players", []) or []:
        if not isinstance(entry, dict):
            continue
        handle = entry.get("handle", "")
        if isinstance(handle, str) and handle.strip():
            out.append(handle.strip().lower())
    return tuple(out)


@lru_cache(maxsize=1)
def _handles_that_are_words() -> frozenset[str]:
    """Roster handles that collide with ordinary English.

    Casing or flagging one of these on sight invents a player reference the
    speaker never made: "turn over a new leaf 🇺🇸". Both operations require
    name-like context for anything in this set.
    """
    found = set(_MANUAL_WORD_HANDLES)
    # Vendored floor. This function's real input used to be whichever word
    # list the HOST happened to ship: web2 on the dev Mac (234,291 entries),
    # wamerican in the production image (104,334). They disagree about 166
    # handles — OXY among them — so the same card gated differently depending
    # on which machine composed it, and no measurement taken here described
    # what shipped. word_handles.json freezes the hand-verified handles that
    # are ordinary English so both hosts start from the same floor.
    vendored = Path(__file__).with_name("word_handles.json")
    if vendored.exists():
        try:
            found |= {
                h.lower() for h in
                json.loads(vendored.read_text(encoding="utf-8")).get("handles", [])
                if h
            }
        except (ValueError, OSError):
            pass  # a damaged floor must not take the dictionary down with it
    for path in ("/usr/share/dict/words", "/usr/dict/words"):
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                english = {line.strip().lower() for line in fh if len(line.strip()) >= 3}
            break
        except OSError:
            continue
    else:
        # No dictionary on this host: the manual floor still applies, so the
        # behaviour degrades to the old hand-list rather than to nothing.
        return frozenset(found)

    for handle in _roster_player_handles():
        if len(handle) >= 3 and handle in english:
            found.add(handle)

    # Subtract the explicit ungate list. See word_handles.json's `not_words`:
    # a handle the dictionary calls a word but this corpus never does.
    found -= _never_a_word()

    # The system dictionary carries base forms only: "feel" is in it, "feels"
    # is not. A player is handled "Feels", so an ordinary sentence — "every map
    # feels bad" — was cased to "every map Feels bad" and shipped, reading as a
    # reference to a Mexican player who was never mentioned.
    #
    # So a handle also counts as an English word when stripping a regular
    # inflection leaves one.
    for handle in _roster_player_handles():
        if len(handle) < 4 or handle in found:
            continue
        stems = set()
        if handle.endswith("s"):
            stems.add(handle[:-1])
        if handle.endswith("es"):
            stems.add(handle[:-2])
        if handle.endswith("ed"):
            stems.update({handle[:-1], handle[:-2]})
        if handle.endswith("ing"):
            stems.update({handle[:-3], handle[:-3] + "e"})
        if stems & english:
            found.add(handle)
    return frozenset(found)


class _WordHandles:
    """Lazy set so module import does not read the dictionary."""

    def __contains__(self, item: object) -> bool:
        return str(item).lower() in _handles_that_are_words()

    def __iter__(self):
        return iter(_handles_that_are_words())


HANDLES_THAT_ARE_WORDS = _WordHandles()


def _word_handle_plays_like_name(handle: str, entry: dict, text: str) -> bool:
    """Apply the same high-signal grammar used by player-handle casing."""
    preceded_by_determiner = re.search(
        rf"\b(?:my|your|his|her|its|our|their|the|a|an|this|that|"
        rf"these|those|every|each|some|any|no)\s+{re.escape(handle)}\b",
        text,
        re.I,
    )
    if preceded_by_determiner:
        return False
    used_as_plain_english = re.search(
        rf"\b(?:to|at|from|into|onto|about|with|for|go|goes|going|"
        rf"went|come|comes|came|get|gets|got|stay|stays|stayed|"
        rf"back|inside|outside)\s+{re.escape(handle)}\b",
        text,
        re.I,
    )
    if used_as_plain_english:
        return False
    roster_team = (entry.get("team") or "").strip()
    explicit_person = re.search(
        rf"\b(?:player|teammate|coach)\s+{re.escape(handle)}\b", text, re.I
    )
    explicitly_named_person = re.search(
        rf"\b(?:player|teammate|coach)\s+(?:named|called)\s+"
        rf"{re.escape(handle)}\b",
        text,
        re.I,
    )
    roster_team_context = roster_team and re.search(
        rf"\b{re.escape(handle)}\b.{{0,40}}\b(?:for|on|with)\s+"
        rf"{re.escape(roster_team)}\b",
        text,
        re.I,
    )
    if (
        handle.lower() in _FUNCTION_WORD_HANDLES
        and not explicitly_named_person
        and not roster_team_context
    ):
        return False
    return bool(
        any(
            (
                re.search(
                    rf"\b{re.escape(handle)}\b\s*(?:'s\b|joined\b|signed\b|"
                    rf"benched\b|retired\b|left\b|clutched\b|top[- ]?fragged\b|"
                    rf"popped off\b)",
                    text,
                    re.I,
                ),
                re.search(
                    rf"\b{re.escape(handle)}\b.{{0,40}}\b(?:valuable|important|"
                    rf"essential|critical)\b.{{0,24}}\b(?:team|roster)\b",
                    text,
                    re.I,
                ),
                explicit_person,
                explicitly_named_person,
                roster_team_context,
            )
        )
    )


def apply_casing(text: str, full_transcript: str = "") -> str:
    """Sentence casing, then restore roster and vocabulary spellings.

    The roster's own spelling wins over sentence casing: f0rsakeN keeps its
    lowercase f at the start of a sentence, and prx becomes PRX.

    Teams are CASED, never EXPANDED. "everyone is a prx fan" becomes
    "everyone is a PRX fan", never "a Paper Rex fan" — whether a speaker says
    PRX or Paper Rex is his wording, not ours.
    """
    out = _capitalize_sentences(text)

    # Case each team form to its own canonical spelling. A form only ever maps
    # to itself, so no shorthand is ever swapped for a longer name.
    for form in sorted(team_forms(), key=len, reverse=True):
        canonical_self = _canonical_spelling_of(form)
        if canonical_self is None:
            continue
        # A hyphen is a word boundary to \b, so "low-key" matched the team KEY
        # and shipped as "low-KEY". Require a real gap on both sides: a team
        # abbreviation is its own word, never half a hyphenated one.
        out = re.sub(
            rf"(?<![\w-]){re.escape(form)}(?![\w-])",
            canonical_self,
            out,
            flags=re.I,
        )

    # Player handles exactly as the roster spells them — applied last so a
    # stylised handle survives sentence casing.
    #
    # Only handles that actually APPEAR in this text are considered. The loop
    # used to run two regexes against every one of 3,732 roster entries on
    # every call, which cost 331 ms per card — minutes across a deck, and the
    # single hottest thing in the pipeline. Tokenising the text first turns
    # 3,732 regex passes into a set lookup over the ~40 words present.
    present = {w.lower() for w in re.findall(r"[A-Za-z0-9_]+", out)}
    for entry in load_roster().get("players", []):
        handle = entry.get("handle", "")
        if len(handle) < 3 or handle.lower() not in present:
            continue
        if (
            handle.lower() in HANDLES_THAT_ARE_WORDS
            and not _word_handle_plays_like_name(handle, entry, out)
        ):
            continue
        # Same hyphen problem as team forms: \b treats "-" as a boundary, so
        # the BBL player KEY matched inside "low-key" and shipped "low-KEY".
        out = re.sub(
            rf"(?<![\w-]){re.escape(handle)}(?![\w-])", handle, out, flags=re.I
        )

    # Event and map vocabulary. "Split" is also an ordinary word ("this split",
    # "split the site"), so it is only cased when it reads as the map.
    for term in ("Champs", "Champions", "Masters", "Icebox", "Ascent", "Haven",
                 "Bind", "Lotus", "Sunset", "Abyss", "Breeze", "Fracture",
                 "Pearl", "Corrode", "VCT", "Valorant"):
        out = re.sub(rf"\b{re.escape(term)}\b", term, out, flags=re.I)

    out = re.sub(r"\b(on|at|played)\s+split\b", lambda m: f"{m.group(1)} Split", out, flags=re.I)

    return out


def named_player_handles(text: str) -> set[str]:
    """Return player handles actually used as names in card text.

    Casing runs first, then ordinary-word handles must satisfy the same context
    rule as the casing pass. This keeps grammar such as ``who joined the team``
    out of the external player-name verifier.
    """
    cased = apply_casing(text or "")
    present = {word.lower() for word in re.findall(r"[A-Za-z0-9_]+", cased)}
    found: set[str] = set()
    for entry in load_roster().get("players", []):
        if not is_player_entry(entry):
            continue
        handle = (entry.get("handle") or "").strip()
        if len(handle) < 3 or handle.lower() not in present:
            continue
        # `*` is not a \w character, so a bare [\w-] boundary matches INSIDE
        # masked profanity: "f**king" offered up the roster's `King`. Censored
        # *king alone appears 139 times across 51 of 402 VODs.
        if not re.search(rf"(?<![\w*-]){re.escape(handle)}(?![\w*-])", cased):
            continue
        if (
            handle.lower() in HANDLES_THAT_ARE_WORDS
            and not _word_handle_plays_like_name(handle, entry, cased)
        ):
            continue
        found.add(handle)
    return found


# ------------------------------------------------------------------ filler


def strip_filler(text: str) -> str:
    """Remove discourse markers and stutters. Everything that survives is
    exactly what was said, in the order it was said."""
    out = text

    # A tag question ends a statement: "we made the first Masters for them even, you know? And
    # they..." Dropping "you know" left its question mark, and the comma clean-up downstream made
    # that "for them even?", a statement printed as a question (two lines of marteen's 18 Dec card).
    # The mark belongs to the tag, so the sentence ends with a full stop instead.
    for phrase in FILLER_PHRASES:
        out = re.sub(rf",\s*\b{re.escape(phrase)}\?", ".", out, flags=re.I)
    for phrase in FILLER_PHRASES:
        out = re.sub(rf"\b{re.escape(phrase)}\b,?\s*", "", out, flags=re.I)

    words = out.split()
    kept: list[str] = []
    for word in words:
        bare = re.sub(r"[^a-z']", "", word.lower())
        if bare in FILLER:
            continue
        # Stutters are NOT removed. audit.py deliberately keeps repeated
        # words — "real speech repeats words for emphasis ... so repetition is
        # evidence, not filler" — and compares the card against the transcript
        # span token for token. Collapsing "every, every" to "every," here made
        # the card stop matching its own transcript, and the auditor then threw
        # the whole card away. On 13 October that cost three cards out of nine,
        # including johnqt's "I'm leaving the game before the game leaves me".
        # A tidier line is not worth a lost card, and the two sides must agree
        # on what verbatim means.
        kept.append(word)

    out = " ".join(kept)
    out = re.sub(r"\s+([,.!?;:])", r"\1", out)
    out = re.sub(r",\s*,", ",", out)
    # Whisper writes "two -o" and "2 - 0"; close the gap around a hyphen so the
    # card does not show a floating dash. Spacing only — no word is changed.
    out = re.sub(r"\s+-\s*(?=[a-z0-9])", "-", out)
    out = re.sub(r"(?<=[a-z0-9])\s+-\s+", "-", out)
    out = re.sub(r"\s{2,}", " ", out)
    return out.strip().strip(",").strip()


# ------------------------------------------------------------ safety blocks


HARD_BLOCKS: list[tuple[str, re.Pattern]] = [
    ("minor", re.compile(r"\b(?:under-?age|minor|he'?s only (?:1[0-7]|[0-9])\b|she'?s only (?:1[0-7]|[0-9])\b)", re.I)),
    ("mental_health", re.compile(r"\b(?:depress(?:ed|ion)|therapy|therapist|suicid|self[- ]harm|breakdown|mentally (?:ill|broken)|i'?ve (?:already )?cried|crying)\b", re.I)),
    ("self_harm", re.compile(r"\b(?:kill myself|end it all|hurt myself)\b", re.I)),
    ("family_faith_health", re.compile(
        # Widened when TenZ's lifestyle content was allowed through the
        # topicality gate. A "life updates" stream is exactly where family and
        # illness come up, and the old pattern missed "my mom", "my sister",
        # "my grandma" — it caught "my mother" and stopped there. That block
        # was previously doing nothing on those quotes; the topicality filter
        # happened to catch them, which is luck rather than a rule.
        r"\b(?:my (?:girlfriend|gf|wife|husband|fianc\w*|partner|"
        r"mother|father|mum|mom|momma|dad|papa|parents?|"
        r"sister|brother|sibling|son|daughter|kid|kids|child|children|"
        r"grandma|grandpa|grandmother|grandfather|nan|family)"
        r"|hospitalis\w*|hospitaliz\w*|in hospital|the hospital|"
        r"my faith|praying|prayers|church|"
        r"had (?:the )?flu|was sick|been sick|cancer|diagnos\w*|surgery)\b",
        re.I)),
    ("appearance", re.compile(r"\b(?:so fat|ugly as|looks like a (?:pig|rat)|fat ass)\b", re.I)),
    ("censored_midsentence", re.compile(r"\[\s*__\s*\]")),
    ("scrim", re.compile(r"\b(?:in scrims?|during scrims?|our scrims?|scrim (?:server|block))\b", re.I)),
    ("medication_punchline", re.compile(r"\b(?:off (?:their|his|her) (?:adhd )?medication|adderall)\b", re.I)),
    ("own_chat_insult", re.compile(r"\b(?:brain ?dead(?:ery)?|coma status|chat is (?:so )?(?:stupid|dumb|braindead))\b", re.I)),
]


def scan_hard_blocks(text: str) -> list[str]:
    """Independent lexical scan. Runs whether or not the model flagged anything."""
    return [name for name, pattern in HARD_BLOCKS if pattern.search(text)]


# The censored_midsentence block above matches only the bracketed "[ __ ]" form.
# The form the transcriber actually emits is asterisks — this file already counts
# them at line 578: 139 censored tokens across 51 of 402 VODs — so the dominant
# real-world shape of the thing that block exists to stop matched nothing, and
# "His utility is f**king cracked" shipped on George's deck of 30 October 2026
# while cards 6 and 36 of the same deck printed the word in full.
#
# A note, not a block. The desk prints profanity verbatim, so the defect is not
# the word, it is that this card does not say what the speaker said. Un-masking
# it would be a word change, and the auditor compares tokens: the asterisks are
# audit-sensitive. So the card keeps its text and a human decides.
MASKED_PROFANITY = re.compile(
    r"(?<![\w*])(?:"
    r"f[uo]?\*+k\w*"            # f*k, f**k, fu*king
    r"|f[a-z]{0,2}\*{2,}[a-z]*"  # f**king, f***, fu**ing
    r"|s[h]?\*+t\w*"            # sh*t, s**t
    r"|b\*+t?ch\w*|c\*+n?t|a\*+hole|d\*+c?k"
    r")(?![\w*])",
    re.I,
)


def masked_profanity_note(text: str) -> str:
    """The note for a quote whose transcript starred a word out, or ''."""
    found = MASKED_PROFANITY.search(text or "")
    if not found:
        return ""
    return (f"the transcript masked profanity here ('{found.group(0)}') — the desk "
            "prints profanity verbatim, so confirm the word or drop the card")


def crosses_speaker_turn(text: str) -> bool:
    """A quote spanning a >> marker has absorbed another speaker's words.
    The verbatim guard cannot see this, because every word really is present."""
    return SPEAKER_TURN in text


# Caption manglings of team names that are NOT in the roster or lexicon.
# These are detected and flagged, never rewritten: whether a speaker says PRX or
# Paper Rex is his wording, so a repair here would put a word in his mouth.
SUSPECT_TEAM_MANGLINGS = [
    (re.compile(r"\bpaper\s+(?:x|ex|rec|rex's)\b", re.I), "Paper Rex"),
    (re.compile(r"\bsentinel\s+(?:s)?\b(?!\w)", re.I), "Sentinels"),
    (re.compile(r"\bnon\s?shim\b", re.I), "Nongshim RedForce"),
    (re.compile(r"\bfun\s?plus\b", re.I), "FunPlus Phoenix"),
    (re.compile(r"\bgen\s?g\b", re.I), "Gen.G"),
    (re.compile(r"\bt\s?one\b", re.I), "T1"),
    (re.compile(r"\bdrx's\b", re.I), "DRX"),
    # Measured in George's deck of 28 September 2026. Each one shipped on a card as a
    # team that does not exist, which is the failure a reader notices first.
    (re.compile(r"\bpip\s?rek\b|\bpiper\s?rex\b", re.I), "Paper Rex"),
    # Shipped on a Shanks card, 30 October 2026, twice in one quote. Every PRX form
    # in both tables anchored on "paper", "pip" or "piper" and matched it exactly, so
    # a fourth stem went straight through. It belongs HERE and not in TEAM_MANGLINGS:
    # "Pooper Rex" is a live derisive nickname, so a repair entry would silently turn
    # a speaker's jab into "PRX" and still pass the verbatim guard.
    (re.compile(r"\bpooper\s?rex\b", re.I), "Paper Rex"),
    # Case-sensitive: the transcriber writes the mishearing of EDG in capitals, and
    # "add" the verb is in every other quote. "I think this is ADD's best shot for a
    # CN team to win a series here" — Sliggy, on EDward Gaming.
    (re.compile(r"\bADD(?:'s)?\b"), "EDward Gaming"),
    # "So basically foot can only beat up on bottom two teams at the tournament" —
    # Sideshow, on FUT. Not football: the word is followed by a verb, not a ball.
    (re.compile(r"\bfoot\b(?!\s*(?:ball|ed|ing))", re.I), "FUT Esports"),
]


# Caption manglings of AGENTS, MAPS and GUNS. The sibling of the team table
# above, and the gap it closes: an agent is not in roster.json and never will
# be, so every mis-heard agent arrived as "'Kayle' is not in roster.json —
# confirm it is a real name", which sends George to look up a player who does
# not exist. George's deck of 4 November 2026: #15 and #48 said "Kayle" for the
# agent KAY/O, #41 said "Corotta" for the map Corrode, and the only rail that
# fired on any of the seven mangled names that morning was
# team_spelling_conflicts on #23, because LOUD happens to be a team.
#
# Hand patterns and not a fuzzy match, measured. Over the 502 distinct bodies of
# the 46 archived batches and posted_cards.json, a difflib near-miss against the
# agent/map/gun list is wrong more often than right at every usable threshold:
# at 0.70 it raises 7 notes of which 3 are false (Heaven is a real callsite,
# "Flaude" is LOUD and "Abista" is a CS map), and it catches NEITHER of today's
# cases — Kayle scores 0.67 against kayo and Corotta 0.57 against corrode. The
# threshold that reaches Corotta tags 74 of the 165 flagged tokens in that
# corpus, Iowa->iso, Jordan->odin, Spain->split and Bandit->bind among them.
#
# Every pattern below fires ZERO times across those 502 bodies and shadows zero
# of the 4120 roster spellings, and agents.misheard_thing carries the general
# case so a new agent needs no entry here.
SUSPECT_VALORANT_MANGLINGS = [
    # "you cannot play Kayle into that comp" — cards 15 and 48.
    (re.compile(r"\bkayl?e+\b|\bkay\s?el\b|\bcayo\b", re.I), "KAY/O", "agent"),
    # "they keep putting Corotta in the pool" — card 41. Written out rather than
    # as cor+od[ae], which also matches the CORRECT spelling "Corrode".
    (re.compile(r"\bcor+ot+a\b|\bcorroda\b|\bcorode\b|\bkor+od[ae]\b", re.I),
     "Corrode", "map"),
    # Also reached by agents.misheard_thing, which folds gecko and gekko
    # together; kept here so the note fires on a lower-case quote too.
    (re.compile(r"\bgecko\b", re.I), "Gekko", "agent"),
    # Razer the mouse brand is spelt with an e and is deliberately not matched;
    # "a razor thin margin" is the one ordinary use and is excluded by hand.
    (re.compile(r"\brazor\b(?!\s*(?:thin|sharp|edge|blade|wire))", re.I),
     "Raze", "agent"),
]


def not_a_player_note(heard: str, thing: str, kind: str) -> str:
    """The note for a mis-heard agent, map or gun.

    Says what the thing is and what to DO, which is the whole difference between
    this and the note card 4 drew: "confirm the person before posting" names no
    action, so it reads as "check this" and the card shipped as it stood.
    """
    return (f"the quote says '{heard}'; there is no player of that name — it is "
            f"the {kind} {thing} mis-heard. The quote keeps '{heard}': listen "
            f"before posting, and drop the card if the mis-spelling makes it "
            f"unreadable. Do not edit the quote.")


def detect_name_manglings(text: str) -> list[str]:
    """Names that look mangled by the captions.

    Returned as Verify notes for a human. Nothing is rewritten: the failure that
    matters is not the missed correction, it is rewriting ordinary English into
    a name, which puts a word in someone's mouth and still passes verbatim.
    """
    notes: list[str] = []
    for pattern, likely in SUSPECT_TEAM_MANGLINGS:
        match = pattern.search(text)
        if match:
            notes.append(
                f"captions may have mangled '{match.group(0).strip()}' "
                f"— likely '{likely}'. Listen before posting; do not edit the quote."
            )
    # Agents, maps and guns. A regex on the raw body rather than a pass over
    # unknown_capitalised_names, so the note survives a quote the transcriber
    # left in lower case — which is how card 48 read.
    for pattern, likely, kind in SUSPECT_VALORANT_MANGLINGS:
        # finditer, not search: one pattern reaches two spellings in one body
        # ("Kayle ... and Cayo"), and the roster-note wire-in skips every name
        # this table matches. A single note here would leave the second name
        # with nothing said about it at all.
        for heard in dict.fromkeys(
                m.group(0).strip() for m in pattern.finditer(text)):
            notes.append(not_a_player_note(heard, likely, kind))
    return notes


@lru_cache(maxsize=1)
def roster_name_forms() -> frozenset[str]:
    """Every spelling the roster knows for a person or a team, lowercased.

    Deliberately permissive, and separate from the trust rules that decide
    whether a flag may be printed: the question here is only "is this a real
    name", and a player whose nationality was never verified is still a player.

    Single words of a team's name count too. "100 Thieves" is in the roster and
    "Thieves" is not, so seventeen cards on George's deck of 28 September 2026
    carried "'Thieves' is not in roster.json".
    """
    forms: set[str] = set()
    for form in team_forms():
        forms.add(form)
        for token in re.findall(r"[^\W_]+", form, re.UNICODE):
            if len(token) >= 3:
                forms.add(token.lower())
    for entry in load_roster().get("players", []):
        handle = (entry.get("handle") or "").strip().lower()
        if handle:
            forms.add(handle)
        for alias in entry.get("aliases", []) or []:
            if alias:
                forms.add(str(alias).strip().lower())
    return frozenset(forms)


# Words that are not names, however Whisper capitalises them. The transcriber ends
# a "sentence" wherever the speaker pauses, so ordinary words arrive capitalised in
# mid-line constantly: George's deck of 28 September 2026 carried 87 "is not in
# roster.json" notes, and Bro, Tier, Holy, Act, Period, Spike and Rookie were among
# them. A note that is on everything hides the ones that matter.
NOT_A_NAME_VOCABULARY = frozenset({
        # ORDINARY WORDS THAT OPEN A SENTENCE.
        #
        # unknown_capitalised_names skips a capital that follows ".!?" because that
        # is grammar rather than a name. Transcripts frequently arrive with no
        # punctuation at all, so a genuine sentence start reads as mid-sentence and
        # gets flagged. George's deck of 2 October carried "'Evidently' is not in
        # roster.json", and also Until, Alright, Not, Are, Guaranteed, Grand and
        # Finals — seven false alarms that buried the three real ones on the same
        # deck (Simon, Vic, Eric). A flag nobody can trust is worse than no flag.
        "evidently", "until", "alright", "not", "are", "guaranteed", "grand",
        "finals", "double", "honestly", "obviously", "literally", "basically",
        "actually", "genuinely", "truly", "clearly", "apparently", "personally",
        "everyone", "everybody", "someone", "somebody", "nobody", "anyone",
        "because", "before", "after", "since", "while", "though", "although",
        "whether", "unless", "maybe", "probably", "definitely", "certainly",
        "sometimes", "always", "never", "every", "either", "neither", "both",
        "there", "their", "these", "those", "then", "than", "when", "where",
        "what", "which", "who", "how", "why", "yeah", "yes", "no", "okay",
        "like", "just", "even", "also", "still", "already", "again", "once",
        "mate", "bro", "chat", "guys", "man", "dude",
        "i", "we", "he", "she", "they", "it", "the", "a", "an", "this", "that",
        # Maps.
        "champs", "champions", "masters", "vct", "valorant", "icebox", "ascent",
        "haven", "bind", "split", "lotus", "sunset", "abyss", "breeze",
        "fracture", "pearl", "corrode",
        # Agents. These are game characters, not people, so they belong in the
        # vocabulary rather than the roster — flagging them buried the real
        # name warnings in noise.
        # The agent roster is agents.py; *AGENT_NAMES unpacks it here so a
        # new agent is not flagged "not in roster.json" on every card.
        *AGENT_NAMES,
        "sentinel", "sentinels", "duelist", "duelists", "controller",
        "initiator", "lurker", "lurkers", "senti",
        # Regions, events, and scene vocabulary.
        "emea", "ema", "americas", "pacific", "china", "apac", "na", "eu",
        "kr", "br", "latam", "sea", "oce", "japan", "korea", "brazil",
        "playoffs", "groups", "bracket", "split", "stage", "franchise",
        "radiant", "immortal", "ascendant", "ranked", "scrim", "scrims",
        # Days and months. "when only 10 people turn up on a Wednesday at 3pm"
        # flagged Wednesday as a possible mangled player name, which buries the
        # warnings that matter.
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
        "sunday", "january", "february", "march", "april", "may", "june",
        "july", "august", "september", "october", "november", "december",
        # Nationalities and demonyms. "most Turkish teams have a fault" flagged
        # Turkish as a name to verify; these are adjectives, not players.
        "turkish", "korean", "japanese", "chinese", "brazilian", "american",
        "canadian", "french", "british", "english", "german", "spanish",
        "italian", "polish", "swedish", "danish", "russian", "indian",
        "filipino", "indonesian", "thai", "singaporean", "malaysian",
        "australian", "mexican", "argentinian", "chilean", "dutch", "belgian",
        "portuguese", "turkish", "latvian", "moroccan", "european", "asian",
        "north", "south", "east", "west",
        # Weapons and equipment. "the Odin", "an Outlaw" are guns, not players.
        "odin", "outlaw", "vandal", "phantom", "operator", "op", "judge",
        "bulldog", "guardian", "marshal", "sheriff", "ghost", "classic",
        "spectre", "stinger", "frenzy", "shorty", "bucky", "ares", "shield",
        # Game and platform names that read as unknown handles.
        "csgo", "cs", "cs2", "counterstrike", "lol", "dota", "ow",
        "overwatch", "apex", "fortnite", "twitch", "youtube", "kick",
        "discord", "faceit", "riot", "vlr", "liquipedia",
        # Sentence openers and ordinary words that are frequently capitalised.
        "why", "what", "when", "where", "who", "how", "like", "you", "honestly",
        "but", "and", "so", "then", "there", "here", "just", "also", "even",
        "our", "his", "her", "their", "its", "my", "your", "if", "because",
        "yeah", "okay", "well", "right", "now", "still", "maybe", "look",
        "credit", "obviously", "literally", "actually", "basically", "every",
        "these", "those", "some", "any", "all", "one", "two", "three",
        # Measured in George's deck of 28 September 2026, every one of them a
        # capitalised ordinary word that was flagged as a possible player.
        "bro", "dude", "man", "guys", "period", "end", "story", "play", "out",
        "for", "too", "really", "which", "assuming", "group", "god", "holy",
        "tier", "rookie", "add", "very", "pretty", "bad", "good", "better",
        "worse", "big", "small", "sure", "nice", "fine", "same", "such",
        "both", "each", "than", "make", "made", "take", "took", "give",
        "gave", "get", "got", "put", "know", "knew", "think", "thought",
        "said", "saw", "going", "gonna", "wanna", "dunno", "anyway",
        "anyways", "exactly", "genuinely", "definitely", "probably",
        "honest", "truly", "kinda", "sorta", "whatever", "nothing",
        "everybody", "everyone", "somebody", "nobody",
        # VALORANT's own vocabulary, which is not a person either. "Act" and
        # "Spike" are the game's words; "Summit" is a map.
        "act", "spike", "summit", "ult", "ults", "ulting", "flash", "flashes",
        "smokes", "wall", "molly", "mollies", "dart", "recon", "orb", "defuse",
        "spawn", "eco", "bonus", "pistol", "overtime", "timeout", "clutch",
        # Countries and cities that come up in scene talk, which are places,
        # not handles. "you would think it was fucking Rwanda" flagged Rwanda.
        "rwanda", "berlin", "germany", "france", "poland", "turkey", "sweden",
        "iceland", "london", "paris", "madrid", "tokyo", "seoul", "shanghai",
        "toronto", "america", "canada", "england", "europe", "asia",
        # Measured on George's deck of 15 October 2026, which raised 14 of these
        # notes across 13 cards and only 3 of them named anything real.
        #
        # "agent" is the game's most used noun and it was missing while all 25
        # agent CHARACTER names above were present, so every card that argued
        # about a character asked George to confirm "Agent" against roster.json.
        # Three cards on one deck: "Who actually made this Agent", "playing this
        # Agent when I don't even want to play", "This Agent is so Like actually".
        "agent", "agents",
        # The AWP, which is a gun. Subroza is an ex-CS pro and says it 46 times
        # in the 14 October VOD alone. Deliberately only this gun and not a
        # general weapon list: "scout" and "deagle" are guns too, but they are
        # also plausible handles, and an entry here silences the warning for
        # good. "utility" is the game's word for what an agent's kit buys.
        "awp", "utility", "util",
        # Streamer shorthand built on a weapon: "those Op Simulator walk around
        # games". "op" was already here; the second half of the compound was not.
        "simulator",
        # Skye's and Fade's drone, which is an ability like the flash and the
        # molly already above. roster.json happens to list a player called
        # Drone, so the bare word was cleared and the inflections were not:
        # zellsis's Skye card, "Droning, droning, not breaking", escaped only
        # because the transcriber had punctuated that one line.
        "drone",
        # Platforms and their feeds, on the same footing as twitch and youtube
        # above. "I want to go on my phone and watch Reels" flagged Reels.
        "reels", "shorts", "tiktok", "instagram", "insta",
        # 'cause, meaning because, which was already here in its full spelling.
        # "I hate playing Ecos Cause it's like" flagged Cause.
        "cause",
        # Answer words, alongside the no/yeah/yes/okay already above. "Thoughts
        # on the map change You like them Nope" flagged Nope.
        "nope", "nah", "yep", "yup",
        # Ordinary adjectives, the same class as the bad/good/better run above.
        # "I think 1 4 Team burn Unfortunate I think franchise could have been
        # so good" flagged Unfortunate.
        "unfortunate",
    })


def casing_is_dead(text: str) -> bool:
    """True when the transcriber returned this quote with no capitals of its own.

    unknown_capitalised_names can only consider tokens that are capitalised, so
    whether the name rail runs at all is decided by Whisper's casing — the least
    reliable thing about these transcripts. It is therefore loudest on the cards
    that need it least and silent on the ones that need it most. George's deck of
    30 October 2026: card 34 drew four notes and all four were noise ("World",
    "Cup", "Dock", "Crosshairs" — one phrase, "World Cup", and one more, "dot
    crosshairs"), while card 32 drew none at all and carried "gentleman's",
    "gentlemen's", "shopify" and "bezera" in a body with two capitals in seventy
    words.

    Two signals, because a body need not contain a pronoun:

    - a standalone lowercase "i". A transcriber that capitalises anything
      capitalises this, so its lowercase form is proof the casing pass never ran.
    - almost no leading capitals AND no sentence terminator, which is the same
      transcript with no first person in it.

    Lowering the rail to match case was measured and rejected: over the 22 bodies
    of that deck it takes the roster notes from 21 to 84, and card 24 alone goes
    from 2 to 18 ("hours", "sleep", "tables", "tomorrow", "worst").
    """
    body = (text or "").strip()
    if not body:
        return False
    if re.search(r"(?<![A-Za-z'’])i(?![A-Za-z'’])", body):
        return True
    tokens = re.findall(r"[^\W_]+", body, re.UNICODE)
    if len(tokens) < 12 or re.search(r"[.!?]", body):
        return False
    capitalised = sum(1 for token in tokens if token[:1].isupper())
    return capitalised / len(tokens) < 0.05


# ENGLISH'S CLOSED CLASSES, which is grammar rather than vocabulary.
#
# NOT_A_NAME_VOCABULARY above is a hand-kept list of ordinary words, and it grows
# every time a deck surfaces one it does not hold — 28 September added seven, and
# George's deck of 2 November 2026 still reported With, From, Depends, Game,
# Things, Watching and Yesterday as names needing confirmation. Widening a
# vocabulary one word at a time cannot converge, because the thing being listed
# is unbounded.
#
# Prepositions, conjunctions, determiners, pronouns and auxiliaries are not. They
# are closed classes: English has stopped adding to them, so this set is finished
# in a way a vocabulary never is, and no future signing can land inside it. Even
# if one did, the roster check runs first and clears a roster handle before this
# set is ever consulted — thirteen of these words (after, all, her, let, may,
# never, nobody, none, nothing, something, who, will, you) are already roster
# handles today and are cleared there, not here.
#
# 21 notes across the 727 cards of the fourteen archived decks to 2 November 2026,
# and every one of them is a word the transcriber capitalised mid-breath.
CLOSED_CLASS_WORDS = frozenset({
    # determiners and quantifiers
    "a", "an", "the", "this", "that", "these", "those", "both", "each",
    "either", "neither", "some", "any", "all", "most", "many", "much", "few",
    "several", "other", "others", "another", "such", "same", "own", "every",
    # conjunctions
    "and", "but", "or", "nor", "for", "yet", "so", "if", "then", "than", "as",
    "because", "although", "though", "while", "whereas", "unless",
    # wh-words
    "when", "whenever", "where", "wherever", "why", "how", "who", "whom",
    "whose", "which", "what", "whatever", "whoever",
    # prepositions
    "in", "on", "at", "by", "to", "from", "with", "within", "without", "of",
    "off", "over", "under", "into", "onto", "about", "above", "below",
    "beneath", "beside", "between", "through", "throughout", "during",
    "before", "after", "since", "until", "against", "among", "amongst",
    "around", "across", "along", "behind", "beyond", "despite", "except",
    "near", "past", "per", "toward", "towards", "upon", "via",
    # pronouns
    "i", "you", "he", "she", "it", "we", "they", "me", "him", "her", "us",
    "them", "my", "your", "his", "its", "our", "their", "mine", "yours",
    "hers", "ours", "theirs", "myself", "yourself", "himself", "herself",
    "itself", "ourselves", "themselves", "yourselves",
    # auxiliaries and their inflections
    "is", "are", "was", "were", "be", "been", "being", "am", "do", "does",
    "did", "done", "doing", "have", "has", "had", "having", "will", "would",
    "shall", "should", "can", "could", "may", "might", "must",
    # the handful of adverbs and indefinites that behave the same way
    "again", "also", "just", "only", "even", "still", "already", "always",
    "never", "not", "no", "nothing", "nobody", "none", "nowhere", "yes",
    "here", "there", "now", "today", "tomorrow", "yesterday",
    "everyone", "everybody", "everything", "everywhere", "something",
    "someone", "somebody", "somewhere", "anyone", "anybody", "anything",
    "anywhere",
})


# The desk's own shop talk, in capitals because that is how it is written.
#
# An acronym is not a name, and reporting one as a name needing confirmation is
# the loudest kind of noise: IGL alone accounts for 15 of the 419 roster notes
# across the archive. Deliberately NOT a rule about capitals in general — SRG,
# TSM, GCC and BCT are team codes the roster really is missing, and they go on
# firing, because that note is worth reading.
GAMING_ACRONYMS = frozenset({
    "igl", "lan", "lcq", "lfq", "lft", "mvp", "vrs", "pov", "vod", "vods",
    "mmr", "elo", "acs", "adr", "kast", "adc", "afk", "dm", "tdm", "fps",
    "ult", "ults", "eco", "otp", "kd", "kda", "asap", "na1", "na2", "na3",
})


# X's own arithmetic, from the module that owns it, so the deck and the composer
# can never disagree about what fits.
from tweet_compose import TWEET_LIMIT as TWEET_LENGTH_LIMIT  # noqa: E402
from tweet_compose import weighted_length as weighted_tweet_length  # noqa: E402


def unknown_capitalised_names(text: str) -> list[str]:
    """Capitalised words that are neither roster names nor ordinary vocabulary.

    Treat every name as unverified until checked against the roster. Words that
    are capitalised only because they start a sentence are skipped — they are
    grammar, not names.

    An inflected form of an ordinary word is still an ordinary word, so "Ecos"
    is cleared by "eco" and "Droning" by "drone". Before this, the vocabulary
    only matched the exact spelling, and the list had grown eight hand-written
    pairs to work around it: ult/ults, scrim/scrims, flash/flashes,
    duelist/duelists, lurker/lurkers, sentinel/sentinels, group/groups,
    anyway/anyways. Every entry now covers its own plural without one.

    Measured against all 4117 roster spellings on 15 October 2026: six of them
    reduce to a vocabulary word (doubled, faded, kicks, mates, samed, vandals),
    and all six are cleared by the roster check above this anyway, so the
    de-inflection costs no real name that roster.json already knows.
    """
    known = roster_name_forms()
    common = NOT_A_NAME_VOCABULARY | CLOSED_CLASS_WORDS | GAMING_ACRONYMS

    def ordinary(low: str) -> bool:
        """True when the word, or the word it is inflected from, is vocabulary.

        Only regular grammatical endings, and only ever used to look a stem up
        in the vocabulary, never to accept a word on its own. -er and -est are
        left out because they cleared nothing on the 15 October deck. An ending
        that buys no measured flag only widens what this check can miss.
        """
        if low in common:
            return True
        stems: list[str] = []
        if low.endswith("ies"):
            stems.append(low[:-3] + "y")
        if low.endswith("es"):
            stems += [low[:-2], low[:-1]]
        if low.endswith("s") and not low.endswith("ss"):
            stems.append(low[:-1])
        if low.endswith("ing"):
            stems += [low[:-3], low[:-3] + "e"]
        if low.endswith("ed"):
            stems += [low[:-2], low[:-1]]
        if low.endswith("ily"):
            stems.append(low[:-3] + "y")
        if low.endswith("ly"):
            stems.append(low[:-2])
        # A two-letter stem is an accident, not a word. The vocabulary holds
        # i, we, he, it, no, so, my, op, na, eu, so without this guard any
        # three-letter unknown ending in s would be cleared: "Nos" by "no",
        # "Wes" by "we". Erring towards keeping the warning.
        return any(len(stem) >= 3 and stem in common for stem in stems)

    # A word is only suspicious if it appears capitalised somewhere OTHER than
    # the start of a sentence.
    #
    # This is weaker than it looks and must not be relied on. The card body
    # reaches this function as ONE line with the beat breaks not yet inserted,
    # so on George's deck of 15 October all 13 bodies were single-line and the
    # two guards below fired for exactly one of them, the only card the
    # transcriber had punctuated at all. Whichever way the punctuation at source
    # is going, the vocabulary has to carry this check on its own.
    mid_sentence: set[str] = set()
    # The token class holds no apostrophe, so a contraction is split and its left
    # half is offered up as a name: "Don't ever take his vape" reported Don, and
    # "Can't", "Won't", "Isn't", "Didn't" and "Wasn't" all have the same shape.
    # Only the n't family needs excluding — "Ant's vape" really does name Ant,
    # and "You're", "We've", "They'll" land in the closed class above.
    for match in re.finditer(
        r"(?<![.!?]\s)(?<!^)\b([A-Z][a-zA-Z0-9]{2,})\b(?!['\u2019]t\b)",
        text, re.M,
    ):
        mid_sentence.add(match.group(1))

    # The one sentence-initial word worth reading: the person the quote opens
    # by addressing or by possessing.
    #
    # "Kiko, one of the best players in the world" shipped on George's card 14
    # with nothing flagged, because Kiko is the first word and the guard above
    # skips the start of a sentence. Kiko is keiko, and the card went out
    # misspelling the man it is about.
    #
    # The exemption is right in general \u2014 a capital at a sentence start is
    # grammar \u2014 so this takes back only the shape where it is not. Measured
    # across all 274 quotes on disk: admitting every opener adds 20 notes of
    # which about six are real, while requiring a following comma or a
    # possessive keeps Kiko, Oxi's and Yuditan's and drops 25 ordinary
    # openers \u2014 Seems, Energy, Mix, Destroy, Comfort, Form, Geared, Defense,
    # Dangerous. Grammar, not a longer word list.
    opener = re.match(
        r"[\"\u201c\u2018']?\s*([A-Z][a-zA-Z0-9]{2,})"
        r"(?:(?:['\u2019]s\b)|\s*,)",
        text.lstrip(),
    )
    if opener:
        mid_sentence.add(opener.group(1))

    # Computed once for the whole quote rather than per word.
    name_slots = names_in_name_slots(text)
    floor = _ordinary_english_floor()

    found: list[str] = []
    for word in mid_sentence:
        low = word.lower()
        # The roster and the hand vocabulary clear a word outright. The hand
        # vocabulary holds the agents, maps and gaming words, and one of those
        # standing after "and" is not a signing.
        if low in known or ordinary(low) or word in found:
            continue
        # The floor is wider and therefore conditional: an ordinary word only
        # loses its note when nothing about its position says "name".
        if low in floor and word not in name_slots:
            continue
        # The speaker's own casing, used against the capital rather than for it.
        # A word this quote ALSO says in lower case is a word, and the capital is
        # the transcriber's: card 38 of George's deck of 2 November 2026 reads
        # "low mid tier 2 Depends on the team, depends on the map" and reported
        # Depends. Fourteen notes across the archive, every one of them noise —
        # Leaked, Impossible, Have, Young, Triple, Was, Wow, Winning, Things,
        # Yesterday, Game, With.
        #
        # It cannot cost a real handle a note, because a roster handle never
        # reaches this line: `known` is checked above, case-folded.
        if re.search(rf"(?<![A-Za-z]){re.escape(low)}(?![A-Za-z])", text):
            continue
        found.append(word)
    return sorted(found)



# A quote is read on its own. The lead-in is the account's voice, not the
# speaker's, so a quote whose subject lives only in the lead-in is about nothing
# once it is lifted onto a timeline. George's deck of 2 October:
#
#   Lead-in: on Abyss in the map pool
#   Quote:   "I just think of this as a horrible map and should never be played"
#
# He went back to the transcript and published a version that named Abyss and ran
# to nearly twice the length. This is a note rather than a block: he kept "I don't
# know how this region has gotten worse" on the same deck, because a complaint
# about a region still reads. The human decides; the deck only has to point.
# ---------------------------------------------------------------- dangling refs
#
# A card is read on its own. The lead-in is the desk's voice, not the speaker's,
# so a quote whose subject exists only in the lead-in is about nothing once it is
# lifted onto a timeline. George, 4 October, on a deck where this had happened
# repeatedly: "feels like some of these fns quotes are still losing context".
#
# Three of that morning's cards show the three shapes it takes:
#
#   "They're the best shift holders in the game"        <- pronoun, KC only in the lead-in
#   "I am mentioning the two teams that I think are      <- a counted noun phrase,
#    most likely to win the whole thing"                    neither team named
#   "But you still need a bankroll to be able to pay     <- opens mid-argument on "But"
#    players a decent amount of money"
#
# Resolution is TYPE MATCHED, which the first version of this check got wrong.
# "When they face a Neon who's better than them they can't complain" names an
# agent, and an agent name does not tell you who "they" are. A reference to
# people needs a person, team or region; a reference to a thing needs a map,
# agent or weapon.
_REF_PEOPLE = re.compile(
    r"\b(?:"
    r"they|them|their|theirs|he|him|his|she|her|hers|"
    r"(?:this|that|these|those)\s+(?:teams?|rosters?|squads?|orgs?|lineups?|players?|guys?|regions?)|"
    r"(?:the|those|these)\s+(?:two|three|four|five|other|best|worst|top|same)\s+(?:teams?|players?|guys?|rosters?)|"
    r"(?:two|three|four|five)\s+(?:teams?|players?)"
    r")\b",
    re.I,
)
_REF_THING = re.compile(
    r"\b(?:this|that|these|those)\s+"
    # "this patch", "this meta", "this game", "this event" all mean the current
    # one and read fine on a timeline — only the references a reader genuinely
    # cannot fill in are listed. "best team in the world on this patch" was
    # being flagged, which is a perfectly postable card.
    r"(?:maps?|agents?|comps?|guns?)\b",
    re.I,
)
# A demonstrative used as a bare pronoun: "think of THIS as a horrible map".
# Only the function words that force a pronoun reading count, so "takes that 8
# out of 10 times" and "I think that teams are scared" stay clear.
_REF_BARE = re.compile(
    r"\b(?:this|that|these|those)\s*"
    r"(?:'s|’s|\s(?:is|was|were|are|as|would|will|does|did|has|had|can|could|"
    r"might|felt|looked|seemed|sounds?|sucks|works|happened|being))\b",
    re.I,
)
# A quote that opens on a continuation word began one sentence too late.
_REF_MID_ARGUMENT = re.compile(r"^[^A-Za-z0-9]*(?:but|and|so|because|which|also|plus|therefore)\b", re.I)

# "I think that teams are scared of Icebox" — there "that" is a conjunction
# introducing a clause, not a demonstrative pointing at a team. Reading it as a
# reference fired on general claims all over the deck.
_THAT_IS_A_CONJUNCTION = re.compile(
    r"\b(?:think|thinks|thought|say|says|said|know|knows|knew|feel|feels|felt|"
    r"believe|believes|believed|mean|means|meant|hope|hopes|guess|reckon|"
    r"realise|realize|realised|realized|sure|clear|obvious|fact|agree|agreed|"
    r"bet|notice|noticed|forget|forgot|hear|heard|see|saw|seen)\s+$",
    re.I,
)


# A bare demonstrative only points at something when it opens a clause. In "an
# agent that has a much worse win rate" the same word is a relative pronoun
# attached to the noun before it, and reading that as a dangling reference
# flagged a perfectly clear card about Omen's win rate.
_CLAUSE_START = re.compile(
    r"(?:^|[.!?,;:—-]\s*|\b(?:and|but|so|because|or|then|yet)\s+"
    r"|\b(?:of|about|like|with|at|on|in|for|than|as)\s+)$",
    re.I,
)


def _is_real_reference(text: str, match: "re.Match[str]", bare: bool = False) -> bool:
    """False when the match is a conjunction or a relative pronoun, not a pointer."""
    before = text[: match.start()]
    if bare and before.strip() and not _CLAUSE_START.search(before):
        return False
    if not match.group(0).lower().lstrip().startswith("that"):
        return True
    return not _THAT_IS_A_CONJUNCTION.search(before)


def _first_reference(pattern: "re.Pattern[str]", text: str, bare: bool = False):
    for match in pattern.finditer(text):
        if _is_real_reference(text, match, bare=bare):
            return match
    return None

# Nouns that ARE the reference. Counting one of these as the thing it refers to
# makes the check vacuous — and "team" is a real roster handle, so the roster
# test resolved almost every quote in the deck until this list existed.
_NEVER_A_REFERENT_NOUN = frozenset({
    "team", "teams", "map", "maps", "game", "games", "player", "players",
    "region", "regions", "round", "rounds", "agent", "agents", "meta", "metas",
    "patch", "patches", "comp", "comps", "roster", "rosters", "org", "orgs",
    "squad", "squads", "guy", "guys", "event", "events", "tournament",
    "tournaments", "split", "splits", "series", "lineup", "lineups",
})

# Words that cannot resolve anything because they ARE the reference, plus the
# grammar around them. Without this "He's the best player" counts "He's" as a
# name and the note never fires.
_NOT_A_REFERENT = frozenset({
    "i", "i'm", "im", "ive", "i've", "id", "i'd", "ill", "i'll", "me", "my", "mine",
    "we", "we're", "were", "our", "ours", "us", "you", "you're", "your", "yours",
    "he", "he's", "hes", "she", "she's", "shes", "it", "it's", "its",
    "they", "they're", "theyre", "them", "their", "theirs", "him", "her", "hers", "his",
    "this", "that", "these", "those", "there", "then", "and", "but", "so",
    "a", "an", "the", "if", "when", "what", "who", "how", "why", "well", "like",
})

# Regions and scenes — the only place-level referent the desk talks about.
WEAK_REFERENT_PLACES = frozenset({
    "china", "chinese", "korea", "korean", "japan", "japanese", "brazil",
    "brazilian", "emea", "americas", "pacific", "apac", "na", "eu", "kr", "br",
    "cn", "sea", "turkey", "turkish", "india", "indian", "europe", "european",
    "america", "american",
})


def _tokens_of(text: str) -> list[str]:
    return re.findall(r"[A-Za-z][A-Za-z0-9'’./-]*", str(text or ""))


def _names_a_person_or_team(text: str) -> bool:
    """Does the quote name a player, a team, an org or a region?"""
    known = roster_name_forms()
    word_handles = _handles_that_are_words()
    for raw in _tokens_of(text):
        word = raw.rstrip(".,!?").lower()
        bare = re.sub(r"['’]s$", "", word)
        if not bare or bare in _NOT_A_REFERENT or bare in _NEVER_A_REFERENT_NOUN:
            continue
        if bare in WEAK_REFERENT_PLACES:
            return True
        # 796 roster handles are also ordinary English ("never", "life"). A
        # lowercase one in running prose is the English word.
        if (bare in known or word in known) and bare not in word_handles:
            return True
        # A capitalised word that is not ordinary English is a name of some
        # kind — an org, an event, a country the roster has never heard of.
        if raw[:1].isupper() and bare not in NOT_A_NAME_VOCABULARY:
            return True
    return False


def _names_a_thing(text: str) -> bool:
    """Does the quote name a map, an agent or a weapon?"""
    for raw in _tokens_of(text):
        bare = re.sub(r"['’]s$", "", raw.rstrip(".,!?").lower())
        if bare and VALORANT_TERMS.fullmatch(bare):
            return True
    return False


def dangling_reference(body: str) -> tuple[str, str] | None:
    """The unresolved reference in this quote, as (phrase, what_it_needs)."""
    text = str(body or "").strip()
    if not text:
        return None

    people = _first_reference(_REF_PEOPLE, text)
    if people and not _names_a_person_or_team(text):
        return (" ".join(people.group(0).split()), "a player, team or region")

    thing = _first_reference(_REF_THING, text)
    if thing and not _names_a_thing(text):
        return (" ".join(thing.group(0).split()), "a map, agent or weapon")

    bare = _first_reference(_REF_BARE, text, bare=True)
    if bare and not (_names_a_person_or_team(text) or _names_a_thing(text)):
        return (" ".join(bare.group(0).split()), "whatever it refers to")

    mid = _REF_MID_ARGUMENT.search(text)
    if mid and not (_names_a_person_or_team(text) or _names_a_thing(text)):
        return (mid.group(0).strip(), "the subject it opened on")

    return None


def dangling_subject_note(body: str, lead_in: str = "") -> str:
    """A reference with no referent inside the quote: the card cannot stand alone."""
    found = dangling_reference(body)
    if not found:
        return ""
    phrase, needs = found
    where = f" (the lead-in carries it: '{lead_in.strip()}')" if str(lead_in or "").strip() else ""
    return (
        f"SUBJECT ONLY IN THE LEAD-IN: '{phrase}' refers to something the quote never "
        f"names{where} — it needs {needs} inside the quote. Pull in the neighbouring "
        f"sentence so the card reads on its own."
    )


# ------------------------------------------------------------------ lead-in


def validate_closer(closer: str) -> tuple[bool, str]:
    """The closing line is the account's own voice, so it is held to a rule.

    From the two approved examples ("Will they bounce back for Champions 🏆?"
    and "Poor Secret...") a closer is short, and it either asks the timeline a
    question or lands a dry aside. It must never assert a fact the quote does
    not support — the account can wonder, but it cannot claim.
    """
    text = closer.strip()
    if not text:
        return True, ""  # a closer is optional
    words = text.split()
    if len(words) > 14:
        return False, f"closer is {len(words)} words, max 14"
    # The account must not make a factual claim of its own.
    if re.search(r"\b(?:confirmed|announced|reportedly|sources say|has signed|will sign)\b", text, re.I):
        return False, "closer states news the quote does not support"
    if scan_hard_blocks(text):
        return False, "closer trips a hard block"
    return True, ""


def normalize_closer(closer: str) -> str:
    """Tidy the closer without rewriting it."""
    text = re.sub(r"\s+", " ", closer.strip())
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)
    return text


def annotate_quote_teams(
    body: str, already_flagged: set[str] | None = None
) -> tuple[str, list[str], set[str]]:
    """Flag teams named INSIDE the quote body.

    The approved example flags VARREL inside the quote itself:
        "Does anyone actually think VARREL 🇯🇵 is a bad team?"

    Only the first mention of each team is flagged, and any team the lead-in
    already flagged is skipped, so one card never shows the same flag twice.
    The speaker's words are untouched; a flag is an annotation sitting beside
    the name, exactly as in the approved cards.
    """
    return annotate_teams_with_flags(body, already_flagged=already_flagged)


def validate_lead_in(lead_in: str) -> tuple[bool, str]:
    """Lead-in names what the quote is about, in twelve words or fewer."""
    cleaned = normalize_lead_in(lead_in)
    if not cleaned:
        return False, "empty lead-in"
    words = cleaned.split()
    if len(words) > LEAD_IN_MAX_WORDS:
        return False, f"lead-in is {len(words)} words, ceiling is {LEAD_IN_MAX_WORDS}"
    if cleaned.lower().startswith(("talks about", "discusses", "on the season")):
        return False, "lead-in is vague; name the specific thing"
    return True, ""


def normalize_lead_in(lead_in: str) -> str:
    """Strip a leading 'on ' and trailing colon.

    The card template already supplies "on", so a model-written lead-in of
    "on his habit of glazing" must not render as "on on his habit of glazing".
    """
    cleaned = lead_in.strip().rstrip(":").strip()
    cleaned = re.sub(r"^on\s+", "", cleaned, flags=re.I)
    return cleaned.strip()


# ------------------------------------------------------------------- beats


# SPLITTING SPEECH THAT THE TRANSCRIBER NEVER PUNCTUATED.
#
# George, 4 October: "we should NEVER be uploading a quote with just one line of
# text, there needs to be 3 average each time". On that morning's deck 51 of 66
# cards were a single line — and 48 of those 51 contained no ".", "!" or "?" at
# all. They were not short thoughts, they were several thoughts with no
# punctuation to break on, so `split_into_beats` had nothing to cut at:
#
#   "I've never seen anything like this The most clutches I've ever seen ever
#    It's the maddest game I've ever watched"
#
# Three sentences, one line. The words are already there; only the layout was
# missing. Nothing here changes a word — it only decides where the line breaks.
#
# The signal is that the transcriber capitalises the start of a sentence even
# when it omits the full stop ("...their main duelist So It's just very one
# dimensional"). Two things make that unusable on its own:
#
#   * "I" and its contractions are ALWAYS capitalised, so their case says
#     nothing about position. They get their own rule below.
#   * agent and map names are capitalised and are ordinary vocabulary to this
#     desk — "Neon", "Abyss" — so a capitalised word is only a sentence start
#     when it is not a name of anything.
# Words that cannot END a sentence, so the next word cannot START one. Without
# this the capitalisation signal cut "a massive gap in | Valorant analysis"
# straight through a noun phrase.
# Only words that genuinely cannot end an English sentence. Demonstratives are
# NOT here: "I've never seen anything like this" ends on one, and listing
# "this" blocked the split after it.
_CANNOT_END_A_SENTENCE = frozenset({
    "a", "an", "the",
    "in", "on", "at", "to", "of", "for", "from", "by", "with", "without",
    "than", "about", "into", "onto", "over", "under", "as",
    "is", "was", "are", "were", "be", "been", "being",
    "my", "your", "his", "her", "their", "our", "its",
    "very", "more", "most",
    # Relative pronouns and conjunctions. A line that ends on one of these is
    # cut off mid-clause: "Trent was one of the people that / I've always
    # watched" shipped in a test deck and reads as a mistake on the card.
    "that", "who", "whom", "whose", "which", "where", "while",
    "and", "but", "or", "nor", "so", "because", "if", "when", "since",
    "like", "what", "how", "though", "although", "unless", "until",
})

# Proper nouns of this scene. They are capitalised everywhere and are ordinary
# vocabulary here, so their case says nothing about sentence position.
_DOMAIN_NOUNS = frozenset({
    "valorant", "vct", "riot", "champions", "champs", "masters", "twitch",
    "youtube", "x", "ascendant", "immortal", "radiant", "esports", "igl",
    "emea", "americas", "pacific", "apac", "china", "korea", "brazil",
})

_SPOKEN_OPENERS = frozenset({
    "super", "in", "tomorrow", "most", "damn", "sorry", "last", "oh", "yeah",
    "honestly", "obviously", "basically", "anyway", "also", "right", "well",
    "maybe", "actually", "literally", "genuinely", "apparently", "clearly",
})

# Starting a new clause mid-utterance. "I think" twice in a row is two thoughts.
# Deliberately NOT "i've" / "i'd" / "i was": those sit mid-clause as often as
# they open one ("the maddest game I've ever watched"), and breaking there left
# "I've ever watched" alone on a line.
_I_OPENERS = (
    "i think", "i mean", "i feel", "i guess", "i reckon", "i don't", "i dont",
    "i just", "i love", "i hate", "i need", "i said", "i can't", "i cant",
    "i would say", "i gotta", "i'm not gonna", "im not gonna",
)

# Below this a "sentence" is a fragment, and breaking there shreds the card.
_MIN_BEAT_WORDS = 4


def _starts_a_spoken_sentence(word: str, following: str = "") -> bool:
    """Is this token the start of a new sentence in unpunctuated speech?"""
    bare = re.sub(r"[^A-Za-z0-9'\u2019]", "", word)
    if not bare or not bare[:1].isupper():
        return False
    folded = bare.lower()
    # A name is not a sentence start, whatever its case.
    if folded in roster_name_forms() or VALORANT_TERMS.fullmatch(folded):
        return False
    if folded in _DOMAIN_NOUNS:
        return False
    # The vocabulary holds "it", not "it's", so test the stem of a contraction
    # too — otherwise every "It's" and "That's" is missed, which is most of the
    # sentence starts in spoken English.
    stem = re.sub(r"['\u2019](?:s|re|ve|ll|d|m)$", "", folded)
    # ...but never down to bare "I". "I" is capitalised in every position, so
    # its case says nothing about where a sentence starts, and "i" is in
    # NOT_A_NAME_VOCABULARY — which quietly made "I've", "I'd" and "I'm" open
    # a beat, the exact case _I_OPENERS was written to handle and this function
    # was written to stay out of. That is how a line came to end on "that".
    if stem == "i":
        stem = folded
    for form in (folded, stem):
        if form in _SPOKEN_OPENERS:
            return True
        if form in NOT_A_NAME_VOCABULARY:
            return True
    return False


def split_unpunctuated(quote: str, max_beats: int = 4) -> list[str]:
    """Break unpunctuated speech into beats without altering a single word."""
    words = str(quote or "").split()
    if len(words) < _MIN_BEAT_WORDS * 2:
        return [" ".join(words)] if words else []

    beats: list[list[str]] = [[]]
    for i, word in enumerate(words):
        pair = " ".join(words[i : i + 2]).lower().strip(".,!?")
        starts_i = any(pair.startswith(opener) for opener in _I_OPENERS)
        # "I" tells us nothing by its case, so it only opens a beat when the
        # phrase it begins is one of the discourse openers above.
        previous = re.sub(r"[^A-Za-z0-9'\u2019]", "", words[i - 1]).lower() if i else ""
        new_beat = (
            i > 0
            and len(beats[-1]) >= _MIN_BEAT_WORDS
            and previous not in _CANNOT_END_A_SENTENCE
            and (starts_i or _starts_a_spoken_sentence(word))
        )
        if new_beat:
            beats.append([])
        beats[-1].append(word)

    # A trailing fragment reads as a mistake, so anything under the minimum is
    # folded back into the line before it.
    merged: list[list[str]] = []
    for beat in beats:
        if not beat:
            continue
        if merged and len(beat) < _MIN_BEAT_WORDS:
            merged[-1].extend(beat)
        else:
            merged.append(beat)
    beats = merged

    out = [" ".join(b) for b in beats if b]
    if len(out) > max_beats:
        head = out[: max_beats - 1]
        head.append(" ".join(out[max_beats - 1 :]))
        out = head
    return out


def beat_budget(quote: str) -> int:
    """How many paragraphs a quote of this length should break into."""
    length = len(str(quote or ""))
    if length <= 240:
        return 4
    if length <= 400:
        return 5
    return 6


def split_into_beats(quote: str, max_beats: int = 4) -> list[str]:
    """Break the quote at every beat. Each paragraph is one thought."""
    parts = re.split(r"(?<=[.!?])\s+", quote.strip())
    beats = [p.strip() for p in parts if p.strip()]

    if len(beats) == 1:
        # No sentence breaks — split on a strong internal boundary instead.
        single = beats[0]
        pieces = re.split(r",\s+(?=(?:but|and then|so|because|like if)\b)", single, maxsplit=1)
        beats = [p.strip() for p in pieces if p.strip()]
    if len(beats) == 1 and not re.search(r"[.!?]", beats[0]):
        # Still one block, and the transcriber punctuated none of it. The
        # sentence boundaries are in the capitalisation instead.
        spoken = split_unpunctuated(beats[0], max_beats=max_beats)
        if len(spoken) > 1:
            beats = spoken

    if len(beats) > max_beats:
        head = beats[: max_beats - 1]
        head.append(" ".join(beats[max_beats - 1:]))
        beats = head
    return beats


# ------------------------------------------------------------------- credit


def credit_for(source_name: str, is_own_stream: bool = False) -> str | None:
    """The credit belongs to whoever did the interview.

    A clip channel re-cut a broadcast the speaker was already making himself, so
    there is nobody to credit. A streamer's own VOD is the same case.
    Returns None for no credit block, or a placeholder for an unmapped outlet so
    the credit is a thing to fill in, not forget.
    """
    if is_own_stream:
        return None
    data = load_credits()
    name = (source_name or "").strip()
    if not name:
        return None
    for channel in data["clip_channels"]:
        if channel.lower() == name.lower():
            return None
    for outlet, handle in data["credits"].items():
        if outlet.lower() == name.lower():
            return handle
    return f"[CREDIT NEEDED: {name}]"


# --------------------------------------------------------------- the card


@dataclass
class Card:
    text: str
    speaker: str
    flag: str
    lead_in: str
    quote: str
    beats: list[str]
    credit: str | None
    corrections: list[str]
    blocks: list[str]
    verify: list[str]
    closer: str = ""

    @property
    def postable(self) -> bool:
        return not self.blocks

    def __str__(self) -> str:
        return self.text


def compose_card(
    speaker: str,
    lead_in: str,
    quote: str,
    source_name: str = "",
    is_own_stream: bool = False,
    full_transcript: str = "",
    speaker_confident: bool = True,
    closer: str = "",
    allow_closer: bool = False,
    stream_credit: str = "",
    people: object = (),
) -> Card:
    """Assemble the card mechanically. The model never does this.

    Layout:
        🎙️ <player> <flag> on <specific thing>:

        "<the hit>

        <the next beat>

        <the last beat>"

        [@credit]

    A card ends on the speaker's words. Closing lines in the account's voice are
    off by default (`allow_closer=False`) — the editor asked for quotes only.
    """
    verify: list[str] = []
    corrections: list[str] = []

    # Speaker: never guessed. An unknown name is marked, not invented.
    #
    # The speaker often arrives as a Twitch LOGIN (johnqtcs, gofns, tck10)
    # rather than a handle. Failing to resolve it produced cards bylined
    # "🎙️ johnqtcs" carrying a VERIFY note that johnqtcs is not a real handle —
    # true, useless, and hiding a person the roster knew with a verified flag.
    person = find_person(speaker)
    if person is None:
        from image_roster import HANDLE_ALIASES

        alias = HANDLE_ALIASES.get(speaker.lower())
        if alias:
            person = find_person(alias)
    if person is None:
        display = speaker if speaker_confident else "UNKNOWN"
        flag = ""
        verify.append(f"'{speaker}' is not in roster.json — confirm the handle and nationality")
    else:
        display = display_handle(person.handle)
        flag = person.flag_for_card()
        if not flag:
            verify.append(f"{display} has no confirmed flag — card ships without one")

    if not speaker_confident:
        display = "UNKNOWN"
        flag = ""
        verify.append("speaker not established — do not post until confirmed")

    # Quote: repair vocabulary and names, normalise notation, strip filler,
    # fix casing. Never reword.
    body, corrections = apply_lexicon(quote, full_transcript)
    body, team_fixes = repair_team_names(body, full_transcript)
    corrections.extend(team_fixes)
    body, player_fixes = repair_player_names(body, full_transcript)
    corrections.extend(player_fixes)
    # Mangled agent, weapon, and role words. "doulas players" and "Asteroon B"
    # read as transcription failures to anyone who plays the game.
    body, vocab_fixes = repair_vocabulary(body)
    corrections.extend(vocab_fixes)
    body, homophone_fixes = repair_homophones(body)
    corrections.extend(homophone_fixes)
    # Words the transcriber demonstrably lost, each corroborated elsewhere in
    # the same transcript: "outload" -> Outlaw, "the all" -> the ult,
    # "Brock" -> brawk, "Casey" -> KC. Four cards in one deck carried these.
    from substance import repair_quote_words

    body, quote_fixes = repair_quote_words(body, full_transcript)
    corrections.extend(quote_fixes)
    body, score_fixes = normalize_scorelines(body)
    corrections.extend(score_fixes)
    body = strip_filler(body)
    body = apply_casing(body, full_transcript)
    # Stray marks the transcriber leaves behind. "we beat them,?" is a comma
    # the speaker never paused on colliding with an inferred question mark:
    # the words are right, the punctuation is an artifact, and a card must not
    # ship visible transcription debris.
    body = re.sub(r",\s*([?!.])", r"\1", body)
    body = re.sub(r"([?!.])\s*,", r"\1", body)
    # A decimal split by the transcriber: "6 .5 calories" is one number said
    # once. Only joins digit-dot-digit, so a sentence boundary is untouched.
    body = re.sub(r"(\d)\s+\.\s*(\d)", r"\1.\2", body)
    # A hyphenated term split the same way: "A -Pack", "T -One". The space
    # belongs to neither side of the hyphen.
    body = re.sub(r"(\w)\s+-\s*(\w)", r"\1-\2", body)
    body = re.sub(r"\s+([,.?!;:])", r"\1", body)
    body = body.rstrip(" ,;:")

    lead = normalize_lead_in(lead_in)
    # The template already supplies both the speaker and "on". Models still
    # occasionally return "Ardiis on ...", which rendered as
    # "ardiis on Ardiis on ..." in the live deck. Strip only that exact leading
    # identity pattern; names elsewhere in the subject remain untouched.
    speaker_labels = {speaker, display}
    if person is not None:
        speaker_labels.add(person.handle)
    for label in sorted((item for item in speaker_labels if item), key=len,
                        reverse=True):
        lead = re.sub(rf"^{re.escape(label)}\s+on\s+", "", lead,
                      count=1, flags=re.I)

    lead_ok, lead_reason = validate_lead_in(lead)
    if not lead_ok:
        verify.append(f"lead-in rejected: {lead_reason}")
    # Repair mangled team names in the lead-in too, then flag each team.
    lead, lead_fixes = repair_team_names(lead)
    corrections.extend(lead_fixes)
    # The desk's own sentence, not the speaker's words, so an agent put right here is not declared:
    # the auditor holds the declared list to the quote's own repairs.
    lead, _ = repair_agent_names(lead, body)
    lead, lead_player_fixes = repair_player_names(lead, full_transcript)
    corrections.extend(lead_player_fixes)

    # NO FLAGS IN THE LEAD-IN.
    #
    # Both of the editor's published cards keep it plain prose:
    #
    #     🎙️ FNS 🇨🇦 on who wins Champions 🏆:
    #     🎙️ Shanks 🇨🇦 on pro players retiring from ranked:
    #
    # The flag belongs to the BYLINE (whose words these are) and to names
    # inside the QUOTE (who is being talked about). The lead-in is the desk's
    # own sentence, and flagging it produced "on whether players hesitate to
    # join Sentinels 🇺🇸" — 23 of 34 clip cards — against a house style that
    # has never done that in 320 cards.
    #
    # It also removes a whole bug class. "who" is a real roster handle, so
    # annotate_players_with_flags turned "on who's responsible for MIBR's
    # season" into "on who 🇺🇸's responsible" — the Life/Feels/HomE collision
    # again, on a path the determiner rule never covered. Names in the
    # lead-in are still REPAIRED (Zbroza -> Subroza) and still cased
    # correctly; they are simply not decorated.
    #
    # TEAMS in the lead-in stay plain, as above. PLAYERS no longer do.
    # George, 20 October, on "🎙️ FNS 🇨🇦 on valyn to MIBR:" — "valyn should
    # have a united states logo". The card's subject is a person and the
    # reader is owed their nationality. His own example draws the line for us:
    # he asked for valyn's flag and said nothing about the bare MIBR sitting
    # one word later, which is the shape the 23-of-34 clip-card regression was
    # about. So: players flagged, teams not.
    #
    # 125 of 2,712 stored cards (4.6%) name a player ONLY in the lead-in, so
    # this is the sole route to a flag on them. The "who 🇺🇸" bug class stays
    # shut because `who` resolves to nobody among the rostered players and the
    # grammar gate rejects it anyway.
    lead_teams: set[str] = set()

    # Short names a listener resolves from context and no alias can.
    #
    # Runs BEFORE any flag is placed, because the flag follows the name: a
    # card reading "Oxy brought Cain keiko ... And then John, right?" had no
    # flag on Cain or John for the same reason it had the wrong spelling —
    # neither resolved to anybody. "Cain" resolves to a different real player
    # and "john" is 36-of-37 somebody else's friend, so both are licensed by
    # the card naming the player's own team or a current teammate, and the
    # evidence goes on the card. See spoken_forms for the measurements.
    body, spoken_body_notes = repair_spoken_forms(body, lead)
    verify.extend(spoken_body_notes)
    lead, spoken_lead_notes = repair_spoken_forms(lead, body)
    verify.extend(spoken_lead_notes)

    # Flag teams named inside the quote, as the approved cards do:
    #   "Does anyone actually think VARREL 🇯🇵 is a bad team?"
    # Teams already flagged in the lead-in are skipped so the same flag does
    # not appear twice on one card.
    body, body_flag_notes, _ = annotate_quote_teams(body, already_flagged=lead_teams)
    verify.extend(body_flag_notes)

    # Players: the BODY is annotated first, and the lead-in is chained off it.
    #
    # The order used to run the other way, which put a person's only flag in
    # the desk's own lead-in sentence while the speaker's words named them
    # bare. George, 29 October 2026, on an ardiis card reading "preferring
    # brawk 🇺🇸 over Verno 🇺🇸" above a quote that says brawk three times with
    # no flag at all: "brawk with no flag in the text".
    #
    # Measured across 54 decks and 369 de-duplicated cards before changing
    # this. The house rule is ONE FLAG PER WRITTEN FORM PER CARD — 41 of 41
    # repeated team forms are bare on the second appearance, 11 of 11 bodies
    # flag the first mention only, and no card has ever carried one form's
    # flag twice. So the chain stays; only its direction changes. Teams
    # already behave this way, because `lead_teams` is empty and the body
    # therefore wins every team flag: 101 body team mentions carry a flag the
    # lead-in did not. Players were the sole entity whose flag could end up
    # living outside the quote, and that asymmetry is what George saw.
    #
    # The 6 cards on disk with a bare player in the body are not precedent
    # for the old order: all 113 body flags in the corpus are teams, because
    # the body player path has only existed since 20 October. They are dead
    # code, not approvals.
    #
    # annotate_named_players inserts once per handle per text, so the body
    # still gets exactly one flag on the first mention, never three.
    body, player_flag_notes, body_players = annotate_named_players(body)
    verify.extend(player_flag_notes)

    lead, lead_flag_notes, _ = annotate_named_players(
        lead, already_flagged=body_players
    )
    verify.extend(lead_flag_notes)

    # People the MODEL identified, for the mentions grammar cannot reach: a
    # bare list position ("and OXY separate") and a mangled name that collides
    # with another nationality ("king" for LEV's kiNgg, where the roster's only
    # `king` is a teamless Canadian). The identification adds a flag to the
    # speaker's own word and never changes it — see validated_identifications.
    identifications, id_notes = validated_identifications(people, body)
    body, _ = annotate_identified_players(
        body, identifications, already_flagged=body_players
    )
    verify.extend(id_notes)

    blocks = scan_hard_blocks(body)
    if crosses_speaker_turn(quote):
        blocks.append("crosses_speaker_turn")

    # Four paragraphs suit a card of ordinary length — the 2 October deck ran a
    # median of 161 characters. A longer quote folded into four leaves the last
    # paragraph holding three or four sentences, which reads as a wall. The
    # budget now grows with the quote so a stitched or full-context card breaks
    # where the speaker breathed.
    beats = [capital_i(beat) for beat in split_into_beats(body, max_beats=beat_budget(body))]
    quoted = "\n\n".join(beats)

    header = f"🎙️ {display} {flag} on {lead}:".replace("  ", " ")
    card_text = f"{header}\n\n\"{quoted}\""

    # Closing line in the account's own voice. OFF by default — the editor
    # asked for quotes only, so a card ends on the speaker's words. The
    # machinery is kept behind a flag rather than deleted.
    closing = ""
    if allow_closer:
        closing = normalize_closer(closer)
        if closing:
            ok, why = validate_closer(closing)
            if ok:
                card_text += f"\n\n{closing}"
            else:
                verify.append(f"closer rejected: {why}")
                closing = ""

    credit = credit_for(source_name, is_own_stream=is_own_stream)
    if credit:
        card_text += f"\n\n[{credit}]" if not credit.startswith("[") else f"\n\n{credit}"

    # The stream credit — "[FNS Stream, Aug 29]" — is the reader's route back
    # to the source. It carries the date the words were said, in Pacific, not
    # the date this card was built. Composed upstream in source_credit.py so
    # this function stays free of network calls.
    if stream_credit:
        card_text += f"\n\n{stream_credit}"

    # Any claim a reader could look up goes to Verify, always. The word list this
    # used to be — first|most|only|record — flagged thirteen cards on George's deck
    # of 28 September 2026 and only three of them claimed anything: "I was happy in
    # the first half", "On most maps, they play double duelist" and "that's the only
    # copium I got" are ordinary speech. substance carries the one rule, so a card
    # cannot come out of the two paths with two differently worded notes about the
    # same sentence.
    claim, why = makes_a_checkable_record_claim(body)
    if claim and not any("claims a record" in note for note in verify):
        verify.append(why)

    # Mangled names are flagged for a human, never silently repaired.
    verify.extend(detect_name_manglings(body))
    masked = masked_profanity_note(body)
    if masked:
        verify.append(masked)
    repeat_note = repeated_sentence_note(body)
    if repeat_note:
        verify.append(repeat_note)
    unknown_names = unknown_capitalised_names(body)
    for name in unknown_names:
        # Already named by SUSPECT_VALORANT_MANGLINGS above, which ran on the
        # whole body a few lines up. Tested against the word itself rather than
        # by scanning the notes, so an unrelated note that happens to quote the
        # same word cannot silence this one.
        if any(pattern.search(name)
               for pattern, _likely, _kind in SUSPECT_VALORANT_MANGLINGS):
            continue
        # Not a player at all. The roster note is true but useless for an agent,
        # and agents.misheard_thing carries every agent in agents.py, so a name
        # Riot ships next month needs no new pattern.
        thing, kind = misheard_thing(name)
        if thing:
            verify.append(not_a_player_note(name, thing, kind))
            continue
        verify.append(f"'{name}' is not in roster.json — confirm it is a real name")
    # A card whose casing is alive enough to produce a note can never also be
    # told its casing is dead, so this is only ever the rail reporting that it
    # could not run — never a second opinion on top of one that did.
    if not unknown_names and casing_is_dead(body):
        verify.append(
            "the transcriber returned this quote with no capitals of its own, so "
            "no name in it was checked against roster.json; listen to the clip "
            "before posting")

    dangling = dangling_subject_note(body, lead_in if isinstance(lead_in, str) else "")
    if dangling:
        verify.append(dangling)

    # Last of the rails, because it is the only one that reads the finished card
    # rather than the quote: the byline, the beats, the source credit and every
    # flag the rails above added are all in the count X will do.
    #
    # Nothing told George a card was unpostable. render_deck has always drawn the
    # count and reddened it past 280, and tweet_compose.draft_for has always
    # raised it — but draft_for runs at the composer, long after the deck is
    # read, so the deck's chip was the only warning and it carries no reason.
    # Across the 727 cards of the fourteen archived decks to 2 November 2026,
    # 288 are over the limit and not one carries a note. On the 2 November deck
    # itself it is 17 of 55.
    #
    # A note and not a block, and emphatically not a trim: the house rule is to
    # tighten by deleting, by hand, and a machine that shortens a quote is a
    # machine that misquotes. The number is what George needs — a card 5 over is
    # a word, a card 300 over is a different quote.
    over = weighted_tweet_length(card_text) - TWEET_LENGTH_LIMIT
    if over > 0:
        verify.append(
            f"{over} character(s) OVER the {TWEET_LENGTH_LIMIT} limit "
            f"({weighted_tweet_length(card_text)} as X counts them) — it cannot be "
            f"posted as it stands; cut by deleting, never by rewording")

    # Corrections are collected from the quote and the lead-in separately, so
    # the same repair can be logged twice. Dedupe while preserving order.
    seen_fix: set[str] = set()
    corrections = [
        fix for fix in corrections
        if not (fix in seen_fix or seen_fix.add(fix))
    ]

    return Card(
        text=card_text,
        speaker=display,
        flag=flag,
        lead_in=lead,
        # As the card prints it: audit.py wants the stored quote and the card's quote to match exactly.
        quote=capital_i(body),
        beats=beats,
        credit=credit,
        corrections=corrections,
        blocks=blocks,
        verify=verify,
        closer=closing,
    )
