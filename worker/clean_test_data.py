#!/usr/bin/env python3
"""Delete synthetic test rows so the queue holds only real candidates.

    python worker/clean_test_data.py            # show what would go
    python worker/clean_test_data.py --apply

Targets ONLY rows created by the API contract tests (streamer `apitest` and its
VODs). Real streamers, real VODs, and real quotes are never touched.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
from pathlib import Path

DB = os.environ.get("DATABASE_PATH", "./data/desk.db")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    path = Path(DB)
    if not path.exists():
        print(f"no database at {path}")
        return 1

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row

    row = conn.execute(
        "SELECT id FROM streamers WHERE twitch_login = 'apitest'"
    ).fetchone()
    if not row:
        print("No test data found.")
        return 0
    sid = row["id"]

    quotes = conn.execute(
        "SELECT COUNT(*) c FROM quotes WHERE streamer_id = ?", (sid,)
    ).fetchone()["c"]
    vods = conn.execute(
        "SELECT COUNT(*) c FROM vods WHERE streamer_id = ?", (sid,)
    ).fetchone()["c"]

    print(f"test streamer 'apitest' (id {sid})")
    print(f"  {quotes} quote(s)")
    print(f"  {vods} vod(s)")

    if not args.apply:
        print("\nRe-run with --apply to delete.")
        return 0

    with conn:
        conn.execute(
            "DELETE FROM quote_revisions WHERE quote_id IN "
            "(SELECT id FROM quotes WHERE streamer_id = ?)",
            (sid,),
        )
        conn.execute("DELETE FROM quotes WHERE streamer_id = ?", (sid,))
        conn.execute(
            "DELETE FROM transcript_segments WHERE vod_id IN "
            "(SELECT id FROM vods WHERE streamer_id = ?)",
            (sid,),
        )
        conn.execute("DELETE FROM vods WHERE streamer_id = ?", (sid,))
        conn.execute("DELETE FROM streamers WHERE id = ?", (sid,))

    print("\nTest data removed. Real candidates are untouched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
