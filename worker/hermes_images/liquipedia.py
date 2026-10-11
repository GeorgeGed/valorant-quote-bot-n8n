"""Photos of a person from Liquipedia, for when Riot's Flickr has none or too few.

George, 18 September: "remember you have liquipedia access, just pull one of those images if flickr backfires".
Subroza is the case that made this necessary: he retired before Riot's Flickr accounts existed, so every card
of his was dropped for having no photos, four in the 19 September deck alone.

Identity is the whole point, so a photo is only ever taken from the person's OWN page:

  1. their VALORANT page: a player infobox whose id is this handle and whose country (or second country) is the
     roster's flag. Its infobox photo, and its dark-mode photo if it has a different one.
  2. nothing else. A second photo used to come from the same person's page on another wiki (Counter-Strike,
     Overwatch) when the real names matched. The identity was sound and the PHOTO was still wrong: Subroza's
     came back as "Subroza at BLAST Pro Series Copenhagen 2019" — him, in his CS:GO career, on a VALORANT
     quote card. George, 20 September: "why are you taking them from when he played cs?". A photo of the
     right person from the wrong game is a wrong photo.

A file is also rejected when its own name places it outside VALORANT: another game's event, or a year before
VALORANT existed. Liquipedia's image library is shared across wikis, so an old photo can sit on the VALORANT
page itself.

Liquipedia's terms ask for a real User-Agent, gzip and one request every two seconds, and ask that answers are
cached. This is only asked about speakers Flickr could not cover, and every answer is cached per handle.
"""
from __future__ import annotations

import gzip
import json
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

# The era rule — is this file from the player's VALORANT career, or from the CS:GO one Liquipedia's
# shared image library also holds? — lives in identity.py with every other decision about who is in a
# photograph, alongside its JavaScript twin, valbot-n8n/code/photo-identity.js.
# Re-exported: callers and tests have always read the era rule off this module.
from .identity import (  # noqa: F401
    OTHER_GAME_EVENTS,
    VALORANT_FIRST_YEAR,
    photo_is_valorant_era,
)

USER_AGENT = "PolymarketVAL-desk/1.0 (quote deck; contact via x.com/PolymarketVAL)"
PAUSE_SECONDS = 2.1
# A successful answer is reused for a fortnight; a failed one is never kept.
CACHE_DAYS = 14
# The same table the news desk uses (valbot-n8n/code/liquipedia.js): a flag is only ever built from it.
COUNTRY_ISO = {
    "united states": "US",
    "usa": "US",
    "canada": "CA",
    "mexico": "MX",
    "brazil": "BR",
    "argentina": "AR",
    "chile": "CL",
    "colombia": "CO",
    "peru": "PE",
    "uruguay": "UY",
    "paraguay": "PY",
    "venezuela": "VE",
    "bolivia": "BO",
    "ecuador": "EC",
    "costa rica": "CR",
    "panama": "PA",
    "dominican republic": "DO",
    "united kingdom": "GB",
    "england": "GB",
    "scotland": "GB",
    "wales": "GB",
    "northern ireland": "GB",
    "ireland": "IE",
    "france": "FR",
    "germany": "DE",
    "spain": "ES",
    "portugal": "PT",
    "italy": "IT",
    "netherlands": "NL",
    "belgium": "BE",
    "luxembourg": "LU",
    "switzerland": "CH",
    "austria": "AT",
    "sweden": "SE",
    "norway": "NO",
    "denmark": "DK",
    "finland": "FI",
    "iceland": "IS",
    "poland": "PL",
    "czech republic": "CZ",
    "czechia": "CZ",
    "slovakia": "SK",
    "hungary": "HU",
    "slovenia": "SI",
    "croatia": "HR",
    "serbia": "RS",
    "bosnia and herzegovina": "BA",
    "north macedonia": "MK",
    "montenegro": "ME",
    "albania": "AL",
    "bulgaria": "BG",
    "romania": "RO",
    "greece": "GR",
    "moldova": "MD",
    "ukraine": "UA",
    "belarus": "BY",
    "russia": "RU",
    "latvia": "LV",
    "lithuania": "LT",
    "estonia": "EE",
    "georgia": "GE",
    "armenia": "AM",
    "azerbaijan": "AZ",
    "kazakhstan": "KZ",
    "uzbekistan": "UZ",
    "turkey": "TR",
    "türkiye": "TR",
    "turkiye": "TR",
    "israel": "IL",
    "saudi arabia": "SA",
    "united arab emirates": "AE",
    "qatar": "QA",
    "kuwait": "KW",
    "bahrain": "BH",
    "oman": "OM",
    "jordan": "JO",
    "lebanon": "LB",
    "iraq": "IQ",
    "iran": "IR",
    "egypt": "EG",
    "morocco": "MA",
    "tunisia": "TN",
    "algeria": "DZ",
    "libya": "LY",
    "south africa": "ZA",
    "nigeria": "NG",
    "kenya": "KE",
    "south korea": "KR",
    "korea": "KR",
    "north korea": "KP",
    "japan": "JP",
    "china": "CN",
    "taiwan": "TW",
    "hong kong": "HK",
    "macau": "MO",
    "mongolia": "MN",
    "singapore": "SG",
    "malaysia": "MY",
    "indonesia": "ID",
    "thailand": "TH",
    "philippines": "PH",
    "vietnam": "VN",
    "cambodia": "KH",
    "myanmar": "MM",
    "laos": "LA",
    "brunei": "BN",
    "india": "IN",
    "pakistan": "PK",
    "bangladesh": "BD",
    "sri lanka": "LK",
    "nepal": "NP",
    "australia": "AU",
    "new zealand": "NZ",
    "fiji": "FJ",
    "guatemala": "GT",
    "honduras": "HN",
    "el salvador": "SV",
    "nicaragua": "NI",
    "cuba": "CU",
    "jamaica": "JM",
    "trinidad and tobago": "TT",
    "puerto rico": "PR",
    "haiti": "HT",
    "belize": "BZ",
    "guyana": "GY",
    "suriname": "SR",
    "cyprus": "CY",
    "malta": "MT",
    "kosovo": "XK",
    "monaco": "MC",
    "kyrgyzstan": "KG",
    "tajikistan": "TJ",
    "turkmenistan": "TM",
    "afghanistan": "AF",
    "syria": "SY",
    "ghana": "GH",
    "senegal": "SN",
    "ivory coast": "CI",
    "cameroon": "CM",
    "uganda": "UG",
    "tanzania": "TZ",
    "zimbabwe": "ZW",
    "zambia": "ZM",
    "angola": "AO",
    "mozambique": "MZ",
    "mauritius": "MU",
    "papua new guinea": "PG",
    "maldives": "MV",
}


