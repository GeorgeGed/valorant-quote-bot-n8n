#!/usr/bin/env python3
"""Watch for the desk's streamers going live, and process the VOD when they stop.

    python worker/live_watch.py --once          # one poll, print state, exit
    python worker/live_watch.py                 # poll forever
    python worker/live_watch.py --interval 300

The point is to remove the morning scramble: by the time the laptop opens, the
night's cards should already be built.

How it decides what to process:

  * A streamer is worth watching only while playing VALORANT. Zellsis streamed
    7.9 hours of CS2 on Aug 31 — the VOD scanner found it, and it was worth
    nothing to a Valorant quote desk. game_name is checked on every poll.

  * A stream must run long enough to contain a take. A 20-minute "just
    chatting" opener is not a watchparty.

  * Processing starts only after the stream ENDS. Twitch publishes the VOD
    while the stream is live, but transcribing a moving target means
    re-downloading it, and the last hour is usually the most quotable.

State lives in the desk DB (the `vods` table already has a status column), so
a restart does not reprocess a night's work, and two watchers cannot both
claim the same VOD.
"""

from __future__ import annotations

import argparse
import atexit
import copy
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import signal
import stat
import subprocess
import tempfile
import threading
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

from twitch import TwitchClient, TwitchError, parse_duration  # noqa: E402

log = logging.getLogger("vqd.live")

DB = Path(os.environ.get("VQD_DB_PATH", WORKER.parent / "data" / "desk.db"))
STATE = Path.home() / "vqd-data" / "live_state.json"
DECK_DIR = Path.home() / "vqd-clips"
WORK_DIR = Path(os.environ.get("VQD_WORK_DIR", "/tmp"))

# Only these games produce cards for a Valorant desk. Checked every poll
# because streamers switch mid-session.
WATCHED_GAMES = {"valorant"}

# A stream shorter than this rarely contains a standalone take.
MIN_STREAM_MINUTES = int(os.environ.get("VQD_MIN_STREAM_MINUTES", "45"))

# How long after a stream disappears before the VOD is considered settled.
# Twitch needs a moment to finalise the recording.
SETTLE_MINUTES = 10

# On startup, look back this far for VODs that finished while nothing was
# watching — a closed laptop or a reboot should not cost a night.
# How far back a finished VOD still counts. George, 16 September: "widen to 36 hours... make sure to
# not send me anything that is over 36 hours old", so this is the outer edge of what may ship.
CATCH_UP_HOURS = int(os.environ.get("VQD_CATCH_UP_HOURS", "30"))

# ORG CHANNELS: several people talk on them, so the channel never makes the speaker.
#
# George, 19 Dec 2026: add twitch.tv/sentinels, "an org channel where several people talk". Its VODs
# (the SEN City Classic broadcast: casters, hosts, players) are credited answer by answer from text
# alone, as the team panels are (panel_answers): a name said to or by the speaker, resolving to one
# player in the room the title names. Never by voice or looks; a passage nobody is named in makes no
# card. A player's channel that relays the same broadcast is skipped, not read as his own stream.
ORG_CHANNELS = frozenset(
    c.strip().lower() for c in os.environ.get("VQD_ORG_CHANNELS", "sentinels").split(",") if c.strip())
ORG_PANEL_MINUTES = float(os.environ.get("VQD_ORG_PANEL_MINUTES", "120"))
# A relay starts within this many seconds of the org broadcast and ends with it (or carries its title).
RELAY_SLACK_SECONDS = 180
# The morning run's work deadline (UTC), or None. nightly.run() sets it for the 05:30 run, so the deck is
# built in time for the Quote Desk at 09:00 however late the last stream ended: a VOD started close to
# the deadline reads only as much of itself as fits, and its section rule queues the rest for the
# daytime cycle. MINUTES_PER_VOD_HOUR is fetch, transcription and selection together: on 19 Dec 2026
# fetch and transcription took 3.3-4.4 minutes a VOD hour and selection 4.5, so 10 leaves room.
PROCESS_DEADLINE: datetime | None = None
MINUTES_PER_VOD_HOUR = float(os.environ.get("VQD_MINUTES_PER_VOD_HOUR", "10"))

# ONE VOD AT A TIME LEFT STREAMERS UNREAD.
#
# 20 Dec 2026: the morning deck had 95 of its 108 Twitch cards from one streamer. The rest had streamed
# too: the queue was worked one VOD at a time, Shanks' 18.5-hour watch party alone took two hours, and
# Zikz, Sentinels and smthlikeyou11 were still queued when the 14:00 cycle ran out of time. One at a time
# suits the Mac, where MLX transcribes one VOD and the network is slow. The cloud job transcribes over the
# API, so its VODs wait on the network and the models rather than its CPUs: VOD_WORKERS of them run at
# once (VQD_VOD_WORKERS; 1 keeps the old one-by-one drain exactly). run_batch's transcription lock gets as
# many slots (VQD_TRANSCRIBE_SLOTS), or the second VOD would wait for the first's transcription.
VOD_WORKERS = max(1, int(os.environ.get("VQD_VOD_WORKERS", "1")))
# A finished VOD of known length is queued as all its sections at once (VQD_SECTION_SECONDS each), so a
# long stream's sections run side by side instead of one after another, and the deck order below takes
# them newest first. Only with several workers: one worker gains nothing from knowing them early.
PLAN_SECTIONS = VOD_WORKERS > 1
# READING A STREAM THAT IS STILL LIVE.
#
# A stream still on air at the morning deadline was held whole: a streamer who went live at 22:00 and
# was still on at 07:00 reached no deck that day. With a margin (VQD_LIVE_READ_MARGIN_MINUTES, 0 = off)
# the recording so far is read up to that many minutes before its live edge, in sections that each say
# where they end, and the stream is read on from there later: never twice, never past the edge. A piece
# is only queued once there is VQD_LIVE_READ_MIN_MINUTES of new recording to read.
LIVE_READ_MARGIN_MINUTES = float(os.environ.get("VQD_LIVE_READ_MARGIN_MINUTES", "0"))
LIVE_READ_MIN_MINUTES = float(os.environ.get("VQD_LIVE_READ_MIN_MINUTES", "60"))


def section_seconds() -> int:
    """One section's length, VQD_SECTION_SECONDS (run_batch's own default when unset)."""
    return int(os.environ.get("VQD_SECTION_SECONDS", "23400"))

# A transient download failure should not lose a night, but retrying forever
# would burn the budget on a VOD Twitch has deleted.
MAX_ATTEMPTS = 3

# Failures that will never succeed on a retry. A subscriber-only VOD is not
# slow, it is closed — inspire's Sep 1 stream failed three times in 0.3s each
# before this was separated from a real timeout.
PERMANENT_FAILURES = {
    "must be logged into an account that has access": "subscriber-only",
    "This video is private": "private",
    "Video unavailable": "unavailable",
    "does not exist": "deleted",
}

# Outcomes that are not failures at all. A queued VOD can be replaced by a
# shorter one before its turn comes up — a streamer ends a 4-hour session and
# starts a 30-minute one, and MIN_STREAM_MINUTES correctly skips the new VOD.
# Retrying cannot help, and logging it as "pipeline failed" produced 24
# consecutive "failures" that were mostly the system working as designed.
#
# "Nothing to fetch" is not always for good, though. On 26 December 2026 the 02:00 run picked up
# canezerraa's stream one second before Twitch ended it, the download got nothing, and a 3.6-hour
# stream was skipped for ever that downloaded fine the next day. So it is tried again on later runs,
# FETCH_RETRY_MINUTES apart, and skipped only once MAX_ATTEMPTS looks have found nothing.
NOTHING_TO_FETCH = "nothing to fetch — VOD too short or already gone"
NOT_FAILURES = {
    "no audio could be fetched": NOTHING_TO_FETCH,
}
FETCH_RETRY_MINUTES = 60

# The budget cap is a deliberate stop, not a fault. It burned three retry
# attempts tonight against a wall that does not move until midnight, and each
# retry re-ran a 49-minute download and transcription before hitting the same
# cap at the selection step. Held rather than failed: the VOD is still worth
# doing, just not today.
BUDGET_EXHAUSTED = "BudgetExceeded"
STORAGE_CAPACITY_HELD = "storage capacity held"
STORAGE_HOLD_MINUTES = 5

# A deck must carry last night's takes, not last week's. This bounds the
# fallback glob; the normal path passes the night's batches explicitly.
# Set per deployment. The render drops a Twitch card whose stream date is more than this many days old, by
# calendar date, so 30 hours meant "today or yesterday": on 19 September the catch-up had processed Thursday
# streams for newly added streamers and the render silently dropped 15 of 29 cards as stale. The card's credit
# line always prints the stream date, so a two-day-old take is labelled as one.
DECK_MAX_AGE_HOURS = float(os.environ.get("VQD_DECK_MAX_AGE_HOURS", "30"))
# 0 means no per-streamer cap: the cloud desk wants every card that passes the gates.
DECK_PER_STREAMER = int(os.environ.get("VQD_DECK_PER_STREAMER", "12"))


class StateSnapshot(dict):
    """A state mapping that remembers the disk version it was loaded from."""

    def __init__(self, value: dict):
        super().__init__(value)
        self._baseline = copy.deepcopy(value)

    def mark_clean(self) -> None:
        self._baseline = copy.deepcopy(dict(self))


