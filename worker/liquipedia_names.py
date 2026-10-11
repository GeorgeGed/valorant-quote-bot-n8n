"""Canonical player-name checks backed by Liquipedia VALORANT.

The regional tables linked from https://liquipedia.net/valorant/Portal:Players
are the primary bulk index. A player's own Liquipedia profile is used only when
the portal omits the player or contains conflicting handle casing.
"""

from __future__ import annotations

from datetime import datetime, timezone
import fcntl
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import quote


PORTAL_URL = "https://liquipedia.net/valorant/Portal:Players"

# Liquipedia 429s this desk's egress, so every card in the deck of 10-11 October
# carried "NAME CHECK: cached Liquipedia player names used because the live
# refresh failed" — all 103 of them, off one stale snapshot. The n8n side already
# solved this: a relay on Cloud Run asks Liquipedia from an address that is not
# rate-limited, with the key travelling in the caller's Authorization header and
# never stored there (see valbot-n8n/code/liquipedia-relay.js and relay/README).
# The deck was still calling liquipedia.net directly. Set LP_RELAY to "" to go
# straight to Liquipedia again; everything else is unchanged.
# europe-west1, not the europe-west2 deployment: both are up, but only this
# one's egress address is unblocked. Checked 11 Oct 2026 with the real key —
# europe-west1 returned 200 for the same request europe-west2 answered 429.
# Same URL the n8n desk hardcodes (valbot-n8n/code/liquipedia-relay.js:28).
LP_RELAY_DEFAULT = "https://lp-relay-1073325624151.europe-west1.run.app"
LP_RELAY = os.environ.get("LP_RELAY", LP_RELAY_DEFAULT).rstrip("/")
LP_KEY = os.environ.get("LIQUIPEDIA_API_KEY", "")
API_URL = (f"{LP_RELAY}/wiki/valorant/api.php" if LP_RELAY
           else "https://liquipedia.net/valorant/api.php")


def _api_headers() -> dict:
    """User-Agent always; the key only when we are talking to our own relay."""
    headers = {"User-Agent": USER_AGENT}
    if LP_RELAY and LP_KEY:
        headers["Authorization"] = f"Apikey {LP_KEY}"
    return headers
PARSE_MIN_INTERVAL_SECONDS = 30.0
PORTAL_REGIONS = (
    "Europe",
    "CIS",
    "Americas",
    "Oceania",
    "Asia",
    "Africa & Middle East",
)
USER_AGENT = os.environ.get(
    "VQD_LIQUIPEDIA_USER_AGENT",
    "ValorantQuoteDesk/1.0 (https://x.com/PolymarketVAL)",
)
DEFAULT_CACHE_PATH = Path(
    os.environ.get(
        "VQD_LIQUIPEDIA_NAMES_PATH",
        "/data/vqd-data/liquipedia-player-names.json",
    )
)


class _PortalNameParser(HTMLParser):
    """Collect visible links contained by ``span.name`` player cells."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._name_depth = 0
        self._in_link = False
        self._text: list[str] = []
        self.names: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        values = dict(attrs)
        if tag == "span" and "name" in (values.get("class") or "").split():
            self._name_depth = 1
        elif self._name_depth:
            self._name_depth += 1
        if tag == "a" and self._name_depth:
            self._in_link = True
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_link:
            name = "".join(self._text).strip()
            if name:
                self.names.append(name)
            self._in_link = False
        if self._name_depth:
            self._name_depth -= 1


def parse_portal_names(page_html: str) -> list[str]:
    parser = _PortalNameParser()
    parser.feed(page_html or "")
    return parser.names


def build_portal_index(names: list[str]) -> dict[str, dict]:
    """Index unique case-insensitive handles; quarantine casing conflicts."""
    variants: dict[str, set[str]] = {}
    for raw in names:
        name = (raw or "").strip()
        if name:
            variants.setdefault(name.casefold(), set()).add(name)

    canonical: dict[str, str] = {}
    conflicts: dict[str, list[str]] = {}
    for key, spellings in variants.items():
        ordered = sorted(spellings)
        if len(ordered) == 1:
            canonical[key] = ordered[0]
        else:
            conflicts[key] = ordered
    return {"canonical": canonical, "conflicts": conflicts}


class RequestPacer:
    """Serialize API request starts to Liquipedia's two-second limit."""

    def __init__(
        self,
        *,
        interval_seconds: float = 2.05,
        clock=time.monotonic,
        sleep=time.sleep,
    ) -> None:
        self.interval_seconds = interval_seconds
        self.clock = clock
        self.sleep = sleep
        self._last_started: float | None = None
        self._lock = threading.Lock()

    def get(
        self,
        session,
        url: str,
        *,
        min_interval_seconds: float | None = None,
        on_start=None,
        **kwargs,
    ):
        interval = (
            self.interval_seconds
            if min_interval_seconds is None
            else min_interval_seconds
        )
        with self._lock:
            now = self.clock()
            if self._last_started is not None:
                wait = interval - (now - self._last_started)
                if wait > 0:
                    self.sleep(wait)
            self._last_started = self.clock()
            if on_start is not None:
                on_start()
            return session.get(url, **kwargs)


