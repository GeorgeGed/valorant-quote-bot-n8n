"""Give every card its two images and its credit line.

Reads a batch produced by the pipeline, adds:

  * `streamCredit`  — "[FNS Stream, Aug 29]", the date in Pacific
  * `images`        — two 5:7 JPEGs, speaker plus subject team
  * `aboutTeam`     — the team the quote is about, or "" if it is about nobody

The interesting decision is `about_team`. A card about another team gets that
team's photo as its second image; a card about the speaker's own team, or about
no team at all, gets a second photo of the speaker. So the lead-in has to be
read for a team name, and a wrong read costs a wrong face on the card.

Teams are matched against the roster's own names and aliases rather than a
hand-written list, and the match must be a whole word: "TS" inside "GUTS" is
not Team Secret. Lead-ins already carry flag emoji ("KC 🇫🇷's turnaround"), so
those are stripped before matching.

    python worker/enrich_cards.py /tmp/v2.json --out /tmp/v3.json
    python worker/enrich_cards.py /tmp/v2.json --out /tmp/v3.json --limit 5
"""

from __future__ import annotations

import argparse
import json
import re
import requests
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from card_polish import fix_team_casing, restore_speaker_flag  # noqa: E402
_OTHER_VOICE_DOUBT = re.compile(
    r"co-stream|nothing in the audio proves|same words also appear|guest appearance"
    r"|watch party has no matching transcript", re.I)
_HOST_DOUBT = "original stream host unavailable"


def title_named_clip_note(card: dict) -> bool:
    """Turn a clip's unknown-host hold into a listen-first note. True when it did."""
    from editorial import find_person

    if card.get("sourceKind") != "clip" or not card.get("sourceHostUnverified"):
        return False
    if not card.get("voiceUnverified") or card.get("guestOn"):
        return False
    warnings = card.get("_warnings") or []
    if any(_OTHER_VOICE_DOUBT.search(w) for w in warnings if _HOST_DOUBT not in w):
        return False
    person = find_person(card.get("_streamer") or card.get("speaker") or "")
    if not person or not person.flag_verified:
        return False
    card["voiceUnverified"] = False
    card["_warnings"] = [w for w in warnings if _HOST_DOUBT not in w] + [
        f"clip titled with {person.handle} alone; the channel does not say whose "
        "stream it is — listen before posting"]
    return True


from editorial import (  # noqa: E402
    display_handle,
    is_player_entry,
    named_player_handles,
    unknown_capitalised_names,
)
from standalone import judge_and_order, rotate_by_streamer  # noqa: E402
from image_roster import canonical_handle, load_merged  # noqa: E402
from liquipedia_names import (  # noqa: E402
    DEFAULT_CACHE_PATH,
    LiquipediaNameVerifier,
    RequestPacer,
    load_or_refresh,
)
from source_credit import credit_line  # noqa: E402
from agents import AGENT_NAMES, GUNS, MAPS  # noqa: E402
from substance import repair_names  # noqa: E402
from attribution import check_card, is_watch_party  # noqa: E402

# Emoji flags and other pictographs: stripped before a team match so that
# "KC 🇫🇷's turnaround" matches KC.
_EMOJI = re.compile(
    "[\U0001F1E6-\U0001F1FF\U0001F300-\U0001FAFF\U00002600-\U000027BF\uFE0F]+"
)

# Words that look like team codes but are not, in the positions lead-ins use
# them. Without this, "TS" and "EF" match constantly.
AMBIGUOUS_CODES = {"TS", "EF", "GE", "M8", "NS", "TH", "TL", "T1", "C9", "G2"}


def strip_emoji(text: str) -> str:
    """Remove flag emoji and tidy the space they leave behind.

    "KC 🇫🇷's turnaround" -> "KC's turnaround". Collapsing the gap matters
    because a leftover space splits a possessive off its name, and anything
    reading the result word by word then sees "KC" and "'s" separately.
    """
    without = _EMOJI.sub("", text or "")
    # A removed emoji leaves " 's" or a double space. Close both up.
    without = re.sub(r"\s+([',.\u2019])", r"\1", without)
    return re.sub(r"\s{2,}", " ", without).strip()


def team_names(roster: dict) -> list[tuple[str, str]]:
    """(pattern, canonical name) for every team, longest first.

    Longest first so "Team Liquid" wins over "Liquid", and "Paper Rex" is not
    beaten by a stray "Rex".
    """
    entries: list[tuple[str, str]] = []
    for code, team in roster.get("teams", {}).items():
        name = team.get("name", code)
        forms = {name, code, *team.get("aliases", [])}
        for form in forms:
            form = (form or "").strip()
            if form:
                entries.append((form, name))
    entries.sort(key=lambda pair: -len(pair[0]))
    return entries


def speaker_has_no_photos(result) -> bool:
    """True when the finder reported the speaker simply does not exist in the
    archive — not that the pool was thin or a download was throttled.

    The distinction matters: a throttled download should be retried, but a
    watchparty streamer who never played a pro match will never have a photo,
    so retrying is pointless and the card needs a different second image.
    """
    return any("no photo of" in (w or "") for w in (result.warnings or []))


def repeats_a_photo(result) -> bool:
    """True when the same photo fills more than one slot on one card.

    Two of the same face is worse than a face and a team shot, and it is the
    signature of an exhausted pool rather than a good editorial choice.
    """
    ids = [getattr(image, "photo_id", None) for image in (result.images or [])]
    ids = [i for i in ids if i]
    return len(ids) > len(set(ids))


def team_fallback_image(finder, team_name: str):
    """A second photo of the team, for a speaker who has none of their own.

    Returns None rather than raising: a missing second image is a warning on
    the card, never a crashed run.
    """
    try:
        code = finder.team_code(team_name)
        if not code:
            return None
        return finder._team_image(code, team_name)
    except Exception:  # noqa: BLE001 - a missing image must not kill the batch
        return None


