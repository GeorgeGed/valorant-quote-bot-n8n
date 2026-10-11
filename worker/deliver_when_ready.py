#!/usr/bin/env python3
"""Build and open one explicitly requested deck when its VODs are ready.

This is the afternoon recovery path. The normal desk delivers once at 09:00,
but when the Mac sleeps through the morning and the editor asks for a fresh
run, the normal late-delivery cutoff correctly refuses to pop a deck at night.
The editor can instead request a concrete set of VOD ids and walk away:

    python worker/deliver_when_ready.py --request \
      --tag sep06fresh --deadline-hours 6 \
      --vod gofns:2866720987 --vod sliggytv:2866721221

A cheap scheduled --tick checks the shared state. It builds from ONLY the
requested VOD ids — not every recently processed batch, which may include the
old output this recovery is replacing — and opens Chrome through live_watch's
existing display-sleep and content-fingerprint guards.

The deadline is a completion boundary, not a timeout on work. Once it passes,
the completed subset ships; a failed VOD must never hold every good card
hostage forever.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

WORKER = Path(__file__).resolve().parent
sys.path.insert(0, str(WORKER))

import live_watch as lw  # noqa: E402

DATA = Path.home() / "vqd-data"
REQUEST = DATA / "deliver_when_ready.json"
LOCK = DATA / "deliver_when_ready.lock"
LOG = DATA / "deliver_when_ready.log"


def now() -> datetime:
    return datetime.now(timezone.utc)


def note(message: str) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"{now().isoformat()} {message}\n")


def load_request() -> dict:
    try:
        value = json.loads(REQUEST.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save_request(value: dict) -> None:
    """Atomic request write through a private temp file."""
    DATA.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(DATA), suffix=".ready.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(value, fh, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, REQUEST)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def acquire_lock():
    """One build machine-wide; scheduled ticks may overlap."""
    DATA.mkdir(parents=True, exist_ok=True)
    fh = LOCK.open("a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def processed_batches(state: dict, targets: set[str]) -> dict[str, Path]:
    """Existing batch per requested VOD. The durable state is the truth."""
    found: dict[str, Path] = {}
    for entry in state.get("processed", []):
        vod = str(entry.get("vod", ""))
        batch = Path(entry.get("batch", ""))
        if vod in targets and batch.exists():
            found[vod] = batch
    return found


def request(tag: str, vod_specs: list[str], deadline_hours: float) -> int:
    vods = []
    for spec in vod_specs:
        if ":" not in spec:
            raise SystemExit(f"--vod needs login:id, got {spec!r}")
        login, vod = spec.rsplit(":", 1)
        if not vod.isdigit():
            raise SystemExit(f"VOD id must be digits, got {vod!r}")
        vods.append({"login": login, "vod": vod})
    if not vods:
        raise SystemExit("at least one --vod is required")

    started = now()
    payload = {
        "status": "waiting",
        "tag": tag,
        "requestedAt": started.isoformat(),
        "deadlineAt": (started + timedelta(hours=deadline_hours)).isoformat(),
        "vods": vods,
    }
    save_request(payload)
    note(f"requested {tag}: {len(vods)} VOD(s), deadline {payload['deadlineAt']}")
    print(f"armed {tag}: {len(vods)} VOD(s), deadline in {deadline_hours:g}h")
    return 0


def tick() -> int:
    lock = acquire_lock()
    if lock is None:
        return 0
    with lock:
        req = load_request()
        if not req or req.get("status") in {"delivered", "cancelled"}:
            return 0

        targets = {str(v["vod"]) for v in req.get("vods", [])}
        if not targets:
            note("invalid request: no target VOD ids")
            return 2

        state = lw.load_state()
        batches = processed_batches(state, targets)
        pending = targets - set(batches)
        try:
            deadline = datetime.fromisoformat(req["deadlineAt"])
        except (KeyError, ValueError):
            deadline = now()

        if pending and now() < deadline:
            # Healthy pending is silence. Status remains inspectable via
            # --status and every transition leaves a trace in live_watch.
            return 0

        if not batches:
            # Keep the request retryable. A later watcher retry may produce a
            # batch; do not mark this delivered or cancelled.
            note(f"ready boundary reached but 0/{len(targets)} batches exist")
            return 1

        req["status"] = "building"
        req["completedVods"] = sorted(batches)
        req["missingVods"] = sorted(pending)
        save_request(req)
        note(f"building {req['tag']}: {len(batches)}/{len(targets)} batches")

        deck = lw.build_deck(req["tag"], list(batches.values()))
        if deck is None:
            req["status"] = "waiting"
            save_request(req)
            note("build returned no deck; request stays retryable")
            return 1

        cards = lw.deck_card_count(req["tag"])
        if cards <= 0:
            req["status"] = "waiting"
            save_request(req)
            note("rendered deck had 0 cards; request stays retryable")
            return 1

        # Persist the positive rendered count BEFORE open_deck. In cloud mode
        # open_deck publishes /latest and immediately attempts Telegram; doing
        # this afterwards announced the new deck with the previous deck's count.
        # Reload after the multi-minute build so no concurrent watcher state is
        # overwritten by a stale read-modify-write.
        with lw.state_transaction() as live:
            live["lastDeck"] = str(deck)
            live["lastDeckAt"] = now().isoformat()
            live["lastDeckCards"] = cards
            live["deliveredOn"] = datetime.now().strftime("%Y-%m-%d")
            live["deliveryComplete"] = not pending

        present_state = lw.load_state()
        opened = lw.open_deck(
            deck, present_state, cards=cards, delivery_complete=not pending
        )

        req.update({
            "status": "delivered",
            "deliveredAt": now().isoformat(),
            "deck": str(deck),
            "cards": cards,
            "openedNow": bool(opened),
        })
        save_request(req)
        note(f"delivered {deck.name}: {cards} cards, opened={opened}")
        return 0


def status() -> int:
    req = load_request()
    if not req:
        print("no delivery request")
        return 0
    state = lw.load_state()
    targets = {str(v["vod"]) for v in req.get("vods", [])}
    batches = processed_batches(state, targets)
    pending = targets - set(batches)
    print(f"{req.get('status', 'unknown')}: {len(batches)}/{len(targets)} VODs ready")
    if pending:
        labels = {str(v["vod"]): v.get("login", "?") for v in req.get("vods", [])}
        print("waiting:", ", ".join(f"{labels.get(v,'?')}:{v}" for v in sorted(pending)))
    if req.get("deck"):
        print(f"deck: {req['deck']} ({req.get('cards', 0)} cards)")
    print("deadline:", req.get("deadlineAt", "unknown"))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--request", action="store_true")
    mode.add_argument("--status", action="store_true")
    parser.add_argument("--tag", default="fresh")
    parser.add_argument("--deadline-hours", type=float, default=6)
    parser.add_argument("--vod", action="append", default=[])
    args = parser.parse_args()
    if args.request:
        return request(args.tag, args.vod, args.deadline_hours)
    if args.status:
        return status()
    return tick()


if __name__ == "__main__":
    sys.exit(main())