def extract_player_infobox_id(source: str) -> str:
    """Return top-level ``id`` from Infobox player, never another template."""
    start = re.search(r"\{\{\s*Infobox[ _]player\b", source or "", re.I)
    if not start:
        return ""
    index = start.start()
    depth = 0
    length = len(source)
    while index < length:
        if source.startswith("{{", index):
            depth += 1
            index += 2
            continue
        if source.startswith("}}", index):
            depth -= 1
            if depth <= 0:
                return ""
            index += 2
            continue
        if source[index] == "|" and depth == 1:
            equals = source.find("=", index + 1)
            if equals != -1:
                parameter = source[index + 1:equals].strip().lower()
                if parameter == "id":
                    stops = [
                        position
                        for position in (
                            source.find("\n", equals + 1),
                            source.find("|", equals + 1),
                            source.find("}}", equals + 1),
                        )
                        if position != -1
                    ]
                    end = min(stops) if stops else length
                    return source[equals + 1:end].strip()
        index += 1
    return ""


class LiquipediaNameVerifier:
    """Resolve canonical handle spelling against the live portal/profile data."""

    def __init__(
        self,
        index: dict,
        *,
        cache_path: Path | None = None,
        session=None,
        pacer: RequestPacer | None = None,
        max_profile_requests: int = 50,
    ):
        self.index = index
        self.cache_path = Path(cache_path) if cache_path is not None else None
        self.session = session
        self.pacer = pacer or RequestPacer()
        self.max_profile_requests = max_profile_requests
        self.profile_requests = 0

    def _http(self):
        if self.session is None:
            import requests

            self.session = requests.Session()
        return self.session

    def resolve(self, name: str) -> dict:
        candidate = (name or "").strip()
        key = candidate.casefold()
        canonical = (self.index.get("canonical") or {}).get(key)
        if canonical:
            return {
                "verified": True,
                "canonical": canonical,
                "basis": "portal",
                "url": PORTAL_URL,
            }
        if self.index.get("unavailable") or self.index.get("stale"):
            detail = self.index.get("refreshError") or "no validated portal cache"
            status = (
                "stale after refresh failure"
                if self.index.get("stale")
                else "unavailable"
            )
            return {
                "verified": False,
                "canonical": candidate,
                "basis": "unverified",
                "url": PORTAL_URL,
                "reason": f"Liquipedia portal {status}: {detail}",
            }

        profiles = self.index.setdefault("profiles", {})
        cached = profiles.get(key)
        if isinstance(cached, dict):
            return dict(cached)
        if self.profile_requests >= self.max_profile_requests:
            return {
                "verified": False,
                "canonical": candidate,
                "basis": "unverified",
                "url": PORTAL_URL,
                "reason": "Liquipedia profile rate budget exhausted",
            }
        self.profile_requests += 1

        profile_name = candidate
        profile_url = ""
        try:
            response = self.pacer.get(
                self._http(),
                API_URL,
                params={
                    "action": "query",
                    "titles": profile_name,
                    "prop": "revisions",
                    "rvprop": "content",
                    "rvslots": "main",
                    "redirects": 1,
                    "format": "json",
                    "formatversion": 2,
                },
                headers=_api_headers(),
                timeout=45,
            )
            response.raise_for_status()
            body = response.json()
            pages = (body.get("query") or {}).get("pages") or []
            if not pages or pages[0].get("missing"):
                raise RuntimeError("player profile does not exist")
            page = pages[0]
            profile_name = (page.get("title") or candidate).strip()
            encoded = quote(profile_name.replace(" ", "_"), safe="")
            profile_url = f"https://liquipedia.net/valorant/{encoded}"
            try:
                raw = page["revisions"][0]["slots"]["main"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise RuntimeError("profile has no source revision") from exc
            canonical_id = extract_player_infobox_id(raw)
            if not canonical_id:
                raise RuntimeError("profile has no top-level player id")
            result = {
                "verified": True,
                "canonical": canonical_id,
                "basis": "profile",
                "url": profile_url,
            }
        except Exception as exc:
            result = {
                "verified": False,
                "canonical": candidate,
                "basis": "unverified",
                "url": profile_url,
                "reason": str(exc).replace("\n", " ")[:200],
            }

        profiles[key] = result
        if self.cache_path is not None:
            try:
                _write_json_atomic(self.cache_path, self.index)
            except OSError as exc:
                result = dict(result)
                result["cacheWarning"] = str(exc).replace("\n", " ")[:200]
                profiles[key] = result
        return dict(result)


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def reserve_parse_start(
    cache_path: Path,
    *,
    interval_seconds: float = PARSE_MIN_INTERVAL_SECONDS,
    wall_clock=time.time,
    sleep=time.sleep,
) -> float:
    """Reserve one parse start, waiting under flock for the global interval."""
    marker = cache_path.with_name(f".{cache_path.name}.parse-attempt")
    marker.parent.mkdir(parents=True, exist_ok=True)
    with marker.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        handle.seek(0)
        try:
            previous = float(handle.read().strip() or 0)
        except ValueError:
            previous = 0
        started_at = wall_clock()
        if previous:
            remaining = interval_seconds - (started_at - previous)
            if remaining > 0:
                sleep(remaining)
                started_at = wall_clock()
        handle.seek(0)
        handle.truncate()
        handle.write(str(started_at))
        handle.flush()
        os.fsync(handle.fileno())
        return started_at


def refresh_portal_index(
    cache_path: Path = DEFAULT_CACHE_PATH,
    *,
    session=None,
    pacer: RequestPacer | None = None,
    parse_interval_seconds: float = PARSE_MIN_INTERVAL_SECONDS,
    wall_clock=time.time,
    now: float | None = None,
    minimum_names: int = 1_000,
) -> dict:
    """Fetch all live portal tabs and replace the cache only after validation."""
    if session is None:
        import requests

        session = requests.Session()
    pacer = pacer or RequestPacer()
    fetched_at = time.time() if now is None else now
    path = Path(cache_path)
    names: list[str] = []
    for region in PORTAL_REGIONS:
        response = pacer.get(
            session,
            API_URL,
            min_interval_seconds=parse_interval_seconds,
            on_start=lambda: reserve_parse_start(
                path,
                interval_seconds=parse_interval_seconds,
                wall_clock=wall_clock,
                sleep=pacer.sleep,
            ),
            params={
                "action": "parse",
                "page": f"Portal:Players/{region}",
                "prop": "text",
                "format": "json",
                "formatversion": 2,
            },
            headers=_api_headers(),
            timeout=90,
        )
        response.raise_for_status()
        body = response.json()
        try:
            page_html = body["parse"]["text"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError(
                f"Liquipedia returned no player table for {region}"
            ) from exc
        names.extend(parse_portal_names(page_html))

    index = build_portal_index(names)
    player_count = len(index["canonical"]) + len(index["conflicts"])
    if player_count < minimum_names:
        raise RuntimeError(
            f"Liquipedia player index too small: {player_count} < {minimum_names}"
        )

    payload = {
        "source": PORTAL_URL,
        "fetchedAt": datetime.fromtimestamp(fetched_at, timezone.utc).isoformat(),
        "fetchedAtEpoch": fetched_at,
        "playerCount": player_count,
        "regions": list(PORTAL_REGIONS),
        "canonical": index["canonical"],
        "conflicts": index["conflicts"],
        "profiles": {},
    }
    _write_json_atomic(path, payload)
    return payload


def _load_cache(path: Path, minimum_names: int) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        player_count = int(payload.get("playerCount") or 0)
        fetched_at = float(payload.get("fetchedAtEpoch") or 0)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(fetched_at) or fetched_at <= 0:
        return None
    payload["fetchedAtEpoch"] = fetched_at
    canonical = payload.get("canonical")
    conflicts = payload.get("conflicts")
    profiles = payload.get("profiles")
    if not isinstance(canonical, dict) or not isinstance(conflicts, dict):
        return None
    if not isinstance(profiles, dict):
        return None
    if any(
        not isinstance(key, str) or not key
        or not isinstance(record, dict)
        or not isinstance(record.get("verified"), bool)
        or not isinstance(record.get("canonical"), str)
        or not record.get("canonical")
        or not isinstance(record.get("basis"), str)
        or not isinstance(record.get("url"), str)
        or ("reason" in record and not isinstance(record.get("reason"), str))
        or ("cacheWarning" in record
            and not isinstance(record.get("cacheWarning"), str))
        for key, record in profiles.items()
    ):
        return None
    if any(
        not isinstance(key, str) or not key
        or not isinstance(value, str) or not value
        for key, value in canonical.items()
    ):
        return None
    if any(
        not isinstance(key, str) or not key
        or not isinstance(values, list) or len(values) < 2
        or any(not isinstance(value, str) or not value for value in values)
        for key, values in conflicts.items()
    ):
        return None
    actual_count = len(canonical) + len(conflicts)
    if player_count != actual_count or actual_count < minimum_names:
        return None
    return payload


def _parse_refresh_allowed(cache_path: Path, now: float) -> tuple[bool, str]:
    """Defer a new refresh when another parse started too recently."""
    marker = cache_path.with_name(f".{cache_path.name}.parse-attempt")
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        with marker.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            handle.seek(0)
            try:
                previous = float(handle.read().strip() or 0)
            except ValueError:
                previous = 0
            elapsed = now - previous
            if previous and 0 <= elapsed < PARSE_MIN_INTERVAL_SECONDS:
                remaining = PARSE_MIN_INTERVAL_SECONDS - elapsed
                return False, f"Liquipedia parse refresh deferred for {remaining:.1f}s"
            return True, ""
    except OSError as exc:
        return False, f"Liquipedia parse refresh deferred: marker unavailable ({type(exc).__name__})"


def _source_failure(cached: dict | None, error: str) -> dict:
    if cached is not None:
        fallback = dict(cached)
        fallback["stale"] = True
        fallback["unavailable"] = True
        fallback["refreshError"] = error
        return fallback
    return {
        "source": PORTAL_URL,
        "playerCount": 0,
        "canonical": {},
        "conflicts": {},
        "profiles": {},
        "unavailable": True,
        "refreshError": error,
    }


def load_or_refresh(
    cache_path: Path = DEFAULT_CACHE_PATH,
    *,
    session=None,
    pacer: RequestPacer | None = None,
    wall_clock=time.time,
    now: float | None = None,
    max_age_seconds: float = 24 * 60 * 60,
    minimum_names: int = 1_000,
) -> dict:
    """Return a fresh live index, or the last validated index marked stale."""
    checked_at = time.time() if now is None else now
    path = Path(cache_path)
    cached = _load_cache(path, minimum_names)
    if cached is not None:
        age = checked_at - float(cached.get("fetchedAtEpoch") or 0)
        if 0 <= age <= max_age_seconds:
            return cached

    allowed, defer_reason = _parse_refresh_allowed(path, checked_at)
    if not allowed:
        return _source_failure(cached, defer_reason)

    try:
        return refresh_portal_index(
            path,
            session=session,
            pacer=pacer,
            wall_clock=wall_clock,
            now=checked_at,
            minimum_names=minimum_names,
        )
    except Exception as exc:  # keep the prior verified snapshot on source failure
        error = str(exc).replace("\n", " ")[:300]
        return _source_failure(cached, error)
