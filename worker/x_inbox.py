#!/usr/bin/env python3
"""X video posts from George's VAL Board, copied into the clip inbox while they still carry their video.

George, 21 Dec 2026: yes to X videos, from what the VAL Board (val-desk) already stores, spending
nothing on X.

WHERE THE POSTS ARE. Every 10 minutes the board reads about fifty league, team and community X
accounts for clips and keeps one Firestore row per video post: clipseen/t<tweetId> in project
valbot-desk, database "(default)". Only a row whose status is "waiting" carries the post itself,
under "cand": the text, its language, the author, the post URL, the time, the length and the
video's mp4 variants on video.twimg.com, which need no login. When the board judges the post
(rejected, drafted, quiet, expired) it overwrites the row and the text and links go with it, and a
waiting post is decided within 24 hours. Measured 16-20 Dec 2026: 29 of the 44 talking clips the
board rejected had waited at least one run first. The other 15 were judged the moment they were
found, never wait, and so are never seen here.

WHAT THIS DOES. One query for the waiting rows. Each post not copied before goes into
gs://polymarketval-quote-state/youtube/x-<author>/:

    x-<tweetId>.mp4    the video: 720p when it fits in 24 MB, as the board keeps it. The sound
                       is not the same in every size: measured 21 Dec 2026, 270p carries 32 kb/s
                       mono, 360p 64 kb/s stereo, 720p and up 128 kb/s, and names are what
                       Whisper gets wrong first
    x-<tweetId>.json   the post: text, author, URL, time, language, length. Written last, so a
                       JSON there means its mp4 is complete, as in the Mac's YouTube inbox
                       (worker/youtube_inbox.py)

The job's clip pass (worker/clip_channels.py) reads those folders like a YouTube clip channel, so
nothing depends on the board or on the video URL after this. Every waiting post the clip pass can
read is copied, talking or not: at least MIN_SECONDS long, and English or untagged by X (both the
clip pass's own first checks, defined here for both). Whether it is a card (a speaker named in the
text, English speech) is the clip pass's call, and keeping the post lets a later rule judge it
again. A video another account already posted (the same media id) is not copied twice. Copies older
than KEEP_DAYS are deleted.

WHAT IT NEVER DOES. Write to the board: the only request it can send to Firestore is
documents:runQuery, which cannot change a document (BoardReader refuses any other). Call X: no API
and no x.com page; it fetches only the video.twimg.com files the board found. Use another identity:
it runs as the quote job's own service account.

    python worker/x_inbox.py                      # the Cloud Run job (quote-x-inbox)
    gcloud auth print-access-token | python worker/x_inbox.py --token-stdin --out DIR
                                                  # a local copy into DIR, never the bucket
    python worker/x_inbox.py --rows-file dump.json --out DIR    # from a saved clipseen dump
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

PROJECT = os.environ.get("VQD_BOARD_PROJECT", "valbot-desk")
DATABASE = "(default)"
COLLECTION = "clipseen"
BUCKET = os.environ.get("VQD_STATE_BUCKET", "polymarketval-quote-state")
PREFIX = "youtube"
FOLDER_PREFIX = "x-"
MAX_WAITING = 400                 # the board carries at most this many (clips.py MAX_WAITING)
MAX_BYTES = 24 * 1024 * 1024      # the board's own cap on one clip (clips.py MAX_VIDEO_BYTES)
MAX_SECONDS = 120                 # the board keeps 3-120 s videos (clips.py MAX_VIDEO_MS)
# The shortest post the clip pass reads: a team's interview cut is about 50 words at 20 seconds.
# Measured 16-20 Dec 2026, the board's English interview posts ran 21-84 s.
MIN_SECONDS = int(os.environ.get("VQD_MIN_X_SECONDS", "20"))
# X's tags for a post with no words to judge: media only, hashtags, mentions, too short.
NO_LANGUAGE = frozenset({"", "und", "zxx", "qme", "qam", "qht", "qct", "qst", "art"})
KEEP_DAYS = int(os.environ.get("VQD_X_INBOX_KEEP_DAYS", "10"))
TIMEOUT = 60
QUERY_URL = (f"https://firestore.googleapis.com/v1/projects/{PROJECT}/databases/{DATABASE}"
             "/documents:runQuery")
VIDEO_HOST = re.compile(r"^https://video\.twimg\.com/[\w./-]+\.mp4(?:\?[\w=&.-]*)?$")
HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
TWEET_ID = re.compile(r"^\d{5,25}$")
LINK = re.compile(r"https?://\S+")


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {msg}", flush=True)


# ── the board, read-only ──────────────────────────────────────────────────────
class BoardReader:
    """The one request this module sends to the board's Firestore: documents:runQuery.

    runQuery only reads. Every other method, path or host is refused before anything is sent, so
    the quote job's service account (an editor on the project) cannot write to val-desk through
    this code whatever a caller asks for.
    """

    def __init__(self, token: str, session: requests.Session | None = None):
        self._token = token
        self._session = session or requests.Session()

    def send(self, method: str, url: str, body: dict) -> list:
        if method != "POST" or url != QUERY_URL:
            raise PermissionError(f"read-only: {method} {url} refused; only documents:runQuery is sent")
        if set(body) != {"structuredQuery"}:
            raise PermissionError("read-only: a runQuery body holds a structuredQuery and nothing else")
        resp = self._session.post(url, json=body, timeout=TIMEOUT,
                                  headers={"Authorization": f"Bearer {self._token}"})
        resp.raise_for_status()
        return resp.json()

    def waiting(self) -> dict[str, dict]:
        """clipseen rows whose status is "waiting", by document id, as plain values."""
        query = {"from": [{"collectionId": COLLECTION}],
                 "where": {"fieldFilter": {"field": {"fieldPath": "status"}, "op": "EQUAL",
                                           "value": {"stringValue": "waiting"}}},
                 "limit": MAX_WAITING}
        rows = {}
        for part in self.send("POST", QUERY_URL, {"structuredQuery": query}):
            doc = part.get("document") if isinstance(part, dict) else None
            if not doc:
                continue
            rows[doc["name"].rsplit("/", 1)[-1]] = plain({"mapValue": {"fields": doc.get("fields") or {}}})
        return rows


def plain(value: dict):
    """A Firestore REST value as the plain Python value the board wrote."""
    if not isinstance(value, dict):
        return None
    if "mapValue" in value:
        return {k: plain(v) for k, v in (value["mapValue"].get("fields") or {}).items()}
    if "arrayValue" in value:
        return [plain(v) for v in value["arrayValue"].get("values") or []]
    if "integerValue" in value:
        return int(value["integerValue"])
    if "doubleValue" in value:
        return float(value["doubleValue"])
    for key in ("stringValue", "booleanValue", "timestampValue", "referenceValue", "bytesValue"):
        if key in value:
            return value[key]
    return None


def board_token() -> str:
    """An access token for the job's own service account (Cloud Run's metadata server)."""
    import google.auth
    from google.auth.transport.requests import Request
    creds, _project = google.auth.default(scopes=["https://www.googleapis.com/auth/datastore"])
    creds.refresh(Request())
    return creds.token


# ── what to copy ──────────────────────────────────────────────────────────────
def post_of(row: dict) -> dict | None:
    """The post a waiting row carries, checked, or None when the row is not a readable post."""
    cand = row.get("cand") if isinstance(row, dict) else None
    if not isinstance(cand, dict):
        return None
    tid, author = str(cand.get("tweetId") or ""), str(cand.get("author") or "")
    if not TWEET_ID.match(tid) or not HANDLE.match(author):
        return None
    variants = [v for v in cand.get("variants") or []
                if isinstance(v, dict) and VIDEO_HOST.match(str(v.get("url") or ""))]
    if not variants:
        return None
    return {**cand, "tweetId": tid, "author": author, "variants": variants}


MAX_BITRATE = 2_500_000           # the board's own choice: 720p (2,176 kb/s) is X's usual best below 1080p
AUDIO_BITS = 128_000


def best_variant(variants: list[dict], duration_ms: int) -> dict:
    """The largest mp4 up to 720p whose video and sound fit MAX_BYTES; the smallest when none does."""
    seconds = max(1.0, int(duration_ms or 0) / 1000)

    def fits(v: dict) -> bool:
        rate = int(v.get("bitrate") or 0)
        return 0 < rate <= MAX_BITRATE and (rate + AUDIO_BITS) * seconds / 8 * 1.1 <= MAX_BYTES

    good = [v for v in variants if fits(v)]
    if good:
        return max(good, key=lambda v: int(v.get("bitrate") or 0))
    return min(variants, key=lambda v: (int(v.get("bitrate") or 0) or 10**9, int(v.get("w") or 0)))


def english_tag(lang) -> bool:
    """X's language tag for the post's words is English, or says there are none to judge."""
    tag = str(lang or "").strip().lower()
    return tag == "en" or tag in NO_LANGUAGE


def folder_of(author: str) -> str:
    return FOLDER_PREFIX + re.sub(r"[^a-z0-9_]", "", author.lower())


def clean_text(text: str) -> str:
    """The post's words on one line: links out, whitespace collapsed."""
    return " ".join(LINK.sub(" ", text or "").split())


