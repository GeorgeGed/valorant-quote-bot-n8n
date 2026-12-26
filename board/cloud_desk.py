#!/usr/bin/env python3
"""Build the Quote Desk in the cloud: the Cloud Run job quote-desk-build (21 Dec 2026).

George, 21 Dec 2026: the desk "must run regardless" of his Mac. On 20 Dec the Mac ran flat and the
21 Dec desk waited until 13:16, when it woke. This job builds the same desk with the same code the
Mac runs (morning prep: refresh.py, build_desk.py, the plan; morning stamp) every 20 minutes from
06:00 to 23:40 London, and keeps the board's state in GCS. docs/cloud-desk.md is the contract with
desk-links and the page.

One run:
  1. lock     <state>.lock, created only if absent. A lock older than 30 minutes (the task
              timeout) belongs to a run that died and is taken over.
  2. restore  <state> into QUOTE_BOARD_HOME (/data/qb): the files the check reads first.
  3. decide   as `morning check`: a new day's deck is a morning build; today's deck with a new
              fingerprint after today's build is a top-up; anything else stops here, fast.
  4. build    morning prep, with the VOD time check off (the image has no whisper.cpp).
  5. publish  <out>builds/<build_id>/: img/<packs>, cards-<i>.json, quote-desk.html, build.json;
              then <out>live.json, LAST.
  6. stamp    as `morning stamp`, then the state goes back to <state>.
  7. prune    builds older than 3 days, never the live one; release the lock; one JSON line.

    QUOTE_BOARD_HOME=/data/qb python board/cloud_desk.py

QUOTE_DESK_STATE_PREFIX (desk/state/) and QUOTE_DESK_OUT_PREFIX (desk/) move both halves for a test.

adopt, on the Mac (coordinator, 21 Dec 2026): the Mac's stamped page becomes the live cloud build.

    .venv/bin/python board/cloud_desk.py adopt [--if-seeded]

On days the Mac is awake its page carries George's name repairs (`morning names`, often ~28), and the
cloud's own rows do not; the first cloud top-up would rebuild from those and the page would swap to
it. adopt reads QUOTE_BOARD_HOME (default ~/quote-board) and never writes to it. Under the same GCS
lock (waiting up to 10 minutes for a cloud run) it writes <out>builds/<id>/ from published-desk.json,
the packs its rows point at, pub/quote-desk.html and build.json; then <state> in the shape this job's
own build and stamp leave, so the next run says "nothing new" for the same deck and tops up these
rows for a new one; then <out>live.json, last. `morning stamp` and `morning names` call it, best
effort, with --if-seeded: until the first adopt by hand seeds <state>, theirs do nothing.

pull, on the Mac (26 Dec 2026): the cards the cloud kept and the Mac never saw.

    .venv/bin/python board/cloud_desk.py pull

Only the cloud tops the desk up in the evening, so the cards of those top-ups were in <state>carry/ and
not on the Mac. The Mac's next page came out without them, and adopt then made <state> match the Mac:
on 23 Dec a desk of 21 cards became one of 9, and on 26 Dec tarik's two late cards of the night before
went. `morning prep` now pulls first (cards that still show, with their photos; the Mac's own copy of a
card is never touched), and adopt leaves such a card in <state> even when the pull did not get through.
"""
from __future__ import annotations

import base64
import concurrent.futures as cf
import contextlib
import dataclasses
import datetime as dt
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import types
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

BOARD = Path(__file__).resolve().parent
BUCKET = "polymarketval-quote-state"
# docs/cloud-desk.md allows a cards-<i>.json of up to 3,000,000 bytes, but claude.ai refuses a connector
# answer over a size it does not publish (response_too_large, desk-links lane, 21 Dec 2026), so parts
# are cut at 1.5MB. QUOTE_DESK_PART_BYTES lowers it without a new image.
PART_BYTES = 1_500_000
PART_RANGE = (100_000, 3_000_000)
KEEP_DAYS = 3               # builds older than this go, never the live one
LOCK_STALE = 30 * 60        # seconds; the job's task timeout is 1800s, so an older lock is a dead run's
REFRESH_LIMIT = 1200        # seconds for refresh.py; morning.py's 540 is the Mac's Bash-tool ceiling
WORKERS = 8                 # parallel GCS transfers
# 26 Dec 2026: a week of kept photos is 12 packs of 4MB, and eight at a time over George's home uplink each
# took longer than the library's 60 seconds, so adopt failed and the cloud kept its smaller desk.
UPLOAD_TIMEOUT = (10, 300)  # seconds to connect, and to wait for the answer to one file
UPLOAD_RETRY = 900          # seconds one file may be tried for
PACK_TRIES = 3              # rounds over the photo packs; a round sends only what the last one did not
BUILD_ID = re.compile(r"^\d{8}-\d{6}$")
PREFIX = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*/$")
# docs/cloud-desk.md: the state holds everything refresh.py and morning.py keep in the board home
# except deck.html, pub/ and transcripts/, which are big and rebuilt every run. build.json is this
# job's note to build_desk.py about the build it is making, and never outlives the run.
NOT_STATE = {"deck.html", "pub", "transcripts", "build.json"}
# What `morning check` reads: restored first, so a run with nothing to do ends in seconds.
DECIDE = ("published-date.txt", "published-state.json", "latest.json", "morning/status.json")
CLOUD_BUILD = "cloud-build.json"   # in the state: the build its published-* files describe
# adopt: what a cloud build and stamp leave in <state> besides published-desk.json, desk-data.json, the
# two manifests (all four written from the stamped page itself) and cloud-build.json. Nothing else of
# the Mac's board home goes: not deck.html, pub/ or transcripts/ (as for the job), nor morning/'s
# names files and lock, nor a stray backup.
ADOPT_FILES = ("latest.json", "deck_date.txt", "publish-plan.json", "published-date.txt", "published-state.json",
               "politics-data.json", "static-desks.json", "vodcheck.json", "topup.json", "morning/status.json")
ADOPT_TREES = ("carry",)
ADOPT_WAIT = 600            # seconds adopt waits for a cloud run to free the lock
ADOPT_POLL = 15
GCP_PROJECT = "valbot-desk"


class Refused(Exception):
    """The run must not start (unsafe settings); nothing was read or written."""


class BuildFailed(Exception):
    pass


class Skip(Exception):
    """adopt: nothing to adopt now (not stamped, already adopted, a prep running); nothing was written."""


# ---------------------------------------------------------------- settings

