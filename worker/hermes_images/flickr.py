"""Flickr access: one client, four accounts, rate limited and cached.

Riot run a global VALORANT esports account plus one per region. The regional
accounts carry far more of a given league's players, so a person's own region is
searched first and global is the fallback.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.flickr.com/services/rest/"

ACCOUNTS = {
    "global":   "https://www.flickr.com/photos/valorantesports/",
    "americas": "https://www.flickr.com/photos/vctamericas/",
    "emea":     "https://www.flickr.com/photos/vctemea/",
    "pacific":  "https://www.flickr.com/photos/vctpacific/",
}

# Riot's photos are All Rights Reserved. Used here with the operator's own
# permission; the licence is still read and logged per photo so nothing goes out
# on an assumption. See Result.licence.
FALLBACK_LICENCES = {
    "0": ("All Rights Reserved", ""),
    "1": ("CC BY-NC-SA 2.0", "https://creativecommons.org/licenses/by-nc-sa/2.0/"),
    "2": ("CC BY-NC 2.0", "https://creativecommons.org/licenses/by-nc/2.0/"),
    "3": ("CC BY-NC-ND 2.0", "https://creativecommons.org/licenses/by-nc-nd/2.0/"),
    "4": ("CC BY 2.0", "https://creativecommons.org/licenses/by/2.0/"),
    "5": ("CC BY-SA 2.0", "https://creativecommons.org/licenses/by-sa/2.0/"),
    "6": ("CC BY-ND 2.0", "https://creativecommons.org/licenses/by-nd/2.0/"),
    "7": ("No known copyright restrictions", "https://www.flickr.com/commons/usage/"),
    "8": ("United States Government Work", "http://www.usa.gov/copyright.shtml"),
    "9": ("CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/"),
    "10": ("Public Domain Mark 1.0", "https://creativecommons.org/publicdomain/mark/1.0/"),
}

USER_AGENT = "hermes-images/1.0 (VALORANT quote cards)"
MIN_INTERVAL = 1.0          # seconds between calls; Flickr asks for politeness
CACHE_TTL = 7 * 24 * 3600   # search results are stable enough for a week
DOWNLOAD_ATTEMPTS = 6       # a throttled bulk run needs more than one try
DOWNLOAD_BACKOFF = 3.0      # seconds, doubling per attempt (3,6,12,24,48)
# WHEN THE CDN IS REFUSING THIS MACHINE, STOP ASKING IT.
#
# 29 September: live.staticflickr.com began answering Cloud Run with CloudFront's "Request blocked"
# page while the Flickr API kept answering and the same photo served 200 from a laptop. It is the
# address that is refused, so no retry and no header helps. A 403 is not retried, so each doomed
# photo cost only a second — but the finder walks every candidate for every card, and a second each
# came to three hours and fifteen minutes on the night of the 30th, which is how the nightly job hit
# Cloud Run's task limit with no deck and no error.
#
# After this many refusals in a row the client stops trying for the rest of the process, and the
# finder falls through to Liquipedia in the time it used to spend on one photo.
CDN_BLOCK_STREAK = 5
SEARCH_ATTEMPTS = 4         # Flickr answers stat "fail" (code 201) in bursts lasting seconds
# Page size for the retry when a search answers "ok" with no photos.
SMALL_PAGE = 20
SEARCH_BACKOFF = 2.0        # seconds, doubling per attempt (2,4,8)
# The card is cropped to this height, so anything taller is downloaded and
# then discarded. Kept in step with crop.MAX_LONG_SIDE.
MAX_CARD_HEIGHT = 2400
# The smallest source that still makes a sharp card. X renders a timeline
# image around 600px tall and a tapped one around 1200, so ~1200px of source
# is already beyond what anyone sees.
#
# The exact number matters more than it looks. Riot's landscape photos offer
# "k" at 1366px and the original at 3000-5500px; a threshold of 1400 misses
# 1366 by 34 pixels and falls through to a file four times the size. 1200
# keeps every "k" while still exceeding the display resolution.
MIN_USEFUL_HEIGHT = 1200


class FlickrError(RuntimeError):
    pass


class Flickr:
    def __init__(self, api_key: str, cache_dir: Path):
        self.api_key = api_key
        self.cache_dir = Path(cache_dir)
        (self.cache_dir / "api").mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "photos").mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._last = 0.0
        self._users: dict[str, str] = {}
        # Why the most recent download failed. A caller that gets None needs
        # to know whether the photo is missing or the network refused.
        self.last_error: str = ""
        # Searches that failed every retry. A caller comparing this before and after a lookup can
        # tell "Flickr refused" from "this player has no photos" — the two are indistinguishable
        # from an empty list, and on 17 September that cost a whole night's deck.
        self.search_failures: int = 0
        # Set once the CDN has refused CDN_BLOCK_STREAK photos in a row; the text says so plainly and
        # is handed to every caller from then on, instead of a fresh "HTTP 403" per photo.
        self.cdn_blocked: str = ""
        self._refusals: int = 0

    # -- plumbing ---------------------------------------------------------
    def _wait(self) -> None:
        with self._lock:
            gap = time.monotonic() - self._last
            if gap < MIN_INTERVAL:
                time.sleep(MIN_INTERVAL - gap)
            self._last = time.monotonic()

    def _cache_path(self, method: str, params: dict) -> Path:
        import hashlib
        blob = json.dumps({"m": method, **params}, sort_keys=True)
        return self.cache_dir / "api" / (hashlib.sha256(blob.encode()).hexdigest()[:32] + ".json")

    def call(self, method: str, **params) -> dict:
        if not self.api_key:
            raise FlickrError("no Flickr API key")
        path = self._cache_path(method, params)
        if path.exists() and (time.time() - path.stat().st_mtime) < CACHE_TTL:
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                pass

        query = {"method": method, "api_key": self.api_key,
                 "format": "json", "nojsoncallback": "1", **params}
        self._wait()
        request = urllib.request.Request(f"{API}?{urllib.parse.urlencode(query)}",
                                         headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            raise FlickrError(f"HTTP {exc.code} from {method}") from exc
        except Exception as exc:  # noqa: BLE001
            raise FlickrError(f"{method} failed: {exc}") from exc
        if payload.get("stat") != "ok":
            raise FlickrError(f"{method}: {payload.get('message', 'unknown error')}")
        path.write_text(json.dumps(payload), encoding="utf-8")
        return payload

    # -- helpers ----------------------------------------------------------
    def user_id(self, account_url: str) -> str:
        if account_url not in self._users:
            self._users[account_url] = self.call("flickr.urls.lookupUser",
                                                 url=account_url)["user"]["id"]
        return self._users[account_url]

    def licences(self) -> dict[str, tuple[str, str]]:
        try:
            payload = self.call("flickr.photos.licenses.getInfo")
            return {str(i["id"]): (i.get("name", "?"), i.get("url", ""))
                    for i in payload["licenses"]["license"]}
        except FlickrError:
            return FALLBACK_LICENCES

    EXTRAS = ("license,date_taken,date_upload,owner_name,tags,description,"
              "url_o,url_k,url_h,url_l,url_c,url_m")

    def search(self, account: str, text: str, per_page: int = 40, page: int = 1,
               attempts: int = SEARCH_ATTEMPTS) -> list[dict]:
        """Photos from one account matching `text`, newest upload first.

        Retries, for the same reason `download()` does. Flickr answers stat "fail" (code 201)
        in bursts that last seconds, and a refused search returns an empty list that looks
        exactly like "this player has no photos". On 17 September a burst at 05:30 made every
        card report "no photo of johnqt found on any account" — he has hundreds — and the deck
        shipped nothing. On failure `last_error` holds the reason and `search_failures` counts
        it, so a caller can tell a refusal from an absence.
        """
        delay = SEARCH_BACKOFF
        for attempt in range(1, attempts + 1):
            try:
                payload = self.call(
                    "flickr.photos.search", user_id=self.user_id(ACCOUNTS[account]),
                    text=text, sort="date-posted-desc", per_page=str(per_page),
                    page=str(page), media="photos", extras=self.EXTRAS,
                )
            except FlickrError as exc:
                self.last_error = f"{account}/{text!r}: {exc}"
                if attempt == attempts:
                    self.search_failures += 1
                    return []
                time.sleep(delay)
                delay *= 2
                continue
            found = payload.get("photos", {}).get("photo", [])
            if found or per_page <= SMALL_PAGE:
                return found
            # An empty answer with stat "ok" is not always absence. Asking the
            # pacific account for "T1" with per_page=40 returns zero photos
            # every time, while the identical search at 20, 30 or 60 returns a
            # full page — the team's 20 cards on George's deck of 28 September
            # all read "no usable photo found for T1". One retry at a smaller
            # page settles whether the library is really empty.
            try:
                retry = self.call(
                    "flickr.photos.search", user_id=self.user_id(ACCOUNTS[account]),
                    text=text, sort="date-posted-desc", per_page=str(SMALL_PAGE),
                    page=str(page), media="photos", extras=self.EXTRAS,
                )
            except FlickrError as exc:
                self.last_error = f"{account}/{text!r}: {exc}"
                self.search_failures += 1
                return []
            return retry.get("photos", {}).get("photo", [])
        return []

    def download(self, photo: dict, dest: Path) -> Path | None:
        """Fetch the largest available size. Cached by photo id.

        Retries on transient failures. A bulk run asks for two hundred photos
        in a few minutes, and Flickr throttles that: without a retry the
        failures cluster at the end of a run and look exactly like "no photo
        exists", which is a very different problem. `last_error` keeps the
        real reason so a caller can tell the two apart.
        """
        url, label = choose_size(photo)
        if not url:
            self.last_error = f"{photo.get('id')}: no downloadable size in metadata"
            return None
        cached = self.cache_dir / "photos" / f"{photo['id']}.jpg"
        # A photo already on disk is still served: the block is on fetching, not on what we hold.
        if self.cdn_blocked and not cached.exists():
            self.last_error = self.cdn_blocked
            return None
        if not cached.exists():
            body = self._fetch_with_retry(url, photo.get("id", "?"))
            if body is None:
                return None
            cached.write_bytes(body)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(cached.read_bytes())
        return dest

    def _fetch_with_retry(self, url: str, photo_id: str,
                          attempts: int = DOWNLOAD_ATTEMPTS) -> bytes | None:
        """Bytes for a photo URL, backing off on throttling. None on failure."""
        delay = DOWNLOAD_BACKOFF
        for attempt in range(1, attempts + 1):
            self._wait()
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    body = response.read()
                    self._refusals = 0
                    return body
            except urllib.error.HTTPError as exc:
                # 429 and 5xx are worth another go; 404 is not.
                retryable = exc.code == 429 or 500 <= exc.code < 600
                self.last_error = f"{photo_id}: HTTP {exc.code}"
                if exc.code == 403:
                    self._refusals += 1
                    if self._refusals >= CDN_BLOCK_STREAK:
                        self.cdn_blocked = (
                            f"Flickr's image CDN is refusing this machine "
                            f"({self._refusals} photos in a row answered HTTP 403); "
                            f"no more photo downloads will be attempted this run"
                        )
                if not retryable or attempt == attempts:
                    return None
            except Exception as exc:  # noqa: BLE001 - timeouts, resets, DNS
                self.last_error = f"{photo_id}: {type(exc).__name__}: {exc}"
                if attempt == attempts:
                    return None
            time.sleep(delay)
            delay *= 2
        return None


def choose_size(photo: dict, min_height: int = 0) -> tuple[str, str]:
    """The SMALLEST offered size that is still big enough. (url, label).

    Riot's originals run 5–8 MB at 5000–7000px, and the card is 1714x2400 —
    so fetching the original throws away most of what it cost to download. On
    a 140-image run that is ~1 GB instead of ~80 MB, and it is what exhausted
    the rate limit: downloads began failing with HTTP 429 two thirds of the
    way through a batch.

    "Big enough" is measured against what the crop actually consumes. Riot's
    photos are landscape (~1.5) and the card is portrait 5:7, so the crop
    takes a full-height slice and discards width. The binding constraint is
    therefore the source's HEIGHT against the card's height — but the source
    only needs to match the card's WIDTH-equivalent, because a landscape
    source is never taller than it is wide:

        a source h px tall yields a crop h px tall, capped at 2400.

    A 1463px "k" image gives a 1463px-tall card: slightly under the 2400 cap
    but still well above what X displays (a timeline image renders ~600px).
    So the threshold is the display size, not the storage cap.

    Falls back to the largest available when everything is smaller — a
    slightly soft card beats no card.
    """
    if not min_height:
        min_height = MIN_USEFUL_HEIGHT

    # Smallest first, so the first adequate one wins.
    candidates = []
    for label in ("m", "c", "l", "h", "k", "o"):
        url = photo.get(f"url_{label}")
        if not url:
            continue
        try:
            height = int(photo.get(f"height_{label}") or 0)
        except (TypeError, ValueError):
            height = 0
        candidates.append((height, label, url))

    if not candidates:
        return "", ""

    candidates.sort(key=lambda c: c[0] or 10**9)
    for height, label, url in candidates:
        if height >= min_height:
            return url, label
    # Everything is smaller than the card wants: take the biggest there is.
    height, label, url = candidates[-1]
    return url, label


def uploaded_on(photo: dict) -> str:
    """Upload date as YYYY-MM-DD — what 'most recent' is sorted on."""
    import datetime
    raw = photo.get("dateupload")
    if not raw:
        return "unknown"
    try:
        return datetime.datetime.fromtimestamp(int(raw), datetime.timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return "unknown"