def meta_for(post: dict, now: datetime) -> dict:
    """The inbox record the clip pass reads (the fields youtube_inbox.py writes, plus the post's own)."""
    tid, author = post["tweetId"], post["author"]
    posted = str(post.get("postedAt") or "")
    try:
        when = datetime.fromisoformat(posted.replace("Z", "+00:00"))
    except ValueError:
        when = None
    seconds = round(int(post.get("durationMs") or 0) / 1000)
    return {
        "id": f"x-{tid}",
        "platform": "x",
        "channel": folder_of(author),
        "account": author,
        "accountName": str(post.get("authorName") or "")[:60],
        "title": clean_text(post.get("text") or "")[:280],
        "description": "",
        "text": str(post.get("text") or "")[:700],
        "lang": str(post.get("lang") or ""),
        "seconds": seconds,
        "uploadDate": when.astimezone(timezone.utc).strftime("%Y%m%d") if when else "",
        "postedAt": posted,
        "audio": f"x-{tid}.mp4",
        # The post, not the video file: the card's source link and the audio cache key.
        "url": f"https://x.com/{author}/status/{tid}",
        "tweetId": tid,
        "mediaId": str(post.get("mediaId") or ""),
        "originalAuthor": str(post.get("originalAuthor") or ""),
        "sourceStatusId": str(post.get("sourceStatusId") or ""),
        "group": str(post.get("group") or ""),
        "views": int(post.get("views") or 0),
        "via": "VAL Board clipseen (waiting)",
        "fetchedAt": now.isoformat(timespec="seconds"),
    }


