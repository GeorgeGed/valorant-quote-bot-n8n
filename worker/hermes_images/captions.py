"""Reading Riot's photo captions.

Riot caption every photo with the people in frame, in a fixed shape:

    "G2 Esports jawgemo, Elisabeth and ENVY Demon1 at VCT Americas 2026 ...
     (Photo by Stefan Wisnoski/Riot Games)"

Everything before " at <event>" is the cast list, and that list is authoritative
about who is in the shot. Matching a name anywhere in the free text is not: it
put a photo of Demon1 on a jawgemo card, because jawgemo was also named.
"""

from __future__ import annotations

import re

from . import identity

_AT_EVENT = re.compile(r"\s+at\s+(?:VCT|VALORANT|Riot|the\s|\d{4}\s)", re.I)

# Riot use a second caption format with no cast list at all:
#
#   "Berlin, Germany - July 15 --- during the 2024 VCT EMEA Stage 2 Playoffs
#    Day 1 at the Riot Games Arena ..."
#
# and a third that prefixes the cast with a place and date:
#
#   "TORONTO, CANADA - JUNE 22: Esports costreamer FNS ..."
#
# The first names nobody, so the cast has to come from the tags. The second
# parses into junk ("TORONTO", "CANADA - JUNE 22: Esports costreamer FNS")
# unless the location prefix is removed first.
_LOCATION_PREFIX = re.compile(
    r"^[A-Z][A-Za-z .'-]*,\s*[A-Z][A-Za-z .'-]*\s*[-–—]\s*"      # CITY, COUNTRY -
    r"[A-Za-z]+\s+\d{1,2}(?:,\s*\d{4})?\s*:?\s*",                 # JUNE 22:
    re.I,
)
# Riot's event photographers also write a Getty dateline with no date in it at all:
# "PARIS, FRANCE - Alfajer of Fnatic is seen on stage during VALORANT Champions Paris".
# Without stripping it the cast reads as ["PARIS", "FRANCE - Alfajer of Fnatic"], two
# people, and every photo of him at that event was refused as a group shot. The news
# desk calls this one GETTY_DATELINE (valbot-n8n/code/photo-identity.js).
_GETTY_DATELINE = re.compile(
    r"^[A-Z][A-Z .'’-]{1,28},\s*[A-Z][A-Z .'’-]{1,28}\s+[-–—]\s+",
)
# Role words Riot put in front of a handle. They are not part of the name.
_ROLE_WORDS = re.compile(
    r"^(?:esports\s+)?(?:costreamer|co-streamer|streamer|caster|analyst|"
    r"host|player|coach|head\s+coach|guest)\s+", re.I,
)


# WHERE THE CAST LIST ENDS AND THE PROSE BEGINS.
#
# The same list as the news desk's `DOING` in valbot-n8n/code/photo-identity.js, which
# learned it on 22 September 2026 from Champions Paris captions. A rule changed in one
# is wrong in the other.
_PROSE_BEGINS = re.compile(
    r"\s+(?:"
    r"(?:is|are|was|were)\s+(?:seen|being)"
    r"|(?:react|celebrat|pose|compet|play|walk|meet|greet|wave|hug|embrac|shak|smil|lift"
    r"|hold|arriv|enter|prepar|look|stretch|cheer|clap|bump|point|rais|sit|stand|kiss|win"
    r"|watch|wait|tak|laugh|applaud|attend|interact|mingl|leav|film|practic|train|receiv"
    r"|hoist|present|seen)(?:e|es|s|ed|ing)?"
    r"|fist ?bump\w*"
    r"|high[ -]?five\w*"
    r"|warm\w* up"
    r"|during"
    r"|on ?stage"
    r"|backstage"
    r"|ahead\s+of"
    r"|at"
    r")\b",
    re.I,
)
# A cut that lands inside the cast list would read a group photo as one player's:
# "Boaster and | Shake of Fnatic are seen" must not become Boaster alone.
_CUT_INSIDE_A_LIST = re.compile(r"(?:\b(?:and|with|&)|,)\s*$", re.I)


