"""Putting back what the composer could not know.

A card is assembled in code from a resolved person: handle, flag, team. When
the speaker is not resolvable at compose time the card is still built, but
flagless — and nothing ever went back to fix it.

That is how two FNS cards shipped as "🎙️ FNS on ..." while four others in the
same deck read "🎙️ FNS 🇨🇦 on ...". Both were YouTube clips, composed while
the speaker was still the literal string "youtube"; the byline was corrected
afterwards but the flag was already gone.

The published desk output is the reference:

    🎙️ FNS 🇨🇦 on who wins Champions 🏆:

    "I think LEV 🇦🇷 are probably clear favorites to win the tournament.

    You can't say otherwise, I don't think, from an objective point of view."

    [FNS Stream, Aug 30]

Three things this module restores, all mechanical, none rewording:

  SPEAKER FLAG — from the roster, only when flag_verified.

  TEAM FLAGS INSIDE THE QUOTE — "LEV 🇦🇷", "NRG 🇺🇸", "Nongshim 🇰🇷". The
  published cards carry them in the quote body, not just the lead-in.

  TEAM CASING — the desk's rule is cased, never expanded: "Lev's chances"
  is wrong, "LEV's chances" is right. lev/Lev/LEv all become LEV.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from editorial import (display_handle, find_person, load_roster,  # noqa: E402
                       team_flag)

# Teams whose casing the transcriber and the model both get wrong. The desk
# rule is to case, never expand — "prx" -> "PRX", never "Paper Rex".
_ACRONYM_TEAMS = {
    "lev": "LEV",
    "prx": "PRX",
    "nrg": "NRG",
    "mibr": "MIBR",
    "fnc": "FNC",
    "drx": "DRX",
    "trg": "TRG",
    "tln": "TLN",
    "fut": "FUT",
    "kc": "KC",
    "tsm": "TSM",
    "g2": "G2",
    "eg": "EG",
    "loud": "LOUD",
    "sen": "SEN",
    "th": "TH",
    "vit": "VIT",
    "geng": "GENG",
    "t1": "T1",
    "edg": "EDG",
    "fpx": "FPX",
    "nova": "NOVA",
    "tec": "TEC",
    "bbl": "BBL",
    "koi": "KOI",
    "gia": "GIA",
    "m80": "M80",
    "c9": "C9",
    "furia": "FURIA",
    "2game": "2GAME",
}


def _flag_emoji(text: str) -> bool:
    return any(0x1F1E6 <= ord(ch) <= 0x1F1FF for ch in text)


def _person_for(speaker: str):
    """Resolve a handle, an alias, or a Twitch login to a roster person.

    find_person() now carries the logins as roster aliases, so this is one
    lookup in the ordinary case; the HANDLE_ALIASES fallback stays for a login
    the supplement has not been told about yet.
    """
    person = find_person(speaker)
    if person is None:
        from image_roster import HANDLE_ALIASES

        alias = HANDLE_ALIASES.get((speaker or "").lower())
        if alias:
            person = find_person(alias)
    return person


def restore_speaker_flag(draft: str, speaker: str) -> tuple[str, str]:
    """Add the speaker's flag to a byline that lost it. Returns (draft, note).

    Only ever adds a flag the roster has verified. A card with no confirmed
    nationality keeps no flag — that rule predates this and is not relaxed
    here.

    The speaker may arrive as a Twitch LOGIN rather than a handle: johnqt
    streams as "johnqtcs", tck as "tck10". Three johnqt cards shipped reading
    "🎙️ johnqtcs on ..." — no flag, and a byline naming a channel instead of a
    person, while the editor's own published card reads "🎙️ JohnQT 🇲🇦".
    So the login is resolved through the alias table first, and the byline is
    rewritten to the roster's spelling of the name.
    """
    if not draft:
        return draft, ""
    lines = draft.splitlines()
    header = lines[0]
    if not header.startswith("🎙️"):
        return draft, ""

    # Already flagged, so there is nothing to restore.
    #
    # A check went in here on 2 November and came straight back out, and
    # the reason is worth more than the check was. 22 cards read
    # "🎙️ florescent 🇻🇳" while this repo's roster said
    # Florescent 🇨🇦 with flag_verified set, nothing had ever
    # compared the two, and that looked like a wrong flag shipping 22
    # times in silence.
    #
    # The byline was right. 🇻🇳 is Ava Eugene, read off vlr.gg and
    # written into roster_supplement.json on 29 October to override the
    # bulk "liquipedia Category:Canadian Players" scrape — in the tree
    # that builds the image. This repo did not have that entry, so the
    # repo was the thing that was wrong. And flag_verified proves nothing
    # on its own: load_roster stamps it onto every bulk-imported row, so a
    # check that trusts it is trusting a scrape that certified itself.
    #
    # It could not have fired in any case. draft_structure_ok() drops a
    # card whose byline disagrees with the live roster at collect time,
    # one stage before polish is called, so the note would have described
    # cards that no longer existed. A nationality check belongs where the
    # flag is chosen, against a source that records who read it.
    before_on = header.split(" on ", 1)[0]
    if _flag_emoji(before_on):
        return draft, ""

    person = _person_for(speaker)
    if person is None:
        return draft, ""
    flag = person.flag_for_card()
    if not flag:
        return draft, ""

    # "🎙️ FNS on ..." -> "🎙️ FNS 🇨🇦 on ...", and a login becomes the handle:
    # "🎙️ johnqtcs on ..." -> "🎙️ JohnQT 🇲🇦 on ...".
    shown = display_handle(person.handle)
    # ".+?" and not "\S+": a handle can have a space in it ("Coach Mini"), and
    # matching the first word alone left his cards flagless here and doubled
    # his name in the enrich byline repair.
    fixed = re.sub(r"^(🎙️\s*)(.+?)(\s+on\s)",
                   lambda m: f"{m.group(1)}{shown} {flag}{m.group(3)}",
                   header, count=1)
    if fixed == header:
        return draft, ""
    lines[0] = fixed
    return "\n".join(lines), f"speaker flag restored: {person.handle} {flag}"


def fix_team_casing(text: str) -> tuple[str, list[str]]:
    """Case team acronyms the way the desk writes them. Never expands.

    "Lev's chances to win Champions" shipped in a real deck. The team is LEV.
    """
    changes: list[str] = []

    def swap(match: re.Match) -> str:
        word = match.group(0)
        correct = _ACRONYM_TEAMS.get(word.lower())
        if not correct or word == correct:
            return word
        changes.append(f"{word} -> {correct}")
        return correct

    # Word boundaries only, so "level" is never touched by "lev".
    pattern = re.compile(
        r"\b(" + "|".join(sorted(_ACRONYM_TEAMS, key=len, reverse=True)) + r")\b",
        re.I,
    )
    return pattern.sub(swap, text or ""), changes


def team_flag_map() -> dict[str, str]:
    """Team form -> flag, built from the roster's own verified flags.

    Uses editorial.team_flag rather than reading the roster directly: that
    function already encodes the rules (accent folding, the `verified` gate,
    and the org-not-roster principle that gives VARREL 🇯🇵 despite a Korean
    lineup). A second implementation would drift from it.
    """
    out: dict[str, str] = {}
    for code, team in load_roster().get("teams", {}).items():
        forms = {code} | {team.get("name") or ""} | set(team.get("aliases", []))
        for form in forms:
            form = (form or "").strip()
            if not form:
                continue
            flag = team_flag(form)
            if flag:
                out[form.upper()] = flag
    return out


def add_team_flags(text: str, known: dict[str, str] | None = None,
                   limit: int = 3) -> tuple[str, list[str]]:
    """Flag team names inside the quote, the way the published cards do.

    "I think LEV are probably clear favorites" -> "LEV 🇦🇷 are ...".

    Only the FIRST mention of each team is flagged — the published cards do
    not repeat a flag on every mention, and a quote peppered with them reads
    as noise. `limit` caps how many distinct teams get one, for the same
    reason.
    """
    if not text:
        return text, []
    known = team_flag_map() if known is None else known
    if not known:
        return text, []

    changes: list[str] = []
    seen: set[str] = set()

    def swap(match: re.Match) -> str:
        word = match.group(0)
        key = word.upper()
        if key in seen or len(seen) >= limit:
            return word
        flag = known.get(key)
        if not flag:
            return word
        # Do not double-flag something already carrying one.
        tail = text[match.end():match.end() + 3]
        if _flag_emoji(tail):
            seen.add(key)
            return word
        seen.add(key)
        changes.append(f"{word} {flag}")
        return f"{word} {flag}"

    # Two patterns, because the casing rules differ. An ACRONYM must match
    # exactly — case-insensitive "LOUD" would flag the ordinary adjective in
    # "he was loud about it", and "TH" would match inside nothing useful. A
    # proper NAME ("Nongshim", "Sentinels") is safe case-insensitively, and
    # has to be: the published card carries "Nongshim 🇰🇷", and a
    # case-sensitive uppercase-only pattern never matched it.
    acronyms = sorted((k for k in known if k.isupper() and len(k) <= 5
                       and k.isalnum()), key=len, reverse=True)
    names = sorted((k for k in known if k not in set(acronyms)),
                   key=len, reverse=True)

    if acronyms:
        text = re.compile(
            r"\b(" + "|".join(re.escape(k) for k in acronyms) + r")\b"
        ).sub(swap, text)
    if names:
        text = re.compile(
            r"\b(" + "|".join(re.escape(k) for k in names) + r")\b", re.I
        ).sub(swap, text)
    return text, changes


# Handles that are everyday VALORANT words and were recased into player names while the cloud image had no
# dictionary. Kept to these on purpose: lower-casing "Boo" or "Real" in a sentence that really is about the
# player would be the worse mistake, so only words whose ordinary use overwhelmingly dominates are repaired.
MISCASED_WORD_HANDLES = frozenset({
    "crosshair", "fragger", "nerf", "real", "king", "happen", "duo", "gold", "flash", "spike", "drone",
    "outlaw", "bot",
})


def fix_word_handle_casing(text: str) -> tuple[str, list[str]]:
    """Put back the ordinary word a player handle overwrote. Returns (text, changes).

    Batches cut before 19 September carry "What's your CrosshaiR code" and "people think you're Real": a
    handle's stylised spelling in the middle of a sentence. Those occurrences go back to lower case. A
    sentence start is left alone, so is any other spelling, and so is any word not in the list above.
    """
    if not text:
        return text, []
    changes: list[str] = []

    def lower(match: re.Match) -> str:
        word = match.group(0)
        if word.lower() in MISCASED_WORD_HANDLES and word != word.lower():
            changes.append(f"{word} -> {word.lower()}")
            return word.lower()
        return word

    def maybe_lower(match: re.Match) -> str:
        # Mid-sentence only, judged by the previous non-space character: the draft splits the quote into
        # paragraphs, and the quote and its draft must get exactly the same changes or the audit refuses them.
        before = text[:match.start()].rstrip()
        if before and re.match(r"[a-z0-9,'\u2019]", before[-1]):
            return lower(match)
        return match.group(0)

    fixed = re.sub(r"(?<![\w-])[A-Za-z]+(?![\w-])", maybe_lower, text)
    return fixed, changes