def folder(raw: str, what: str) -> str:
    p = raw.strip().lstrip("/")
    p = p if p.endswith("/") else p + "/"
    if not PREFIX.match(p) or ".." in p.split("/"):
        raise Refused(f"{what} {raw!r} is not a plain GCS folder like desk/state/")
    return p


def seconds(raw) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return -1


@dataclasses.dataclass
class Config:
    home: Path
    bucket: str = BUCKET
    state: str = "desk/state/"
    out: str = "desk/"
    refresh_limit: int = REFRESH_LIMIT
    part_bytes: int = PART_BYTES
    keep_days: float = KEEP_DAYS
    lock_stale: float = LOCK_STALE
    lock_wait: float = ADOPT_WAIT

    @classmethod
    def from_env(cls, env=None, adopt: bool = False) -> "Config":
        env = os.environ if env is None else env
        raw = env.get("QUOTE_BOARD_HOME", "").strip()
        if adopt:   # the Mac's own desk, which adopt only reads
            home = Path(raw or str(Path.home() / "quote-board")).expanduser().resolve()
            if not (home / "published-desk.json").is_file():
                raise Refused(f"{home} has no published-desk.json: not a board home with a stamped page")
        else:
            if not raw:
                raise Refused("QUOTE_BOARD_HOME must name an empty folder for the build, e.g. /data/qb")
            home = Path(raw).expanduser().resolve()
            if home == (Path.home() / "quote-board").resolve():
                raise Refused(f"{home} is the Mac's own desk; the cloud build needs a folder of its own")
            if home.exists() and (not home.is_dir() or any(home.iterdir())):
                raise Refused(f"{home} is not empty; the run restores the board from GCS into an empty folder")
        cfg = cls(home=home, bucket=env.get("QUOTE_DESK_BUCKET", BUCKET).strip() or BUCKET,
                  state=folder(env.get("QUOTE_DESK_STATE_PREFIX", "desk/state/"), "QUOTE_DESK_STATE_PREFIX"),
                  out=folder(env.get("QUOTE_DESK_OUT_PREFIX", "desk/"), "QUOTE_DESK_OUT_PREFIX"),
                  refresh_limit=seconds(env.get("QUOTE_DESK_REFRESH_LIMIT", REFRESH_LIMIT)),
                  lock_wait=seconds(env.get("QUOTE_DESK_ADOPT_WAIT", ADOPT_WAIT)))
        if not 0 <= cfg.lock_wait <= LOCK_STALE:
            raise Refused(f"QUOTE_DESK_ADOPT_WAIT must be 0 to {LOCK_STALE} seconds")
        try:
            cfg.part_bytes = int(env.get("QUOTE_DESK_PART_BYTES", PART_BYTES))
        except ValueError:
            cfg.part_bytes = -1
        if cfg.refresh_limit < 60:
            raise Refused("QUOTE_DESK_REFRESH_LIMIT must be at least 60 seconds")
        if not PART_RANGE[0] <= cfg.part_bytes <= PART_RANGE[1]:
            raise Refused(f"QUOTE_DESK_PART_BYTES must be a number of bytes from {PART_RANGE[0]:,} to {PART_RANGE[1]:,}")
        builds, live = cfg.out + "builds/", cfg.out + "live.json"
        if builds.startswith(cfg.state) or cfg.state.startswith(builds) or live.startswith(cfg.state):
            raise Refused(f"state {cfg.state} and output {cfg.out} overlap; the state sync would delete builds")
        return cfg


# ---------------------------------------------------------------- GCS

@dataclasses.dataclass
class Obj:
    name: str
    size: int
    md5: str                 # base64, as GCS reports it
    created: dt.datetime     # this generation's creation time (GCS's clock)
    generation: int


class GcsStore:
    """The few calls the job makes on one bucket (google-cloud-storage is in the quote-core image)."""

    def __init__(self, bucket: str, client=None):
        from google.api_core import exceptions
        from google.cloud import storage
        from google.cloud.storage.retry import DEFAULT_RETRY

        self._exc, self._retry = exceptions, DEFAULT_RETRY
        self.client = client or storage.Client()
        self.bucket = self.client.bucket(bucket)

    @staticmethod
    def _obj(b) -> Obj:
        return Obj(b.name, int(b.size or 0), b.md5_hash or "", b.time_created, int(b.generation or 0))

    def list(self, prefix: str) -> list[Obj]:
        return [self._obj(b) for b in self.client.list_blobs(self.bucket, prefix=prefix, retry=self._retry)]

    def stat(self, name: str) -> Obj | None:
        b = self.bucket.get_blob(name, retry=self._retry)
        return self._obj(b) if b is not None else None

    def read(self, name: str) -> bytes | None:
        try:
            return self.bucket.blob(name).download_as_bytes(retry=self._retry)
        except self._exc.NotFound:
            return None

    def download(self, name: str, path: Path) -> None:
        self.bucket.blob(name).download_to_filename(str(path), retry=self._retry)

    def upload(self, name: str, *, path: Path | None = None, data: bytes | None = None) -> None:
        blob = self.bucket.blob(name)
        if name.endswith((".json", ".html")):
            blob.cache_control = "no-cache"
        if path is not None:
            blob.upload_from_filename(str(path), content_type=content_type(name), timeout=UPLOAD_TIMEOUT,
                                      retry=self._retry.with_timeout(UPLOAD_RETRY))
        else:
            blob.upload_from_string(data, content_type=content_type(name), retry=self._retry)

    def copy(self, src: str, dst: str) -> None:
        """A copy inside the bucket (objects.rewrite): no byte leaves GCS."""
        dest, source = self.bucket.blob(dst), self.bucket.blob(src)
        token, _, _ = dest.rewrite(source, retry=self._retry)
        while token is not None:
            token, _, _ = dest.rewrite(source, token=token, retry=self._retry)

    def delete(self, name: str, generation: int | None = None) -> None:
        try:
            self.bucket.blob(name).delete(if_generation_match=generation, retry=self._retry)
        except (self._exc.NotFound, self._exc.PreconditionFailed):
            pass

    def create(self, name: str, data: bytes, generation: int = 0) -> int | None:
        """Write `name` only while its generation is `generation` (0: only if it does not exist).
        Returns the new generation, or None when the precondition failed."""
        blob = self.bucket.blob(name)
        try:
            blob.upload_from_string(data, content_type="application/json", if_generation_match=generation)
        except self._exc.PreconditionFailed:
            return None
        return int(blob.generation)


