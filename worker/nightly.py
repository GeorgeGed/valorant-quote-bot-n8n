#!/usr/bin/env python3
"""One night, one deck, one link. The Cloud Run Job entry point.

The desk used to run a five-minute cycle forever. In the cloud it runs once, at
05:30 London, and the only thing anyone sees is a link at 09:00. So this module
does three things and then exits:

  1. one complete orchestration cycle with no settle wait, because every stream
     it cares about ended hours ago;
  2. a forced delivery, which builds, verifies and authorizes the deck;
  3. an upload of that exact deck to Cloud Storage, plus a manifest the n8n
     morning workflow reads to post the link.

It never decides what a quote says, who said it, or whether it may ship. Those
gates stay where they are. A failure here leaves the deck unpublished and the
job exit code non-zero, which is what the morning workflow reports.

  python -m worker.nightly            # the whole night
  python -m worker.nightly --publish-only   # re-upload the deck already built
  python -m worker.nightly --cycle    # daytime: process what finished, build nothing

The --cycle runs exist because one run a day was the ceiling on volume. New VODs could only start between
05:30 and 07:30, about six on a good night, and on 18 September the deck carried three cards. Streams end
all day; the daytime runs pick them up as they finish and the morning deck reads their batches.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import live_watch as lw  # noqa: E402

log = logging.getLogger("nightly")

BUCKET = os.environ.get("VQD_DECK_BUCKET", "polymarketval-decks")
DECK_PREFIX = os.environ.get("VQD_DECK_PREFIX", "decks")
# The bucket deletes objects after this many days; the manifest says the same date
# so the morning message can tell the reader when the link dies.
DECK_TTL_DAYS = int(os.environ.get("VQD_DECK_TTL_DAYS", "7"))
# No new VOD starts after this London time, so the deck is built and published before the 09:00 link.
# The job sets VQD_LAST_VOD_START=07:30.
#
# The last VOD still has to finish after that, then the deck is built, then the state is pushed, and all of
# that can overrun the job's own 12300-second limit on a festival night. On 11 December four twelve-hour
# watch parties ran 05:39-08:07, the deck build took 45 minutes for 287 cards, and the task was killed three
# minutes into the render at 08:55. So the 05:30 scheduler (quote-deck-0530) asks for six hours in its
# request body, {"overrides":{"timeout":"21600s"}}, which ends by 11:30, well before the 14:00 cycle. The
# daytime cycles keep the job's 3h25m.
LAST_VOD_START = os.environ.get("VQD_LAST_VOD_START", "07:45")
# The morning run used to look at Twitch once, at about 05:40, and build the deck from what had finished
# by then: a stream that ended at 06:10 waited for the 14:00 cycle and the next day's deck. George, 19 Dec
# 2026: "finish it at 7am GMT and then make sure it's ready by 9am". So the run looks again every this
# many minutes and keeps working until LAST_VOD_START (07:00 in the job), then builds the deck. 0 turns
# the loop off (a midday rebuild, which should not wait for a morning that has passed).
MORNING_POLL_MINUTES = float(os.environ.get("VQD_MORNING_POLL_MINUTES", "10"))
# After the loop, the YouTube pass runs again for uploads since the first one, unless the last VOD has
# already run this far past LAST_VOD_START: the deck comes first.
SECOND_YOUTUBE_PASS_LATEST_MINUTES = 20
# When the morning run's VOD work must be done (London), so the deck is published by about 08:30 and
# the Quote Desk refresh at 08:35 shows it before 09:00. The deck build is about 23 seconds a card (25
# minutes for 59 cards on 19 Dec 2026), so an hour covers some 150. A run that starts after this time
# (a manual rerun) has no deadline.
WORK_UNTIL = os.environ.get("VQD_WORK_UNTIL", "07:30")


def morning_deadline(now: datetime | None = None) -> datetime | None:
    """Today's WORK_UNTIL in UTC, or None when the run started after it."""
    london = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("Europe/London"))
    hour, minute = (int(part) for part in WORK_UNTIL.split(":"))
    until = london.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return until.astimezone(timezone.utc) if london < until else None


