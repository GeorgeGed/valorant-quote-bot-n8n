"""Free-licence photographs of a named person, cropped for a card.

Wikidata says which Commons files and category belong to a person; Commons says
what each file is and who may use it. A photo is returned only when every one
of these holds, and when fewer than requested pass, fewer are returned:

* the licence is machine-readable and free: public domain, CC0, CC BY, CC BY-SA
* it is a camera photograph, by the EXIF, and nothing describes it as art,
  a poster, a statue or generated imagery. A file with no camera data, or a
  PNG, is let in only when something other than the EXIF vouches for it: it is
  Wikidata's portrait of the person, it says it is an official portrait, or it
  came from a government or parliament site. It is marked, so the card can say so.
* YuNet finds exactly one face, and the face is in focus
* the file's title or description contains the surname, and does not name a
  relative or a second person. Marine Le Pen's category holds Jean-Marie, and
  "Lammy meets Barrot" is filed under Barrot with Lammy's face on it.

There is no face recognition here. Identity rests on the Commons category
plus the caption plus there being only one face to choose from, so anyone the
roster has not pinned to a Wikidata id is refused unless the name resolves to
exactly one human. "Donald Trump" alone resolves to the president, his
grandson and a physician in Ohio.

Wikimedia allows a client with no contact details in its User-Agent 10 requests
a minute, against 200 for one that has them, and this lane sends none. So every
request is paced, a run costs a few minutes per new person, and results are
cached for a fortnight. A 429 is "could not ask", not "no photos": it raises
through to photos_for, which writes no verdict.

Flickr is the second source and goes through the same rails. Its key travels in
the query string, so nothing that could print a Flickr URL is ever logged.
"""

from __future__ import annotations

import dataclasses
import hashlib
import html
import json
import logging
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import requests
from PIL import Image

_REPO = Path(__file__).resolve().parent.parent
for _path in (str(_REPO), str(_REPO / "worker")):
    if _path not in sys.path:
        sys.path.append(_path)

from hermes_images import faces  # noqa: E402
from hermes_images.crop import EYE_LINE, TARGET_H, TARGET_W, crop_to_card  # noqa: E402

from politics.models import DATA, HERE  # noqa: E402

log = logging.getLogger("politics.photos")

WIKIDATA = "https://www.wikidata.org/w/api.php"
COMMONS = "https://commons.wikimedia.org/w/api.php"
FLICKR = "https://api.flickr.com/services/rest/"
HEADERS = {"User-Agent": "politics-desk/0.1 (research client)"}
TIMEOUT = 60
ROSTER = HERE / "config" / "roster.json"

CARD_W, CARD_H = 1000, 1400
MIN_CARD_H = 1120                # below this the card would have to be upscaled
MIN_FACE_SHARE = 0.16            # of the card's width; smaller is a venue, not a portrait
MAX_FACE_SHARE = 0.70            # larger and the crop cuts the head; good cards measured <=0.58
TIGHT_FACE_SHARE = 0.30          # how much of the card a face fills after tightening
MAX_TRIES = 16                   # downloads per person: each one costs 8 seconds
POOL = 6                         # stop looking once this many passed, then pick the best
MAX_CHILDREN = 6                 # dated subcategories to read, newest first
PAUSE = 8.0                      # seconds between Wikimedia requests: 10 a minute is the limit
BACKOFF = (30, 70, 130)          # seconds to wait out a 429; its Retry-After of 10 is optimistic
MAX_HOLD = 180                   # past this a run stops asking rather than block for ten minutes
ORIGINALS_BREAK = 600            # after the original-file host refuses, leave it alone this long
CACHE_DAYS = 14
DAY_SECONDS = 86_400
RECENT_YEARS = 8                 # older than this earns nothing for recency
SAME_PHOTO_BITS = 10             # of 64 in the dHash of the card
THUMB_WIDTHS = (960, 1280, 1920, 3840)  # the standard widths Wikimedia pre-renders

# Flickr's licence ids, only the free ones the desk may use.
FLICKR_LICENCES = {
    "4": "CC BY 2.0", "5": "CC BY-SA 2.0", "7": "No known copyright restrictions",
    "8": "United States Government Work", "9": "CC0", "10": "Public Domain Mark",
}
FLICKR_SIZES = ("h", "k", "3k", "4k", "o")  # smallest first; "o" is the original
FLICKR_PER_PAGE = 100
FLICKR_AMPLE_SIDE = 4000         # longest side that leaves a full card after a tight crop

_FREE = re.compile(r"^(pd(-[a-z0-9-]+)?|public[ -]?domain|cc0(-1\.0)?|cc-zero|cc-by(-sa)?-\d(\.\d)?(-[a-z]{2,3})?)$")

# Anything describing the image as not a photograph of the person in the flesh.
_NOT_A_PHOTO = re.compile(
    r"\b(illustrations?|drawings?|dessins?|paintings?|peintures?|painted|caricatures?|cartoons?|sketch(es)?|"
    r"croquis|murals?|fresques?|graffiti|street art|statues?|sculptures?|busts?|effig(y|ies)|wax|tussauds?|"
    r"gr[eé]vin|puppets?|masks?|masques?|posters?|affiches?|banners?|banderoles?|placards?|pancartes?|signage|"
    r"stamps?|timbres?|coins?|banknotes?|medals?|m[eé]dailles?|memes?|collages?|montages?|composites?|"
    r"infographics?|logos?|screenshots?|screen ?caps?|captures? d.?[eé]cran|video stills?|renderings?|3d models?|"
    r"digital art|artworks?|fan ?art|vectors?|ai[- ]generated|ai art|generated (by|with|using)|"
    r"g[eé]n[eé]r[eé]e? par|midjourney|dall[- ]?e|stable diffusion|flux\.?1|grok|chatgpt|imagen|firefly|"
    r"deepfakes?|impersonators?|sosies?|lookalikes?|cosplay|in art)\b",
    re.IGNORECASE)
