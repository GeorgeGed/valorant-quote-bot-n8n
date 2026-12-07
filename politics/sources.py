"""Feeds and audio for the politics lane.

fetch_feed turns one entry of config/feeds.json into Episodes. fetch_audio puts
an episode's audio on disk as mono 16 kHz 32 kbps mp3, and cuts parts as well
when the whole file would not fit the speech API's upload limit.

Everything a feed contains is third-party data. A URL from a feed is checked
before it is opened or handed to a subprocess, and feed text is never acted on.
"""

from __future__ import annotations

import hashlib
import html
import http.client
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import NamedTuple

from . import models
from .models import Episode

log = logging.getLogger("politics.sources")

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
CLIENT_UA = "politics-feed-reader/1.0"

MIN_SECONDS = 180
# Only recent work is news. Older items are counted, see FeedListing.
MAX_AGE_DAYS = int(os.environ.get("POLITICS_MAX_AGE_DAYS", "7"))  # 14 for the static sports build of 11 Nov
MAX_FEED_BYTES = 32 * 1024 * 1024
MAX_SOURCE_BYTES = 2 * 1024 * 1024 * 1024

# The API limit is 25 MB. The margin covers the multipart envelope.
UPLOAD_LIMIT_BYTES = 24_000_000
# 32 kbps is 4,000 bytes a second, so 5,400 seconds is 21.6 MB.
PART_SECONDS = 5400.0
PART_OVERLAP_SECONDS = 30.0

_ATOM = "{http://www.w3.org/2005/Atom}"
_YT = "{http://www.youtube.com/xml/schemas/2015}"
_MEDIA = "{http://search.yahoo.com/mrss/}"
_ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"

_RERUN_TITLE = re.compile(r"\brediff|\bbest[\s-]+of\b|\bmost[\s-]+replayed\b", re.I)
_INLINE_FLAGS = re.compile(r"\(\?([aiLmsux]+)\)")
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{6,20}")
_YOUTUBE_WATCH = re.compile(r"https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{6,20}")
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")

_SECRET_ENV = ("OPENAI_API_KEY", "GROQ_API_KEY")
_READ_ERRORS = (OSError, http.client.HTTPException)
_FEED_TRIES = 4
# Measured 10 November: 4 good answers in 30 from YouTube's feed for a channel that
# exists (23 were 404, 3 were 500), so four tries lost the White House feed outright.
_YOUTUBE_FEED_TRIES = 40
_FEED_RETRY_PAUSE_S = 2.0
_FEED_RETRY_MAX_PAUSE_S = 4.0
_OLDEST = datetime.min.replace(tzinfo=timezone.utc)


class SourceError(RuntimeError):
    """A feed or its audio could not be read, and must not look like "nothing new"."""


class EpisodeTooShort(SourceError):
    """The real audio is under MIN_SECONDS. YouTube RSS carries no duration, so
    this is only knowable once the audio is on disk."""


class FeedListing(list):
    """The qualifying episodes, plus what the feed held that did not qualify.

    A plain list of Episodes to anything that treats it as one. `skipped` counts
    every item left out by reason; "too_old" and "undated" are the age limit.
    """

    def __init__(self, episodes=(), skipped: Counter | None = None):
        super().__init__(episodes)
        self.skipped = skipped if skipped is not None else Counter()


class AudioPart(NamedTuple):
    path: Path
    offset: float   # seconds into the episode where this file starts
    seconds: float


@dataclass
class _Entry:
    episode: Episode
    when: datetime | None
    skip: str = ""


# ---------------------------------------------------------------- feeds


def load_feeds() -> list[dict]:
    path = models.HERE / "config" / "feeds.json"
    return json.loads(path.read_text(encoding="utf-8"))["feeds"]


