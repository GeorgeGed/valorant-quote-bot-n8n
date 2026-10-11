#!/usr/bin/env python3
"""Is the watcher actually watching?

Yesterday the answer was no for twelve hours. I unloaded the launchd agent to
run two VODs by hand without collisions and never reloaded it, so three
streams — johnqt, shahzam, TenZ — went by unrecorded and there was no deck in
the morning.

Nothing noticed, because a down watcher and a quiet night look identical from
the outside. --status even said "BUSY — transcribing s0mcs", a marker left
behind by the process I killed.

This runs on a schedule and answers one question: is the agent loaded and
polling? If not it reloads it and says so. Prints NOTHING when healthy, so the
cron job that runs it only speaks up when something is wrong.
"""

from __future__ import annotations

import json
import subprocess
import time
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

AGENT = "com.georgegeddes.vqd.livewatch"
PLIST = Path.home() / "Library/LaunchAgents" / f"{AGENT}.plist"
STATE = Path.home() / "vqd-data/live_state.json"

# A poll happens every 5 minutes, but a long transcription blocks the loop.
# Transcription is bounded at ~40 min/VOD with at most a few queued, so past
# this the watcher is not busy, it is gone.
MAX_SILENCE_MINUTES = 150

# Consecutive pipeline failures before the watchdog speaks up. A watcher that
# is loaded and polling can still produce nothing for hours; three in a row is
# a pattern, not bad luck.
FAILURE_STREAK_ALARM = 3

# Hours in which a total absence of output is suspicious. Streams end
# overnight, so by mid-morning there should be something; a quiet Tuesday
# afternoon is normal and must not page anyone.
PRODUCTIVE_HOURS = range(9, 13)

# How far back to look for produced cards. Covers a full overnight run plus
# the morning delivery window.
PROGRESS_WINDOW_HOURS = 18.0


def agent_is_loaded() -> bool:
    out = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
    return AGENT in out.stdout


def minutes_since_poll() -> float | None:
    try:
        state = json.loads(STATE.read_text())
        beat = state.get("heartbeat")
        if not beat:
            return None
        last = datetime.fromisoformat(beat)
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - last).total_seconds() / 60
    except (OSError, ValueError, KeyError):
        return None


def reload_agent() -> bool:
    subprocess.run(["launchctl", "unload", str(PLIST)],
                   capture_output=True, text=True)
    result = subprocess.run(["launchctl", "load", str(PLIST)],
                            capture_output=True, text=True)
    return result.returncode == 0


def cards_produced_since(hours: float) -> int:
    """How many cards the desk has actually produced recently.

    The health checks so far all measure LIVENESS — is the agent registered,
    is the heartbeat fresh, is the queue moving. Twice today all of those
    passed while the system produced nothing for hours: once on a stale BUSY
    marker left by a killed process, once on a watcher cheerfully failing
    every download against a too-short timeout.

    This measures PROGRESS instead. It is the only question the user actually
    asks, and it cannot be satisfied by a process that is merely alive.
    """
    cutoff = time.time() - hours * 3600
    total = 0
    for cards in Path("/tmp").glob("c-*.json"):
        try:
            if cards.stat().st_mtime < cutoff:
                continue
            payload = json.loads(cards.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        total += len(payload.get("quotes", []))
    return total



def _line_time(line: str) -> datetime | None:
    """The timestamp on a log line, or None if it carries no parseable one.

    Format: '2026-09-05 14:32:23,849 INFO vqd.live: ...'
    Unparseable lines return None and are COUNTED — the time bound exists to
    drop provably-old failures, not to silently discard anything whose format
    changed.
    """
    try:
        return datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
    except (ValueError, IndexError):
        return None


def recent_failures(hours: float = 6.0) -> tuple[int, str]:
    """(count, last reason) of consecutive pipeline failures, RECENT ones only.

    A watcher can be loaded, polling, and completely useless. Once it failed
    17 downloads in a row on a timeout shorter than every VOD it was asked to
    fetch, and every health check passed: the agent was loaded, the heartbeat
    was fresh, the queue was moving. Liveness is not progress.

    The time bound matters as much as the count. Without it this scanned back
    400 log lines regardless of age and counted failures from BEFORE a fix —
    it reported "26 failures in a row, daily cap reached $5.01 of $5.00" hours
    after the cap was raised to $15. An alarm that fires on a fault you have
    already repaired is one the user learns to ignore, which costs the real
    alarm underneath it.
    """
    log = Path.home() / "vqd-data/live_watch.log"
    try:
        lines = log.read_text(errors="ignore").splitlines()[-400:]
    except OSError:
        return 0, ""

    cutoff = datetime.now() - timedelta(hours=hours)
    streak, reason = 0, ""
    for line in reversed(lines):
        stamp = _line_time(line)
        if stamp is not None and stamp < cutoff:
            break                      # older than the window — stop counting
        if "cards" in line and "ok " in line:
            break                      # a success ends the streak
        if "pipeline failed for" in line or "download timed out" in line:
            streak += 1
            if not reason:
                reason = line.split(": ", 2)[-1][:90]
    return streak, reason


def main() -> int:
    problems = []

    if not agent_is_loaded():
        problems.append("the launchd agent was NOT LOADED")
    else:
        age = minutes_since_poll()
        if age is None:
            problems.append("no heartbeat in the state file")
        elif age > MAX_SILENCE_MINUTES:
            problems.append(f"last poll was {age:.0f} minutes ago")

    # Alive but failing is still broken, and reloading will not fix it —
    # report it instead of silently restarting into the same wall.
    failures, reason = recent_failures()
    if failures >= FAILURE_STREAK_ALARM and not problems:
        print(f"VQD watcher: alive but FAILING — {failures} pipeline failures "
              f"in a row, no cards produced.")
        if reason:
            print(f"  last: {reason}")
        print("  The agent is running; a reload will not help. Needs a look.")
        return 1

    # Liveness is not progress. Overnight is when streams end and work should
    # be happening, so silence in the morning window means something is wrong
    # that every other check passed.
    if not problems and datetime.now().hour in PRODUCTIVE_HOURS:
        produced = cards_produced_since(PROGRESS_WINDOW_HOURS)
        if produced == 0:
            print(f"VQD watcher: alive and polling, but NO CARDS in "
                  f"{PROGRESS_WINDOW_HOURS:.0f} hours.")
            print("  Every liveness check passes. Something downstream is "
                  "eating the work — check --coverage.")
            return 1

    if not problems:
        return 0                      # healthy: say nothing

    fixed = reload_agent()
    where = "reloaded it" if fixed else "COULD NOT RELOAD IT"
    print(f"VQD watcher: {problems[0]} — {where}.")
    if fixed:
        print("Streams during the outage are picked up by catch-up on the "
              "next poll, but anything older than 30h is gone.")
    return 0 if fixed else 1


if __name__ == "__main__":
    sys.exit(main())
