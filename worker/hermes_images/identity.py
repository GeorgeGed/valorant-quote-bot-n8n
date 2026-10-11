"""Who is in this photograph, and may it stand for this subject?

The twin of the news desk's ``valbot-n8n/code/photo-identity.js``. The two files answer the same
questions, in the same order, with the same wording — a rule changed in one is wrong in the other.

Every card carries a face, and every wrong face is a published lie about a person. On 20 September 2026
three went out in one day, each from a different copy of this logic:

  * Subroza's quote card used "Subroza at BLAST Pro Series Copenhagen 2019" — him, at a CS:GO event, on a
    VALORANT card. George: "why are you taking them from when he played cs?"
  * A NAVI card was fronted by Hypoc, a caster, because a probe joined Riot's tag list into one string
    before matching, so "navi" matched inside "vctemeavctemea2026stage2".
  * A card reading NATUS VINCERE showed Team Heretics celebrating: the frame was from Heretics vs NAVI,
    tagged with both teams, and the check for "another team" read the caption only — where Riot had
    written nothing but event prose.

Three incidents, three code paths, one class of bug. The decisions live here now, once, with the
incidents as tests (``worker/test_photo_identity.py``, mirroring ``code/test/code.test.mjs``).
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

# ---- text and tags ---------------------------------------------------------------------------------

def norm(value) -> str:
    """Lower-cased, tag-free, single-spaced text."""
    text = "" if value is None else str(value)
    text = re.sub(r"<[^>]+>", " ", text).replace("&amp;", "&")
    return re.sub(r"\s+", " ", text).strip().lower()


def has_word(text, word) -> bool:
    """Whole word, never a fragment: "navi" inside "vctemeavctemea2026" is not the team."""
    needle = norm(word)
    if not needle:
        return False
    return bool(re.search(rf"(?<![^\W_]){re.escape(needle)}(?![^\W_])", norm(text)))


def tag_form(value) -> str:
    """Riot write tags without punctuation: "Paper Rex" is tagged "paperrex"."""
    return re.sub(r"[^\w]|_", "", norm(value), flags=re.UNICODE)


def fold(value) -> str:
    """Accents folded, so "michałkonkol" matches "Photo by Michal Konkol"."""
    folded = tag_form(value).replace("ł", "l").replace("ø", "o").replace("ß", "ss")
    return "".join(c for c in unicodedata.normalize("NFD", folded) if not unicodedata.combining(c))


def tag_tokens(photo: dict) -> set[str]:
    """A photo's tags as WHOLE TOKENS.

    Riot separate them with spaces; joining them first is what put a caster on a NAVI card, so nothing
    in the desk may compare tags as substrings of one another.
    """
    raw = (photo or {}).get("tags") or ""
    parts = raw if isinstance(raw, (list, tuple, set)) else str(raw).split()
    return {t for t in (tag_form(p) for p in parts) if t}


# ---- who is named ----------------------------------------------------------------------------------

def tagged_people(photo: dict, handles) -> list:
    """The roster handles this photo's tags name, in their original spelling."""
    tags = tag_tokens(photo)
    out = []
    for handle in handles or []:
        key = tag_form(handle)
        if key and key in tags and handle not in out:
            out.append(handle)
    return out


def names_only_one_of(photo: dict, subject, others) -> bool:
    """True when the tags name exactly one of ``subject`` and nobody else on any roster.

    This is the rule a face card uses: one person, unambiguously, or no photo at all.
    """
    if len(tagged_people(photo, subject or [])) != 1:
        return False
    return not tagged_people(photo, others or [])


# ---- whose photo is this, at team level ------------------------------------------------------------

def other_side_marks(team_code, teams, people) -> dict:
    """Everything that means "somebody else" for a team's photo.

    The other rosters' names and aliases as written AND as Riot tag them, plus every player who belongs
    to another team. Two-character codes are left out — "th" and "c9" are too collidable to refuse a
    photo over, and the full name catches the same frame anyway.
    """
    tags, names = set(), []
    for team in teams or []:
        code = (team or {}).get("code")
        if not team or code == team_code:
            continue
        for name in [team.get("name")] + list(team.get("aliases") or []):
            if not name or len(str(name)) < 3:
                continue
            tags.add(tag_form(name))
            names.append(str(name))
    for person in people or []:
        handle = (person or {}).get("handle")
        their_team = (person or {}).get("team_code") or (person or {}).get("team")
        if not handle or not their_team or (team_code and their_team == team_code):
            continue
        if len(str(handle)) >= 3:
            tags.add(tag_form(handle))
            names.append(str(handle))
    return {"tags": tags, "names": names}


