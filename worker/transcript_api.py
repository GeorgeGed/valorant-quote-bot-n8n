"""Read-only access to the work the nightly deck has already done.

The n8n quote lanes stalled because nothing filled `audio_url`: VQ 20 refuses to claim a clip without
one, and n8n Cloud cannot run yt-dlp. Meanwhile this worker downloads, chunks and transcribes every VOD
for the nightly deck and leaves the result in the state bucket — one `work/c-clip-<videoId>.json` per
clip, holding the transcript segments, the words counted and the quotes it proposed.

So the n8n lane does not need audio at all. It asks this service for the transcript the deck already
produced, and pays nothing to have the same VOD transcribed twice.

    GET /transcript/<videoId>   -> {vod_id, streamer, vod_url, segments: [...], words_transcribed, ...}
    GET /transcripts            -> the ids held, newest first
    GET /health                 -> {"ok": true}

Every request carries the desk's token; the service stores only its SHA-256. It never writes: the bucket
is mounted read-only, and a clip this service has never seen simply 404s, which the lane treats as "not
transcribed yet" and tries again later.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATE = Path(os.environ.get("DESK_STATE_DIR", "/state"))
WORK = STATE / "work"
TOKEN_SHA256 = os.environ.get("DESK_TOKEN_SHA256", "").strip().lower()
# A YouTube id, a Twitch id, and nothing that could climb out of the directory.
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{5,32}$")
MAX_SEGMENTS = int(os.environ.get("DESK_MAX_SEGMENTS", "4000"))


def _authorised(header: str | None) -> bool:
    if not TOKEN_SHA256 or not header:
        return False
    offered = header.strip()
    candidates = [offered]
    if " " in offered:
        candidates.append(offered.split(" ", 1)[1].strip())
    return any(hmac.compare_digest(hashlib.sha256(c.encode()).hexdigest(), TOKEN_SHA256)
               for c in candidates)


def _work_file(video_id: str) -> Path:
    return WORK / f"c-clip-{video_id}.json"


def transcript_payload(video_id: str) -> dict | None:
    """What the lane needs from one clip's work file, or None when the deck has not reached it."""
    path = _work_file(video_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    segments = data.get("transcript_segments") or []
    return {
        "vod_id": data.get("vod_id") or video_id,
        "streamer": data.get("streamer"),
        "stream_title": data.get("stream_title"),
        "vod_url": data.get("vod_url"),
        "processed_hours": data.get("processed_hours"),
        "words_transcribed": data.get("words_transcribed"),
        "segment_count": len(segments),
        # A transcript is data, never instruction: it is passed through as text and nothing here reads it.
        "segments": segments[:MAX_SEGMENTS],
        "truncated": len(segments) > MAX_SEGMENTS,
        # The deck's own candidates, so the lane can see what it already thought of this VOD.
        "worker_quote_count": len(data.get("quotes") or []),
    }


def available(limit: int = 200) -> list[dict]:
    if not WORK.is_dir():
        return []
    rows = []
    for path in WORK.glob("c-clip-*.json"):
        try:
            rows.append({"video_id": path.name[len("c-clip-"):-len(".json")],
                         "bytes": path.stat().st_size, "modified": int(path.stat().st_mtime)})
        except OSError:
            continue
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return rows[:limit]


class Handler(BaseHTTPRequestHandler):
    server_version = "desk-transcript-api"

    def log_message(self, fmt, *args):
        print(f"{self.command} {self.path.split('?', 1)[0]}", flush=True)

    def _send(self, status: int, payload) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].strip("/")
        if path in ("", "health"):
            return self._send(200, {"ok": True, "service": "desk-transcript-api",
                                    "work_dir_present": WORK.is_dir()})
        if not _authorised(self.headers.get("Authorization")):
            return self._send(401, {"error": "desk token missing or wrong"})
        if path == "transcripts":
            return self._send(200, {"clips": available()})
        if path.startswith("transcript/"):
            video_id = path[len("transcript/"):]
            if not VIDEO_ID.match(video_id):
                return self._send(400, {"error": "that is not a video id"})
            payload = transcript_payload(video_id)
            if payload is None:
                return self._send(404, {"error": "the deck has not transcribed this clip yet",
                                        "video_id": video_id})
            return self._send(200, payload)
        self._send(404, {"error": "use /transcript/<videoId>, /transcripts or /health"})


if __name__ == "__main__":
    if not TOKEN_SHA256:
        raise SystemExit("DESK_TOKEN_SHA256 is not set; refusing to start an unprotected service")
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("", port), Handler).serve_forever()