# The job's disk dies with the execution, so the desk's memory lives on a mounted bucket and is
# copied in and out around the run. SQLite over a network mount is asking for a corrupt database;
# a copy either side is boring and safe.
STATE_MIRROR = Path(os.environ.get("VQD_STATE_MIRROR", "/state"))
# work holds transcripts and card batches. Without it the 05:30 run cannot see cards an evening run made,
# and it pays to transcribe the same VOD a second time.
STATE_FILES = ["desk.db", "vqd-data", "work", "vqd-images/cache/photos"]
# THE PHOTO CACHE IS MEMORY TOO, AND LEAVING IT OUT IS WHAT KEEPS GETTING THE DESK BLOCKED.
#
# The Flickr client caches every photo it downloads under $HOME/vqd-images/cache/photos, keyed by
# photo id, and checks it before fetching (worker/hermes_images/flickr.py). On Cloud Run $HOME is
# /data, which dies with the execution — and this list, which decides what survives, did not mention
# it. So every nightly run started with an empty cache and re-downloaded every photo it walked:
# hundreds, a second apart, from forty candidates per search, all from one shared Cloud Run address.
# On 29 September that burst earned a CloudFront block on the address that lasted thirteen hours and
# cost a night's deck. Keeping the cache means the same photo is fetched once ever, not once a night.
# Pruned by _prune_photo_cache below so the bucket does not grow for ever.
PHOTO_CACHE = "vqd-images/cache/photos"
PHOTO_CACHE_DAYS = float(os.environ.get("VQD_PHOTO_CACHE_DAYS", "45"))
# A daytime run stops starting VODs this long after it begins, so it finishes inside the job's three-hour
# timeout and before the next scheduled run pulls the state.
CYCLE_BUDGET_MINUTES = int(os.environ.get("VQD_CYCLE_BUDGET_MINUTES", "120"))
# Two runs over one state copy is a lost update: each pushes its own desk.db and the second erases the
# first's VODs. The schedule keeps them apart; this marker covers a run that overruns it.
CYCLE_LOCK = "cycle.lock"
# How far back a --deliver-only rebuild looks for batches.
DELIVER_ONLY_WINDOW_HOURS = float(os.environ.get("VQD_DELIVER_ONLY_HOURS", "24"))
# Longer than the job's own timeout (3h25m), so a run still working when the next one fires is seen as
# working: a VOD download alone is allowed an hour.
CYCLE_LOCK_MAX_AGE = timedelta(minutes=int(os.environ.get("VQD_CYCLE_LOCK_MINUTES", "210")))
# A DAYTIME RUN'S VODS MUST FINISH INSIDE THE JOB'S TIMEOUT, NOT ONLY START.
#
# drain_everything stops starting VODs CYCLE_BUDGET_MINUTES in, but the VOD started at minute 119 read a
# whole section: twelve hours took about two, so the run met its 12300 s limit mid-VOD or mid-save, and a
# run killed before its save keeps nothing. 20 Dec 2026: the 17:00 cycle was stopped at 18:01 for that
# reason, its Shanks section half read. The cycle now has a work deadline like the morning run's: a VOD
# started late reads only the part of itself that fits, and its section rule queues the rest.
CYCLE_WORK_MINUTES = int(os.environ.get("VQD_CYCLE_WORK_MINUTES", str(CYCLE_BUDGET_MINUTES + 30)))
# When a cycle must be finished, save included. The cycles fire three hours apart and one that finds the
# last still holding the lock stands down, so a run past 180 minutes costs the next one whole; the job's
# own limit (12300 s) is later still.
CYCLE_END_MINUTES = int(os.environ.get("VQD_CYCLE_END_MINUTES", "172"))
# SAME-DAY TOP-UPS (VQD_DECK_TOP_UP=1).
#
# The morning deck was the day's only deck: a stream that finished at 10:00 reached the desk the next
# morning. 20 Dec 2026, George: Shanks, Zikz, Sentinels and smthlikeyou11 had streamed and were not in it.
# A daytime cycle that cut new cards now rebuilds that day's deck with them, published under the same
# day, so decks/<day>.json and latest.json grow through the day. Every card already in the published deck
# must come back with the same id and text (the Quote Desk's "used" marks hang on them); if one would not,
# the old deck stays up and the delivery stamps are put back, so the new cards go to the next deck
# instead. After midnight there is no top-up: the next deck is the morning's.
TOP_UP = os.environ.get("VQD_DECK_TOP_UP", "") not in ("", "0")
# A rebuild is the whole day's deck again: enrich took 10-21 s a card (1090 s for 109 cards on 20 Dec,
# 2182 s for 194 on the 19th), collect 1.5-5 min, render 1-4. A cycle that will top up therefore stops
# starting VODs at TOP_UP_BUDGET_MINUTES and stops them at TOP_UP_WORK_MINUTES, leaving the build about
# an hour, and a top-up that would still not fit before CYCLE_END_MINUTES less the save is not started:
# its cards wait for the next deck.
TOP_UP_BUDGET_MINUTES = int(os.environ.get("VQD_TOP_UP_BUDGET_MINUTES", "90"))
TOP_UP_WORK_MINUTES = int(os.environ.get("VQD_TOP_UP_WORK_MINUTES", "100"))
TOP_UP_SAVE_MINUTES = float(os.environ.get("VQD_TOP_UP_SAVE_MINUTES", "10"))
TOP_UP_FIXED_MINUTES = float(os.environ.get("VQD_TOP_UP_FIXED_MINUTES", "10"))
TOP_UP_SECONDS_PER_CARD = float(os.environ.get("VQD_TOP_UP_SECONDS_PER_CARD", "11"))

# The image's entrypoint makes these folders, but a Cloud Run Job that sets `command` replaces the
# entrypoint, so in the cloud nothing did. On 15 September that cost a whole night: every chunk of
# johnqt's VOD transcribed, then the transcript write failed on a missing /data/work, three times.
RUNTIME_DIRS = [
    os.environ.get("VQD_WORK_DIR", "/data/work"),
    os.path.join(os.environ.get("VQD_DATA_DIR", "/data/vqd-data"), "batches"),
    os.path.join(os.environ.get("VQD_DATA_DIR", "/data/vqd-data"), "orchestrator", "logs"),
    "/data/vqd-clips",
    os.path.join(os.environ.get("HOME", "/data"), ".cache", "vqd-audio"),
]


def prepare_dirs() -> None:
    """Do the entrypoint's job when the entrypoint was skipped. Cloud only: /data is not a Mac path."""
    if not os.environ.get("VQD_CLOUD"):
        return
    for name in RUNTIME_DIRS:
        Path(name).mkdir(parents=True, exist_ok=True)


# COPYING THE STATE WAS A QUARTER OF EVERY DAYTIME RUN.
#
# shutil.copytree copies one file at a time and rewrites every one of them. Over the bucket mount each file
# costs about a fifth of a second whatever its size, so the restore took 11 minutes and the save 37 (20 of
# them rewriting ~5,800 cached photos that had not changed) on 20 Dec 2026: 48 of a cycle's 205 minutes,
# while a queue of streams waited. The copy now runs SYNC_WORKERS files at a time, and the save skips a
# file the bucket already holds unchanged: the same size and the same modification time, which the restore
# kept (copy2) and the save sets again. Any doubt copies the file, as before.
SYNC_WORKERS = max(1, int(os.environ.get("VQD_SYNC_WORKERS", "16")))
# The records of what is done go back to the bucket LAST: the cards and transcripts first. A save cut short
# after the records would leave the bucket saying a VOD is done while its cards are missing, and nothing
# would ever read it again. Cut short before them, the next run reads the VOD again and finds its
# transcript, as after a checkpoint.
PUSH_ORDER = ["work", "vqd-images/cache/photos", "vqd-data", "desk.db"]


