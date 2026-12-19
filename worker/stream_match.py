"""Credit a stream compilation's lines to the streamer whose own VOD holds the same words.

George, 18-19 Dec 2026: the desk was missing about 90% of its YouTube minutes. Most of them were
compilations ("34 Minutes of Unbelievable Moments from SEN vs G2", "Valorant Streamers React To
...") refused because their titles name the players being watched, not the voices. But those
compilations are cut from the Twitch broadcasts of streamers whose VODs this desk already
transcribes, and the words are the evidence:

  * a run of words found in ONE streamer's own VOD, at one place, came off that streamer's
    broadcast. That is the evidence every Twitch card stands on: the channel is the streamer's.
  * words found in two streamers' VODs are a shared room or a broadcast both were watching
    (casters, an interview on screen). They credit nobody.
  * words found in a transcript of another video (a YouTube interview, an org broadcast) are that
    video playing on stream. They credit nobody either.

Nothing here listens to a voice. A line is credited only when the text of the compilation and
the text of one streamer's VOD agree, run after run, at a steady offset.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

N = 8                 # words per run
MIN_DISTINCT = 5      # a run of "let's go let's go" proves nothing
MIN_HITS = 3          # runs that must agree before a stretch is credited
MIN_TOKENS = 30       # shortest credited stretch: a three-line card needs about this many words
MAX_GAP = 12          # unmatched words allowed between two agreeing runs (transcription drift)
MAX_DRIFT = 25        # how far the offset into the VOD may wander inside one stretch
IDS_PER_DAY = 930_000  # Twitch VOD ids, December 2026: 2955.5M on 12 Dec, 2962.2M on 19 Dec

# Never credited, whatever the words say. Removed or dropped by George (thinkingmansvalo, hiko,
# shahzam), CS2 by his call (s0mcs), waiting on him (guckie, derrekow), not to be re-added
# (yinsu), and org channels, which are panels rather than people.
EXCLUDED = {"apitest", "thinkingmansvalo", "hiko", "shahzam", "s0mcs", "yinsu", "guckie",
            "derrekow", "sentinels"}
FIRST_PERSON = {"i", "im", "ive", "me", "my", "mine", "myself"}

_VOD = re.compile(r"^n-(?P<login>[a-z0-9_]+)-(?P<vod>\d{6,})\.json$", re.I)
_WORD = re.compile(r"[a-z0-9]+")


def norm_tokens(words: list[dict]) -> tuple[list[str], list[int]]:
    """Lower-case word tokens and, for each, the index of the transcript word it came from."""
    toks, where = [], []
    for k, w in enumerate(words):
        text = str(w.get("text") or "").lower().replace("\u2019", "'").replace("'", "")
        for t in _WORD.findall(text):
            toks.append(t)
            where.append(k)
    return toks, where


class _Vocab:
    def __init__(self) -> None:
        self.ids: dict[str, int] = {}

    def encode(self, toks: list[str]) -> np.ndarray:
        get = self.ids.setdefault
        raw = np.fromiter((get(t, len(self.ids) + 1) for t in toks), dtype=np.uint64, count=len(toks))
        # splitmix64, so neighbouring vocabulary ids do not make neighbouring hashes
        z = raw * np.uint64(0x9E3779B97F4A7C15)
        z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        return z ^ (z >> np.uint64(31))


def run_hashes(ids: np.ndarray, toks: list[str] | None = None) -> np.ndarray:
    """One 64-bit hash per N-word run; 0 where the run is too repetitive to prove anything."""
    if len(ids) < N:
        return np.zeros(0, dtype=np.uint64)
    m = len(ids) - N + 1
    h = np.zeros(m, dtype=np.uint64)
    with np.errstate(over="ignore"):
        for k in range(N):
            h = h * np.uint64(1_000_003) + ids[k:k + m]
    if toks is not None:
        low = [len(set(toks[i:i + N])) < MIN_DISTINCT for i in range(m)]
        h[np.array(low, dtype=bool)] = 0
    return h


_VOCAB = _Vocab()
_CACHE: dict[str, tuple[float, np.ndarray, np.ndarray]] = {}


def _file_runs(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """(run hashes, start second of each run) for one transcript, cached by path and mtime."""
    key = str(path)
    mtime = path.stat().st_mtime
    hit = _CACHE.get(key)
    if hit and hit[0] == mtime:
        return hit[1], hit[2]
    try:
        words = json.loads(path.read_text(encoding="utf-8")).get("words") or []
    except (OSError, ValueError, AttributeError):
        words = []
    words = [w for w in words if isinstance(w, dict)]
    toks, where = norm_tokens(words)
    hashes = run_hashes(_VOCAB.encode(toks))
    starts = np.array([float(words[where[i]].get("start") or 0.0) for i in range(len(hashes))],
                      dtype=np.float64)
    _CACHE[key] = (mtime, hashes, starts)
    return hashes, starts


def vod_window(upload_date: str, newest_vod: int, today: datetime | None = None) -> tuple[int, int]:
    """The Twitch VOD ids a compilation uploaded on `upload_date` (YYYYMMDD or ISO) can be cut from.

    Four days back (a compilation of last weekend's matches) to a day and a half on. Ids are
    estimated from the newest VOD the desk holds, taken as about now; the window's slack covers
    the rate's wobble from one weekday to the next.
    """
    today = today or datetime.now(timezone.utc)
    raw = re.sub(r"\D", "", upload_date or "")[:8]
    try:
        day = datetime.strptime(raw, "%Y%m%d").replace(tzinfo=timezone.utc)
    except ValueError:
        day = today
    ago = (today - day).total_seconds() / 86400.0
    lo = newest_vod - int((ago + 4.0) * IDS_PER_DAY)
    hi = newest_vod - int((ago - 1.5) * IDS_PER_DAY)
    return lo, hi


def stream_copies(inbox: Path | None = None) -> set[str]:
    """Ids of the YouTube uploads that are cuts of somebody's stream, from the inbox metadata.

    Every source in config/video_sources.json that is neither a panel (several people in a room:
    an interview, a podcast) nor a pro's own channel is a clip channel: what it uploads is cut from
    a Twitch broadcast. Two channels cutting the same moment of the same stream is the commonest
    thing on YouTube, and the moment is no less the streamer's for it. Measured on 12-18 Dec 2026:
    letting those copies veto each other threw away 74 of 181 credited stretches, the most-clipped
    moments first. An upload this cannot place (no metadata) still vetoes, as an original would.
    """
    inbox = Path(inbox or os.environ.get("VQD_YOUTUBE_INBOX") or "")
    if not str(inbox) or not inbox.is_dir():
        return set()
    try:
        import video_sources
        originals = set(video_sources.panels()) | set(video_sources.owners())
    except Exception:  # noqa: BLE001 - without the list nothing is known to be a copy
        return set()
    out = set()
    for meta in inbox.glob("*/*.json"):
        if meta.parent.name not in originals:
            out.add(meta.stem)
    return out


def sources(work: Path, lo: int, hi: int, skip_prefixes: tuple[str, ...],
            copies: set[str] = frozenset()) -> list[tuple[str, str, Path]]:
    """(kind, owner, path) for every transcript the words are checked against.

    kind "vod": a streamer's own Twitch VOD inside the id window, owner = login.
    kind "video": any other transcript the desk holds (YouTube uploads, org broadcasts), owner =
    its file stem. The compilations being matched are skipped, by video id prefix.
    """
    out = []
    for path in work.glob("n-*.json"):
        name = path.name
        if name.startswith("n-clip-"):
            stem = name[len("n-clip-"):-len(".json")]
            if any(stem.startswith(p) for p in skip_prefixes):
                continue
            # n-clip-<11-character YouTube id>[-<login>-<second>].json
            if stem[:11] in copies:
                continue
            out.append(("video", stem, path))
            continue
        m = _VOD.match(name)
        if not m:
            continue
        vod = int(m.group("vod"))
        if lo <= vod <= hi:
            out.append(("vod", m.group("login").lower(), path))
    return out


def newest_vod_id(work: Path) -> int:
    best = 0
    for path in work.glob("n-*.json"):
        m = _VOD.match(path.name)
        if m and not path.name.startswith("n-clip-"):
            best = max(best, int(m.group("vod")))
    return best


def _hits(words: list[dict], work: Path, upload_date: str, video_id: str,
          skip_prefixes: tuple[str, ...] = (), copies: set[str] | None = None):
    """Tokens, word index per token, run hashes, and for each run every source that holds it.

    hits[i] = {(kind, owner): [(path, j, second), ...]} for the run starting at token i.
    """
    toks, where = norm_tokens(words)
    comp = run_hashes(_VOCAB.encode(toks), toks)
    newest = newest_vod_id(work)
    lo, hi = vod_window(upload_date, newest)
    copies = stream_copies() if copies is None else copies
    srcs = sources(work, lo, hi, (video_id, *skip_prefixes), copies)
    out = {"segments": [], "shared": 0, "unmatched": 0, "tokens": len(toks), "window": (lo, hi),
           "sources": len(srcs)}
    hits: dict[int, dict[tuple[str, str], list[tuple[str, int, float]]]] = {}
    if not len(comp):
        return toks, where, comp, hits, out
    wanted = np.unique(comp[comp != 0])
    positions: dict[int, list[int]] = {}
    for i, h in enumerate(comp.tolist()):
        if h:
            positions.setdefault(h, []).append(i)
    for kind, owner, path in srcs:
        hashes, starts = _file_runs(path)
        if not len(hashes):
            continue
        found = np.nonzero(np.isin(hashes, wanted))[0]
        for j in found.tolist():
            for i in positions.get(int(hashes[j]), ()):
                hits.setdefault(i, {}).setdefault((kind, owner), []).append((str(path), j, float(starts[j])))
    return toks, where, comp, hits, out


def shared_words(words: list[dict], work: Path, upload_date: str, video_id: str,
                 is_own, copies: set[str] | None = None) -> list[bool]:
    """For each word of a clip, whether it also sits in ANOTHER streamer's VOD or in an original video.

    `is_own(login)` says which VOD logins are the credited speaker's. A reaction clip credited to
    one streamer carries what he was watching: the casters of a match are in every other watch
    party's VOD, and an interview or broadcast he played is in its own transcript. Those words are
    not his, so a quote made of them must not carry his byline. Other channels' cuts of his stream
    (stream_copies) say nothing either way and are not read.
    """
    toks, where, comp, hits, _ = _hits(words, work, upload_date, video_id, copies=copies)
    flags = [False] * len(words)
    for i, found in hits.items():
        if any(kind != "vod" or not is_own(owner) for kind, owner in found):
            for t in range(i, min(i + N, len(where))):
                flags[where[t]] = True
    return flags


def match(words: list[dict], work: Path, upload_date: str, video_id: str,
          skip_prefixes: tuple[str, ...] = (), excluded: set[str] | None = None,
          copies: set[str] | None = None) -> dict:
    """Stretches of `words` credited to one streamer's own VOD, and a count of what was not.

    Returns {"segments": [...], "shared": n, "unmatched": n, "tokens": n, "window": (lo, hi),
    "sources": n}. Each segment: {"login", "vod", "a": (first word, end word), "hits",
    "vodAt": seconds into the VOD, "tokens"}.
    """
    excluded = EXCLUDED if excluded is None else excluded
    toks, where, comp, hits, out = _hits(words, work, upload_date, video_id, skip_prefixes, copies)
    if not len(comp):
        return out
    segments: list[dict] = []
    cur: dict | None = None

    def close() -> None:
        nonlocal cur
        if cur and cur["hits"] >= MIN_HITS and cur["last"] + N - cur["first"] >= MIN_TOKENS:
            t0, t1 = cur["first"], cur["last"] + N
            if FIRST_PERSON & set(toks[t0:t1]):
                segments.append({"login": cur["login"], "vod": cur["vod"],
                                 "a": (where[t0], where[t1 - 1] + 1), "hits": cur["hits"],
                                 "vodAt": cur["at"], "tokens": t1 - t0})
        cur = None

    for i in range(len(comp)):
        found = hits.get(i)
        if not found:
            if comp[i]:
                out["unmatched"] += 1
            if cur and i - cur["last"] > MAX_GAP:
                close()
            continue
        owners = {owner for (kind, owner) in found if kind == "vod"}
        if len(found) > 1 or not owners or len(owners) > 1:
            out["shared"] += 1
            close()
            continue
        (kind, login), places = next(iter(found.items()))
        if login in excluded:
            close()
            continue
        by_file: dict[str, list[tuple[int, float]]] = {}
        for p, j, at in places:
            by_file.setdefault(p, []).append((j, at))
        if cur and cur["login"] == login and i - cur["last"] <= MAX_GAP and cur["path"] in by_file:
            j, _at = min(by_file[cur["path"]], key=lambda x: abs((x[0] - i) - cur["off"]))
            if abs((j - i) - cur["off"]) <= MAX_DRIFT:
                cur.update(last=i, off=j - i)
                cur["hits"] += 1
                continue
        # A new stretch starts only where the VOD place is unambiguous.
        if len(by_file) != 1 or len(next(iter(by_file.values()))) != 1:
            close()
            continue
        close()
        path, [(j, at)] = next(iter(by_file.items()))
        vod = _VOD.match(Path(path).name).group("vod")
        cur = {"login": login, "vod": vod, "path": path, "first": i, "last": i, "off": j - i,
               "hits": 1, "at": at}
    close()
    out["segments"] = segments
    return out


def note(seg: dict) -> str:
    at = int(seg.get("vodAt") or 0)
    return (f"speaker from the text: these words are in {seg['login']}'s own Twitch VOD "
            f"{seg['vod']} at {at // 3600}:{at % 3600 // 60:02d}:{at % 60:02d} "
            f"({seg['hits']} matching runs) and in no other VOD or video the desk holds")


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("transcript")
    ap.add_argument("--work", default=os.environ.get("VQD_WORK_DIR", "/tmp"))
    ap.add_argument("--upload-date", default="")
    args = ap.parse_args()
    data = json.loads(Path(args.transcript).read_text())
    vid = Path(args.transcript).stem.replace("n-clip-", "")
    res = match(data["words"], Path(args.work), args.upload_date, vid)
    words = data["words"]
    for s in res["segments"]:
        text = " ".join(w["text"] for w in words[s["a"][0]:s["a"][1]])
        print(f"{words[s['a'][0]]['start']:7.1f} {s['login']:14s} {s['hits']:3d} {text[:160]}")
    print({k: v for k, v in res.items() if k != "segments"}, len(res["segments"]), "segments")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
