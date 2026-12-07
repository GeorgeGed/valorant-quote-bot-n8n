"""Two rosters, one truth.

`hermes_images` ships its own roster (345 people) for Flickr caption matching.
The desk has its own, larger one, and it is the one that has been corrected —
ARDIIS, Subroza, s0m and the other streamers were added there after research,
and none of them exist in the image roster. A quote from a person the image
roster has never heard of returns no images at all.

Rather than hand-maintain a second copy, the desk roster is merged over the
image roster at load time. The image module only reads four fields — handle,
real_name, team, region — so that is all this has to supply.

Region matters more than it looks: without one, `accounts_for()` searches all
four Flickr accounts instead of the right one, which is four times the API
calls for a worse answer.
"""

from __future__ import annotations

import json
from pathlib import Path

WORKER = Path(__file__).parent
SUPPLEMENT = WORKER / "roster_supplement.json"

# Which league's photo account covers each person. A streamer has no team to
# infer this from, so it is stated. Wrong region is not fatal — global is
# always searched as a fallback — but right region finds them first.
STREAMER_REGIONS = {
    "fns": "americas",
    "kyedae": "americas",
    "tenz": "americas",
    "tarik": "americas",
    "subroza": "americas",
    "s0m": "americas",
    "zellsis": "americas",
    "johnqt": "americas",
    "marved": "americas",
    "aceu": "americas",
    "sinatraa": "americas",
    "inspire": "americas",
    "shanks": "americas",
    "joshrt": "americas",
    "shahzam": "americas",
    "tck": "americas",
    "sacy": "americas",
    "sliggy": "emea",
    "ardiis": "emea",
    "mixwell": "emea",
    "yay": "americas",
    "valyn": "americas",
}

# Handles the desk uses that the image roster spells differently. Left side is
# the desk's, right side is the image roster's.
HANDLE_ALIASES = {
    "sliggytv": "Sliggy",
    "s0mcs": "s0m",
    "johnqtcs": "johnqt",
    "gofns": "FNS",
    "marved6": "Marved",
    "shanks_ttv": "shanks",
    # The Twitch login carries a number the roster does not.
    "tck10": "TcK",
    # Logins are lowercase; the byline should read the name they are known by.
    # Without these a card says "🎙️ shahzam" instead of "🎙️ ShahZaM".
    "mixwell": "mixwell",
    "shahzam": "ShahZaM",
    "sacy": "Sacy",
    "tenz": "TenZ",
    "zellsis": "Zellsis",
    # Added as Twitch sources on 18 September.
    "hiko": "Hiko",
    "curry": "curry",
    "trent": "trent",
    # Added 19 September; the roster spells him with a space.
    "coachmini": "Coach Mini",
    # Added 26 October. zekken needs no entry — his Twitch login is already the
    # roster handle, so find_person resolves him before the alias table is
    # consulted. Timotino's login carries a number the roster does not, and
    # without this his cards byline as "timotino07" with no flag.
    "timotino07": "Timotino",
    # Added 2 November, confirmed by the editor: "yes yayster is yay". The
    # alias is only half of it: find_person() does not consult this table,
    # so the roster_supplement entry carries "yayster" as an alias too and
    # the three call sites that detour through canonical_handle() stop
    # being the only places the identity resolves.
    "yayster": "Yay",
    # Added 2 November, confirmed by the editor: "valynfps is valyn". He is
    # already on the competitive roster, so the supplement entry beside this
    # one carries the login as an alias and load_roster merges it onto the
    # source row — a supplement entry for someone the roster already knows
    # used to be read for two fields and dropped on the rest.
    "valynfps": "valyn",
    # Added 13 November as Twitch sources for the offseason news (George: wake
    # up to ~100 quotes, think of it like news): Demon1 streams his free agency
    # daily ("LFT DAY n"), Cryocells and brawk streamed their signings, nAts is
    # LFT. Logins lowercase; bylines as known. derrekow is NOT here: the editor
    # was asked on 2 November whether it is Derrek and confirmed valyn only
    # (test_deck_02_nov_speakers.AWAITING_CONFIRMATION).
    "demon1": "Demon1",
    "cryocells": "Cryocells",
    "nats": "nAts",
    # Added 28 November 2026 (George: "just add more streamers - canezerra, any
    # other pros that stream regularly"). Each login was tied to the person by
    # their vlr.gg page or Liquipedia infobox and the channel's own link to the
    # same X account; see the twitch_note on each roster_supplement entry.
    # Only the logins that are not already the handle are listed.
    "canezerraa": "canezerra",
    "lftoxy_val": "OXY",
    "v1ccs": "v1c",
    "bangzerra": "bang",
    "asunaweeb": "Asuna",
    "keikofps": "keiko",
    "reduxxval": "Reduxx",
    "c0mfps": "C0M",
    "zamalval": "Zamal",
    "gmdd": "gMd",
    "paincakesval": "Paincakes",
    "melyafps": "Melya",
    "mimimimichaela": "Mimi",
    "sick_cs": "SicK",
    # Added 7 December 2026 (George: "add https://www.twitch.tv/smthlikeyou11
    # to the quote desk"): PRX's something. vlr.gg/player/17086 links this
    # login and his X account; see the roster_supplement entry.
    "smthlikeyou11": "something",
}