def load_state() -> StateSnapshot:
    try:
        value = json.loads(STATE.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("state root must be an object")
    except (OSError, ValueError):
        value = {"live": {}, "processed": []}
    return StateSnapshot(value)


def _write_state_unlocked(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    # A UNIQUE temp file per writer. `STATE.with_suffix(".tmp")` is one shared
    # path, so two processes saving at once interleave their writes into the
    # same file and the rename publishes a corrupted mix. The rename itself is
    # atomic; the staging file has to be private for that to mean anything.
    fd, tmp_name = tempfile.mkstemp(dir=str(STATE.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, STATE)     # atomic publish
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


@contextlib.contextmanager
def _state_lock():
    STATE.parent.mkdir(parents=True, exist_ok=True)
    lock_path = STATE.with_name(STATE.name + ".lock")
    handle = open(lock_path, "a+")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
        except OSError:
            pass                        # a broken lock must not stop the work
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def _sync_state_in_place(target: dict, source: dict) -> None:
    """Refresh a caller without invalidating its queue/list references."""
    for key in set(target) - set(source):
        target.pop(key, None)
    for key, value in source.items():
        current = target.get(key)
        if isinstance(current, list) and isinstance(value, list):
            current[:] = copy.deepcopy(value)
        elif isinstance(current, dict) and isinstance(value, dict):
            current.clear()
            current.update(copy.deepcopy(value))
        else:
            target[key] = copy.deepcopy(value)
    if isinstance(target, StateSnapshot):
        target.mark_clean()


_MISSING = object()


def _vod_index(items: list) -> tuple[list[str], dict[str, dict]]:
    """Return first-seen VOD order and one latest metadata row per VOD."""
    order: list[str] = []
    values: dict[str, dict] = {}
    for item in items:
        key = str(item["vod"])
        if key not in values:
            order.append(key)
        values[key] = copy.deepcopy(item)
    return order, values


def _merge_vod_list(baseline: list, local: list, fresh: list) -> list:
    """Three-way merge a queue/processed/failed list keyed by VOD identity."""
    _baseline_order, baseline_values = _vod_index(baseline)
    local_order, local_values = _vod_index(local)
    fresh_order, result = _vod_index(fresh)
    for key in set(baseline_values) | set(local_values):
        old = baseline_values.get(key, _MISSING)
        new = local_values.get(key, _MISSING)
        if old == new:
            continue
        if new is _MISSING:
            result.pop(key, None)
        elif old is _MISSING:
            assert isinstance(new, dict)
            current = result.get(key, _MISSING)
            if current is _MISSING:
                result[key] = copy.deepcopy(new)
            else:
                merged = _merge_state_value({}, new, current)
                assert isinstance(merged, dict)
                result[key] = merged
        elif key in result:
            merged = _merge_state_value(old, new, result[key])
            assert isinstance(merged, dict)
            result[key] = merged
        # If another writer removed an existing VOD, do not resurrect it.
    order = [key for key in local_order if key in result]
    order.extend(key for key in fresh_order if key in result and key not in order)
    return [result[key] for key in order]


def _merge_state_value(baseline, local, fresh):
    """Apply a stale snapshot's value-level delta to a fresh value."""
    if local is _MISSING:
        return _MISSING
    if fresh is _MISSING:
        return copy.deepcopy(local)
    if baseline is _MISSING:
        if isinstance(local, dict) and isinstance(fresh, dict):
            baseline = {}
        elif isinstance(local, list) and isinstance(fresh, list):
            baseline = []
        else:
            return copy.deepcopy(local)
    if (isinstance(baseline, dict) and isinstance(local, dict)
            and isinstance(fresh, dict)):
        result = copy.deepcopy(fresh)
        for key in set(baseline) | set(local):
            old = baseline.get(key, _MISSING)
            new = local.get(key, _MISSING)
            if old == new:
                continue
            merged = _merge_state_value(
                old, new, result.get(key, _MISSING))
            if merged is _MISSING:
                result.pop(key, None)
            else:
                result[key] = merged
        return result
    if (isinstance(baseline, list) and isinstance(local, list)
            and isinstance(fresh, list)):
        combined = baseline + local + fresh
        if combined and all(
                isinstance(item, dict) and item.get("vod") is not None
                for item in combined):
            return _merge_vod_list(baseline, local, fresh)
        # Treat other lists as ordered bags of entries. Subtract what this
        # snapshot removed from its baseline, then append what it added. Concurrent
        # appends in `fresh` survive a stale queue pop.
        unmatched_local = copy.deepcopy(local)
        removals = []
        for item in baseline:
            try:
                unmatched_local.remove(item)
            except ValueError:
                removals.append(item)
        result = copy.deepcopy(fresh)
        for item in removals:
            with contextlib.suppress(ValueError):
                result.remove(item)
        for item in unmatched_local:
            if item not in result:
                result.append(item)
        # A pure reorder carries no additions/removals, but it is still a real
        # queue mutation: priority sorting determines the next captured work.
        # Put entries known to this snapshot in its order; retain concurrent
        # fresh-only entries behind them.
        ordered = []
        remaining = result
        for item in local:
            try:
                index = remaining.index(item)
            except ValueError:
                continue
            ordered.append(remaining.pop(index))
        return ordered + remaining
    return copy.deepcopy(local)


def save_state(state: dict) -> None:
    """Persist a state snapshot without erasing keys changed since its load.

    StateSnapshot instances use a top-level three-way merge: only keys changed
    relative to their load baseline are applied to the freshest disk state.
    Plain dicts retain explicit full-replacement semantics for initialization.
    """
    if not isinstance(state, StateSnapshot):
        with _state_lock():
            _write_state_unlocked(state)
        return

    baseline = state._baseline
    changed = {
        key for key in set(baseline) | set(state)
        if (key not in baseline or key not in state
            or baseline.get(key) != state.get(key))
    }
    with _state_lock():
        fresh = load_state()
        for key in changed:
            merged = _merge_state_value(
                baseline.get(key, _MISSING),
                state.get(key, _MISSING),
                fresh.get(key, _MISSING),
            )
            if merged is _MISSING:
                fresh.pop(key, None)
            else:
                fresh[key] = merged
        _write_state_unlocked(fresh)
    _sync_state_in_place(state, fresh)


@contextlib.contextmanager
def state_transaction():
    """Read-modify-write the state file under an exclusive lock.

    Every mutation used to be:

        state = load_state()      # both processes read the same thing
        state["queue"].append(x)
        save_state(state)         # last writer wins; the other update is gone

    With a watcher polling every 5 minutes and manual runs alongside it, that
    is a lost update waiting to happen — a queued VOD silently dropped, a
    retry count reset, a processed entry vanishing. Nothing logs it, because
    from each process's point of view the write succeeded.

    Usage:

        with state_transaction() as state:
            state["queue"].append(item)      # saved on exit

    The lock is an flock on a sidecar file, so it is released even on kill -9.
    """
    with _state_lock():
        state = load_state()
        yield state
        _write_state_unlocked(state)
        state.mark_clean()


def merge_fresh_state(state: dict, fresh: dict, owned: set[str]) -> None:
    """Import non-owned disk fields and accept them as this snapshot's baseline."""
    non_owned = (set(state) | set(fresh)) - owned
    for key in non_owned:
        if key in fresh:
            state[key] = copy.deepcopy(fresh[key])
        else:
            state.pop(key, None)
    if isinstance(state, StateSnapshot):
        for key in non_owned:
            if key in fresh:
                state._baseline[key] = copy.deepcopy(fresh[key])
            else:
                state._baseline.pop(key, None)


def commit_state_patch(state: dict, updates: dict | None = None,
                       removals: tuple[str, ...] = ()) -> dict:
    """Merge selected fields into the freshest on-disk state under one lock."""
    with state_transaction() as fresh:
        fresh.update(updates or {})
        for key in removals:
            fresh.pop(key, None)
        snapshot = copy.deepcopy(dict(fresh))
    _sync_state_in_place(state, snapshot)
    return state


# Channels whose VODs the desk cannot read, and why. Kept as a note rather than a filter: the reason can
# change (a channel turns subscriber-only VODs off), and a silent skip would hide that from the roster.
#
#   inspire — VODs are subscriber-only. Dropped from the roster on 20 September 2026 after streaming
#             10h39m overnight and returning "subscriber-only — not retrying" at the download.
UNREADABLE_CHANNELS = {
    "inspire": "VODs are subscriber-only",
}


def _configured_streamers() -> list[str]:
    raw = os.environ.get("TWITCH_STREAMERS", "")
    return [x.strip().lower() for x in raw.replace(";", ",").split(",")
            if x.strip()]


def ensure_database() -> None:
    """Create the minimal durable cloud store and seed its configured roster.

    Railway volumes start empty. Returning [] from watched_logins would look
    healthy while monitoring nobody, so the first process creates the two
    tables the live service owns and persists TWITCH_STREAMERS into them.
    Existing local/full dashboard schemas are left untouched by IF NOT EXISTS.
    """
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=10)
    try:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS streamers (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              twitch_login TEXT NOT NULL UNIQUE,
              active INTEGER NOT NULL DEFAULT 1,
              priority TEXT NOT NULL DEFAULT 'high'
            );
            CREATE TABLE IF NOT EXISTS vods (
              id TEXT PRIMARY KEY,
              streamer_id INTEGER NOT NULL,
              url TEXT NOT NULL,
              title TEXT NOT NULL,
              created_at TEXT NOT NULL,
              duration_seconds REAL,
              status TEXT NOT NULL DEFAULT 'discovered',
              discovered_at TEXT,
              processed_at TEXT,
              last_error TEXT
            );
            """)
        configured = _configured_streamers()
        if configured:
            # A non-empty environment roster is authoritative in cloud mode.
            # Deactivate first so removals do not linger in the volume forever;
            # local/dashboard operation leaves TWITCH_STREAMERS empty and keeps
            # its database-managed roster untouched.
            con.execute("UPDATE streamers SET active = 0")
        for login in configured:
            con.execute(
                "INSERT INTO streamers (twitch_login, active, priority) "
                "VALUES (?, 1, 'high') ON CONFLICT(twitch_login) DO UPDATE SET "
                "active=1",
                (login,),
            )
        con.commit()
    finally:
        con.close()


def _verifiable_logins(logins) -> list[str]:
    from transcribe import NON_ENGLISH_STREAMERS

    out = []
    for login in logins:
        if login.lower() in NON_ENGLISH_STREAMERS:
            log.debug("skipping %s — non-English, cannot be fact-checked", login)
            continue
        out.append(login)
    return out


def watched_logins() -> list[str]:
    """Active streamers, highest priority first.

    Non-English streamers are excluded in code, not only by the DB flag. The
    editor's reason is not about quality: "i cant fact check his quotes
    anyways". A quote he cannot verify cannot ship, so transcribing one is
    spending the machine's only transcription slot on a card that can never
    be used — and a flipped DB row should not be able to reintroduce that
    quietly.
    """
    try:
        ensure_database()
    except sqlite3.Error as exc:
        log.error("could not initialise streamer database: %s", exc)
        return _verifiable_logins(_configured_streamers())
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        rows = con.execute(
            "select twitch_login from streamers where active = 1 "
            "order by case priority when 'high' then 0 when 'medium' then 1 "
            "else 2 end, twitch_login"
        ).fetchall()
        con.close()
    except sqlite3.Error as exc:
        log.error("could not read streamers: %s", exc)
        return _verifiable_logins(_configured_streamers())

    return _verifiable_logins(login for (login,) in rows)


# Statuses in the `vods` table that mean "do not process this again".
#
# This list once read ("processed", "posted", "skipped") — none of which the
# desk has ever written. The DB only contains "complete", "discovered" and
# "failed", so already_processed() returned False for every VOD ever, and the
# safety net its docstring describes had never fired once.
#
# "discovered" is deliberately absent: it means the scanner saw the VOD, not
# that anything was done with it.
DONE_STATUSES = ("complete", "processed", "posted", "skipped")


def already_processed(vod_id: str) -> bool:
    """True if this VOD has been through the pipeline before.

    Checked against the DB rather than only the state file, so clearing the
    state file cannot cause a night to be reprocessed and re-billed.
    """
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        row = con.execute("select status from vods where id = ?",
                          (vod_id,)).fetchone()
        con.close()
        return bool(row) and row[0] in DONE_STATUSES
    except sqlite3.Error:
        return False


def record_vod(vod_id: str, login: str, status: str) -> None:
    """Write the outcome straight to SQLite. Never raises.

    The pipeline reports results by POSTing to the dashboard, and the
    dashboard is a dev server. When it is not running every run ends with

        ingest failed: POST /api/worker/transcripts failed after 4 attempts

    the cards still land on disk, and the database learns nothing. Five VODs
    were re-run that way in one afternoon and the `vods` table's newest row was
    still from 29 August — so already_processed(), the guard against re-billing
    a night, could never fire.

    The desk owns the file, so it writes to it directly and the dashboard
    becomes a viewer rather than a dependency.

    `vods` has five NOT NULL columns with no defaults, so an UPDATE-then-INSERT
    is used: updating an existing row needs none of them, and a fresh row gets
    honest placeholders rather than invented metadata.
    """
    try:
        con = sqlite3.connect(DB, timeout=10)
        try:
            cur = con.execute(
                "update vods set status = ?, processed_at = ? where id = ?",
                (status, datetime.now(timezone.utc).isoformat(), vod_id))
            if cur.rowcount == 0:
                row = con.execute(
                    "select id from streamers where twitch_login = ?",
                    (login,)).fetchone()
                now = datetime.now(timezone.utc).isoformat()
                con.execute(
                    "insert into vods (id, streamer_id, url, title, "
                    "created_at, status, discovered_at, processed_at) "
                    "values (?, ?, ?, ?, ?, ?, ?, ?)",
                    (vod_id, row[0] if row else 0,
                     f"https://www.twitch.tv/videos/{vod_id}",
                     "", now, status, now, now))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as exc:
        log.warning("could not record %s VOD %s: %s", login, vod_id, exc)


def poll_live(client: TwitchClient, logins: list[str]) -> dict[str, dict]:
    """Who is live right now, and on what game. Empty dict on API failure."""
    live: dict[str, dict] = {}
    # Helix caps user_login at 100 per call; the desk is far below that, but
    # chunk anyway so adding streamers never silently truncates the watch list.
    for start in range(0, len(logins), 90):
        chunk = logins[start:start + 90]
        try:
            payload = client._get("/streams", {"user_login": chunk})
        except TwitchError as exc:
            log.warning("live poll failed: %s", exc)
            continue
        for stream in payload.get("data", []):
            live[stream["user_login"].lower()] = {
                "game": stream.get("game_name", ""),
                "title": stream.get("title", ""),
                "viewers": stream.get("viewer_count", 0),
                "startedAt": stream.get("started_at", ""),
            }
    return live


def is_on_topic(stream: dict) -> bool:
    return (stream.get("game") or "").strip().lower() in WATCHED_GAMES


def stream_minutes(stream: dict) -> float:
    started = stream.get("startedAt") or ""
    try:
        begin = datetime.fromisoformat(started.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return (datetime.now(timezone.utc) - begin).total_seconds() / 60


def newest_vod(client: TwitchClient, login: str) -> dict | None:
    """The most recent SUBSTANTIAL public VOD for a login, or None.

    Taking literally the newest VOD picked up the wrong recording. TenZ's real
    session on 2 Sep was 2h06m (VOD 2863596479), and two clips of 7m and 9m41s
    were published after it. The watcher asked for the newest VOD, got the
    9-minute clip, queued THAT, and the two-hour stream it had been watching
    all evening was never processed — a silent miss that looks exactly like a
    quiet night.

    So: look at several, skip anything under the length bar, and take the
    newest of what remains.
    """
    try:
        users, _ = client.resolve_users([login])
        user_id = users.get(login.lower())
        if not user_id:
            return None
        payload = client._get("/videos", {"user_id": user_id, "first": 5,
                                          "type": "archive"})
        items = payload.get("data", [])
    except TwitchError as exc:
        log.warning("could not fetch a VOD for %s: %s", login, exc)
        return None

    for item in items:                      # already newest-first
        seconds = parse_duration(item.get("duration", "")) or 0
        if seconds and seconds / 60 < MIN_STREAM_MINUTES:
            log.info("skipping %s VOD %s — only %.0f min",
                     login, item.get("id"), seconds / 60)
            continue
        return item
    return None


# Child pipeline processes, so they can be killed as a group on shutdown.
#
# launchd stopping the agent used to leave yt-dlp and ffmpeg running: the
# restart found an orphan still pulling the same VOD, two downloads of s0m's
# stream ran at once, and the run failed. subprocess kills only the direct
# child, and the direct child is a python wrapper — the network work is two
# levels down.
_CHILDREN: set[subprocess.Popen] = set()


def _terminate_children(signum=None, frame=None) -> None:
    """Kill every running pipeline child's process group, then exit."""
    for proc in list(_CHILDREN):
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            continue
    if signum is not None:
        sys.exit(0)


def section_seconds_before_deadline(now: datetime | None = None) -> int | None:
    """How many seconds of a VOD can still be read before the morning deadline; None when a whole
    section fits or there is no deadline. Never under half an hour: a run that started its last VOD
    later than planned still reads something of it."""
    if PROCESS_DEADLINE is None:
        return None
    now = now or datetime.now(timezone.utc)
    minutes_left = (PROCESS_DEADLINE - now).total_seconds() / 60
    fits = int(minutes_left / MINUTES_PER_VOD_HOUR * 3600)
    if fits >= int(os.environ.get("VQD_SECTION_SECONDS", "23400")):
        return None
    return max(1800, fits)


def step_timeout_seconds(section: int | None = None) -> int:
    """run_batch's limit for each step (transcribe, then select), sized to the section.

    It was a flat hour, which was enough for the 6.5 h sections every VOD used to stop at. A 12 h
    section is not: on 19 Dec 2026 Zikz's 11.9 h stream (104,658 words) timed out in selection after
    3600 s, and each retry cost another hour. Selection ran about 5 minutes a VOD hour and
    transcription 4.4, so ten minutes an hour leaves twice the room.
    """
    seconds = section if section is not None else int(os.environ.get("VQD_SECTION_SECONDS", "23400"))
    return max(3600, int(seconds / 3600 * 600))


def _section_start(vod_key: str) -> int:
    """The second a queue key's section starts at: "2961986448@23400" -> 23400, a bare id -> 0."""
    start = str(vod_key).partition("@")[2]
    return int(start) if start.isdigit() else 0


def process(vod_id: str, login: str, end: float | None = None) -> tuple[bool, str]:
    """Run the pipeline for one finished stream.

    `end`, when given, is the second of the VOD this section must stop at: a piece of a stream that is
    still live (never past its live edge), or a section that must not run into the next one already
    queued. Without it the section is VQD_SECTION_SECONDS long, as before.

    Returns (succeeded, reason). The reason distinguishes a transient failure
    worth retrying from a permanent one: a subscriber-only VOD will never
    become downloadable, and retrying it three times just burns the budget.

    The child runs in its own process GROUP and is killed as a group when this
    watcher is stopped. Without that, launchd unloading the agent left yt-dlp
    and ffmpeg running: a restart found an orphan still pulling the same VOD,
    so two downloads of s0m's stream ran at once and the run failed. This is
    the same shape as the orphaned-ffmpeg bug in audio.py, in a second place.
    """
    if login.lower() in ORG_CHANNELS:
        return process_org_vod(vod_id, login)
    relay = org_relay(vod_id, login)
    if relay:
        log.info("%s VOD %s is a %s — skipped: that broadcast is credited by text on its own channel",
                 login, vod_id, relay)
        return False, relay
    log.info("processing %s (%s)", login, vod_id)
    command = [sys.executable, str(WORKER / "run_batch.py"),
               "--workers", "1", "--vods", f"{login}:{vod_id}",
               # Be explicit rather than inheriting a default. At 470 KB/s a 4-hour
               # VOD needs ~26 minutes and a 6-hour one ~38; the old 20-minute
               # default killed every download partway and retried it forever.
               # johnqt and shahzam each burned three attempts on this.
               "--download-timeout", str(DOWNLOAD_TIMEOUT_SECONDS)]
    section = section_seconds_before_deadline()
    if section is not None:
        log.info("%s VOD %s: reading at most %.1f h of it before the morning deadline; any rest waits "
                 "for the daytime cycle", login, vod_id, section / 3600)
    if end is not None:
        own = max(60, int(end) - _section_start(vod_id))
        if section is None or own < section:
            section = own
            log.info("%s VOD %s: reading to %.2f h, where this section ends", login, vod_id, end / 3600)
    if section is not None:
        command += ["--section-duration", str(section)]
    command += ["--timeout", str(step_timeout_seconds(section))]
    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        start_new_session=True,
    )
    _CHILDREN.add(proc)
    try:
        stdout, stderr = proc.communicate()
    finally:
        _CHILDREN.discard(proc)
    output = (stdout or "") + (stderr or "")
    returncode = proc.returncode
    if returncode == 0 and "no audio could be fetched" not in output:
        log.info("%s done", login)
        return True, ""

    for phrase, reason in PERMANENT_FAILURES.items():
        if phrase in output:
            log.error("%s VOD %s is %s — not retrying", login, vod_id, reason)
            return False, reason

    if STORAGE_CAPACITY_HELD in output:
        log.info("%s VOD %s held: storage reserve protected, retrying shortly",
                 login, vod_id)
        return False, "storage"

    # Not every non-success is a failure. Log it as what it is and stop, so a
    # skipped short VOD does not sit in the retry queue burning attempts and
    # inflating a "24 failures in a row" alarm.
    for phrase, reason in NOT_FAILURES.items():
        if phrase in output:
            # run_batch says why on its own line ("  SKIP canezerraa  yt-dlp failed ...").
            said = re.findall(r"^\s*SKIP\s+\S+\s+(.+)$", output, re.M)
            log.info("%s VOD %s: %s (the download said: %s)", login, vod_id, reason,
                     said[-1].strip() if said else "nothing")
            return False, reason

    # The budget cap is a deliberate stop. Park the VOD until the cap resets
    # rather than retrying into it — each retry re-ran a 49-minute download
    # and transcription only to hit the same wall at the selection step.
    if BUDGET_EXHAUSTED in output or "daily cap reached" in output:
        log.info("%s VOD %s held: daily budget spent, will resume tomorrow",
                 login, vod_id)
        return False, "budget"

    # Log the lines that look like the failure, not the tail of the output.
    # run_batch prints a banner first, so output[-400:] on an early crash
    # showed "1 VOD(s) — downloads in parallel..." and nothing else. Three
    # nights of "pipeline failed for s0mcs: <banner>" told me the run failed
    # and hid that it was two downloads colliding.
    interesting = [line for line in output.splitlines()
                   if any(word in line.lower() for word in
                          ("error", "failed", "traceback", "exception",
                           "timeout", "refused", "denied"))]
    detail = " | ".join(interesting[-3:]) if interesting else output.strip()[-300:]
    log.error("pipeline failed for %s: %s", login, detail or "(no output)")
    return False, "transient"


def org_relay(vod_id: str, login: str) -> str:
    """"relay of sentinels 2962593692" when this VOD carries an org channel's broadcast, else "".

    On 19 Dec 2026 zellsis's channel carried the SEN City Classic with the same title, the same start
    second and the same length as twitch.tv/sentinels. Read as his own stream, every caster's line
    would have been credited to him. A failed check never costs the VOD: it is processed as before.
    """
    if not ORG_CHANNELS or login.lower() in ORG_CHANNELS or "@" in str(vod_id):
        return ""
    cid, secret = os.getenv("TWITCH_CLIENT_ID"), os.getenv("TWITCH_CLIENT_SECRET")
    if not cid or not secret:
        return ""
    try:
        client = TwitchClient(cid, secret)
        video = client.get_video(str(vod_id))
        if video is None:
            return ""
        start = video.created_at
        end = start + timedelta(seconds=video.duration_seconds or 0)
        for org in sorted(ORG_CHANNELS):
            for other in recent_vods(client, org, limit=10):
                o_start = datetime.fromisoformat(str(other["created_at"]).replace("Z", "+00:00"))
                o_end = o_start + timedelta(seconds=parse_duration(other.get("duration", "")) or 0)
                same_title = (str(other.get("title") or "").strip().lower()
                              == (video.title or "").strip().lower() != "")
                if (abs((o_start - start).total_seconds()) <= RELAY_SLACK_SECONDS
                        and (same_title or abs((o_end - end).total_seconds()) <= RELAY_SLACK_SECONDS)):
                    return f"relay of {org} {other['id']}"
    except Exception as exc:  # noqa: BLE001 - the check must never cost the VOD
        log.warning("could not check %s VOD %s against the org channels: %s", login, vod_id, exc)
    return ""


# A streamer's channel can carry an org broadcast under his own commentary. On 19 Dec 2026 a quarter of
# Sliggy's "SEN vs LOUD | SEN CITY Classic" VOD was word for word the twitch.tv/sentinels broadcast, 13
# minutes behind it: casters, the desk, interviews. His title names no watch party, so nothing marked it.
# The org's own transcript is text evidence of whose words those are, and they are not his: a quote that
# shares this share of its five-word runs with a recent org broadcast makes no card. Measured the same
# day: none of 1,000 forty-word stretches of Sliggy's other watch party reached 10%.
ECHO_RUN_WORDS = 5
ECHO_SHARE = 0.2


def _echo_words(text: str) -> list[str]:
    return [w for w in (re.sub(r"[^a-z0-9']", "", t.lower()) for t in (text or "").split()) if w]


def broadcast_runs(max_age_hours: float | None = None) -> set:
    """Every five-word run in the recent org broadcast transcripts (n-clip-tw<vod>.json)."""
    floor = time.time() - (DECK_MAX_AGE_HOURS if max_age_hours is None else max_age_hours) * 3600
    runs: set = set()
    for path in WORK_DIR.glob("n-clip-tw*.json"):
        try:
            if path.stat().st_mtime < floor:
                continue
            words = json.loads(path.read_text(encoding="utf-8")).get("words") or []
        except (OSError, ValueError, AttributeError):
            continue
        tokens = _echo_words(" ".join(str(w.get("text", "")) for w in words if isinstance(w, dict)))
        runs.update(tuple(tokens[i:i + ECHO_RUN_WORDS]) for i in range(len(tokens) - ECHO_RUN_WORDS + 1))
    return runs


def echo_share(text: str, runs: set) -> float:
    tokens = _echo_words(text)
    mine = [tuple(tokens[i:i + ECHO_RUN_WORDS]) for i in range(len(tokens) - ECHO_RUN_WORDS + 1)]
    return sum(1 for r in mine if r in runs) / len(mine) if mine else 0.0


def drop_broadcast_echo(batches: list[Path], folder: Path) -> list[Path]:
    """The batches, with every streamer quote that is an org broadcast's words taken out.

    Only streamer batches (c-<login>-<vod>) are read; clip and panel batches (c-clip-) are left alone,
    the org's own answers among them. A batch that loses a quote is copied, never edited in place.
    """
    runs = broadcast_runs()
    if not runs:
        return batches
    out = []
    for batch in batches:
        if not batch.name.startswith("c-") or batch.name.startswith("c-clip-"):
            out.append(batch)
            continue
        try:
            payload = json.loads(batch.read_text(encoding="utf-8"))
            quotes = list(payload.get("quotes") or [])
        except (OSError, ValueError, AttributeError):
            out.append(batch)
            continue
        kept = [q for q in quotes
                if echo_share(str(q.get("verbatimQuote") or ""), runs) < ECHO_SHARE]
        if len(kept) == len(quotes):
            out.append(batch)
            continue
        dropped = len(quotes) - len(kept)
        log.info("%s: %d quote(s) dropped — the words are an org broadcast's, not the streamer's",
                 batch.name, dropped)
        payload["quotes"] = kept
        payload["warnings"] = list(payload.get("warnings") or []) + [
            f"{dropped} quote(s) dropped: word for word an org broadcast this channel carried"]
        folder.mkdir(parents=True, exist_ok=True)
        copy = folder / batch.name
        copy.write_text(json.dumps(payload), encoding="utf-8")
        out.append(copy)
    return out


def record_clip_batches(paths: list) -> None:
    """Put batches in the clip log, where the deck reads clip and panel batches from."""
    if not paths:
        return
    fresh = load_state()
    stamp = datetime.now(timezone.utc).isoformat()
    fresh["clipLog"] = _prune_clip_log(fresh.get("clipLog", [])) + [
        {"path": str(p), "at": stamp} for p in paths]
    save_state(fresh)


def process_org_vod(vod_id: str, login: str) -> tuple[bool, str]:
    """An org channel's VOD, credited answer by answer from text alone. Returns (finished, reason).

    The channel never makes the speaker (ORG_CHANNELS). The VOD goes through the team-panel path:
    transcribe it, find the passages a name hands to someone, verify the name resolves to one player
    in the room the title names, and cut each answer as that player's batch. Every answer batch is
    logged as soon as it is cut, so a pass the budget stops still ships what it found, and the next
    pass resumes from the saved transcript and proposals without paying for them again.
    """
    vod = str(vod_id).partition("@")[0]
    cid, secret = os.getenv("TWITCH_CLIENT_ID"), os.getenv("TWITCH_CLIENT_SECRET")
    if not cid or not secret:
        log.error("%s VOD %s: no Twitch credentials to read the title", login, vod)
        return False, "transient"
    try:
        video = TwitchClient(cid, secret).get_video(vod)
    except Exception as exc:  # noqa: BLE001
        log.warning("%s VOD %s: could not read it from Twitch: %s", login, vod, exc)
        return False, "transient"
    if video is None:
        return False, "not publicly viewable"
    from clip_channels import process_panel
    clip = {"id": f"tw{vod}", "url": f"https://www.twitch.tv/videos/{vod}", "title": video.title,
            # Not the bare login: "sentinels" is the Sentinels Podcast to the credit line.
            "channel": f"{login.lower()} twitch", "seconds": int(video.duration_seconds or 0),
            "uploadDate": video.created_at.strftime("%Y%m%d")}
    log.info("processing %s (%s) as an org channel: speakers from text only", login, vod)
    deadline = time.monotonic() + ORG_PANEL_MINUTES * 60
    if PROCESS_DEADLINE is not None:
        deadline = min(deadline, time.monotonic()
                       + (PROCESS_DEADLINE - datetime.now(timezone.utc)).total_seconds())
    try:
        finished, batches, cards, summary = process_panel(clip, "", "", deadline)
    except Exception as exc:  # noqa: BLE001 - logged; the next pass resumes
        log.error("%s VOD %s: org pass failed: %s", login, vod, exc)
        return False, "transient"
    record_clip_batches(batches)
    log.info("%s VOD %s: %d answer batch(es), %d card(s) this pass; %s", login, vod,
             len(batches), cards, summary)
    return (True, "") if finished else (False, "transient")


def _section_name(prefix: str, login: str, vod_key: str) -> Path:
    vod, _, start = str(vod_key).partition("@")
    tag = f"-s{int(start)}" if start.isdigit() and int(start) > 0 else ""
    return WORK_DIR / f"{prefix}-{login}-{vod}{tag}.json"


def batch_for(login: str, vod_id: str) -> Path:
    """Where run_batch writes this VOD's cards.

    `vod_id` may be a section key, "2961986448@23400": the part of a long VOD that starts at that
    second, written as c-<login>-<vod>-s23400.json like run_batch.Job names it.
    """
    return _section_name("c", login, vod_id)


def transcript_for(login: str, vod_id: str) -> Path:
    """Where run_batch writes this VOD's (or section's) transcript."""
    return _section_name("n", login, vod_id)


# A section that came back this close to full may have more VOD after it. The transcript's hours are
# measured audio to four decimals, so two minutes is slack enough: zikz's 11h55m watch party in a 12-hour
# section is not full, Sliggy's 13.9 h one in a 6.5-hour section is.
SECTION_FULL_SLACK_SECONDS = 120


def next_section_key(login: str, vod_key: str) -> str | None:
    """The queue key for the rest of a VOD whose section was read to the end, else None.

    One section is VQD_SECTION_SECONDS long (12 h in the cloud). A longer stream used to stop there with
    nothing said: the rest was never fetched. A transcript that covers its whole section is the sign
    there may be more, and the next section starts where it ended. A VOD that ends exactly at the
    boundary costs one empty fetch, which is skipped as "nothing to fetch".
    """
    try:
        data = json.loads(transcript_for(login, vod_key).read_text(encoding="utf-8"))
        start = float(data.get("sectionStart") or 0)
        asked = float(data.get("sectionDuration") or 0)
        covered = float(data.get("processedHours") or 0) * 3600
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if asked <= 0 or covered < asked - SECTION_FULL_SLACK_SECONDS:
        return None
    return f"{str(vod_key).partition('@')[0]}@{int(start + asked)}"


def section_read_end(login: str, vod_key: str) -> int | None:
    """The second where the interval this section asked for ends (its transcript says), or None."""
    try:
        data = json.loads(transcript_for(login, vod_key).read_text(encoding="utf-8"))
        start = float(data.get("sectionStart") or 0)
        asked = float(data.get("sectionDuration") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    return int(start + asked) if asked > 0 else None


def _known_section_starts(state: dict, vod: str) -> set[int]:
    """Where every section of this VOD the desk already knows about starts: done, queued or failed."""
    starts = set()
    for name in ("processed", "skipped", "queue", "failed"):
        for entry in state.get(name, []):
            key = str(entry.get("vod", ""))
            if key.partition("@")[0] == vod:
                starts.add(_section_start(key))
    return starts


def queue_next_section(state: dict, login: str, vod_key: str) -> str | None:
    """Queue the rest of a long VOD once. Returns the new key, or None.

    The rest never runs into a section already known: when a deadline cut this section short, the
    queued rest stops (`end`) where the next one begins, so no second of the VOD is read twice.
    """
    key = next_section_key(login, vod_key)
    if not key:
        return None
    known = {e.get("vod") for name in ("processed", "skipped", "queue", "failed")
             for e in state.get(name, [])}
    if key in known:
        return None
    vod = str(vod_key).partition("@")[0]
    start = _section_start(key)
    item = {"login": login, "vod": key, "queuedAt": datetime.now(timezone.utc).isoformat()}
    later = sorted(s for s in _known_section_starts(state, vod) if s > start)
    if later:
        item["end"] = later[0]
    state.setdefault("queue", []).append(item)
    log.info("%s VOD %s filled its section — queued the rest as %s%s",
             login, vod, key, f" (to {later[0] / 3600:.2f} h)" if later else "")
    return key


def queue_unread_sections(state: dict, hours: float | None = None,
                          live_vods: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Queue the unread rest of every recent VOD that filled its section.

    Before 19 Dec 2026 every Twitch VOD stopped at 6.5 h, whatever the job asked for (run_batch's own
    default overrode VQD_SECTION_SECONDS). This finds those, and any VOD longer than a section since.

    `live_vods` are recordings still being written: their rest is the live reader's, and a section
    queued here would be read as if the stream had ended.
    """
    window = CATCH_UP_HOURS if hours is None else hours
    floor = datetime.now(timezone.utc) - timedelta(hours=window)
    added = []
    for entry in list(state.get("processed", [])):
        try:
            when = datetime.fromisoformat(entry.get("at", ""))
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when < floor or str(entry.get("login", "")).lower() in ORG_CHANNELS:
            continue
        if str(entry.get("vod", "")).partition("@")[0] in live_vods:
            continue
        key = queue_next_section(state, entry.get("login", ""), str(entry.get("vod", "")))
        if key:
            added.append(key)
    if added:
        save_state(state)
    return added


def plan_sections(login: str, vod_id: str, seconds: float | None) -> list[str]:
    """Every section key of a finished VOD of known length, the opening one first.

    One key when sections are not planned (one worker), the length is unknown, or the VOD fits one
    section; the rest is then found section by section as before.
    """
    span = section_seconds()
    if (not PLAN_SECTIONS or not seconds or login.lower() in ORG_CHANNELS
            or seconds <= span + SECTION_FULL_SLACK_SECONDS):
        return [str(vod_id)]
    keys = [str(vod_id)]
    start = span
    while start < seconds - SECTION_FULL_SLACK_SECONDS:
        keys.append(f"{vod_id}@{start}")
        start += span
    return keys


def live_read_to(state: dict, login: str, vod: str) -> int:
    """How far into a live recording the desk has read or queued (seconds)."""
    read = 0
    for entry in state.get("processed", []):
        key = str(entry.get("vod", ""))
        if key.partition("@")[0] != vod:
            continue
        end = entry.get("end")
        if end is None:
            end = section_read_end(login, key)
        read = max(read, int(end or _section_start(key)))
    for item in state.get("queue", []):
        key = str(item.get("vod", ""))
        if key.partition("@")[0] == vod and item.get("end") is not None:
            read = max(read, int(item["end"]))
    return read


def queue_live_pieces(state: dict, login: str, vod: dict) -> list[str]:
    """Queue the recording of a stream still on air, up to LIVE_READ_MARGIN_MINUTES before its edge.

    In sections of VQD_SECTION_SECONDS, from where the desk last read. Nothing is queued while less than
    LIVE_READ_MIN_MINUTES of new recording waits, nor for a section start already done or skipped.
    """
    if LIVE_READ_MARGIN_MINUTES <= 0 or login.lower() in ORG_CHANNELS:
        return []
    vod_id = str(vod.get("id") or "")
    recorded = parse_duration(vod.get("duration", "")) or 0
    if not vod_id or not recorded:
        return []
    readable = int(recorded - LIVE_READ_MARGIN_MINUTES * 60)
    start = live_read_to(state, login, vod_id)
    if readable - start < LIVE_READ_MIN_MINUTES * 60:
        return []
    done = {str(e.get("vod")) for name in ("processed", "skipped")
            for e in state.get(name, [])}
    queued = {str(e.get("vod")) for e in state.get("queue", [])}
    span = section_seconds()
    added = []
    while readable - start >= min(LIVE_READ_MIN_MINUTES * 60, span):
        key = vod_id if start == 0 else f"{vod_id}@{start}"
        end = min(readable, start + span)
        if key in done or key in queued:
            log.warning("%s VOD %s: %s already read or queued — the live reader stops here",
                        login, vod_id, key)
            break
        state.setdefault("queue", []).append({
            "login": login, "vod": key, "end": end, "live": True,
            "queuedAt": datetime.now(timezone.utc).isoformat()})
        added.append(key)
        start = end
    if added:
        log.info("%s is live (%.1f h recorded): queued %s to %.2f h, %d min short of the live edge",
                 login, recorded / 3600, ", ".join(added), start / 3600, LIVE_READ_MARGIN_MINUTES)
        save_state(state)
    return added


def queue_after_live(state: dict, login: str, vod_id: str, seconds: float | None) -> list[str]:
    """A stream read while it was live has ended: queue its unread rest, from where the reading stopped.

    Every section at once when sections are planned and the length is known, so the rest of a long
    stream runs side by side like any finished VOD; otherwise one section, and the section rule goes on.
    [] for a VOD that was never read live.
    """
    vod = str(vod_id)
    if not any(str(e.get("vod", "")).partition("@")[0] == vod and e.get("live")
               for e in state.get("processed", [])):
        return []
    if not PLAN_SECTIONS or not seconds:
        return queue_vod_rest(state, login, vod)
    start = live_read_to(state, login, vod)
    known = {str(e.get("vod")) for name in ("processed", "skipped", "queue", "failed")
             for e in state.get(name, [])}
    span = section_seconds()
    added = []
    while start < seconds - SECTION_FULL_SLACK_SECONDS:
        key = vod if start == 0 else f"{vod}@{start}"
        if key not in known:
            state.setdefault("queue", []).append({
                "login": login, "vod": key, "queuedAt": datetime.now(timezone.utc).isoformat()})
            added.append(key)
        start += span
    if added:
        log.info("%s VOD %s has ended (%.1f h): queued the rest, read live to %.2f h, as %s", login, vod,
                 seconds / 3600, live_read_to(state, login, vod) / 3600, ", ".join(added))
        save_state(state)
    return added


def queue_vod_rest(state: dict, login: str, vod: str) -> list[str]:
    """Queue the unread rest of one VOD the desk has read part of (a stream that just ended)."""
    added = []
    for entry in list(state.get("processed", [])):
        key = str(entry.get("vod", ""))
        if key.partition("@")[0] == str(vod):
            new = queue_next_section(state, login, key)
            if new:
                added.append(new)
    if added:
        save_state(state)
    return added


def deck_fingerprint(deck: Path) -> str:
    """Content identity used by cloud/local delivery dedupe."""
    digest = hashlib.sha256()
    try:
        size = deck.stat().st_size
        with deck.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
    except OSError:
        return ""
    return f"{deck.name}:{size}:{digest.hexdigest()}"


def _notification_record_is_valid(record: object) -> bool:
    if not isinstance(record, dict):
        return False
    try:
        cards = int(record.get("cards") or 0)
    except (TypeError, ValueError):
        return False
    return (
        record.get("complete") is True
        and not record.get("notifiedAt")
        and not record.get("supersededAt")
        and isinstance(record.get("fingerprint"), str)
        and bool(record.get("fingerprint"))
        and isinstance(record.get("url"), str)
        and bool(record.get("url"))
        and cards > 0
    )


def _positive_env_int(name: str, default: int) -> int:
    try:
        value = int((os.environ.get(name) or str(default)).strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def daily_card_targets() -> tuple[int, int]:
    """Configured minimum and goal for one morning review deck."""
    minimum = _positive_env_int("VQD_DAILY_MIN_CARDS", 30)
    goal = max(minimum, _positive_env_int("VQD_DAILY_GOAL_CARDS", 40))
    return minimum, goal


def raw_batch_quote_count(batches: list[Path]) -> int:
    """Optimistic pre-render count used only to decide whether to wait longer.

    Every real gate still runs later. A malformed batch contributes zero, and
    this number can never cause a card to bypass audit, dedupe, editorial or
    rendering checks.
    """
    total = 0
    for path in batches:
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
            quotes = payload.get("quotes") if isinstance(payload, dict) else None
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(quotes, list):
            total += len(quotes)
    return total


def _frame_builder_input(
        digest: Any, kind: bytes, name: str, payload: bytes) -> None:
    """Hash a named input without ambiguous concatenation boundaries."""
    encoded = name.encode("utf-8")
    digest.update(kind)
    digest.update(len(encoded).to_bytes(8, "big"))
    digest.update(encoded)
    digest.update(len(payload).to_bytes(8, "big"))
    digest.update(payload)


def _regular_file_bytes(path: Path) -> bytes:
    """Read one regular, non-symlink file through a no-follow descriptor."""
    path = Path(path)
    if path.is_symlink():
        raise OSError(f"refusing symlinked builder input: {path}")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as opened:
        if not stat.S_ISREG(os.fstat(opened.fileno()).st_mode):
            raise OSError(f"builder input is not regular: {path}")
        return opened.read()


def _capture_builder_inputs() -> dict[str, Any] | None:
    """Capture every hashed executable/policy input and its process environment."""
    builder = hashlib.sha256()
    ignored_parts = {
        "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        "node_modules",
    }
    environment = dict(os.environ)
    worker_files: list[tuple[str, bytes]] = []
    external_files: dict[str, bytes | None] = {}
    try:
        worker_root = WORKER.resolve(strict=True)
        source_files: list[tuple[str, Path]] = []
        for path in WORKER.rglob("*"):
            relative = path.relative_to(WORKER)
            if (not path.is_file()
                    or any(part in ignored_parts for part in relative.parts)
                    or path.name.startswith("test_")
                    or path.name in {".env", ".DS_Store"}
                    or path.suffix in {".pyc", ".pyo", ".log"}):
                continue
            if not path.resolve(strict=True).is_relative_to(worker_root):
                return None
            source_files.append((relative.as_posix(), path))
        for relative, path in sorted(source_files):
            payload = _regular_file_bytes(path)
            worker_files.append((relative, payload))
            _frame_builder_input(builder, b"F", relative, payload)

        config_dir_raw = environment.get("EDITORIAL_CONFIG_DIR", "").strip()
        config_dir = (Path(config_dir_raw).expanduser() if config_dir_raw
                      else Path.home() / "quotes-pipeline" / "config")
        liquipedia_path = Path(environment.get(
            "VQD_LIQUIPEDIA_NAMES_PATH",
            "/data/vqd-data/liquipedia-player-names.json"))
        vod_dates_path = Path(environment.get(
            "VQD_VOD_DATES_PATH", Path.home() / "vqd-data" / "vod_dates.json"))
        external_paths = {
            *(config_dir / name for name in
              ("roster.json", "lexicon.json", "credits.json")),
            liquipedia_path,
            vod_dates_path,
        }
        for path in sorted(external_paths, key=lambda item: str(item)):
            expanded = path.expanduser()
            name = str(expanded.resolve())
            if expanded.is_file():
                payload = _regular_file_bytes(expanded)
                external_files[name] = payload
                _frame_builder_input(builder, b"X", name, payload)
            elif expanded.exists():
                return None
            else:
                external_files[name] = None
                _frame_builder_input(builder, b"M", name, b"")

        sensitive_markers = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CHAT_ID")
        config_names = {"EDITORIAL_CONFIG_DIR", "MAX_CARD_CHARS", "TZ"}
        for name, value in sorted(environment.items()):
            if ((name.startswith("VQD_") or name in config_names)
                    and not any(marker in name.upper()
                                for marker in sensitive_markers)):
                _frame_builder_input(builder, b"E", name, value.encode("utf-8"))
    except OSError:
        return None

    return {
        "sha256": builder.hexdigest(),
        "workerFiles": worker_files,
        "externalFiles": external_files,
        "environment": environment,
        "configDir": str(config_dir.expanduser().resolve()),
        "liquipediaPath": str(liquipedia_path.expanduser().resolve()),
        "vodDatesPath": str(vod_dates_path.expanduser().resolve()),
    }


def batch_file_snapshot(batches: list[Path]) -> list[dict]:
    """Content identity for private-preview reuse; any unreadable input rebuilds."""
    builder_inputs = _capture_builder_inputs()
    if builder_inputs is None:
        return []

    snapshot: list[dict] = [{"builderSha256": builder_inputs["sha256"]}]
    for path in batches:
        batch_path = Path(path)
        try:
            payload = batch_path.read_bytes()
            resolved = batch_path.resolve()
        except OSError:
            return []
        snapshot.append({
            "path": str(resolved),
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        })
    return snapshot


def stage_delivery_builder_inputs(
        root: Path, snapshot: list[dict]
) -> tuple[Path, dict[str, str]]:
    """Stage the exact hashed scripts/policies used to render a candidate."""
    expected = (
        snapshot[0].get("builderSha256")
        if snapshot and isinstance(snapshot[0], dict) else None
    )
    captured = _capture_builder_inputs()
    if not expected or captured is None or captured.get("sha256") != expected:
        raise ValueError("builder inputs changed before immutable staging")

    root = Path(root)
    staged_worker = root / "worker"
    staged_worker.mkdir(parents=True, exist_ok=False)
    for relative, payload in captured["workerFiles"]:
        target = staged_worker / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        target.chmod(0o400)

    external_files = captured["externalFiles"]

    def stage_external(original: str, target: Path) -> None:
        if original not in external_files:
            raise ValueError(f"external input missing from snapshot: {original}")
        payload = external_files[original]
        target.parent.mkdir(parents=True, exist_ok=True)
        if payload is not None:
            target.write_bytes(payload)
            target.chmod(0o400)

    staged_config = root / "config"
    staged_config.mkdir(parents=True, exist_ok=False)
    original_config = Path(str(captured["configDir"]))
    for name in ("roster.json", "lexicon.json", "credits.json"):
        stage_external(str((original_config / name).resolve()), staged_config / name)

    staged_external = root / "external"
    staged_external.mkdir(parents=True, exist_ok=False)
    staged_liquipedia = staged_external / "liquipedia-player-names.json"
    staged_vod_dates = staged_external / "vod_dates.json"
    stage_external(str(captured["liquipediaPath"]), staged_liquipedia)
    stage_external(str(captured["vodDatesPath"]), staged_vod_dates)

    build_env = dict(captured["environment"])
    build_env["EDITORIAL_CONFIG_DIR"] = str(staged_config)
    build_env["VQD_LIQUIPEDIA_NAMES_PATH"] = str(staged_liquipedia)
    build_env["VQD_VOD_DATES_PATH"] = str(staged_vod_dates)
    build_env["PYTHONDONTWRITEBYTECODE"] = "1"
    build_env.pop("PYTHONPATH", None)
    return staged_worker, build_env


def stage_delivery_batches(
        batches: list[Path], snapshot: list[dict]
) -> tuple[Path, list[Path]]:
    """Copy exact hashed batch bytes so rendering cannot observe ABA rewrites."""
    expected = {
        str(item.get("path")): item
        for item in snapshot
        if isinstance(item, dict) and item.get("path") and item.get("sha256")
    }
    if len(expected) != len({str(Path(path).resolve()) for path in batches}):
        raise ValueError("batch snapshot does not cover every render input")

    parent = DECK_DIR.parent / ".vqd-preview-inputs"
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="snapshot-", dir=parent))
    staged: list[Path] = []
    try:
        for index, source in enumerate(batches):
            source = Path(source)
            resolved = str(source.resolve())
            recorded = expected.get(resolved)
            if recorded is None or source.is_symlink():
                raise ValueError(f"unsafe or unsnapshotted batch input: {source}")
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(source, flags)
            with os.fdopen(descriptor, "rb") as opened:
                opened_stat = os.fstat(opened.fileno())
                if not stat.S_ISREG(opened_stat.st_mode):
                    raise ValueError(f"batch input is not regular: {source}")
                payload = opened.read()
            digest = hashlib.sha256(payload).hexdigest()
            if (len(payload) != recorded.get("size")
                    or digest != recorded.get("sha256")):
                raise ValueError(f"batch changed before immutable staging: {source}")
            target = root / f"{index:04d}" / source.name
            target.parent.mkdir(parents=True, exist_ok=False)
            target.write_bytes(payload)
            target.chmod(0o400)
            staged.append(target)
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise
    return root, staged


def cloud_notification_message(
        cards: int, url: str, minimum: int | None = None, *,
        suitable: int | None = None, held: int = 0) -> str:
    """State the real deck count, and make a missed minimum impossible to miss."""
    target = minimum if isinstance(minimum, int) and minimum > 0 \
        else daily_card_targets()[0]
    ready = suitable if isinstance(suitable, int) and suitable >= 0 else cards
    held = held if isinstance(held, int) and held > 0 else max(0, cards - ready)
    if ready != cards or held:
        summary = (
            f"{ready} suitable cards ({cards} total, {held} voice holds)"
        )
    else:
        summary = f"{cards} cards"
    if ready < target:
        return (
            f"Fresh quote deck - {summary} "
            f"(UNDER {target}-card minimum; {target - ready} short)\n{url}"
        )
    return f"Fresh quote deck - {summary}\n{url}"


def _mutable_latest_url_key(url: object) -> str:
    normalized = str(url or "").split("?", 1)[0].rstrip("/")
    return normalized if normalized.endswith("/latest") else ""


def _is_mutable_latest_url(url: object) -> bool:
    return bool(_mutable_latest_url_key(url))


def _pending_cloud_notification(state: dict) -> dict | None:
    pending = state.get("pendingCloudNotifications") or {}
    if isinstance(pending, dict):
        current_fingerprint = state.get("openedFingerprint")
        current_url = state.get("publicDeckUrl")
        candidates = [
            record
            for fingerprint, record in pending.items()
            if isinstance(fingerprint, str)
            and isinstance(record, dict)
            and record.get("fingerprint") == fingerprint
            and _notification_record_is_valid(record)
            and not (
                _is_mutable_latest_url(record.get("url"))
                and _mutable_latest_url_key(record.get("url"))
                == _mutable_latest_url_key(current_url)
                and record.get("fingerprint") != current_fingerprint
            )
        ]
        if candidates:
            return min(
                candidates,
                key=lambda record: (
                    str(record.get("createdAt") or ""),
                    str(record.get("fingerprint") or ""),
                ),
            )

    return None


@contextlib.contextmanager
def _cloud_notification_lock():
    STATE.parent.mkdir(parents=True, exist_ok=True)
    path = STATE.with_name(STATE.name + ".telegram.lock")
    handle = path.open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def nonnegative_card_count(value: object) -> int | None:
    """Parse a persisted card count without coercing booleans or fractions."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        count = value
    elif isinstance(value, str) and value.strip().isdigit():
        count = int(value.strip())
    else:
        return None
    return count if count >= 0 else None


def validated_card_counts(
        total: object,
        suitable: object | None,
        held: object | None,
        *,
        allow_legacy_missing: bool = False,
) -> tuple[int, int, int] | None:
    """Return a consistent (total, suitable, held) persisted count triple."""
    total_count = nonnegative_card_count(total)
    if total_count is None:
        return None
    if suitable is None and held is None and allow_legacy_missing:
        return total_count, total_count, 0
    if suitable is None or held is None:
        return None
    suitable_count = nonnegative_card_count(suitable)
    held_count = nonnegative_card_count(held)
    if (suitable_count is None or held_count is None
            or suitable_count + held_count != total_count):
        return None
    return total_count, suitable_count, held_count


def retry_cloud_notification(state: dict) -> bool:
    """Send one pending hosted deck to Telegram; safe across processes."""
    try:
        lock = _cloud_notification_lock()
        lock.__enter__()
    except OSError as exc:
        log.warning("cloud deck notification lock failed (%s)", type(exc).__name__)
        return False
    try:
        fresh = load_state()
        record = _pending_cloud_notification(fresh)
        if record is None:
            _sync_state_in_place(state, fresh)
            return bool(fresh.get("notifiedFingerprint"))
        url = record.get("url")
        fingerprint = record.get("fingerprint")
        counts = validated_card_counts(
            record.get("cards"),
            record.get("suitableCards"),
            record.get("heldCards"),
            allow_legacy_missing=True,
        )
        if counts is None:
            log.warning("refusing cloud notification with invalid card counts")
            return False
        cards, suitable_cards, held_cards = counts
        try:
            target_min = int(record.get("targetMin") or 0)
        except (TypeError, ValueError):
            target_min = 0
        if (record.get("complete") is not True
                or not url or not fingerprint or cards <= 0):
            return False
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        chat_id = os.environ.get("VQD_TELEGRAM_CHAT_ID", "")
        if not token or not chat_id:
            return False

        try:
            import requests
            response = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data={
                    "chat_id": chat_id,
                    "text": cloud_notification_message(
                        cards, str(url), target_min or None,
                        suitable=suitable_cards, held=held_cards),
                    "disable_web_page_preview": "true",
                },
                timeout=30,
            )
            response.raise_for_status()
            if not response.json().get("ok"):
                raise RuntimeError("Telegram returned ok=false")
        except Exception as exc:  # credentials and token-bearing URL stay out of logs
            log.warning("cloud deck notification failed (%s); will retry",
                        type(exc).__name__)
            return False

        notified_at = datetime.now(timezone.utc).isoformat()
        with state_transaction() as live:
            pending = live.get("pendingCloudNotifications") or {}
            if isinstance(pending, dict) and fingerprint in pending:
                updated = dict(pending[fingerprint])
                updated["notifiedAt"] = notified_at
                pending = dict(pending)
                pending[fingerprint] = updated
                live["pendingCloudNotifications"] = pending
            live["notifiedFingerprint"] = fingerprint
            live["notifiedAt"] = notified_at
        _sync_state_in_place(state, load_state())
        log.info("cloud deck notification sent")
        return True
    finally:
        lock.__exit__(None, None, None)


def open_deck(
        deck: Path,
        state: dict,
        *,
        cards: int | None = None,
        delivery_complete: bool = False,
) -> bool:
    """Show the deck in Chrome. True if a window was opened.

    A deck sitting on disk is not delivered — the editor has to be told it
    exists and then go and find it, which is the manual step this whole
    watcher was built to remove.

    Guards, because an unwanted window is worse than none:
      * never open an empty deck (handled by the caller)
      * never open the same deck CONTENT twice (catch-up reruns on restart)

    If the machine is asleep the open is DEFERRED rather than fired into a
    void: this Mac sleeps after a minute idle, and most of these streams end
    overnight. The deck is queued and opened on the next poll after wake, so
    it appears when the lid comes up.
    """
    if not deck.exists():
        return False

    fingerprint = deck_fingerprint(deck)
    if not fingerprint:
        log.error("deck fingerprint unavailable — refusing delivery: %s", deck)
        return False
    cloud = bool(os.environ.get("VQD_CLOUD"))
    if (state.get("openedFingerprint") == fingerprint
            and not (cloud and delivery_complete)):
        log.info("deck already shown: %s", deck.name)
        return False

    if cloud:
        # Railway has no desktop. Publishing /latest is the cloud equivalent
        # of opening Chrome, and the stable URL survives date-based filenames.
        domain = (os.environ.get("VQD_PUBLIC_BASE_URL")
                  or os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").rstrip("/")
        if domain and not domain.startswith(("http://", "https://")):
            domain = "https://" + domain
        public_url = f"{domain}/latest" if domain else "/latest"
        raw_suitable = state.get("volumeDeliveredCards")
        if raw_suitable is None:
            raw_suitable = state.get("volumeSuitableCards")
        counts = validated_card_counts(
            cards if cards is not None else state.get("lastDeckCards"),
            raw_suitable,
            state.get("volumeHeldCards"),
            allow_legacy_missing=True,
        )
        if counts is None or counts[0] <= 0:
            log.warning("refusing to publish cloud deck with invalid card counts")
            return False
        card_count, suitable_count, held_count = counts
        opened_at = datetime.now(timezone.utc).isoformat()
        try:
            with _cloud_notification_lock():
                with state_transaction() as live:
                    pending = live.get("pendingCloudNotifications") or {}
                    if not isinstance(pending, dict):
                        pending = {}
                    existing = pending.get(fingerprint, {})
                    already_complete = (
                        isinstance(existing, dict)
                        and existing.get("complete") is True
                    )
                    if (live.get("openedFingerprint") == fingerprint
                            and (not delivery_complete or already_complete
                                 or live.get("notifiedFingerprint") == fingerprint)):
                        _sync_state_in_place(state, live)
                        log.info("deck already shown: %s", deck.name)
                        return False
                    pending = dict(pending)
                    if (delivery_complete
                            and not already_complete
                            and live.get("notifiedFingerprint") != fingerprint):
                        for old_fingerprint, old_record in list(pending.items()):
                            if (old_fingerprint == fingerprint
                                    or not isinstance(old_record, dict)
                                    or old_record.get("notifiedAt")
                                    or _mutable_latest_url_key(old_record.get("url"))
                                    != _mutable_latest_url_key(public_url)
                                    or not _is_mutable_latest_url(public_url)):
                                continue
                            superseded = dict(old_record)
                            superseded["supersededBy"] = fingerprint
                            superseded["supersededAt"] = opened_at
                            pending[old_fingerprint] = superseded
                        pending[fingerprint] = {
                            "fingerprint": fingerprint,
                            "url": public_url,
                            "cards": card_count,
                            "suitableCards": suitable_count,
                            "heldCards": held_count,
                            "targetMin": daily_card_targets()[0],
                            "complete": True,
                            "deck": str(deck),
                            "createdAt": opened_at,
                        }
                    live.update({
                        "publicDeckUrl": public_url,
                        "openedDeck": str(deck),
                        "openedFingerprint": fingerprint,
                        "openedAt": opened_at,
                        "lastDeck": str(deck),
                        "lastDeckAt": opened_at,
                        "lastDeckCards": card_count,
                    })
                    if delivery_complete:
                        live["pendingCloudNotifications"] = pending
                    live.pop("pendingDeck", None)
                    live.pop("pendingDeckCards", None)
        except OSError as exc:
            log.warning("cloud deck publication lock failed (%s)", type(exc).__name__)
            return False
        _sync_state_in_place(state, load_state())
        log.info("published cloud deck: %s", public_url)
        if delivery_complete:
            retry_cloud_notification(state)
        return True

    if display_is_asleep():
        if state.get("pendingDeck") != str(deck):
            log.info("display asleep — queued for wake: %s", deck.name)
        pending_update: dict = {"pendingDeck": str(deck)}
        try:
            pending_cards = int(cards or 0)
        except (TypeError, ValueError):
            pending_cards = 0
        if pending_cards > 0:
            pending_update["pendingDeckCards"] = pending_cards
        commit_state_patch(state, pending_update)
        return False

    done = subprocess.run(["open", "-a", "Google Chrome", str(deck)],
                          capture_output=True, text=True)
    if done.returncode != 0:
        log.error("could not open Chrome: %s", done.stderr.strip()[:200])
        return False
    commit_state_patch(state, {
        "openedDeck": str(deck),
        "openedFingerprint": fingerprint,
        "openedAt": datetime.now(timezone.utc).isoformat(),
    }, removals=("pendingDeck", "pendingDeckCards"))
    log.info("opened in Chrome: %s", deck)
    return True


def display_is_asleep() -> bool:
    """True when the screen is off, so an opened window would be missed.

    Uses pmset's UserIsActive assertion, which WindowServer maintains: it is 1
    while the display is awake and 0 once it sleeps. `pmset -g powerstate
    IODisplayWrangler` looks like the obvious answer but returns "Internal
    failure: Failed to get power state information" on this Mac, and the
    parse then silently reported "awake" for every state.

    Unknown counts as awake: failing to show a ready deck is worse than
    opening one the editor was already looking at.
    """
    try:
        done = subprocess.run(["pmset", "-g", "assertions"],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    for line in done.stdout.splitlines():
        parts = line.split()
        # The summary block: "   UserIsActive                   1"
        if len(parts) == 2 and parts[0] == "UserIsActive":
            return parts[1] == "0"
    return False


def open_pending_deck(state: dict) -> bool:
    """Open a deck that was built while the display was asleep."""
    pending = state.get("pendingDeck")
    if not pending or display_is_asleep():
        return False
    path = Path(pending)
    if deck_fingerprint(path) and \
            state.get("openedFingerprint") == deck_fingerprint(path):
        commit_state_patch(
            state, removals=("pendingDeck", "pendingDeckCards")
        )
        return False
    log.info("display awake — showing the deck built overnight")
    try:
        cards = int(state.get("pendingDeckCards") or 0)
    except (TypeError, ValueError):
        cards = 0
    return open_deck(path, state, cards=cards or None)


def rendered_deck_counts(deck: Path) -> tuple[int, int, int]:
    """Return (all, selectable, voice-hold) counts from rendered HTML."""
    try:
        html = Path(deck).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0, 0, 0
    marked_tags = re.findall(
        r'<[^>]*data-review-card\s*=\s*["\']1["\'][^>]*>', html, re.I)
    if marked_tags:
        classes = []
        for tag in marked_tags:
            match = re.search(r'class\s*=\s*["\']([^"\']*)["\']', tag, re.I)
            classes.append(match.group(1).split() if match else [])
    else:
        classes = [
            value.split()
            for value in re.findall(
                r'class\s*=\s*["\']([^"\']*)["\']', html, re.I)
            if "card" in value.split()
        ]
    total = len(classes)
    held = sum("voice-hold" in values for values in classes)
    return total, total - held, held


def deck_card_count(tag: str) -> int:
    """How many cards the rendered DECK actually carries.

    Counted from the HTML, not the enriched JSON. The renderer applies filters
    the JSON knows nothing about — --only-complete and --max-age-days — so a
    JSON count is an upper bound, not the truth.

    That gap opened an empty deck in Chrome: two johnqt cards from a Sep 1 VOD
    survived into sep03-full.json, the renderer dropped both as stale, and the
    "never open an empty deck" guard read 2 and opened it anyway. The editor
    got a blank page.
    """
    return rendered_deck_counts(DECK_DIR / f"{tag}.html")[0]


# THE MORNING DECK HAS A TIME TO BE READY BY, NOT ONLY A LIMIT TO DIE AT.
#
# George, 19 December 2026: "finish it at 7am GMT and then make sure it's ready by 9am". Enriching
# takes 5-23 seconds a card, so the 270-card deck of 14 December finished at 08:45, after the 08:35
# page refresh, and an enrich step past its limit was killed with no deck at all. So the step is
# told when to stop taking cards (enrich_cards.py --stop-at): always ENRICH_STOP_MARGIN before its
# own limit, and on the morning run (PROCESS_DEADLINE set) at VQD_DECK_ENRICH_STOP, London time,
# which leaves the render (20-354s on the decks of 11-19 December) and the upload before the 08:35
# refresh. Never less than ENRICH_MIN_SECONDS of enriching, so a late start still makes a deck.
ENRICH_STOP_MARGIN = 300
ENRICH_MIN_SECONDS = 1200
DECK_ENRICH_STOP = os.environ.get("VQD_DECK_ENRICH_STOP", "")


def enrich_stop_at(limit: float | None, now: float | None = None) -> float:
    """Unix time the enrich step stops taking new cards."""
    now = time.time() if now is None else now
    stop = now + (limit or 3600) - ENRICH_STOP_MARGIN
    if PROCESS_DEADLINE is None or not DECK_ENRICH_STOP:
        return stop
    try:
        hours, minutes = (int(part) for part in DECK_ENRICH_STOP.split(":"))
    except ValueError:
        log.warning("VQD_DECK_ENRICH_STOP=%r is not HH:MM — ignored", DECK_ENRICH_STOP)
        return stop
    local = ZoneInfo("Europe/London")
    day = PROCESS_DEADLINE.astimezone(local).date()
    clock = datetime(day.year, day.month, day.day, hours, minutes, tzinfo=local).timestamp()
    return min(stop, max(clock, now + ENRICH_MIN_SECONDS))


def build_deck(
        tag: str, batches: list[Path] | None = None,
        destination: Path | None = None, *,
        worker_root: Path | None = None,
        build_env: dict[str, str] | None = None) -> Path | None:
    """Merge tonight's batches into one deck. None if nothing new.

    `batches` MUST be the files produced by this night's run. An earlier
    version globbed /tmp/c-*.json, which is every batch ever written: the first
    automatic deck carried four ardiis cards from an Aug 31 watchparty into a
    Sep 2 deck, credited "[ardiis Stream, Aug 31]". A quote desk that serves
    three-day-old takes as today's is worse than one that serves nothing.

    Falls back to a time-bounded glob only when no explicit list is given.
    """
    if batches is None:
        cutoff = time.time() - DECK_MAX_AGE_HOURS * 3600
        batches = [p for p in sorted(WORK_DIR.glob("c-*.json"))
                   if p.stat().st_mtime >= cutoff]
    batches = [p for p in batches if p.exists()]
    if not batches:
        return None
    source_root = Path(worker_root) if worker_root is not None else WORKER

    log.info("building a deck from %d batch(es): %s", len(batches),
             ", ".join(p.name for p in batches))

    data = Path.home() / "vqd-data" / "batches"
    data.mkdir(parents=True, exist_ok=True)
    try:
        batches = drop_broadcast_echo(batches, data / f"{tag}-echo")
    except Exception as exc:  # noqa: BLE001 - the filter must never cost the deck
        log.warning("broadcast echo check failed; the deck goes ahead without it: %s", exc)
    merged = data / f"{tag}.json"
    enriched = data / f"{tag}-full.json"
    deck = Path(destination) if destination is not None \
        else DECK_DIR / f"{tag}.html"
    deck.parent.mkdir(parents=True, exist_ok=True)

    for intermediate in (merged, enriched):
        intermediate.unlink(missing_ok=True)
    previous_deck = None
    if deck.is_file():
        stat = deck.stat()
        previous_deck = (stat.st_ino, stat.st_mtime_ns, stat.st_size)

    # The voice check reads the transcripts themselves (n-<streamer>-<vod>.json: vodUrl and every word). It was
    # handed only the card batches, found no words in them, and quietly switched itself off for every Twitch
    # deck. It holds a card rather than dropping it, so turning it back on flags risky bylines and costs no cards.
    voice_transcripts = []
    for batch in batches:
        if not batch.name.startswith("c-"):
            continue
        for candidate in (batch.with_name("n-" + batch.name[2:]), WORK_DIR / ("n-" + batch.name[2:])):
            if candidate.is_file():
                voice_transcripts.append(candidate)
                break

    # A STEP THAT NEVER RETURNS MUST NOT COST THE WHOLE NIGHT.
    #
    # 30 September: the nightly job restored its state, collected fifteen batches, logged what
    # collect_batches kept at 04:40 — and then said nothing for three hours and fifteen minutes until
    # Cloud Run killed the task at its 12300-second limit. There was no deck and no error, because a
    # step's output is captured and only logged once it finishes: a step that hangs is invisible, and
    # subprocess.run without a timeout waits for ever. So each step now gets a bound it has never
    # needed in a healthy run, and blowing it is reported as the failure it is.
    step_timeouts = {
        "collect_batches.py": float(os.environ.get("VQD_DECK_COLLECT_TIMEOUT", "900")),
        "enrich_cards.py": float(os.environ.get("VQD_DECK_ENRICH_TIMEOUT", "3600")),
        "verified_render.py": float(os.environ.get("VQD_DECK_RENDER_TIMEOUT", "1800")),
    }
    steps = [
        ([sys.executable, source_root / "collect_batches.py", *batches,
          "--out", merged, "--per-streamer", str(DECK_PER_STREAMER)], merged),
        ([sys.executable, source_root / "enrich_cards.py", merged, "--out", enriched,
          "--transcripts", *voice_transcripts, *batches], enriched),
        ([sys.executable, source_root / "verified_render.py", enriched, "--out", deck,
          *[item for batch in batches for item in ("--transcript", batch)],
          # The cards as data, beside the page. Until this existed the rendered
          # HTML was the only record of what the desk published, which is why
          # rendered_deck_counts below parses the finished page to count it.
          "--emit-json", str(Path(deck).with_suffix(".json")),
          # 320: see nightly_run.py — 200 is upscaled at the deck's display size.
          "--only-complete", "--thumb-width", "320", "--with-images",
          "--max-age-days", str(DECK_MAX_AGE_HOURS / 24)], deck),
    ]
    for step, expected in steps:
        name = Path(str(step[1])).name
        limit = step_timeouts.get(name)
        started = time.time()
        if name == "enrich_cards.py":
            stop = enrich_stop_at(limit, started)
            # Before --transcripts, whose nargs="*" would swallow anything after it.
            step = [*step[:5], "--stop-at", f"{stop:.0f}", *step[5:]]
            log.info("deck step enrich_cards.py stops taking cards at %s",
                     datetime.fromtimestamp(stop, ZoneInfo("Europe/London")).strftime("%H:%M"))
        try:
            done = subprocess.run([str(a) for a in step],
                                  capture_output=True, text=True, env=build_env,
                                  timeout=limit)
        except subprocess.TimeoutExpired as expired:
            # Whatever it had said before it stalled is the only clue to where it stalled.
            tail = ((expired.stdout or b"") if isinstance(expired.stdout, bytes) else (expired.stdout or ""))
            if isinstance(tail, bytes):
                tail = tail.decode("utf-8", "replace")
            log.error("deck step %s ran past its %.0fs limit and was stopped; no deck tonight\nlast output: %s",
                      name, limit or 0, tail[-1500:])
            return None
        log.info("deck step %s finished in %.0fs", name, time.time() - started)
        # Each step says what it kept and what it dropped. Logged on success too: on 19 September 35
        # candidates became 14 cards and nothing in the job's log said which step took the other 21.
        log.info("deck step %s: %s", Path(str(step[1])).name,
                 " | ".join(line.strip() for line in
                            ((getattr(done, "stdout", "") or "") + "\n" + (getattr(done, "stderr", "") or "")).splitlines()
                            if line.strip() and not line.startswith("[")
                            )[-2500:])
        if done.returncode != 0 or not expected.is_file():
            # stderr carries the traceback. Logging stdout alone made the 17 September
            # failure read as one line ("deck step failed: verified_render.py") with no cause.
            # getattr: subprocess results are duck-typed in the tests, and a fake without a
            # stderr attribute must not turn a reportable failure into an AttributeError.
            log.error("deck step failed: %s\nexit=%s\nstdout: %s\nstderr: %s",
                      Path(str(step[1])).name, getattr(done, "returncode", "?"),
                      (getattr(done, "stdout", "") or "")[-600:],
                      (getattr(done, "stderr", "") or "")[-1500:])
            return None
    if previous_deck is not None:
        stat = deck.stat()
        if (stat.st_ino, stat.st_mtime_ns, stat.st_size) == previous_deck:
            log.error("verified renderer did not replace the existing deck")
            return None
    return deck if deck.exists() else None


def delivery_candidate_path(tag: str) -> Path:
    """A private same-filesystem path that HTTP routes cannot serve."""
    return DECK_DIR.parent / ".vqd-deck-candidates" / f"{tag}.html"


def build_delivery_deck(
        tag: str,
        batches: list[Path],
        *,
        worker_root: Path | None = None,
        build_env: dict[str, str] | None = None,
) -> Path | None:
    """Build the cloud candidate privately until its suitable count is known."""
    return build_deck(
        tag,
        batches,
        destination=delivery_candidate_path(tag),
        worker_root=worker_root,
        build_env=build_env,
    )


def publish_delivery_deck(
        tag: str, candidate: Path, expected_fingerprint: str
) -> Path | None:
    """Atomically move the exact accepted candidate into the public directory."""
    expected = delivery_candidate_path(tag)
    candidate = Path(candidate)
    if candidate.absolute() != expected.absolute():
        log.error("refusing to publish unexpected deck candidate: %s", candidate)
        return None
    if candidate.is_symlink() or not candidate.is_file():
        log.error("accepted deck candidate is not a regular file: %s", candidate)
        return None
    if (not expected_fingerprint
            or deck_fingerprint(candidate) != expected_fingerprint):
        log.error("accepted deck candidate bytes changed before publication")
        return None
    destination = DECK_DIR / f"{tag}.html"
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(candidate, destination)
    except OSError:
        return None
    return destination


def recent_vods(client: TwitchClient, login: str, limit: int = 6) -> list[dict]:
    """Several recent archives for a login, newest first.

    catch_up() used newest_vod(), which returns ONE. A streamer who goes live
    twice in a night — inspire streamed 20:12 and again at 10:53 — had the
    earlier session silently invisible: the scan looked at the newer VOD, found
    it accounted for, and moved on. Nothing reported a gap.
    """
    try:
        users, _ = client.resolve_users([login])
        user_id = users.get(login.lower())
        if not user_id:
            return []
        payload = client._get("/videos", {"user_id": user_id, "first": limit,
                                          "type": "archive"})
        return payload.get("data", [])
    except TwitchError as exc:
        log.warning("could not list VODs for %s: %s", login, exc)
        return []


def vods_before_stream(vods: list[dict], stream: dict) -> list[dict]:
    """A live streamer's VODs that are already finished.

    Holding back every VOD of someone on air lost whole streams. subroza runs
    eight-hour broadcasts, so a 05:30 run that found him live also dropped the
    stream he had finished the evening before. Only the recording still being
    written is held: Twitch opens that archive when the broadcast starts, so it
    is the one created at or after the stream's start. With no start time to
    compare against, the newest VOD is taken to be the live one.
    """
    try:
        start = datetime.fromisoformat(
            (stream.get("startedAt") or "").replace("Z", "+00:00"))
    except ValueError:
        return vods[1:]
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    finished = []
    for vod in vods:
        try:
            created = datetime.fromisoformat(
                vod["created_at"].replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        if created < start - timedelta(minutes=10):
            finished.append(vod)
    return finished


def catch_up(client: TwitchClient, state: dict) -> list[str]:
    """VODs that finished while nothing was watching.

    The watcher only notices a stream ending if it is running when that
    happens. A closed laptop, a reboot, or a crash means the whole night is
    missed — and the morning looks identical to a night with no streams.

    So on startup, look back over recent VODs and process anything unseen.
    EVERY recent VOD per streamer, not just the newest: two sessions in one
    night is normal, and only checking the latest hid the earlier one.

    A stream still IN PROGRESS is skipped. Twitch publishes the VOD while the
    stream is running and it keeps growing, so queueing it transcribes a
    partial recording, marks the id processed, and loses the rest of the night
    permanently when the streamer signs off. This fired on a restart at 17:10:
    s0m and shanks were four hours into live streams and both were queued.
    """
    logins = watched_logins()
    if not logins:
        return []

    # Who is on air right now — their recordings are not finished.
    live_known = True
    try:
        live_now = poll_live(client, logins)
    except Exception as exc:  # noqa: BLE001 - never block catch-up on this
        log.warning("could not check live status during catch-up: %s", exc)
        live_now = {}
        live_known = False

    seen = {entry.get("vod") for entry in state.get("processed", [])}
    seen |= {entry.get("vod") for entry in state.get("skipped", [])}
    seen |= {entry.get("vod") for entry in state.get("queue", [])}
    # Looked at a moment ago and not there yet (NOTHING_TO_FETCH): not before its time, or a run that
    # polls every few minutes would use up its three looks at once.
    now = datetime.now(timezone.utc)
    seen |= {entry.get("vod") for entry in state.get("failed", []) if _waits(entry, now)}
    pending: list[tuple[str, str, int]] = []
    live_vods: set[str] = set()
    live_read: list[str] = []
    for login in logins:
        vods = recent_vods(client, login)
        on_air = live_now.get(login.lower())
        if on_air is not None:
            finished = vods_before_stream(vods, on_air)
            recording = [vod for vod in vods if vod not in finished]
            live_vods.update(str(vod.get("id")) for vod in recording)
            vods = finished
            log.info("%s is still live — holding the recording in progress, "
                     "%d earlier VOD(s) still eligible", login, len(vods))
            if recording and is_on_topic(on_air) and queue_live_pieces(state, login, recording[0]):
                live_read.append(login)
        for vod in vods:
            vod_id = vod["id"]
            if vod_id in seen or already_processed(vod_id):
                # Read while it was live, and finished since: the rest, from where the reading stopped.
                # Only when the live check worked: without it a recording still on air looks finished.
                if live_known and queue_after_live(state, login, vod_id,
                                                   parse_duration(vod.get("duration", "")) or 0):
                    live_read.append(login)
                continue
            # Only recent ones: an old VOD is not last night's news.
            try:
                created = datetime.fromisoformat(
                    vod["created_at"].replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            age_hours = (datetime.now(timezone.utc) - created).total_seconds() / 3600
            if age_hours > CATCH_UP_HOURS:
                continue
            minutes = parse_duration(vod.get("duration", "")) or 0
            if minutes and minutes / 60 < MIN_STREAM_MINUTES:
                continue
            pending.append((login, vod_id, minutes))

    # Without knowing who is live, the rest of a live recording would be queued as if it had ended.
    sections = queue_unread_sections(state, live_vods=live_vods) if live_known else []
    if not pending:
        return [e["login"] for e in state.get("queue", []) if e.get("vod") in sections] + live_read

    log.info("catch-up: %d unprocessed VOD(s) from the last %dh",
             len(pending), CATCH_UP_HOURS)
    # Queue rather than process. Catch-up can find six VODs — four hours of
    # transcription — and doing that before the first poll means the watcher
    # is blind for the whole morning.
    for login, vod_id, seconds in pending:
        enqueue_vod(state, login, vod_id, seconds)
    return [login for login, _, _ in pending] + live_read


POLL_GAP_CATCHUP_MINUTES = 10


def catch_up_if_poll_gap(client: TwitchClient, state: dict,
                         now: datetime | None = None) -> list[str]:
    """Recover streams that started and ended between two actual polls.

    Heartbeats prove the process is alive during MLX; they do not prove Twitch
    was polled. A 35-75 minute drain or a sleep shorter than the watchdog's
    reload threshold can hide an entire short stream. `lastPoll` is therefore
    a separate clock from `heartbeat`.
    """
    stamp = state.get("lastPoll")
    if not stamp:
        return []                     # startup already runs catch_up directly
    try:
        last = datetime.fromisoformat(stamp)
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        last = datetime.min.replace(tzinfo=timezone.utc)
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    gap = (clock - last).total_seconds() / 60
    if gap <= POLL_GAP_CATCHUP_MINUTES:
        return []
    log.info("%.0f-minute poll gap — running catch-up before polling", gap)
    return catch_up(client, state)


_HEARTBEAT_KEYS = ("heartbeat", "heartbeatLive", "heartbeatNote", "heartbeatWork")


def sync_heartbeat_from_disk(state: dict) -> None:
    """Preserve beats written while this process's local dict was blocked.

    process() waits 20-75 minutes. The heartbeat thread writes fresh state
    during that wait, but the local `state` object still carries the timestamp
    from when work began. Any result/queue save after the child returns must
    merge those fields first or it rewinds liveness by the full job duration.
    """
    fresh = load_state()
    for key in _HEARTBEAT_KEYS:
        if key in fresh:
            state[key] = fresh[key]


def process_with_retry(vod_id: str, login: str, state: dict, end: float | None = None) -> bool:
    """Process a VOD, and remember it if it fails so it is not lost.

    A failure used to drop the VOD silently: TenZ's 11-hour stream hit a
    download timeout and vanished from state entirely, with no record and no
    retry. One transient failure meant one lost night.

    Permanent failures (subscriber-only, deleted) are recorded as skipped
    rather than queued, so they do not consume retries.
    """
    ok, reason = process(vod_id, login, end=end) if end is not None else process(vod_id, login)
    return record_outcome(vod_id, login, state, ok, reason, {"end": end} if end is not None else None)


def record_outcome(vod_id: str, login: str, state: dict, ok: bool, reason: str,
                   item: dict | None = None) -> bool:
    """Remember what processing one queued VOD (or section) came to. Returns `ok`.

    process_with_retry's second half. The parallel drain runs process() on worker threads and records
    each result here, on the thread that owns the state, one at a time.

    A piece of a stream that was still live (`item["live"]`) is read on by the live reader from where it
    stopped, so its rest is not queued here while the streamer is still on air, and a piece that failed is
    simply read again from the same place, so it never enters the retry list (a retry would not know
    where the live edge was).
    """
    live_piece = bool(item and item.get("live"))
    # Where this section stops, kept with it when it is held or retried: without it a retry reads a whole
    # section and runs into the next one.
    bounds = {key: item[key] for key in ("end", "live") if item and item.get(key) is not None}
    sync_heartbeat_from_disk(state)
    if ok:
        entry = {
            "login": login, "vod": vod_id,
            "batch": str(batch_for(login, vod_id)),
            "at": datetime.now(timezone.utc).isoformat(),
        }
        read_to = section_read_end(login, vod_id)
        if read_to is not None:
            entry["end"] = read_to
        if live_piece:
            entry["live"] = True
        state.setdefault("processed", []).append(entry)
        # Also record it in the DB. The pipeline reports results by POSTing to
        # the dashboard, which is a dev server; when it is not running every
        # run ends in "ingest failed: POST /api/worker/transcripts" and the
        # database learns nothing. The vods table's newest row was from 29
        # August while a dozen VODs had been processed since, so
        # already_processed() — the guard against re-billing a night — could
        # never fire.
        record_vod(vod_id, login, "complete")
        # Clear any earlier failure for this VOD.
        state["failed"] = [f for f in state.get("failed", [])
                           if f.get("vod") != vod_id]
        # A stream longer than one section: the rest goes in the queue now, not never.
        if login.lower() not in ORG_CHANNELS:
            if live_piece and login.lower() in {k.lower() for k in state.get("live", {})}:
                log.info("%s VOD %s: read to %.2f h while still live — the rest is read as it records",
                         login, str(vod_id).partition("@")[0], (read_to or 0) / 3600)
            else:
                queue_next_section(state, login, vod_id)
        save_state(state)
        return True

    # Nothing to fetch is no verdict on a stream still on air: skipped here, the whole VOD was lost for good.
    if live_piece and reason in ("transient", NOTHING_TO_FETCH):
        log.warning("%s VOD %s: live piece failed; it is read again from the same second next time",
                    login, vod_id)
        save_state(state)
        return False

    if reason == "storage":
        now = datetime.now(timezone.utc)
        until = now + timedelta(minutes=STORAGE_HOLD_MINUTES)
        state["storageHold"] = {
            "login": login, "vod": vod_id,
            "at": now.isoformat(), "until": until.isoformat(),
        }
        queue = state.setdefault("queue", [])
        if not any(item.get("vod") == vod_id for item in queue):
            queue.append({
                "login": login, "vod": vod_id,
                "queuedAt": now.isoformat(), **bounds,
            })
        state["failed"] = [f for f in state.get("failed", [])
                           if f.get("vod") != vod_id]
        save_state(state)
        return False

    if reason == "budget":
        now = datetime.now(timezone.utc)
        tomorrow = (now + timedelta(days=1)).date()
        until = datetime.combine(tomorrow, datetime.min.time(),
                                 tzinfo=timezone.utc) + timedelta(minutes=1)
        state["budgetHold"] = {
            "login": login, "vod": vod_id,
            "at": now.isoformat(), "until": until.isoformat(),
        }
        # This is deferred work, not skipped or failed. Ensure the work is
        # durable even when this call came from retry_failed(), where no queue
        # entry exists yet.
        queue = state.setdefault("queue", [])
        if not any(item.get("vod") == vod_id for item in queue):
            queue.append({
                "login": login, "vod": vod_id,
                "queuedAt": now.isoformat(), **bounds,
            })
        state["failed"] = [f for f in state.get("failed", [])
                           if f.get("vod") != vod_id]
        save_state(state)
        return False

    if reason == NOTHING_TO_FETCH:
        entry = next((f for f in state.get("failed", []) if f.get("vod") == vod_id), None)
        tries = (entry or {}).get("attempts", 0) + 1
        if tries < MAX_ATTEMPTS:
            now = datetime.now(timezone.utc)
            if entry is None:
                entry = {"login": login, "vod": vod_id,
                         **({"end": bounds["end"]} if "end" in bounds else {})}
                state.setdefault("failed", []).append(entry)
            entry.update(attempts=tries, codeVersion=CODE_VERSION, lastTried=now.isoformat(),
                         retryAfter=(now + timedelta(minutes=FETCH_RETRY_MINUTES)).isoformat())
            save_state(state)
            log.info("%s VOD %s: looked at again on a later run (%d of %d)", login, vod_id, tries, MAX_ATTEMPTS)
            return False

    if reason and reason != "transient":
        # Once per VOD. Catch-up re-examines the same subscriber-only stream on
        # every restart, and appending each time grew the list without bound
        # and printed "inspire (subscriber-only)" three times in one status.
        already = any(s.get("vod") == vod_id for s in state.get("skipped", []))
        if not already:
            state.setdefault("skipped", []).append({
                "login": login, "vod": vod_id, "reason": reason,
                "at": datetime.now(timezone.utc).isoformat(),
            })
        record_vod(vod_id, login, "skipped")
        state["failed"] = [f for f in state.get("failed", [])
                           if f.get("vod") != vod_id]
        save_state(state)
        return False

    failures = state.setdefault("failed", [])
    existing = next((f for f in failures if f.get("vod") == vod_id), None)
    if existing:
        existing["attempts"] = existing.get("attempts", 1) + 1
        existing["lastTried"] = datetime.now(timezone.utc).isoformat()
    else:
        failures.append({
            "login": login, "vod": vod_id, "attempts": 1,
            # Stamp the code this entry's attempts were made under, so a later
            # fix can tell "failed on old code" from "genuinely bad VOD".
            "codeVersion": CODE_VERSION,
            "lastTried": datetime.now(timezone.utc).isoformat(),
            **({"end": bounds["end"]} if "end" in bounds else {}),
        })
    save_state(state)
    log.warning("%s VOD %s failed; queued for retry", login, vod_id)
    return False


def _waits(entry: dict, now: datetime) -> bool:
    """Whether a failed VOD's next look is not due yet (retryAfter)."""
    try:
        after = datetime.fromisoformat(entry["retryAfter"])
    except (KeyError, TypeError, ValueError):
        return False
    return now < (after if after.tzinfo else after.replace(tzinfo=timezone.utc))


def retry_failed(state: dict) -> list[str]:
    """Retry queued failures, newest first, giving up after MAX_ATTEMPTS."""
    storage_hold = state.get("storageHold") or {}
    if storage_hold:
        try:
            until = datetime.fromisoformat(storage_hold["until"])
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            until = datetime.min.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) < until:
            log.info("storage hold active — retry queue remains deferred")
            return []

    failures = state.get("failed", [])
    if not failures:
        return []

    # Drop anything that has since succeeded by another route — a manual run,
    # or a catch-up pass. Without this the desk re-downloads and re-transcribes
    # a VOD it already has cards for, which costs ~40 minutes of the only
    # transcription slot on the machine.
    for entry in list(failures):
        if already_processed(entry["vod"]):
            log.info("%s VOD %s succeeded elsewhere — dropping from retries",
                     entry["login"], entry["vod"])
            failures.remove(entry)
            save_state(state)

    done = []
    for entry in list(failures):
        if _waits(entry, datetime.now(timezone.utc)):
            continue
        if entry.get("attempts", 0) >= MAX_ATTEMPTS:
            # Attempts spent against a bug are not evidence the VOD is bad.
            # shahzam burned all three on the 20-minute download timeout, and
            # was written off minutes before a manual run transcribed the same
            # VOD without trouble.
            #
            # Only entries that PREDATE the fix get this: an entry created
            # under the current code carries CODE_VERSION from birth, so it
            # keeps the plain three-attempt budget. Without that check every
            # new entry earned a free reset and the budget silently doubled.
            if (entry.get("codeVersion") is not None
                    and entry["codeVersion"] != CODE_VERSION):
                log.info("%s VOD %s: %d attempts predate the current fix — "
                         "resetting", entry["login"], entry["vod"],
                         entry.get("attempts", 0))
                entry["attempts"] = 0
                entry["codeVersion"] = CODE_VERSION
                save_state(state)
                continue                # give it a fair run on fixed code
            log.error("giving up on %s VOD %s after %d attempts",
                      entry["login"], entry["vod"], entry["attempts"])
            failures.remove(entry)
            save_state(state)
            continue
        log.info("retrying %s VOD %s (attempt %d)",
                 entry["login"], entry["vod"], entry.get("attempts", 0) + 1)
        succeeded = process_with_retry(entry["vod"], entry["login"], state, end=entry.get("end"))
        if succeeded:
            done.append(entry["login"])
            if entry in failures:
                failures.remove(entry)
                save_state(state)
        elif state.get("storageHold") or state.get("budgetHold"):
            break
    return done


def overnight_cutoff(hours: float, now: datetime | None = None) -> datetime:
    """Fixed UTC start of the delivery period containing the local morning."""
    local = ZoneInfo("Europe/London")
    clock = now or datetime.now(local)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=local)
    else:
        clock = clock.astimezone(local)
    morning = clock.replace(
        hour=DELIVER_FROM_HOUR, minute=0, second=0, microsecond=0)
    return (morning - timedelta(hours=hours)).astimezone(timezone.utc)


def delivery_period_cutoff(state: dict, hours: float,
                           now: datetime | None = None) -> datetime:
    base = overnight_cutoff(hours, now)
    local = ZoneInfo("Europe/London")
    clock = now or datetime.now(local)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=local)
    else:
        clock = clock.astimezone(local)
    today = clock.strftime("%Y-%m-%d")

    if state.get("deliveryPeriodOn") == today:
        try:
            stored = datetime.fromisoformat(state["deliveryPeriodStart"])
            if stored.tzinfo is None:
                stored = stored.replace(tzinfo=timezone.utc)
            return max(base, stored.astimezone(timezone.utc))
        except (KeyError, TypeError, ValueError):
            pass

    # The previous deck is a durable watermark: batches completed before it
    # were already offered and must not be recut into today's review deck.
    if state.get("deliveredOn") != today:
        try:
            prior = datetime.fromisoformat(state.get("lastDeckAt", ""))
            if prior.tzinfo is None:
                prior = prior.replace(tzinfo=timezone.utc)
            base = max(base, prior.astimezone(timezone.utc))
        except (TypeError, ValueError):
            pass
    return base


def recent_batches(state: dict, hours: float = DECK_MAX_AGE_HOURS,
                   now: datetime | None = None) -> list[Path]:
    """Batches processed within the window, newest first.

    The deck is built from these and nothing else. Reading the whole /tmp
    directory is what put Aug 31 ardiis cards into a Sep 2 deck.

    Timestamps are normalised to UTC before comparing. The state file outlives
    any single version of this code, and entries written by hand or by an
    older build carry naive timestamps — mixing them raised

        TypeError: can't compare offset-naive and offset-aware datetimes

    inside deliver(), which killed the whole poll and left s0m stuck in the
    retry queue with the queue never draining.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)
              if now is None else delivery_period_cutoff(state, hours, now))
    watched = {l.lower() for l in watched_logins()}
    out: list[Path] = []
    for entry in state.get("processed", []):
        # A streamer dropped from the roster must not reappear in tomorrow's
        # deck through yesterday's batches. mixwell was processed before he
        # was deactivated, and his cards were still queued for the morning.
        if entry.get("login", "").lower() not in watched:
            continue
        try:
            when = datetime.fromisoformat(entry.get("at", ""))
        except ValueError:
            continue
        if when.tzinfo is None:
            # Written before timestamps carried a zone. These were local time,
            # and treating them as UTC is close enough for a 20-hour window.
            when = when.replace(tzinfo=timezone.utc)
        if when < cutoff:
            continue
        path = Path(entry.get("batch") or
                    batch_for(entry.get("login", ""), entry.get("vod", "")))
        if path.exists() and path not in out:
            out.append(path)
    return out


# The morning delivery window, local time.
#
# The editor's rule: "you pull quotes essentially overnight for me — so say you
# send 1 deck per day, you send it at 9-10am BST my time, but you still work in
# the background while those streams that happened the night before get
# qualified, transcribed, and made into quotes. We don't need multiple decks in
# one day, i just need one big deck with all of the streamers that went live
# and their quotes."
#
# So processing and DELIVERY are separated. Transcription runs whenever a
# stream ends, at 2am if that is when it ends; the deck only opens inside this
# window, once per day, carrying every streamer from the night.
# Streamers whose quotes the editor most wants, in order.
#
#     "remember fns, zellsis, sliggy, johnqt, shanks, etc those are priority
#      for clips, same with the youtube clips"
#
# Used to ORDER work, never to exclude it. When an hour buys two VODs out of
# six, or a clip pre-pass has to stop early, the budget should be spent on
# these first — everyone else still gets processed if there is time.
#
# Twitch logins, because that is what the watcher and the clip credits use.
PRIORITY_STREAMERS = [
    "gofns",            # FNS
    "sideshow",         # VCT analyst
    "zellsis",
    "sliggytv",         # Sliggy
    "johnqtcs",         # JohnQT
    "cryocells",        # Cryo
    "demon1",
    "derrekow",         # Derrek
    "nats",             # nAts
    "valynfps",         # valyn
    "shanks_ttv",       # shanks
    "s0mcs",            # s0m
    "tenz",
    "shahzam",
]


def priority_rank(login: str) -> int:
    """Lower sorts first. Unlisted streamers come after the named ones."""
    try:
        from image_roster import HANDLE_ALIASES
        canonical = HANDLE_ALIASES.get((login or "").lower(), login or "")
    except ImportError:
        canonical = login or ""
    target = canonical.lower()
    for index, name in enumerate(PRIORITY_STREAMERS):
        if name == (login or "").lower():
            return index
        try:
            from image_roster import HANDLE_ALIASES as _A
            if _A.get(name, name).lower() == target:
                return index
        except ImportError:
            pass
    return len(PRIORITY_STREAMERS)


def _priority_work_pending(state: dict) -> bool:
    queue = state.get("queue") or []
    if not isinstance(queue, list):
        return False
    return any(
        isinstance(item, dict)
        and priority_rank(item.get("login", "")) < len(PRIORITY_STREAMERS)
        for item in queue
    )


DELIVER_FROM_HOUR = 9
DELIVER_TO_HOUR = 10
DELIVERY_HARD_DEADLINE_MINUTE = 45

# A missed window can still be delivered, but only until early afternoon.
# Without this bound the "deliver late" path fired at 23:45 — a deck opening
# at midnight is not a morning deck, and the next window is nine hours away.
LATE_DELIVERY_CUTOFF = 14

# How long a "busy transcribing" claim stays believable. One VOD takes ~40
# minutes and at most two queue up, so anything past this is a dead watcher
# holding a stale marker, not work in progress.
BUSY_CLAIM_MAX_MINUTES = 150

# Per-VOD download budget. Measured at 470 KB/s on this connection: a 4-hour
# VOD is ~700 MB of source video and takes ~26 minutes, a 6-hour one ~38.
# The old 20-minute default was shorter than every VOD it was asked to fetch,
# so downloads were killed partway and retried forever — five streamers stuck
# on "download timed out after 1200s" with nothing to show for six hours.
DOWNLOAD_TIMEOUT_SECONDS = 3600

# How often to prove the watcher is alive while a long job blocks the
# poll loop. Must be well under the 15-minute STALE threshold.
HEARTBEAT_INTERVAL_SECONDS = 120

# Bumped whenever a fix changes whether a VOD can succeed. Retry
# attempts recorded under an older version are not evidence the VOD is
# bad — shahzam burned all three attempts on the 20-minute download
# timeout and was written off minutes before a manual run transcribed
# the same VOD without trouble.
CODE_VERSION = "2026-09-04-download-timeout-3600"

# How far back a morning deck reaches. An overnight run spans the evening
# before through to dawn, so a full day covers it without pulling in the
# previous morning's cards, which were already delivered.
OVERNIGHT_HOURS = 20.0


def in_delivery_window(now: datetime | None = None) -> bool:
    """True inside the morning delivery window, local time."""
    current = (now or datetime.now()).hour
    return DELIVER_FROM_HOUR <= current < DELIVER_TO_HOUR


def already_delivered_today(state: dict, now: datetime | None = None) -> bool:
    """True when today's deck has already been opened.

    One deck a day. Without this the watcher would rebuild and reopen every
    five minutes for the whole hour.
    """
    stamp = state.get("deliveredOn")
    today = (now or datetime.now()).strftime("%Y-%m-%d")
    if stamp != today:
        return False
    # Before partial hosted previews existed, deliveredOn was the only field.
    # Treat those legacy days as complete so an upgrade does not reopen an old
    # deck. Only an explicit False keeps today's completion boundary open.
    return state.get("deliveryComplete") is not False


CLIP_PREPASS_MINUTES = int(os.environ.get("VQD_CLIP_PREPASS_MINUTES", "12"))
CLIP_PREPASS_PER_CHANNEL = int(os.environ.get("VQD_CLIP_PREPASS_PER_CHANNEL", "20"))
CLIP_PREPASS_HOUR = 8          # an hour ahead of the delivery window


def clip_prepass_due(state: dict, now: datetime | None = None) -> bool:
    """True once a day, from CLIP_PREPASS_HOUR until the deck is delivered.

    The stamp is what keeps this from running on EVERY poll. deliver() gates
    itself on a window and a date; a 12-minute subprocess with no stamp of its
    own would re-fire every five minutes for the whole hour, spending the
    budget over and over on clips it already has.
    """
    if os.environ.get("VQD_SKIP_CLIPS"):
        return False
    clock = now or datetime.now()
    if clock.hour < CLIP_PREPASS_HOUR or clock.hour >= LATE_DELIVERY_CUTOFF:
        return False
    return state.get("clipPrepassOn") != clock.strftime("%Y-%m-%d")


def clip_batch_paths(stdout: str) -> list[Path]:
    """Existing clip batch paths printed by clip_channels, on any host."""
    paths = []
    for line in stdout.splitlines():
        path = Path(line.strip())
        if path.name.startswith("c-clip-") and path.suffix == ".json" and path.exists():
            paths.append(path)
    return paths


def run_clip_prepass(state: dict, now: datetime | None = None) -> list[Path]:
    """Harvest the curated clip channels ahead of the morning deck.

    Runs from the POLL LOOP, not from deliver(), and an hour before the
    delivery window — the cards are then already on disk when the deck is
    assembled. Two reasons it cannot live inside deliver():

    - deliver() runs on every poll, so a 12-minute subprocess in there makes
      detection blind for 12 of every 5 minutes and re-bills the budget each
      time. Processing cadence and delivery cadence are separate clocks.
    - a clip-channel outage would then take the whole deck down with it.

    Bounded, stamped, and isolated: whatever it produces joins the deck,
    whatever it does not, the VOD cards still ship. The heartbeat keeps
    beating throughout, or --status reads STALE during a healthy pre-pass.
    """
    if not heavy_work_allowed():
        log.info("battery power — deferring clip pre-pass until AC")
        return []

    clock = now or datetime.now()
    state["clipPrepassOn"] = clock.strftime("%Y-%m-%d")   # stamp BEFORE work
    save_state(state)

    stop_beating = threading.Event()

    def keep_beating() -> None:
        while not stop_beating.wait(HEARTBEAT_INTERVAL_SECONDS):
            try:
                fresh = load_state()
                fresh["heartbeatWork"] = "clip pre-pass"
                write_heartbeat(fresh, fresh.get("live", {}))
            except Exception:
                pass

    beater = threading.Thread(target=keep_beating, daemon=True)
    beater.start()
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, str(WORKER / "clip_channels.py"),
             "--budget-minutes", str(CLIP_PREPASS_MINUTES),
             "--per-channel", str(CLIP_PREPASS_PER_CHANNEL)],
            cwd=str(WORKER.parent), capture_output=True, text=True,
            env=os.environ.copy(), timeout=CLIP_PREPASS_MINUTES * 60 + 180,
            check=False)
        out = proc.stdout or ""
    except subprocess.TimeoutExpired:
        log.warning("clip pre-pass overran its budget — deck continues without it")
        return []
    except Exception as exc:  # noqa: BLE001
        log.warning("clip pre-pass failed: %s — deck continues without it", exc)
        return []
    finally:
        stop_beating.set()
        beater.join(timeout=5)

    produced = clip_batch_paths(out)

    # Record in state so deliver() finds them even if the process restarts
    # between the pre-pass and the window — launchd wakes the agent on every
    # lid-open, and an in-memory list would not survive that.
    fresh = load_state()
    fresh["clipPrepassOn"] = state["clipPrepassOn"]
    fresh["clipBatches"] = [str(p) for p in produced]
    fresh["clipPrepassAt"] = datetime.now(timezone.utc).isoformat()
    # Every pass's batches, not just the latest pass's. The clip pass now runs
    # in the daytime cycles too (George, 13 Nov: wake up to ~100 quotes), and
    # clipBatches is overwritten by each pass, so a clip cut at 14:00 would
    # have vanished by the 17:00 pass. clip_batches() reads this log back for
    # everything cut since the last deck. Three days is longer than any gap
    # between decks; older entries are dropped.
    fresh["clipLog"] = _prune_clip_log(fresh.get("clipLog", [])) + [
        {"path": str(p), "at": fresh["clipPrepassAt"]} for p in produced]
    save_state(fresh)
    state.update({k: fresh[k] for k in
                  ("clipBatches", "clipPrepassAt", "clipPrepassOn", "clipLog")})

    log.info("clip pre-pass: %d batch(es) in %.0f min",
             len(produced), (time.monotonic() - started) / 60)
    return produced


CLIP_LOG_DAYS = 3


def _prune_clip_log(entries: list) -> list:
    keep = []
    floor = datetime.now(timezone.utc) - timedelta(days=CLIP_LOG_DAYS)
    for entry in entries or []:
        try:
            when = datetime.fromisoformat(entry["at"])
        except (KeyError, TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when >= floor:
            keep.append(entry)
    return keep


def clip_batches(state: dict, now: datetime | None = None) -> list[Path]:
    """The clip batches this deck should carry: everything cut since the last
    deck, and never anything older.

    A stale batch file on /tmp outlives the day that produced it, and a clip
    card looks identical whether it was cut this morning or last week. So the
    morning pre-pass's own list counts only on its own day (clipPrepassOn), and
    batches cut by the daytime cycles count only when the clip log stamps them
    after the delivery cutoff, the same watermark the Twitch batches use: a
    clip cut at 14:00 yesterday belongs to this morning's deck, one cut before
    yesterday's deck went out already had its turn.
    """
    clock = now or datetime.now()
    out: list[Path] = []
    if state.get("clipPrepassOn") == clock.strftime("%Y-%m-%d"):
        out = [p for p in (Path(s) for s in state.get("clipBatches", [])) if p.exists()]
    log_entries = state.get("clipLog") or []
    if log_entries:
        cutoff = delivery_period_cutoff(state, OVERNIGHT_HOURS, clock)
        for entry in log_entries:
            try:
                when = datetime.fromisoformat(entry["at"])
            except (KeyError, TypeError, ValueError):
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            path = Path(entry.get("path", ""))
            if when >= cutoff and path.exists() and path not in out:
                out.append(path)
    return out


def deliver(state: dict, force: bool = False,
            now: datetime | None = None,
            window_hours: float | None = None) -> Path | None:
    """Build the night's deck and put it on screen. None if there is nothing.

    The editor's rule: "no point having it on disk — needs to be automatically
    launched in Google Chrome when ready each time, do not send otherwise."
    So the deck is not a file that gets announced; it is a window that appears.

    ONE deck per day, in the morning window. Work continues around the clock —
    a stream that ends at 3am is transcribed at 3am — but the cards accumulate
    and are delivered together, so the editor gets one deck covering every
    streamer who went live rather than a trickle of small ones.

    An empty deck is never opened. A night with no usable cards should look
    like silence, not like a blank page demanding attention.

    `now` is injectable so the schedule can be tested without waiting for
    9am; datetime.now cannot be monkeypatched on a C type.
    """
    clock = now or datetime.now()
    today = clock.strftime("%Y-%m-%d")
    delivery_complete = True
    if not force:
        if already_delivered_today(state, clock):
            log.debug("today's deck has already been delivered")
            return None
        if not in_delivery_window(clock):
            # Past the window with nothing delivered means the machine was
            # asleep or off through 9-10am. Deliver late rather than skip the
            # day — but only until early afternoon. Without an upper bound
            # this fired at 23:45, which is not a morning deck by any reading;
            # cards arriving at midnight are tomorrow's problem, and tomorrow
            # the window opens again anyway.
            if clock.hour < DELIVER_TO_HOUR or clock.hour >= LATE_DELIVERY_CUTOFF:
                log.debug("outside the delivery window — holding the deck")
                return None
            log.info("delivery window was missed — delivering late")

        # One deck means later cards cannot catch up after an early open: the
        # deliveredOn stamp suppresses every rebuild for the rest of the day.
        # Let the priority wave finish, but only until 09:45 — a complete deck
        # at lunchtime is worse than a useful partial in the promised window.
        priority_pending = _priority_work_pending(state)
        partial_already_hosted = (
            state.get("deliveredOn") == today
            and state.get("deliveryComplete") is False
        )
        if partial_already_hosted and priority_pending:
            log.debug("today's partial deck is hosted; waiting for priority work")
            return None
        before_deadline = (clock.hour == DELIVER_FROM_HOUR
                           and clock.minute < DELIVERY_HARD_DEADLINE_MINUTE)
        if priority_pending and before_deadline:
            log.info("priority work still queued — holding deck until 09:%02d",
                     DELIVERY_HARD_DEADLINE_MINUTE)
            return None
        delivery_complete = not priority_pending

    tag = clock.strftime("%b%d").lower()

    # Clip cards from this morning's pre-pass join the VOD cards in ONE deck.
    # The pre-pass ran an hour ago from the poll loop; this only collects what
    # it left. Building it here would blind detection for 12 minutes and
    # re-bill the budget on every poll of the window.
    period_start = delivery_period_cutoff(state, OVERNIGHT_HOURS, clock)

    def delivery_batches(snapshot: dict) -> list[Path]:
        if window_hours is not None:
            # A REBUILD of a deck that already went out today. The normal cutoff starts at the last
            # delivery, which is right for one deck a day and wrong here: on 20 September the deck was
            # published at 09:39 with a defect, and a rebuild an hour later would have carried one
            # streamer's cards and dropped the other 75. A plain window sees the whole night again.
            paths = recent_batches(snapshot, hours=window_hours)
        else:
            paths = recent_batches(snapshot, hours=OVERNIGHT_HOURS, now=clock)
        paths += clip_batches(snapshot, clock)
        return paths

    batches = delivery_batches(state)
    cloud = bool(os.environ.get("VQD_CLOUD"))
    if cloud and not force:
        candidate_cards = raw_batch_quote_count(batches)
        target_min, _target_goal = daily_card_targets()
        commit_state_patch(state, {
            "volumeCandidateCards": candidate_cards,
            "volumeTargetMin": target_min,
        })
        before_volume_deadline = (
            clock.hour == DELIVER_FROM_HOUR
            and clock.minute < DELIVERY_HARD_DEADLINE_MINUTE
        )
        if candidate_cards < target_min and before_volume_deadline:
            log.warning(
                "daily deck has only %d raw candidate card(s), below %d; "
                "holding until 09:%02d for more sources",
                candidate_cards,
                target_min,
                DELIVERY_HARD_DEADLINE_MINUTE,
            )
            return None
    builder = build_delivery_deck if cloud and not force else build_deck

    def build_or_reuse(current_batches: list[Path]) -> Path | None:
        if not (cloud and not force):
            return builder(tag, current_batches)
        snapshot = batch_file_snapshot(current_batches)
        candidate = delivery_candidate_path(tag)
        if (snapshot and state.get("volumePreviewInputs") == snapshot
                and not candidate.is_symlink()
                and candidate.is_file()
                and state.get("volumePreviewFingerprint")
                == deck_fingerprint(candidate)):
            return candidate
        commit_state_patch(
            state,
            removals=(
                "volumePreviewInputs",
                "volumePreviewOn",
                "volumePreviewFingerprint",
                "volumeSuitableCards",
                "volumeHeldCards",
            ),
        )
        try:
            stage_root, staged_batches = stage_delivery_batches(
                current_batches, snapshot
            )
        except (OSError, ValueError) as error:
            log.warning("could not stage immutable preview inputs: %s", error)
            return None
        try:
            try:
                staged_worker, build_env = stage_delivery_builder_inputs(
                    stage_root, snapshot
                )
            except (OSError, ValueError) as error:
                log.warning(
                    "could not stage immutable builder inputs: %s", error
                )
                return None
            built = builder(
                tag,
                staged_batches,
                worker_root=staged_worker,
                build_env=build_env,
            )
        finally:
            shutil.rmtree(stage_root, ignore_errors=True)
        if built and Path(built).resolve() == candidate.resolve():
            final_snapshot = batch_file_snapshot(current_batches)
            final_fingerprint = (
                deck_fingerprint(candidate)
                if not candidate.is_symlink() else ""
            )
            if final_snapshot != snapshot or not final_fingerprint:
                log.warning(
                    "preview inputs changed while rendering; discarding stale candidate"
                )
                with contextlib.suppress(OSError):
                    candidate.unlink()
                return None
            commit_state_patch(
                state,
                {
                    "volumePreviewInputs": final_snapshot,
                    "volumePreviewFingerprint": final_fingerprint,
                },
            )
        return built

    deck = build_or_reuse(batches)
    if not deck:
        log.info("nothing fresh to show")
        return None

    # Building can overlap a queued priority VOD finishing and atomically moving
    # from queue -> processed. Completion must never be inferred from the empty
    # queue while the deck still reflects the earlier batch snapshot. Rebuild
    # once from the authoritative batch list when it changed. If it changes
    # again during that rebuild, publish only as incomplete; the next poll will
    # rebuild and upgrade it rather than notifying a stale deck as complete.
    if not force:
        authoritative = load_state() if STATE.exists() else state
        refreshed_batches = delivery_batches(authoritative)
        if refreshed_batches != batches:
            batches = refreshed_batches
            deck = build_or_reuse(batches)
            if not deck:
                log.info("authoritative deck rebuild produced nothing")
                return None
        authoritative = load_state() if STATE.exists() else state
        delivery_complete = (
            not _priority_work_pending(authoritative)
            and delivery_batches(authoritative) == batches
        )

    cards, suitable_cards, held_cards = rendered_deck_counts(deck)
    if (cards == 0
            and Path(deck).resolve() != delivery_candidate_path(tag).resolve()):
        # Unit fakes and legacy callers may return an already-published path.
        cards = deck_card_count(tag)
        suitable_cards, held_cards = cards, 0
    if cards == 0:
        log.info("deck built but empty — not opening")
        return None

    target_min, _target_goal = daily_card_targets()
    volume_patch: dict[str, object] = {
        "volumeSuitableCards": suitable_cards,
        "volumeHeldCards": held_cards,
        "volumeTargetMin": target_min,
    }
    if cloud and not force:
        volume_patch["volumePreviewOn"] = clock.strftime("%Y-%m-%d")
    commit_state_patch(state, volume_patch)
    before_volume_deadline = (
        clock.hour == DELIVER_FROM_HOUR
        and clock.minute < DELIVERY_HARD_DEADLINE_MINUTE
    )
    if (cloud and not force and suitable_cards < target_min
            and before_volume_deadline):
        log.warning(
            "daily deck has only %d suitable card(s) plus %d voice hold(s), "
            "below %d; keeping the preview private until 09:%02d",
            suitable_cards,
            held_cards,
            target_min,
            DELIVERY_HARD_DEADLINE_MINUTE,
        )
        return None

    published_sha256 = ""
    if cloud and not force:
        preview_fingerprint = str(
            state.get("volumePreviewFingerprint") or ""
        )
        published = publish_delivery_deck(
            tag, deck, preview_fingerprint
        )
        if published is None:
            log.error("accepted deck could not be atomically published")
            return None
        deck = published
        published_fingerprint = deck_fingerprint(deck)
        published_sha256 = published_fingerprint.rsplit(":", 1)[-1]
        if (not published_fingerprint
                or published_sha256 != preview_fingerprint.rsplit(":", 1)[-1]):
            log.error("published deck bytes differ from the accepted candidate")
            return None
        commit_state_patch(
            state,
            removals=(
                "volumePreviewInputs",
                "volumePreviewOn",
                "volumePreviewFingerprint",
            ),
        )
    else:
        published_fingerprint = deck_fingerprint(deck)
        published_sha256 = (
            published_fingerprint.rsplit(":", 1)[-1]
            if published_fingerprint else ""
        )

    deck_at = datetime.now(timezone.utc).isoformat()
    commit_state_patch(state, {
        "lastDeck": str(deck),
        "lastDeckAt": deck_at,
        "lastDeckCards": cards,
        "volumeDeliveredCards": suitable_cards,
        "volumeHeldCards": held_cards,
        "volumeDeliveredSha256": published_sha256,
        "volumeTargetMin": target_min,
        "deliveryPeriodOn": clock.strftime("%Y-%m-%d"),
        "deliveryPeriodStart": period_start.isoformat(),
    })
    log.info(
        "deck ready: %s (%d total, %d suitable, %d voice holds)",
        deck, cards, suitable_cards, held_cards)
    opened = open_deck(
        deck,
        state,
        cards=cards,
        delivery_complete=delivery_complete,
    )
    fingerprint = deck_fingerprint(deck)
    if opened or (fingerprint and state.get("openedFingerprint") == fingerprint):
        commit_state_patch(
            state, {
                "deliveredOn": today,
                "deliveryComplete": delivery_complete,
            },
        )
    return deck


def write_heartbeat(state: dict, live: dict, note: str = "") -> None:
    """Record that a poll happened, even when nothing interesting did.

    A watcher that is DOWN looks exactly like a watcher with nothing to do:
    both produce no log lines and no deck. This one was unloaded during a
    deploy and stayed down, and the only symptom was the editor asking why he
    had not seen anything.

    The heartbeat makes the difference visible — `--status` reads it, and a
    stale timestamp is proof the watcher is not running.
    """
    state["heartbeat"] = datetime.now(timezone.utc).isoformat()
    state["heartbeatLive"] = sorted(live)
    if note:
        state["heartbeatNote"] = note
    save_state(state)


def status_report(state: dict) -> str:
    """A one-screen answer to 'is this thing working?'"""
    lines = []
    beat = state.get("heartbeat")
    if not beat:
        lines.append("NEVER POLLED — the watcher has not run since state was reset")
    else:
        try:
            last = datetime.fromisoformat(beat)
            age = (datetime.now(timezone.utc) - last).total_seconds() / 60
            working = state.get("heartbeatWork")
            # A stale "busy" marker is worse than no marker. This field is
            # written when a long transcription starts and cleared when it
            # ends — so if the watcher is killed mid-run it stays set forever,
            # and --status cheerfully reported "BUSY — transcribing s0mcs" for
            # 12 hours while nothing was running and no deck was built.
            #
            # Transcription is bounded (~40 min/VOD, two VODs queued at most),
            # so a busy claim older than that is a corpse, not work.
            if working and age > BUSY_CLAIM_MAX_MINUTES:
                health = (f"DEAD — claims to be transcribing {working}, but the "
                          f"last poll was {age:.0f} min ago. Is the agent loaded?")
            elif working:
                health = f"BUSY — transcribing {working}"
            else:
                health = "OK" if age < 15 else "STALE — is the agent loaded?"
            lines.append(f"last poll: {age:.0f} min ago  [{health}]")
        except ValueError:
            lines.append(f"last poll: unparseable ({beat!r})")

    live = state.get("heartbeatLive") or []
    lines.append(f"live now: {', '.join(live) if live else 'nobody'}")

    processed = state.get("processed", [])
    lines.append(f"processed: {len(processed)} VOD(s)")
    for entry in processed[-5:]:
        lines.append(f"    {entry['login']:14} {entry.get('at', '')[:16]}")

    queue = state.get("queue", [])
    if queue:
        lines.append(f"QUEUED: {len(queue)} VOD(s) waiting "
                     f"(~{len(queue) * 40} min of transcription)")
        for item in queue[:5]:
            lines.append(f"    {item['login']:14} {item['vod']}")

    storage_hold = state.get("storageHold") or {}
    if storage_hold:
        lines.append(
            f"STORAGE HOLD: {storage_hold.get('login', '?')} "
            f"{storage_hold.get('vod', '?')} until "
            f"{storage_hold.get('until', '?')[:16]}")

    failed = state.get("failed", [])
    if failed:
        lines.append("retry queue:")
        for entry in failed:
            lines.append(f"    {entry['login']:14} attempt {entry.get('attempts', 0)}")

    skipped = state.get("skipped", [])
    if skipped:
        lines.append(f"skipped: " + ", ".join(
            f"{e['login']} ({e['reason']})" for e in skipped))

    deck = state.get("lastDeck")
    if deck:
        lines.append(f"last deck: {Path(deck).name} "
                     f"({state.get('lastDeckCards', '?')} cards, "
                     f"{state.get('lastDeckAt', '')[:16]})")
        shown = "yes" if state.get("openedFingerprint") else "NOT SHOWN"
        lines.append(f"    opened in Chrome: {shown}")
    else:
        lines.append("last deck: none built yet")

    # When the next one is due. Cards accumulate overnight and ship together.
    if already_delivered_today(state):
        lines.append(f"next deck: tomorrow {DELIVER_FROM_HOUR:02d}:00 "
                     "(today's already delivered)")
    elif in_delivery_window():
        lines.append("next deck: due now — inside the delivery window")
    else:
        now = datetime.now()
        when = "today" if now.hour < DELIVER_FROM_HOUR else "tomorrow"
        lines.append(f"next deck: {when} {DELIVER_FROM_HOUR:02d}:00-"
                     f"{DELIVER_TO_HOUR:02d}:00 (work continues meanwhile)")
    return "\n".join(lines)


def coverage_report(client: TwitchClient, state: dict,
                    hours: int = CATCH_UP_HOURS) -> str:
    """Every VOD in the window and what happened to it.

    The editor asked "are you looking across all of the streamers from last
    night?" — a question the desk could not previously answer. This walks all
    watched logins, lists every archive in the window, and says which are
    processed, queued, skipped, too short, or UNACCOUNTED FOR.

    Anything in the last column is a hole. There should never be one.

    A stream still ON AIR is reported as "live now", not as a hole: its VOD is
    still being written and is deliberately left alone until it finishes. The
    first version of this report called those holes and read like an alarm on
    a perfectly healthy night.
    """
    logins = watched_logins()
    processed = {e.get("vod") for e in state.get("processed", [])}
    skipped = {e.get("vod") for e in state.get("skipped", [])}
    queued = {e.get("vod") for e in state.get("queue", [])}
    failed = {e.get("vod") for e in state.get("failed", [])}

    try:
        live_now = set(poll_live(client, logins))
    except Exception:  # noqa: BLE001 - the report must still render
        live_now = set()

    rows, holes = [], []
    for login in logins:
        for vod in recent_vods(client, login):
            try:
                created = datetime.fromisoformat(
                    vod["created_at"].replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            age = (datetime.now(timezone.utc) - created).total_seconds() / 3600
            if age > hours:
                continue
            vod_id = vod["id"]
            minutes = (parse_duration(vod.get("duration", "")) or 0) / 60

            if vod_id in processed or already_processed(vod_id):
                status = "processed"
            elif vod_id in queued:
                status = "queued"
            elif vod_id in failed:
                status = "retrying"
            elif vod_id in skipped:
                status = "skipped"
            elif login in live_now:
                status = "live now"
            elif minutes < MIN_STREAM_MINUTES:
                status = f"too short ({minutes:.0f}m)"
            else:
                status = "UNACCOUNTED FOR"
                holes.append(f"{login} {vod_id} {vod.get('duration')}")
            rows.append((created, login, vod.get("duration", "?"), status,
                         vod.get("title", "")[:38]))

    rows.sort()
    lines = [f"{len(logins)} streamers watched, last {hours}h:"]
    for created, login, dur, status, title in rows:
        lines.append(f"  {created:%a %H:%M}  {login:14} {dur:>9}  "
                     f"{status:16} {title}")
    if not rows:
        lines.append("  (no VODs in the window)")
    lines.append("")
    lines.append(f"holes: {len(holes)}" + (" — " + "; ".join(holes) if holes else " ✓"))
    return "\n".join(lines)


def tick(client: TwitchClient, state: dict, settle_minutes: float) -> list[str]:
    """One poll. Returns the logins whose finished VODs were processed."""
    logins = watched_logins()
    if not logins:
        return []

    live_now = poll_live(client, logins)
    state["lastPoll"] = datetime.now(timezone.utc).isoformat()
    write_heartbeat(state, live_now)
    was_live = state.get("live", {})
    finished: list[str] = []

    # Newly live, or still live.
    for login, stream in live_now.items():
        if not is_on_topic(stream):
            if login in was_live:
                log.info("%s switched to %s — retaining the earlier on-topic "
                         "watch until the stream ends",
                         login, stream.get("game"))
                was_live[login].update({
                    "seenAt": datetime.now(timezone.utc).isoformat(),
                    "currentGame": stream.get("game", ""),
                    "currentTitle": stream.get("title", ""),
                })
            continue
        if login not in was_live:
            log.info("LIVE %s — %s (%d viewers) %s", login, stream["game"],
                     stream["viewers"], stream["title"][:60])
        was_live[login] = {**stream, "seenAt": datetime.now(
            timezone.utc).isoformat()}

    # Gone offline since the last poll.
    for login in list(was_live):
        if login in live_now:
            continue
        stream = was_live[login]
        minutes = stream_minutes(stream)
        if minutes and minutes < MIN_STREAM_MINUTES:
            log.info("%s ended after %.0f min — too short, skipping",
                     login, minutes)
            was_live.pop(login, None)
            continue

        # Let Twitch finalise the recording before asking for it.
        seen = stream.get("seenAt", "")
        try:
            gone_for = (datetime.now(timezone.utc) - datetime.fromisoformat(
                seen)).total_seconds() / 60
        except ValueError:
            gone_for = settle_minutes
        if gone_for < settle_minutes:
            continue

        log.info("%s went offline after ~%.0f min — looking for the VOD",
                 login, minutes)
        vod = newest_vod(client, login)
        was_live.pop(login, None)
        if not vod:
            log.warning("no VOD published for %s", login)
            continue
        if already_processed(vod["id"]):
            # Read while it was live: the rest, from where the reading stopped.
            if (queue_after_live(state, login, vod["id"], parse_duration(vod.get("duration", "")) or 0)
                    or queue_vod_rest(state, login, vod["id"])):
                finished.append(login)
            else:
                log.info("%s VOD %s already processed", login, vod["id"])
            continue
        # QUEUE it — never process inline. See drain_queue().
        enqueue_vod(state, login, vod["id"], parse_duration(vod.get("duration", "")) or 0)
        finished.append(login)

    state["live"] = was_live
    save_state(state)

    # The deck is built after the queue drains, not here — at this point the
    # VODs have only been queued, so there is nothing to put in it yet.
    if finished:
        log.info("%d stream(s) finished and queued, %d still live",
                 len(finished), len(was_live))

    return finished


def enqueue(state: dict, login: str, vod_id: str) -> None:
    """Add a VOD to the work queue, once.

    Deactivated streamers are refused here as well as in watched_logins().
    mixwell was recorded as live before he was dropped from the roster, so
    when he went offline the stale `live` entry queued him anyway — the filter
    upstream cannot help once someone is already being tracked.
    """
    if login.lower() not in {l.lower() for l in watched_logins()}:
        log.info("not queueing %s — no longer watched", login)
        state["live"] = {k: v for k, v in state.get("live", {}).items()
                         if k.lower() != login.lower()}
        save_state(state)
        return
    queue = state.setdefault("queue", [])
    if any(item["vod"] == vod_id for item in queue):
        return
    if already_processed(vod_id):
        return
    queue.append({"login": login, "vod": vod_id,
                  "queuedAt": datetime.now(timezone.utc).isoformat()})
    log.info("queued %s VOD %s (%d waiting)", login, vod_id, len(queue))
    save_state(state)


def enqueue_vod(state: dict, login: str, vod_id: str, seconds: float | None = None) -> None:
    """Queue a finished VOD: all its sections at once when its length is known (plan_sections)."""
    keys = plan_sections(login, vod_id, seconds)
    if len(keys) > 1:
        done = {str(e.get("vod")) for name in ("processed", "skipped") for e in state.get(name, [])}
        keys = [key for key in keys if key == str(vod_id) or key not in done]
        log.info("%s VOD %s is %.1f h: queued as %d sections of %.1f h", login, vod_id,
                 (seconds or 0) / 3600, len(keys), section_seconds() / 3600)
    for key in keys:
        enqueue(state, login, key)


_CAFFEINATE_PROC: subprocess.Popen | None = None


def on_ac_power() -> bool:
    """True on mains power; unknown degrades toward processing, not silence."""
    try:
        done = subprocess.run(
            ["/usr/bin/pmset", "-g", "batt"], capture_output=True,
            text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return True
    first = (done.stdout or "").splitlines()[:1]
    if not first:
        return True
    if "Battery Power" in first[0]:
        return False
    return True


def heavy_work_allowed() -> bool:
    """Power gating is explicit so tests/libraries do not read host state."""
    required = os.environ.get("VQD_REQUIRE_AC", "").lower() in {
        "1", "true", "yes", "on"}
    return not required or on_ac_power()


def should_hold_awake(state: dict, now: datetime | None = None) -> bool:
    """Always hold the watcher's AC-only system-sleep assertion.

    A time window cannot re-arm itself: if the Mac releases at 10:00 and idle
    sleeps at 10:01, no Python runs at 18:00. A scheduled pmset wake would fix
    that but requires an administrator password. `caffeinate -s` is the safe
    no-admin alternative: it prevents system sleep only while on AC, leaves
    display sleep alone, and has no sleep assertion on battery.
    """
    return True


def maintain_wake_assertion(state: dict, now: datetime | None = None) -> bool:
    """Hold an AC-only system-sleep assertion while the desk needs it.

    `-s` is deliberately AC-only. `-i` would keep the Mac awake on battery and
    recreate the exact failure seen on Sep 6: it hibernated at 1% and no code
    ran until 14:16. This cannot make a closed/dead Mac work; it keeps a
    plugged-in one from idle-sleeping through the night.

    Returns True while an assertion is active.
    """
    global _CAFFEINATE_PROC

    if sys.platform != "darwin":
        return False

    if _CAFFEINATE_PROC is not None and _CAFFEINATE_PROC.poll() is not None:
        _CHILDREN.discard(_CAFFEINATE_PROC)
        _CAFFEINATE_PROC = None

    wanted = should_hold_awake(state, now)
    if wanted and _CAFFEINATE_PROC is None:
        proc = subprocess.Popen(
            ["/usr/bin/caffeinate", "-s", "-w", str(os.getpid())],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _CAFFEINATE_PROC = proc
        _CHILDREN.add(proc)
        log.info("AC sleep prevention enabled for unattended operation")

    return _CAFFEINATE_PROC is not None


PREFETCH_AHEAD = 4
PREFETCH_LOG = Path.home() / "vqd-data" / "prefetch.log"
_PREFETCH_PROC: subprocess.Popen | None = None


def _vod_number(item: dict) -> int:
    try:
        return int(item.get("vod", 0))
    except (TypeError, ValueError):
        return 0


def _newest_first(item: dict) -> tuple[int, int]:
    """Sort key, newest first: the VOD id, then where in it the section starts.

    A section key used to count as VOD 0, so it went behind everything its streamer had; with planned
    sections that put a long stream's opening hours ahead of its last ones. The newest hours of the
    newest stream come first now. Only with several workers; one keeps the old order exactly.
    """
    vod, _, start = str(item.get("vod", "")).partition("@")
    try:
        number = int(vod)
    except ValueError:
        number = 0
    return number, int(start) if start.isdigit() else 0


def order_queue(queue: list[dict]) -> list[dict]:
    """Priority breadth-first: one newest VOD per streamer, then seconds.

    A selection deck needs variety before depth. With FNS x2 and sliggy x2 in
    the queue, strict priority grouping spent an extra hour on second sessions
    before shanks or s0m got one. Within each streamer the newest VOD remains
    first; across streamers PRIORITY_STREAMERS remains authoritative.
    """
    groups: dict[str, list[dict]] = {}
    for item in queue:
        groups.setdefault(item.get("login", "").lower(), []).append(item)
    within = _newest_first if VOD_WORKERS > 1 else _vod_number
    for items in groups.values():
        items.sort(key=within, reverse=True)

    def newest(login: str) -> int:
        return max(_newest_first(item)[0] for item in groups[login]) if VOD_WORKERS > 1 \
            else _vod_number(groups[login][0])

    logins = sorted(
        groups,
        key=lambda login: (priority_rank(login), -newest(login), login),
    )
    ordered: list[dict] = []
    depth = 0
    while any(depth < len(groups[login]) for login in logins):
        for login in logins:
            if depth < len(groups[login]):
                ordered.append(groups[login][depth])
        depth += 1
    return ordered


def prefetch_plan(queue: list[dict], ahead: int = PREFETCH_AHEAD) -> list[str]:
    """VOD specs to download while queue[0] is being processed.

    The current VOD is deliberately excluded so it keeps full bandwidth. Its
    own run_batch invocation downloads it normally; the next `ahead` VODs are
    network-prefetched in parallel and should be cache hits by the time MLX
    reaches them.
    """
    # An org channel's VOD is transcribed whole by the panel path, never from run_batch's audio cache,
    # so prefetching it fetched hours of audio for nothing.
    # A live piece is not prefetched either: the download has no end of its own and would wait at the
    # live edge.
    later = [item for item in queue[1:] if str(item.get("login", "")).lower() not in ORG_CHANNELS
             and not item.get("live")]
    return [f"{item['login']}:{item['vod']}" for item in later[:ahead]]


def start_queue_prefetch(queue: list[dict]) -> bool:
    """Download later queue items while MLX works on the current one.

    A separate process is deliberate. audio.py's downloader creates its own
    process group so a timeout can kill yt-dlp + ffmpeg; run_batch bridges that
    inner group from SIGTERM. Tracking the outer process in _CHILDREN means a
    launchd stop still kills the whole chain — no orphaned downloads racing
    the restart.

    Returns True only when a new prefetcher was started.
    """
    global _PREFETCH_PROC

    if not heavy_work_allowed():
        log.info("battery power — deferring parallel VOD prefetch")
        return False

    if _PREFETCH_PROC is not None:
        if _PREFETCH_PROC.poll() is None:
            return False
        _CHILDREN.discard(_PREFETCH_PROC)
        _PREFETCH_PROC = None

    specs = prefetch_plan(queue)
    if not specs:
        return False

    PREFETCH_LOG.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        sys.executable, str(WORKER / "run_batch.py"),
        "--prefetch-only",
        "--download-workers", str(min(PREFETCH_AHEAD, len(specs))),
        "--download-timeout", str(DOWNLOAD_TIMEOUT_SECONDS),
        "--vods", *specs,
    ]
    with PREFETCH_LOG.open("a", encoding="utf-8") as output:
        proc = subprocess.Popen(
            argv, stdout=output, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    _PREFETCH_PROC = proc
    _CHILDREN.add(proc)
    log.info("prefetching %d queued VOD(s) behind %s: %s",
             len(specs), queue[0]["login"], ", ".join(specs))
    return True


def _acknowledge_queue_item(queue: list[dict], item: dict) -> bool:
    """Remove only the captured work item, even if the queue changed meanwhile."""
    vod_id = item.get("vod")
    for index, candidate in enumerate(queue):
        if candidate.get("vod") == vod_id:
            queue.pop(index)
            return True
    return False


def drain_queue(state: dict, budget_seconds: float = 3600) -> list[str]:
    """Process queued VODs, then hand control back to the poll loop.

    Transcription takes ~40 minutes. Doing it inline inside tick() meant the
    watcher stopped polling for that whole time, so any streamer who ended
    during the window was never seen going offline: their entry kept a stale
    seenAt and the VOD was silently lost. On the night this was found, the
    last poll was 23:40 and TenZ's stream ended at 23:59 — the watcher was
    already blind before the stream it was meant to catch had finished.

    The budget stops a long queue starving detection: after an hour of work
    the loop returns, polls, and comes back. Detection is cheap and must never
    wait on transcription.
    """
    queue = state.get("queue", [])
    if not queue:
        return []
    hold = state.get("budgetHold") or {}
    if hold:
        try:
            until = datetime.fromisoformat(hold["until"])
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            until = datetime.min.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) < until:
            log.info("daily budget hold until %s — %d VOD(s) remain queued",
                     until.isoformat(), len(queue))
            return []
        state.pop("budgetHold", None)
        save_state(state)
    storage_hold = state.get("storageHold") or {}
    if storage_hold:
        try:
            until = datetime.fromisoformat(storage_hold["until"])
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            until = datetime.min.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) < until:
            log.info("storage hold until %s — %d VOD(s) remain queued",
                     until.isoformat(), len(queue))
            return []
        state.pop("storageHold", None)
        save_state(state)
    if not heavy_work_allowed():
        log.info("battery power — holding %d queued VOD(s) until AC", len(queue))
        return []

    # PRIORITY BREADTH-FIRST, re-sorted on every drain.
    #
    # A 12-item queue is ~480 minutes of transcription against a shorter
    # night, so the back is not "later", it is never. One newest VOD per
    # priority streamer ships variety first; second sessions come in wave two.
    # PRIORITY_STREAMERS already orders both the VOD and clip paths.
    #
    # Re-sorting on every drain (not once at enqueue) is deliberate: a VOD
    # queued last night must yield to one queued this morning, and the order
    # has to survive a restart that rebuilds the queue from state.
    queue[:] = order_queue(queue)

    if VOD_WORKERS > 1:
        return _drain_parallel(state, queue, budget_seconds)

    # Network for later VODs overlaps the current VOD's serial MLX work.
    # Measured on six real jobs: downloads cost 9-26 min, transcription 14-35,
    # selection 1-4. The watcher previously invoked run_batch with one VOD, so
    # its existing parallel downloader had nothing to parallelise. Prefetch is
    # download-only — the machine-wide transcription lock remains untouched.
    start_queue_prefetch(queue)

    done: list[str] = []
    deadline = time.monotonic() + budget_seconds
    while queue and time.monotonic() < deadline:
        item = queue[0]
        completed_here = any(
            entry.get("vod") == item["vod"]
            for entry in state.get("processed", []))
        if completed_here or already_processed(item["vod"]):
            log.info("%s (%s) already completed — removing stale queue entry",
                     item["login"], item["vod"])
            _acknowledge_queue_item(queue, item)
            if (state.get("budgetHold") or {}).get("vod") == item["vod"]:
                state.pop("budgetHold", None)
            save_state(state)
            continue
        log.info("processing %s (%s) — %d in queue",
                 item["login"], item["vod"], len(queue))
        # Keep the heartbeat fresh while working. A VOD takes ~40 minutes and
        # the drain blocks the poll loop for its duration, so --status would
        # otherwise report "STALE — is the agent loaded?" on a watcher that is
        # busy doing exactly what it should. A false alarm in the one place
        # built to tell truth from silence is worse than no alarm.
        state["heartbeatWork"] = f"{item['login']} ({item['vod']})"
        write_heartbeat(state, state.get("live", {}))
        # Beat WHILE the work runs, not just before it. Transcription takes
        # 35-80 minutes and process_with_retry blocks for all of it, so a
        # single beat at the start leaves --status reading "82 min ago
        # [STALE]" on a watcher that is working perfectly. The heartbeat has
        # to prove liveness during the long call, not around it.
        stop_beating = threading.Event()

        def keep_beating() -> None:
            while not stop_beating.wait(HEARTBEAT_INTERVAL_SECONDS):
                try:
                    fresh = load_state()
                    fresh["heartbeatWork"] = state["heartbeatWork"]
                    write_heartbeat(fresh, fresh.get("live", {}))
                except Exception:       # a heartbeat must never kill the work
                    pass

        beater = threading.Thread(target=keep_beating, daemon=True)
        beater.start()
        try:
            # A live piece or a section with a known successor carries its own end. One worker reads
            # to it as the parallel drain does, or it would run on to the live edge or into the next.
            end = item.get("end")
            if end is None:
                ok = process_with_retry(item["vod"], item["login"], state)
            else:
                ok = process_with_retry(item["vod"], item["login"], state, end=float(end))
        finally:
            stop_beating.set()
            beater.join(timeout=5)
        # process_with_retry normally syncs this itself before saving results.
        # Keep the queue seam correct too: tests, future implementations, and
        # exceptional result paths may return without that internal save.
        sync_heartbeat_from_disk(state)
        hold = state.get("budgetHold") or {}
        storage_hold = state.get("storageHold") or {}
        if hold.get("vod") == item["vod"]:
            state.pop("heartbeatWork", None)
            save_state(state)
            log.info("holding %s (%s) in queue until budget reset",
                     item["login"], item["vod"])
            break
        if storage_hold.get("vod") == item["vod"]:
            state.pop("heartbeatWork", None)
            save_state(state)
            log.info("holding %s (%s) in queue until storage retry",
                     item["login"], item["vod"])
            break
        _acknowledge_queue_item(queue, item)
        state.pop("heartbeatWork", None)
        save_state(state)
        if ok:
            done.append(item["login"])

    if queue:
        log.info("%d VOD(s) still queued — polling before continuing",
                 len(queue))
    return done


def _process_item(item: dict) -> tuple[bool, str]:
    """process() for one queue item, passing its own end when it has one."""
    if item.get("end") is not None:
        return process(item["vod"], item["login"], end=float(item["end"]))
    return process(item["vod"], item["login"])


def _next_startable(queue: list[dict], running: list[dict]) -> dict | None:
    """The first queued item not already running. One org channel at a time: its panel pass runs in
    this process, not in a child of its own."""
    busy = {str(item.get("vod")) for item in running}
    org_busy = any(str(item.get("login", "")).lower() in ORG_CHANNELS for item in running)
    for item in queue:
        if str(item.get("vod")) in busy:
            continue
        if org_busy and str(item.get("login", "")).lower() in ORG_CHANNELS:
            continue
        return item
    return None


def _drain_parallel(state: dict, queue: list[dict], budget_seconds: float) -> list[str]:
    """drain_queue with VOD_WORKERS VODs at once.

    The same rules as the one-at-a-time loop: nothing new starts after the budget, a completed item is
    dropped as stale, a budget or storage hold stops new starts and keeps its item queued. Each worker
    runs process() (a run_batch child) and nothing else; every result is recorded here, one at a time,
    on the thread that owns `state`. The queue is re-sorted after each result, so a section a finished
    one queued takes its turn with everyone else's.
    """
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    done: list[str] = []
    deadline = time.monotonic() + budget_seconds
    running: dict[Any, dict] = {}
    held = False

    def beat() -> None:
        if running:
            state["heartbeatWork"] = ", ".join(
                f"{item['login']} ({item['vod']})" for item in running.values())
        else:
            state.pop("heartbeatWork", None)
        try:
            write_heartbeat(state, state.get("live", {}))
        except Exception:               # a heartbeat must never kill the work
            pass

    with ThreadPoolExecutor(max_workers=VOD_WORKERS, thread_name_prefix="vod") as pool:
        while True:
            while (not held and len(running) < VOD_WORKERS
                   and time.monotonic() < deadline):
                item = _next_startable(queue, list(running.values()))
                if item is None:
                    break
                completed_here = any(
                    entry.get("vod") == item["vod"] for entry in state.get("processed", []))
                if completed_here or already_processed(item["vod"]):
                    log.info("%s (%s) already completed — removing stale queue entry",
                             item["login"], item["vod"])
                    _acknowledge_queue_item(queue, item)
                    if (state.get("budgetHold") or {}).get("vod") == item["vod"]:
                        state.pop("budgetHold", None)
                    save_state(state)
                    continue
                log.info("processing %s (%s) — %d in queue, %d running", item["login"],
                         item["vod"], len(queue), len(running) + 1)
                running[pool.submit(_process_item, dict(item))] = item
                beat()
            if not running:
                break
            finished, _ = wait(list(running), timeout=HEARTBEAT_INTERVAL_SECONDS,
                               return_when=FIRST_COMPLETED)
            for future in finished:
                item = running.pop(future)
                try:
                    ok, reason = future.result()
                except Exception as exc:  # noqa: BLE001 - one VOD's crash must not stop the rest
                    log.error("%s (%s) crashed: %s", item["login"], item["vod"], exc)
                    ok, reason = False, "transient"
                ok = record_outcome(item["vod"], item["login"], state, ok, reason, item)
                hold = state.get("budgetHold") or {}
                storage_hold = state.get("storageHold") or {}
                if item["vod"] in (hold.get("vod"), storage_hold.get("vod")):
                    held = True
                    log.info("holding %s (%s) in queue until the %s hold clears", item["login"],
                             item["vod"], "budget" if hold.get("vod") == item["vod"] else "storage")
                else:
                    _acknowledge_queue_item(queue, item)
                save_state(state)
                if ok:
                    done.append(item["login"])
            if finished:
                queue[:] = order_queue(queue)
            beat()
    state.pop("heartbeatWork", None)
    save_state(state)
    if queue:
        log.info("%d VOD(s) still queued — polling before continuing", len(queue))
    return done


def run_orchestration_cycle(
        client: TwitchClient, state: dict, settle_minutes: float = SETTLE_MINUTES
) -> dict[str, object]:
    """Run one complete watcher cycle for an external scheduler such as n8n.

    Every stage is attempted even when an independent lane fails. Detection
    stays ahead of heavy work, and delivery/retry failures cannot suppress one
    another. The returned error names let the scheduler alert without exposing
    credentials or subprocess output.
    """
    result: dict[str, object] = {
        "caughtUp": [],
        "detected": [],
        "processed": [],
        "retried": [],
        "errors": [],
    }
    errors: list[str] = result["errors"]  # type: ignore[assignment]

    def attempt(name: str, call, default):
        try:
            return call()
        except Exception as exc:  # noqa: BLE001 - later stages must still run
            log.exception("orchestration cycle %s failed: %s", name, exc)
            errors.append(name)
            return default

    attempt(
        "heartbeat",
        lambda: write_heartbeat(state, state.get("live", {}), note="n8n cycle"),
        None,
    )
    if os.environ.get("VQD_CLOUD"):
        attempt("notification", lambda: retry_cloud_notification(state), False)

    if state.get("lastPoll"):
        result["caughtUp"] = attempt(
            "poll-gap-catch-up", lambda: catch_up_if_poll_gap(client, state), []
        )
    else:
        result["caughtUp"] = attempt(
            "startup-catch-up", lambda: catch_up(client, state), []
        )

    attempt("wake-assertion", lambda: maintain_wake_assertion(state), None)
    attempt("pending-deck", lambda: open_pending_deck(state), False)
    result["detected"] = attempt(
        "detection", lambda: tick(client, state, settle_minutes), []
    )
    if attempt("clip-prepass-due", lambda: clip_prepass_due(state), False):
        attempt("clip-prepass", lambda: run_clip_prepass(state), [])
    result["processed"] = attempt("queue-drain", lambda: drain_queue(state), [])
    attempt("delivery", lambda: deliver(state), None)
    result["retried"] = attempt("failed-retry", lambda: retry_failed(state), [])
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", type=int, default=300,
                        help="seconds between polls")
    parser.add_argument("--settle", type=float, default=SETTLE_MINUTES,
                        help="minutes to wait after a stream ends")
    parser.add_argument("--once", action="store_true",
                        help="single Twitch poll then exit (diagnostics only)")
    parser.add_argument(
        "--cycle-once", action="store_true",
        help="run one complete orchestration cycle for an external scheduler",
    )
    parser.add_argument("--no-catch-up", action="store_true",
                        help="skip the startup scan for missed VODs")
    parser.add_argument("--status", action="store_true",
                        help="report health and exit — a stale heartbeat means "
                             "the agent is not running")
    parser.add_argument("--coverage", action="store_true",
                        help="every VOD in the window and what happened to it; "
                             "'UNACCOUNTED FOR' means a hole in the scan")
    parser.add_argument("--deliver-now", action="store_true",
                        help="build and open the deck immediately, ignoring "
                             "the morning window")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    # launchd sends SIGTERM on unload. Without these, a download in flight
    # survives as an orphan and races the next start for the same VOD.
    signal.signal(signal.SIGTERM, _terminate_children)
    signal.signal(signal.SIGINT, _terminate_children)
    atexit.register(_terminate_children)

    if args.status:
        print(status_report(load_state()))
        return 0

    client_id = os.getenv("TWITCH_CLIENT_ID")
    secret = os.getenv("TWITCH_CLIENT_SECRET")
    if not client_id or not secret:
        print("TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET must be set")
        return 2
    client = TwitchClient(client_id, secret)
    state = load_state()

    if args.cycle_once:
        result = run_orchestration_cycle(client, state, args.settle)
        print(json.dumps(result, sort_keys=True))
        return 1 if result["errors"] else 0

    if args.coverage:
        print(coverage_report(client, state))
        return 0

    if args.deliver_now:
        deck = deliver(state, force=True)
        print(f"opened {deck}" if deck else "nothing to deliver")
        return 0

    if args.once:
        logins = watched_logins()
        live = poll_live(client, logins)
        print(f"watching {len(logins)} streamer(s); {len(live)} live")
        for login, stream in sorted(live.items()):
            mark = "ON-TOPIC " if is_on_topic(stream) else "other game"
            print(f"  {mark} {login:14} {stream['game'][:18]:20} "
                  f"{stream['viewers']:>6}v  {stream['title'][:44]}")
        done = tick(client, state, args.settle)
        if done:
            print(f"processed: {', '.join(done)}")
        return 0

    log.info("watching %d streamer(s) every %ds",
             len(watched_logins()), args.interval)
    # Record liveness immediately. Catch-up can transcribe for half an hour
    # before the first poll, and during that window --status would otherwise
    # report NEVER POLLED on a perfectly healthy watcher. Seed lastPoll too so
    # the first loop does not repeat the startup catch-up it just completed.
    state["lastPoll"] = datetime.now(timezone.utc).isoformat()
    write_heartbeat(state, {}, note="started, catch-up in progress")

    # Anything that ended while nothing was running — a closed laptop should
    # not cost a night's cards.
    if not args.no_catch_up:
        try:
            caught = catch_up(client, state)
            if caught:
                log.info("catch-up queued: %s", ", ".join(caught))
        except Exception as exc:  # noqa: BLE001
            log.exception("catch-up failed: %s", exc)

    while True:
        try:
            # Re-read shared state at the top of every poll.
            #
            # This service holds a state dict for its whole life, so anything
            # written by another process — a manual run recording a processed
            # VOD, an on-demand run, the clip pre-pass — was silently
            # overwritten by the next save. Long-lived in-memory state is the
            # same lost-update bug as an unlocked read-modify-write, just
            # stretched over hours.
            #
            # MERGE EVERYTHING, don't whitelist. This was a fixed list of
            # ("processed", "failed", "skipped", "queue"), and the first new
            # key added afterwards — clipBatches, from the clip pre-pass —
            # was silently dropped: 34 paid-for cards written to state, then
            # erased by this loop's next save, with the clips still marked
            # seen so they would never be rebuilt. A whitelist here goes
            # stale every time anything learns to write state.
            #
            # The exception is keys this process owns and is actively
            # mutating, where the on-disk copy is the stale one.
            OWNED = {"live", "heartbeat", "heartbeatWork", "lastPoll"}
            merge_fresh_state(state, load_state(), OWNED)

            # Telegram outages do not lose a finished cloud deck. A fingerprint
            # mismatch is retried on every poll until the stable /latest URL is
            # acknowledged by the Bot API.
            if os.environ.get("VQD_CLOUD"):
                retry_cloud_notification(state)

            # Catch streams that both started and ended during a long MLX
            # drain or a short sleep. Heartbeat stays fresh during work, so it
            # cannot answer this; lastPoll measures the Twitch API boundary.
            caught = catch_up_if_poll_gap(client, state)
            if caught:
                log.info("poll-gap catch-up queued: %s", ", ".join(caught))

            # Keep a plugged-in Mac awake continuously. launchd restarts AFTER
            # wake; it cannot execute Python while the machine is hibernating.
            maintain_wake_assertion(state)

            # A deck built while the laptop was shut waits here until the
            # screen comes back, so it is on screen when the lid opens.
            open_pending_deck(state)

            # Detect first, always. This is a few API calls and must never be
            # delayed by work — a blind watcher misses streams ending.
            tick(client, state, args.settle)

            # Curated clip pre-pass, an hour before the window, once a day.
            # It preempts queued Twitch transcription: a single long VOD at
            # 08:00 must not make the editor-selected clips miss the 09:00 deck.
            # Detection still ran first, and a YouTube failure remains isolated.
            if clip_prepass_due(state):
                try:
                    run_clip_prepass(state)
                except Exception as exc:      # noqa: BLE001
                    log.exception("clip pre-pass failed, deck continues: %s", exc)

            # Then drain queued Twitch work. Outside the one morning pre-pass
            # this remains the normal around-the-clock path.
            drain_queue(state)

            # Checked on every poll rather than only after work finishes. A
            # stream that ended at 2am produces its cards at 2am, and nothing
            # else happens until 9am — so delivery cannot hang off the end of
            # a processing run.
            #
            # Wrapped separately: a crash in deck-building must not stop the
            # retry pass below. One malformed timestamp in the state file
            # raised inside deliver() and took the whole poll with it, so s0m
            # sat in the retry queue while the queue never drained.
            try:
                deliver(state)
            except Exception as exc:  # noqa: BLE001
                log.exception("delivery failed, work continues: %s", exc)

            retry_failed(state)
        except Exception as exc:  # noqa: BLE001 - a watcher must not die
            log.exception("poll failed: %s", exc)
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