_GENERATOR_SOFTWARE = re.compile(r"midjourney|dall|stable.?diffusion|firefly|imagen|flux|comfyui|automatic1111",
                                 re.IGNORECASE)

# When the EXIF proves nothing, these are what can stand in for it.
_OFFICIAL_PORTRAIT = ("official portrait", "portrait officiel")
_PUBLIC_HOSTS = (".gov", ".gouv.fr", ".europa.eu", ".senat.fr", ".assemblee-nationale.fr")
_URL_HOST = re.compile(r"https?://([a-z0-9.-]+)")
_BARE_HOST = re.compile(r"(?<![/\w.=&?#%-])((?:[a-z0-9-]+\.)+[a-z]{2,})(?![\w-])")

# A title with one of these is about an encounter, so the one face found may
# be the other party's.
_TWO_PEOPLE = re.compile(
    r"\b(and|et|with|avec|meets?|meeting with|rencontre|re[cç]oit|alongside|greets?|accueille|"
    r"shakes? hands|shaking hands|handshake|poign[eé]e de main|y|und|vs\.?|versus)\b", re.IGNORECASE)

# Softer, for descriptions, where "and" and "with" are everywhere.
_ENCOUNTER = re.compile(r"\b(meets?|rencontre|re[cç]oit|alongside|greets?|accueille|shakes? hands|shaking hands|"
                        r"handshake|poign[eé]e de main|poses? with)\b", re.IGNORECASE)

# Words that may stand in front of a surname without being someone else's name.
_NOT_A_FORENAME = frozenset("""
president presidente vice senator sen rep representative congressman congresswoman governor gov mayor maire
secretary minister ministre premier prime chancellor ambassador ambassadeur candidate candidat candidate
former ancien ancienne mr ms m mme madame monsieur dr prof professor general gen lord sir dame deputy depute
deputee leader chief speaker host journalist journaliste author auteur commentator
official officiel portrait portraits photo image picture file foto the of at from to for in by on a an
de du des le la les l d par pour sur au aux en a dans
meeting visit rally speech interview talk remarks conference press debate campaign congress summit
jan feb mar apr may jun jul aug sep sept oct nov dec january february march april june july august
september october november december janvier fevrier mars avril mai juin juillet aout septembre octobre
novembre decembre
""".split())
_PARTICLES = frozenset("de du des d van von der den di da dos das bin ibn al el del".split())
_DETERMINERS = frozenset("le la".split())


class Throttled(RuntimeError):
    """Wikimedia would not answer. Says nothing about whether photos exist."""


_last_call = 0.0
_originals_refused_at = float("-inf")


def _pace() -> None:
    global _last_call
    wait = _last_call + PAUSE - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_call = time.monotonic()


def _fetch(url: str, params: dict | None = None, patience: tuple = BACKOFF) -> requests.Response:
    for wait in (*patience, None):
        _pace()
        resp = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
        if resp.status_code != 429 and resp.status_code < 500:
            return resp
        if wait is None:
            raise Throttled(f"{resp.status_code} from {url.split('/')[2]}")
        hold = max(float(resp.headers.get("Retry-After") or 0), wait)
        if hold > MAX_HOLD:
            raise Throttled(f"{url.split('/')[2]} asked for {hold:.0f}s")
        log.info("wikimedia said %s, waiting %ss", resp.status_code, hold)
        time.sleep(hold)
    raise Throttled(url)


def _api(url: str, **params) -> dict:
    params.update(format="json", formatversion=2)
    resp = _fetch(url, params)
    resp.raise_for_status()
    return resp.json()


# ---- names -------------------------------------------------------------------

