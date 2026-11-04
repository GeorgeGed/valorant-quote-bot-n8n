"""The public logic: give me a speaker and optionally a team, get two 5:7 images.

Rules encoded here, and why each exists:

  * Two images per card, both 5:7. One is the speaker, and if the quote is ABOUT
    another team the second is that team rather than a second portrait — a quote
    from FNS about Paper Rex is a Paper Rex story with an FNS byline.
  * The speaker's own team is not a "subject team". A player discussing his own
    side is talking about himself, so that card gets two of him.
  * Solo photos are strongly preferred: Riot's caption names everyone in frame,
    and a group shot cropped to portrait centres the wrong face. Group shots are
    a ranked fallback, cropped as groups, and flagged in the result.
  * A team image is one recognisable player of that team in kit — the audience
    knows faces, and one player crops to a real portrait. Who counts as
    recognisable comes from stars.json, then from how often Riot photograph them.
  * Search the account for the league the person actually appears at. A player's
    team gives the region; a coach, caster or streamer carries their own.
  * Never repeat a photo for the same subject while an unused one remains.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .captions import caption_names, caption_role_conflicts, caption_team_conflicts, is_solo, people_in_caption, set_tag_roster
from . import faces, identity, whois
from .crop import crop_to_card, fits_group
from .flickr import ACCOUNTS, Flickr, uploaded_on
from .liquipedia import LiquipediaPhotos
from .dates import photo_date          # re-exported: the finder's own callers use it
from .rotation import Rotation

# Candidates pulled per account/query before choosing. Four searches per speaker:
# their region's account then global, each asked for the handle and the real name.
#
# 15 October 2026. This was 40, and it was not Riot's library running out, it was
# this number. Three speakers on one deck reported "0 unused speaker shoot(s)
# left" while Riot hold 632 photographs of johnqt and 1,023 of Zellsis: page one
# of 40 turned those into 12 and 20 shoots.
#
# Swept against the live API over the 80 subjects in the rotation ledger. Of the
# 32 measured before Flickr began refusing the sweep, 21 improved, 1 was
# unchanged and none got worse. Six of the ten speakers sitting at zero unused
# shoots gained a real supply:
#
#   aspas      18 shoots -> 45,  16 unused -> 43
#   cryocells  35 -> 62,  33 -> 60
#   alecks     24 -> 49,  19 -> 44
#   boaster    15 -> 33,   0 -> 18
#   ardiis     15 -> 30,   0 -> 15
#   chronicle  13 -> 31,   0 -> 14
#
# The ten apparent regressions were all this sweep being throttled, proved by
# re-running them at 40: identical zeros, search_failures=4 on every one. A
# refused search returns [] that reads exactly like an empty library, which is
# the trap flickr.py already documents.
#
# It cannot return less than 40 did. A larger page from the same query is a
# superset, and the one documented exception — some account/query pairs answer
# empty at one page size and a full page at another — is already handled by the
# retry at SMALL_PAGE, which fires whatever this number is. Same four HTTP calls,
# about 0.3 MB more JSON per speaker.
POOL_PER_SEARCH = 100
# How recent a team photo has to be to count as this season. Beyond it a photo of
# one of the team's current players is the better card: the kit, the stage and
# usually the roster have all moved on.
RECENT_TEAM_DAYS = 120
IMAGES_PER_CARD = 2
# What a stage photo calls itself: never a person, so identity checks and warnings skip it.
STAGE_SUBJECT = "VCT stage"
# This ID was visually verified as TenZ in a Sentinels jersey. It is global
# because a team-caption search can return the same frame through a non-person
# candidate pool.
GLOBAL_BLOCKED_IMAGE_IDS = frozenset({"54405294217"})


@dataclass
class Image:
    path: Path
    photo_id: str
    subject: str            # handle, or "team:<name>"
    solo: bool
    account: str
    uploaded: str
    licence: str
    page_url: str
    matched_on: str = ""

    def __repr__(self) -> str:  # keeps logs readable
        return f"<Image {self.subject} {self.photo_id} {'solo' if self.solo else 'GROUP'}>"


@dataclass
class Result:
    images: list[Image] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def paths(self) -> list[Path]:
        return [i.path for i in self.images]

    @property
    def complete(self) -> bool:
        return len(self.images) == IMAGES_PER_CARD


def photo_era(entry: dict) -> int:
    """Roughly which season a photo belongs to, as a year.

    Used for team ranking, where an exact timestamp is too strict: photos from
    the same event are equally current, and within one era the star player
    should still lead. Rosters turn over between seasons, so the year is the
    unit that matters.
    """
    import datetime
    stamp = photo_date(entry)
    if not stamp:
        return 0
    try:
        return datetime.datetime.fromtimestamp(stamp).year
    except (OverflowError, OSError, ValueError):
        return 0


def newest_first(entries: list[dict]) -> list[dict]:
    """Most recent photos first.

    Flickr returns search results in its own order, and Rotation.pick trusts
    whatever order it is handed — so without this the deck served Zellsis in
    2024 Sentinels kit while photos of him on C9 from three weeks earlier sat
    unused. A player's team changes; the card should show who they are now.
    """
    return sorted(entries, key=photo_date, reverse=True)


def modern_first(solo: list[dict], group: list[dict]) -> list[dict]:
    """One pool, this season's frames first, portraits ahead of group shots.

    Putting every solo frame before every group frame is how a T1 card came out of
    the January 2025 Kickoff while yesterday's Champions photos sat in the group
    list: Riot's older captions name one player ("T1 Kim \"Meteor\" Tae-o seen
    warming up") and their newer ones do not ("Meteor (L) of T1 and bang of 100
    Thieves"). George, 28 September 2026: "make sure to always rotate images and
    use modern/updated ones". Bucketed by month so frames from one event stay
    together and the portrait still wins inside the bucket.
    """
    ranked = [(entry, True) for entry in solo] + [(entry, False) for entry in group]
    ranked.sort(key=lambda pair: (-(photo_date(pair[0]) // (30 * 86400)), not pair[1]))
    return [entry for entry, _is_solo in ranked]


def photo_shoot_key(entry: dict) -> str:
    """Stable shoot identity: a subject's Riot photos captured on one day."""
    stamp = photo_date(entry)
    if not stamp:
        return f"photo:{entry['id']}"
    try:
        day = datetime.datetime.fromtimestamp(
            stamp, tz=datetime.timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return f"photo:{entry['id']}"
    return f"day:{day}"


def _metadata_contains_term(metadata: str, term: object) -> bool:
    haystack = re.sub(r"[^a-z0-9]+", " ", metadata.casefold()).strip()
    needle = re.sub(r"[^a-z0-9]+", " ", str(term).casefold()).strip()
    if not needle:
        return False
    return bool(re.search(
        rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack))


def group_warning(image: "Image") -> str | None:
    """The warning a multi-person frame earns, or None.

    A stage photo is not a photo of anybody, so "check the right person is centred" is both wrong and
    alarming sitting next to the line that already says the frame is the room.
    """
    if image.solo or image.subject == STAGE_SUBJECT:
        return None
    return f"{image.photo_id} is a GROUP shot — check the right person is centred"


def repeat_note(subject: str, entry: dict) -> str | None:
    """The note a card earns when its photo, or its shoot, has gone out before.

    A REPEAT THE EDITOR CANNOT SEE IS A SILENT REJECTION OF GEORGE'S RULE.
    The deck already says "0 unused speaker shoot(s) left — shoots will start repeating", once per
    speaker. It does not say which cards repeat, or how often, so the scale is invisible: on the
    deck of 4 November 2026, 31 of Coach Mini's 53 images were the same photograph used again, 13
    of them from one 2023 shoot, and all three Subroza cards opened with the same frame — with no
    card saying so. The supply cannot always be fixed; the silence can.
    """
    note = entry.get("_reserved")
    if not isinstance(note, dict):
        return None
    was = note.get("was") or {}
    photo_id = str(entry["id"])
    if was.get(photo_id):
        return (f"{photo_id} has been on a {subject} card before "
                f"({str(was[photo_id])[:10]}) — the pool had nothing unused left")
    for token, previous in was.items():
        if token.startswith("shoot:") and previous:
            return (f"{photo_id} is another frame from a {subject} shoot already used "
                    f"({token[6:]}, last out {str(previous)[:10]}) — no unused shoot was left")
    return None


def person_photo_allowed(person: dict, photo: dict) -> bool:
    """Apply the small, audited image policy attached to one person.

    Visual exclusions need an exact Flickr ID because captions cannot describe
    clothing reliably.  Metadata terms catch other explicitly labelled old-kit
    photos, and a not-before boundary rejects undated or stale material when a
    person's current visual identity matters.
    """
    photo_id = str(photo.get("id") or "")
    if photo_id in GLOBAL_BLOCKED_IMAGE_IDS:
        return False
    if "allowed_image_ids" in person:
        allowed_ids = person.get("allowed_image_ids")
        if not isinstance(allowed_ids, list):
            return False
        if photo_id not in {str(value) for value in allowed_ids}:
            return False
    blocked_ids = {str(value) for value in person.get("blocked_image_ids", [])}
    if photo_id in blocked_ids:
        return False

    metadata = " ".join((
        str(photo.get("title") or ""),
        str(photo.get("tags") or ""),
        str((photo.get("description") or {}).get("_content") or ""),
    )).casefold()
    if any(_metadata_contains_term(metadata, term)
           for term in person.get("blocked_image_terms", [])):
        return False

    boundary = str(person.get("image_not_before") or "").strip()
    if boundary:
        try:
            cutoff = int(datetime.datetime.fromisoformat(boundary).replace(
                tzinfo=datetime.timezone.utc).timestamp())
        except ValueError:
            return False
        if photo_date({"photo": photo}) < cutoff:
            return False
    return True


class ImageFinder:
    def __init__(self, api_key: str, roster: dict, stars: dict,
                 workdir: str | Path = "hermes-images-data"):
        self.work = Path(workdir)
        self.flickr = Flickr(api_key, self.work / "cache")
        # In the cloud this points into the saved state (VQD_LIQUIPEDIA_CACHE), so a photo found once is not
        # asked for again at 05:30, when Liquipedia may be slow to answer.
        self.liquipedia = LiquipediaPhotos(Path(os.environ.get("VQD_LIQUIPEDIA_CACHE") or (self.work / "liquipedia")))
        # Which photos each person has had. In the cloud this is VQD_PHOTO_ROTATION, inside the saved
        # state: kept in the work folder it was thrown away after every run, and the same photos came
        # back day after day. VQD_ROTATION_SEED (the saved decks) rebuilds it if it is ever lost.
        self._warned_exhausted: set[str] = set()
        # Photos refused for being someone else, per subject, so a run can say so out loud.
        self.whois_refusals: dict[str, int] = {}
        self._whois_refs_cache: dict[str, list] = {}
        self._warned_whois: set[str] = set()
        # Photos the rails turned down this run. Their reservation is given back, so without
        # this they stay the freshest thing in the pool and every later card walks them again:
        # johnqt's pool is 193 frames and 2 cards cost 160 reservations on 4 November.
        self._unusable: set[str] = set()
        self.rotation = Rotation(Path(os.environ.get("VQD_PHOTO_ROTATION") or (self.work / "used.json")))
        seed = os.environ.get("VQD_ROTATION_SEED")
        if seed:
            self.rotation.seed_from_decks(Path(seed))
        # Photographs found and verified by hand, for people Riot's accounts do not cover at all. Lives
        # under vqd-data, which nightly.py mirrors to the bucket, so the cloud job gets them for free.
        self.curated = Path(os.environ.get("VQD_CURATED_PHOTOS")
                            or (Path.home() / "vqd-data" / "curated"))
        self.out = self.work / "cards"
        self.people = {p["handle"].lower(): p for p in roster.get("players", [])}
        self.teams = roster.get("teams", {})
        self.stars = stars.get("stars", {})
        self._licences = None
        # Why the last image could not be built. Reported in warnings so a
        # network failure never reads as an empty photo library.
        self.last_failure: str = ""
        # Why the last team slot came out as it did: empty when a team frame was
        # used, otherwise what was substituted or what was missing.
        self.last_team_failure: str = ""
        # Riot's second caption format names nobody, so the cast is read from
        # the tags instead. That needs to know every handle that could appear.
        set_tag_roster(p["handle"] for p in roster.get("players", []))

    # -- lookups ----------------------------------------------------------
    def person(self, handle: str) -> dict | None:
        return self.people.get((handle or "").lower())

    def team_code(self, name: str) -> str:
        for code, team in self.teams.items():
            if team.get("name", "").lower() == (name or "").lower() or code.lower() == (name or "").lower():
                return code
        return ""

    def licence_table(self) -> dict:
        if self._licences is None:
            self._licences = self.flickr.licences()
        return self._licences

    def accounts_for(self, person: dict) -> list[str]:
        """Which Flickr accounts to search, in order."""
        team = self.teams.get(person.get("team", "")) if person.get("team") else None
        region = (team or {}).get("region", "")
        if region in ACCOUNTS:
            return [region, "global"]
        own = (person.get("region") or "").lower()
        if own in ACCOUNTS:
            return [own, "global"]
        # Genuinely unknown: search everything rather than guess a league.
        return ["global", "americas", "emea", "pacific"]

    def queries_for(self, person: dict) -> list[str]:
        queries = [person["handle"]]
        real = (person.get("real_name") or "").strip()
        if real and real.lower() != person["handle"].lower():
            queries.append(real)
        return queries

    # -- candidate gathering ---------------------------------------------
    def _candidates_for_person(self, person: dict) -> tuple[list[dict], list[dict]]:
        solo, group, seen = [], [], set()
        for account in self.accounts_for(person):
            for query in self.queries_for(person):
                for photo in self.flickr.search(account, query, POOL_PER_SEARCH):
                    if photo["id"] in seen:
                        continue
                    seen.add(photo["id"])
                    if not person_photo_allowed(person, photo):
                        continue
                    match = caption_names(photo, person)
                    if not match:
                        continue
                    # Same handle, different person: a coach or caster of that name is not this player.
                    if caption_role_conflicts(photo, person) or caption_team_conflicts(photo, person, self.teams):
                        continue
                    entry = {"id": photo["id"], "photo": photo,
                             "account": account, "matched_on": match}
                    entry["rotation_group"] = photo_shoot_key(entry)
                    (solo if is_solo(photo, person) else group).append(entry)
        solo = [entry for entry in solo if entry["id"] not in self._unusable]
        group = [entry for entry in group if entry["id"] not in self._unusable]
        return newest_first(solo), newest_first(group)

    def _candidates_for_team(self, code: str, team_name: str) -> tuple[list[dict], list[dict]]:
        squad = {h: p for h, p in self.people.items() if p.get("team") == code}
        region = (self.teams.get(code, {}) or {}).get("region", "")
        accounts = [region, "global"] if region in ACCOUNTS else ["global"]
        # Riot tag the team with the spaces removed: "karminecorp", "paperrex".
        # Requiring the name in the description alone lost every photo whose
        # caption is event prose — KC returned zero usable photos that way.
        squashed = re.sub(r"[^a-z0-9]", "", team_name.lower())
        written = [team_name] + [
            str(a) for a in (self.teams.get(code, {}) or {}).get("aliases", []) if a]
        aliases = {squashed, re.sub(r"[^a-z0-9]", "", code.lower())}
        for alias in written[1:]:
            aliases.add(re.sub(r"[^a-z0-9]", "", alias.lower()))
        aliases.discard("")

        # What to ask Flickr for. The roster carries an org's full legal name and
        # Riot's captions do not: "JD Mall JDG Esports" returns nothing at all,
        # while its own alias "JDG Esports" returns a full page, which is why six
        # JDG cards on George's deck of 28 September 2026 had no team photo. Each
        # query costs a call, so the list stops as soon as the pool is deep enough
        # for the rotation to have somewhere to go.
        # Two characters is a real team name — T1, G2, C9 — so the only thing
        # excluded here is an empty one.
        queries = []
        for form in written + [code]:
            text = str(form or "").strip()
            if len(text) >= 2 and text.lower() not in {q.lower() for q in queries}:
                queries.append(text)

        def mentions_team(photo: dict) -> bool:
            desc = (photo.get("description") or {}).get("_content", "") or ""
            if any(identity.has_word(desc, form) for form in written):
                return True
            tags = re.sub(r"[^a-z0-9 ]", "", (photo.get("tags") or "").lower())
            return any(
                re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", tags)
                for a in aliases if len(a) >= 4
            )

        # Everyone who is NOT this team: the other rosters as Riot tag them, and their players.
        team_rows = [dict(row or {}, code=team_code)
                     for team_code, row in (self.teams or {}).items()]
        people_rows = [dict(row or {}, handle=handle)
                       for handle, row in (self.people or {}).items()]
        other_side = identity.other_side_marks(code, team_rows, people_rows)
        own_side = identity.own_side_marks(code, team_rows, people_rows)

        solo, group, appearances, seen = [], [], {}, set()
        for account in accounts:
            # Every account is asked, because the newest photos of a team at a
            # world event sit on the global account while the regional one holds
            # the season behind it, and the card should show the team as it looks
            # now. Alias forms are only tried when the form before them found
            # nothing: each one costs a call.
            found_here = len(solo) + len(group)
            for query in queries:
                if len(solo) + len(group) > found_here:
                    break
                for photo in self.flickr.search(account, query, POOL_PER_SEARCH):
                    if str(photo.get("id") or "") in GLOBAL_BLOCKED_IMAGE_IDS:
                        continue
                    if photo["id"] in seen:
                        continue
                    seen.add(photo["id"])
                    if not mentions_team(photo):
                        continue
                    # 20 September 2026: a NAVI card went out showing Team Heretics celebrating — the frame
                    # was from Heretics vs NAVI, tagged with both sides and captioned with event prose only.
                    # A fixture photo belongs to neither team on its own.
                    if (identity.mentions_another_side(photo, other_side)
                            and not identity.own_side_leads(photo, own_side, other_side)):
                        continue
                    desc = (photo.get("description") or {}).get("_content", "") or ""
                    people = people_in_caption(desc)
                    hits = [h for h in squad if any(h in e.lower() for e in people)]
                    if not hits:
                        # Caption names nobody: read the cast from the tags, the
                        # same way is_solo does.
                        hits = identity.tagged_people(
                            photo, [h for h in squad if len(h) >= 3])
                        people = hits
                    for h in hits:
                        appearances[h] = appearances.get(h, 0) + 1
                    entry = {"id": photo["id"], "photo": photo, "account": account,
                             "who": hits[0] if hits else "", "matched_on": "team caption"}
                    entry["rotation_group"] = photo_shoot_key(entry)
                    if len(people) == 1 and len(hits) == 1:
                        solo.append(entry)
                    elif len(hits) >= 2:
                        group.append(entry)
                    elif identity.own_side_opens(photo, own_side):
                        # Nobody on the squad is named, but the caption opens with the
                        # team: "EDward Gaming celebrate ...". Riot photograph the
                        # China teams without naming players and the desk has no China
                        # squads seeded, so a names-only rule left every Chinese team
                        # with no photo at all — six JDG cards and three EDG cards on
                        # George's deck of 28 September 2026. Kept as a group frame, so
                        # it is cropped as a group and never passes as one player.
                        entry["matched_on"] = "team caption, no player named"
                        group.append(entry)

        stars = [s.lower() for s in self.stars.get(code, [])]

        # Recency leads. Ranking by star player first meant a 2024 photo of a
        # well-known name beat a current one of a squad-mate, and rosters move
        # every off-season — the card would show the team as it used to be.
        # Photos from the same SHOOT still order by star, then by appearances.
        #
        # The unit used to be the year, and that was too coarse: a T1 frame from
        # the Pacific Kickoff in February beat every Champions frame of the same
        # season because both are "2026" and the Kickoff one happened to show a
        # star. George, 28 September 2026: "make sure to always rotate images and
        # use modern/updated ones". The shoot's own day is the unit that says so.
        def rank(entry: dict) -> tuple:
            who = entry["who"]
            star = stars.index(who) if who in stars else 999
            return (-(photo_date(entry) // 86400), star, -appearances.get(who, 0))

        solo.sort(key=rank)
        # The group list carries the team frames that name no player at all, and
        # nothing had ever ordered it, so Flickr's own order decided how modern a
        # China team's card looked.
        return solo, newest_first(group)

    # -- building ---------------------------------------------------------
    def _whois_refs(self, subject: str) -> list:
        """Feature vectors for the portraits that say who this person is, fetched once per run.

        The person's own Liquipedia photos: posed studio or stage shots of one named player, which is
        the closest thing to ground truth the desk can reach without a human. A team subject gets
        none — "is this Team Liquid's face" is not a question — and neither does anyone the wiki has
        never photographed, who then goes through exactly as before.
        """
        if subject in self._whois_refs_cache:
            return self._whois_refs_cache[subject]
        refs: list = []
        person = self.people.get(subject.lower())
        if person and not subject.lower().startswith("team:") and whois.available():
            try:
                photos = self.liquipedia.photos(person, 4)
            except Exception:  # noqa: BLE001 - a lookup must never drop a card
                photos = []
            paths = []
            for photo in photos or []:
                stem = re.sub(r"[^A-Za-z0-9_-]", "_", Path(photo["file"]).stem)
                raw = self.out / "_raw" / f"ref-{stem}{Path(photo['file']).suffix or '.jpg'}"
                if raw.is_file() or self.liquipedia.download(photo, raw):
                    paths.append(raw)
            refs = whois.reference(paths)
        self._whois_refs_cache[subject] = refs
        return refs

    def _curated_candidates(self, handle: str) -> list[dict]:
        """Hand-verified photographs for this handle, in the shape rotation expects.

        `shoot` is what makes this worth having. Subroza's TSM portrait was re-backgrounded by three
        different designers, and serving those as four separate photos would repeat the same picture
        four ways — exactly the complaint this is meant to answer. They share a shoot, so the rotation
        offers one of them and then moves to a different session.
        """
        manifest = self.curated / "manifest.json"
        if not manifest.is_file():
            return []
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        out = []
        for entry in data.get(handle.lower()) or []:
            if not isinstance(entry, dict) or not entry.get("enabled"):
                continue
            path = self.curated / str(entry.get("file") or "")
            if not path.is_file():
                continue
            taken = str(entry.get("taken") or "")
            out.append({
                "id": "curated:" + str(entry.get("id") or path.stem),
                "path": path,
                "rotation_group": "curated:" + str(entry.get("shoot") or entry.get("id") or path.stem),
                "photo": {"datetaken": f"{taken} 12:00:00" if taken else ""},
                "credit": str(entry.get("credit") or ""),
                "source": str(entry.get("source") or ""),
            })
        # Newest session first, the same order modern_first gives the Flickr pool. The rotation keeps
        # the order it is handed for shoots it has never used, so without this the manifest's own order
        # would decide which photograph leads, and a 2021 portrait would outrank a 2022 one for ever.
        out.sort(key=lambda c: photo_date(c), reverse=True)
        return out

    def _curated_images(self, person: dict, want: int, result: Result) -> list[Image]:
        """Verified photographs the desk holds itself, newest unused shoot first.

        Riot's Flickr has nothing at all for a streamer who has never been to a VCT event, and the wiki
        fallback below takes whatever its page happens to hold, in page order, with no memory. That is
        why Subroza's one portrait went out on every card he ever had: not a rotation bug, an empty
        pool. These are reserved through the same ledger as every Flickr photo, so they take turns.
        """
        if want <= 0:
            return []
        handle = person["handle"]
        pool = self._curated_candidates(handle)
        if not pool:
            return []
        already = {image.photo_id for image in result.images}
        pool = [c for c in pool if c["id"] not in already]
        chosen = self.rotation.reserve(pool, handle, min(want, len(pool)))
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", handle)
        out: list[Image] = []
        for candidate in chosen:
            source = candidate["path"]
            dest = self.out / f"{safe}_curated_{source.stem}.jpg"
            dest.parent.mkdir(parents=True, exist_ok=True)
            seen = faces.detect(source)
            if faces.crowded(seen) or faces.faceless(seen):
                # Cropped to 5:7 before it was ever put in the manifest, so this is a last guard
                # rather than the working crop: a frame that cannot be pinned on one person is not
                # publishable however carefully it was chosen.
                self.last_failure = f"{source.name} does not hold one clear face"
                continue
            try:
                shutil.copyfile(source, dest)
            except OSError as exc:
                self.last_failure = f"could not stage {source.name}: {exc}"
                continue
            out.append(Image(
                path=dest, photo_id=candidate["id"], subject=handle, solo=True,
                account="curated", uploaded=str((candidate["photo"].get("datetaken") or ""))[:10],
                licence=candidate["credit"], page_url=candidate["source"],
                matched_on="verified by face match against the wiki portrait",
            ))
        if out:
            result.warnings.append(
                f"{len(out)} photo(s) of {handle} from the desk's own verified set")
        return out

    def _liquipedia_images(self, person: dict, want: int, result: Result) -> list[Image]:
        """Photos from the person's own Liquipedia pages, cropped to 5:7. Never one already on the card."""
        if want <= 0:
            return []
        already = {image.photo_id for image in result.images}
        try:
            photos = self.liquipedia.photos(person, want + len(already))
        except Exception as exc:  # noqa: BLE001 - a missing photo must never break the card
            self.last_failure = f"liquipedia lookup failed: {exc}"
            result.warnings.append(self.last_failure)
            return []
        if not photos and self.liquipedia.last_error:
            result.warnings.append(f"Liquipedia lookup failed: {self.liquipedia.last_error}")
        out: list[Image] = []
        handle = person["handle"]
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", handle)
        for photo in photos:
            if len(out) >= want:
                break
            photo_id = "liquipedia:" + photo["file"]
            if photo_id in already:
                continue
            stem = re.sub(r"[^A-Za-z0-9_-]", "_", Path(photo["file"]).stem)
            raw = self.out / "_raw" / f"lp-{stem}{Path(photo['file']).suffix or '.jpg'}"
            if not self.liquipedia.download(photo, raw):
                self.last_failure = self.liquipedia.last_error
                result.warnings.append(f"Liquipedia photo would not download: {self.liquipedia.last_error}")
                continue
            dest = self.out / f"{safe}_lp_{stem}.jpg"
            seen = faces.detect(raw)
            if faces.crowded(seen):
                # A Liquipedia page photo is of the right person, but a frame
                # with a teammate in it still crops onto whoever the detector
                # likes. Their own page usually holds another.
                self.last_failure = f"{photo['file']} holds more than one face"
                continue
            if faces.faceless(seen):
                # Same rail as the Flickr path: a frame where nothing face-shaped
                # is in focus crops onto hardware, not onto a person.
                self.last_failure = f"{photo['file']} holds no face in focus"
                continue
            try:
                crop_to_card(raw, dest, group=False, face=faces.primary(seen))
            except Exception as exc:  # noqa: BLE001
                self.last_failure = f"could not crop {photo['file']}: {exc}"
                continue
            out.append(Image(
                path=dest, photo_id=photo_id, subject=handle, solo=True, account="liquipedia",
                uploaded="", licence="CC BY-SA 3.0 (Liquipedia)",
                page_url="https://liquipedia.net/" + photo["wiki"] + "/" + photo["page"].replace(" ", "_"),
                matched_on=f"liquipedia {photo['wiki']} page {photo['page']}",
            ))
        if out:
            result.warnings.append(
                f"{len(out)} photo(s) of {handle} from Liquipedia, taken from their own page")
        return out

    # Words that mark a photo of the room rather than of a person. A stage-wide frame carries no identity
    # claim, which is the whole point: it is the one image that is always honest beside any quote.
    STAGE_WORDS = re.compile(
        r"\b(?:arena|stage|crowd|audience|venue|stadium|trophy|broadcast\s+desk|"
        r"main\s+stage|opening\s+ceremony)\b", re.I)

    def _stage_image(self, person: dict, result: Result) -> Image | None:
        """A VALORANT arena shot for a speaker whose second photo does not exist.

        Subroza retired before Riot's Flickr accounts existed and his VALORANT Liquipedia page holds ONE
        usable photo. The second slot used to be filled from his Counter-Strike page — the right man at the
        wrong game's event, which George caught on 20 September. A card needs two images to be publishable,
        so the second one is the room: no face, no name, nothing to get wrong.
        """
        accounts = self.accounts_for(person) or ["global"]
        known = {re.sub(r"[^a-z0-9]", "", h.lower()) for h in self.people}
        for account in accounts:
            for query in ("arena crowd", "main stage", "arena"):
                for photo in self.flickr.search(account, query, POOL_PER_SEARCH):
                    blob = f"{photo.get('title', '')} {photo.get('tags', '')}"
                    if not self.STAGE_WORDS.search(blob):
                        continue
                    # A frame tagged with any player is a photo OF that player. Only the room qualifies.
                    tags = {re.sub(r"[^a-z0-9]", "", t) for t in (photo.get("tags") or "").split()}
                    if tags & known:
                        continue
                    raw = self.out / "_raw" / f"{photo['id']}.jpg"
                    if not self.flickr.download(photo, raw):
                        continue
                    dest = self.out / f"stage_{photo['id']}.jpg"
                    try:
                        crop_to_card(raw, dest, group=True)
                    except Exception:  # noqa: BLE001 - try the next frame
                        continue
                    name, url = self.licence_table().get(str(photo.get("license", "0")), ("unknown", ""))
                    result.warnings.append(
                        f"second image is a VCT stage photo, not {person['handle']}: "
                        f"no other photo of them exists on Flickr or their Liquipedia page")
                    return Image(
                        path=dest, photo_id=photo["id"], subject=STAGE_SUBJECT, solo=False,
                        account=account, uploaded=uploaded_on(photo),
                        licence=name + (f" ({url})" if url else ""),
                        page_url=f"https://www.flickr.com/photos/{photo.get('owner')}/{photo['id']}",
                        matched_on="stage photo — no identity claim",
                    )
        return None

    def _materialise(self, entry: dict, subject: str, solo: bool) -> Image | None:
        image = self._materialise_once(entry, subject, solo)
        if image is None:
            # A frame the rails refuse is refused for every card in this run, not just this one.
            self._unusable.add(str(entry["photo"].get("id") or entry.get("id") or ""))
        return image

    def _materialise_once(self, entry: dict, subject: str, solo: bool) -> Image | None:
        photo = entry["photo"]
        raw = self.out / "_raw" / f"{photo['id']}.jpg"
        if not self.flickr.download(photo, raw):
            # Distinguish "could not fetch" from "no such photo": a throttled
            # download previously vanished into the same silent None as a
            # missing one, so a rate-limited run looked like an empty library.
            self.last_failure = (
                f"download failed for {photo['id']}: "
                f"{self.flickr.last_error or 'unknown reason'}")
            return None
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", subject)
        dest = self.out / f"{safe}_{photo['id']}.jpg"
        if not solo and not fits_group(raw):
            return None
        face = None
        if solo:
            # Riot's caption names the person the photo is about and nobody
            # else, so a two-shot can read as a portrait: that is how twelve
            # curry cards went out showing the host next to him on
            # 24 September. Two faces, no card.
            seen = faces.detect(raw)
            if faces.crowded(seen):
                self.last_failure = (
                    f"{photo['id']} holds {len(seen)} faces — the caption names one person, "
                    f"so there is no telling which of them it is")
                return None
            if faces.faceless(seen):
                # Nobody in this frame is facing the camera. Riot's caption still
                # names someone, and the crop will still find something sharp to
                # sit on — a camera rig, on the Asuna/Jamppi frame of
                # 30 September. A card cannot say who this is.
                self.last_failure = (
                    f"{photo['id']} holds no face in focus — the widest of {len(seen)} "
                    f"is {seen[0].sharpness:.0f} sharp, under {faces.BLUR_FLOOR:.0f}, so "
                    f"whoever the caption names has their back to the camera")
                return None
            # AND IS IT ACTUALLY THEM?
            #
            # Everything above asks whether ONE face is clearly the main one. Nothing asked whether
            # that face is the right man. On 28 October two of the sixteen photographs filed under
            # Sliggy were other people — an interview two-shot and a smiling man who had already gone
            # out on four cards — because Riot's caption named Sliggy and the caption is what put them
            # there. Checked against his wiki portraits the two wrong ones score 0.262 and 0.296 and
            # the fourteen real ones 0.457 and up.
            refs = self._whois_refs(subject)
            said = whois.verdict(raw, refs) if refs else None
            if said is not None and not said.same:
                self.whois_refusals[subject] = self.whois_refusals.get(subject, 0) + 1
                self.last_failure = (
                    f"{photo['id']} is not {subject}: the face scores {said.score:+.3f} against "
                    f"their own wiki portraits, under {whois.ACCEPT}")
                return None
            face = faces.primary(seen)
        crop_to_card(raw, dest, group=not solo, face=face)
        name, url = self.licence_table().get(str(photo.get("license", "0")),
                                             ("unknown", ""))
        return Image(
            path=dest, photo_id=photo["id"], subject=subject, solo=solo,
            account=entry["account"], uploaded=uploaded_on(photo),
            licence=name + (f" ({url})" if url else ""),
            page_url=f"https://www.flickr.com/photos/{photo.get('owner')}/{photo['id']}",
            matched_on=entry.get("matched_on", ""),
        )

    # -- public API -------------------------------------------------------
    def _person_rotation_order(self, solo: list[dict], group: list[dict],
                               key: str) -> list[dict]:
        """Use distinct fresh shoots, preferring solo frames within each tier."""
        return self.rotation.order(solo + group, key)

    def for_quote(self, speaker: str, about_team: str | None = None) -> Result:
        """Two 5:7 images for one quote card.

        speaker     roster handle of whoever is talking
        about_team  team the quote is ABOUT, if any. Pass None for a quote with
                    no team subject, or the speaker's own team — both give two
                    photos of the speaker.
        """
        result = Result()
        person = self.person(speaker)
        if not person:
            result.warnings.append(
                f"{speaker!r} is not in the roster — no image search is possible. "
                f"Add them (handle, real_name, team or region) to cover them.")
            return result

        # getattr, not attribute access: the client is duck-typed and test stubs do not carry a
        # counter. A missing counter must degrade to "cannot tell", never break the lookup.
        refused_before = getattr(self.flickr, "search_failures", 0)
        solo, group = self._candidates_for_person(person)
        refused = getattr(self.flickr, "search_failures", 0) - refused_before
        # How many of the speaker do we need? One if a team image is coming.
        code = self.team_code(about_team) if about_team else ""
        own_team = (person.get("team") or "").lower()
        use_team = bool(code) and code.lower() != own_team
        want_speaker = 1 if use_team else IMAGES_PER_CARD

        if not solo and not group:
            # A refused lookup is not proof of absence. Saying so lets the caller retry the run
            # instead of recording "no photos exist" for a player who has hundreds.
            if refused:
                result.warnings.append(
                    f"Flickr refused {refused} lookup(s) for {person['handle']} after retries "
                    f"({self.flickr.last_error or 'unknown reason'}) — an API failure, not a "
                    f"missing photo; retry before treating this as absence")
            else:
                result.warnings.append(f"no photo of {person['handle']} found on any account")

        speaker_pool = modern_first(solo, group)
        remaining_speaker = list(speaker_pool)
        while len(result.images) < want_speaker and remaining_speaker:
            reserved = self.rotation.reserve(
                remaining_speaker,
                person["handle"],
                want_speaker - len(result.images),
            )
            if not reserved:
                break
            reserved_ids = {entry["id"] for entry in reserved}
            remaining_speaker = [
                entry for entry in remaining_speaker
                if entry["id"] not in reserved_ids
            ]
            built, failed = [], []
            for entry in reserved:
                image = self._materialise(
                    entry, person["handle"], entry in solo)
                if image:
                    result.images.append(image)
                    built.append(entry)
                    note = repeat_note(person["handle"], entry)
                    if note:
                        result.warnings.append(note)
                else:
                    failed.append(entry)
            if failed:
                self.rotation.release(person["handle"], failed, built)

        # Riot's Flickr had none, or too few. The desk's own verified set comes first: it is hand-checked
        # and it rotates, where the wiki fallback below takes page order and remembers nothing.
        if len(result.images) < want_speaker:
            result.images.extend(self._curated_images(person, want_speaker - len(result.images), result))

        # Then the person's own Liquipedia pages. Subroza retired before Riot's accounts existed and
        # every card of his was dropped for want of a photo.
        if len(result.images) < want_speaker:
            result.images.extend(self._liquipedia_images(person, want_speaker - len(result.images), result))

        # ONE WARNING PER SPEAKER, NOT ONE PER CARD.
        #
        # George's deck of 28 September 2026 carried "0 unused speaker shoot(s) left" on all 154 cards,
        # because every streamer's pool was exhausted at once. A warning that is on everything tells the
        # editor nothing: it reads as decoration and hides the warnings that are about THIS card. The fact
        # still matters, so it is said once per speaker per run.
        remaining = self.rotation.unused_group_count(
            speaker_pool, person["handle"])
        if speaker_pool and remaining <= IMAGES_PER_CARD:
            if person["handle"].lower() not in self._warned_exhausted:
                self._warned_exhausted.add(person["handle"].lower())
                result.warnings.append(
                    f"{person['handle']}: {remaining} unused speaker shoot(s) left — "
                    f"shoots will start repeating for every card of theirs from here")

        # A REFUSAL NOBODY IS TOLD ABOUT IS A SILENT SHRINKING OF THE POOL.
        #
        # The identity gate throws photos away, and if it ever throws away the wrong ones the symptom
        # is a speaker quietly running out of pictures — indistinguishable from Riot not having any.
        # Said once per speaker per run, with the count, so a misfiring reference shows up as a number
        # rather than as a mystery. Many refusals for one person means their wiki portrait is the
        # thing to check, not Riot's library.
        refused = self.whois_refusals.get(person["handle"], 0)
        if refused and person["handle"].lower() not in self._warned_whois:
            self._warned_whois.add(person["handle"].lower())
            result.warnings.append(
                f"{person['handle']}: {refused} photo(s) refused for being somebody else — "
                f"if this is every photo they have, check their Liquipedia portrait first")

        if use_team:
            team_name = self.teams.get(code, {}).get("name", about_team)
            self.last_team_failure = ""
            image = self._team_image(
                code,
                team_name,
                image_policy=person,
            )
            if image:
                result.images.append(image)
                # A squad member standing in for the team is still news to the
                # editor: the card says <team> and shows one of their players.
                if self.last_team_failure:
                    result.warnings.append(self.last_team_failure)
            else:
                # Some teams have no usable photo at all — Riot never
                # photograph that squad, or the roster has moved on. A card
                # with one image is not publishable, so top up with a second
                # photo of the speaker rather than shipping a broken pair.
                # The reason is said out loud: "none found" and "found but
                # every frame was a fixture shot" call for different fixes.
                because = f" ({self.last_team_failure})" if self.last_team_failure else ""
                result.warnings.append(
                    f"no usable photo found for {team_name}{because} — second image is "
                    f"another of {person['handle']}")
                already = {i.photo_id for i in result.images}
                spare_solo = [e for e in solo if e["id"] not in already]
                spare_group = [e for e in group if e["id"] not in already]
                spare = modern_first(spare_solo, spare_group)
                while spare:
                    reserved = self.rotation.reserve(
                        spare, person["handle"], 1)
                    if not reserved:
                        break
                    entry = reserved[0]
                    spare = [candidate for candidate in spare
                             if candidate["id"] != entry["id"]]
                    extra = self._materialise(
                        entry, person["handle"], entry in spare_solo)
                    if extra:
                        result.images.append(extra)
                        note = repeat_note(person["handle"], entry)
                        if note:
                            result.warnings.append(note)
                        break
                    self.rotation.release(person["handle"], [entry])
                if len(result.images) < IMAGES_PER_CARD:
                    result.images.extend(self._curated_images(person, 1, result))
                if len(result.images) < IMAGES_PER_CARD:
                    result.images.extend(self._liquipedia_images(person, 1, result))

        # Still short: fill the last slot with the room rather than dropping the card.
        if len(result.images) < IMAGES_PER_CARD and result.images:
            stage = self._stage_image(person, result)
            if stage:
                result.images.append(stage)

        if not result.complete:
            result.warnings.append(
                f"only {len(result.images)} image(s) — rules ask for {IMAGES_PER_CARD}")
            if self.last_failure:
                result.warnings.append(self.last_failure)
        for image in result.images:
            note = group_warning(image)
            if note:
                result.warnings.append(note)
        if result.images and not faces.available():
            # Without the detector a two-shot can pass as a portrait again, which
            # is exactly what put the wrong person on the curry cards. Say so on
            # the card rather than let it happen quietly.
            result.warnings.append(
                "no face check ran on these frames — OpenCV or the model is missing, "
                "so a photo with two people in it could be cropped onto the wrong one")
        return result

    def _team_image(
        self,
        code: str,
        team_name: str,
        image_policy: dict | None = None,
    ) -> Image | None:
        solo, group = self._candidates_for_team(code, team_name)
        if image_policy is not None:
            # Speaker-specific safety policy applies to every frame on their
            # card, including a subject-team slot.  Otherwise a strict TenZ
            # allowlist can be bypassed by an old Sentinels team photo.
            solo = [entry for entry in solo
                    if person_photo_allowed(image_policy, entry["photo"])]
            group = [entry for entry in group
                     if person_photo_allowed(image_policy, entry["photo"])]
        key = f"team:{team_name}"
        solo_ids = {entry["id"] for entry in solo}
        pool = modern_first(solo, group)
        # THIS SEASON BEFORE ANYTHING OLD, EVEN AT THE COST OF THE TEAM TAG.
        #
        # A wide onstage frame cannot become a 5:7 card without cutting someone out
        # of it, so fits_group refuses most of a tournament's team photography and
        # the walk down the pool lands on the last thing that crops — for T1 that was
        # a warm-up portrait from the January 2025 Kickoff, in kit they no longer
        # wear. A photo of one of their players taken this week is both modern and
        # croppable, so it is tried before the old team frame.
        cutoff = int(time.time()) - RECENT_TEAM_DAYS * 86400
        recent = [entry for entry in pool if photo_date(entry) >= cutoff]
        older = [entry for entry in pool if photo_date(entry) < cutoff]
        tried = 0

        def first_usable(candidates: list[dict]) -> Image | None:
            nonlocal tried
            remaining = list(candidates)
            while remaining:
                reserved = self.rotation.reserve(remaining, key, 1)
                if not reserved:
                    break
                entry = reserved[0]
                remaining = [candidate for candidate in remaining
                             if candidate["id"] != entry["id"]]
                tried += 1
                image = self._materialise(entry, key, solo=entry["id"] in solo_ids)
                if image:
                    return image
            return None

        image = first_usable(recent)
        if image:
            self.last_team_failure = ""
            return image

        # Riot's own galleries had nothing usable under the team's name this season. A
        # current player IS a photo of that team, and it is what the editor would
        # reach for: on George's deck of 28 September 2026 sixty cards about 100
        # Thieves, T1 and FUT carried a second photo of the speaker instead, which
        # says nothing about the team the quote is about.
        member = self._squad_member_image(code, team_name, key, image_policy)
        if member:
            return member

        image = first_usable(older)
        if image:
            self.last_team_failure = (
                f"{team_name}'s only usable photo is older than "
                f"{RECENT_TEAM_DAYS} days — the kit and the roster may have moved on")
            return image
        self.last_team_failure = (
            f"{tried} team frame(s) found, none usable"
            if tried else "no team frame in Riot's galleries or the squad's own photos")
        return None

    def _squad_member_image(self, code: str, team_name: str, key: str,
                            image_policy: dict | None) -> Image | None:
        """A solo photo of someone currently on this team, standing in for the team.

        Bounded to the three most recognisable names on the roster: each one costs a
        Flickr search, and a card must not wait on nine of them.
        """
        squad = [p for p in self.people.values() if p.get("team") == code]
        if not squad:
            return None
        stars = [s.lower() for s in self.stars.get(code, [])]

        def known_first(person: dict) -> int:
            handle = (person.get("handle") or "").lower()
            return stars.index(handle) if handle in stars else 999

        for person in sorted(squad, key=known_first)[:3]:
            solo, _group = self._candidates_for_person(person)
            if image_policy is not None:
                solo = [entry for entry in solo
                        if person_photo_allowed(image_policy, entry["photo"])]
            remaining = list(solo)
            while remaining:
                reserved = self.rotation.reserve(remaining, key, 1)
                if not reserved:
                    break
                entry = reserved[0]
                remaining = [candidate for candidate in remaining
                             if candidate["id"] != entry["id"]]
                image = self._materialise(entry, key, solo=True)
                if image:
                    self.last_team_failure = (
                        f"no usable photo of {team_name} as a squad — using "
                        f"{person['handle']}, who plays for them")
                    return image
                self.rotation.release(key, [entry])
        return None

    def pool_size(self, speaker: str) -> dict:
        """How much runway a person has before photos repeat."""
        person = self.person(speaker)
        if not person:
            return {"known": False}
        solo, group = self._candidates_for_person(person)
        return {"known": True, "solo": len(solo), "group": len(group),
                "unused_solo": self.rotation.unused_count(solo, person["handle"])}
