#!/usr/bin/env python3
"""Configure the real streamer roster in the dashboard (one-off setup helper)."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("DASHBOARD_BASE_URL", "http://localhost:3000").rstrip("/")
PASSWORD = os.environ["DASHBOARD_PASSWORD"]
WORKER_SECRET = os.environ["WORKER_INGEST_SECRET"]

ROSTER = [
    # Priority reflects TAKE DENSITY, not follower count. A co-streamer who
    # narrates and analyses yields more standalone takes per hour than a
    # ranked grind, and the nightly run works high-first so a truncated night
    # still ships the best material.
    ("gofns",            "@gofns",        "high"),    # FNS first: VCT co-stream, analysis-heavy
    ("sideshow",         "@SideshowGaming", "high"),    # VCT analyst; verified active archives
    ("sliggytv",         "@Sliggy",       "high"),    # co-streams all four regions
    ("zellsis",          "@Zellsis",      "high"),    # watch parties, narrates constantly
    ("johnqtcs",         "@johnqt",       "high"),    # active pro with opinions
    ("cryocells",        "@Cryocells_",   "high"),    # active daily pro VODs
    ("demon1",           "@Demon1___",    "high"),    # active daily pro VODs
    ("derrekow",         "@DerrekOW",     "high"),    # English pro/coaching analysis
    ("nats",             "@nAts__ss",     "high"),    # English IGL/mindset streams
    ("valynfps",         "@valynfps",     "high"),    # active IGL stream
    ("yayster",          "@yay",          "high"),    # the channel was
    # already producing a fifth of some decks before it was ever declared
    # here: 25 cards over three decks, every one bylined "yayster" with no
    # flag. Declared 2 November so the roster test can see him.
    ("ardiis",           "@ARDIIS",       "high"),    # EMEA + Pacific co-streams
    ("tarik",            "@tarik",        "medium"),
    ("tenz",             "@TenZOfficial", "medium"),
    ("s0mcs",            "@s0m",          "medium"),
    ("subroza",          "@Subroza",      "medium"),
    # Added 28 October 2026 at George's request, from the channel URLs he gave.
    ("yayster",          "@yay",          "high"),    # twitch.tv/yayster - Jaccob "yay" Whiteaker
    ("florescent",       "@florscnt",     "high"),    # twitch.tv/florescent - Ava "Florescent" Eugene
    ("marved6",          "@Marved",       "medium"),
    ("shanks_ttv",       "@ShanksVAL",    "medium"),
    ("inspire",          "@inspire_val",  "medium"),  # sentinel POV, tactical talk
    # Added 28 November 2026 (George: "just add more streamers - canezerra,
    # any other pros that stream regularly"). Pros and ex-pros with public
    # VALORANT VODs in English in the two weeks to 28 November (Twitch
    # helix/videos), each login tied to the person by vlr.gg or Liquipedia and
    # the channel's own X link. X handles are the ones those pages show.
    # George trimmed the list the same evening to the six below (ENVY,
    # free agents, ex-pros, Challengers and Game Changers removed).
    ("canezerraa",       "@canezerra",    "high"),    # SEN; new channel, old one points here
    ("lftoxy_val",       "@Lft_Oxy",      "high"),    # SEN OXY
    ("keikofps",         "@keikofps",     "medium"),  # SEN
    ("bangzerra",        "@bangzerra",    "medium"),  # 100T
    ("asunaweeb",        "@Asunaa",       "medium"),  # 100T, "yapping to chat"
    ("n4rrate",          "@N4RRATE",      "medium"),  # Karmine Corp
    # Added 7 December 2026 (George: "add https://www.twitch.tv/smthlikeyou11
    # to the quote desk"). vlr.gg/player/17086 links this login and the X
    # account below to Ilya "something" Petrov.
    ("smthlikeyou11",    "@smthlikeyou11", "medium"),  # PRX something
    ("sentinels",        "@Sentinels",    "low"),     # org channel, often non-VALORANT
    ("aceu",             "@aceu",         "low"),     # mostly Apex
    ("sinatraa",         "@sinatraa",      "low"),
]

# Keep explicitly requested source URLs as durable metadata instead of relying
# on a caller to reconstruct the channel from a login later.
CANONICAL_TWITCH_URLS = {
    "sideshow": "https://www.twitch.tv/sideshow",
}

# Desired-state setup must also remove rows deleted from ROSTER; otherwise an
# old active dashboard row survives forever even though fresh setups omit it.
REMOVED_STREAMERS = {"apitest", "thinkingmansvalo"}


def call(method, path, body=None, cookie="", token=""):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{BASE}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if cookie:
        req.add_header("Cookie", cookie)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw else {}), dict(r.headers)
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, (json.loads(raw) if raw else {}), dict(e.headers)
        except json.JSONDecodeError:
            return e.code, {"raw": raw[:200]}, dict(e.headers)


status, _, headers = call("POST", "/api/auth/login", {"password": PASSWORD})
if status != 200:
    print(f"login failed: HTTP {status}")
    sys.exit(1)
cookie = ""
for k, v in headers.items():
    if k.lower() == "set-cookie":
        cookie = v.split(";")[0]

for login, handle, priority in ROSTER:
    source_url = CANONICAL_TWITCH_URLS.get(login)
    st, _, _ = call(
        "POST", "/api/streamers",
        {"streamer": source_url or login,
         "xHandle": handle, "priority": priority}, cookie,
    )
    source_url = source_url or f"https://www.twitch.tv/{login}"
    print(f"  {login:12} {priority:7} -> HTTP {st}  {source_url}")

# Reconcile removals as well as additions.
st, body, _ = call("GET", "/api/streamers", cookie=cookie)
if st != 200 or not isinstance(body, dict):
    print(f"cannot verify roster removals: HTTP {st}", file=sys.stderr)
    sys.exit(1)
rows = body.get("streamers", []) if isinstance(body, dict) else []
for row in rows:
    if not isinstance(row, dict):
        continue
    login = str(row.get("twitchLogin") or "").lower()
    if login in REMOVED_STREAMERS:
        pause_status, _, _ = call(
            "PATCH", f"/api/streamers?id={row['id']}",
            {"active": False}, cookie)
        if not 200 <= pause_status < 300:
            print(f"failed to pause {login}: HTTP {pause_status}", file=sys.stderr)
            sys.exit(1)
        print(f"  {login:12} paused  -> removed from monitoring")

st, body, _ = call("GET", "/api/worker/streamers", token=WORKER_SECRET)
if st != 200 or not isinstance(body, dict):
    print(f"cannot verify worker roster: HTTP {st}", file=sys.stderr)
    sys.exit(1)
active = [row for row in body.get("streamers", []) if isinstance(row, dict)]
leaked = sorted({
    str(row.get("twitchLogin") or "").lower()
    for row in active
} & REMOVED_STREAMERS)
if leaked:
    print("removed streamer still active: " + ", ".join(leaked), file=sys.stderr)
    sys.exit(1)

by_login = {
    str(row.get("twitchLogin") or "").casefold(): row
    for row in active
}
sideshow = by_login.get("sideshow")
expected_sideshow = {
    "priority": "high",
    "xHandle": "@SideshowGaming",
}
readback_url = (
    f"https://www.twitch.tv/{str(sideshow.get('twitchLogin')).casefold()}"
    if sideshow else ""
)
if (not sideshow
        or readback_url != CANONICAL_TWITCH_URLS["sideshow"]
        or any(sideshow.get(key) != value
               for key, value in expected_sideshow.items())):
    print("Sideshow canonical source missing from worker readback",
          file=sys.stderr)
    sys.exit(2)

print(f"\nWorker sees {len(active)} active streamers:")
for row in active:
    print(f"  {str(row.get('twitchLogin') or ''):12} "
          f"{str(row.get('priority') or ''):7} {row.get('xHandle') or ''}")
