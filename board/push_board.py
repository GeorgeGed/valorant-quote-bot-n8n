#!/usr/bin/env python3
"""Send today's Quote Desk cards to George's VAL board (the val-desk engine on Cloud Run).

    python board/push_board.py              # push every card on today's Quote Desk
    python board/push_board.py --dry-run    # count what would go, send nothing
    python board/push_board.py --limit 10   # first 10 cards only (testing)

Reads what board/refresh.py already built on this Mac: ~/quote-board/desk-data.json
for the cards and the photo packs in ~/quote-board/pub/img for their two 5:7 photos.
Each card becomes a QUOTE draft on the board (POST /ingest/quotes, 20 cards a call).
Re-sending a card never makes a second draft: the desk keys drafts on the card id
and leaves alone any draft George already edited, moved or posted.

The ingest token lives in GCP Secret Manager (val-desk-ingest-token, project
valbot-desk); VAL_DESK_INGEST_TOKEN overrides it. Never printed.
"""
from __future__ import annotations

import argparse
import base64
import functools
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("QUOTE_BOARD_HOME", str(Path.home() / "quote-board")))
PUB = HOME / "pub"
BATCH = 20


@functools.cache
def desk_url() -> str:
    """VAL_DESK_URL, else the val-desk Cloud Run service's own URL."""
    url = os.environ.get("VAL_DESK_URL", "").strip()
    if not url:
        out = subprocess.run(
            ["gcloud", "run", "services", "describe", "val-desk", "--region", "europe-west2",
             "--project", "valbot-desk", "--format=value(status.url)"],
            capture_output=True, text=True, timeout=60,
        )
        url = out.stdout.strip()
        if out.returncode != 0 or not url.startswith("https://"):
            sys.exit("no desk URL: set VAL_DESK_URL or deploy the val-desk Cloud Run service")
    return url.rstrip("/")


def token() -> str:
    tok = os.environ.get("VAL_DESK_INGEST_TOKEN", "").strip()
    if tok:
        return tok
    out = subprocess.run(
        ["gcloud", "secrets", "versions", "access", "latest",
         "--secret=val-desk-ingest-token", "--project", "valbot-desk"],
        capture_output=True, text=True, timeout=60,
    )
    if out.returncode != 0 or not out.stdout.strip():
        sys.exit("no ingest token: set VAL_DESK_INGEST_TOKEN or create val-desk-ingest-token in valbot-desk")
    return out.stdout.strip()


def photo_bytes(image: dict) -> bytes | None:
    """One card photo, cut out of its pack exactly as the Quote Desk page does."""
    path = PUB / image["path"]
    if not path.exists():
        return None
    if "offset" not in image:
        return path.read_bytes()
    with path.open("rb") as fh:
        fh.seek(int(image["offset"]))
        data = fh.read(int(image["bytes"]))
    return data if len(data) == int(image["bytes"]) else None


def card_payload(row: dict) -> dict | None:
    if row.get("voiceHold"):
        return None  # unverified speaker: the desk page disables Copy for these, so the board skips them
    photos = []
    for image in (row.get("images") or [])[:2]:
        data = photo_bytes(image)
        if data:
            photos.append(base64.b64encode(data).decode("ascii"))
    return {
        "id": row["id"],
        "speaker": row.get("speaker") or "",
        "text": row.get("text") or "",
        "vod": row.get("vod") or "",
        "at": row.get("at"),
        "date": row.get("date") or row.get("uploaded") or "",
        "subjects": row.get("subjects") or [],
        "about": row.get("about") or "",
        "notes": row.get("notes") or [],
        "photos": photos,
    }


def post(day: str, cards: list[dict], tok: str) -> dict:
    body = json.dumps({"day": day, "cards": cards}).encode()
    req = urllib.request.Request(
        f"{desk_url()}/ingest/quotes", data=body, method="POST",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
                 "User-Agent": "quote-board-push/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        detail = err.read()[:300].decode("utf-8", "replace")
        raise SystemExit(f"desk refused the batch: HTTP {err.code} {detail}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    rows = json.loads((HOME / "desk-data.json").read_text())
    day = (HOME / "published-date.txt").read_text().strip() if (HOME / "published-date.txt").exists() else ""
    if args.limit:
        rows = rows[: args.limit]
    cards = [c for c in (card_payload(r) for r in rows) if c]
    two = sum(1 for c in cards if len(c["photos"]) == 2)
    print(f"{len(cards)} cards to send ({two} with two photos, {len(rows) - len(cards)} voice holds skipped), day {day or '?'}")
    if args.dry_run or not cards:
        return 0
    tok = token()
    made = kept = 0
    for i in range(0, len(cards), BATCH):
        res = post(day, cards[i : i + BATCH], tok)
        made += int(res.get("created", 0))
        kept += int(res.get("unchanged", 0)) + int(res.get("updated", 0))
        print(f"  batch {i // BATCH + 1}: {res}")
    print(f"done: {made} new drafts, {kept} already on the board")
    return 0


if __name__ == "__main__":
    sys.exit(main())
