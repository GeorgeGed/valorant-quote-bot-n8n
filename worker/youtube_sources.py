#!/usr/bin/env python3
"""List recent public videos from the YouTube sources.

Clip channels and interview channels carry a far higher take density than a
watchparty: an eight-hour stream might yield forty cards, while a three-minute
"FNS Explains X" clip is almost entirely the take. Worth scanning first.

    python worker/youtube_sources.py               # list recent uploads
    python worker/youtube_sources.py --json        # machine-readable

Uses yt-dlp's flat playlist mode: metadata only, nothing downloaded.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

# The editor's own source links. Interview channels first — a sit-down
# interview is wall-to-wall quotable material.
CHANNELS = {
    "alotalksesports": ("https://www.youtube.com/@alotalksesports/videos", "interviews"),
    "PedroRomero1": ("https://www.youtube.com/@PedroRomero1/videos", "interviews"),
    "newsval": ("https://www.youtube.com/@newsval/videos", "news"),
    "AloneVal": ("https://www.youtube.com/@AloneVal/videos", "clips"),
    "ValoCook": ("https://www.youtube.com/@ValoCook/videos", "clips"),
}


def recent_videos(url: str, limit: int = 10) -> list[dict]:
    """Metadata for the newest uploads. No media is fetched."""
    proc = subprocess.run(
        [
            "yt-dlp",
            "--flat-playlist",
            "--dump-json",
            "--playlist-end", str(limit),
            "--no-warnings",
            url,
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    out = []
    for line in proc.stdout.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        out.append(
            {
                "id": item.get("id"),
                "title": (item.get("title") or "").strip(),
                "url": f"https://www.youtube.com/watch?v={item.get('id')}",
                "durationSeconds": item.get("duration") or 0,
                "uploader": item.get("uploader") or item.get("channel"),
            }
        )
    return out


def upload_time(video_id: str) -> int:
    """Unix timestamp of an upload, or 0 when it cannot be resolved.

    A second pass is unavoidable: --flat-playlist returns no timestamp, so a
    channel listing alone cannot tell today's clip from one three weeks old.
    That gap is why a run went out full of stale clips — the listing looked
    "recent" because it was sorted that way, not because it was checked.
    """
    try:
        done = subprocess.run(
            ["yt-dlp", "--skip-download", "--print", "%(timestamp)s",
             f"https://www.youtube.com/watch?v={video_id}"],
            capture_output=True, text=True, timeout=90,
        )
        raw = done.stdout.strip().splitlines()
        return int(raw[0]) if raw and raw[0].isdigit() else 0
    except Exception:  # noqa: BLE001 - a date lookup must not kill the scan
        return 0


def within_hours(videos: list[dict], hours: float,
                 workers: int = 8) -> list[dict]:
    """Keep only uploads newer than `hours`, resolving each date in parallel.

    Videos whose date cannot be resolved are DROPPED, not kept. An unknown
    date is the same failure mode as no date at all, and shipping a card from
    an unknown-age clip is how stale takes reach the deck.
    """
    if not videos:
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    cutoff_ts = cutoff.timestamp()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        stamps = list(pool.map(lambda v: upload_time(v["id"]), videos))

    kept = []
    for video, stamp in zip(videos, stamps):
        if not stamp or stamp < cutoff_ts:
            continue
        video["uploadedAt"] = datetime.fromtimestamp(
            stamp, timezone.utc).isoformat()
        video["uploadedTs"] = stamp
        kept.append(video)
    kept.sort(key=lambda v: -v["uploadedTs"])
    return kept


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--channel", help="only this channel")
    parser.add_argument("--hours", type=float, default=0,
                        help="only uploads newer than this many hours "
                             "(resolves each date; omit to list without "
                             "checking, which shows stale clips)")
    parser.add_argument("--speakers", action="store_true",
                        help="also print who each title says is talking")
    args = parser.parse_args()

    channels = CHANNELS
    if args.channel:
        channels = {k: v for k, v in CHANNELS.items() if k == args.channel}
        if not channels:
            print(f"unknown channel: {args.channel}")
            return 2

    everything: list[dict] = []
    for name, (url, kind) in channels.items():
        try:
            videos = recent_videos(url, args.limit)
        except subprocess.TimeoutExpired:
            print(f"{name}: timed out", file=sys.stderr)
            continue
        for video in videos:
            video["channel"] = name
            video["kind"] = kind

        listed = len(videos)
        if args.hours:
            videos = within_hours(videos, args.hours)

        if args.speakers or args.hours:
            from clip_speaker import speaker_from_title
            for video in videos:
                video["speaker"] = speaker_from_title(video["title"])

        everything.extend(videos)
        if not args.json:
            window = (f" in the last {args.hours:g}h (of {listed})"
                      if args.hours else " recent")
            print(f"\n=== {name} ({kind}) — {len(videos)}{window} ===")
            for v in videos:
                mins = (v["durationSeconds"] or 0) / 60
                when = v.get("uploadedAt", "")[:10]
                who = v.get("speaker") or ""
                who = f"{who:12}" if (args.speakers or args.hours) else ""
                print(f"  {v['id']:14} {when:11} {mins:5.1f}m {who} {v['title'][:52]}")

    if args.json:
        print(json.dumps(everything, indent=2))
    elif args.hours and not everything:
        print(f"\nnothing uploaded in the last {args.hours:g}h")
    return 0


if __name__ == "__main__":
    sys.exit(main())