def _fold(text: str) -> str:
    """Lower case, no accents, every run of punctuation a single space."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def surname_of(name: str) -> str:
    """The part of a name a caption will use.

    "Le Pen" and "Le Maire" keep their article, since "Maire" alone means mayor.
    "de Villepin" drops its particle, since captions do.
    """
    words = _fold(name).split()
    if not words:
        return ""
    if len(words) >= 3 and words[-2] in _DETERMINERS:
        return " ".join(words[-2:])
    if len(words) >= 3 and "-" in name.split()[-1]:
        return words[-1] if words[-2] in _PARTICLES else " ".join(words[-2:])
    return words[-1]


def _contains(text: str, phrase: str) -> bool:
    return bool(phrase) and f" {phrase} " in f" {_fold(text)} "


def _roster() -> list[dict]:
    try:
        return json.loads(ROSTER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _person(name: str) -> dict | None:
    wanted = _fold(name)
    for entry in _roster():
        if wanted in {_fold(entry.get("name", "")), *(_fold(a) for a in entry.get("aliases", []))}:
            return entry
    return None


def _own_words(name: str, person: dict | None) -> set[str]:
    spellings = [name] + ([person.get("name", "")] + list(person.get("aliases", [])) if person else [])
    return {w for s in spellings for w in _fold(s).split()}


def _qid(name: str, person: dict | None) -> str:
    """The one Wikidata human this name means, or "" when that cannot be proven."""
    if person and person.get("wikidata"):
        return person["wikidata"]
    found = _api(WIKIDATA, action="wbsearchentities", search=name, language="en", limit=10, type="item").get("search") or []
    ids = [r["id"] for r in found]
    if not ids:
        return ""
    entities = _api(WIKIDATA, action="wbgetentities", ids="|".join(ids), props="labels|aliases|claims",
                    languages="en|fr").get("entities", {})
    wanted = _fold(name)
    humans = []
    for qid, entity in entities.items():
        kinds = [(c["mainsnak"].get("datavalue") or {}).get("value", {}).get("id")
                 for c in entity.get("claims", {}).get("P31", [])]
        labels = [v["value"] for v in entity.get("labels", {}).values()]
        labels += [a["value"] for group in entity.get("aliases", {}).values() for a in group]
        if "Q5" in kinds and wanted in {_fold(label) for label in labels}:
            humans.append(qid)
    return humans[0] if len(humans) == 1 else ""


# ---- what the file says about itself -----------------------------------------

def _plain(value) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(str(value or "")))
    return re.sub(r"\s+", " ", text).strip()


def _ext(info: dict, key: str) -> str:
    return _plain((info.get("extmetadata") or {}).get(key, {}).get("value"))


def _common(info: dict) -> dict:
    return {m.get("name"): m.get("value") for m in info.get("commonmetadata") or []}


def licence_of(info: dict) -> str:
    """The short licence name when the file's machine-readable licence is free, else ""."""
    code = _ext(info, "License").lower()
    short = _ext(info, "LicenseShortName")
    if not code or not _FREE.match(code):
        return ""
    if code.startswith("pd") or code.startswith("public"):
        return "Public domain" if _ext(info, "Copyrighted").lower() == "false" else ""
    if code.startswith("cc0") or code == "cc-zero":
        return "CC0"
    return short if "creativecommons.org" in _ext(info, "LicenseUrl").lower() and short else ""


def credit_of(info: dict, licence: str) -> str:
    """A line naming the author and licence, or "" when the author is unknown.

    CC BY and CC BY-SA are only usable with attribution, so no author means no photo.
    """
    author = _ext(info, "Artist") or _ext(info, "Credit")
    author = re.sub(r"\s*\(?\b(own work|travail personnel|talk|contribs)\b\)?", "", author, flags=re.IGNORECASE).strip(" ,;.-")
    if not author:
        return "" if licence.startswith("CC BY") else f"Wikimedia Commons, {licence}"
    return f"{author[:160].rstrip()} / {licence} / Wikimedia Commons"


def public_source(info: dict) -> str:
    """The government or parliament host this file names as its source, or "".

    Read from the raw field, because the link is in the markup. Only a host
    counts: a URL elsewhere that merely mentions senat.fr proves nothing.
    """
    raw = html.unescape(str((info.get("extmetadata") or {}).get("Credit", {}).get("value") or "")).lower()
    hosts = _URL_HOST.findall(raw) + _BARE_HOST.findall(raw)
    for host in hosts:
        dotted = "." + host.strip(".")
        if any(dotted.endswith(suffix) for suffix in _PUBLIC_HOSTS):
            return host.strip(".")
    return ""


def vouched_for(page: dict, title: str, info: dict) -> str:
    """What makes this file trustworthy with no camera data, or "" when nothing does."""
    if page.get("wikidata_portrait"):
        return "Wikidata's portrait of this person"
    words = _fold(" ".join((title, _ext(info, "ImageDescription"), _ext(info, "ObjectName"))))
    if any(f" {phrase} " in f" {words} " for phrase in _OFFICIAL_PORTRAIT):
        return "captioned as an official portrait"
    host = public_source(info)
    return f"source is {host}" if host else ""


def has_camera(info: dict) -> bool:
    exif = _common(info)
    return bool(exif.get("Make") or exif.get("Model"))


def not_a_photo(title: str, info: dict, vouched: bool = False) -> str:
    """Why this is not a camera photograph of a person, or "" when it is.

    vouched admits a PNG and a file with no camera data. It waves through nothing
    else: a painted official portrait or an image generator's output stays out.
    """
    if info.get("mime") != "image/jpeg" and not (vouched and info.get("mime") == "image/png"):
        return "not a jpeg"
    words = " ".join((title, _ext(info, "ImageDescription"), _ext(info, "ObjectName"), _ext(info, "Categories")))
    hit = _NOT_A_PHOTO.search(words.replace("_", " "))
    if hit:
        return f"described as {hit.group(0).lower()}"
    exif = _common(info)
    if _GENERATOR_SOFTWARE.search(str(exif.get("Software") or "")):
        return "made by an image generator"
    if not vouched and not has_camera(info):
        return "no camera in the exif"
    return ""