def _unchanged(source: os.stat_result, target: Path) -> bool:
    """True when the target already holds this file: same size, modification time within a second."""
    try:
        held = target.stat()
    except OSError:
        return False
    return held.st_size == source.st_size and abs(held.st_mtime - source.st_mtime) < 1.0


def _sync(src: Path, dst: Path, *, label: str, skip_unchanged: bool = False) -> dict:
    """Copy a file or a folder tree, SYNC_WORKERS files at a time. Raises shutil.Error if any file failed."""
    import shutil
    from concurrent.futures import ThreadPoolExecutor

    if not src.exists():
        log.info("%s: nothing to copy from %s", label, src)
        return {"copied": 0, "unchanged": 0}
    dst.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    if not src.is_dir():
        if skip_unchanged and _unchanged(src.stat(), dst):
            log.info("%s: %s unchanged", label, dst)
            return {"copied": 0, "unchanged": 1}
        shutil.copy2(src, dst)
        log.info("%s: %s -> %s", label, src, dst)
        return {"copied": 1, "unchanged": 0}

    pairs: list[tuple[Path, Path]] = []
    # Like copytree: every folder is made, even an empty one, and a linked folder is copied as a folder.
    for root, _dirs, files in os.walk(src, followlinks=True):
        here = Path(root)
        there = dst / here.relative_to(src)
        there.mkdir(parents=True, exist_ok=True)
        pairs.extend((here / name, there / name) for name in files)

    def copy_one(pair: tuple[Path, Path]) -> tuple[bool, int]:
        source, target = pair
        stat = source.stat()
        if skip_unchanged and _unchanged(stat, target):
            return False, 0
        shutil.copy2(source, target)
        return True, stat.st_size

    copied = unchanged = size = 0
    errors: list[tuple[str, str, str]] = []
    with ThreadPoolExecutor(max_workers=SYNC_WORKERS) as pool:
        futures = [(pool.submit(copy_one, pair), pair) for pair in pairs]
        for future, (source, target) in futures:
            try:
                did, nbytes = future.result()
            except OSError as exc:
                errors.append((str(source), str(target), str(exc)))
                continue
            if did:
                copied += 1
                size += nbytes
            else:
                unchanged += 1
    log.info("%s: %s -> %s (%d copied, %.1f MB, %d unchanged, %.0fs)", label, src, dst, copied,
             size / 1e6, unchanged, time.monotonic() - started)
    if errors:
        raise shutil.Error(errors)
    return {"copied": copied, "unchanged": unchanged}


def pull_state() -> None:
    """Bring last night's memory onto local disk before anything runs."""
    if not STATE_MIRROR.is_dir():
        return
    home = Path(os.environ.get("HOME", "/data"))
    for name in STATE_FILES:
        _sync(STATE_MIRROR / name, home / name, label="restore")


def _prune_photo_cache() -> None:
    """Drop cached photos nothing has wanted in PHOTO_CACHE_DAYS, before they are saved."""
    home = Path(os.environ.get("HOME", "/data"))
    for folder in (home / PHOTO_CACHE, STATE_MIRROR / PHOTO_CACHE):
        if not folder.is_dir():
            continue
        cutoff = time.time() - PHOTO_CACHE_DAYS * 86400
        dropped = kept = 0
        for photo in folder.glob("*.jpg"):
            try:
                if photo.stat().st_mtime < cutoff:
                    photo.unlink()
                    dropped += 1
                else:
                    kept += 1
            except OSError:
                continue
        if dropped or kept:
            log.info("photo cache %s: kept %d, dropped %d older than %.0f days",
                     folder, kept, dropped, PHOTO_CACHE_DAYS)


def push_state() -> None:
    """Put it back, so tomorrow knows what tonight did."""
    if not STATE_MIRROR.is_dir():
        return
    _prune_photo_cache()
    home = Path(os.environ.get("HOME", "/data"))
    names = [name for name in PUSH_ORDER if name in STATE_FILES]
    names += [name for name in STATE_FILES if name not in names]
    for name in names:
        _sync(home / name, STATE_MIRROR / name, label="save", skip_unchanged=True)


# What the checkpoint saves: the slow part of a night, its transcripts and card batches (work) and the photo
# cache. Never the records of what is done (desk.db, live_state.json, clips_seen.json, the rest of vqd-data).
CHECKPOINT_FILES = ["work", PHOTO_CACHE]


def checkpoint_state(since: datetime) -> dict:
    """Save the night's transcripts, cards and photos before the deck build can lose them.

    push_state runs once, at the very end, and copies all 7.6 GB back (about 22 minutes). On 11 December the
    05:30 run transcribed four twelve-hour watch parties (05:39-08:07) and was killed during the deck build,
    so none of it reached the bucket and every one of those VODs had to be transcribed again.

    Only CHECKPOINT_FILES are copied, and only files modified since the run began. pull_state's copies keep
    their original times, so that is exactly tonight's work, in seconds. The records of what is done stay as
    they were. If the run then dies, the bucket still lists these VODs as to do: the next cycle does them
    again, finds each transcript already there (run_batch skips transcription when one covers the VOD), cuts
    the cards in minutes, and stamps them in time for the next morning's deck, as before. Saving the records
    too would mark the VODs done at 06:00-08:00, before the next deck's 13:00 window, so their cards would
    reach no deck at all. The full push still follows.
    """
    import shutil

    if not STATE_MIRROR.is_dir():
        return {"skipped": "no state mirror"}
    home = Path(os.environ.get("HOME", "/data"))
    # A second of slack: some filesystems keep whole-second times.
    cutoff = since.timestamp() - 1
    started = time.time()
    files = size = failed = 0
    for name in CHECKPOINT_FILES:
        root = home / name
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
                if stat.st_mtime < cutoff:
                    continue
                target = STATE_MIRROR / name / path.relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
            except OSError as exc:
                log.warning("checkpoint: could not save %s: %s", path, exc)
                failed += 1
                continue
            files += 1
            size += stat.st_size
    log.info("checkpoint: saved %d file(s) changed since %s (%.1f MB) in %.0fs, %d failed",
             files, since.astimezone(timezone.utc).strftime("%H:%M"), size / 1e6, time.time() - started,
             failed)
    return {"files": files, "mb": round(size / 1e6, 1), "failed": failed}


