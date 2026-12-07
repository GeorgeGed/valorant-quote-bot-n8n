#!/usr/bin/env python3
"""Open George's Quote Desk in Chrome once each morning, after it has been refreshed.

Replaces the old cloud_deck_opener, which opened the 05:30 cloud deck page (the old layout) the
moment it landed. The desk page is refreshed by the "Quote Desk — morning refresh" task, which
writes today's London date to ~/quote-board/published-date.txt after it publishes. launchd runs
this every 5 minutes; it opens the desk once per day, the first time that marker says today.

If the desk has not been refreshed by 10:55 (the refresh task tries every 30 minutes until 10:35) it
opens the desk anyway (never the old cloud deck: George, 12 Nov). If it had to open that unrefreshed
desk and a refresh lands later, it opens the desk once more so the fresh page is the one on screen.
Run by com.georgegeddes.vqd.deskopener.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

DESK = "https://claude.ai/artifact/PDyRgGceFaN67H4ZWXagNV"
LATEST = "https://storage.googleapis.com/polymarketval-decks/latest.json"
MARKER = Path.home() / "quote-board" / "published-date.txt"
STATE = Path.home() / "vqd-data" / "desk_open.json"
FALLBACK_AFTER = dt.time(10, 55)  # after the refresh task's last slot (10:35) and its publish


def open_in_chrome(url: str) -> bool:
    done = subprocess.run(["/usr/bin/open", "-a", "Google Chrome", url],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    return done.returncode == 0


def main() -> int:
    now = dt.datetime.now(ZoneInfo("Europe/London"))
    today = now.date().isoformat()
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    marker = MARKER.read_text().strip() if MARKER.is_file() else ""
    fresh = marker == today
    if state.get("opened") == today and (state.get("fresh", True) or not fresh):
        return 0  # opened today already, and nothing fresher has landed since
    url, what = None, ""
    if fresh:
        url, what = DESK, "quote desk" + (" (refreshed after the fallback opened it)" if state.get("opened") == today else "")
    elif now.time() >= FALLBACK_AFTER:
        # George, 12 Nov: never open the old cloud deck. A desk that missed its morning refresh still opens,
        # showing yesterday's VALORANT cards and the static News and sports tabs.
        url, what = DESK, f"quote desk (not refreshed by 10:55; marker says {marker or 'nothing'})"
    if not url:
        return 0
    if not open_in_chrome(url):
        print(f"{now:%F %T} Chrome refused {url}", file=sys.stderr)
        return 1
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"opened": today, "fresh": fresh, "what": what,
                                 "at": now.isoformat(timespec="seconds")}))
    print(f"{now:%F %T} opened {what}: {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