def wrong_person(name: str, person: dict | None, title: str, description: str) -> str:
    """Why the caption is not about this person alone, or "" when it is."""
    surname = surname_of(name)
    if not (_contains(title, surname) or _contains(description, surname)):
        return "surname not in title or description"
    if _TWO_PEOPLE.search(re.sub(r"^File:", "", title).replace("_", " ")):
        return "title describes more than one person"
    if not _contains(title, surname) and _ENCOUNTER.search(description.split(". ")[0]):
        return "description describes more than one person"
    own = _own_words(name, person)
    for text in (title, description):
        plain = "".join(c for c in unicodedata.normalize("NFKD", text.replace("_", " ")) if not unicodedata.combining(c))
        pattern = r"([A-Z][\w'-]*)\.?\s+(?:[A-Z]\.\s+)?" + r"[\s-]+".join(re.escape(w) for w in surname.split()) + r"\b"
        for match in re.finditer(pattern, plain, re.IGNORECASE):
            if not match.group(1)[0].isupper():
                continue
            parts = _fold(match.group(1)).split()
            if all(p in own or p in _NOT_A_FORENAME or p in surname.split() for p in parts):
                continue
            return f"names {match.group(1)} {surname}"
        if re.search(r"[\s-]+".join(re.escape(w) for w in surname.split()) + r"\s+(jr|sr|junior|fils|iii)\b", plain, re.IGNORECASE):
            return "names a son"
    return ""


def _when(info: dict) -> str:
    """The date a photo was taken, YYYY-MM-DD as far as is known, "" when it is not."""
    for raw in (_ext(info, "DateTimeOriginal"), str(_common(info).get("DateTimeOriginal") or "")):
        match = re.search(r"\b((?:19|20)\d\d)(?:[-:/](\d\d)(?:[-:/](\d\d))?)?", raw)
        if match:
            return "-".join(p for p in match.groups() if p)
    return ""


def _year(date: str) -> int:
    return int(date[:4]) if date[:4].isdigit() else 0


# ---- Commons -----------------------------------------------------------------

_IINFO = {
    "prop": "imageinfo",
    "iiprop": "url|size|mime|sha1|timestamp|extmetadata|commonmetadata",
    "iiurlwidth": 1920,
    "iiextmetadatafilter": "License|LicenseShortName|LicenseUrl|Copyrighted|Artist|Credit|ImageDescription|"
                           "ObjectName|Categories|DateTimeOriginal",
    "iiextmetadatalanguage": "en",
}


def _pages(rounds: int = 3, **query) -> list[dict]:
    out: list[dict] = []
    token: dict = {}
    for _ in range(rounds):
        data = _api(COMMONS, action="query", **_IINFO, **query, **token)
        out.extend((data.get("query") or {}).get("pages") or [])
        token = data.get("continue") or {}
        if not token:
            break
    return out


def _subcategories(parent: str) -> list[str]:
    data = _api(COMMONS, action="query", list="categorymembers", cmtitle=parent, cmtype="subcat", cmlimit=500)
    return [m["title"] for m in (data.get("query") or {}).get("categorymembers") or []]


_MONTHS = {m: i for i, m in enumerate(
    "January February March April May June July August September October November December".split(), 1)}


def dated_subcategories(category: str, surname: str) -> list[str]:
    """The children of a category that hold recent photos of this person alone, newest first.

    Trump's own category is protest banners; his photos sit under
    "Donald Trump in 2026" and "Donald Trump in October 2026". "Donald Trump in
    art" and "Mark Rutte and Donald Trump in 2026" must not come along.
    """
    this_year = datetime.now(timezone.utc).year
    years = {y for y in range(this_year - 2, this_year + 1)}
    wanted = re.compile(rf"^Category:{re.escape(category)} in (?:([A-Z][a-z]+) )?(\d{{4}})$")
    top = _subcategories(f"Category:{category}")
    portraits = [t for t in top if "portrait" in t.lower() and _contains(t, surname) and " and " not in t]
    dated: list[tuple[int, int, str]] = []
    pending: list[str] = []
    for title in top:
        match = wanted.match(title)
        if match and int(match.group(2)) in years:
            pending.append(title)
    pending.sort(reverse=True)
    for parent in pending:
        dated.append((int(wanted.match(parent).group(2)), 0, parent))
        for title in _subcategories(parent):
            match = wanted.match(title)
            if match and match.group(1) in _MONTHS and int(match.group(2)) in years:
                dated.append((int(match.group(2)), _MONTHS[match.group(1)], title))
    dated.sort(reverse=True)
    return portraits + [title for _, _, title in dated]


def candidates(qid: str, surname: str) -> list[dict]:
    """Every file Wikidata and Commons attach to this person, newest categories first."""
    entity = _api(WIKIDATA, action="wbgetentities", ids=qid, props="claims").get("entities", {}).get(qid, {})
    claims = entity.get("claims", {})
    portraits = [c["mainsnak"]["datavalue"]["value"] for c in claims.get("P18", []) if c["mainsnak"].get("datavalue")]
    categories = [c["mainsnak"]["datavalue"]["value"] for c in claims.get("P373", []) if c["mainsnak"].get("datavalue")]

    pages: dict[str, dict] = {}
    if portraits:
        for page in _pages(titles="|".join(f"File:{p}" for p in portraits[:10])):
            page["wikidata_portrait"] = True
            pages[page["title"]] = page
    for category in categories[:1]:
        for page in _pages(generator="categorymembers", gcmtitle=f"Category:{category}", gcmtype="file", gcmlimit=200):
            pages.setdefault(page["title"], page)
        for child in dated_subcategories(category, surname)[:MAX_CHILDREN]:
            for page in _pages(rounds=1, generator="categorymembers", gcmtitle=child, gcmtype="file", gcmlimit=100):
                pages.setdefault(page["title"], page)
    return [p for p in pages.values() if p.get("imageinfo")]