def content_type(name: str) -> str:
    return {".jpg": "image/jpeg", ".json": "application/json", ".html": "text/html; charset=utf-8"}.get(
        Path(name).suffix, "application/octet-stream")


def md5_b64(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return base64.b64encode(h.digest()).decode()


def parallel(fn, items) -> list:
    items = list(items)
    if not items:
        return []
    with cf.ThreadPoolExecutor(max_workers=min(WORKERS, len(items))) as pool:
        return list(pool.map(fn, items))   # the first failure is raised here


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso_z(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- the lock

class Lock:
    """<state>.lock, so two runs never overlap (the scheduler fires every 20 minutes and a build can
    take longer). Created only if absent. One older than `stale` seconds is a dead run's: it is
    replaced only while it is still that same generation, so two runs cannot both take it over.
    Release deletes only our own generation."""

    def __init__(self, store, name: str, stale: float = LOCK_STALE, now=utcnow, who: str = "job"):
        self.store, self.name, self.stale, self.now, self.who = store, name, stale, now, who
        self.token = uuid.uuid4().hex
        self.generation: int | None = None
        self.took_over = False
        self.held_by: dict = {}

    def _body(self) -> bytes:
        return json.dumps({"token": self.token, "at": iso_z(self.now()), "who": self.who,
                           "run": os.environ.get("CLOUD_RUN_EXECUTION") or socket.gethostname()}).encode()

    def _holder(self) -> dict:
        try:
            return json.loads(self.store.read(self.name) or b"{}")
        except ValueError:
            return {}

    def take(self) -> bool:
        for _ in range(3):
            gen = self.store.create(self.name, self._body())
            if gen is not None:
                self.generation = gen
                return True
            cur = self.store.stat(self.name)
            if cur is None:          # released in between: try again
                continue
            holder = self._holder()
            if holder.get("token") == self.token:   # our own create landed and its retry was refused
                self.generation = cur.generation
                return True
            age = (self.now() - cur.created).total_seconds()
            if age <= self.stale:
                self.held_by = {**holder, "age_s": round(age)}
                self.held_by.pop("token", None)
                return False
            gen = self.store.create(self.name, self._body(), generation=cur.generation)
            if gen is not None:
                self.generation, self.took_over = gen, True
                return True
        return False

    def held(self) -> bool:
        """Still ours: not taken over as a dead run's (a Mac that slept through an adopt)."""
        cur = self.store.stat(self.name)
        return self.generation is not None and cur is not None and cur.generation == self.generation

    def release(self) -> None:
        if self.generation is not None:
            self.store.delete(self.name, generation=self.generation)
            self.generation = None


# ---------------------------------------------------------------- state

def state_name(rel: str) -> bool:
    """Whether a file of the board home is kept in <state> between runs."""
    parts = rel.split("/")
    if not rel or rel.startswith("/") or "\\" in rel or any(p in ("", ".", "..") for p in parts):
        return False
    if parts[0] in NOT_STATE or rel in (".lock", "morning/prep.lock"):
        return False
    return not rel.endswith((".tmp", ".part"))


def restore(store, prefix: str, home: Path, only=None, skip=()) -> list[str]:
    """Copy <prefix> into the board home: every state file, or only those named."""
    todo = []
    for o in store.list(prefix):
        rel = o.name[len(prefix):]
        if not state_name(rel) or rel in skip or (only is not None and rel not in only):
            continue
        todo.append((o.name, home / rel))
    for _, path in todo:
        path.parent.mkdir(parents=True, exist_ok=True)
    parallel(lambda job: store.download(*job), todo)
    return [str(p.relative_to(home)) for _, p in todo]


def save_state(store, prefix: str, home: Path, keep=()) -> dict:
    """Mirror the board home back to <prefix>: changed files go up, files the run removed (an expired
    carried card) are deleted there too. The lock and anything that is not a state file stay, and so
    do the files named in `keep`."""
    local = {}
    for path in sorted(home.rglob("*")):
        rel = path.relative_to(home).as_posix()
        if path.is_file() and state_name(rel):
            local[rel] = path
    remote = {o.name[len(prefix):]: o for o in store.list(prefix)}
    send = [rel for rel, p in local.items()
            if rel not in remote or remote[rel].size != p.stat().st_size or remote[rel].md5 != md5_b64(p)]
    gone = [rel for rel in remote if rel not in local and state_name(rel) and rel not in keep]
    # cloud-build.json names the build whose packs the published-* rows point into. A changed one is
    # deleted first and sent last: a state only half sent never pairs new rows with an old build's
    # packs of the same names (a top-up then builds the deck whole instead).
    last = [rel for rel in send if rel == CLOUD_BUILD]
    if last and CLOUD_BUILD in remote:
        store.delete(prefix + CLOUD_BUILD)
    parallel(lambda rel: store.upload(prefix + rel, path=local[rel]), [rel for rel in send if rel not in last])
    parallel(lambda rel: store.delete(prefix + rel), gone)
    for rel in last:
        store.upload(prefix + rel, path=local[rel])
    return {"sent": len(send), "deleted": len(gone), "files": len(local)}


CARD_FILE = re.compile(r"^carry/[A-Za-z0-9_-]+\.json$")
PHOTO_FILE = re.compile(r"^[A-Za-z0-9_-]+\.jpg$")


def load_refresh(home: Path):
    """board/refresh.py, for its rule on how long a kept card shows. It reads QUOTE_BOARD_HOME when it loads."""
    os.environ["QUOTE_BOARD_HOME"] = str(home)
    spec = importlib.util.spec_from_file_location("refresh_cloud", BOARD / "refresh.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def missing_cards(store, prefix: str, home: Path, day: str) -> dict[str, tuple[bytes, list[str]]]:
    """The kept cards of <prefix>carry/ that <home> lacks and that still show on `day`, as
    {its json file: (the json, its photo files)}. A card with a photo missing there is left out."""
    there = {o.name[len(prefix):] for o in store.list(prefix + "carry/")}
    todo = sorted(rel for rel in there if CARD_FILE.match(rel) and not (home / rel).is_file())
    if not todo:
        return {}
    alive = load_refresh(home).carry_alive
    bodies = dict(zip(todo, parallel(lambda rel: store.read(prefix + rel), todo)))
    out = {}
    for rel in todo:
        try:
            row = json.loads(bodies[rel] or b"")
            names = [im["path"] for im in row.get("images") or []]
            shows = alive(row, dt.date.fromisoformat(day))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue   # a damaged file; the next morning build in the cloud clears it
        photos = ["carry/img/" + n for n in names if isinstance(n, str) and PHOTO_FILE.match(n)]
        if shows and photos and len(photos) == len(names) and there.issuperset(photos):
            out[rel] = (bodies[rel], photos)
    return out


def pull_carry(store, prefix: str, home: Path, day: str) -> dict:
    """Copy missing_cards into the board home, each card's photos before the card itself."""
    cards = missing_cards(store, prefix, home, day)
    (home / "carry" / "img").mkdir(parents=True, exist_ok=True)
    photos = sorted({p for _, ps in cards.values() for p in ps})
    parallel(lambda rel: store.download(prefix + rel, home / rel), photos)
    for rel, (body, _) in cards.items():
        (home / rel).write_bytes(body)
    return {"cards": len(cards), "photos": len(photos)}


def seeded(store, cfg: Config) -> bool:
    """The coordinator seeds <state> once from the Mac. Never build on an empty state: that would
    publish a desk from nothing and write live.json before anyone meant it to."""
    return store.stat(cfg.state + "latest.json") is not None


# ---------------------------------------------------------------- the Mac's own code

def load_morning(home: Path, refresh_limit: int = REFRESH_LIMIT):
    """board/morning.py, pointed at this run's board home. It reads QUOTE_BOARD_HOME when it loads."""
    os.environ["QUOTE_BOARD_HOME"] = str(home)
    spec = importlib.util.spec_from_file_location("morning_cloud", BOARD / "morning.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.PY = Path(sys.executable)          # the image has no .venv: its one Python runs refresh.py
    m.REFRESH_LIMIT = refresh_limit
    m.adopt_cloud = lambda *a, **k: None   # `morning stamp` adopts the Mac's page; the cloud's never does
    m.pull_cloud = lambda *a, **k: None    # ...and its own carry/ is already here (restore)
    return m


def decide(m, latest: dict) -> tuple[str | None, str]:
    """`morning check`, as (kind, why): kind is "morning", "topup" or None (nothing to build)."""
    if m.published_today():
        if m.topup_due(latest):
            return "topup", (f"today's deck was rebuilt after the {m.published_state().get('at') or 'morning'} build "
                             f"({latest.get('cards')} cards, built {latest.get('built_at')})")
        return None, "nothing new: today's desk is built and the deck has not changed since"
    if latest.get("date") != m.today():
        return None, f"deck not ready: latest is {latest.get('date')}, built {latest.get('built_at')}"
    return "morning", f"today's deck is out ({latest.get('cards')} cards, built {latest.get('built_at')})"


def log(*args) -> None:
    print(*args, file=sys.stderr, flush=True)


def prep(m, runner=None) -> tuple[int, str]:
    """morning prep, as the Mac runs it. What it prints for the Mac's publish goes to a string;
    what refresh.py prints goes to the job's log."""
    real = runner or subprocess.run

    def run(cmd, **kw):
        r = real(cmd, **kw)
        for text in (getattr(r, "stdout", ""), getattr(r, "stderr", "")):
            if text:
                log(text.rstrip()[-8000:])
        return r

    out = io.StringIO()
    m.subprocess = types.SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired)
    try:
        with contextlib.redirect_stdout(out):
            rc = m.cmd_prep()
    finally:
        m.subprocess = subprocess
    return rc, out.getvalue()


def stamp(m) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = m.cmd_stamp()
    if rc:
        raise BuildFailed("morning stamp refused: " + out.getvalue().strip())
    return out.getvalue().strip()


PAGE_FIELDS = ("build_id", "date", "fingerprint", "built_at", "made_at")   # build_desk.BUILD_FIELDS


def write_page_build(home: Path, build: dict) -> None:
    """HOME/build.json: the build being made, which build_desk.py embeds as the page's BUILD
    (build_desk.build_info, docs/cloud-desk.md). A Mac build has none."""
    (home / "build.json").write_text(json.dumps({k: build.get(k) for k in PAGE_FIELDS}))


def rebuild_page(home: Path, runner=None) -> None:
    (runner or subprocess.run)([sys.executable, str(BOARD / "build_desk.py")], check=True, capture_output=True,
                               text=True, env={**os.environ, "QUOTE_BOARD_HOME": str(home)}, timeout=300)


# ---------------------------------------------------------------- the build

def slice_parts(rows: list[dict], limit: int = PART_BYTES) -> list[bytes]:
    """desk-data.json's rows, in order, as JSON arrays of at most `limit` bytes each."""
    parts, cur, size = [], [], 2
    for r in rows:
        b = json.dumps(r, separators=(",", ":"), ensure_ascii=True).encode()
        if len(b) + 2 > limit:
            raise BuildFailed(f"card #{r.get('n')} alone is {len(b)} bytes, over the {limit}-byte part limit")
        if cur and size + 1 + len(b) > limit:
            parts.append(b"[" + b",".join(cur) + b"]")
            cur, size = [], 2
        size += len(b) + (1 if cur else 0)
        cur.append(b)
    parts.append(b"[" + b",".join(cur) + b"]")   # an empty desk is one empty part
    return parts


def restore_page(store, cfg: Config, home: Path, today: str) -> dict | None:
    """Before a top-up: put the photo packs of the build the state was stamped with back in pub/img,
    where the Mac keeps them between runs. refresh.py --topup counts them and the plan lists them.
    None when no cloud build holds them (a state seeded from the Mac), so the top-up cannot be made."""
    try:
        base = json.loads((home / CLOUD_BUILD).read_text())
        names = json.loads((home / "published-manifest.json").read_text())
    except (OSError, ValueError):
        return None
    if base.get("date") != today or base.get("out") != cfg.out or not BUILD_ID.match(str(base.get("build_id"))):
        return None
    root = f"{cfg.out}builds/{base['build_id']}/img/"
    have = {o.name[len(root):]: o for o in store.list(root)}
    want = [n.split("/", 1)[-1] for n in names]
    if any(n not in have for n in want):
        return None
    (home / "pub" / "img").mkdir(parents=True, exist_ok=True)
    parallel(lambda n: store.download(root + n, home / "pub" / "img" / n), want)
    return {"build_id": base["build_id"], "md5": {n: have[n].md5 for n in want}}


def build_record(build_id: str, made: dt.datetime, rows: list[dict], latest: dict, deck_date: str,
                 status: dict, packs: list[dict], parts: int) -> dict:
    """build.json and live.json (docs/cloud-desk.md), for a cloud build or an adopted Mac page."""
    topping = bool(status.get("topup"))
    return {
        "build_id": build_id, "date": latest.get("date"), "deck_date": deck_date,
        "fingerprint": latest.get("fingerprint", ""), "built_at": latest.get("built_at", ""),
        "made_at": iso_z(made), "kind": "topup" if topping else "morning",
        "since": status.get("since") if topping else None,
        "new": list(status.get("new") or []) if topping else [],
        "cards": len(rows), "youtube": sum(1 for x in rows if "youtube" in x.get("vod", "")),
        "parts": parts, "packs": packs,
    }


def read_deck_date(home: Path) -> str:
    try:
        return (home / "deck_date.txt").read_text().strip()
    except OSError:
        return ""


def make_build(home: Path, build_id: str, made: dt.datetime, status: dict,
               part_bytes: int = PART_BYTES) -> tuple[dict, list[bytes]]:
    rows = json.loads((home / "desk-data.json").read_text())
    deck = json.loads((home / "latest.json").read_text())
    names = json.loads((home / "manifest.json").read_text())   # plan(): every file in pub/img
    parts = slice_parts(rows, part_bytes)
    packs = [{"name": n.split("/", 1)[-1], "bytes": (home / "pub" / n).stat().st_size} for n in names]
    return build_record(build_id, made, rows, deck, read_deck_date(home), status, packs, len(parts)), parts


def pointed_at(rows: list[dict]) -> set[str]:
    """Every file the rows' photos point at (images[].path, "img/<name>")."""
    return {str(im["path"]) for r in rows for im in r.get("images") or []
            if isinstance(im, dict) and im.get("path")}


def live_build(store, cfg: Config) -> str | None:
    """The build <out>live.json names, or None. A live.json nobody can read never stops a build."""
    try:
        live = json.loads(store.read(cfg.out + "live.json") or b"{}")
    except ValueError:
        return None
    bid = live.get("build_id") if isinstance(live, dict) else None
    return bid if isinstance(bid, str) and BUILD_ID.match(bid) else None


def builds_of(store, cfg: Config, date: str) -> list[str]:
    """This day's build folders, newest first, one that never went live included: an adopt the network
    cut short left photo packs there that the next one need not send again."""
    root = f"{cfg.out}builds/"
    ids = {o.name[len(root):].split("/", 1)[0] for o in store.list(root + date.replace("-", "") + "-")}
    return sorted((b for b in ids if BUILD_ID.match(b)), reverse=True)


def img_listing(store, cfg: Config, build_id: str) -> dict[str, Obj]:
    root = f"{cfg.out}builds/{build_id}/img/"
    return {o.name[len(root):]: o for o in store.list(root)}


def send_build(store, cfg: Config, home: Path, build: dict, parts: list[bytes], rows: list[dict],
               sources=(), by_name: bool = False) -> dict:
    """<out>builds/<id>/ in full: img/<packs>, cards-<i>.json, quote-desk.html, build.json. Not live.json.

    A pack is sent only when no build has its bytes: one the build folder already holds is left, and
    one a source build holds (the build the state was stamped with, the live build) is copied inside
    the bucket (objects.rewrite). With by_name (the cloud's own runs), a pack the rows point at that
    is not on this disk at all (a top-up's morning cards keep pointing at the morning's packs) is
    copied from the first source that has the name, and the first source is the build the rows were
    stamped with. Then every images[].path, and every pack the build lists, must be in the build
    folder, or BuildFailed: live.json and the state stay as they were."""
    bid = build["build_id"]
    root = f"{cfg.out}builds/{bid}/"
    srcs = [b for b in dict.fromkeys(sources) if isinstance(b, str) and BUILD_ID.match(b) and b != bid]
    have = {b: img_listing(store, cfg, b) for b in srcs}
    target = img_listing(store, cfg, bid)
    sent, copied, kept, done = [], [], [], set()

    def pack(p):
        if p["name"] in done:
            return
        send_pack(p)
        done.add(p["name"])

    def send_pack(p):
        name, path = p["name"], home / "pub" / "img" / p["name"]
        md5 = md5_b64(path)
        if name in target and target[name].md5 == md5:
            kept.append(name)
            return
        for b in srcs:
            hit = have[b].get(name)
            if hit is not None and hit.md5 == md5:
                store.copy(hit.name, root + "img/" + name)
                copied.append(name)
                return
        store.upload(root + "img/" + name, path=path)
        sent.append(p)

    for round_ in range(1, PACK_TRIES + 1):
        try:
            parallel(pack, build["packs"])
            break
        except Exception as exc:  # noqa: BLE001 - the other packs of this round are in
            if round_ == PACK_TRIES:
                raise
            log(f"{len(build['packs']) - len(done)} photo pack(s) not sent in round {round_} "
                f"({type(exc).__name__}: {exc})"[:400])
    brought = []
    if by_name:
        listed = {p["name"] for p in build["packs"]}
        for path in sorted(pointed_at(rows)):
            name = path[4:] if path.startswith("img/") else ""
            if not name or name in listed or "/" in name:
                continue
            for b in srcs:
                hit = have[b].get(name)
                if hit is not None:
                    store.copy(hit.name, root + "img/" + name)
                    build["packs"].append({"name": name, "bytes": hit.size})
                    listed.add(name)
                    brought.append(name)
                    break
    present = {"img/" + n for n in img_listing(store, cfg, bid)}
    lost = sorted((pointed_at(rows) | {"img/" + p["name"] for p in build["packs"]}) - present)
    if lost:
        raise BuildFailed(f"{len(lost)} photo file(s) the cards point at are not in build {bid}: "
                          + ", ".join(lost[:8]) + "; live.json was left as it was")
    build["packs"].sort(key=lambda p: p["name"])
    parallel(lambda ip: store.upload(f"{root}cards-{ip[0]}.json", data=ip[1]), list(enumerate(parts)))
    page = home / "pub" / "quote-desk.html"
    store.upload(root + "quote-desk.html", path=page)
    store.upload(root + "build.json", data=json.dumps(build, separators=(",", ":")).encode())
    return {"copied": len(copied) + len(brought), "sent": len(sent), "kept": len(kept), "brought_in": brought,
            "bytes_sent": sum(p["bytes"] for p in sent) + sum(len(x) for x in parts) + page.stat().st_size,
            "bytes": sum(p["bytes"] for p in build["packs"]) + sum(len(x) for x in parts)}


def go_live(store, cfg: Config, build: dict) -> None:
    """<out>live.json: the build's build.json object, and always the last write of a build."""
    store.upload(cfg.out + "live.json", data=json.dumps(build, separators=(",", ":")).encode())


def prune(store, cfg: Config, keep: set, now: dt.datetime) -> list[str]:
    """Delete builds whose newest file is older than keep_days. Never one named in `keep` (the live
    build, the one the state points at), never anything that is not a build folder."""
    root = f"{cfg.out}builds/"
    groups: dict[str, list[Obj]] = {}
    for o in store.list(root):
        groups.setdefault(o.name[len(root):].split("/", 1)[0], []).append(o)
    cutoff = now - dt.timedelta(days=cfg.keep_days)
    gone = []
    for bid, objs in sorted(groups.items()):
        if bid in keep or not BUILD_ID.match(bid) or max(o.created for o in objs) >= cutoff:
            continue
        parallel(lambda o: store.delete(o.name), objs)
        gone.append(bid)
    return gone


class Clock:
    def __init__(self):
        self.start, self.spent = time.monotonic(), {}

    @contextlib.contextmanager
    def __call__(self, what: str):
        t = time.monotonic()
        try:
            yield
        finally:
            self.spent[what] = round(self.spent.get(what, 0) + time.monotonic() - t, 1)

    def total(self) -> dict:
        return {**self.spent, "total": round(time.monotonic() - self.start, 1)}


def run(cfg: Config, store, summary: dict, clock: Clock, m=None, now=utcnow, runner=None) -> int:
    home = cfg.home
    home.mkdir(parents=True, exist_ok=True)
    m = m or load_morning(home, cfg.refresh_limit)
    with clock("restore"):
        first = restore(store, cfg.state, home, only=DECIDE)
    with clock("decide"):
        try:
            latest = m.latest_deck()
        except Exception as exc:  # noqa: BLE001 - as `morning check`: the next run tries again
            summary.update(result="deck not reachable", why=f"{type(exc).__name__}: {exc}"[:300])
            return 0
        kind, why = decide(m, latest)
    summary["why"] = why
    if kind is None:
        summary["result"] = "not ready" if why.startswith("deck not ready") else "nothing new"
        return 0
    with clock("restore"):
        restore(store, cfg.state, home, skip=set(first))
        base = restore_page(store, cfg, home, m.today()) if kind == "topup" else None
    if kind == "topup" and base is None:
        # The state came from the Mac, whose photo packs are not in GCS: a top-up has nothing to add
        # its cards to, so today's deck is built whole, as a morning build would.
        (home / "published-date.txt").unlink(missing_ok=True)
        summary["rebuilt"] = "no cloud build holds the page's photos, so the whole deck was built"
    made = now()
    build_id = f"{str(latest.get('date', '')).replace('-', '')}-{made.astimezone(dt.timezone.utc):%H%M%S}"
    if not BUILD_ID.match(build_id):
        raise BuildFailed(f"latest.json date {latest.get('date')!r} makes no build id")
    write_page_build(home, {"build_id": build_id, "date": latest.get("date"), "fingerprint": latest.get("fingerprint", ""),
                            "built_at": latest.get("built_at", ""), "made_at": iso_z(made)})
    with clock("build"):
        m.save_status(state="cloud")
        _, said = prep(m, runner)
    st = m.load_status()
    if st.get("state") == "stop":        # a top-up with nothing new: the fingerprint is marked seen
        with clock("save"):
            summary["state"] = save_state(store, cfg.state, home)
        summary.update(result="nothing new", why=st.get("line", "")[:300])
        return 0
    if st.get("state") in ("not_ready", "cloud"):
        summary.update(result="nothing new" if st.get("state") == "cloud" else "not ready",
                       why=" ".join(said.split())[:300])
        return 0
    if st.get("state") != "ready":
        raise BuildFailed(str(st.get("error") or said)[-1500:])
    build, parts = make_build(home, build_id, made, st, cfg.part_bytes)
    if any(build[k] != latest.get(k, "") for k in ("date", "fingerprint", "built_at")):
        # refresh.py fetched a newer deck than the check saw: the page names the deck it was built from.
        write_page_build(home, build)
        rebuild_page(home, runner)
    summary.update(kind=build["kind"], build_id=build_id, date=build["date"], cards=build["cards"],
                   youtube=build["youtube"], parts=build["parts"], new=len(build["new"]), since=build["since"],
                   fingerprint=build["fingerprint"][-12:])
    rows = json.loads((home / "desk-data.json").read_text())
    with clock("publish"):
        summary["sent"] = send_build(store, cfg, home, build, parts, rows,
                                     sources=((base or {}).get("build_id"), live_build(store, cfg)), by_name=True)
        go_live(store, cfg, build)
    summary.update(live=True, packs=len(build["packs"]))
    if summary["sent"]["brought_in"]:
        # The stamp's published-manifest.json is every pack of this build, the ones copied in too.
        names = set(json.loads((home / "manifest.json").read_text()))
        names |= {"img/" + n for n in summary["sent"]["brought_in"]}
        (home / "manifest.json").write_text(json.dumps(sorted(names)))
    with clock("save"):
        summary["stamp"] = stamp(m)
        (home / "build.json").unlink(missing_ok=True)
        (home / CLOUD_BUILD).write_text(json.dumps({k: build[k] for k in ("build_id", "date", "fingerprint",
                                                                           "made_at", "kind")} | {"out": cfg.out}))
        summary["state"] = save_state(store, cfg.state, home)
    with clock("prune"):
        keep = {build_id, live_build(store, cfg), (base or {}).get("build_id")} - {None}
        summary["pruned"] = prune(store, cfg, keep, now())
    summary["result"] = "built"
    return 0


# ---------------------------------------------------------------- adopt: the Mac's page becomes the cloud's build

def london_today() -> str:
    return dt.datetime.now(ZoneInfo("Europe/London")).date().isoformat()


def read_json(path: Path, kind=dict):
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, kind) else None


def snapshot(home: Path, dest: Path, today: str) -> dict:
    """Copy what adopt sends out of the Mac's board home into `dest`; the home is only read. A prep
    holds morning/prep.lock while it runs and rewrites photo packs in place, so the copy is made
    under a shared hold of that lock, and not at all while a prep runs."""
    fd = None
    lockfile = home / "morning" / "prep.lock"
    if lockfile.is_file():
        fd = os.open(lockfile, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise Skip("a prep is running on the Mac; the stamp after it adopts its page") from None
    try:
        return _snapshot(home, dest, today)
    finally:
        if fd is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def _snapshot(home: Path, dest: Path, today: str) -> dict:
    def copy(rel: str, to: str | None = None) -> None:
        out = dest / (to or rel)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(home / rel, out)

    page_ns = (home / "published-desk.json").stat().st_mtime_ns   # stamp and names rewrite it
    for rel in ADOPT_FILES + ("published-desk.json", "published-manifest.json"):
        if (home / rel).is_file():
            copy(rel)
    # Everything adopt decides on is read from the copy it sends.
    marker = dest / "published-date.txt"
    stamped = marker.read_text().strip() if marker.is_file() else ""
    pub = read_json(dest / "published-state.json") or {}
    if stamped != today or pub.get("date") != today:
        raise Skip(f"today's page ({today}) is not stamped on the Mac")
    latest = read_json(dest / "latest.json") or {}
    shown = {pub.get("fingerprint")} | set(pub.get("seen") or [])
    if latest.get("date") != today or not latest.get("fingerprint") or latest["fingerprint"] not in shown:
        raise Skip("the Mac's latest.json is a deck its stamped page does not show")
    rows = read_json(dest / "published-desk.json", list)
    listed = read_json(dest / "published-manifest.json", list)
    if rows is None or listed is None:
        raise BuildFailed("the Mac's published-desk.json or published-manifest.json cannot be read")
    packs = set()
    for path in [str(x) for x in listed] + sorted(pointed_at(rows)):
        name = path[4:] if path.startswith("img/") else ""
        if not name or "/" in name or name.startswith("."):
            raise BuildFailed(f"photo path {path!r} is not img/<file>")
        packs.add(name)
    lacking = [n for n in sorted(packs) if not (home / "pub" / "img" / n).is_file()]
    if lacking:
        raise BuildFailed(f"the Mac's pub/img lacks {len(lacking)} photo pack(s) its page points at: "
                          + ", ".join(lacking[:8]))
    if not (home / "pub" / "quote-desk.html").is_file():
        raise BuildFailed("the Mac has no pub/quote-desk.html")
    for tree in ADOPT_TREES:
        for path in sorted((home / tree).rglob("*")) if (home / tree).is_dir() else []:
            rel = path.relative_to(home).as_posix()
            if path.is_file() and state_name(rel):
                copy(rel)
    # The state's rows and manifests are the stamped page, whatever desk-data.json and manifest.json
    # hold now; the manifests list exactly the build's packs, which a top-up restores.
    copy("published-desk.json", "desk-data.json")
    manifest = json.dumps(["img/" + n for n in sorted(packs)])
    (dest / "published-manifest.json").write_text(manifest)
    (dest / "manifest.json").write_text(manifest)
    copy("pub/quote-desk.html")
    for name in sorted(packs):
        copy(f"pub/img/{name}")
    return {"rows": rows, "latest": latest, "status": read_json(dest / "morning" / "status.json") or {},
            "packs": sorted(packs), "page_ns": page_ns}


def gcloud_client(project: str = GCP_PROJECT):
    """A storage client on the Mac, signed in as the gcloud CLI is (the job uses its service account).
    The token is never printed."""
    from google.cloud import storage
    from google.oauth2.credentials import Credentials

    r = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True, timeout=60)
    token = r.stdout.strip()
    if r.returncode or not token:
        raise RuntimeError("gcloud auth print-access-token failed: " + (r.stderr or "").strip()[-300:])
    return storage.Client(project=project, credentials=Credentials(token))


def adopt_run(cfg: Config, make_store, summary: dict, clock: Clock, *, now, today: str, sleep,
              if_seeded: bool) -> int:
    with tempfile.TemporaryDirectory(prefix="quote-desk-adopt-") as tmp:
        snap = Path(tmp)
        with clock("snapshot"):
            info = snapshot(cfg.home, snap, today)
        store = make_store()
        if if_seeded and not seeded(store, cfg):
            raise Skip(f"the cloud desk has no state yet (gs://{cfg.bucket}/{cfg.state}); "
                       "its first adopt is run by hand")
        lock = Lock(store, cfg.state + ".lock", cfg.lock_stale, now=now, who="adopt")
        waited = 0
        with clock("lock"):
            while not lock.take():
                if waited >= cfg.lock_wait:
                    summary.update(result="busy", held_by=lock.held_by,
                                   why=f"a cloud run still held the lock after {waited}s")
                    return 1
                sleep(ADOPT_POLL)
                waited += ADOPT_POLL
        summary["lock"] = ("taken over from a dead run" if lock.took_over else "taken") + \
            (f" after {waited}s" if waited else "")
        try:
            return adopt_locked(cfg, store, summary, clock, snap, info, lock, now)
        finally:
            lock.release()


def adopt_locked(cfg: Config, store, summary: dict, clock: Clock, snap: Path, info: dict, lock: Lock, now) -> int:
    latest, rows = info["latest"], info["rows"]
    date = latest["date"]
    prev = {}
    with contextlib.suppress(ValueError):
        prev = json.loads(store.read(cfg.state + CLOUD_BUILD) or b"{}")
    prev = prev if isinstance(prev, dict) else {}
    live_id = live_build(store, cfg)
    try:
        page_seen = int(prev.get("mac_page_ns") or 0)
    except (TypeError, ValueError):
        page_seen = 0
    if prev.get("date") == date and page_seen >= info["page_ns"] and live_id == prev.get("build_id"):
        summary["build_id"] = live_id
        raise Skip(f"this page is already the cloud's live build {live_id}")
    live = {}
    with contextlib.suppress(ValueError):
        live = json.loads(store.read(cfg.out + "live.json") or b"{}")
    if isinstance(live, dict) and str(live.get("date") or "") > date:
        raise Skip(f"the cloud desk is on {live['date']}, a later day than this page ({date})")
    made = now()
    build_id = f"{date.replace('-', '')}-{made.astimezone(dt.timezone.utc):%H%M%S}"
    if not BUILD_ID.match(build_id):
        raise BuildFailed(f"latest.json date {date!r} makes no build id")
    status = info["status"]
    status = status if status.get("date") == date and status.get("state") == "ready" else {}   # as stamped
    parts = slice_parts(rows, cfg.part_bytes)
    packs = [{"name": n, "bytes": (snap / "pub" / "img" / n).stat().st_size} for n in info["packs"]]
    build = build_record(build_id, made, rows, latest, read_deck_date(snap), status, packs, len(parts))
    summary.update(build_id=build_id, kind=build["kind"], date=date, cards=build["cards"], youtube=build["youtube"],
                   parts=build["parts"], packs=len(packs), fingerprint=build["fingerprint"][-12:])
    with clock("publish"):
        summary["sent"] = send_build(store, cfg, snap, build, parts, rows,
                                     sources=(live_id, prev.get("build_id"), *builds_of(store, cfg, date)[:4]))
    (snap / CLOUD_BUILD).write_text(json.dumps(
        {k: build[k] for k in ("build_id", "date", "fingerprint", "made_at", "kind")}
        | {"out": cfg.out, "adopted": True, "mac_page_ns": info["page_ns"]}))
    if not lock.held():
        raise BuildFailed("the lock was taken over while the build was sent; the state and live.json were left")
    with clock("save"):
        # A card the cloud kept and the Mac never saw (its pull failed, or a top-up ran since) stays.
        waiting = missing_cards(store, cfg.state, snap, date)
        summary["state"] = save_state(store, cfg.state, snap,
                                      keep={f for rel, (_, photos) in waiting.items() for f in (rel, *photos)})
        summary["state"]["kept"] = len(waiting)
    if not lock.held():
        raise BuildFailed("the lock was taken over while the state was sent; live.json was left")
    go_live(store, cfg, build)
    summary.update(result="adopted", live=True)
    return 0


def emit(summary: dict, env=None) -> None:
    line = json.dumps(summary, separators=(",", ":"), default=str)
    print(line, flush=True)
    path = (os.environ if env is None else env).get("QUOTE_DESK_ADOPT_LOG", "").strip()
    if path:   # `morning stamp` and `morning names` read the result here when adopt outlives them
        with contextlib.suppress(OSError), open(path, "a") as f:
            f.write(f"{iso_z(utcnow())} {line}\n")


def adopt_main(args, *, store=None, env=None, now=utcnow, today=None, sleep=time.sleep) -> int:
    clock = Clock()
    summary: dict = {"mode": "adopt", "result": ""}
    try:
        if set(args) - {"--if-seeded"}:
            raise Refused("usage: cloud_desk.py adopt [--if-seeded]")
        cfg = Config.from_env(env, adopt=True)
    except Refused as exc:
        emit({"mode": "adopt", "result": "refused", "error": str(exc)}, env)
        return 2
    summary.update(home=str(cfg.home), state_prefix=cfg.state, out_prefix=cfg.out)
    rc = 0
    try:
        rc = adopt_run(cfg, lambda: store or GcsStore(cfg.bucket, client=gcloud_client()), summary, clock,
                       now=now, today=(today or london_today)(), sleep=sleep, if_seeded="--if-seeded" in args)
    except Skip as exc:
        summary.update(result="skipped", why=str(exc))
    except Exception as exc:  # noqa: BLE001 - reported in the one line
        log(traceback.format_exc())
        summary.update(result="failed", error=f"{type(exc).__name__}: {exc}"[-1500:])
        rc = 1
    summary["seconds"] = clock.total()
    emit(summary, env)
    return rc


def pull_main(*, store=None, env=None, today=None) -> int:
    """`morning prep` runs this before it builds, best effort; it takes no lock and writes only to the Mac.
    A card the cloud is still saving has a photo missing, so it is left for the next time."""
    clock = Clock()
    summary: dict = {"mode": "pull", "result": ""}
    rc = 0
    try:
        cfg = Config.from_env(env, adopt=True)
        with clock("pull"):
            got = pull_carry(store or GcsStore(cfg.bucket, client=gcloud_client()), cfg.state, cfg.home,
                             (today or london_today)())
        summary.update(result="pulled", **got)
    except Refused as exc:
        summary.update(result="refused", error=str(exc))
        rc = 2
    except Exception as exc:  # noqa: BLE001 - reported in the one line
        log(traceback.format_exc())
        summary.update(result="failed", error=f"{type(exc).__name__}: {exc}"[-1500:])
        rc = 1
    summary["seconds"] = clock.total()
    print(json.dumps(summary, separators=(",", ":"), default=str), flush=True)
    return rc


def main(argv=None, *, store=None, env=None, now=utcnow, runner=None, m=None, **adopt_kw) -> int:
    argv = list(argv or [])
    if argv[:1] == ["adopt"]:
        return adopt_main(argv[1:], store=store, env=env, now=now, **adopt_kw)
    if argv == ["pull"]:
        return pull_main(store=store, env=env, **adopt_kw)
    if argv:
        print(json.dumps({"result": "refused", "error": "usage: cloud_desk.py [adopt [--if-seeded] | pull]"}))
        return 2
    clock = Clock()
    summary: dict = {"result": ""}
    try:
        cfg = Config.from_env(env)
    except Refused as exc:
        print(json.dumps({"result": "refused", "error": str(exc)}))
        return 2
    if env is None:   # what refresh.py inherits
        os.environ.setdefault("QUOTE_BOARD_VODCHECK_SECONDS", "0")   # no whisper.cpp in the image
        os.environ.pop("QUOTE_DESK_ALL_TABS", None)                  # static desks stay off, as on the Mac
    summary.update(state_prefix=cfg.state, out_prefix=cfg.out)
    rc = 0
    try:
        store = store or GcsStore(cfg.bucket)
        if not seeded(store, cfg):
            summary.update(result="not seeded", why=f"gs://{cfg.bucket}/{cfg.state} has no latest.json")
            rc = 2
        else:
            lock = Lock(store, cfg.state + ".lock", cfg.lock_stale, now=now)
            with clock("lock"):
                took = lock.take()
            if not took:
                summary.update(result="busy", held_by=lock.held_by)
            else:
                summary["lock"] = "taken over from a dead run" if lock.took_over else "taken"
                try:
                    rc = run(cfg, store, summary, clock, m=m, now=now, runner=runner)
                finally:
                    lock.release()
    except Exception as exc:  # noqa: BLE001 - reported in the one line, and the run fails
        log(traceback.format_exc())
        summary.update(result="failed", error=f"{type(exc).__name__}: {exc}"[-1500:])
        rc = 1
    summary["seconds"] = clock.total()
    print(json.dumps(summary, separators=(",", ":"), default=str), flush=True)
    return rc


def _stop(signum, frame):   # SIGTERM (Cloud Run's cancel, a Mac shutting down): finally blocks free the lock
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _stop)
    raise SystemExit(main(sys.argv[1:]))