def fetch_feed(feed: dict) -> FeedListing:
    """Newest first, at most feed["limit"]; filters apply before the limit.

    An episode must be under MAX_AGE_DAYS old to qualify. One with no usable date
    cannot be shown to be, so it is left out too. Both are counted on the result.

    An empty list means the feed answered and every item was filtered out. A
    response with no items at all raises, because a block page served with a 200
    parses as an empty feed and would otherwise look like a quiet source.
    """
    wanted = _title_filter(feed.get("title_must_match", ""))
    body = _fetch_feed_body(feed)
    try:
        root = ET.fromstring(body.lstrip())
    except ET.ParseError:
        raise SourceError(
            f"{feed['id']}: 200 response is not XML ({_snippet(body)}); "
            "this is what a block page looks like"
        ) from None

    if feed.get("kind") == "youtube":
        parsed = (_youtube_entry(e, feed) for e in root.findall(f"{_ATOM}entry"))
    else:
        parsed = (_rss_entry(i, feed) for i in root.findall("./channel/item"))
    entries = [entry for entry in parsed if entry is not None]
    if not entries:
        raise SourceError(
            f"{feed['id']}: 200 response held no usable items ({_snippet(body)})"
        )

    cutoff = _now() - timedelta(days=MAX_AGE_DAYS)
    kept = []
    skipped: Counter = Counter()
    for entry in entries:
        title = entry.episode.title
        reason = entry.skip or _skip_reason(entry.episode)
        if not reason and wanted is not None and not wanted.search(title):
            reason = "title_must_match"
        if not reason:
            reason = _age_reason(entry.when, cutoff)
        if reason:
            skipped[reason] += 1
            log.debug("%s: skipped (%s): %s", feed["id"], reason, title)
        else:
            kept.append(entry)
    if skipped["too_old"] or skipped["undated"]:
        log.info(
            "%s: skipped %d older than %d days and %d undated",
            feed["id"], skipped["too_old"], MAX_AGE_DAYS, skipped["undated"],
        )
    kept.sort(key=lambda e: e.when or _OLDEST, reverse=True)
    return FeedListing((entry.episode for entry in kept[: int(feed["limit"])]), skipped)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _age_reason(when: datetime | None, cutoff: datetime) -> str:
    if when is None:
        return "undated"
    return "too_old" if when < cutoff else ""


def _fetch_feed_body(feed: dict) -> bytes:
    # Measured 10 November: YouTube's feed answered 404 on two of five straight
    # requests for a channel that exists, so one bad answer is not "feed failed".
    tries = _YOUTUBE_FEED_TRIES if feed.get("kind") == "youtube" else _FEED_TRIES
    for attempt in range(1, tries + 1):
        try:
            with _open(feed["url"], bool(feed.get("browser_ua")), timeout=30) as response:
                body = response.read(MAX_FEED_BYTES + 1)
            break
        except SourceError:
            if attempt == tries:
                raise
        except _READ_ERRORS as exc:
            raise SourceError(f"{feed['id']}: feed read failed: {type(exc).__name__}") from None
        time.sleep(min(_FEED_RETRY_PAUSE_S * attempt, _FEED_RETRY_MAX_PAUSE_S))
    if len(body) > MAX_FEED_BYTES:
        raise SourceError(f"{feed['id']}: feed is larger than {MAX_FEED_BYTES} bytes")
    return body


def _title_filter(pattern: str) -> re.Pattern | None:
    """Compile a config pattern, tolerating inline flags anywhere in it.

    feeds.json writes (?i) at the start of both alternatives. Python 3.11 made
    that a compile error, so the flags are lifted to the front.
    """
    if not pattern:
        return None
    letters = sorted({c for found in _INLINE_FLAGS.findall(pattern) for c in found})
    body = _INLINE_FLAGS.sub("", pattern)
    return re.compile(f"(?{''.join(letters)}){body}" if letters else body)


def _skip_reason(ep: Episode) -> str:
    if _RERUN_TITLE.search(ep.title):
        return "rerun title"
    if 0 < ep.seconds < MIN_SECONDS:
        return "under three minutes"
    return ""


