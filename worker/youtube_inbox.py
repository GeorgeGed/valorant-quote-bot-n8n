#!/usr/bin/env python3
"""Fetch new YouTube clips on George's Mac and leave them where the cloud quote desk can read them.

YouTube refuses every download from Google Cloud ("Sign in to confirm you're not a bot"), whichever
player client yt-dlp pretends to be. From a home connection the current yt-dlp works. So this does the
one part the cloud cannot: for each clip channel it lists recent uploads, and for any clip not already
in the bucket it saves the audio and the metadata the desk needs. That is the title, length, upload date
and description, because the credits line in the description decides who is speaking. The 05:30 Cloud
Run job reads them from the mounted bucket, transcribes, and cuts cards.

It never transcribes and never judges a clip. The JSON goes up after the audio, so a half-finished upload
is invisible to the desk. A launchd agent runs it every two hours while the Mac is awake.

  python3 worker/youtube_inbox.py              # fetch and upload
  python3 worker/youtube_inbox.py --dry-run    # list what would be fetched
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import video_sources  # noqa: E402

BUCKET = os.environ.get("VQD_STATE_BUCKET", "polymarketval-quote-state")
PREFIX = "youtube"
# The fetch list is config/video_sources.json, shared with the cloud job (13 Nov 2026: one list, so
# a source cannot be fetched and never read, or read and never fetched). PedroRomero1 left it on
# 9 November 2026. The bucket prefix stays "youtube/" for every platform: the job mounts it as is.
SOURCES = video_sources.load()
# 30, not 15: after a night asleep a busy channel (AloneVal posts four or five a day) has more
# new uploads than a 15-item listing shows. The flat listing is one cheap request either way.
PER_CHANNEL = int(os.environ.get("VQD_INBOX_PER_CHANNEL", "30"))
MIN_SECONDS = 45
MAX_SECONDS = int(os.environ.get("VQD_MAX_CLIP_SECONDS", "5400"))
# The window is "since this channel was last listed", not a fixed two days (18 Dec 2026). The Mac
# sleeps with the lid shut, and a fixed window silently dropped whatever went up while it slept if the
# sleep ran past the window. MAX_AGE_DAYS is the floor; the ceiling is the cloud's own window
# (VQD_CLIP_MAX_AGE_DAYS=3 on the job, clip_channels.inbox_entries): an older upload would be fetched
# only for the desk to ignore it, and the board drops YouTube cards three days after upload anyway.
MAX_AGE_DAYS = int(os.environ.get("VQD_INBOX_MAX_AGE_DAYS", "2"))
MAX_CATCHUP_DAYS = int(os.environ.get("VQD_INBOX_MAX_CATCHUP_DAYS", "3"))
STATE = Path(os.environ.get("VQD_INBOX_STATE", str(Path.home() / "vqd-data" / "youtube_inbox_state.json")))
# Homebrew's yt-dlp fell behind YouTube and got 403s on 15 September. uvx runs the current release
# with its bundled challenge solver, which Deno executes.
YTDLP = ["uvx", "--quiet", "--from", "yt-dlp[default]", "yt-dlp",
         "--js-runtimes", "deno", "--socket-timeout", "30"]


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1))
        tmp.replace(STATE)
    except OSError as exc:
        log(f"could not save {STATE}: {exc}")


def window_days(last_listed: str, now: datetime | None = None) -> int:
    """Days to look back for one channel: since it was last listed, plus a day, within the bounds."""
    now = now or datetime.now(timezone.utc)
    try:
        then = datetime.fromisoformat(last_listed)
    except (TypeError, ValueError):
        return MAX_CATCHUP_DAYS          # never listed (a new source): take what the desk can still use
    gap = (now - then).total_seconds() / 86400
    return int(min(MAX_CATCHUP_DAYS, max(MAX_AGE_DAYS, int(gap) + 1 + (gap % 1 > 0))))


def run(cmd: list[str], timeout: int = 600) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()
        raise RuntimeError(tail[-1] if tail else f"exit {proc.returncode}")
    return proc.stdout


def uploads(source: dict) -> list[dict]:
    """Recent uploads with id, length, title, page URL and (when knowable) upload date."""
    platform = source["platform"]
    fields = "%(id)s\t%(duration)s\t%(upload_date)s\t%(timestamp)s\t%(webpage_url)s\t%(playlist_channel_id)s\t%(title)s"
    # The flat listing has no dates on YouTube unless asked for an approximate one ("3 days ago"),
    # and without a date every recent upload was downloaded only to be thrown away as too old: fine
    # for four quiet channels, not for forty busy ones. The exact date is re-checked after download.
    extra = ["--extractor-args", "youtubetab:approximate_date"] if platform == "youtube" else []
    out = run(YTDLP + ["--flat-playlist", "--playlist-end", str(PER_CHANNEL), *extra, "--print", fields,
                       video_sources.page_url(source)], timeout=180)
    clips, channel_id = [], ""
    for line in out.splitlines():
        parts = line.split("\t", 6)
        if len(parts) != 7:
            continue
        vid, dur, udate, ts, page, chan, title = parts
        channel_id = channel_id or (chan if chan != "NA" else "")
        try:
            seconds = int(float(dur))
        except ValueError:
            seconds = 0
        date = udate if udate not in ("NA", "") else ""
        if not date and ts not in ("NA", ""):
            try:
                date = datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y%m%d")
            except (ValueError, OSError):
                date = ""
        if platform == "youtube":
            page = f"https://www.youtube.com/watch?v={vid}"
            key = vid
        else:
            key = f"{platform}-{vid}"
            if page in ("NA", ""):
                continue
        clips.append({"id": key, "seconds": seconds, "title": title, "url": page, "date": date})
    return clips


def already_uploaded(channel: str) -> set[str]:
    proc = subprocess.run(["gcloud", "storage", "ls", f"gs://{BUCKET}/{PREFIX}/{channel}/*.json"],
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        if "matched no objects" in proc.stderr:
            return set()
        raise RuntimeError(proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "gcloud ls failed")
    return {Path(line.strip()).stem for line in proc.stdout.splitlines() if line.strip().endswith(".json")}


def fetch(channel: str, clip: dict, workdir: Path, days: int = MAX_AGE_DAYS) -> dict:
    url = clip.get("url") or f"https://www.youtube.com/watch?v={clip['id']}"
    # Audio when the site offers it separately (YouTube); otherwise the smallest file that has
    # sound (a Twitch clip or a TikTok is one muxed video).
    out = run(YTDLP + ["--no-simulate", "--no-progress", "-j",
                       "-f", "bestaudio/worst[acodec!=none]/best",
                       "-o", str(workdir / f"{clip['id']}.%(ext)s"), url], timeout=1800)
    info = json.loads(out.strip().splitlines()[-1])
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y%m%d")
    upload = info.get("upload_date") or ""
    audio = next((p for p in workdir.glob(f"{clip['id']}.*")
                  if p.suffix not in (".json", ".part", ".ytdl")), None)
    if audio is None:
        raise RuntimeError("yt-dlp finished but wrote no audio")
    if upload and upload < cutoff:
        audio.unlink(missing_ok=True)
        return None
    meta = {
        "id": clip["id"],
        "channel": channel,
        "title": info.get("title") or clip["title"],
        "seconds": int(float(info.get("duration") or clip["seconds"] or 0)),
        "description": info.get("description") or "",
        "uploadDate": info.get("upload_date") or "",
        "audio": audio.name,
        # The page the audio came from: the cloud uses it as the card's source link and as the
        # audio cache key, so non-YouTube sources never send the job to YouTube.
        "url": url,
        "fetchedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    meta_path = workdir / f"{clip['id']}.json"
    meta_path.write_text(json.dumps(meta, indent=1))
    dest = f"gs://{BUCKET}/{PREFIX}/{channel}/"
    run(["gcloud", "storage", "cp", str(audio), dest], timeout=900)
    run(["gcloud", "storage", "cp", str(meta_path), dest], timeout=120)   # last: the JSON says "ready"
    audio.unlink(missing_ok=True)
    meta_path.unlink(missing_ok=True)
    return meta


def publish_source_list() -> None:
    """Put the list this Mac fetches next to the audio, where the cloud job reads it (video_sources)."""
    src = video_sources.CONFIG
    if not src.is_file():
        return
    try:
        run(["gcloud", "storage", "cp", str(src), f"gs://{BUCKET}/{PREFIX}/_sources.json"], timeout=120)
    except Exception as exc:  # noqa: BLE001 - the job falls back to its own copy
        log(f"could not publish the source list: {str(exc)[:200]}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="list what would be fetched and stop")
    ap.add_argument("--channels", nargs="*", default=None,
                    help="only these source folders (default: every source in config/video_sources.json)")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many fetches (testing)")
    args = ap.parse_args()

    sources = [s for s in SOURCES if not args.channels or s["folder"] in args.channels]
    if not args.dry_run:
        publish_source_list()
    state = load_state()
    listed = state.setdefault("listedAt", {})
    fetched = failed = 0
    with tempfile.TemporaryDirectory(prefix="yt-inbox-") as tmp:
        workdir = Path(tmp)
        for source in sources:
            channel = source["folder"]
            started = datetime.now(timezone.utc)
            days = window_days(listed.get(channel, ""), started)
            cutoff = (started - timedelta(days=days)).strftime("%Y%m%d")
            try:
                clips = uploads(source)
                have = already_uploaded(channel)
            except Exception as exc:  # noqa: BLE001 - one source cannot stop the rest
                log(f"{channel}: lookup failed: {str(exc)[:200]}")
                failed += 1
                continue
            new = [c for c in clips if c["id"] not in have and MIN_SECONDS <= c["seconds"] <= MAX_SECONDS]
            # Known-old uploads are dropped BEFORE downloading; an unknown date is fetched and checked.
            # One day of slack: YouTube's listing date is approximate. fetch() checks the exact date.
            slack = (datetime.strptime(cutoff, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
            fresh = [c for c in new if not c["date"] or c["date"] >= slack]
            log(f"{channel}: {len(clips)} recent, {len(new)} new, {len(fresh)} inside {days} days")
            channel_failed = False
            for clip in fresh:
                if args.limit and fetched >= args.limit:
                    break
                if args.dry_run:
                    log(f"  would fetch {clip['id']} {clip['seconds']}s {clip['date'] or '?'} {clip['title'][:60]}")
                    continue
                try:
                    meta = fetch(channel, clip, workdir, days)
                    if meta is None:
                        log(f"  skipped {clip['id']}: uploaded more than {days} days ago")
                        continue
                    fetched += 1
                    log(f"  saved {clip['id']} {meta['seconds']}s {meta['title'][:60]}")
                except Exception as exc:  # noqa: BLE001 - try the next clip
                    failed += 1
                    channel_failed = True
                    log(f"  failed {clip['id']}: {str(exc)[:200]}")
            # Only a channel whose every upload was fetched moves its watermark, so a failed or
            # interrupted fetch is retried next time with the window still reaching back to it.
            if not args.dry_run and not channel_failed and not args.limit:
                listed[channel] = started.isoformat(timespec="seconds")
                save_state(state)
    log(f"done: {fetched} fetched, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