def _bucket():
    from google.cloud import storage  # imported here so local runs need no cloud libs

    return storage.Client().bucket(BUCKET)


def publish(deck: Path, *, built_at: datetime, day: str | None = None) -> dict:
    """Upload the authorized deck and the manifest. Returns what n8n needs.

    `day` names the deck (decks/<day>.html); by default built_at's UTC date. A daytime top-up passes the
    morning deck's day, so a rebuild that finishes after midnight still replaces that day's deck.
    """
    day = day or built_at.astimezone(timezone.utc).strftime("%Y-%m-%d")
    name = f"{DECK_PREFIX}/{day}.html"
    bucket = _bucket()

    blob = bucket.blob(name)
    blob.cache_control = "no-store"
    blob.upload_from_filename(str(deck), content_type="text/html; charset=utf-8")

    # The same cards as data, beside the page. A board can read this without
    # downloading a 118 MB HTML file and scraping it, which is what counting
    # them has meant until now (lw.rendered_deck_counts parses the markup).
    # Best effort: a missing JSON must never stop the deck being published.
    cards_url = ""
    cards_json = deck.with_suffix(".json")
    if cards_json.is_file():
        try:
            json_name = f"{DECK_PREFIX}/{day}.json"
            json_blob = bucket.blob(json_name)
            json_blob.cache_control = "no-store"
            json_blob.upload_from_filename(
                str(cards_json), content_type="application/json; charset=utf-8")
            cards_url = f"https://storage.googleapis.com/{BUCKET}/{json_name}"
        except Exception as exc:  # noqa: BLE001 - the deck is what matters
            log.warning("cards json not published: %s", exc)

    cards, rendered, _ = lw.rendered_deck_counts(deck)
    manifest = {
        "date": day,
        "url": f"https://storage.googleapis.com/{BUCKET}/{name}",
        "cards": cards,
        "rendered": rendered,
        "built_at": built_at.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "expires_at": (built_at + timedelta(days=DECK_TTL_DAYS)).astimezone(timezone.utc)
        .isoformat(timespec="seconds"),
        "fingerprint": lw.deck_fingerprint(deck),
        "bytes": deck.stat().st_size,
        "cards_url": cards_url,
    }
    latest = bucket.blob("latest.json")
    latest.cache_control = "no-store"
    latest.upload_from_string(json.dumps(manifest, indent=1), content_type="application/json")
    log.info("published %s (%d cards, %.1f MB)", manifest["url"], cards, manifest["bytes"] / 1e6)
    return manifest


def newest_local_deck() -> Path | None:
    """The most recent deck this container built, for --publish-only."""
    decks = sorted(lw.DECK_DIR.glob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True)
    return decks[0] if decks else None


def drain_everything(until: datetime | None = None) -> dict:
    """Work through every queued and retryable VOD before the deck is built.

    One orchestration cycle gives the queue an hour, a budget written for a laptop that polls again five
    minutes later. The cloud job has no next poll before 09:00, so an hour meant a busy night processed a
    couple of streamers and left the rest queued: picking and choosing by accident. This keeps going until
    the queue is empty, nothing is making progress, or starting another VOD would make the link late.
    Anything left stays queued and is first in line tomorrow.

    `until` replaces the 07:30 cutoff for a daytime run, which has no link to make but does have a next run.
    """
    london = ZoneInfo("Europe/London")
    hour, minute = (int(part) for part in LAST_VOD_START.split(":"))
    done: list[str] = []
    rounds = 0
    while rounds < 30:
        state = lw.load_state()
        before = (len(state.get("queue", [])), len(state.get("failed", [])),
                  sum(f.get("attempts", 0) for f in state.get("failed", [])))
        if not before[0] and not before[1]:
            break
        now = datetime.now(london)
        if until is not None:
            cutoff = until.astimezone(london)
        else:
            cutoff = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if now >= cutoff:
            log.info("past %s London: leaving %d queued VOD(s) for the next run",
                     cutoff.strftime("%H:%M"), before[0])
            break
        done += lw.drain_queue(state, budget_seconds=(cutoff - now).total_seconds())
        # retry_failed does not watch the clock, so it only starts while there is still time for it.
        if datetime.now(london) < cutoff:
            done += lw.retry_failed(lw.load_state())
        rounds += 1
        state = lw.load_state()
        after = (len(state.get("queue", [])), len(state.get("failed", [])),
                 sum(f.get("attempts", 0) for f in state.get("failed", [])))
        if after == before:
            break
    left = lw.load_state()
    return {"rounds": rounds, "processed": len(done),
            "still_queued": len(left.get("queue", [])), "failed": len(left.get("failed", []))}


def keep_polling(client) -> dict:
    """Look for streams that have just ended and work them, until LAST_VOD_START (London).

    One look at 05:40 missed every stream that ended between then and the deck. A poll is a catch-up
    (VODs that finished unseen, and the unread rest of long ones) and a live check (who went offline);
    whatever it queues is drained at once. With nothing to do it sleeps MORNING_POLL_MINUTES. No VOD
    starts after LAST_VOD_START, so the deck follows the last one.
    """
    london = ZoneInfo("Europe/London")
    hour, minute = (int(part) for part in LAST_VOD_START.split(":"))
    polls = processed = 0
    if MORNING_POLL_MINUTES <= 0:
        return {"polls": 0, "processed": 0, "off": True}
    worked = True
    while True:
        now = datetime.now(london)
        cutoff = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if now >= cutoff:
            break
        if not worked:
            time.sleep(min(MORNING_POLL_MINUTES * 60, (cutoff - now).total_seconds()))
            if datetime.now(london) >= cutoff:
                break
        state = lw.load_state()
        try:
            lw.catch_up(client, state)
            lw.tick(client, state, 0)
        except Exception as exc:  # noqa: BLE001 - one failed look must not cost the deck
            log.warning("morning poll failed: %s", exc)
        polls += 1
        drained = drain_everything()
        processed += int(drained.get("processed") or 0)
        worked = bool(drained.get("processed"))
    log.info("morning polling: %d look(s), %d VOD(s) processed, stopped at %s London",
             polls, processed, LAST_VOD_START)
    return {"polls": polls, "processed": processed}


