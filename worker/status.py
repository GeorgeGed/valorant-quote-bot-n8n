#!/usr/bin/env python3
"""Print current run + VOD state from the dashboard (operator convenience)."""

from __future__ import annotations

import json
import os
import urllib.request

BASE = os.environ.get("DASHBOARD_BASE_URL", "http://localhost:3000").rstrip("/")
TOKEN = os.environ["WORKER_INGEST_SECRET"]


def get(path):
    req = urllib.request.Request(f"{BASE}{path}")
    req.add_header("Authorization", f"Bearer {TOKEN}")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


runs = get("/api/runs")["runs"]
print("RUNS")
for r in runs[:5]:
    print(
        f"  {r['status']:9} {r['trigger']:9} disc={r['vodsDiscovered']:3} "
        f"proc={r['vodsProcessed']:3} fail={r['vodsFailed']:3} "
        f"hours={r['hoursProcessed']:6.2f} cand={r['candidatesCreated']:3}  {r['startedAt'][:19]}"
    )
    if r.get("failureSummary"):
        print(f"      ! {r['failureSummary'][:150]}")

vods = get("/api/worker/vods")["vods"]
print(f"\nVODS ({len(vods)})")
for v in vods[:15]:
    hours = v.get("hoursProcessed")
    hours_s = f"{hours:.2f}h" if hours else "  -  "
    print(
        f"  {v['id']:12} {v['status']:12} attempts={v['attemptCount']} "
        f"{hours_s}  {v['title'][:52]}"
    )
    if v.get("lastError"):
        print(f"      ! {v['lastError'][:150]}")