def canonical_handle(handle: str) -> str:
    """The image roster's spelling of a handle the desk might write."""
    return HANDLE_ALIASES.get((handle or "").strip().lower(), handle)


def desk_players() -> list[dict]:
    """The desk's competitive roster, or an empty list when it is not readable.

    Never raises: a missing config file must degrade the photo search, not stop it.
    """
    try:
        from editorial import CONFIG_DIR
        path = Path(CONFIG_DIR) / "roster.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        people = data.get("players")
        return people if isinstance(people, list) else []
    except Exception:  # noqa: BLE001 - optional config
        return []


def merge_desk_roster(roster: dict) -> dict:
    """Add the desk's people to the image roster. Returns the merged roster.

    Existing entries win on the fields the image module reads: the shipped
    roster was built for caption matching and its real_name spellings are the
    ones Riot use. The desk only fills gaps.
    """
    try:
        supplement = json.loads(SUPPLEMENT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        supplement = {"players": []}

    players = list(roster.get("players", []))
    known = {p["handle"].lower() for p in players}
    by_handle = {p["handle"].lower(): p for p in players}

    added = 0
    for person in supplement.get("players", []):
        handle = (person.get("handle") or "").strip()
        if not handle or handle.lower() in known:
            continue
        real_name = (person.get("name") or "").strip()
        if not real_name:
            # Without a real name there is only the handle to search on. That
            # is still worth adding — Riot caption handles too.
            real_name = ""
        players.append({
            "handle": handle,
            "real_name": real_name,
            "team": "",
            "region": STREAMER_REGIONS.get(handle.lower(), ""),
            "role": person.get("role", "streamer"),
            "flag": person.get("flag", ""),
            "flag_verified": person.get("flag_verified", False),
            "verified": True,
            "aliases": person.get("aliases", []),
            # The exact Liquipedia page, for people whose page title is not their handle
            # ("Mini (British coach)" for Coach Mini): the photo fallback cannot guess it.
            "liquipedia_page": person.get("liquipedia_page", ""),
        })
        known.add(handle.lower())
        by_handle[handle.lower()] = players[-1]
        added += 1

    # THE COMPETITIVE ROSTER, WHICH IS THE ONE THAT GETS REFRESHED.
    #
    # The shipped asset was seeded once from training knowledge and says so: the
    # twelve Chinese orgs are listed "for name recognition" with nobody under them.
    # A team photo is only accepted when the caption names somebody on that squad,
    # so JDG, EDG and TYLOO could not be given a photo at all — six, three and one
    # cards on George's deck of 28 September 2026. Squads also move: the asset's
    # team for a player who transferred in August is simply wrong.
    #
    # config/editorial/roster.json is rebuilt from vlr.gg by refresh_roster.py, so
    # its team and nationality win. The asset keeps the real_name spelling, because
    # that is the one Riot caption with, and aliases are pooled rather than replaced.
    for person in desk_players():
        handle = (person.get("handle") or "").strip()
        if not handle:
            continue
        existing = by_handle.get(handle.lower())
        if existing is None:
            players.append({
                "handle": handle,
                "real_name": (person.get("real_name") or "").strip(),
                "team": person.get("team") or "",
                "region": person.get("region") or "",
                "role": person.get("role", "player"),
                "flag": person.get("flag", ""),
                "flag_verified": bool(person.get("flag_verified")),
                "verified": bool(person.get("verified")),
                "aliases": list(person.get("aliases") or []),
            })
            by_handle[handle.lower()] = players[-1]
            added += 1
            continue
        if person.get("team"):
            existing["team"] = person["team"]
        if person.get("region") and not existing.get("region"):
            existing["region"] = person["region"]
        pooled = list(existing.get("aliases") or [])
        for alias in person.get("aliases") or []:
            if alias and alias.lower() not in {a.lower() for a in pooled}:
                pooled.append(alias)
        existing["aliases"] = pooled

    # Fill in regions for shipped entries that lack one, so the search does not
    # fan out across all four accounts.
    for person in players:
        if not person.get("region") and not person.get("team"):
            region = STREAMER_REGIONS.get(person["handle"].lower())
            if region:
                person["region"] = region

    merged = dict(roster)
    merged["players"] = players
    merged["_desk_added"] = added
    return merged


def load_merged() -> tuple[dict, dict]:
    """load_data() from hermes_images, with the desk's people merged in."""
    from hermes_images import load_data

    roster, stars = load_data()
    return merge_desk_roster(roster), stars