def flag_of(country: str) -> str:
    iso = COUNTRY_ISO.get(" ".join(str(country or "").lower().split()))
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in iso) if iso else ""


def _key(text: str) -> str:
    folded = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", folded.lower())


def _field(wikitext: str, name: str) -> str:
    match = re.search(r"\|\s*" + name + r"\s*=\s*([^\n|}]*)", wikitext)
    return match.group(1).strip() if match else ""


def read_player_page(response: dict) -> dict | None:
    """The person infobox of one page, or None when the page is missing or is not about a person."""
    pages = (response or {}).get("query", {}).get("pages", {})
    page = next(iter(pages.values()), None) if pages else None
    if not page or "missing" in page or "invalid" in page:
        return None
    slot = ((page.get("revisions") or [{}])[0].get("slots") or {}).get("main") or {}
    text = str(slot.get("*") or slot.get("content") or "")
    # Players, and the coaches, casters and creators the quote deck also covers (Coach Mini, Sideshow).
    # A team, tournament or disambiguation page has none of these.
    if not re.search(r"\{\{\s*Infobox[ _](?:player|commentator|person|coach|talent|streamer|caster)\b", text, re.I):
        return None
    ids = [_field(text, "id")] + [s.strip() for s in _field(text, "ids").split(",")]
    return {
        "page": page.get("title") or "",
        "ids": [i for i in ids if i],
        "name": _field(text, "name"),
        "countries": [c for c in (_field(text, "country"), _field(text, "country2"), _field(text, "country3")) if c],
        "files": [f for f in dict.fromkeys((_field(text, "image"), _field(text, "imagedark"))) if f],
        "twitch": _field(text, "twitch"),
    }


def is_this_person(page: dict | None, person: dict, real_name: str = "") -> bool:
    """The page is the person's own: the same handle, the same nationality, and when known the same real name."""
    if not page:
        return False
    names = {_key(n) for n in [person.get("handle", "")] + list(person.get("aliases") or []) if n}
    # The handle, or the page's own Twitch link: "Mini (British coach)" has id "mini" and twitch "coachmini",
    # the very channel the deck watches, which says more than a shared handle ever could.
    if not (names & {_key(i) for i in page["ids"]} or _key(page.get("twitch", "")) in names):
        return False
    flag = person.get("flag") or ""
    if flag and flag not in {flag_of(c) for c in page["countries"]}:
        return False
    if real_name and _key(page.get("name", "")) != _key(real_name):
        return False
    return True


