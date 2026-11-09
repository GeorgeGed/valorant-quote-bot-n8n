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
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

BUCKET = os.environ.get("VQD_STATE_BUCKET", "polymarketval-quote-state")
PREFIX = "youtube"
# The launchd agent sets no environment, so this default IS the Mac's fetch list.
# PedroRomero1 left it on 9 November 2026; without that the Mac would keep paying
# for ~34 hours a season of audio the cloud no longer reads.
CHANNELS = [c.strip() for c in os.environ.get(
    "VQD_CLIP_CHANNELS", "AloneVal,ValoCook,newsval,alotalksesports").split(",") if c.strip()]
PER_CHANNEL = int(os.environ.get("VQD_INBOX_PER_CHANNEL", "15"))
MIN_SECONDS = 45
MAX_SECONDS = int(os.environ.get("VQD_MAX_CLIP_SECONDS", "5400"))
# Two days here, one day in the cloud filter: a clip uploaded late last night is still eligible at 05:30,
# and nothing older is downloaded at all.
MAX_AGE_DAYS = int(os.environ.get("VQD_INBOX_MAX_AGE_DAYS", "2"))
# Homebrew's yt-dlp fell behind YouTube and got 403s on 15 September. uvx runs the current release
# with its bundled challenge solver, which Deno executes.
YTDLP = ["uvx", "--quiet", "--from", "yt-dlp[default]", "yt-dlp",
         "--js-runtimes", "deno", "--socket-timeout", "30"]


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def run(cmd: list[str], timeout: int = 600) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()
        raise RuntimeError(tail[-1] if tail else f"exit {proc.returncode}")
    return proc.stdout


def uploads(channel: str) -> list[dict]:
    out = run(YTDLP + ["--flat-playlist", "--playlist-end", str(PER_CHANNEL),
                       "--print", "%(id)s\t%(duration)s\t%(title)s",
                       f"https://www.youtube.com/@{channel}/videos"], timeout=180)
    clips = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        try:
            seconds = int(float(parts[1]))
        except ValueError:
            seconds = 0
        clips.append({"id": parts[0], "seconds": seconds, "title": parts[2]})
    return clips


def already_uploaded(channel: str) -> set[str]:
    proc = subprocess.run(["gcloud", "storage", "ls", f"gs://{BUCKET}/{PREFIX}/{channel}/*.json"],
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        if "matched no objects" in proc.stderr:
            return set()
        raise RuntimeError(proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "gcloud ls failed")
    return {Path(line.strip()).stem for line in proc.stdout.splitlines() if line.strip().endswith(".json")}


def fetch(channel: str, clip: dict, workdir: Path) -> dict:
    url = f"https://www.youtube.com/watch?v={clip['id']}"
    out = run(YTDLP + ["--no-simulate", "--no-progress", "-j", "-f", "bestaudio/best",
                       "-o", str(workdir / f"{clip['id']}.%(ext)s"), url], timeout=1800)
    info = json.loads(out.strip().splitlines()[-1])
    cutoff = (datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)).strftime("%Y%m%d")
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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="list what would be fetched and stop")
    ap.add_argument("--channels", nargs="*", default=CHANNELS)
    ap.add_argument("--limit", type=int, default=0, help="stop after this many fetches (testing)")
    args = ap.parse_args()

    fetched = failed = 0
    with tempfile.TemporaryDirectory(prefix="yt-inbox-") as tmp:
        workdir = Path(tmp)
        for channel in args.channels:
            try:
                clips = uploads(channel)
                have = already_uploaded(channel)
            except Exception as exc:  # noqa: BLE001 - one channel cannot stop the rest
                log(f"@{channel}: lookup failed: {str(exc)[:200]}")
                failed += 1
                continue
            new = [c for c in clips if c["id"] not in have and MIN_SECONDS <= c["seconds"] <= MAX_SECONDS]
            log(f"@{channel}: {len(clips)} recent, {len(new)} new to fetch")
            for clip in new:
                if args.limit and fetched >= args.limit:
                    break
                if args.dry_run:
                    log(f"  would fetch {clip['id']} {clip['seconds']}s {clip['title'][:60]}")
                    continue
                try:
                    meta = fetch(channel, clip, workdir)
                    if meta is None:
                        log(f"  skipped {clip['id']}: uploaded more than {MAX_AGE_DAYS} days ago")
                        continue
                    fetched += 1
                    log(f"  saved {clip['id']} {meta['seconds']}s {meta['title'][:60]}")
                except Exception as exc:  # noqa: BLE001 - try the next clip
                    failed += 1
                    log(f"  failed {clip['id']}: {str(exc)[:200]}")
    log(f"done: {fetched} fetched, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