def youtube_pass() -> dict:
    """Clips from the YouTube channels, cut from audio the Mac fetched.

    The live desk runs this at 08:00, an hour before a laptop deck. The cloud job is done by then, so
    it runs here instead, before the long Twitch queue, where a 20-minute clip gets its turn early.
    """
    if not os.environ.get("VQD_YOUTUBE_INBOX"):
        return {"skipped": "VQD_YOUTUBE_INBOX is not set"}
    batches = lw.run_clip_prepass(lw.load_state())
    return {"batches": len(batches or [])}


def second_youtube_pass(now: datetime, latest: datetime) -> dict:
    """The clip pass again after the morning polling, inside what is left before the work deadline."""
    if now >= latest:
        return {"skipped": "deck first"}
    budget = lw.CLIP_PREPASS_MINUTES
    if lw.PROCESS_DEADLINE is not None:
        budget = min(budget, int((lw.PROCESS_DEADLINE - now).total_seconds() // 60))
    if budget < 5:
        return {"skipped": "deck first"}
    saved, lw.CLIP_PREPASS_MINUTES = lw.CLIP_PREPASS_MINUTES, budget
    try:
        return youtube_pass()
    finally:
        lw.CLIP_PREPASS_MINUTES = saved


def refresh_news_topics() -> str:
    """Ask the news desk what it has been reporting, before anything is ranked.

    The two desks are the same operation and were not speaking. The news desk knew Hush had shipped
    and knew every roster story of the fortnight; the quote deck, ranking streamers talking about
    exactly those things, scored it as ranked chatter. Run here so the night's ranking uses today's
    news rather than whenever the file was last touched by hand.

    Never fatal. A deck built on yesterday's topics is a good deck; no deck is not.
    """
    import subprocess  # noqa: PLC0415 - only this step shells out

    script = Path(__file__).with_name("refresh_news_topics.py")
    if not script.is_file():
        return "no refresher on this image"
    try:
        done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                              timeout=120, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"news topics not refreshed: {exc}"
    note = (done.stdout or done.stderr or "").strip().splitlines()
    return note[-1] if note else "news topics refreshed"


def run(publish_only: bool = False, deliver_only: bool = False) -> dict:
    started = datetime.now(timezone.utc)
    # The morning run holds the cycle lock too, so a daytime cycle that fires while it is still working (a
    # late rebuild, an overrun) stands down instead of copying the same state at the same time.
    stamp = _take_lock(started)
    try:
        return _run(started, publish_only, deliver_only)
    finally:
        _release_lock(stamp)


def _run(started: datetime, publish_only: bool, deliver_only: bool) -> dict:
    summary: dict = {"started_at": started.isoformat(timespec="seconds")}
    prepare_dirs()
    pull_state()
    summary["news_topics"] = refresh_news_topics()
    log.info("news topics: %s", summary["news_topics"])

    if publish_only:
        deck = newest_local_deck()
    elif deliver_only:
        # Build and publish the deck from what is ALREADY processed, skipping
        # the night's work. For the morning after a build failure: the cards
        # exist, the deck is late, and spending an hour transcribing fresh
        # VODs before publishing them makes it later. The daytime cycles pick
        # up whatever this skips.
        summary["mode"] = "deliver-only"
        # 24 hours of batches, measured from now rather than from the last delivery, so a rebuild after a
        # deck has already gone out still carries the whole night.
        deck = lw.deliver(lw.load_state(), force=True, window_hours=DELIVER_ONLY_WINDOW_HOURS)
    else:
        client_id = os.getenv("TWITCH_CLIENT_ID")
        secret = os.getenv("TWITCH_CLIENT_SECRET")
        if not client_id or not secret:
            raise SystemExit("TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET must be set")
        client = lw.TwitchClient(client_id, secret)
        lw.PROCESS_DEADLINE = morning_deadline()
        summary["work_until"] = lw.PROCESS_DEADLINE.isoformat() if lw.PROCESS_DEADLINE else None
        state = lw.load_state()
        # Settle zero: last night's streams are long over, and waiting twenty minutes
        # for a stream that ended at 3am only shortens the window before 09:00.
        cycle = lw.run_orchestration_cycle(client, state, 0)
        summary["cycle"] = {k: (len(v) if isinstance(v, list) else v) for k, v in cycle.items()}
        summary["youtube"] = youtube_pass()
        summary["drain"] = drain_everything()
        summary["morning"] = keep_polling(client)
        if summary["morning"].get("polls"):
            hour, minute = (int(part) for part in LAST_VOD_START.split(":"))
            now = datetime.now(ZoneInfo("Europe/London"))
            latest = now.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(
                minutes=SECOND_YOUTUBE_PASS_LATEST_MINUTES)
            summary["youtube_again"] = second_youtube_pass(now, latest)
        # The night's transcripts and cards go to the bucket before the deck build, which is the step that can
        # run out the clock. A failed checkpoint must not cost the deck, so it only logs.
        try:
            summary["checkpoint"] = checkpoint_state(started)
        except Exception as exc:  # noqa: BLE001 - the deck matters more than the early save
            log.warning("checkpoint failed; the deck goes ahead and the final push still runs: %s", exc)
            summary["checkpoint"] = {"error": f"{type(exc).__name__}: {exc}"}
        deck = lw.deliver(lw.load_state(), force=True)

    if not deck or not Path(deck).exists():
        push_state()
        summary["published"] = False
        summary["reason"] = "no deck was built: nothing passed the gates tonight"
        return summary

    summary["published"] = True
    summary["manifest"] = publish(Path(deck), built_at=started)
    push_state()
    return summary


def _cycle_locked(now: datetime) -> bool:
    lock = STATE_MIRROR / CYCLE_LOCK
    if not lock.exists():
        return False
    try:
        taken = datetime.fromisoformat(lock.read_text().strip())
    except (OSError, ValueError):
        return False
    return now - taken < CYCLE_LOCK_MAX_AGE


def _take_lock(started: datetime) -> str | None:
    """Write the cycle lock for this run; returns what was written (None without a state mirror)."""
    if not STATE_MIRROR.is_dir():
        return None
    stamp = started.isoformat()
    try:
        (STATE_MIRROR / CYCLE_LOCK).write_text(stamp)
    except OSError as exc:
        log.warning("could not write the cycle lock: %s", exc)
        return None
    return stamp


def _release_lock(stamp: str | None) -> None:
    """Remove the cycle lock if it is still this run's (another run may have taken it since)."""
    if stamp is None:
        return
    lock = STATE_MIRROR / CYCLE_LOCK
    try:
        if lock.read_text().strip() == stamp:
            lock.unlink()
    except OSError:
        pass


# What deliver() stamps on the state when it builds a deck. A top-up whose deck is not published puts these
# back, or tomorrow's deck would start after cards nobody was shown.
DECK_STAMP_PREFIXES = ("lastDeck", "volume", "deliveryPeriod", "deliveredOn", "deliveryComplete",
                       "opened", "publicDeckUrl", "pendingCloudNotifications", "pendingDeck")


def _deck_stamps(state: dict) -> dict:
    return {key: json.loads(json.dumps(value)) for key, value in state.items()
            if key.startswith(DECK_STAMP_PREFIXES)}


def _published_cards(day: str) -> dict[str, str] | None:
    """{card id: text} of the deck published for `day`, {} when there is none, None when unreadable."""
    try:
        blob = _bucket().blob(f"{DECK_PREFIX}/{day}.json")
        if not blob.exists():
            return {}
        data = json.loads(blob.download_as_bytes())
    except Exception as exc:  # noqa: BLE001 - unreadable means do not risk replacing it
        log.warning("top-up: could not read the published %s deck: %s", day, exc)
        return None
    return {str(card.get("id")): str(card.get("text") or "") for card in data.get("cards", [])
            if card.get("id")}


def _built_cards(deck: Path) -> dict[str, str]:
    try:
        data = json.loads(deck.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(card.get("id")): str(card.get("text") or "") for card in data.get("cards", [])
            if card.get("id")}


def _new_since_last_deck(state: dict) -> int:
    """Raw quotes in the VOD sections and clip batches finished since the last deck was built."""
    try:
        last = datetime.fromisoformat(state.get("lastDeckAt", ""))
    except (TypeError, ValueError):
        return 0
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    paths = []
    for entry in list(state.get("processed", [])) + list(state.get("clipLog", [])):
        try:
            when = datetime.fromisoformat(entry.get("at", ""))
        except (TypeError, ValueError, AttributeError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        path = entry.get("batch") or entry.get("path")
        if when > last and path:
            paths.append(Path(path))
    return lw.raw_batch_quote_count(paths)


# The hour (London) from which a daytime run may make the day's first deck. On 24 December 2026 the night's
# one stream had no quote in it, the 05:30 run built no deck, and every run that day stopped at "no deck
# yet": the afternoon's quotes waited for the 25th. Before noon a missing deck is still the morning's to make.
FIRST_DECK_FROM_HOUR = 12


def top_up_possible(state: dict, started: datetime) -> bool:
    """Whether this cycle would add to today's deck, or make it (FIRST_DECK_FROM_HOUR): only when the cycle
    ends before midnight."""
    if not TOP_UP:
        return False
    london = ZoneInfo("Europe/London")
    begin = started.astimezone(london)
    today = begin.strftime("%Y-%m-%d")
    finish = (started + timedelta(minutes=CYCLE_END_MINUTES)).astimezone(london)
    return ((state.get("deliveryPeriodOn") == today or begin.hour >= FIRST_DECK_FROM_HOUR)
            and finish.strftime("%Y-%m-%d") == today)


def top_up(started: datetime, deliver, now: datetime | None = None) -> dict:
    """Rebuild today's deck with what this daytime run cut, keeping every card it already carries. When
    the morning made no deck, this makes the day's first one (FIRST_DECK_FROM_HOUR).

    `deliver` is live_watch.deliver itself (the cycle replaces the module's with a no-op).
    """
    now = now or datetime.now(timezone.utc)
    if not TOP_UP:
        return {"skipped": "off"}
    state = lw.load_state()
    # deliver() reads a naive clock as London time (the job's TZ), and its "today" decides the delivery
    # period. The clock is now, not the cycle's start: a cycle that reaches this after midnight leaves
    # yesterday's deck alone, and its cards open the morning's instead.
    clock = now.astimezone(ZoneInfo("Europe/London")).replace(tzinfo=None)
    day = clock.strftime("%Y-%m-%d")
    if state.get("deliveryPeriodOn") != day and clock.hour < FIRST_DECK_FROM_HOUR:
        return {"skipped": f"no deck yet for {day}: the next one is the morning's"}
    new = _new_since_last_deck(state)
    if not new:
        return {"skipped": "nothing new since the last deck"}
    before = _published_cards(day)
    if before is None:
        return {"skipped": "published deck unreadable", "new": new}
    left = (started + timedelta(minutes=CYCLE_END_MINUTES) - now).total_seconds() / 60 \
        - TOP_UP_SAVE_MINUTES
    need = TOP_UP_FIXED_MINUTES + (len(before) + new) * TOP_UP_SECONDS_PER_CARD / 60
    if left < need:
        log.info("top-up: %d new raw quote(s), but the build needs about %.0f minutes and %.0f are left "
                 "before the save — they wait for the next deck", new, need, max(0.0, left))
        return {"skipped": "no time", "new": new, "need_minutes": round(need), "left_minutes": round(left)}
    stamps = _deck_stamps(state)
    # The build's own clock. The work deadline is not the deck's (with it, enrich stops 20 minutes in),
    # and every step must end in time for the save: collect and render get their usual few minutes'
    # worth, enrich the rest.
    deadline, lw.PROCESS_DEADLINE = getattr(lw, "PROCESS_DEADLINE", None), None
    # Every card or none. Out of time, enrich leaves the weakest cards out and the deck goes ahead
    # (the morning's rule); a top-up published that way would move the watermark past them and they
    # would reach no deck at all. So its stop falls after the step's own limit: enrich takes every card,
    # or is stopped, builds nothing, and the stamps go back for the morning.
    margin, lw.ENRICH_STOP_MARGIN = getattr(lw, "ENRICH_STOP_MARGIN", 300), -300
    limits = {"VQD_DECK_COLLECT_TIMEOUT": 600, "VQD_DECK_RENDER_TIMEOUT": 900,
              "VQD_DECK_ENRICH_TIMEOUT": max(600, int((left - TOP_UP_FIXED_MINUTES) * 60))}
    saved_env = {name: os.environ.get(name) for name in (*limits, "VQD_DECK_KEEP_IDS")}
    for name, limit in limits.items():
        if saved_env[name]:
            limit = min(limit, int(float(saved_env[name])))
        os.environ[name] = str(limit)
    # The published cards own anything a newer card repeats (collect_batches.keep_card_ids).
    handle, keep_ids = tempfile.mkstemp(prefix="deck-keep-", suffix=".json")
    with os.fdopen(handle, "w", encoding="utf-8") as fh:
        json.dump(sorted(before), fh)
    os.environ["VQD_DECK_KEEP_IDS"] = keep_ids
    log.info("top-up: %d new raw quote(s) since the last deck; rebuilding the %s deck (%d card(s) "
             "published, %.0f minutes before the save, about %.0f needed)", new, day, len(before), left, need)

    def put_back(reason: str) -> dict:
        current = lw.load_state()
        removals = tuple(key for key in current if key.startswith(DECK_STAMP_PREFIXES) and key not in stamps)
        lw.commit_state_patch(current, stamps, removals=removals)
        log.warning("top-up: %s — the published deck stays, and the new cards go to the next deck", reason)
        return {"skipped": reason, "new": new}

    try:
        deck = deliver(lw.load_state(), force=True, now=clock)
    except Exception as exc:  # noqa: BLE001 - the stamps go back whatever stopped the build
        put_back(f"the rebuild failed ({type(exc).__name__}: {exc})")
        raise
    finally:
        lw.PROCESS_DEADLINE = deadline
        lw.ENRICH_STOP_MARGIN = margin
        for name, value in saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        Path(keep_ids).unlink(missing_ok=True)

    if not deck or not Path(deck).exists():
        return put_back("the rebuild made no deck")
    after = _built_cards(Path(deck))
    lost = [card for card, text in before.items() if after.get(card) != text]
    if lost:
        return put_back(f"the rebuild would drop or change {len(lost)} of the {len(before)} published "
                        f"card(s) ({', '.join(lost[:5])})")
    try:
        manifest = publish(Path(deck), built_at=datetime.now(timezone.utc), day=day)
    except Exception as exc:  # noqa: BLE001
        put_back(f"the rebuilt deck could not be published ({type(exc).__name__}: {exc})")
        raise
    added = len(after) - len(before)
    log.info("top-up: the %s deck now has %d card(s), %d new", day, len(after), added)
    return {"published": True, "cards": len(after), "added": added, "manifest": manifest}


def clips_only() -> dict:
    """Cut cards from the YouTube inbox and stop. No Twitch, no deck, no send.

    George pastes clip links into chat and wants the cards back, and until now
    the only route to the inbox was the full 05:30 run, which also works the
    whole Twitch queue and then delivers. That is an hour of transcription and
    a published deck to answer two one-minute clips.

    The clips land in /data/work as c-clip-<id>.json like any other batch and
    are pushed to the bucket, so whatever is built next — a preview tonight or
    the morning deck — reads them with everything else.
    """
    started = datetime.now(timezone.utc)
    summary: dict = {"started_at": started.isoformat(timespec="seconds"),
                     "mode": "clips-only"}
    prepare_dirs()
    pull_state()
    summary["youtube"] = youtube_pass()
    # The pre-pass hands the heavy clips to the same queue the VODs use, so
    # without a drain they sit there unprocessed until the morning.
    summary["drain"] = drain_everything(
        until=started + timedelta(minutes=CYCLE_BUDGET_MINUTES))
    push_state()
    summary["ok"] = True
    return summary


def cycle() -> dict:
    """Process whatever finished since the last run, and nothing else.

    It never sends a deck, and builds one only to top up the day's deck that already went out (TOP_UP,
    see top_up): a deck built here and not published would move the watermark and hide these very cards
    from the morning, so a top-up that does not publish puts the stamps back.

    YouTube and the other video sources are cut here too (13 Nov: George wants ~100 quotes a morning, and
    one 12-minute pass at 05:30 cannot cut a day of clips). The morning deck collects every clip batch
    cut since the last deck through the clip log, so nothing cut here is lost or shown twice.
    """
    started = datetime.now(timezone.utc)
    summary: dict = {"started_at": started.isoformat(timespec="seconds"), "mode": "cycle"}
    prepare_dirs()
    if STATE_MIRROR.is_dir() and _cycle_locked(started):
        summary["skipped"] = "another run is still working on the state"
        return summary
    # Taken before the restore, which is minutes long: a run starting meanwhile must see it.
    stamp = _take_lock(started)
    deadline_was = getattr(lw, "PROCESS_DEADLINE", None)
    try:
        pull_state()
        client_id = os.getenv("TWITCH_CLIENT_ID")
        secret = os.getenv("TWITCH_CLIENT_SECRET")
        if not client_id or not secret:
            raise SystemExit("TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET must be set")
        real_deliver = lw.deliver
        lw.deliver = lambda *args, **kwargs: None
        lw.clip_prepass_due = lambda *args, **kwargs: False
        topping = top_up_possible(lw.load_state(), started)
        budget = TOP_UP_BUDGET_MINUTES if topping else CYCLE_BUDGET_MINUTES
        work = TOP_UP_WORK_MINUTES if topping else CYCLE_WORK_MINUTES
        lw.PROCESS_DEADLINE = started + timedelta(minutes=work)
        summary["work_until"] = lw.PROCESS_DEADLINE.isoformat(timespec="seconds")
        client = lw.TwitchClient(client_id, secret)
        cycle_result = lw.run_orchestration_cycle(client, lw.load_state(), 0)
        summary["cycle"] = {k: (len(v) if isinstance(v, list) else v) for k, v in cycle_result.items()}
        summary["youtube"] = youtube_pass()
        summary["drain"] = drain_everything(until=started + timedelta(minutes=budget))
        try:
            summary["top_up"] = top_up(started, real_deliver)
        except Exception as exc:  # noqa: BLE001 - a failed top-up must not cost the cycle's save
            log.exception("top-up failed; the cycle's work is saved all the same: %s", exc)
            summary["top_up"] = {"error": f"{type(exc).__name__}: {exc}"}
        # Only a finished cycle is saved. A crashed one leaves the old state, so its VODs are simply
        # picked up again next time instead of being half-recorded.
        push_state()
        summary["ok"] = True
    finally:
        lw.PROCESS_DEADLINE = deadline_was
        _release_lock(stamp)
    return summary


def preview() -> dict:
    """Build the deck the 05:30 run would build from what is processed so far, and show it to nobody.

    A normal or forced run in the evening stamps the watermark and hides tonight's cards from the morning,
    so the only safe way to see tomorrow's deck early is to build it from the same batches without
    delivering and without saving state. The HTML goes to preview/ in the deck bucket, never to latest.json,
    so the 09:00 link cannot pick it up. Clips are left out: the morning run cuts them at 05:30.
    """
    started = datetime.now(timezone.utc)
    prepare_dirs()
    pull_state()
    state = lw.load_state()
    clock = datetime.now(ZoneInfo("Europe/London")).replace(tzinfo=None)
    batches = lw.recent_batches(state, hours=lw.OVERNIGHT_HOURS, now=clock)
    summary: dict = {"mode": "preview", "started_at": started.isoformat(timespec="seconds"),
                     "batches": [p.name for p in batches]}
    if not batches:
        summary["cards"] = 0
        return summary
    stamp = started.astimezone(ZoneInfo("Europe/London")).strftime("%Y-%m-%d-%H%M")
    out = Path(os.environ.get("HOME", "/data")) / "preview" / f"preview-{stamp}.html"
    deck = lw.build_deck(f"preview-{stamp}", batches, destination=out)
    if not deck or not Path(deck).exists():
        summary["cards"] = 0
        summary["reason"] = "the build produced no deck; the log above has the failing step and its stderr"
        return summary
    cards, suitable, held = lw.rendered_deck_counts(Path(deck))
    # Which cards the render dropped for want of two images, and why: the whole reason to preview.
    enriched = Path(os.environ.get("HOME", "/data")) / "vqd-data" / "batches" / f"preview-{stamp}-full.json"
    try:
        dropped = [q for q in json.loads(enriched.read_text()).get("quotes", []) if not q.get("imagesComplete")]
        summary["image_incomplete"] = [
            {"speaker": q.get("_streamer"), "images": len(q.get("images") or []),
             "why": list(q.get("imageWarnings") or [])[:6]}
            for q in dropped]
    except (OSError, ValueError):
        pass
    name = f"preview/{stamp}.html"
    blob = _bucket().blob(name)
    blob.cache_control = "no-store"
    blob.upload_from_filename(str(deck), content_type="text/html; charset=utf-8")
    summary.update({"cards": cards, "suitable": suitable, "voice_holds": held,
                    "url": f"https://storage.googleapis.com/{BUCKET}/{name}"})
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish-only", action="store_true",
                        help="upload the deck already on disk, skipping the night's work")
    parser.add_argument("--cycle", action="store_true",
                        help="daytime run: process finished VODs, build and send nothing")
    parser.add_argument("--preview", action="store_true",
                        help="build tomorrow's deck from what is processed so far; deliver and save nothing")
    parser.add_argument("--deliver-only", action="store_true",
                        help="build and publish the deck from what is already processed, skipping the night's work")
    parser.add_argument("--clips-only", action="store_true",
                        help="cut cards from the YouTube inbox and stop: no Twitch, no deck, no send")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        if args.clips_only:
            summary = clips_only()
            print(json.dumps(summary, indent=1, sort_keys=True))
            return 0
        if args.cycle:
            summary = cycle()
            print(json.dumps(summary, indent=1, sort_keys=True))
            return 0
        if args.preview:
            summary = preview()
            print(json.dumps(summary, indent=1, sort_keys=True))
            return 0
        summary = run(publish_only=args.publish_only,
                      deliver_only=args.deliver_only)
    except Exception as exc:  # noqa: BLE001 — the job's exit code is the signal
        log.exception("nightly run failed")
        print(json.dumps({"published": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0 if summary.get("published") else 2


if __name__ == "__main__":
    raise SystemExit(main())