def people_in_caption(description: str) -> list[str]:
    """The names Riot list as being in this photo."""
    text = (description or "").strip()
    if not text:
        return []
    text = re.split(r"\(Photo by", text)[0]
    # "TORONTO, CANADA - JUNE 22: Esports costreamer FNS" -> "FNS".
    text = _LOCATION_PREFIX.sub("", text).strip()
    text = _GETTY_DATELINE.sub("", text).strip()
    # The no-cast format: "... --- during the 2024 VCT EMEA ...". Everything
    # after the dashes is event prose, and there is no cast list at all.
    if "---" in text:
        head = text.split("---", 1)[0].strip()
        if not head or re.match(r"^during\b", text.split("---", 1)[1].strip(), re.I):
            return []
        text = head
    subject = _AT_EVENT.split(text, maxsplit=1)[0]
    # WHERE THE CAST LIST ENDS AND THE PROSE BEGINS.
    #
    # Riot changed the shape at Champions Shanghai: "stax of T1 reacts onstage during
    # VALORANT Champions Shanghai Group Stage Day 4 at Jing'an Sports Center on
    # September 27, 2026 in Shanghai, China". " at " no longer introduces the event —
    # it introduces the venue — so nothing cut the prose off, and the comma split
    # turned one player into three "people": the whole clause, "2026 in Shanghai" and
    # "China". Three names means a group shot, a group shot has to survive
    # fits_group, and a wide onstage frame does not. Every photo Riot published at
    # Champions was therefore unusable, which is why all sixteen streamers on
    # George's deck of 28 September 2026 had run out of unused shoots.
    #
    # "speaks" and "talks" are deliberately absent: Riot use them for two people in
    # one frame ("alecks of Paper Rex (L) speaks with esports caster Sideshow"), and
    # the with/alongside split below is what reads that correctly.
    prose = _PROSE_BEGINS.search(subject)
    if prose and prose.start() > 0:
        cast = subject[:prose.start()]
        if not _CUT_INSIDE_A_LIST.search(cast):
            subject = cast
    # "Coach alecks of Paper Rex (L) speaks with esports caster Sideshow" is two people. A cast joined by
    # "with" or "alongside" was read as one entry naming Sideshow, and the photo shipped as a solo of him on
    # the 22 September deck. "with the trophy" and "with his team" are not a second person.
    people = [p.strip() for p in re.split(
        r",\s*|\s+and\s+|\s+(?:with|alongside)\s+(?!(?:a|an|the|his|her|their|fans|teammates|team)\b)",
        subject) if p.strip()]
    return [_ROLE_WORDS.sub("", person).strip() for person in people if person]


def _names_for(person: dict) -> list[str]:
    names = [person["handle"]]
    real = (person.get("real_name") or "").strip()
    if real and real.lower() != person["handle"].lower():
        names.append(real)
        parts = real.split()
        if len(parts) > 1 and len(parts[-1]) > 3:
            names.append(parts[-1])
    return names


def caption_names(photo: dict, person: dict) -> str:
    """Where this person is named in the photo's metadata, or "".

    Title, description and tags all count. This proves they are IN the shot;
    it does not prove they are alone in it — see is_solo.
    """
    title = photo.get("title") or ""
    description = (photo.get("description") or {}).get("_content", "") or ""
    tags = photo.get("tags") or ""
    haystack = f"{title}\n{description}\n{tags}".lower()
    for candidate in _names_for(person):
        if re.search(rf"(?<!\w){re.escape(candidate.lower())}(?!\w)", haystack):
            field = ("title" if candidate.lower() in title.lower()
                     else "tags" if candidate.lower() in tags.lower() else "description")
            return f"{field}:{candidate}"
    return ""


def names_several_people(description: str) -> bool:
    """A caption that places more than one person: a position marker, or two quoted nicknames."""
    text = re.split(r"\(Photo by", description or "")[0]
    if re.search(r"\((?:L|R|C|L-R|R-L|left|right|centre|center)\)", text, re.I):
        return True
    return len(re.findall(r'"[^"\n]{2,30}"', text)) >= 2


