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
"""
from __future__ import annotations

import base64
import concurrent.futures as cf
import contextlib
import dataclasses
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
import re
import socket
import subprocess
import sys
import time
import traceback
import types
import uuid
from pathlib import Path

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
BUILD_ID = re.compile(r"^\d{8}-\d{6}$")
PREFIX = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*/$")
# docs/cloud-desk.md: the state holds everything refresh.py and morning.py keep in the board home
# except deck.html, pub/ and transcripts/, which are big and rebuilt every run. build.json is this
# job's note to build_desk.py about the build it is making, and never outlives the run.
NOT_STATE = {"deck.html", "pub", "transcripts", "build.json"}
# What `morning check` reads: restored first, so a run with nothing to do ends in seconds.
DECIDE = ("published-date.txt", "published-state.json", "latest.json", "morning/status.json")
CLOUD_BUILD = "cloud-build.json"   # in the state: the build its published-* files describe


class Refused(Exception):
    """The run must not start (unsafe settings); nothing was read or written."""


class BuildFailed(Exception):
    pass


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

    @classmethod
    def from_env(cls, env=None) -> "Config":
        env = os.environ if env is None else env
        raw = env.get("QUOTE_BOARD_HOME", "").strip()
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
                  refresh_limit=seconds(env.get("QUOTE_DESK_REFRESH_LIMIT", REFRESH_LIMIT)))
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
            blob.upload_from_filename(str(path), content_type=content_type(name), retry=self._retry)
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

    def __init__(self, store, name: str, stale: float = LOCK_STALE, now=utcnow):
        self.store, self.name, self.stale, self.now = store, name, stale, now
        self.token = uuid.uuid4().hex
        self.generation: int | None = None
        self.took_over = False
        self.held_by: dict = {}

    def _body(self) -> bytes:
        return json.dumps({"token": self.token, "at": iso_z(self.now()),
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


def save_state(store, prefix: str, home: Path) -> dict:
    """Mirror the board home back to <prefix>: changed files go up, files the run removed (an expired
    carried card) are deleted there too. The lock and anything that is not a state file stay."""
    local = {}
    for path in sorted(home.rglob("*")):
        rel = path.relative_to(home).as_posix()
        if path.is_file() and state_name(rel):
            local[rel] = path
    remote = {o.name[len(prefix):]: o for o in store.list(prefix)}
    send = [rel for rel, p in local.items()
            if rel not in remote or remote[rel].size != p.stat().st_size or remote[rel].md5 != md5_b64(p)]
    gone = [rel for rel in remote if rel not in local and state_name(rel)]
    parallel(lambda rel: store.upload(prefix + rel, path=local[rel]), send)
    parallel(lambda rel: store.delete(prefix + rel), gone)
    return {"sent": len(send), "deleted": len(gone), "files": len(local)}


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


def make_build(home: Path, build_id: str, made: dt.datetime, status: dict,
               part_bytes: int = PART_BYTES) -> tuple[dict, list[bytes]]:
    rows = json.loads((home / "desk-data.json").read_text())
    deck = json.loads((home / "latest.json").read_text())
    names = json.loads((home / "manifest.json").read_text())   # plan(): every file in pub/img
    topping = bool(status.get("topup"))
    parts = slice_parts(rows, part_bytes)
    try:
        deck_date = (home / "deck_date.txt").read_text().strip()
    except OSError:
        deck_date = ""
    build = {
        "build_id": build_id, "date": deck.get("date"), "deck_date": deck_date,
        "fingerprint": deck.get("fingerprint", ""), "built_at": deck.get("built_at", ""),
        "made_at": iso_z(made), "kind": "topup" if topping else "morning",
        "since": status.get("since") if topping else None,
        "new": list(status.get("new") or []) if topping else [],
        "cards": len(rows), "youtube": sum(1 for x in rows if "youtube" in x.get("vod", "")),
        "parts": len(parts),
        "packs": [{"name": n.split("/", 1)[-1], "bytes": (home / "pub" / n).stat().st_size} for n in names],
    }
    return build, parts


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


def publish(store, cfg: Config, home: Path, build: dict, parts: list[bytes], base: dict | None,
            rows: list[dict]) -> dict:
    """<out>builds/<id>/ in full, then <out>live.json LAST: a reader never sees live.json name a build
    that is still arriving, or a card whose photos are not in its build.

    A top-up's packs that are already in the build it tops up are copied inside the bucket instead
    of sent again. A pack the rows point at that is not on this disk at all (a top-up's morning
    cards keep pointing at the morning's packs) is copied in from the live build or the build the
    state was stamped with. Then every images[].path must be in the build, or live.json stays as it was."""
    root = f"{cfg.out}builds/{build['build_id']}/"
    copied = []

    def pack(p):
        name, path = p["name"], home / "pub" / "img" / p["name"]
        if base and base["md5"].get(name) and base["md5"][name] == md5_b64(path):
            store.copy(f"{cfg.out}builds/{base['build_id']}/img/{name}", root + "img/" + name)
            copied.append(name)
        else:
            store.upload(root + "img/" + name, path=path)

    parallel(pack, build["packs"])
    want = pointed_at(rows)
    have = {p["name"] for p in build["packs"]}
    sources = [b for b in dict.fromkeys((live_build(store, cfg), (base or {}).get("build_id")))
               if b and BUILD_ID.match(str(b)) and b != build["build_id"]]
    brought = []
    for path in sorted(want):
        name = path[4:] if path.startswith("img/") else ""
        if not name or name in have or "/" in name:
            continue
        for src in sources:
            hit = store.stat(f"{cfg.out}builds/{src}/img/{name}")
            if hit is not None:
                store.copy(hit.name, root + "img/" + name)
                build["packs"].append({"name": name, "bytes": hit.size})
                have.add(name)
                brought.append(name)
                break
    present = {"img/" + o.name[len(root) + 4:] for o in store.list(root + "img/")}
    lost = sorted(want - present)
    if lost:
        raise BuildFailed(f"{len(lost)} photo file(s) the cards point at are not in build {build['build_id']}: "
                          + ", ".join(lost[:8]) + "; live.json was left as it was")
    build["packs"].sort(key=lambda p: p["name"])
    parallel(lambda ip: store.upload(f"{root}cards-{ip[0]}.json", data=ip[1]), list(enumerate(parts)))
    store.upload(root + "quote-desk.html", path=home / "pub" / "quote-desk.html")
    body = json.dumps(build, separators=(",", ":")).encode()
    store.upload(root + "build.json", data=body)
    store.upload(cfg.out + "live.json", data=body)
    return {"copied": len(copied) + len(brought), "sent": len(build["packs"]) - len(copied) - len(brought),
            "brought_in": brought, "bytes": sum(p["bytes"] for p in build["packs"]) + sum(len(x) for x in parts)}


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
        summary["sent"] = publish(store, cfg, home, build, parts, base, rows)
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


def main(argv=None, *, store=None, env=None, now=utcnow, runner=None, m=None) -> int:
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


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