def _rss_entry(item: ET.Element, feed: dict) -> _Entry | None:
    title = _plain(item.findtext("title"))
    stamp = (item.findtext("pubDate") or "").strip()
    media = _enclosure_url(item)
    # Without a guid the fallback cannot be the enclosure URL: Le Grand Jury's
    # carries a token that changes on every fetch.
    guid = (item.findtext("guid") or "").strip() or (f"{title}|{stamp}" if title else "")
    if not media or not guid:
        return None
    link = (item.findtext("link") or "").strip()
    description = item.findtext("description") or item.findtext(f"{_ITUNES}summary")
    episode_type = (item.findtext(f"{_ITUNES}episodeType") or "").strip().lower()
    return _entry(
        feed, guid, title, _rss_time(stamp),
        media=media,
        page=link if _is_http(link) else media,
        seconds=_duration_seconds(item.findtext(f"{_ITUNES}duration")),
        description=description,
        skip="trailer" if episode_type == "trailer" else "",
    )


def _youtube_entry(entry: ET.Element, feed: dict) -> _Entry | None:
    video = (entry.findtext(f"{_YT}videoId") or "").strip()
    if not _VIDEO_ID.fullmatch(video):
        return None
    watch = f"https://www.youtube.com/watch?v={video}"
    link = entry.find(f"{_ATOM}link")
    href = link.get("href", "") if link is not None else ""
    return _entry(
        feed, video, _plain(entry.findtext(f"{_ATOM}title")),
        _iso_time(entry.findtext(f"{_ATOM}published")),
        media=watch,
        page=watch,
        seconds=0,
        description=entry.findtext(f"{_MEDIA}group/{_MEDIA}description"),
        skip="youtube short" if "/shorts/" in href else "",
    )


def _entry(feed: dict, guid: str, title: str, when: datetime | None, *,
           media: str, page: str, seconds: int, description: str | None,
           skip: str) -> _Entry:
    digest = hashlib.sha1(guid.encode("utf-8")).hexdigest()[:10]
    episode = Episode(
        id=f"{feed['id']}-{digest}",
        feed=feed["id"],
        show=feed["show"],
        title=title,
        published=when.date().isoformat() if when else "",
        lang=feed["lang"],
        page_url=page,
        media_url=media,
        seconds=seconds,
        description=_plain(re.sub(r"<[^>]+>", " ", description or "")),
        principal=feed.get("principal", ""),
    )
    return _Entry(episode, when, skip)


def _enclosure_url(item: ET.Element) -> str:
    for enclosure in item.findall("enclosure"):
        url = (enclosure.get("url") or "").strip()
        if _is_http(url):
            return url
    return ""