def load_transcripts(paths: list[str]) -> dict[str, list[dict]]:
    """Word lists keyed by VOD URL, for the voice check.

    Scoped per VOD deliberately: every stream starts at t=0, so a flat
    timeline would check a quote against a different streamer's audio — the
    same bug audit.py had.
    """
    out: dict[str, list[dict]] = {}
    for name in paths or []:
        # glob.glob handles absolute patterns; Path().glob refuses them.
        import glob as _glob
        matches = [Path(p) for p in _glob.glob(name)] or [Path(name)]
        for path in sorted(matches):
            if not path.exists():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            url = data.get("vodUrl") or ""
            words = data.get("words") or []
            if url and words:
                out[url] = words
    return out


def person_image(finder, handle: str):
    """One photo of another player — the subject of the quote.

    Returns None rather than raising: a player with no photos (a Game Changers
    pro, a new signing) leaves the card with the speaker's own second image,
    which is the existing behaviour and still ships two pictures.
    """
    try:
        result = finder.for_quote(handle)
        return result.images[0] if result.images else None
    except Exception:  # noqa: BLE001 - a missing image must not kill the batch
        return None


def about_person(lead_in: str, roster: dict) -> str:
    """The PLAYER this card is about, read from the lead-in. "" if none.

    about_team() only ever looked for teams, so a card about Oxy or Keiko got
    two photos of the speaker — the editor caught this three times in one deck
    ("zellsis is talking about jawgemo", "zellsis is talking about keiko from
    NRG"). A quote about another player is that player's story with the
    speaker's byline, exactly as it is for a team.

    Only the lead-in is read, for the same reason as about_team: the quote may
    name five people in passing without being about any of them.
    """
    text = strip_emoji(lead_in or "")
    if not text:
        return ""

    # Handles, and aliases of five letters or more: the transcript writes SiuFatBB as "Suphat", and his card
    # on 22 September got a second photo of the speaker instead of him. Shorter aliases ("alex") are common
    # first names and would claim people the card is not about.
    names = []
    for person in roster.get("players", []):
        handle = (person.get("handle") or "").strip()
        if len(handle) >= 3:
            names.append((handle, handle))
        for alias in person.get("aliases") or []:
            alias = str(alias).strip()
            if handle and len(alias) >= 5:
                names.append((alias, handle))
    # Longest first so "TenZ" is not shadowed by a shorter overlapping handle.
    names.sort(key=lambda pair: len(pair[0]), reverse=True)

    # A handle that is also an English word ("nobody", "slowly", "AfteR", "signed": the China rosters are full of
    # them) counts only where the lead-in writes it as a name, capitalised. "slowly improving" is not TYLOO's slowly.
    try:
        from editorial import _handles_that_are_words
        word_handles = _handles_that_are_words()
    except Exception:  # noqa: BLE001 - no editorial config here: the hand list below still applies
        word_handles = frozenset()

    for name, handle in names:
        if name.lower() in _AMBIGUOUS_HANDLES or handle.lower() in _AMBIGUOUS_HANDLES:
            continue
        hits = list(re.finditer(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.I))
        if name.lower() in word_handles or handle.lower() in word_handles:
            hits = [m for m in hits if text[m.start()].isupper()]
        if hits:
            if names_an_agent_not_a_player(name, text):
                continue
            return handle
    return ""


# Handles that are also ordinary words. "Oxy" and "Jaws" are real players, but
# a lead-in mentioning "the boxy angles" must not match. Kept deliberately
# short: only words that appear in normal English editorial prose.
_AMBIGUOUS_HANDLES = {
    "sky", "will", "sound", "may", "less", "key", "run", "art", "king",
    "america", "kings", "boss", "flow", "storm", "crown", "cop",
}

# Agent names that are ALSO real players: Neon plays for LEV, skye for TS.
# Blanket-excluding these was wrong — it would drop every genuine card about
# those two. The name alone cannot decide it, so the lead-in does.
_AGENT_ALSO_PLAYER = {"neon", "skye"}

# Agent names that no current player shares. Safe to exclude outright.
#
# The agent roster is agents.py, but this set is NOT all of it: Neon plays for
# Leviatan and Skye for Team Secret, so excluding those two outright would hide
# a real person. Asking the roster which names are taken keeps that true when
# the next player picks an agent's name as a handle — and when the next agent
# is named after an existing player.
def _agents_that_are_not_players() -> set[str]:
    from editorial import find_person
    return {name for name in AGENT_NAMES if find_person(name) is None}


_AGENT_ONLY = _agents_that_are_not_players()

# Talk about a character in the game, not a person: balance, picks, abilities.
# "Neon's current balance in the meta" is the agent; "Neon's aim on Ascent" is
# the LEV player.
_AGENT_CONTEXT = re.compile(
    r"\b(?:balance[ds]?|balancing|meta|pick ?rate|nerf(?:ed|s)?|buff(?:ed|s)?|"
    r"agent|ult(?:imate)?|abilit(?:y|ies)|kit|comp(?:osition)?s?|"
    r"duelist|controller|initiator|sentinel|"
    r"tier list|viable|overpowered|broken in)\b",
    re.I,
)


def names_an_agent_not_a_player(handle: str, lead_in: str) -> bool:
    """True when this name is being used as a VALORANT agent, not a person."""
    low = handle.lower()
    if low in _AGENT_ONLY:
        return True
    if low in _AGENT_ALSO_PLAYER:
        return bool(_AGENT_CONTEXT.search(lead_in or ""))
    return False