class LiquipediaPhotos:
    """Up to `want` photo files of one person, each from that person's own Liquipedia page."""

    def __init__(self, cache_dir: Path, fetch=None, sleep=time.sleep):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._fetch = fetch or self._http
        self._sleep = sleep
        self._last_call = 0.0
        self.last_error = ""
        # Files turned down for being from another game or another era, so the card can say so.
        self.rejected: list[str] = []

    def _http(self, url: str) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
            if response.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return body

    def _api(self, wiki: str, **params) -> dict:
        wait = self._last_call + PAUSE_SECONDS - time.monotonic()
        if wait > 0:
            self._sleep(wait)
        self._last_call = time.monotonic()
        url = f"https://liquipedia.net/{wiki}/api.php?" + urllib.parse.urlencode({**params, "format": "json"})
        try:
            return json.loads(self._fetch(url))
        except Exception as exc:  # noqa: BLE001 - a lookup that fails is reported, never fatal
            self.last_error = f"{wiki}: {exc}"
            return {}

    def _page(self, wiki: str, title: str) -> dict | None:
        return read_player_page(self._api(
            wiki, action="query", titles=title, prop="revisions", rvprop="content",
            rvslots="main", redirects="1"))

    def photos(self, person: dict, want: int = 2) -> list[dict]:
        handle = person.get("handle", "")
        cache = self.cache_dir / f"lp-{_key(handle) or 'unknown'}.json"
        if cache.exists() and time.time() - cache.stat().st_mtime < CACHE_DAYS * 86400:
            try:
                # Filtered on the way OUT as well as in. A fortnight-old entry was written before the
                # wrong-game rule existed and still holds "Subroza at BLAST Pro Series Copenhagen 2019";
                # without this, the fix would not reach his cards until the cache expired.
                kept = [f for f in json.loads(cache.read_text())
                        if photo_is_valorant_era(f.get("file", ""))]
                if kept:
                    return kept[:want]
            except (ValueError, AttributeError):
                pass
        self.last_error = ""
        self.rejected = []

        title = person.get("liquipedia_page") or handle
        home = self._page("valorant", title)
        found: list[dict] = []
        if is_this_person(home, person):
            for f in home["files"]:
                if photo_is_valorant_era(f):
                    found.append({"file": f, "wiki": "valorant", "page": home["page"]})
                else:
                    self.rejected.append(f)

        if found:
            info = self._api("valorant", action="query", prop="imageinfo", iiprop="url|size",
                             titles="|".join("File:" + f["file"] for f in found))
            urls = {}
            for page in (info.get("query", {}).get("pages", {}) or {}).values():
                ii = (page.get("imageinfo") or [{}])[0]
                if ii.get("url"):
                    urls[_key(page.get("title", "").split(":", 1)[-1])] = ii["url"]
            for f in found:
                f["url"] = urls.get(_key(f["file"]), "")
            found = [f for f in found if f["url"]]

        # Only an answer Liquipedia actually gave is kept. On 19 September one throttled first lookup was
        # cached as "no photos", and the other three subroza cards in that deck read the cache and lost theirs.
        if not self.last_error:
            cache.write_text(json.dumps(found))
        return found[:want]

    def download(self, photo: dict, dest: Path) -> Path | None:
        """Each file is fetched once per run and reused for every card of that person.

        Four subroza cards meant eight downloads of the same two files, and a deck preview on 19 September lost
        all four cards to failed downloads while the same lookup succeeded a minute later. Liquipedia asks for
        caching, and a throttled answer gets one retry after a pause before the card is told there is no photo.
        """
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", photo.get("file") or "photo")
        cached = self.cache_dir / "files" / name
        if not cached.exists():
            body = None
            for attempt in range(2):
                wait = self._last_call + PAUSE_SECONDS - time.monotonic()
                if wait > 0:
                    self._sleep(wait)
                self._last_call = time.monotonic()
                try:
                    body = self._fetch(photo["url"])
                    break
                except Exception as exc:  # noqa: BLE001
                    self.last_error = f"download {photo.get('file')}: {exc}"
                    if attempt == 0:
                        self._sleep(10)
            if not body:
                return None
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(body)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(cached.read_bytes())
        return dest
