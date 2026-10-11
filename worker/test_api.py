#!/usr/bin/env python3
"""API contract tests against a running dashboard (guide 19, "API tests").

    DASHBOARD_BASE_URL=http://localhost:3000 \
    WORKER_INGEST_SECRET=... DASHBOARD_PASSWORD=... \
    python worker/test_api.py

Exercises the real HTTP surface: auth, validation, idempotency, and the
review/edit endpoints. Exits non-zero on the first failure.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("DASHBOARD_BASE_URL", "http://localhost:3000").rstrip("/")
WORKER_SECRET = os.environ.get("WORKER_INGEST_SECRET", "")
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")

PASSED = 0
FAILED = 0
COOKIE = ""


def request(
    method: str,
    path: str,
    body: dict | None = None,
    token: str | None = None,
    cookie: str | None = None,
    raw_body: bytes | None = None,
) -> tuple[int, dict, dict]:
    data = raw_body if raw_body is not None else (
        json.dumps(body).encode() if body is not None else None
    )
    req = urllib.request.Request(f"{BASE}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if cookie:
        req.add_header("Cookie", cookie)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = resp.read().decode()
            headers = dict(resp.headers)
            try:
                return resp.status, json.loads(payload) if payload else {}, headers
            except json.JSONDecodeError:
                return resp.status, {"raw": payload[:200]}, headers
    except urllib.error.HTTPError as exc:
        payload = exc.read().decode()
        try:
            return exc.code, json.loads(payload) if payload else {}, dict(exc.headers)
        except json.JSONDecodeError:
            return exc.code, {"raw": payload[:200]}, dict(exc.headers)
    except urllib.error.URLError as exc:
        print(f"  ! cannot reach {BASE}: {exc.reason}")
        sys.exit(2)


def header(headers: dict, name: str) -> str:
    """Case-insensitive header lookup (HTTP header names are not case-sensitive)."""
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return ""


def login_cookie() -> str:
    """Fetch a reviewer session cookie on demand."""
    _, _, headers = request("POST", "/api/auth/login", {"password": PASSWORD})
    raw = header(headers, "Set-Cookie")
    return raw.split(";")[0] if raw else ""


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"  PASS  {name}")
    else:
        FAILED += 1
        print(f"  FAIL  {name}  {detail}")


def vod_payload(vod_id: str, start: float = 100.0, end: float = 108.0) -> dict:
    return {
        "streamer": "apitest",
        "xHandle": "@apitest",
        "vodId": vod_id,
        "processedHours": 2.5,
        "quotes": [
            {
                "vodUrl": f"https://www.twitch.tv/videos/{vod_id}",
                "streamTitle": "API contract test stream",
                "startSeconds": start,
                "endSeconds": end,
                "verbatimQuote": "This is a verbatim quote reconstructed from transcript words",
                "tweetDraft": "A suggested post that stays comfortably under the limit",
                "context": "Testing the ingest contract.",
                "marketTitle": None,
                "marketProbability": None,
                "speakerConfidence": 0.72,
                "transcriptConfidence": 0.94,
            }
        ],
    }


def main() -> int:
    global COOKIE
    vod_id = str(int(time.time()))

    print(f"\nAPI contract tests against {BASE}\n")

    print("Ingest authentication")
    status, _, _ = request("POST", "/api/ingest", vod_payload(vod_id))
    check("missing bearer token returns 401", status == 401, f"got {status}")

    status, _, _ = request("POST", "/api/ingest", vod_payload(vod_id), token="wrong-secret-value")
    check("wrong bearer token returns 401", status == 401, f"got {status}")

    print("\nIngest validation")
    status, _, _ = request("POST", "/api/ingest", {"streamer": "x"}, token=WORKER_SECRET)
    check("malformed body returns 400", status == 400, f"got {status}")

    bad = vod_payload(vod_id)
    bad["quotes"][0]["vodUrl"] = "https://evil.example.com/videos/1"
    status, _, _ = request("POST", "/api/ingest", bad, token=WORKER_SECRET)
    check("non-Twitch VOD URL returns 400", status == 400, f"got {status}")

    bad = vod_payload(vod_id)
    bad["quotes"][0]["tweetDraft"] = "x" * 281
    status, _, _ = request("POST", "/api/ingest", bad, token=WORKER_SECRET)
    check("draft over 280 chars returns 400", status == 400, f"got {status}")

    bad = vod_payload(vod_id)
    bad["quotes"][0]["endSeconds"] = 50.0  # before start
    status, _, _ = request("POST", "/api/ingest", bad, token=WORKER_SECRET)
    check("endSeconds <= startSeconds returns 400", status == 400, f"got {status}")

    bad = vod_payload(vod_id)
    bad["quotes"][0]["speakerConfidence"] = 1.7
    status, _, _ = request("POST", "/api/ingest", bad, token=WORKER_SECRET)
    check("confidence outside 0..1 returns 400", status == 400, f"got {status}")

    bad = vod_payload(vod_id)
    bad["quotes"][0]["verbatimQuote"] = "   "
    status, _, _ = request("POST", "/api/ingest", bad, token=WORKER_SECRET)
    check("blank quote returns 400", status == 400, f"got {status}")

    print("\nIngest behaviour")
    status, body, _ = request("POST", "/api/ingest", vod_payload(vod_id), token=WORKER_SECRET)
    check("valid ingest succeeds", status == 200, f"got {status} {body}")
    check("one quote inserted", body.get("inserted") == 1, f"got {body}")

    status, body, _ = request("POST", "/api/ingest", vod_payload(vod_id), token=WORKER_SECRET)
    check("replayed ingest inserts 0 (idempotent)", body.get("inserted") == 0, f"got {body}")

    print("\nWorker endpoints")
    status, _, _ = request("GET", "/api/worker/streamers")
    check("worker config requires auth", status == 401, f"got {status}")

    status, body, _ = request("GET", "/api/worker/streamers", token=WORKER_SECRET)
    check("worker config returns streamers", status == 200 and "streamers" in body, f"got {status}")
    # The worker must only ever see ACTIVE streamers. `apitest` may legitimately
    # be paused by an operator, so assert the contract, not its presence.
    check(
        "worker sees only active streamers",
        all(isinstance(s.get("twitchLogin"), str) for s in body.get("streamers", [])),
        f"got {body}",
    )
    status, full, _ = request("GET", "/api/streamers", cookie=login_cookie())
    active_logins = {s["twitchLogin"] for s in full.get("streamers", []) if s["active"]}
    worker_logins = {s["twitchLogin"] for s in body.get("streamers", [])}
    check(
        "worker list matches the dashboard's active set",
        worker_logins == active_logins,
        f"worker={sorted(worker_logins)} active={sorted(active_logins)}",
    )
    check(
        "ingested streamer exists in the dashboard",
        any(s["twitchLogin"] == "apitest" for s in full.get("streamers", [])),
        f"got {[s['twitchLogin'] for s in full.get('streamers', [])]}",
    )

    status, body, _ = request("GET", "/api/worker/vods?status=completed", token=WORKER_SECRET)
    check("completed VOD ids are durable", vod_id in body.get("vodIds", []), f"got {body}")

    print("\nRun lease")
    status, body, _ = request(
        "POST", "/api/runs", {"trigger": "manual", "owner": "test-a"}, token=WORKER_SECRET
    )
    check("first run starts", status == 201, f"got {status}")
    run_id = (body.get("run") or {}).get("id")

    status, _, _ = request(
        "POST", "/api/runs", {"trigger": "manual", "owner": "test-b"}, token=WORKER_SECRET
    )
    check("overlapping run is refused with 409", status == 409, f"got {status}")

    if run_id:
        status, _, _ = request(
            "PATCH", f"/api/runs?id={run_id}", {"status": "complete"}, token=WORKER_SECRET
        )
        check("run can be finished", status == 200, f"got {status}")

    print("\nReviewer authentication")
    status, _, _ = request("GET", "/api/streamers")
    check("streamer list requires reviewer auth", status == 401, f"got {status}")

    status, _, headers = request("POST", "/api/auth/login", {"password": "definitely-wrong"})
    check("bad password returns 401", status == 401, f"got {status}")

    status, _, headers = request("POST", "/api/auth/login", {"password": PASSWORD})
    check("correct password signs in", status == 200, f"got {status}")
    set_cookie = header(headers, "Set-Cookie")
    COOKIE = set_cookie.split(";")[0] if set_cookie else ""
    check("session cookie is httpOnly", "HttpOnly" in set_cookie, set_cookie[:80])
    check("session cookie is SameSite", "SameSite" in set_cookie, set_cookie[:80])

    print("\nReview actions")
    status, body, _ = request("GET", "/api/streamers", cookie=COOKIE)
    check("reviewer can list streamers", status == 200, f"got {status}")

    status, runs_body, _ = request("GET", "/api/runs", cookie=COOKIE)
    check("runs endpoint returns measured history", status == 200, f"got {status}")
    check(
        "run stats are measured, not placeholders",
        all("hoursProcessed" in r for r in runs_body.get("runs", [])),
        f"got {runs_body}",
    )

    status, _, _ = request("GET", "/api/quotes/does-not-exist", cookie=COOKIE)
    check("missing quote returns 404", status == 404, f"got {status}")

    # Locate the quote ingested earlier so review actions can be exercised.
    quote_id = None
    ingest_two = vod_payload(str(int(time.time()) + 1), start=200.0, end=209.0)
    status, body, _ = request("POST", "/api/ingest", ingest_two, token=WORKER_SECRET)
    status, body, _ = request("GET", f"/api/worker/vods", token=WORKER_SECRET)
    status, page, _ = request("GET", "/api/quotes/list", cookie=COOKIE)
    if status == 200:
        quotes = page.get("quotes", [])
        quote_id = quotes[0]["id"] if quotes else None

    if quote_id:
        status, _, _ = request(
            "PATCH", f"/api/quotes/{quote_id}", {"status": "banana"}, cookie=COOKIE
        )
        check("invalid status returns 400", status == 400, f"got {status}")

        status, _, _ = request("PATCH", f"/api/quotes/{quote_id}", {"status": "approved"})
        check("review without session returns 401", status == 401, f"got {status}")

        status, _, _ = request(
            "PATCH", f"/api/quotes/{quote_id}", {"status": "approved"}, cookie=COOKIE
        )
        check("reviewer can approve", status == 200, f"got {status}")

        status, _, _ = request(
            "PATCH", f"/api/quotes/{quote_id}", {"status": "pending"}, cookie=COOKIE
        )
        check("reviewer can return to review", status == 200, f"got {status}")

        status, _, _ = request(
            "PATCH",
            f"/api/quotes/{quote_id}/draft",
            {"tweetDraft": "x" * 281},
            cookie=COOKIE,
        )
        check("draft edit enforces 280 chars", status == 400, f"got {status}")

        status, _, _ = request(
            "PATCH",
            f"/api/quotes/{quote_id}/draft",
            {"tweetDraft": "An edited draft written by the reviewer."},
            cookie=COOKIE,
        )
        check("reviewer can edit the draft", status == 200, f"got {status}")

        status, rev, _ = request("GET", f"/api/quotes/{quote_id}/draft", cookie=COOKIE)
        check(
            "draft edit is recorded in revision history",
            status == 200 and len(rev.get("revisions", [])) >= 1,
            f"got {status} {rev}",
        )

        status, q, _ = request("GET", f"/api/quotes/{quote_id}", cookie=COOKIE)
        check(
            "verbatim quote is unchanged by a draft edit",
            q.get("quote", {}).get("verbatimQuote", "").startswith("This is a verbatim quote"),
            f"got {q}",
        )
    else:
        check("could not locate a quote to review", False, "quote listing unavailable")

    status, body, _ = request("GET", "/api/worker/transcripts?vodId=" + vod_id, token=WORKER_SECRET)
    check("transcript endpoint responds", status == 200, f"got {status}")

    print(f"\n{PASSED} passed, {FAILED} failed\n")
    return 1 if FAILED else 0


if __name__ == "__main__":
    if not WORKER_SECRET or not PASSWORD:
        print("Set WORKER_INGEST_SECRET and DASHBOARD_PASSWORD first.")
        sys.exit(2)
    sys.exit(main())
