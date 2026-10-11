#!/usr/bin/env python3
"""Seed editorial settings and the streamer roster into the dashboard.

    python worker/seed_settings.py --config settings.json

Nothing here is demonstration data: it writes the *real* house style and the
*real* monitored channels. Run it once at setup and again whenever the style
changes. Settings are versioned, so each write bumps `version`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("DASHBOARD_BASE_URL", "http://localhost:3000").rstrip("/")
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")


def request(method: str, path: str, body: dict | None, cookie: str = "") -> tuple[int, dict, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{BASE}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if cookie:
        req.add_header("Cookie", cookie)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = resp.read().decode()
            return resp.status, (json.loads(payload) if payload else {}), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        payload = exc.read().decode()
        try:
            return exc.code, (json.loads(payload) if payload else {}), dict(exc.headers)
        except json.JSONDecodeError:
            return exc.code, {"raw": payload[:300]}, dict(exc.headers)


def login() -> str:
    status, _, headers = request("POST", "/api/auth/login", {"password": PASSWORD})
    if status != 200:
        print(f"login failed with HTTP {status}", file=sys.stderr)
        sys.exit(1)
    for key, value in headers.items():
        if key.lower() == "set-cookie":
            return value.split(";")[0]
    print("no session cookie returned", file=sys.stderr)
    sys.exit(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, help="JSON file of settings + streamers")
    args = parser.parse_args()

    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    cookie = login()

    streamers = config.pop("streamers", [])
    added = 0
    for entry in streamers:
        status, body, _ = request(
            "POST",
            "/api/streamers",
            {
                "streamer": entry["twitchLogin"],
                "xHandle": entry.get("xHandle"),
                "priority": entry.get("priority", "medium"),
            },
            cookie,
        )
        if status in (200, 201):
            added += 1
            print(f"  + {entry['twitchLogin']} ({entry.get('priority', 'medium')})")
        else:
            print(f"  ! {entry['twitchLogin']} failed: HTTP {status} {body}")

    if config:
        status, body, _ = request("PATCH", "/api/settings", config, cookie)
        if status == 200:
            version = body.get("settings", {}).get("version")
            print(f"\nEditorial settings saved (version {version}).")
        else:
            print(f"\nSettings update failed: HTTP {status} {body}")
            return 1

    print(f"{added} streamer(s) configured.")
    return 0


if __name__ == "__main__":
    if not PASSWORD:
        print("Set DASHBOARD_PASSWORD first.", file=sys.stderr)
        sys.exit(2)
    sys.exit(main())
