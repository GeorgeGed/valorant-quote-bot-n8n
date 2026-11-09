#!/usr/bin/env python3
"""Record approve/reject verdicts and turn them into the house style.

    python worker/feedback.py list
    python worker/feedback.py yes 1d7506f2 --note "good, this is the voice"
    python worker/feedback.py no  6acd6811 --note "transcription garbled the team name"
    python worker/feedback.py style

There is no style document to write. Approved drafts become positive examples in
the next prompt; rejected drafts become explicit negative examples with your
reason attached. The model's voice is learned from your verdicts, not described.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import textwrap
from datetime import datetime, timezone
from pathlib import Path

DB = Path(os.environ.get("DATABASE_PATH", "./data/desk.db"))

# How many recent verdicts to feed back into the prompt. Enough to establish a
# voice, small enough to leave room for the transcript.
MAX_POSITIVE = 10
MAX_NEGATIVE = 8


def connect() -> sqlite3.Connection:
    if not DB.exists():
        raise SystemExit(f"no database at {DB}")
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS feedback (
             id INTEGER PRIMARY KEY AUTOINCREMENT,
             quote_id TEXT NOT NULL UNIQUE,
             verdict TEXT NOT NULL,
             note TEXT,
             tweet_draft TEXT NOT NULL,
             verbatim_quote TEXT NOT NULL,
             streamer TEXT,
             created_at TEXT NOT NULL
           )"""
    )
    return conn


def resolve(conn: sqlite3.Connection, prefix: str) -> sqlite3.Row:
    rows = conn.execute(
        """SELECT q.*, s.twitch_login FROM quotes q
           JOIN streamers s ON s.id = q.streamer_id
           WHERE q.id LIKE ?""",
        (prefix + "%",),
    ).fetchall()
    if not rows:
        raise SystemExit(f"no quote starting with '{prefix}'")
    if len(rows) > 1:
        raise SystemExit(f"'{prefix}' is ambiguous ({len(rows)} matches)")
    return rows[0]


def record(conn: sqlite3.Connection, prefix: str, verdict: str, note: str | None) -> None:
    row = resolve(conn, prefix)
    now = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute(
            """INSERT INTO feedback
                 (quote_id, verdict, note, tweet_draft, verbatim_quote, streamer, created_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(quote_id) DO UPDATE SET
                 verdict=excluded.verdict, note=excluded.note, created_at=excluded.created_at""",
            (
                row["id"], verdict, note, row["tweet_draft"],
                row["verbatim_quote"], row["twitch_login"], now,
            ),
        )
        conn.execute(
            "UPDATE quotes SET status=?, reviewed_at=?, reviewed_by='chat' WHERE id=?",
            ("approved" if verdict == "yes" else "rejected", now, row["id"]),
        )
    mark = "APPROVED" if verdict == "yes" else "REJECTED"
    print(f"{mark}  {row['id'][:8]}  {row['twitch_login']}")
    if note:
        print(f"  reason: {note}")


def build_style(conn: sqlite3.Connection) -> dict:
    """Turn recorded verdicts into prompt-ready guidance."""
    pos = conn.execute(
        "SELECT tweet_draft, note FROM feedback WHERE verdict='yes' "
        "ORDER BY created_at DESC LIMIT ?", (MAX_POSITIVE,),
    ).fetchall()
    neg = conn.execute(
        "SELECT tweet_draft, note FROM feedback WHERE verdict='no' "
        "ORDER BY created_at DESC LIMIT ?", (MAX_NEGATIVE,),
    ).fetchall()
    return {
        "examples": [r["tweet_draft"] for r in pos],
        "rejectedExamples": [
            {"draft": r["tweet_draft"], "reason": r["note"] or "not the right voice"}
            for r in neg
        ],
    }


def cmd_list(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        """SELECT q.id, q.tweet_draft, q.start_seconds, q.vod_url,
                  q.transcript_confidence, s.twitch_login
           FROM quotes q JOIN streamers s ON s.id = q.streamer_id
           WHERE q.status='pending' ORDER BY q.created_at""",
    ).fetchall()
    if not rows:
        print("Nothing pending.")
        return
    for i, r in enumerate(rows, 1):
        # Two seconds early, matching make_cards.py:72, audit.py:543 and the
        # deck. This printer had the h/m/s shape but not the back-off, so its
        # links opened on or after the first word while the others opened just
        # before it — three surfaces, two behaviours.
        s = max(0, int(r["start_seconds"]) - 2)
        print(f"\n[{i}] {r['id'][:8]}  {r['twitch_login']}  match={r['transcript_confidence']}")
        print(textwrap.indent(r["tweet_draft"], "    "))
        print(f"    {r['vod_url'].split('?')[0]}?t={s//3600}h{(s%3600)//60:02d}m{s%60:02d}s")


def cmd_style(conn: sqlite3.Connection) -> None:
    style = build_style(conn)
    print(json.dumps(style, indent=2))
    print(f"\n{len(style['examples'])} approved / {len(style['rejectedExamples'])} rejected "
          "will shape the next run's prompt.")


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("style")
    for verdict in ("yes", "no"):
        p = sub.add_parser(verdict)
        p.add_argument("quote_id")
        p.add_argument("--note", default=None)

    args = parser.parse_args()
    conn = connect()

    if args.cmd == "list":
        cmd_list(conn)
    elif args.cmd == "style":
        cmd_style(conn)
    else:
        record(conn, args.quote_id, args.cmd, args.note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