def own_side_marks(team_code, teams, people) -> dict:
    """Everything that means "this is our side" for a team's photo: the team's own name, aliases and
    code, plus its squad's handles. The mirror of ``other_side_marks``, with one asymmetry.

    Two-character forms count here. They are left out of ``other_side_marks`` because "th" and "c9"
    are too collidable to REFUSE a photo over, but "T1 VALORANT team seen warming up" is Riot saying
    whose photo it is, and T1, G2, C9, NV, TL and KC are all real names. The match is a whole word.
    """
    tags, names, squad = set(), [], []
    for team in teams or []:
        if not team or (team or {}).get("code") != team_code:
            continue
        for name in [team.get("name"), team.get("code")] + list(team.get("aliases") or []):
            if not name or len(str(name)) < 2:
                continue
            tags.add(tag_form(name))
            names.append(str(name))
    for person in people or []:
        handle = (person or {}).get("handle")
        their_team = (person or {}).get("team_code") or (person or {}).get("team")
        if not handle or their_team != team_code or len(str(handle)) < 3:
            continue
        tags.add(tag_form(handle))
        names.append(str(handle))
        squad.append(str(handle))
    return {"tags": tags, "names": names, "squad": squad}


def _first_named_at(text, names) -> int | None:
    """Where the earliest of these names appears in the caption, as a whole word."""
    haystack = norm(text)
    found = None
    for name in names or []:
        needle = norm(name)
        if not needle:
            continue
        match = re.search(rf"(?<![^\W_]){re.escape(needle)}(?![^\W_])", haystack)
        if match and (found is None or match.start() < found):
            found = match.start()
    return found


def own_side_leads(photo: dict, ours: dict, others: dict, caption=None) -> bool:
    """True when the caption says the photo is OF this side, whoever else it mentions.

    Riot caption a photo by its subject first and the fixture afterwards: "T1 Yu \"BuZz\" Byung-chul in
    the warm-up room before their match against BOOM Esports" is a T1 photo that names BOOM. Reading the
    opponent's name alone as "somebody else's frame" cost T1 all twenty of their cards on George's deck
    of 28 September 2026, and 100 Thieves and FUT theirs.

    The Heretics-under-a-NAVI-headline frame is still refused, because there the caption named neither
    side — the opponent was in the tags and the caption was event prose, so nothing here leads.
    """
    text = caption
    if text is None:
        text = ((photo or {}).get("description") or {}).get("_content", "") or (photo or {}).get("caption", "")
    mine = _first_named_at(text, (ours or {}).get("names") or [])
    if mine is None:
        return False
    theirs = _first_named_at(text, (others or {}).get("names") or [])
    if theirs is None:
        return True
    if mine > theirs:
        return False
    # Both sides are named and we come first, which is true of a photo of our player
    # ("T1 Yu \"BuZz\" Byung-chul ... against BOOM Esports") and equally true of the
    # fixture itself ("FNATIC faces Sentinels onstage"). Riot name a person when the
    # photo is of a person, so that is the line: one of ours in the caption.
    return _first_named_at(text, (ours or {}).get("squad") or []) is not None


def own_side_opens(photo: dict, ours: dict, caption=None, words: int = 3) -> bool:
    """True when the caption OPENS with this side, which is how Riot say whose photo it is.

    "EDward Gaming celebrate ..." and "T1 VALORANT team in the warm-up room ..." are team frames;
    "VALORANT fans working on their VCT T1 fan signs" names T1 seven words in and is a photo of the
    crowd. Used for the team slot only, where no player is named at all.
    """
    text = caption
    if text is None:
        text = ((photo or {}).get("description") or {}).get("_content", "") or (photo or {}).get("caption", "")
    opening = " ".join(norm(text).split()[:max(1, words) + 2])
    at = _first_named_at(opening, (ours or {}).get("names") or [])
    if at is None:
        return False
    return len(opening[:at].split()) < max(1, words)


