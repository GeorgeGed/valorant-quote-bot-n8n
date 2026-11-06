#!/usr/bin/env python3
"""One night's cards, end to end.

    python worker/nightly_run.py                  # last 30h, everything
    python worker/nightly_run.py --hours 48
    python worker/nightly_run.py --skip-twitch    # clips only
    python worker/nightly_run.py --evergreen      # also build an evergreen deck

Every step here was assembled by hand three times in one day, and each rebuild
hit a different bug that this script now encodes:

  * Clips were pulled without checking dates, so a run went out on three-week
    old material. --hours is mandatory here, not optional.
  * Clips ran as --streamer youtube, producing cards bylined "🎙️ youtube on"
    with a credit reading "[youtube Stream]". The speaker is read from the
    title.
  * The batch flag is --output, not --save-json. A typo failed ten videos
    identically before anyone noticed.
  * Artifacts went to /tmp, which macOS wipes overnight. They go to
    ~/vqd-data now.

Nothing here posts. It writes a deck and opens it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import clip_channels as curated_clips
from verified_render import rendered_card_count
from on_demand import _stop_and_reap

WORKER = Path(__file__).parent
DATA = Path.home() / "vqd-data" / "batches"
DECKS = Path.home() / "vqd-clips"
PY = sys.executable
WORK_DIR = Path(os.environ.get("VQD_WORK_DIR", "/tmp"))

INTERVIEW_OR_QA_TITLE = re.compile(
    r"\b(?:interview(?:s|ed|ing)?|q\s*(?:&|and)\s*a|"
    r"questions?\s*(?:&|and)\s*answers?|ask me anything|ama)\b",
    re.I,
)


def _safe_int(value: object, default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def run(
    args: list,
    quiet: bool = False,
    timeout_seconds: int = 7200,
) -> subprocess.CompletedProcess:
    """Run a worker script. Args are stringified so callers can pass Paths."""
    argv = [str(a) for a in args]
    if not quiet:
        print(f"  $ {Path(argv[1]).name} ...", flush=True)
    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(argv, 127, "", str(exc))
    try:
        stdout, stderr = proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        stdout = _stop_and_reap(proc)
        return subprocess.CompletedProcess(
            argv, 124, stdout, f"timed out after {timeout_seconds}s")
    except BaseException:
        _stop_and_reap(proc)
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def clip_jobs(hours: float, limit: int) -> list[dict]:
    """Aug-31-style clips: recent, dated, with a speaker read from the title."""
    done = run([PY, WORKER / "youtube_sources.py", "--hours", hours,
                "--limit", limit, "--json"], quiet=True)
    try:
        videos = json.loads(done.stdout or "[]")
    except json.JSONDecodeError:
        print("  could not read the clip listing", file=sys.stderr)
        return []
    # A clip whose speaker cannot be read would be bylined wrongly, which is
    # worse than skipping it. Only the editor-approved re-cut channels belong
    # in this fast lane; interviews are not news.
    eligible = [
        video for video in videos
        if (video.get("speaker")
            and video.get("channel") in curated_clips.CHANNELS)
            and not INTERVIEW_OR_QA_TITLE.search(video.get("title") or "")
    ]

    def priority(video: dict) -> tuple[int, int, int, int, int]:
        return curated_clips.candidate_priority({
            "host": video.get("speaker") or "",
            "clip": {
                "title": video.get("title") or "",
                "channel": video.get("channel") or "",
                "position": -_safe_int(video.get("uploadedTs")),
                "seconds": _safe_int(video.get("durationSeconds")),
            },
        })

    return sorted(eligible, key=priority)


def twitch_jobs(hours: float) -> list[str]:
    done = run([PY, WORKER / "find_recent_vods.py", "--hours", hours,
                "--min-minutes", 45], quiet=True)
    jobs = []
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) > 5 and parts[-1].startswith("https://www.twitch.tv/"):
            jobs.append(f"{parts[1]}:{parts[-1].rsplit('/', 1)[-1]}")
    return jobs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=float, default=30)
    parser.add_argument("--limit", type=int, default=12,
                        help="videos to consider per channel")
    parser.add_argument("--skip-twitch", action="store_true")
    parser.add_argument("--skip-clips", action="store_true")
    parser.add_argument("--per-streamer", type=int, default=12)
    parser.add_argument("--tag", default=datetime.now().strftime("%b%d").lower())
    args = parser.parse_args()

    DATA.mkdir(parents=True, exist_ok=True)
    DECKS.mkdir(parents=True, exist_ok=True)
    batches: list[Path] = []

    if not args.skip_clips:
        print(f"clips uploaded in the last {args.hours:g}h:")
        jobs = clip_jobs(args.hours, args.limit)
        for video in jobs:
            print(f"  {video['speaker']:12} {video['title'][:56]}")
        for video in jobs:
            out = DATA / f"{args.tag}-{video['id']}.json"
            if out.exists():
                batches.append(out)
                continue
            produced = run([PY, WORKER / "pipeline.py", video["url"],
                            "--streamer", video["speaker"], "--dry-run",
                            "--title", video["title"], "--output", out], quiet=True)
            if produced.returncode != 0 or not out.is_file():
                out.unlink(missing_ok=True)
                print(f"clip producer failed: {(produced.stderr or produced.stdout)[-300:]}",
                      file=sys.stderr)
                return 1
            batches.append(out)
        print(f"  -> {len(batches)} clip batch(es)\n")

    if not args.skip_twitch:
        vods = twitch_jobs(args.hours)
        print(f"twitch VODs in the last {args.hours:g}h: {len(vods)}")
        for job in vods:
            print(f"  {job}")
        if vods:
            expected = [
                WORK_DIR / f"c-{job.split(':', 1)[0]}-{job.split(':', 1)[1]}.json"
                for job in vods
            ]
            transcripts = [
                WORK_DIR / f"n-{job.split(':', 1)[0]}-{job.split(':', 1)[1]}.json"
                for job in vods
            ]
            for artifact in [*expected, *transcripts]:
                artifact.unlink(missing_ok=True)
            produced = run([
                PY, WORKER / "run_batch.py", "--workers", 1, "--vods", *vods,
            ])
            if produced.returncode != 0:
                print(f"twitch producer failed: {(produced.stderr or produced.stdout)[-300:]}",
                      file=sys.stderr)
                return 1
            missing = [path for path in expected if not path.is_file()]
            if missing:
                print(
                    "twitch producer wrote no current batch: "
                    + ", ".join(path.name for path in missing),
                    file=sys.stderr,
                )
                return 1
            batches.extend(expected)
        print()

    if not batches:
        print("nothing to build a deck from")
        return 1

    merged = DATA / f"{args.tag}.json"
    enriched = DATA / f"{args.tag}-full.json"
    deck = DECKS / f"{args.tag}.html"
    for artifact in (merged, enriched):
        artifact.unlink(missing_ok=True)

    collected = run([
        PY, WORKER / "collect_batches.py", *batches, "--out", merged,
        "--per-streamer", args.per_streamer,
    ])
    if collected.returncode != 0 or not merged.is_file():
        print(f"collection failed: {(collected.stderr or collected.stdout)[-300:]}",
              file=sys.stderr)
        return 1

    enriched_run = run([PY, WORKER / "enrich_cards.py", merged, "--out", enriched])
    if enriched_run.returncode != 0 or not enriched.is_file():
        print(f"enrichment failed: {(enriched_run.stderr or enriched_run.stdout)[-300:]}",
              file=sys.stderr)
        return 1

    rendered = run([
        PY, WORKER / "verified_render.py", enriched, "--out", deck,
        "--transcripts-glob", str(WORK_DIR / "n-*.json"),
        *[item for batch in batches for item in ("--transcript", batch)],
        # 320, not 200: the deck shows each photograph at about 290px, so a
        # 200px thumbnail is upscaled and soft exactly where the frame has
        # to be judged.
        "--only-complete", "--thumb-width", 320, "--with-images",
    ])
    if rendered.returncode != 0 or not deck.is_file():
        print(f"verified render failed: {(rendered.stderr or rendered.stdout)[-300:]}",
              file=sys.stderr)
        return 1

    cards = rendered_card_count(deck)
    if cards <= 0:
        print("verified render produced no publishable cards", file=sys.stderr)
        return 1
    print(f"\n{cards} cards -> {deck}")
    try:
        opened = subprocess.run(
            ["open", "-a", "Google Chrome", str(deck)],
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1
    return 0 if opened.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