def plan(rows: dict[str, dict], have_posts: set[str], have_media: set[str]) -> tuple[list[dict], dict]:
    """The posts to copy now, oldest first, and a count of why the others are not."""
    todo, why = [], {}
    seen_media = set(have_media)

    def skip(reason: str) -> None:
        why[reason] = why.get(reason, 0) + 1

    for _doc, row in sorted(rows.items(), key=lambda kv: str((kv[1].get("cand") or {}).get("postedAt") or "")):
        post = post_of(row)
        if post is None:
            skip("no readable post")
            continue
        if post["tweetId"] in have_posts:
            skip("copied before")
            continue
        media = str(post.get("mediaId") or "")
        if media and media in seen_media:
            skip("same video as a post copied before")
            continue
        if int(post.get("durationMs") or 0) > MAX_SECONDS * 1000:
            skip("longer than the board keeps")
            continue
        if int(post.get("durationMs") or 0) < MIN_SECONDS * 1000:
            skip("shorter than the clip pass reads")
            continue
        if not english_tag(post.get("lang")):
            skip("not English by X's tag")
            continue
        if media:
            seen_media.add(media)
        todo.append(post)
    return todo, why


# ── copying ───────────────────────────────────────────────────────────────────
def download(url: str, dest: Path, session: requests.Session | None = None) -> int:
    """The mp4 at a video.twimg.com URL into dest, at most MAX_BYTES. Returns the size."""
    if not VIDEO_HOST.match(url):
        raise ValueError("only video.twimg.com mp4 files are fetched")
    got = 0
    with (session or requests).get(url, stream=True, timeout=TIMEOUT) as resp:
        resp.raise_for_status()
        kind = resp.headers.get("Content-Type", "")
        if kind and not kind.startswith("video/"):
            raise ValueError(f"not a video ({kind[:40]})")
        with open(dest, "wb") as out:
            for chunk in resp.iter_content(1 << 16):
                got += len(chunk)
                if got > MAX_BYTES:
                    raise ValueError(f"over {MAX_BYTES // (1 << 20)} MB")
                out.write(chunk)
    if got < 10_000:
        raise ValueError(f"only {got} bytes")
    return got


class LocalInbox:
    """A folder standing in for the bucket (dry runs). Same layout: <out>/x-<author>/x-<id>.*"""

    def __init__(self, root: Path):
        self.root = root

    def existing(self) -> tuple[set[str], set[str]]:
        posts, media = set(), set()
        for path in self.root.glob(f"{FOLDER_PREFIX}*/{FOLDER_PREFIX}*.json"):
            try:
                meta = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            posts.add(str(meta.get("tweetId") or ""))
            if meta.get("mediaId"):
                media.add(str(meta["mediaId"]))
        return posts, media

    def put(self, folder: str, mp4: Path, meta: dict) -> None:
        target = self.root / folder
        target.mkdir(parents=True, exist_ok=True)
        os.replace(mp4, target / meta["audio"])
        (target / f"{meta['id']}.json").write_text(json.dumps(meta, indent=1))

    def prune(self, now: datetime) -> int:
        return 0


