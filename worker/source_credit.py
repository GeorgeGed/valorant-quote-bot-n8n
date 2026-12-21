"""The credit line at the foot of a card: who said it, and when.

    [FNS Stream, Aug 29]

Two decisions are encoded here, both the editor's.

**The date is the stream's, in PST.** Not today's date, and not the date the
pipeline happened to run. A card posted three days later still says when the
words were said, because that is what a reader checking the VOD needs. Pacific
is the league's own clock, so a viewer reading "Aug 29" and opening the VOD sees
the same day.

**The credit is the streamer, even when the video came from YouTube.** A clip
channel re-uploading a watchparty did not make the material — the streamer did,
and crediting the re-uploader would credit the wrong person. `INTERVIEW_SHOWS`
is the exception: those channels conduct original interviews, so the show is
named alongside the speaker rather than erased.

Upload timestamps are resolved once per VOD with yt-dlp and cached, because they
never change and the network call is slow.
"""

from __future__ import annotations

import datetime
import fcntl
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

# The league's clock. The editor asked for PST; America/Los_Angeles gives PDT
# in summer automatically, which is what "PST" colloquially means here.
PACIFIC = ZoneInfo("America/Los_Angeles")

LEGACY_CACHE_PATH = Path(__file__).parent / "vod_dates.json"
CACHE_PATH = Path(os.environ.get(
    "VQD_VOD_DATES_PATH", Path.home() / "vqd-data" / "vod_dates.json"))

# Channels that make their own interviews rather than re-cutting a stream.
# These get named, because the interview would not exist without them.
INTERVIEW_SHOWS = {
    # KEPT after the channel was dropped on 9 November 2026. This map is read
    # when a card is composed AND whenever one is recomposed, and credit_for()
    # falls through to a literal "[CREDIT NEEDED: ...]" placeholder for a name
    # it does not know. Deleting these two keys would not stop a single fetch —
    # CHANNELS does that — it would only put that placeholder on every already
    # published Pedro Romero card the moment it was rebuilt.
    "pedro romero": "Pedro Romero interview",
    "pedroromero1": "Pedro Romero interview",
    "alotalksesports": "ALO Talks interview",
    "alo talks": "ALO Talks interview",
    # A team's own show (18 Dec 2026): the guests are the speakers, the show is
    # the source George names on the card.
    "sentinels": "Sentinels Podcast",
    # twitch.tv/sentinels (19 Dec 2026): the org's own broadcast, credited by text like the podcast.
    "sentinels twitch": "Sentinels Stream",
}

# Channels that re-upload other people's streams. The streamer gets the credit.
CLIP_CHANNELS = {"aloneval", "valocook", "newsval", "news valorant"}


# An X post (21 Dec 2026, worker/x_inbox.py). Its id says when it was posted: X ids are snowflakes,
# milliseconds since X's epoch in the bits above 22. So the date is read off the URL, and nothing
# ever asks X (yt-dlp on an x.com URL would). The credit names the account that posted it, since
# the post is the source George links: "[@Sentinels on X, Dec 20]".
X_POST_URL = re.compile(r"^https://x\.com/(?P<account>[A-Za-z0-9_]{1,15})/status/(?P<id>\d{5,25})")
X_EPOCH_MS = 1288834974657


def x_post_timestamp(url: str) -> int | None:
    """Unix seconds an X post went up, from its id alone; None when the URL is not a post."""
    m = X_POST_URL.match(url or "")
    if not m:
        return None
    ms = (int(m.group("id")) >> 22) + X_EPOCH_MS
    return ms // 1000 if ms > X_EPOCH_MS else None


def x_post_label(url: str) -> str:
    m = X_POST_URL.match(url or "")
    return f"@{m.group('account')} on X" if m else ""


class DateUnavailable(RuntimeError):
    """The stream date could not be established, so no credit line is written."""


def _load_cache() -> dict:
    data = {}
    # The package copy is a read-only seed. Persistent entries override it.
    for path in (LEGACY_CACHE_PATH, CACHE_PATH):
        if not path.exists():
            continue
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(loaded, dict):
            data.update(loaded)
    return data


