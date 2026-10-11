#!/usr/bin/env python3
"""What did each streamer put out last night?

    python worker/find_recent_vods.py --hours 30
    python worker/find_recent_vods.py --hours 30 --min-minutes 45

Lists VODs newer than --hours across every active streamer, newest first, with
the upload time in Pacific so it lines up with the credit line on a card.

Reads the roster from the desk DB rather than a hard-coded list, so adding a
streamer in one place is enough. Channels are queried in parallel because
yt-dlp spends nearly all of its time waiting on the network, and a serial scan
of sixteen channels takes minutes for no reason.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
DB = Path(__file__).parent.parent / "data" / "desk.db"

# Channels that are not Twitch. The desk stores a twitch_login for everything,
# so these are mapped to their real source here.
YOUTUBE_CHANNELS = {
    "alotalksesports": "https://www.youtube.com/@alotalksesports/videos",
    "pedroromero1": "https://www.youtube.com/@PedroRomero1/videos",
}


def active_streamers() -> list[tuple[str, str]]:
    """(login, priority) for every active streamer, highest priority first."""
    with sqlite3.connect(DB) as conn:
        rows = conn.execute(
            "select twitch_login, priority from streamers where active = 1"
        ).fetchall()
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(rows, key=lambda r: (order.get(r[1], 3), r[0]))


def channel_url(login: str) -> str:
    if login in YOUTUBE_CHANNELS:
        return YOUTUBE_CHANNELS[login]
    return f"https://www.twitch.tv/{login}/videos"


def list_vods(login: str, limit: int, timeout: int) -> list[dict]:
    """Recent uploads for one channel. Never raises — a dead channel is [] .

    Two passes on purpose. `--flat-playlist` is the only fast way to list a
    channel, but Twitch returns `timestamp: NA` in that mode, so upload times
    have to be fetched per VOD. The first pass is cheap and gives ids in
    newest-first order; the second resolves only the few at the top.

    Filtering on the flat pass first matters: resolving timestamps for six
    VODs per channel across sixteen channels is ~100 lookups, and all but the
    newest handful are certain to be too old.
    """
    try:
        proc = subprocess.run(
            ["yt-dlp", "--no-warnings", "--flat-playlist",
             "--playlist-end", str(limit),
             "--print", "%(id)s\t%(duration)s\t%(title)s",
             channel_url(login)],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []
    if proc.returncode != 0:
        return []

    found = []
    for line in (proc.stdout or "").strip().splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        vid, raw_dur, title = parts[0], parts[1], "\t".join(parts[2:])
        try:
            duration = float(raw_dur)
        except ValueError:
            duration = 0.0
        found.append({
            "login": login,
            "id": vid.lstrip("v"),
            "timestamp": 0,          # resolved below
            "duration": duration,
            "title": title.strip(),
            "url": (f"https://www.youtube.com/watch?v={vid}"
                    if login in YOUTUBE_CHANNELS
                    else f"https://www.twitch.tv/videos/{vid.lstrip('v')}"),
        })
    return found


def resolve_timestamp(vod: dict, timeout: int = 60) -> int:
    """Upload time for one VOD. 0 when it cannot be established.

    Reuses source_credit's cache, so a VOD looked up here does not get looked
    up again when its cards are given a credit line.
    """
    sys.path.insert(0, str(Path(__file__).parent))
    from source_credit import fetch_upload_timestamp
    return fetch_upload_timestamp(vod["url"], timeout=timeout) or 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=float, default=30,
                        help="how far back counts as 'last night'")
    parser.add_argument("--per-channel", type=int, default=6)
    parser.add_argument("--min-minutes", type=float, default=20,
                        help="skip clips and short uploads")
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    people = active_streamers()
    cutoff = datetime.datetime.now(datetime.timezone.utc).timestamp() - args.hours * 3600

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = pool.map(
            lambda p: list_vods(p[0], args.per_channel, args.timeout), people)

    # Length filter first: it is free, and it removes the clips and 50-second
    # stubs before anything is looked up over the network.
    candidates = []
    for (login, priority), vods in zip(people, results):
        for vod in vods:
            if vod["duration"] >= args.min_minutes * 60:
                vod["priority"] = priority
                candidates.append(vod)

    print(f"scanned {len(people)} channel(s), {len(candidates)} VOD(s) over "
          f"{args.min_minutes:g} min — resolving upload times...", file=sys.stderr)

    with ThreadPoolExecutor(max_workers=6) as pool:
        stamps = list(pool.map(lambda v: resolve_timestamp(v, args.timeout), candidates))

    fresh = []
    for vod, stamp in zip(candidates, stamps):
        vod["timestamp"] = stamp
        if stamp and stamp >= cutoff:
            fresh.append(vod)

    fresh.sort(key=lambda v: -v["timestamp"])

    if args.json:
        print(json.dumps(fresh, indent=2))
        return 0

    if not fresh:
        print(f"no VODs in the last {args.hours:g}h over "
              f"{args.min_minutes:g} minutes long")
        return 0

    print(f"{len(fresh)} VOD(s) in the last {args.hours:g}h "
          f"across {len({v['login'] for v in fresh})} channel(s)\n")
    for vod in fresh:
        when = datetime.datetime.fromtimestamp(
            vod["timestamp"], datetime.timezone.utc).astimezone(PACIFIC)
        print(f"{vod['priority']:6s} {vod['login']:18s} {when:%b %d %H:%M} PT  "
              f"{vod['duration']/3600:4.1f}h  {vod['url']}")
        print(f"{'':7s}{vod['title'][:96]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