def admit(page: dict, name: str, person: dict | None) -> dict | str:
    """A candidate record when the metadata rails pass, or the reason they did not."""
    title = page["title"]
    info = page["imageinfo"][0]
    licence = licence_of(info)
    if not licence:
        return f"licence not free: {_ext(info, 'License') or 'none stated'}"
    credit = credit_of(info, licence)
    if not credit:
        return "no author to credit"
    vouched = vouched_for(page, title, info)
    why = not_a_photo(title, info, vouched=bool(vouched))
    if why:
        return why
    why = wrong_person(name, person, title, _ext(info, "ImageDescription"))
    if why:
        return why
    return {
        "title": title,
        "sha1": info.get("sha1") or hashlib.sha1(title.encode()).hexdigest(),
        "url": info.get("url"),
        "thumb": info.get("thumburl") or "",
        "width": int(info.get("width") or 0),
        "height": int(info.get("height") or 0),
        "date": _when(info),
        "licence": licence,
        "credit": credit,
        "source": info.get("descriptionurl") or "",
        "portrait": bool(page.get("wikidata_portrait")),
        "no_camera": not has_camera(info),
        "vouched": vouched,
    }


def _big_enough(record: dict) -> bool:
    width, height = record["width"], record["height"]
    return min(height, width * TARGET_H / TARGET_W) >= MIN_CARD_H


def _thumbnail_url(record: dict, step: int) -> str:
    """A standard-width rendition, or "" when the file's URL is not one Wikimedia can resize."""
    if re.search(r"/\d+px-", record["thumb"]):
        return re.sub(r"/\d+px-", f"/{step}px-", record["thumb"], count=1)
    match = re.match(r"https://upload\.wikimedia\.org/(wikipedia/commons)/([0-9a-f]/[0-9a-f]{2})/([^?]+)", record["url"])
    if not match:
        return ""
    root, shard, name = match.groups()
    return f"https://thumb.wikimedia.org/{root}/thumb/{shard}/{name}/{step}px-{name}"


def _download_url(record: dict) -> str:
    """The smallest thumbnail that still yields a full-size card.

    The original-file host refuses this client long after the thumbnail host
    has stopped minding, so an original is only ever the last resort.
    """
    width, height = record["width"], record["height"]
    needed = round(CARD_H * width / height) if width >= height * TARGET_W / TARGET_H else CARD_W
    usable = [step for step in THUMB_WIDTHS if step < width]
    step = next((s for s in usable if s >= needed), usable[-1] if usable else 0)
    if step and min(step * height / width, step * TARGET_H / TARGET_W) >= MIN_CARD_H:
        return _thumbnail_url(record, step) or record["url"]
    return record["url"]


def _download(record: dict, dest: Path) -> bool:
    """Fetch one file. False means this one is unavailable, and the search moves on."""
    global _originals_refused_at
    if dest.exists() and dest.stat().st_size:
        return True
    if record.get("origin") == "flickr":
        return _download_flickr(record, dest)
    url = _download_url(record)
    original = url == record["url"]
    if original and time.monotonic() - _originals_refused_at < ORIGINALS_BREAK:
        return False
    try:
        resp = _fetch(url, patience=() if original else BACKOFF)
    except Throttled:
        if not original:
            raise
        # The original-file host holds a grudge for many minutes. Waiting cost
        # four minutes a file; a thumbnail of some other photo costs eight seconds.
        _originals_refused_at = time.monotonic()
        return False
    if resp.status_code != 200 or "image" not in resp.headers.get("Content-Type", ""):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(resp.content)
    return True


def _download_flickr(record: dict, dest: Path) -> bool:
    """Flickr's image host has no Wikimedia-style throttle, so no pacing. Not from Google addresses."""
    try:
        resp = requests.get(record["url"], headers=HEADERS, timeout=TIMEOUT)
    except requests.RequestException as exc:
        log.info("flickr image would not download (%s)", type(exc).__name__)
        return False
    if resp.status_code != 200 or "image" not in resp.headers.get("Content-Type", ""):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(resp.content)
    return True


# ---- what is actually in the frame -------------------------------------------

def _landmarks(path: Path):
    """YuNet's five landmarks on the frame's largest face, in faces.detect's scale."""
    detector = faces._load()
    if detector is None:
        return None
    import cv2  # noqa: PLC0415 - optional, as in faces.py

    image = cv2.imread(str(path))
    if image is None:
        return None
    height, width = image.shape[:2]
    scale = min(1.0, faces.MAX_SIDE / max(height, width))
    if scale < 1.0:
        image = cv2.resize(image, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
    detector.setInputSize((image.shape[1], image.shape[0]))
    _, found = detector.detect(image)
    if found is None or not len(found):
        return None
    row = max(found, key=lambda r: float(r[2]) * float(r[3]))
    return image, row


def expression(path: Path) -> tuple[float, bool] | None:
    """(mouth contrast, facing the camera). A low contrast is a closed mouth.

    An open mouth shows teeth and shadow, so a tight box around the lips swings
    in brightness; closed lips do not. The metric finds closed mouths, not
    neutral ones, which is why it only ranks.
    """
    seen = _landmarks(path)
    if seen is None:
        return None
    import cv2  # noqa: PLC0415

    image, row = seen
    eye_a, eye_b = float(row[4]), float(row[6])
    nose = float(row[8])
    span = abs(eye_a - eye_b)
    frontal = span > 0 and 0.2 <= (nose - min(eye_a, eye_b)) / span <= 0.8
    x_a, y_a, x_b, y_b = (float(v) for v in row[10:14])
    wide = abs(x_a - x_b)
    if wide <= 0:
        return None
    middle = (y_a + y_b) / 2
    top, bottom = int(middle - wide * 0.35), int(middle + wide * 0.35)
    left, right = int(min(x_a, x_b)), int(max(x_a, x_b))
    patch = image[max(0, top):bottom, max(0, left):right]
    if patch.size == 0:
        return None
    grey = cv2.resize(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY), (48, 24), interpolation=cv2.INTER_AREA)
    return float(grey.std()), frontal