def _save_cache(data: dict) -> None:
    """Write the cache under a lock.

    Several workers resolve dates at once during a channel scan, and an
    unlocked read-modify-write silently drops whichever entry lost the race —
    which shows up later as a VOD with no credit line and no explanation.
    """
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    lock = CACHE_PATH.with_suffix(".lock")
    with open(lock, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        tmp_name = ""
        try:
            merged = _load_cache()
            merged.update(data)
            fd, tmp_name = tempfile.mkstemp(
                prefix=CACHE_PATH.name + ".", dir=CACHE_PATH.parent)
            with os.fdopen(fd, "w") as temp:
                temp.write(json.dumps(merged, indent=2, sort_keys=True) + "\n")
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(tmp_name, CACHE_PATH)
            tmp_name = ""
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            fcntl.flock(handle, fcntl.LOCK_UN)


def fetch_upload_timestamp(vod_url: str, timeout: int = 90) -> int | None:
    """Unix upload time for a VOD, or None. Cached: the answer never changes."""
    if X_POST_URL.match(vod_url or ""):
        return x_post_timestamp(vod_url)
    cache = _load_cache()
    if vod_url in cache:
        entry = cache[vod_url]
        return entry.get("timestamp")

    try:
        proc = subprocess.run(
            ["yt-dlp", "--no-warnings", "--skip-download",
             "--print", "%(timestamp)s|%(uploader)s", vod_url],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if proc.returncode != 0:
        return None

    line = (proc.stdout or "").strip().splitlines()
    if not line:
        return None
    raw_ts, _, uploader = line[-1].partition("|")
    if not raw_ts.isdigit():
        return None

    cache[vod_url] = {"timestamp": int(raw_ts), "uploader": uploader.strip()}
    _save_cache(cache)
    return int(raw_ts)


def cached_uploader(vod_url: str) -> str:
    """Who uploaded it, if we have already looked the VOD up."""
    return (_load_cache().get(vod_url) or {}).get("uploader", "")


def pacific_date(timestamp: int) -> datetime.date:
    """Unix time -> the calendar date in Pacific, which is what a card shows."""
    moment = datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc)
    return moment.astimezone(PACIFIC).date()


def format_date(day: datetime.date) -> str:
    """'Aug 29' — month abbreviation and an unpadded day."""
    return f"{day:%b} {day.day}"


def source_label(speaker: str, uploader: str = "") -> str:
    """What to name as the source.

    The streamer, normally. An original interview show is named too, because
    the interview is theirs; a clip channel never is, because the material is
    the streamer's and crediting the re-uploader credits the wrong person.
    """
    who = (speaker or "").strip()
    channel = (uploader or "").strip().lower()
    if channel in INTERVIEW_SHOWS:
        return f"{who}, {INTERVIEW_SHOWS[channel]}"
    return f"{who} Stream"


def credit_line(speaker: str, vod_url: str, uploader: str = "") -> str:
    """The bracketed credit, or '' when the date cannot be established.

    A guessed date is worse than none: the whole point of the line is that a
    reader can open the VOD on that day and find the words.
    """
    timestamp = fetch_upload_timestamp(vod_url)
    if timestamp is None:
        return ""
    if X_POST_URL.match(vod_url or ""):
        return f"[{x_post_label(vod_url)}, {format_date(pacific_date(timestamp))}]"
    if not uploader:
        uploader = cached_uploader(vod_url)
    label = source_label(speaker, uploader)
    return f"[{label}, {format_date(pacific_date(timestamp))}]"


def credit_line_from_timestamp(speaker: str, timestamp: int,
                               uploader: str = "") -> str:
    """Same line, when the timestamp is already known. No network."""
    label = source_label(speaker, uploader)
    return f"[{label}, {format_date(pacific_date(timestamp))}]"


def strip_existing_credit(card_text: str) -> str:
    """Remove a trailing [..] credit so recomposing cannot stack two."""
    return re.sub(r"\n+\[[^\]\n]+\]\s*$", "", card_text).rstrip()