# A MANGLED NAME, RESOLVED AGAINST THE TEAM THE CARD IS ABOUT.
#
# George, 27 September 2026, on "ardiis on Yampii being Vitality's best player": "he is talking about
# jamppi". Whisper wrote Yampii, the roster has Jamppi on Vitality, and because no rule knew that spelling
# the card named a player who does not exist and carried a photo of the wrong man. A near-miss of a roster
# handle is a guess on its own — but a near-miss of a handle on the very team the card is about, when the
# lead-in names nobody else, is the same corroboration the ambiguous mangling gate already demands.
def near_miss_on_team(lead_in: str, team: str, roster: dict,
                      threshold: float = 0.72) -> tuple[str, str]:
    """(handle, mangled form) for a name the captions mangled, or ("", "")."""
    from difflib import SequenceMatcher
    if not lead_in or not team:
        return "", ""
    squad = [p for p in (roster.get("players") or [])
             if str(p.get("team") or "").lower() in {team.lower(), _team_code(team, roster).lower()}]
    if not squad:
        return "", ""
    known = {str(p.get("handle") or "").lower() for p in (roster.get("players") or [])}
    best = ("", "", 0.0)
    for token in re.findall(r"(?<![\w-])([A-Z][\w']{2,15})(?![\w-])", strip_emoji(lead_in)):
        low = token.lower()
        if low in known or low in _NOT_A_NAME:  # a real handle, or plain English
            continue
        for person in squad:
            for form in [person.get("handle", "")] + list(person.get("aliases") or []):
                if not form:
                    continue
                score = SequenceMatcher(None, _loose(low), _loose(form)).ratio()
                if score > best[2]:
                    best = (person.get("handle", ""), token, score)
    return (best[0], best[1]) if best[2] >= threshold else ("", "")


# What a caption does to a handle. Whisper hears Jamppi as "Yampii" because in
# Finnish the J IS a Y; it doubles and undoubles letters freely, and it swaps
# the consonants that sound alike. Comparing the two names after this runs is
# what separates a mangling from a different player: yampii and jamppi both
# fold to "jampi", while Derke and Chronicle stay themselves.
def _loose(name: str) -> str:
    text = re.sub(r"[^a-z0-9]", "", str(name).lower())
    text = re.sub(r"^y(?=[aeiou])", "j", text)
    text = (text.replace("ph", "f").replace("ck", "k").replace("c", "k")
                .replace("z", "s").replace("w", "v"))
    return re.sub(r"(.)\1+", r"\1", text)


# Words a lead-in uses as ordinary English. A near-miss against one of these is
# the comparison finding nothing, not a player being named.
_NOT_A_NAME = {
    "attack", "attacks", "defence", "defense", "champions", "masters", "best",
    "team", "teams", "group", "groups", "stage", "map", "maps", "series",
    "round", "rounds", "game", "games", "player", "players", "meta", "comp",
}


# George, 30 October 2026, on a Shanks card: "more problems with quote bot clezrly".
# The card's own lead-in said "Paper Rex roster changes" and the quote underneath
# said "Pooper Rex" twice. The proof that the transcriber had failed was already
# inside the card, and nothing compared the two halves: the body is repaired
# against the transcript and the lead-in is repaired on its own, so neither can
# corroborate the other.
#
# This is the team-shaped sibling of near_miss_on_team above, and it inherits
# that check's reasoning: a near-miss of a team name is a guess on its own, but a
# near-miss of the team the card's OWN lead-in names is the same corroboration the
# ambiguous mangling gate already demands.
#
# It tags, it never rewrites. "Pooper" is one word of a two-word name, so
# substituting it produces "Paper Rex Rex"; and "Pooper Rex" is a live derisive
# nickname, so a speaker may one day mean it. The repair tier is TEAM_MANGLINGS
# and it stays a human's decision.

# Words of a team name too generic to compare a stray against on their own:
# "Gaming" near-misses half the roster.
_GENERIC_TEAM_WORD = frozenset({
    "esports", "esport", "gaming", "team", "club", "academy", "united", "the",
    "sports", "games", "game", "global", "international", "pro",
})


def team_compare_forms(roster: dict) -> dict[str, list[str]]:
    """Canonical team name -> every spelling worth comparing a stray word to.

    The whole name AND its individual words, because the transcriber usually
    mangles one word and leaves the other alone. "Pooper" scores 0.667 against
    "Paper Rex" and is missed; against "Paper" it scores 0.80 and is caught.
    """
    out: dict[str, list[str]] = {}
    for code, team in (roster.get("teams") or {}).items():
        if not isinstance(team, dict):
            continue
        canonical = team.get("name", code)
        whole = {canonical}
        for alias in team.get("aliases") or []:
            if alias:
                whole.add(str(alias))
        parts = set(whole)
        for form in whole:
            for token in re.findall(r"[^\W_]+", form, re.UNICODE):
                if len(token) >= 4 and token.lower() not in _GENERIC_TEAM_WORD:
                    parts.add(token)
        out[canonical] = sorted(parts)
    return out


def _teams_named_in(lead_in: str, forms: dict[str, list[str]]) -> dict[str, list[str]]:
    """Every team the lead-in names.

    about_team() returns only the FIRST match in roster order, so on a lead-in
    naming two teams it would compare against the wrong half.
    """
    haystack = strip_emoji(lead_in or "")
    found: dict[str, list[str]] = {}
    for canonical, spellings in forms.items():
        for form in spellings:
            if len(form) < 4:
                continue
            if re.search(rf"(?<![\w-]){re.escape(form)}(?![\w-])", haystack, re.I):
                found[canonical] = spellings
                break
    return found


def team_spelling_conflicts(lead_in: str, body: str, roster: dict,
                            threshold: float = 0.72) -> list[tuple[str, str]]:
    """(stray word, team the lead-in names) where the card spells one team twice.

    Candidates come from unknown_capitalised_names, so the whole vocabulary of
    ordinary words it already clears is inherited rather than rebuilt.

    Measured over the 490 distinct cards in posted_cards.json and the 46 archived
    batches: three tagged, and all three are genuine transcriber manglings —
    "Nongsham" and "Nongshams" against a lead-in naming Nongshim (one of those
    cards spells it correctly two sentences earlier, the transcriber disagreeing
    with itself inside one quote), and "Loudwood would win out", where LOUD was
    fused to the next word. The threshold is near_miss_on_team's, deliberately.
    """
    from difflib import SequenceMatcher

    forms = team_compare_forms(roster)
    named = _teams_named_in(lead_in, forms)
    if not named:
        return []
    hits: list[tuple[str, str]] = []
    for stray in unknown_capitalised_names(strip_emoji(body or "")):
        best = ("", 0.0)
        for canonical, spellings in named.items():
            # A word the team's own name contains is not a contradiction of it:
            # "Rex" is the half of "Pooper Rex" the transcriber got right.
            if any(stray.lower() == form.lower() for form in spellings):
                continue
            for form in spellings:
                score = SequenceMatcher(None, _loose(stray), _loose(form)).ratio()
                if score > best[1]:
                    best = (canonical, score)
        if best[1] >= threshold:
            hits.append((stray, best[0]))
    return hits