def _is_http(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _plain(text: str | None) -> str:
    return " ".join(html.unescape(text or "").split())


def _duration_seconds(text: str | None) -> int:
    """itunes:duration comes as 3256, 50:16 or 01:05:50. Unknown is 0."""
    value = (text or "").strip()
    if not value:
        return 0
    try:
        total = 0.0
        pieces = value.split(":")
        if len(pieces) > 3:
            return 0
        for piece in pieces:
            total = total * 60 + float(piece)
        return max(0, int(total))
    except (ValueError, OverflowError):
        return 0


def _rss_time(stamp: str) -> datetime | None:
    try:
        when = parsedate_to_datetime(stamp)
    except (TypeError, ValueError):
        return _iso_time(stamp)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _iso_time(stamp: str | None) -> datetime | None:
    try:
        when = datetime.fromisoformat((stamp or "").strip())
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _snippet(body: bytes) -> str:
    return " ".join(body[:80].decode("utf-8", "replace").split())


def _open(url: str, browser_ua: bool, timeout: float):
    request = urllib.request.Request(url, headers={
        "User-Agent": BROWSER_UA if browser_ua else CLIENT_UA,
        "Accept": "*/*",
    })
    host = urllib.parse.urlsplit(url).netloc
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise SourceError(f"{host} answered HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise SourceError(f"{host} unreachable: {type(exc).__name__}") from None


# ---------------------------------------------------------------- audio


def fetch_audio(ep: Episode) -> Path:
    """The episode's whole mp3, downloaded and transcoded once.

    ep.seconds becomes the measured duration and ep.audio_path the file. When
    the whole file is too big to upload, audio_parts lists the cut parts; the
    whole file stays because diarization and clips need one continuous timeline.
    Raises EpisodeTooShort when the real audio is under MIN_SECONDS.
    """
    whole = _audio_dir() / f"{_safe_id(ep.id)}.mp3"
    if not _is_complete(ep, whole):
        _build_audio(ep, whole)
    ep.seconds = round(probe_seconds(whole))
    ep.audio_path = str(whole)
    if ep.seconds < MIN_SECONDS:
        raise EpisodeTooShort(f"{ep.id}: {ep.seconds}s of audio, under {MIN_SECONDS}s")
    return whole


def audio_parts(ep: Episode) -> list[AudioPart]:
    """The files to upload, with each one's offset into the episode."""
    whole = fetch_audio(ep)
    manifest = _manifest_path(ep)
    if not manifest.exists():
        return [AudioPart(whole, 0.0, float(ep.seconds))]
    data = json.loads(manifest.read_text(encoding="utf-8"))
    return [
        AudioPart(whole.parent / part["file"], float(part["offset"]), float(part["seconds"]))
        for part in data["parts"]
    ]


def probe_seconds(path: Path) -> float:
    done = _run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ], timeout=60)
    try:
        seconds = float(done.stdout.strip())
    except ValueError:
        raise SourceError(f"ffprobe gave no duration for {path.name}") from None
    if seconds <= 0:
        raise SourceError(f"{path.name} has no audio")
    return seconds


def ytdlp_argv(url: str, output_template: str) -> list[str]:
    return [
        "uvx", "--quiet", "--from", "yt-dlp[default]", "yt-dlp",
        "--js-runtimes", "deno",
        "-f", "bestaudio/best",
        "--no-playlist", "--no-progress",
        # A stream still in progress would record until the timeout.
        "--match-filters", "!is_live",
        "-o", output_template,
        "--", url,
    ]


def _audio_dir() -> Path:
    directory = models.DATA / "audio"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _safe_id(episode_id: str) -> str:
    if not _SAFE_ID.fullmatch(episode_id or ""):
        raise SourceError(f"unsafe episode id: {episode_id!r}")
    return episode_id


def _manifest_path(ep: Episode) -> Path:
    return _audio_dir() / f"{_safe_id(ep.id)}.parts.json"


def _is_complete(ep: Episode, whole: Path) -> bool:
    # The whole file is moved into place last, so its presence means the parts
    # and manifest are finished too.
    if not whole.exists():
        return False
    return whole.stat().st_size <= UPLOAD_LIMIT_BYTES or _manifest_path(ep).exists()


def _build_audio(ep: Episode, whole: Path) -> None:
    work = Path(tempfile.mkdtemp(prefix=f".{ep.id}.", dir=whole.parent))
    try:
        if _YOUTUBE_WATCH.fullmatch(ep.media_url):
            source = _download_youtube(ep, work)
        else:
            source = _download_enclosure(ep, work)
        encoded = work / "whole.mp3"
        _encode(source, encoded)
        manifest = _manifest_path(ep)
        if encoded.stat().st_size > UPLOAD_LIMIT_BYTES:
            _publish_parts(ep, _cut_parts(ep, source, encoded, work), work, manifest)
        else:
            manifest.unlink(missing_ok=True)
        os.replace(encoded, whole)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _download_youtube(ep: Episode, work: Path) -> Path:
    _run(ytdlp_argv(ep.media_url, str(work / "source.%(ext)s")), timeout=1800)
    found = [p for p in work.glob("source.*") if p.suffix != ".part"]
    if not found:
        raise SourceError(f"{ep.id}: yt-dlp wrote no file (still live, or filtered)")
    return found[0]