def mentions_another_side(photo: dict, marks: dict, caption=None) -> bool:
    """True when a frame belongs to a fixture rather than to this side alone.

    Riot tag "teamheretics th natusvincere navi thvsnavi wo0t" and caption it "vct emea 2026 stage 2
    play-ins day 5", so the opponent appears only in the tags — which is how Heretics ended up under a
    NAVI headline. Tags are compared as whole tokens; the caption is read for the names people write.
    """
    other = marks or {"tags": set(), "names": []}
    if tag_tokens(photo) & set(other.get("tags") or ()):
        return True
    text = caption
    if text is None:
        text = ((photo or {}).get("description") or {}).get("_content", "") or (photo or {}).get("caption", "")
    return any(has_word(text, name) for name in other.get("names") or [])


# ---- the file itself -------------------------------------------------------------------------------

VALORANT_FIRST_YEAR = 2020
# Only unambiguous events: "Masters" and "Champions" belong to both circuits, so they are never listed
# here — the year is what catches an old Major.
OTHER_GAME_EVENTS = re.compile(
    r"\b(?:blast|iem|intel\s+extreme|esl\s+(?:one|pro)|dreamhack|katowice|cologne|starladder|pgl|"
    r"eleague|epicenter|faceit\s+major|csgo|cs:?go|cs2|counter[-\s]?strike|overwatch|owl|league\s+of\s+legends|"
    r"lcs|lec|worlds|dota|ti\d|apex\s+legends|rocket\s+league|fortnite)\b",
    re.I,
)


def photo_is_valorant_era(file_name: str) -> bool:
    """False when the file's own name places it in another game or before VALORANT.

    Checked on every wiki, including VALORANT's own: Liquipedia's image library is shared, so a page can
    carry a photo from the player's earlier career. Nothing is inferred from silence — a file with no
    year and no event name passes, because most infobox photos are simply "TSM Subroza.jpg".
    """
    name = re.sub(r"[_\-]+", " ", Path(str(file_name or "")).stem)
    if not name:
        return False
    if OTHER_GAME_EVENTS.search(name):
        return False
    return not any(int(y) < VALORANT_FIRST_YEAR for y in re.findall(r"\b(19\d{2}|20\d{2})\b", name))


def best_size(photo: dict) -> dict | None:
    """The largest size Riot published, with its real dimensions.

    A 1200x1500 card needs more than a 2.2x enlargement from a 1024px frame and the card page refuses it
    outright, so the 2048 size is taken whenever it exists.
    """
    if not photo:
        return None
    k = int(photo.get("width_k") or 0)
    ell = int(photo.get("width_l") or 0)
    use_k = bool(photo.get("url_k")) and k >= ell
    width = int((photo.get("width_k") if use_k else photo.get("width_l")) or 0)
    height = int((photo.get("height_k") if use_k else photo.get("height_l")) or 0)
    url = photo.get("url_k") if use_k else photo.get("url_l")
    if not width or not url:
        return None
    return {"url": url, "width": width, "height": height, "landscape": width > height}


def rank_by_size_then_date(candidates) -> list:
    """Newest first is wrong on its own: a big frame beats a small one, because the card refuses the
    small one however recent it is."""
    return sorted(
        list(candidates or []),
        key=lambda c: (-int(c.get("width") or 0), not c.get("landscape"), str(c.get("taken") or "")),
        reverse=False,
    )


# ---- refusals --------------------------------------------------------------------------------------

def flickr_refused(responses) -> bool:
    """Flickr turns a busy caller away twice over.

    An outright stat:"fail", and a stat:"ok" carrying zero photos for every search at once. Boo has
    hundreds of Riot photos and his card went out with an arena shot because the second shape reads
    exactly like "this player has no photographs".
    """
    rows = [r for r in (responses or []) if r]
    if not rows:
        return False
    if any(r.get("stat") and r.get("stat") != "ok" for r in rows):
        return True
    return all(r.get("stat") == "ok" and int((r.get("photos") or {}).get("total", -1)) == 0 for r in rows)