_PERSON_FORM_INDEX: tuple[dict, tuple[dict[str, str], list[tuple[str, str]]]] | None = None


def _person_form_index(roster: dict) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """(single-word form -> handle, [(multi-word form, handle)]).

    Built once per roster rather than walked per card. Scanning all 3793 players
    with a regex per form cost 17.3 ms a card against team_spelling_conflicts'
    0.4, measured over the 234 archived lead-in + quote pairs; with the index it
    is 0.04.
    """
    global _PERSON_FORM_INDEX
    if _PERSON_FORM_INDEX and _PERSON_FORM_INDEX[0] is roster:
        return _PERSON_FORM_INDEX[1]
    single: dict[str, str] = {}
    multi: list[tuple[str, str]] = []
    for entry in (roster.get("players") or []):
        handle = str(entry.get("handle") or "").strip()
        if len(handle) < 3:
            continue
        for form in [handle] + [str(a) for a in (entry.get("aliases") or []) if a]:
            low = form.strip().lower()
            if len(low) < 3:
                continue
            if re.fullmatch(r"[\w'’-]+", low):
                single.setdefault(low, handle)
            else:
                multi.append((low, handle))
    index = (single, multi)
    # Memoised on the caller's own roster object rather than inside it: the
    # roster is shared and the batch is what gets written out, so nothing of
    # ours belongs in it.
    _PERSON_FORM_INDEX = (roster, index)
    return index


def _people_named_in(lead_in: str, roster: dict) -> dict[str, set[str]]:
    """handle -> every spelling the roster knows for it, for each person the
    lead-in names. The person-shaped sibling of _teams_named_in."""
    plain = strip_emoji(lead_in or "")
    single, multi = _person_form_index(roster)
    # The guards about_person already carries, and which this rail cannot do
    # without. Measured over the 234 archived lead-in + quote pairs: without
    # them the lead-in "names" a person 47 times and about 45 are ordinary
    # words or game nouns - AfteR x10, Impact x4, Luke x3, OuTLaW x3 (the gun),
    # Neon x3 (the agent), Will x3, Loss x3, spike - and the rail raised 7
    # false notes (fakes->Fake, outlaws->OuTLaW, lose/lost->Loss x4,
    # plucked->Luke). With them: zero. enrich_cards.py:206 records this exact
    # failure by name: "'slowly improving' is not TYLOO's slowly".
    #
    # A word handle is dropped as a comparison TARGET as well as a source,
    # which is what kills outlaws->OuTLaW and plucked->Luke.
    try:
        from editorial import _handles_that_are_words
        word_handles = _handles_that_are_words()
    except Exception:  # noqa: BLE001 - no editorial config: no note, never a crash
        return {}
    things = {n.lower() for n in AGENT_NAMES} | set(MAPS) | set(GUNS)
    handles: set[str] = set()
    for match in re.finditer(r"[\w'’-]{3,}", plain):
        token = match.group(0)
        low = token.lower()
        found = single.get(low)
        if not found:
            # The token class holds the apostrophe, so a possessive arrives
            # whole: "on Karon's baiting" tokenises to "karon's" and misses.
            # That is not an edge case — the desk's lead-ins are overwhelmingly
            # possessive ("on Luxio's lurking impact", "on LOUD's attack
            # approach"), so without this the rail is silent on almost every
            # card it exists for. Measured: 0 of 4 real spellings caught
            # before, 4 of 4 after, and the false-note corpus stays at zero.
            bare = re.sub(r"['’]s$", "", low)
            if bare == low:
                continue
            low, found = bare, single.get(bare)
            if not found:
                continue
        if low in _AMBIGUOUS_HANDLES or found.lower() in _AMBIGUOUS_HANDLES:
            continue
        if low in things or found.lower() in things:
            continue
        if low in word_handles or found.lower() in word_handles:
            continue
        handles.add(found)
    low_all = plain.lower()
    for form, handle in multi:
        if form in low_all:
            handles.add(handle)
    if not handles:
        return {}
    named: dict[str, set[str]] = {}
    for entry in (roster.get("players") or []):
        handle = str(entry.get("handle") or "").strip()
        if handle not in handles:
            continue
        named[handle] = {
            f.strip().lower()
            for f in [handle] + [str(a) for a in (entry.get("aliases") or []) if a]
            if len(f.strip()) >= 3
        }
    return named


