#!/usr/bin/env python3
"""Release stale run/VOD leases left behind by an interrupted worker.

    python worker/reset_locks.py            # show what is stuck
    python worker/reset_locks.py --apply    # release it

A crashed worker leaves its lease behind. Leases expire on their own, but this
clears them immediately so the next run can proceed.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request

BASE = os.environ.get("DASHBOARD_BASE_URL", "http://localhost:3000").rstrip("/")
TOKEN = os.environ["WORKER_INGEST_SECRET"]

IN_FLIGHT = {"downloading", "transcribing", "extracting"}


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{BASE}{path}", data=data, method=method)
    req.add_header("Authorization", f"Bearer {TOKEN}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read().decode()
        return json.loads(raw) if raw else {}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="actually release")
    args = parser.parse_args()

    runs = [r for r in call("GET", "/api/runs")["runs"] if r["status"] == "running"]
    vods = [v for v in call("GET", "/api/worker/vods")["vods"] if v["status"] in IN_FLIGHT]

    if not runs and not vods:
        print("Nothing is stuck.")
        return 0

    for r in runs:
        print(f"  run  {r['id']}  started {r['startedAt'][:19]}")
        if args.apply:
            call(
                "PATCH",
                f"/api/runs?id={r['id']}",
                {"status": "failed", "failureSummary": "released by reset_locks"},
            )
            print("       -> marked failed, lease released")

    for v in vods:
        print(f"  vod  {v['id']}  {v['status']}  attempts={v['attemptCount']}")
        if args.apply:
            # 'discovered' returns it to the queue for a clean retry next run.
            call(
                "PATCH",
                f"/api/worker/vods/{v['id']}/claim",
                {"status": "discovered", "lastError": "released by reset_locks"},
            )
            print("       -> returned to the queue")

    if not args.apply:
        print("\nRe-run with --apply to release these.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