class BucketInbox:
    """gs://<bucket>/youtube/x-<author>/: the mp4 first, then the JSON, each written only if absent."""

    def __init__(self, bucket_name: str = BUCKET):
        from google.cloud import storage
        self.bucket = storage.Client(project=PROJECT).bucket(bucket_name)
        self._listed = None

    def _blobs(self) -> list:
        if self._listed is None:
            self._listed = list(self.bucket.client.list_blobs(self.bucket, prefix=f"{PREFIX}/{FOLDER_PREFIX}"))
        return self._listed

    def existing(self) -> tuple[set[str], set[str]]:
        posts, media = set(), set()
        for blob in self._blobs():
            if not blob.name.endswith(".json"):
                continue
            meta = blob.metadata or {}
            stem = blob.name.rsplit("/", 1)[-1][len(FOLDER_PREFIX):-len(".json")]
            posts.add(meta.get("tweetId") or stem)
            if meta.get("mediaId"):
                media.add(meta["mediaId"])
        return posts, media

    def put(self, folder: str, mp4: Path, meta: dict) -> None:
        from google.api_core.exceptions import PreconditionFailed
        base = f"{PREFIX}/{folder}/"
        video = self.bucket.blob(base + meta["audio"])
        try:
            video.upload_from_filename(str(mp4), content_type="video/mp4", if_generation_match=0)
        except PreconditionFailed:
            pass                                   # a run that stopped after the mp4: finish it
        record = self.bucket.blob(base + f"{meta['id']}.json")
        record.metadata = {"tweetId": meta["tweetId"], "mediaId": meta["mediaId"]}
        try:
            record.upload_from_string(json.dumps(meta, indent=1), content_type="application/json",
                                      if_generation_match=0)
        except PreconditionFailed:
            pass

    def prune(self, now: datetime) -> int:
        """Delete this module's own copies older than KEEP_DAYS (x-*/x-*.mp4|json only)."""
        floor = now - timedelta(days=KEEP_DAYS)
        gone = 0
        for blob in self._blobs():
            name = blob.name[len(PREFIX) + 1:]
            if not re.fullmatch(r"x-[a-z0-9_]+/x-\d+\.(?:mp4|json)", name):
                continue
            if blob.time_created and blob.time_created < floor:
                blob.delete()
                gone += 1
        return gone


def copy_posts(posts: list[dict], inbox, now: datetime, session: requests.Session | None = None) -> dict:
    out = {"copied": 0, "failed": 0, "bytes": 0}
    with tempfile.TemporaryDirectory(prefix="x-inbox-") as tmp:
        for post in posts:
            meta = meta_for(post, now)
            mp4 = Path(tmp) / meta["audio"]
            try:
                out["bytes"] += download(best_variant(post["variants"], post.get("durationMs") or 0)["url"],
                                         mp4, session)
                inbox.put(meta["channel"], mp4, meta)
                out["copied"] += 1
                log(f"copied @{meta['account']} {meta['seconds']}s {meta['lang'] or '-'}: {meta['title'][:70]}")
            except Exception as exc:  # noqa: BLE001 - one bad video must not stop the rest
                out["failed"] += 1
                log(f"failed @{post['author']} {post['tweetId']}: {' '.join(str(exc).split())[:160]}")
            finally:
                mp4.unlink(missing_ok=True)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, help="copy into this folder instead of the bucket")
    ap.add_argument("--rows-file", type=Path, help="read clipseen rows from a saved dump, not Firestore")
    ap.add_argument("--token-stdin", action="store_true", help="read a Firestore access token from stdin")
    ap.add_argument("--dry-run", action="store_true", help="say what would be copied, copy nothing")
    args = ap.parse_args(argv)

    now = datetime.now(timezone.utc)
    if args.rows_file:
        rows = {k: v for k, v in json.loads(args.rows_file.read_text()).items()
                if isinstance(v, dict) and v.get("status") == "waiting"}
    else:
        token = sys.stdin.readline().strip() if args.token_stdin else board_token()
        try:
            rows = BoardReader(token).waiting()
        except Exception as exc:  # noqa: BLE001 - a failed read is a failed execution, visibly
            log(f"board read failed: {' '.join(str(exc).split())[:200]}")
            return 1
    inbox = LocalInbox(args.out) if args.out else BucketInbox()
    have_posts, have_media = inbox.existing()
    todo, why = plan(rows, have_posts, have_media)
    summary = {"waiting": len(rows), "new": len(todo), "skipped": why}
    if args.dry_run:
        for post in todo:
            log(f"would copy @{post['author']} {round(int(post.get('durationMs') or 0) / 1000)}s "
                f"{post.get('lang') or '-'}: {clean_text(post.get('text') or '')[:70]}")
    else:
        summary.update(copy_posts(todo, inbox, now))
        summary["pruned"] = inbox.prune(now)
    print(json.dumps(summary, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
