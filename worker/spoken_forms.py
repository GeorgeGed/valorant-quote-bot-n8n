#!/usr/bin/env python3
"""Short names a listener resolves from context and a word list cannot.

George, 9 November, reading a Sideshow card:

    "The skuba 🇺🇸 thing I think adds weight to your conspiracy, but I don't
     think keiko 🇬🇧 is part of it. Oxy brought Cain keiko. ... And then John,
     right? John is confirmed."

    "oxy = OXY, Cain = Canezerra, John = JohnQT — but where's the flags?"

Three names, three different causes, and only one of them was a missing alias:

  * OXY was in `word_handles.json`, which gates handles that are also ordinary
    English. Measured: "oxy" occurs 17 times in the 151 clip transcripts on
    disk and all 17 are the player. The gate was removed, which fixes both the
    casing and the flag, and needs nothing from this module.

  * Canezerra is spoken as two words. "Kayn Zera" appears 4 times in those
    transcripts and "canezerra" never; those spellings are now aliases on a
    cited roster entry, and resolve on their own.

  * "John" and "Cain" cannot be aliases at all, and this module is for those.

WHY A BARE SHORT FORM CANNOT BE AN ALIAS. Measured before writing anything:
"john" appears 37 times in the same transcripts. Thirty-six of them are not
JohnQT — they are a streamer's friend and a team's coach:

    "Team vacation, John, let's go somewhere"
    "I feel bad for John, you know, the coach of the team"
    "where were you when I was messaging John"

A global alias would have put a Sentinels player's nationality on all 36.
"Cain" is worse than ambiguous: it already resolves to a different real
person, Cain 🇨🇦, so aliasing it would move one player's flag onto another's
name — the exact failure `_ambiguous_name_forms` exists to prevent, and the
fifth measured dead end for respelling by similarity.

WHAT FIRES INSTEAD. A short form resolves only when the card ALSO names that
player's team or one of their current teammates. On the 37 "john" occurrences
that rule fires once, on the one that is actually him:

    "Zekin duelist, Oxy duelist John, QT, Sentinels slash smokes, Redux smokes"

and holds on the other 36. The evidence is recorded in a note on the card, so
the editor sees which word earned the repair and can reject it, rather than
finding a name quietly changed.

This is not fuzzy matching and must never become it. Every entry below is one
hand-checked person, with the word that licenses it stated.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

# handle -> the spoken forms that mean that person ONLY in their own context.
#
# Keep this small and specific. A form belongs here when a listener resolves it
# instantly from the surrounding talk and no word list can: a first name, a
# syllable of a longer handle, a handle a speech model splits in two.
CONTEXT_FORMS: dict[str, dict] = {
    "johnqt": {
        "forms": ["john"],
        # Whisper splits the handle on the capital: "John, QT, Sentinels
        # slash smokes". Left alone, repairing "John" leaves "johnqt, QT".
        "swallow": r"\s*,?\s*(?:QT|Q\.?T\.?|cutie)\b",
        "why": "'John' is JohnQT only where the card is about Sentinels; 36 of "
               "37 transcript occurrences are other people called John",
    },
    "canezerra": {
        "forms": ["cain", "kane"],
        "why": "'Cain' already resolves to a different real player, Cain 🇨🇦, "
               "so it is only read as canezerra inside Sentinels context",
    },
}

# A name position: capitalised, or fully upper, standing on its own. A
# lowercase "cain" mid-sentence is a word, not a name.
_NAME_SHAPED = re.compile(r"^(?:[A-Z][a-z0-9_\.]*|[A-Z0-9_\.]+)$")


def transcriber_forms() -> dict[str, str]:
    """spoken spelling -> the roster's own handle, for unconditional repair.

    Read from the roster supplement's `repair_spellings` rows rather than
    written here, so one file owns both halves of a name: the aliases that
    make it resolve and the spellings that get rewritten.

    These need no context licence because they are not ambiguous — each was
    counted in the corpus first and found to be a person every time. The ones
    that matter most are leetspeak handles a speech model cannot produce at
    all: ZE1SH came back as zeish, zeich, zeech, zaysh and zeiss across five
    press conferences, N4RRATE as narate, minibo0 as MiniBoo.
    """
    import json

    path = Path(__file__).with_name("roster_supplement.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    out: dict[str, str] = {}
    for row in data.get("players", []):
        if not row.get("repair_spellings"):
            continue
        handle = (row.get("handle") or "").strip()
        if not handle:
            continue
        for alias in row.get("aliases") or []:
            form = (alias or "").strip()
            if form and form.lower() != handle.lower():
                out[form.lower()] = handle
    return out


def _teammates_and_team(handle: str) -> tuple[set[str], set[str]]:
    """(team forms, current teammates' forms) that license this short form."""
    from editorial import load_roster, team_forms

    roster = load_roster()
    person = next((p for p in roster.get("players", [])
                   if (p.get("handle") or "").lower() == handle.lower()), None)
    if person is None:
        return set(), set()
    code = (person.get("team") or "").strip()
    if not code:
        return set(), set()
    teams = {form for form, canonical in team_forms().items()
             if canonical == team_forms().get(code.lower())}
    teams.add(code.lower())
    mates: set[str] = set()
    for other in roster.get("players", []):
        if (other.get("team") or "").strip().lower() != code.lower():
            continue
        if (other.get("handle") or "").lower() == handle.lower():
            continue
        mates.add((other.get("handle") or "").lower())
        mates |= {a.lower() for a in (other.get("aliases") or [])}
    mates.discard("")
    return teams, mates


def licensing_evidence(handle: str, context: str) -> str:
    """The word in `context` that lets a short form mean `handle`, or ''.

    The player's own team is the strongest licence, a current teammate the
    next. Both are looked up live from the roster rather than written down
    here, so a transfer changes the answer without a code change.
    """
    text = (context or "")
    teams, mates = _teammates_and_team(handle)
    for form in sorted(teams, key=len, reverse=True):
        if len(form) < 2:
            continue
        if re.search(r"\b" + re.escape(form) + r"\b", text, re.I):
            return form
    for form in sorted(mates, key=len, reverse=True):
        if len(form) < 3:
            continue
        if re.search(r"\b" + re.escape(form) + r"\b", text, re.I):
            return form
    return ""


def repair_spoken_forms(text: str, context: str = "") -> tuple[str, list[str]]:
    """Rewrite context-licensed short names to the roster's own spelling.

    `context` is everything the reader sees — lead-in and quote together —
    because the licence is often in the lead-in ("on the strange rumored
    Sentinels roster") while the short form is in the quote.

    Returns the text and one note per repair, naming the evidence. A form with
    no evidence is left exactly as spoken.
    """
    from editorial import find_person

    out = text or ""
    notes: list[str] = []
    whole = f"{context}\n{text}" if context else (text or "")

    # Unconditional transcriber spellings first, so a context rule below never
    # has to reason about a name the transcriber mangled.
    for form, handle in sorted(transcriber_forms().items(),
                               key=lambda kv: len(kv[0]), reverse=True):
        pattern = re.compile(r"(?<![\w*])" + re.escape(form) + r"(?![\w*])", re.I)
        if not pattern.search(out):
            continue
        spoken = sorted({m.group(0) for m in pattern.finditer(out)})
        hits = len(pattern.findall(out))
        out = pattern.sub(handle, out)
        times = f" ({hits}x)" if hits > 1 else ""
        notes.append(f"name repaired: {' / '.join(spoken)} -> {handle}{times}")

    for handle, rule in CONTEXT_FORMS.items():
        person = find_person(handle)
        canonical = person.handle if person else handle
        # Already written correctly somewhere in the card: nothing to repair,
        # and rewriting would double the name.
        if re.search(r"\b" + re.escape(canonical) + r"\b", out, re.I):
            continue
        evidence = ""
        for form in rule["forms"]:
            pattern = re.compile(r"(?<![\w*])(" + re.escape(form) + r")(?![\w*])",
                                 re.I)
            # EVERY occurrence, not the first. A card that reads "And then
            # johnqt, right? John is confirmed." looks broken, and the one-per-
            # card rule the desk applies to FLAGS is not a rule about spelling:
            # the name is either his or it is not, and it has to read the same
            # way both times.
            repaired: list[str] = []
            cursor = 0
            while True:
                match = pattern.search(out, cursor)
                if not match:
                    break
                if not _NAME_SHAPED.match(match.group(1)):
                    cursor = match.end()
                    continue
                evidence = evidence or licensing_evidence(handle, whole)
                if not evidence:
                    break
                end = match.end()
                tail = rule.get("swallow")
                if tail:
                    swallowed = re.compile(tail, re.I).match(out, end)
                    if swallowed:
                        end = swallowed.end()
                repaired.append(out[match.start():end].strip())
                out = out[:match.start()] + canonical + out[end:]
                cursor = match.start() + len(canonical)
            if repaired:
                spoken = sorted(set(repaired), key=len, reverse=True)
                times = f" ({len(repaired)}x)" if len(repaired) > 1 else ""
                notes.append(
                    f"name repaired: {' / '.join(spoken)} -> {canonical}"
                    f"{times} (the card names {evidence})")
    return out, notes