def person_spelling_conflicts(lead_in: str, body: str, roster: dict,
                              threshold: float = 0.80) -> list[tuple[str, str]]:
    """(stray word, person the lead-in names) where the card spells one PERSON
    twice.

    team_spelling_conflicts above has caught this for teams since 30 October and
    is the only rail that fired on George's deck of 4 November: card 23 said
    "Louder" of LOUD and drew the right note, while cards 8 ("Caron" of Karon)
    and 67 ("Luxio" of lukxo) drew only "is not in roster.json", because the
    thing mangled was a person and this function did not exist.

    Case-INSENSITIVE, unlike every other name rail in the desk, which all read
    unknown_capitalised_names and therefore see nothing in a quote the
    transcriber left in lower case. Lowering case for the general rail was
    measured and rejected — it takes one deck's roster notes from 21 to 84 — but
    the comparison here is against the one or two people the card's OWN lead-in
    names, so the search space is a handful of spellings rather than 4120.
    Measured over the 234 lead-in + quote pairs of the 46 archived batches: ZERO
    notes at this threshold, and 'Caron' scores 1.00 against Karon (_loose maps
    c to k) and 'Luxio' 0.80 against lukxo. The ordinary-word filter is
    load-bearing and not decoration: without it the same corpus raises three
    false notes, 'bro' against brawk twice and 'than' against Ethan.

    It does NOT reach card 43, where the lead-in says saadhak and the quote says
    "sassy": that folds to 0.40 against saadhak and 1.00 against Sacy, a
    DIFFERENT player, so no rail may resolve it and the house rule forbids
    guessing. Nothing here may be widened to reach it: a case-insensitive scan
    of the body against anything broader than the lead-in's own people raises
    1299 candidates on 661 distinct tokens over those same 234 cards, "playing",
    "says", "player", "game" and "year" among them.
    """
    from difflib import SequenceMatcher

    named = _people_named_in(lead_in, roster)
    if not named:
        return []
    try:
        from editorial import (CLOSED_CLASS_WORDS, GAMING_ACRONYMS,
                               NOT_A_NAME_VOCABULARY, _ordinary_english_floor,
                               roster_name_forms)
        known = roster_name_forms()
        ordinary = (NOT_A_NAME_VOCABULARY | CLOSED_CLASS_WORDS
                    | GAMING_ACRONYMS | _ordinary_english_floor())
    except Exception:  # noqa: BLE001 - no editorial config: no note, never a crash
        return []
    hits: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9’']{2,}",
                          strip_emoji(body or "")):
        # Same possessive trap as the lead-in side: the token class holds the
        # apostrophe, so "Luxio's being aggressive" arrives as "luxio's" and
        # scores 0.67 against "lukxo" instead of the 0.80 the bare name
        # reaches. The quotes on this desk are full of possessives, so without
        # this the rail is silent on exactly the cards it was written for.
        # The bare name is also what George should read in the note.
        token = re.sub(r"['’]s$", "", raw)
        if len(token) < 3:
            continue
        low = token.lower()
        if low in seen:
            continue
        seen.add(low)
        if low in known or low in ordinary:
            continue  # a real handle or alias, or ordinary English
        best = ("", 0.0)
        for handle, spellings in named.items():
            if low in spellings:
                continue
            for form in spellings:
                score = SequenceMatcher(None, _loose(token), _loose(form)).ratio()
                if score > best[1]:
                    best = (handle, score)
        if best[1] >= threshold:
            hits.append((token, best[0]))
    return hits


def _team_code(team: str, roster: dict) -> str:
    """The roster's code for a team name. teams is keyed BY code, with the
    display name and aliases inside, so the lookup runs the other way round."""
    want = team.strip().lower()
    for code, row in (roster.get("teams") or {}).items():
        if not isinstance(row, dict):
            continue
        forms = [code, row.get("name", "")] + list(row.get("aliases") or [])
        if any(str(f).strip().lower() == want for f in forms if f):
            return str(code)
    return team


def about_team(lead_in: str, quote: str, roster: dict,
               forms: list[tuple[str, str]] | None = None) -> str:
    """The team this card is about, read from the lead-in. "" if none.

    Only the lead-in is read, not the quote. The lead-in is the editorial
    statement of what the card is ABOUT; the quote may mention five teams in
    passing and the card is not about all five.
    """
    if forms is None:
        forms = team_names(roster)
    haystack = strip_emoji(lead_in)
    for form, name in forms:
        # Short all-caps codes are only trusted when they appear as their own
        # word AND in caps — "ts" in "sports" and "Ge" in "George" are not teams.
        if form.upper() in AMBIGUOUS_CODES and len(form) <= 2:
            if re.search(rf"(?<![\w-]){re.escape(form)}(?![\w-])", haystack):
                return name
            continue
        if re.search(rf"(?<![\w-]){re.escape(form)}(?![\w-])", haystack, re.I):
            return name
    return ""


def speaker_handle(card: dict) -> str:
    """The handle to search photos for — the card's speaker, canonicalised."""
    text = card.get("tweetDraft", "") or ""
    match = re.match(r"🎙️\s*(.+?)\s*(?:[\U0001F1E6-\U0001F1FF]{2})?\s*on\s", text)
    if match:
        return canonical_handle(strip_emoji(match.group(1)))
    return canonical_handle(card.get("_streamer", ""))


BYLINE = re.compile(
    r"(🎙️\s*)(.+?)(\s*(?:[\U0001F1E6-\U0001F1FF]{2})?\s+on\s)")


def repair_byline_name(draft: str, speaker: str) -> tuple[str, str]:
    r"""Write the byline in the roster's spelling. Returns (draft, note).

    The byline carries the Twitch login ("gofns", "sliggytv"), but the card
    should read the name the player is known by.

    The name is everything between the mic and " on ", minus the flag.
    Matching a single \S+ read "Coach" out of "🎙️ Coach Mini 🇬🇧 on …" and
    rewrote it to "🎙️ Coach Mini Mini 🇬🇧": a handle with a space in it
    doubled its own last word. Every one of Coach Mini's 65 cards then failed
    the draft-structure audit, and because one rejected card failed the whole
    render, the 20 September deck was never built.
    """
    written = BYLINE.match(draft or "")
    if not written or not speaker:
        return draft, ""
    was = strip_emoji(written.group(2)).strip()
    if not was or was.lower() == speaker.lower():
        return draft, ""
    return (draft[:written.start(2)] + speaker + draft[written.end(2):],
            f"byline: {was} -> {speaker}")


def _roster_entry(name: str, roster: dict) -> dict | None:
    needle = (name or "").strip().lower()
    for entry in roster.get("players", []):
        forms = {(entry.get("handle") or "").lower()}
        forms.update((alias or "").lower() for alias in entry.get("aliases", []))
        if needle in forms:
            return entry
    return None


def _speaker_is_player(name: str, roster: dict) -> bool:
    entry = _roster_entry(name, roster)
    return bool(entry is not None and is_player_entry(entry))