def _tighten(raw: Path, face, dest: Path):
    """Cut a loose frame down to one card around the face. Returns (face, card width)."""
    with Image.open(raw) as image:
        image = image.convert("RGB")
        width, height = image.size
        card_h = max(MIN_CARD_H, round(face.w / TIGHT_FACE_SHARE * TARGET_H / TARGET_W))
        card_w = round(card_h * TARGET_W / TARGET_H)
        if card_w >= min(width, round(height * TARGET_W / TARGET_H)):
            return None
        # The same placement crop_to_card makes, so it has nothing left to move.
        left = max(0, min(round(face.centre_x - card_w / 2), width - card_w))
        top = max(0, min(round(face.eyes_y - card_h * EYE_LINE), height - card_h))
        image.crop((left, top, left + card_w, top + card_h)).save(dest, "JPEG", quality=95)
    return dataclasses.replace(face, x=face.x - left, y=face.y - top, eyes_y=face.eyes_y - top), card_w


def _dhash(path: Path) -> int:
    with Image.open(path) as image:
        small = image.convert("L").resize((9, 8), Image.BILINEAR)
    px = small.tobytes()
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = bits << 1 | (px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def _hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _stem(title: str) -> str:
    """A file's name with the marks of being a re-cut of another file removed."""
    name = re.sub(r"^File:|\.[A-Za-z]+$", "", title)
    return _fold(re.sub(r"\((cropped|crop|recadr[eé]e?|\d+x\d+)\)|-cr\d*\b|_crop\b", " ", name, flags=re.IGNORECASE))


def _make_card(raw: Path, face, dest: Path) -> tuple[int, int] | None:
    with Image.open(raw) as image:
        width, height = image.size
    crop_w = min(width, round(height * TARGET_W / TARGET_H))
    source, framed, scratch = raw, face, dest.with_suffix(".src.jpg")
    try:
        if face.w / crop_w < TIGHT_FACE_SHARE * 0.8:
            tightened = _tighten(raw, face, scratch)
            if tightened is not None:
                source, (framed, crop_w) = scratch, tightened
        if framed.w / crop_w < MIN_FACE_SHARE:
            return None
        crop_to_card(source, dest, face=framed)
    finally:
        scratch.unlink(missing_ok=True)
    with Image.open(dest) as card:
        if card.height < MIN_CARD_H:
            dest.unlink(missing_ok=True)
            return None
        if card.height > CARD_H:
            card = card.convert("RGB").resize((CARD_W, CARD_H), Image.LANCZOS)
            card.save(dest, "JPEG", quality=90, optimize=True)
        return card.size


def inspect(record: dict, home: Path) -> dict | str:
    """Download one candidate and apply the frame rails. Returns it scored, or why not."""
    stem = record["sha1"][:16]
    raw = home / "raw" / f"{stem}.jpg"
    if not _download(record, raw):
        return "download refused"
    seen = faces.detect(raw)
    if seen is None:
        raise RuntimeError("face detector unavailable, refusing to crop blind")
    if len(seen) != 1:
        return f"{len(seen)} faces in frame"
    if faces.faceless(seen):
        return "the face is out of focus"
    face = seen[0]
    with Image.open(raw) as image:
        full_crop_w = min(image.width, round(image.height * TARGET_W / TARGET_H))
    if face.w / full_crop_w > MAX_FACE_SHARE:
        return "the face overflows the card"
    look = expression(raw)
    if look is None:
        return "no landmarks on the face"
    mouth, frontal = look
    if not frontal:
        return "head turned away"
    card = home / "card" / f"{stem}.jpg"
    if not card.exists() or not card.stat().st_size:
        card.parent.mkdir(parents=True, exist_ok=True)
        if _make_card(raw, face, card) is None:
            return "too small once framed"
    with Image.open(card) as image:
        card_w, card_h = image.size
    return {**record, "card": str(card), "card_w": card_w, "card_h": card_h, "mouth": mouth,
            "sharp": face.sharpness, "dhash": _dhash(card)}


# ---- choosing ----------------------------------------------------------------

def _percentile(values: list[float]) -> list[float]:
    """Each value's rank among its peers, 0 to 1. Scale-free across cameras."""
    order = sorted(range(len(values)), key=values.__getitem__)
    out = [0.0] * len(values)
    for rank, index in enumerate(order):
        out[index] = rank / max(1, len(values) - 1)
    return out


def rank(passed: list[dict], this_year: int | None = None) -> list[dict]:
    """Best card first: recent, sharp and closed-mouthed, in that order of pull."""
    this_year = this_year or datetime.now(timezone.utc).year
    sharp = _percentile([p["sharp"] for p in passed])
    calm = _percentile([-p["mouth"] for p in passed])
    scored = []
    for index, item in enumerate(passed):
        years = this_year - _year(item["date"]) if item["date"] else RECENT_YEARS
        recency = max(0.0, 1 - years / RECENT_YEARS)
        scored.append((0.55 * recency + 0.15 * sharp[index] + 0.30 * calm[index], index))
    return [passed[i] for _, i in sorted(scored, reverse=True)]


def distinct(ordered: list[dict], n: int) -> list[dict]:
    """The first n that are genuinely different photographs of different moments."""
    chosen: list[dict] = []
    for item in ordered:
        if len(chosen) == n:
            break
        clash = any(
            item["sha1"] == other["sha1"]
            or _stem(item["title"]) == _stem(other["title"])
            or _hamming(item["dhash"], other["dhash"]) <= SAME_PHOTO_BITS
            or (len(item["date"]) == 10 and item["date"] == other["date"])
            for other in chosen
        )
        if not clash:
            chosen.append(item)
    return chosen


def _public(item: dict) -> dict:
    path = Path(item["card"])
    public = {"path": str(path), "bytes": path.stat().st_size, "licence": item["licence"], "credit": item["credit"],
              "source": item["source"], "width": item["card_w"], "height": item["card_h"]}
    if item.get("no_camera"):
        public["no_camera"] = True
    return public


def _home(name: str, person: dict | None) -> Path:
    key = _fold(person["name"] if person else name).replace(" ", "-") or "unnamed"
    return DATA / "photos" / key


def _read_cache(home: Path, n: int, file: str = "chosen.json", rules: int | None = None) -> list[dict] | None:
    try:
        cached = json.loads((home / file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if rules is not None and cached.get("rules") != rules:
        return None
    fresh = time.time() - float(cached.get("at", 0)) < CACHE_DAYS * DAY_SECONDS
    items = cached.get("items") or []
    if not fresh or not all(Path(i["card"]).exists() for i in items):
        return None
    # A short list only stands in for a longer request when it was a full search.
    if len(items) < n and int(cached.get("asked", 0)) < n:
        return None
    return [_public(i) for i in items[:n]]


def _look_through(records: list[dict], home: Path, n: int, passed: list[dict], reasons: dict[str, int]) -> None:
    """Apply the frame rails to the best-ordered candidates, stopping once there is plenty."""
    for record in records[:MAX_TRIES]:
        result = inspect(record, home)
        if isinstance(result, str):
            reasons[result] = reasons.get(result, 0) + 1
            continue
        passed.append(result)
        if len(passed) >= max(POOL, n * 3):
            break


def photos_for(name: str, n: int = 2) -> list[dict]:
    """Up to n verified 5:7 photos of this person. Fewer when fewer pass; never padded."""
    if n <= 0:
        return []
    person = _person(name)
    if person is not None and person.get("byline") is False:
        log.info("%s is not someone the desk bylines", name)
        return []
    home = _home(name, person)
    cached = _read_cache(home, n)
    if cached is not None:
        return cached
    if not faces.available():
        log.warning("face detector unavailable, refusing photos for %s", name)
        return []
    display = person["name"] if person else name
    records: list[dict] = []
    passed: list[dict] = []
    reasons: dict[str, int] = {}
    qid = ""
    complete = False
    try:
        qid = _qid(display, person)
        if not qid:
            log.info("cannot pin %s to one person, refusing", name)
            return []
        surname = surname_of(display)
        for page in candidates(qid, surname):
            result = admit(page, display, person)
            if isinstance(result, str):
                reasons[result] = reasons.get(result, 0) + 1
            elif _big_enough(result):
                records.append(result)
            else:
                reasons["too small"] = reasons.get("too small", 0) + 1
        # Wikidata's own portrait first, then files named for the person, newest first.
        records.sort(key=lambda r: (r["portrait"], _contains(r["title"], surname), r["date"]), reverse=True)
        _look_through(records, home, n, passed, reasons)
        complete = True
    except (Throttled, requests.RequestException, ValueError) as exc:
        # "Could not ask" is not "no photos". What already passed is still good,
        # but it is not a finding about this person, so nothing is remembered.
        log.warning("could not finish looking for %s (%s); no verdict recorded", name, exc)
    chosen = distinct(rank(passed), n) if passed else []
    if complete:
        home.mkdir(parents=True, exist_ok=True)
        (home / "chosen.json").write_text(json.dumps({
            "name": display, "qid": qid, "at": time.time(), "asked": n, "items": chosen,
            "considered": len(records), "passed": len(passed), "reasons": reasons,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    return [_public(i) for i in chosen]


# ---- Flickr ------------------------------------------------------------------

def _flickr_search(text: str, key: str) -> list[dict]:
    """One page of free-licence photographs for this text, most relevant first.

    The key is in the query string, and a requests exception prints the URL, so
    only the exception's type ever leaves this function.
    """
    params = {
        "method": "flickr.photos.search", "api_key": key, "text": text, "license": ",".join(FLICKR_LICENCES),
        "sort": "relevance", "media": "photos", "content_type": 1, "safe_search": 1, "per_page": FLICKR_PER_PAGE,
        "format": "json", "nojsoncallback": 1,
        "extras": "license,owner_name,description,date_taken,tags," + ",".join(f"url_{s}" for s in FLICKR_SIZES),
    }
    try:
        resp = requests.get(FLICKR, params=params, headers=HEADERS, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise Throttled(f"flickr: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise Throttled(f"flickr said {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        raise Throttled("flickr sent something that is not json") from None
    if data.get("stat") != "ok":
        raise Throttled(f"flickr error {data.get('code')}")
    return (data.get("photos") or {}).get("photo") or []


def _flickr_rendition(photo: dict) -> tuple[str, int, int] | None:
    """A size with pixels to spare, or the largest that can make a card at all.

    A card is cut tightly around the face, so most of a frame is thrown away: a
    2048-wide rendition that "fits" a card came out at 800x1120 once tightened.
    """
    sizes = []
    for suffix in FLICKR_SIZES:
        url, width, height = photo.get(f"url_{suffix}"), photo.get(f"width_{suffix}"), photo.get(f"height_{suffix}")
        if not url:
            continue
        try:
            sizes.append((str(url), int(width), int(height)))
        except (TypeError, ValueError):
            continue
    fits = sorted((s for s in sizes if min(s[2], s[1] * TARGET_H / TARGET_W) >= MIN_CARD_H), key=lambda s: max(s[1], s[2]))
    ample = [s for s in fits if max(s[1], s[2]) >= FLICKR_AMPLE_SIDE]
    return ample[0] if ample else (fits[-1] if fits else None)


# Bumped whenever admit_flickr refuses more than it did: a flickr.json written
# under an older rule is a verdict that rule made, so it is not reused.
FLICKR_RULES = 2


def full_name_in(name: str, person: dict | None, *texts: str) -> bool:
    """Whether a text names this person in full, or by a roster alias, as one phrase.

    Commons files come from the person's own Wikidata portrait and category, so a
    surname there is enough. A Flickr search is free text: measured 10 November,
    "Nate Silver" brought back a biologist called Nate Loecker holding a silver
    carp, which the surname rule admitted, and it reached a card.
    """
    spellings = [name] + ([person.get("name", "")] + list(person.get("aliases") or []) if person else [])
    phrases = {_fold(s) for s in spellings if len(_fold(s).split()) >= 2}
    return any(_contains(text, phrase) for text in texts for phrase in phrases)


def admit_flickr(photo: dict, name: str, person: dict | None) -> dict | str:
    """A candidate record from one Flickr search row, or the reason it is refused."""
    licence = FLICKR_LICENCES.get(str(photo.get("license")))
    if not licence:
        return "licence not free"
    author = _plain(photo.get("ownername"))
    if not author and licence.startswith("CC BY"):
        return "no author to credit"
    title = _plain(photo.get("title"))
    description = _plain((photo.get("description") or {}).get("_content"))
    hit = _NOT_A_PHOTO.search(" ".join((title, description, str(photo.get("tags") or ""))))
    if hit:
        return f"described as {hit.group(0).lower()}"
    why = wrong_person(name, person, title, description)
    if why:
        return why
    if not full_name_in(name, person, title, description):
        return "full name not in title or description"
    rendition = _flickr_rendition(photo)
    if rendition is None:
        return "too small"
    url, width, height = rendition
    identifier = str(photo.get("id"))
    taken = "" if str(photo.get("datetakenunknown")) == "1" else str(photo.get("datetaken") or "")[:10]
    credit = f"{author[:160].rstrip()} / {licence} / Flickr" if author else f"Flickr, {licence}"
    return {
        # Flickr titles repeat, and distinct() reads the title as the file's name.
        "title": f"File:flickr {identifier} {title}",
        "sha1": hashlib.sha1(f"flickr:{identifier}".encode()).hexdigest(),
        "url": url,
        "thumb": "",
        "width": width,
        "height": height,
        "date": taken if re.fullmatch(r"\d{4}-\d\d-\d\d", taken) else "",
        "licence": licence,
        "credit": credit,
        "source": f"https://www.flickr.com/photos/{photo.get('owner')}/{identifier}",
        "portrait": False,
        "no_camera": False,
        "vouched": "",
        "origin": "flickr",
    }


def flickr_for(name: str, n: int = 8) -> list[dict]:
    """Up to n verified 5:7 photos from Flickr. Fewer when fewer pass; never padded."""
    if n <= 0:
        return []
    person = _person(name)
    if person is not None and person.get("byline") is False:
        return []
    home = _home(name, person)
    cached = _read_cache(home, n, "flickr.json", rules=FLICKR_RULES)
    if cached is not None:
        return cached
    key = os.environ.get("FLICKR_API_KEY", "").strip()
    if not key:
        log.info("no flickr key in the environment, skipping flickr for %s", name)
        return []
    if not faces.available():
        return []
    display = person["name"] if person else name
    try:
        qid = _qid(display, person)
        if not qid:
            log.info("cannot pin %s to one person, refusing flickr", name)
            return []
        found = _flickr_search(display, key)
    except (Throttled, requests.RequestException, ValueError) as exc:
        log.warning("could not ask flickr about %s (%s); no verdict recorded", name, type(exc).__name__)
        return []
    surname = surname_of(display)
    records: list[dict] = []
    passed: list[dict] = []
    reasons: dict[str, int] = {}
    for photo in found:
        result = admit_flickr(photo, display, person)
        if isinstance(result, str):
            reasons[result] = reasons.get(result, 0) + 1
        else:
            records.append(result)
    records.sort(key=lambda r: (_contains(r["title"], surname), r["date"]), reverse=True)
    _look_through(records, home, n, passed, reasons)
    chosen = distinct(rank(passed), n) if passed else []
    home.mkdir(parents=True, exist_ok=True)
    (home / "flickr.json").write_text(json.dumps({
        "name": display, "qid": qid, "rules": FLICKR_RULES, "at": time.time(), "asked": n, "items": chosen,
        "considered": len(records), "passed": len(passed), "reasons": reasons,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return [_public(i) for i in chosen]