def _download_enclosure(ep: Episode, work: Path) -> Path:
    if not _is_http(ep.media_url):
        raise SourceError(f"{ep.id}: enclosure is not an http(s) URL")
    target = work / "source"
    received = 0
    try:
        with _open(ep.media_url, _wants_browser_ua(ep.feed), timeout=60) as response:
            kind = str(response.headers.get("Content-Type") or "").lower()
            if kind.startswith("text/html"):
                raise SourceError(f"{ep.id}: enclosure returned an HTML page, not audio")
            expected = response.headers.get("Content-Length")
            with target.open("wb") as out:
                while chunk := response.read(1024 * 1024):
                    received += len(chunk)
                    if received > MAX_SOURCE_BYTES:
                        raise SourceError(f"{ep.id}: enclosure is over {MAX_SOURCE_BYTES} bytes")
                    out.write(chunk)
    except _READ_ERRORS as exc:
        raise SourceError(f"{ep.id}: download failed: {type(exc).__name__}") from None
    # A short read at this level is silent, and would quietly lose the end of
    # the episode.
    if expected and str(expected).isdigit() and int(expected) != received:
        raise SourceError(f"{ep.id}: download truncated at {received} of {expected} bytes")
    if not received:
        raise SourceError(f"{ep.id}: enclosure was empty")
    return target


def _wants_browser_ua(feed_id: str) -> bool:
    return any(f["id"] == feed_id and f.get("browser_ua") for f in load_feeds())


def _encode(source: Path, target: Path, start: float | None = None,
            length: float | None = None) -> None:
    argv = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        # The input is third-party bytes. It may read itself and nothing else.
        "-protocol_whitelist", "file",
        "-i", str(source),
    ]
    if start is not None and length is not None:
        # Seeking after -i decodes from the top. It is slower, and it is the
        # only seek that stays exact on a VBR mp3, which has no index to trust.
        argv += ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"]
    argv += [
        "-vn", "-map_metadata", "-1", "-ac", "1", "-ar", "16000",
        "-codec:a", "libmp3lame", "-b:a", "32k", str(target),
    ]
    _run(argv, timeout=1800)
    if not target.exists() or target.stat().st_size == 0:
        raise SourceError(f"ffmpeg wrote nothing for {source.name}")


def _cut_parts(ep: Episode, source: Path, encoded: Path, work: Path) -> list[dict]:
    total = probe_seconds(encoded)
    stride = PART_SECONDS - PART_OVERLAP_SECONDS
    parts: list[dict] = []
    offset = 0.0
    while True:
        length = min(PART_SECONDS, total - offset)
        name = f"{ep.id}.part{len(parts):03d}.mp3"
        target = work / name
        _encode(source, target, start=offset, length=length)
        if target.stat().st_size > UPLOAD_LIMIT_BYTES:
            raise SourceError(f"{name} is still over the upload limit")
        parts.append({
            "file": name,
            "offset": round(offset, 3),
            "seconds": round(probe_seconds(target), 3),
        })
        if offset + length >= total:
            return parts
        offset += stride


def _publish_parts(ep: Episode, parts: list[dict], work: Path, manifest: Path) -> None:
    for part in parts:
        os.replace(work / part["file"], manifest.parent / part["file"])
    temporary = work / "parts.json"
    temporary.write_text(json.dumps({"episode_id": ep.id, "parts": parts}), encoding="utf-8")
    os.replace(temporary, manifest)


def _run(argv: list[str], timeout: int) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _SECRET_ENV}
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env, check=False,
        )
    except FileNotFoundError:
        raise SourceError(f"{argv[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise SourceError(f"{argv[0]} timed out after {timeout}s") from None
    if done.returncode != 0:
        raise SourceError(f"{argv[0]} failed: {(done.stderr or '').strip()[-300:]}")
    return done