def _replace_player_casing(text: str, before: str, after: str) -> str:
    if not text:
        return text
    return re.sub(
        rf"(?<![\w-]){re.escape(before)}(?![\w-])",
        after,
        text,
        flags=re.I,
    )


def verify_card_player_names(
    card: dict,
    verifier,
    *,
    speaker: str,
    roster: dict | None = None,
) -> None:
    """Check every player name used by a finished card against Liquipedia."""
    if roster is None:
        roster, _stars = load_merged()
    text = f"{card.get('leadIn', '')}\n{card.get('verbatimQuote', '')}"
    names = set(named_player_handles(text))
    if _speaker_is_player(speaker, roster):
        names.add(speaker)

    checked: list[dict] = []
    unverified: list[dict] = []
    warnings = [
        note
        for note in card.get("_warnings", [])
        if not str(note).startswith("NAME CHECK:")
    ]
    card["_warnings"] = warnings
    for name in sorted(names, key=str.casefold):
        result = verifier.resolve(name)
        canonical = result.get("canonical") or name
        if result.get("verified") and canonical.casefold() == name.casefold():
            shown = display_handle(canonical)
            original = card.get("leadIn") or ""
            repaired = _replace_player_casing(original, name, shown)
            if repaired != original:
                card["leadIn"] = repaired
                header, separator, remainder = (
                    card.get("tweetDraft") or ""
                ).partition("\n\n")
                header = _replace_player_casing(header, name, shown)
                card["tweetDraft"] = header + separator + remainder
            checked.append(
                {
                    "input": name,
                    "canonical": shown,
                    "basis": result.get("basis"),
                    "url": result.get("url"),
                }
            )
            continue

        reason = result.get("reason") or "canonical profile id did not match"
        unverified.append({"input": name, "url": result.get("url"), "reason": reason})
        warning = (
            f"NAME CHECK: {name} could not be verified against Liquipedia "
            f"Portal:Players ({reason})"
        )
        if warning not in warnings:
            warnings.append(warning)

    metadata = {
        "source": verifier.index.get("source", ""),
        "checked": checked,
        "unverified": unverified,
    }
    source_stale = bool(verifier.index.get("stale"))
    if source_stale:
        metadata["stale"] = True
        metadata["fetchedAt"] = verifier.index.get("fetchedAt")
        stale_warning = (
            "NAME CHECK: cached Liquipedia player names used because the live "
            f"refresh failed (snapshot {verifier.index.get('fetchedAt') or 'time unknown'})"
        )
        if stale_warning not in warnings:
            warnings.append(stale_warning)
    card["nameVerification"] = metadata
    if unverified or source_stale:
        card["nameUnverified"] = True
    else:
        card.pop("nameUnverified", None)


def repair_draft_header(draft: str) -> tuple[str, list[str]]:
    """Repair editorial metadata without touching the audited quotation."""
    header, separator, remainder = draft.partition("\n\n")
    repaired, changes = repair_names(header)
    return repaired + separator + remainder, list(changes)


