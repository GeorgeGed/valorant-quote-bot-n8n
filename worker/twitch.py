"""Twitch Helix client: app token, user resolution, public archive discovery.

Only public archive VODs are ever returned. Nothing in this module attempts to
bypass a subscriber gate, a deletion, a geo-block, or any other access control:
a VOD that is not publicly viewable is simply skipped.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import requests

log = logging.getLogger("vqd.twitch")

TOKEN_URL = "https://id.twitch.tv/oauth2/token"
HELIX = "https://api.twitch.tv/helix"
VOD_URL_RE = re.compile(r"^https://(?:www\.)?twitch\.tv/videos/(\d+)(?:\?.*)?$")
# YouTube's 11-character video id, from either URL form. Kept here beside the
# Twitch pattern so every source id is derived in one place.
YOUTUBE_ID_RE = re.compile(
    r"^https://(?:www\.)?(?:youtube\.com/watch\?v=|youtu\.be/)([\w-]{11})"
)
DURATION_RE = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")


class TwitchError(RuntimeError):
    """Twitch API failure. Never carries a secret in its message."""


@dataclass
class Vod:
    id: str
    user_login: str
    url: str
    title: str
    created_at: datetime
    duration_seconds: int
    viewable: str

    @property
    def hours(self) -> float:
        return round(self.duration_seconds / 3600.0, 3)


def parse_duration(raw: str) -> int | None:
    """'1h2m3s' -> 3723. Returns None for an unparseable value."""
    if not raw:
        return None
    m = DURATION_RE.match(raw.strip())
    if not m or not any(m.groups()):
        return None
    h, mnt, s = (int(g) if g else 0 for g in m.groups())
    return h * 3600 + mnt * 60 + s


def canonical_vod_url(video_id: str) -> str:
    return f"https://www.twitch.tv/videos/{video_id}"


def extract_vod_id(url: str) -> str | None:
    """Stable id for a source video, Twitch or YouTube.

    The dashboard uses this id for idempotency: a VOD already processed is
    never processed again. Returning None for every YouTube video made each
    interview look new on every run, so a nightly job would re-transcribe and
    re-pay for the same clip channel indefinitely.

    YouTube ids are prefixed so they can never collide with a numeric Twitch
    id, and so a glance at the database says where a card came from.
    """
    text = url.strip()
    m = VOD_URL_RE.match(text)
    if m:
        return m.group(1)
    y = YOUTUBE_ID_RE.match(text)
    if y:
        return f"yt:{y.group(1)}"
    return None


class TwitchClient:
    def __init__(self, client_id: str, client_secret: str, timeout: int = 30):
        if not client_id or not client_secret:
            raise TwitchError("Twitch credentials are not configured")
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._session = requests.Session()

    # -- auth ---------------------------------------------------------------

    def _token_value(self) -> str:
        """Cached app access token, refreshed a minute before expiry."""
        if self._token and time.time() < self._token_expires_at - 60:
            return self._token
        try:
            # Credentials go in the POST BODY, never the query string: request
            # URLs end up in debug logs, proxies, and error traces.
            resp = self._session.post(
                TOKEN_URL,
                data={
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "grant_type": "client_credentials",
                },
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            raise TwitchError(f"token request failed: {type(exc).__name__}") from None
        if resp.status_code != 200:
            # Deliberately does not include the response body (may echo config).
            raise TwitchError(f"token request rejected with HTTP {resp.status_code}")
        payload = resp.json()
        token = payload.get("access_token")
        if not token:
            raise TwitchError("token response contained no access_token")
        self._token = token
        self._token_expires_at = time.time() + float(payload.get("expires_in", 3600))
        return token

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token_value()}",
            "Client-Id": self._client_id,
        }

    def _get(self, path: str, params: dict) -> dict:
        last_error = "unknown"
        for attempt in range(3):
            try:
                resp = self._session.get(
                    f"{HELIX}{path}",
                    params=params,
                    headers=self._headers(),
                    timeout=self._timeout,
                )
            except requests.RequestException as exc:
                last_error = type(exc).__name__
                time.sleep(2**attempt)
                continue
            if resp.status_code == 401:
                self._token = None  # force refresh, then retry once
                last_error = "unauthorized"
                continue
            if resp.status_code == 429:
                time.sleep(float(resp.headers.get("Ratelimit-Reset-In", 5)))
                last_error = "rate_limited"
                continue
            if resp.status_code != 200:
                raise TwitchError(f"GET {path} returned HTTP {resp.status_code}")
            return resp.json()
        raise TwitchError(f"GET {path} failed after retries ({last_error})")

    # -- resolution ---------------------------------------------------------

    def resolve_users(self, logins: list[str]) -> tuple[dict[str, str], list[str]]:
        """Map login -> user id. Returns (resolved, unknown_logins)."""
        resolved: dict[str, str] = {}
        wanted = [l.lower() for l in logins if l.strip()]
        for i in range(0, len(wanted), 100):
            batch = wanted[i : i + 100]
            data = self._get("/users", {"login": batch}).get("data", [])
            for user in data:
                resolved[user["login"].lower()] = user["id"]
        unknown = [l for l in wanted if l not in resolved]
        if unknown:
            log.warning("unresolved twitch logins: %s", ", ".join(unknown))
        return resolved, unknown

    def recent_public_vods(
        self,
        user_id: str,
        user_login: str,
        lookback_hours: int,
        max_duration_hours: float,
        first: int = 10,
    ) -> list[Vod]:
        """Public archive VODs created inside the lookback window."""
        data = self._get(
            "/videos",
            {"user_id": user_id, "type": "archive", "sort": "time", "first": first},
        ).get("data", [])

        cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
        keep: list[Vod] = []
        for video in data:
            viewable = (video.get("viewable") or "").lower()
            if viewable != "public":
                log.info("skipping VOD %s: not public", video.get("id"))
                continue
            try:
                created = datetime.fromisoformat(
                    video["created_at"].replace("Z", "+00:00")
                )
            except (KeyError, ValueError):
                continue
            if created < cutoff:
                continue
            duration = parse_duration(video.get("duration", ""))
            if duration is None:
                log.info("skipping VOD %s: unparseable duration", video.get("id"))
                continue
            if duration > max_duration_hours * 3600:
                log.info(
                    "skipping VOD %s: %.1fh exceeds cap", video.get("id"), duration / 3600
                )
                continue
            keep.append(
                Vod(
                    id=str(video["id"]),
                    user_login=user_login,
                    url=canonical_vod_url(str(video["id"])),
                    title=video.get("title") or "Untitled stream",
                    created_at=created,
                    duration_seconds=duration,
                    viewable=viewable,
                )
            )
        return keep

    def get_video(self, video_id: str) -> Vod | None:
        """Fetch one VOD by id; None when missing or not public."""
        data = self._get("/videos", {"id": video_id}).get("data", [])
        if not data:
            return None
        video = data[0]
        if (video.get("viewable") or "").lower() != "public":
            return None
        duration = parse_duration(video.get("duration", "")) or 0
        try:
            created = datetime.fromisoformat(video["created_at"].replace("Z", "+00:00"))
        except (KeyError, ValueError):
            created = datetime.now(timezone.utc)
        login = (video.get("user_login") or video.get("user_name") or "").lower()
        return Vod(
            id=str(video["id"]),
            user_login=login,
            url=canonical_vod_url(str(video["id"])),
            title=video.get("title") or "Untitled stream",
            created_at=created,
            duration_seconds=duration,
            viewable="public",
        )