# Roles a caption can give someone, in the words Riot use. A roster PLAYER is never shown by a photo that
# names the handle as one of these: "Coach autumn of EDward Gaming" is not Autumn of Global Esports, who is a
# player, and that photo went out on his card on 22 September.
_STAFF_ROLE = re.compile(
    r"\b(coach|head\s+coach|assistant\s+coach|analyst|caster|host|talent|creator|manager|ceo|owner|founder)\b",
    re.I)


def caption_role_conflicts(photo: dict, person: dict) -> bool:
    """True when the caption names this handle in a staff or broadcast role and the roster says player."""
    if str(person.get("role") or "").strip().lower() not in {"player", "sub", "stand-in", "loan"}:
        return False
    description = re.split(r"\(Photo by", (photo.get("description") or {}).get("_content", "") or "")[0]
    for name in _names_for(person):
        for m in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", description, re.I):
            before = description[max(0, m.start() - 40):m.start()]
            before = re.split(r"[,;]|\band\b|\bwith\b", before)[-1]
            if _STAFF_ROLE.search(before):
                return True
    return False


def caption_team_conflicts(photo: dict, person: dict, teams: dict) -> bool:
    """True when the caption puts this handle in another roster team: "autumn of EDward Gaming" is not
    Autumn of Global Esports (22 September), and a player's old team is not who they are now either."""
    own = str(person.get("team") or "")
    if not own or not teams:
        return False
    description = re.split(r"\(Photo by", (photo.get("description") or {}).get("_content", "") or "")[0]
    for name in _names_for(person):
        for m in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", description, re.I):
            after = re.match(r"\s*(?:\([^)]*\)\s*)?of\s+(.+)", description[m.end():m.end() + 80], re.S)
            if not after:
                continue
            rest = after.group(1)
            for code, team in teams.items():
                for team_name in [team.get("name")] + list(team.get("aliases") or []):
                    if team_name and re.match(rf"{re.escape(team_name)}(?!\w)", rest, re.I):
                        return code != own
    return False


def is_solo(photo: dict, person: dict) -> bool:
    """True only when the metadata says this person is the only one in frame."""
    if names_several_people((photo.get("description") or {}).get("_content", "")):
        return False
    people = people_in_caption((photo.get("description") or {}).get("_content", ""))
    if people:
        if len(people) != 1:
            return False
        entry = people[0].lower()
        return any(re.search(rf"(?<!\w){re.escape(n.lower())}(?!\w)", entry)
                   for n in _names_for(person))
    # No cast list in the caption — Riot's second format. The tags carry the
    # cast instead ("... berlin emea ardiis team vitality"), so a photo tagged
    # with exactly one roster handle, and that handle is the subject, is solo.
    #
    # This is not a guess: cross-checked against 90 photos whose captions DO
    # carry a cast list, the two methods agree wherever the caption parses.
    # Without it, ardiis has 80 group shots and zero usable photos.
    return solo_by_tags(photo, person)


def solo_by_tags(photo: dict, person: dict) -> bool:
    """Solo detection from the tag list, for captions that name nobody.

    Requires the roster to have been indexed via `set_tag_roster`. Returns
    False when no roster is available, because an unproven solo claim must
    never promote a group shot.
    """
    if not _TAG_HANDLES:
        return False
    found = identity.tagged_people({"tags": photo.get("tags")}, _TAG_HANDLES)
    if len(found) != 1:
        return False
    only = found[0].lower()
    return any(only == name.lower() for name in _names_for(person))


# Roster handles used for tag-based cast detection. Populated by the finder;
# short handles are excluded because two-letter strings collide with the
# ordinary words Riot also tag with ("red", "vct", "emea").
_TAG_HANDLES: set[str] = set()
_MIN_TAG_HANDLE = 3


def set_tag_roster(handles) -> None:
    """Index the roster handles that may appear in a tag list."""
    _TAG_HANDLES.clear()
    _TAG_HANDLES.update(
        h.lower() for h in handles if h and len(h) >= _MIN_TAG_HANDLE
    )