def fix_draft_header_team_casing(draft: str) -> tuple[str, list[str]]:
    """Case team names in metadata without rewriting the spoken quote."""
    header, separator, remainder = draft.partition("\n\n")
    repaired, changes = fix_team_casing(header)
    return repaired + separator + remainder, list(changes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", help="card batch JSON")
    parser.add_argument("--out", required=True)
    parser.add_argument("--limit", type=int, default=0, help="first N cards only")
    parser.add_argument("--workdir", default=str(Path.home() / "vqd-images"))
    parser.add_argument("--no-images", action="store_true",
                        help="credits only; skip the Flickr work")
    parser.add_argument("--drop-speaker", action="append", default=[],
                        help="remove every card from this speaker (repeatable)")
    parser.add_argument("--resume", action="store_true",
                        help="only work on cards that still lack both images; "
                             "keep everything already fetched")
    parser.add_argument("--transcripts", nargs="*", default=[],
                        help="transcript JSON (glob ok) — enables the voice "
                             "attribution check")
    parser.add_argument("--stop-at", type=float, default=0.0,
                        help="Unix time: cards not reached by then are left out "
                             "of this deck (the input is best-first)")
    args = parser.parse_args()

    data = json.loads(Path(args.batch).read_text(encoding="utf-8"))
    cards = data["quotes"]

    # Speakers the editor has removed from the set. Subroza is the standing
    # case: Riot have never photographed him, so no card of his can carry the
    # two images the format requires.
    dropped = {name.strip().lower() for name in args.drop_speaker}
    if dropped:
        before = len(cards)
        cards = [
            c for c in cards
            if (c.get("_streamer", "") or "").lower() not in dropped
            and speaker_handle(c).lower() not in dropped
        ]
        print(f"dropped {before - len(cards)} card(s) from "
              f"{', '.join(sorted(dropped))}")

    if args.limit:
        cards = cards[: args.limit]

    roster, stars = load_merged()
    forms = team_names(roster)
    name_pacer = RequestPacer()
    name_session = requests.Session()
    name_index = load_or_refresh(
        DEFAULT_CACHE_PATH,
        session=name_session,
        pacer=name_pacer,
    )
    name_verifier = LiquipediaNameVerifier(
        name_index,
        cache_path=DEFAULT_CACHE_PATH,
        session=name_session,
        pacer=name_pacer,
    )
    if name_index.get("stale") or name_index.get("unavailable"):
        print(
            "warning: Liquipedia player-name index is not fresh — unresolved "
            "names will be visibly flagged"
        )

    # Transcripts, keyed by VOD, for the voice check. Without them a card
    # cannot be attributed at all, so their absence is reported rather than
    # silently skipping the check.
    transcripts = load_transcripts(args.transcripts)
    if args.transcripts and not transcripts:
        print("warning: no transcripts loaded — voice attribution is OFF")

    finder = None
    if not args.no_images:
        from hermes_images import DEFAULT_API_KEY, ImageFinder
        finder = ImageFinder(DEFAULT_API_KEY, roster, stars, workdir=args.workdir)

    done = 0
    for index, card in enumerate(cards, 1):
        # A DECK THAT IS LATE IS A DECK HE CANNOT USE, AND ONE PAST ITS LIMIT IS NO DECK.
        #
        # George, 19 December 2026: "make sure it's ready by 9am". This loop takes 5-23s a card, so
        # the 270-card deck of 14 December took 53 minutes here and finished at 08:45, and a deck
        # past the step's limit was killed whole ("no deck tonight"). The cards arrive best-first
        # (collect_batches sorts by score), so when time runs out the weakest are the ones left out,
        # and the deck goes out with everything enriched so far.
        if args.stop_at and time.time() >= args.stop_at:
            left = cards[index - 1:]
            names = sorted({speaker_handle(c) for c in left})
            print(f"\ntime is up: the last {len(left)} of {len(cards)} cards (lowest ranked) "
                  f"are left out of this deck so it is ready on time: "
                  f"{', '.join(names)[:300]}", flush=True)
            del cards[index - 1:]
            break
        speaker = speaker_handle(card)
        skip_images = args.resume and card.get("imagesComplete")

        # The tweet draft was composed upstream, before names were repaired,
        # so a lead-in fixed in collect_batches still reads "Leviathan" here.
        # Re-apply the repair to the composed text rather than trusting that
        # the two were built in the right order.
        draft = card.get("tweetDraft") or ""
        repaired, changes = repair_draft_header(draft)

        repaired, byline_change = repair_byline_name(repaired, speaker)
        if byline_change:
            changes = list(changes) + [byline_change]

        if changes:
            card["tweetDraft"] = repaired
            card.setdefault("_warnings", []).extend(
                f"name repaired: {c}" for c in changes)

        # Restore what the composer could not add. A card built while the
        # speaker was unresolved ("youtube") ships flagless, and correcting the
        # byline afterwards does not bring the flag back — two FNS cards went
        # out as "🎙️ FNS on ..." beside four that read "🎙️ FNS 🇨🇦 on ...".
        polished, flag_note = restore_speaker_flag(
            card.get("tweetDraft") or "", speaker)
        if flag_note:
            card["tweetDraft"] = polished
            # Appended only once. Re-running enrichment over output that
            # already carries a note is the normal workflow, not an error —
            # --resume does it by design — and the unguarded append is how
            # cards 5 and 45 of the 2 November deck each shipped the same
            # VERIFY line twice. The name check 30 lines down already guards
            # its own append this way.
            warnings = card.setdefault("_warnings", [])
            if flag_note not in warnings:
                warnings.append(flag_note)

        # Team acronyms are cased, never expanded: "Lev's chances" shipped in
        # a real deck; the team is LEV.
        cased, case_changes = fix_draft_header_team_casing(
            card.get("tweetDraft") or ""
        )
        if case_changes:
            card["tweetDraft"] = cased
            card.setdefault("_warnings", []).extend(
                f"team casing: {c}" for c in case_changes)

        verify_card_player_names(
            card, name_verifier, speaker=speaker, roster=roster
        )

        subject = about_team(card.get("leadIn", ""), card.get("verbatimQuote", ""),
                             roster, forms)
        card["aboutTeam"] = subject

        # One team, two spellings, on the same card. Runs AFTER the Liquipedia
        # check, which rebuilds the NAME CHECK warnings from scratch — so this
        # note survives, and re-enriching an already-enriched batch cannot
        # double it.
        for stray, team in team_spelling_conflicts(
            card.get("leadIn", ""), card.get("verbatimQuote", ""), roster
        ):
            note = (f"NAME CHECK: the quote says '{stray}'; the lead-in says "
                    f"{team} — one team, two spellings. Listen before posting; "
                    f"do not edit the quote.")
            warnings = card.setdefault("_warnings", [])
            if note not in warnings:
                warnings.append(note)
            card["nameUnverified"] = True

        # One PERSON, two spellings. Same place and same idempotence as the team
        # check above, because it is the same fault about a different kind of
        # noun — cards 8 and 67 of the 4 November deck.
        for stray, who in person_spelling_conflicts(
            card.get("leadIn", ""), card.get("verbatimQuote", ""), roster
        ):
            note = (f"NAME CHECK: the quote says '{stray}'; the lead-in says "
                    f"{display_handle(who)} — one person, two spellings. The "
                    f"quote keeps '{stray}': post it as it stands if the "
                    f"mis-spelling reads, and drop or re-cut the card if it does "
                    f"not. Do not edit the quote.")
            warnings = card.setdefault("_warnings", [])
            if note not in warnings:
                warnings.append(note)
            card["nameUnverified"] = True

        # A card can be about a PLAYER rather than a team — "Oxy's best fit",
        # "Keiko from NRG". Those were getting two photos of the speaker.
        person = about_person(card.get("leadIn", ""), roster)
        if not person and subject:
            # The lead-in named somebody the roster has never heard of. When it is a
            # near-miss of a player on the team this card is about, that is who the
            # speaker meant, and the second photo should be him.
            person, mangled = near_miss_on_team(card.get("leadIn", ""), subject, roster)
            if person:
                card.setdefault("_warnings", []).append(
                    f"lead-in says '{mangled}'; read as {person} of {subject}")
                card["leadInMangled"] = mangled
        if person and person.lower() != speaker.lower():
            card["aboutPerson"] = person

        # A clip knows which channel it came from, so ask that rather than the
        # uploader cache, whose "alo | Esports Content Creator" matches nothing.
        # Without this an ALO Talks interview was credited "[Nbs Stream, Sep 14]",
        # a stream that never happened.
        credit = credit_line(speaker, card.get("vodUrl", ""),
                             uploader=card.get("clipChannel", ""))
        card["streamCredit"] = credit
        if credit and not card.get("tweetDraft", "").rstrip().endswith(credit):
            # Idempotent. Re-enriching an already-enriched batch — which is how
            # the approved set gets rebuilt after a fix — appended the credit a
            # second time, so every card shipped with a doubled byline.
            card["tweetDraft"] = card["tweetDraft"].rstrip() + f"\n\n{credit}"

        # A CLIP TITLED WITH ONE VERIFIED PERSON IS A NOTE, NOT A HOLD.
        #
        # George, 25 Nov 2026: "add zikz too it was broken last time". Every one of
        # the 12 Zikz cards on that morning's desk was an AloneVal clip ("Zikz On
        # Whether FNS Is an Overrated IGL") shown as UNVERIFIED SPEAKER with Copy
        # off, because a clip channel never says whose stream it cut. That doubt is
        # real but it is not evidence of another voice, the same call the
        # watch-party blanket got on 25 Sep: George reviews every card, so it is
        # printed as something to check. Only for one roster-verified person and
        # nothing else against the voice: a guest spot, shared audio or a
        # co-stream doubt keeps the hold.
        title_named_clip_note(card)

        # Is this the streamer's own voice? A co-stream carries the official
        # broadcast, guests and chat readings through one microphone, and five
        # cards went out with the wrong byline before this existed. Held, not
        # dropped — a real take does sometimes sit next to commentary, and only
        # a human can tell which.
        transcript_words = transcripts.get(card.get("vodUrl", ""), [])
        if transcript_words:
            # The stream TITLE must reach the check. On a #VCTWatchParty the
            # burden of proof inverts — most of the audio is the official cast
            # — and without the title that rule can never fire. Ten sliggy
            # cards shipped as his own words because this argument was missing.
            uncertain, why = check_card(card, transcript_words,
                                        card.get("streamTitle", ""))
            if uncertain:
                card["voiceUnverified"] = True
                card.setdefault("_warnings", []).append(why)
            elif why:
                # A doubt without evidence: the card ships wearing it.
                card.setdefault("_warnings", []).append(why)
        elif is_watch_party(card.get("streamTitle", "")):
            card["voiceUnverified"] = True
            card.setdefault("_warnings", []).append(
                "voice unverified — watch party has no matching transcript; "
                "do not attribute this card until checked")

        if skip_images:
            continue

        if finder is not None:
            result = finder.for_quote(speaker, about_team=subject or None)

            # When the card is about another PLAYER, that player is the second
            # image — a quote about Oxy is Oxy's story with the speaker's
            # byline. Only replaces the second slot, never the speaker's own.
            if person and person.lower() != speaker.lower():
                mate = person_image(finder, person)
                if mate is not None and result.images:
                    result.images = [result.images[0], mate]
                    result.warnings = list(result.warnings) + [
                        f"second image is {person}, the subject of the quote"
                    ]

            # Some speakers have no Riot photos at all — watchparty streamers
            # who never competed (sinatraa, Subroza). The rules ask for two
            # images, and a card about G2 works with two G2 photos; a card
            # with one image does not. So when the speaker is unphotographed
            # but the card names a team, fall back to two of that team.
            if not result.complete and subject and speaker_has_no_photos(result):
                # A speaker with no photos starts at zero, not one, so take as
                # many team photos as the two-image rule needs. _team_image
                # never repeats a photo for the same subject.
                added = []
                while len(result.images) + len(added) < 2:
                    extra = team_fallback_image(finder, subject)
                    if extra is None:
                        break
                    added.append(extra)
                if added and len(result.images) + len(added) >= 2:
                    result.images = list(result.images) + added
                    result.warnings = list(result.warnings) + [
                        f"no photo of {speaker} exists — using {len(added)} of {subject}"
                    ]

            # A speaker with a thin pool can repeat the same photo across cards.
            # When the card names a team, prefer a team photo over the same
            # face twice.
            if subject and repeats_a_photo(result):
                extra = team_fallback_image(finder, subject)
                if extra is not None:
                    result.images = [result.images[0], extra]
                    result.warnings = list(result.warnings) + [
                        f"only 1 photo of {speaker} exists — second is {subject}"
                    ]

            card["images"] = [
                {"path": str(image.path), "subject": image.subject,
                 "photoId": image.photo_id, "solo": image.solo,
                 "account": image.account, "uploaded": image.uploaded,
                 "licence": image.licence, "pageUrl": image.page_url}
                for image in result.images
            ]
            card["imageWarnings"] = result.warnings
            card["imagesComplete"] = result.complete
            status = "ok " if result.complete else "PART"
        else:
            status = "----"

        done += 1
        print(f"[{index}/{len(cards)}] {status} {speaker:12s} "
              f"about={subject or '(none)':14s} {credit}", flush=True)

    # ORDER THE DECK BY WHAT HE CAN POST NOW.
    #
    # George, 4 October: "feels like some of these fns quotes are still losing
    # context". Judged card by card, that morning's deck was 33 standing alone,
    # 40 needing a sentence of setup from him, 14 probably not the streamer. He
    # chose to keep all of them and lead with the ones that work, so nothing is
    # dropped — only sorted, with the reason printed on the card.
    cards, standalone_counts = judge_and_order(cards, transcripts)
    if standalone_counts:
        print("\ndeck order: " + ", ".join(
            f"{n} {verdict.replace('_', ' ')}"
            for verdict, n in sorted(standalone_counts.items(), key=lambda kv: -kv[1])))

    # THEN TAKE IT IN TURNS BY STREAMER. George, 8 December: one watch-party
    # host had 47 of 61 cards and buried everyone else. Each streamer keeps the
    # order above; the deck rotates through them from the top. See
    # standalone.rotate_by_streamer.
    cards = rotate_by_streamer(cards)

    data["quotes"] = cards
    Path(args.out).write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    complete = sum(1 for c in cards if c.get("imagesComplete"))
    # `done` counts what THIS run touched, which on a --resume pass is only
    # the stragglers. Reporting it as the file's card count read as though the
    # output had been truncated from 93 cards to 23.
    summary = f"\nwrote {args.out}: {len(cards)} cards, {complete} with both images"
    if done != len(cards):
        summary += f" ({done} processed this run, {len(cards) - done} already done)"
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
