#!/usr/bin/env python3
"""Check every Twitch card's VOD time against the stream audio, and move the ones that are wrong.

    python board/vodcheck.py DESK_DATA.json --out CHECKED.json   # check a copy of the desk data

board/refresh.py runs `check` on each morning's cards (valorant()); this command line is for
checking a saved desk-data.json by hand. Without --out it only reports.

George, 18 Dec 2026: "find this clip too the vod link is wrong". Sliggy's Team Liquid card said
2:13:24 and he says it at 2:16:24; 16 more of his cards that night were three minutes early. The
cloud job times a card from its own download of the stream, and a download that comes out short
(fragments lost on the way) makes every later time in it early. A short download made here,
straight from the VOD, seeks by the playlist's segment durations, which is the Twitch player's
own timeline, so it hears what the link will play.

For each Twitch card: download 30 s of audio at the card's time, transcribe it with whisper.cpp
(small.en) and look for the quote's opening words. Whisper drops words in some windows and not
in others (zikzlol's card #45 that night was right and still failed an 80 s check), so a card
not heard there is never moved on that alone:

- a later card on the same VOD heard at its own time means no audio was lost before it, so an
  earlier card not heard is only "not confirmed", never searched for;
- a card after a moved one is tried at that card's offset first (large-v3-turbo);
- otherwise it gets a longer look at its own time with both models, and only then a search:
  later first, because lost fragments only ever make the true time later, up to 20 minutes,
  then a little earlier. A match found there moves the card only once the larger model hears
  it in a fresh window, and the first move at a new offset on a VOD needs a clear match.

Found elsewhere: `at` moves to 2 s before the first word (as large-v3-turbo times it; small.en's
word times can run seconds late), the deck's time stays as `deckAt` (the cloud transcripts are
timed like the deck, so the "next in the VOD" box keeps reading them at that time) and the card
gets a note. Not found: `at` stays and the note says so. Results are cached per card id and deck
time, so a rerun the same morning is instant. Never fatal: a missing tool, a failed download or
the time budget leaves cards with the deck's times.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import contextlib
import datetime as dt
import functools
import itertools
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import NamedTuple

FORMAT = "Audio_Only/audio_only/worstaudio/worst"
MODELS = Path(os.environ.get("WHISPER_CPP_MODELS", str(Path.home() / ".cache" / "whisper.cpp")))
# small.en hears a 30 s window in about a second on the M1 Pro and does the wide listening;
# large-v3-turbo takes about twice as long, hears more and times words better, and has the
# last word on every move.
FAST_MODEL, SURE_MODEL = "ggml-small.en.bin", "ggml-large-v3-turbo.bin"
BUDGET = float(os.environ.get("QUOTE_BOARD_VODCHECK_SECONDS", "600"))   # 0 turns the check off

FIRST = (10, 20)             # the first look, small.en: [at - 10, at + 20]
OWN = (30, 60)               # the longer look at the card's own time, both models: [at - 30, at + 60]
NEAR = (20, 40)              # a fresh listen around a time the quote may start: [t - 20, t + 40]
HINTS = ((10, 20), (40, 20))  # listens at an offset already proven on the VOD: [t - 10, t + 20], then wider
LATER, EARLIER = 1200, 150   # how far a quote not at its time is searched for, after and before it
SPAN, OVERLAP = 240, 20      # one search window, and how much it shares with the next
TOLERANCE = 5                # heard this close to `at`, the card's time stands
SAME_SHIFT = 12              # an offset this close to one already moved on the VOD is the same loss
BACKOFF = 2                  # a moved `at` lands this long before the first word; the page's link backs
                             # off 2s more (vodLink), so it opens ~4s early: whisper's first-word times
                             # ran up to 2s late on 18 Dec, and a link past the first word clips it
OPENING, SHORTEST, SLACK = 12, 5, 3   # quote words matched; fewer than SHORTEST are not searched for
CONFIRM, MOVE = 0.6, 0.75    # share of the opening heard in order: to confirm a time, to move to a new one
FETCHERS, LISTENERS, SEARCHERS = 4, 2, 4   # downloads, whisper processes (3 at once ran slower than 2)
BATCH = 8                    # windows per whisper process in the first look
FETCH_TIMEOUT = 90
KEEP_DAYS = 7
NOTE = "VOD time "           # every note this check writes starts with this

TWITCH = re.compile(r"twitch\.tv/videos/(\d+)")
QUOTE = re.compile(r'(?:^|\n)\s*["“](.+)["”]', re.S)
ANY_QUOTE = re.compile(r'["“](.+)["”]', re.S)
CUT = re.compile(r"\.\.\.|…")
NUMBERS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
NUMBERS.update({"thirty": "30", "forty": "40", "fifty": "50", "hundred": "100", "okay": "ok"})

UNCHECKED = {
    "time": "VOD time not checked: the audio check ran out of time",
    "short": "VOD time not checked: the quote's opening is too short to find in the audio",
    "failed": "VOD time not checked: the stream audio could not be downloaded or transcribed",
}


class Skip(Exception):
    """A window that could not be downloaded or heard. Never fatal."""


class Match(NamedTuple):
    score: float    # share of the opening heard, in order
    start: float    # VOD seconds of the first word
    first: int = 0  # the opening word the start was timed from; past the third, its first words went unheard


# ---------------------------------------------------------------- words

def _canon(t: str) -> str:
    if len(t) > 4:   # the same either side, so harbours/harbors and realise/realize meet
        t = re.sub(r"our(s?)$", r"or\1", t)
        t = re.sub(r"is(e|es|ed|ing)$", r"iz\1", t)
    return NUMBERS.get(t, t)


def tokens(text: str) -> list[str]:
    text = (text or "").lower().replace("’", "'").replace("‘", "'")
    return [_canon(t.replace("'", "")) for t in re.findall(r"[a-z0-9']+", text) if t.replace("'", "")]


def opening(text: str) -> list[str]:
    """The first words inside the card's quote marks, up to the first "..." cut."""
    m = QUOTE.search(text or "") or ANY_QUOTE.search(text or "")
    if not m:
        return []
    for piece in CUT.split(m.group(1)):
        words = tokens(piece)
        if words:
            return words[:OPENING]
    return []


@functools.lru_cache(maxsize=65536)
def same(a: str, b: str) -> bool:
    """One word heard as another close to it: guarantee/guaranteed, harbor/harbors, they/theyre."""
    if a == b:
        return True
    return (len(a) >= 4 and len(b) >= 4 and abs(len(a) - len(b)) <= 2
            and (a.startswith(b) or b.startswith(a)))


def _aligned(xs: list[str], ys: list[str]) -> list[tuple[int, int]]:
    """The words of xs heard in ys, in order, as (x index, y index) pairs: a longest common
    subsequence under `same`, taking the earliest pairs it can."""
    n, m = len(xs), len(ys)
    best = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            best[i][j] = (best[i + 1][j + 1] + 1 if same(xs[i], ys[j])
                          else max(best[i + 1][j], best[i][j + 1]))
    pairs, i, j = [], 0, 0
    while i < n and j < m:
        if same(xs[i], ys[j]) and best[i][j] == best[i + 1][j + 1] + 1:
            pairs.append((i, j))
            i, j = i + 1, j + 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def locate(words: list[str], heard: list[tuple[float, str]], lo: float | None = None,
           hi: float | None = None) -> Match | None:
    """Where `words` are said in `heard` [(seconds, token)]: the best in-order match.

    A match starts on one of the opening's first three words, so a misheard first word still
    counts, and may carry SLACK extra words. Only starts heard inside [lo, hi] count. It is timed
    from the first of its words that the next one follows closely: a stray "I" heard ahead of the
    rest of the quote does not set its start."""
    k = len(words)
    if not k or not heard:
        return None
    toks = [w for _, w in heard]
    best = None
    for i, (t, w) in enumerate(heard):
        if (lo is not None and t < lo) or (hi is not None and t > hi):
            continue
        a = next((j for j, f in enumerate(words[:3]) if same(f, w)), None)
        if a is None:
            continue
        pairs = _aligned(words[a:], toks[i:i + k - a + SLACK])
        if best is not None and len(pairs) / k <= best.score + 1e-9:
            continue
        p, q = next(((p, q) for (p, q), (p2, q2) in zip(pairs, pairs[1:]) if p2 - p <= 2 and q2 - q <= 3),
                    pairs[0])
        best = Match(len(pairs) / k, heard[i + q][0] - 0.3 * (a + p), a + p)
    return best


def stamp(sec: float) -> str:
    s = max(0, int(sec))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def signed(sec: float) -> str:
    s = int(round(sec))
    sign, s = ("+" if s >= 0 else "-"), abs(s)
    return f"{sign}{stamp(s)}" if s >= 3600 else f"{sign}{s // 60}:{s % 60:02d}"


# ---------------------------------------------------------------- tools

def tool(name: str) -> str | None:
    """A command's path. The morning run's PATH may not have Homebrew on it."""
    found = shutil.which(name)
    if found:
        return found
    for folder in ("/opt/homebrew/bin", "/usr/local/bin"):
        path = os.path.join(folder, name)
        if os.access(path, os.X_OK):
            return path
    return None


def run(cmd: list[str], timeout: float) -> None:
    """Run in its own process group, so a timeout also kills the ffmpeg that yt-dlp starts."""
    if timeout < 2:
        raise Skip("out of time")
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, errors="replace",
                                start_new_session=True)
    except OSError as exc:
        raise Skip(f"{Path(cmd[0]).name}: {exc}") from None
    try:
        _, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise Skip(f"{Path(cmd[0]).name} took over {timeout:.0f}s") from None
    if proc.returncode:
        # Never log a URL: a Twitch playlist address carries a signed token.
        last = re.sub(r"https?://\S+", "<url>", err or "").strip().splitlines()[-1:]
        raise Skip(f"{Path(cmd[0]).name} exited {proc.returncode}: {' '.join(last)[:200]}")


class Audio:
    """Windows of a Twitch VOD's audio, downloaded and transcribed on this Mac.

    yt-dlp finds each VOD's audio playlist once; ffmpeg then cuts every window straight from it,
    by the segment durations the playlist lists, which is what yt-dlp's --download-sections runs
    too. A yt-dlp call per window cost 2-3 s and, 150 windows a morning, drew timeouts and
    connection resets from Twitch's playlist service. A window that comes back short lost a
    segment on the way (the cloud job's fault on 18 Dec) and is not trusted."""

    def __init__(self, folder: Path, ytdlp: str, ffmpeg: str, whisper: str):
        self.folder, self.ytdlp, self.ffmpeg, self.whisper = folder, ytdlp, ffmpeg, whisper
        self.count = itertools.count()
        self.lock = threading.Lock()
        self.vod_locks: dict[str, threading.Lock] = {}
        self.playlists: dict[str, tuple[str, float] | None] = {}

    def playlist(self, vod: str, timeout: float = 60) -> tuple[str, float] | None:
        """The VOD's audio playlist address and length, or None to download through yt-dlp."""
        with self.lock:
            lock = self.vod_locks.setdefault(vod, threading.Lock())
        with lock:
            if vod not in self.playlists:
                self.playlists[vod] = self._resolve(vod, time.monotonic() + timeout)
            return self.playlists[vod]

    def _resolve(self, vod: str, deadline: float) -> tuple[str, float] | None:
        for _ in range(2):
            left = min(60, deadline - time.monotonic())
            if left < 5:
                break
            try:
                out = subprocess.run([self.ytdlp, "--ignore-config", "--quiet", "--no-warnings", "--no-playlist",
                                      "-f", FORMAT, "--get-url", f"https://www.twitch.tv/videos/{vod}"],
                                     stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=left)
            except (OSError, subprocess.TimeoutExpired):
                continue
            urls = [u for u in out.stdout.split() if u.startswith("https://")]
            if out.returncode or len(urls) != 1 or ".m3u8" not in urls[0]:
                continue
            try:
                with urllib.request.urlopen(urls[0], timeout=20) as r:
                    text = r.read().decode("utf-8", "replace")
            except (OSError, ValueError):
                return urls[0], 0.0
            return urls[0], sum(float(m) for m in re.findall(r"#EXTINF:([\d.]+)", text))
        return None

    def fetch(self, vod: str, lo: int, hi: int, timeout: float) -> Path:
        """[lo, hi] seconds of the VOD as 16 kHz mono WAV, cut by the playlist's own clock."""
        with self.lock:
            name = f"w{next(self.count):04d}-{vod}-{lo}-{hi}"
        end = time.monotonic() + timeout
        wav = self.folder / (name + ".wav")
        found = self.playlist(vod, timeout / 2)
        if found:
            url, length = found
            if length:
                hi = min(hi, int(length))
                if hi - lo < 5:
                    raise Skip("the window is past the end of the VOD")
            run([self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-seg_max_retry", "3",
                 "-ss", str(lo), "-t", str(hi - lo), "-i", url,
                 "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)], end - time.monotonic())
            got = (wav.stat().st_size - 44) / 32000 if wav.exists() else 0
            if length and got < hi - lo - 2:
                raise Skip(f"the download came out {hi - lo - got:.0f}s short")
            return wav
        run([self.ytdlp, "--ignore-config", "--quiet", "--no-warnings", "--no-progress", "--no-playlist",
             "--ffmpeg-location", self.ffmpeg, "-f", FORMAT, "--download-sections", f"*{lo}-{hi}",
             "-o", str(self.folder / name) + ".%(ext)s", f"https://www.twitch.tv/videos/{vod}"], timeout)
        src = next((p for p in self.folder.glob(name + ".*")
                    if p.suffix not in (".wav", ".json", ".part", ".ytdl")), None)
        if src is None or src.stat().st_size == 0:
            raise Skip("the download held no audio")
        try:
            run([self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
                 "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)], end - time.monotonic())
        finally:
            src.unlink(missing_ok=True)
        return wav

    def hear(self, wavs: list[Path], timeout: float, model: Path) -> list[list[tuple[float, str]] | None]:
        """Each file's words as [(seconds into the file, text)], one whisper process for all."""
        cmd = [self.whisper, "-m", str(model), "-l", "en", "-np", "-t", "4", "-bs", "1", "-bo", "1",
               "-nf", "-ml", "1", "-sow", "-oj"]
        outs = []
        for wav in wavs:
            out = self.folder / f"{wav.stem}.{model.stem}"
            Path(str(out) + ".json").unlink(missing_ok=True)
            cmd += ["-f", str(wav), "-of", str(out)]
            outs.append(Path(str(out) + ".json"))
        run(cmd, timeout)
        heard: list[list[tuple[float, str]] | None] = []
        for path in outs:
            try:
                data = json.loads(path.read_bytes().decode("utf-8", "replace"), strict=False)
            except (OSError, ValueError):
                heard.append(None)
                continue
            finally:
                path.unlink(missing_ok=True)
            heard.append([(seg["offsets"]["from"] / 1000.0, seg.get("text") or "")
                          for seg in data.get("transcription") or []
                          if isinstance(seg, dict) and isinstance(seg.get("offsets"), dict)])
        return heard


# ---------------------------------------------------------------- the search

class Card:
    def __init__(self, row: dict):
        self.row = row
        self.n = row.get("n") or 0
        self.vod = TWITCH.search(row.get("vod") or "")[1]
        # A card this check moved before keeps the deck's time in deckAt; always check from that.
        deck = row.get("deckAt") if row.get("deckAt") is not None else row.get("at")
        self.at = int(float(deck or 0))
        self.words = opening(row.get("text") or "")
        k = max(1, len(self.words))
        self.confirm, self.move = max(CONFIRM, 4 / k), max(MOVE, 5 / k)
        self.key = f"{row['id']}@{self.at}" if row.get("id") else None
        self.result: dict | None = None
        self.found: Match | None = None   # heard well in the first look, but away from the card's time
        self.looked = False               # its first look was heard
        self.leader = False
        self.trouble = ""
        self.cached = False
        self.place = self.n               # where the desk shows it (desk_order); check() sets it

    def done(self, status: str, *, match: Match | None = None, lo: float | None = None,
             hi: float | None = None, why: str = "") -> None:
        self.result = {"status": status, "why": why,
                       "start": None if match is None else round(match.start, 2),
                       "score": None if match is None else round(match.score, 3),
                       "lo": None if lo is None else int(max(0, lo)),
                       "hi": None if hi is None else int(hi)}


def eligible(row: dict) -> bool:
    return bool(TWITCH.search(row.get("vod") or "")) and row.get("alive") is not False


DESK_CAP = 10   # build_desk.py's CAP: cards per speaker on the page's main list


def desk_order(rows: list[dict]) -> dict[int, int]:
    """Each row's place on the Quote Desk, keyed by id(row): the main list first, as build_desk.py's
    bestOrder folds it (today's cards best first, at most DESK_CAP per speaker), then the rest in
    the same rank. 21 Dec 2026: checking in plain deck order spent the budget on one streamer's
    11th-20th cards while 8 of the 34 main-list cards went unchecked."""
    def carried(r: dict) -> bool:
        return bool(r.get("carried")) or any(
            re.match(r"(?:YouTube card|Top-up card|Card) kept from", str(n)) for n in r.get("notes") or [])

    def rank(r: dict) -> tuple:
        tier = 3 if r.get("voiceHold") else {"stands_alone": 0, "voice_doubt": 2}.get(r.get("standalone"), 1)
        soon = 1 if r.get("shelf") in ("days", "hours") else 0
        n = r.get("n") or 0
        return (tier, soon, r["pos"] if r.get("pos") is not None else n, n)

    main, rest, count = [], [], collections.Counter()
    for r in sorted(rows, key=rank):
        if carried(r) or r.get("voiceHold") or count[r.get("speaker")] >= DESK_CAP:
            rest.append(r)
        else:
            main.append(r)
            count[r.get("speaker")] += 1
    return {id(r): i for i, r in enumerate(main + rest)}


def first_windows(cards: list[Card]) -> list[tuple[str, int, int, list[Card]]]:
    """Each card's first window; neighbours on one VOD share a download. Desk order: a window goes
    as early as the best-placed card in it, so the budget reaches the main list first."""
    groups: list[list] = []
    for c in sorted(cards, key=lambda c: (c.vod, c.at)):
        lo, hi = max(0, c.at - FIRST[0]), c.at + FIRST[1]
        g = groups[-1] if groups else None
        if g and g[0] == c.vod and lo <= g[2] and hi - g[1] <= 90:
            g[2] = max(g[2], hi)
            g[3].append(c)
        else:
            groups.append([c.vod, lo, hi, [c]])
    groups.sort(key=lambda g: min(c.place for c in g[3]))
    return [(g[0], g[1], g[2], g[3]) for g in groups]


def at_own_time(c: Card, toks: list[tuple[float, str]]) -> Match | None:
    m = locate(c.words, toks, c.at - TOLERANCE - 1, c.at + TOLERANCE + 1)
    return m if m and m.score >= c.confirm and abs(m.start - c.at) <= TOLERANCE else None


class Search:
    def __init__(self, fetch, hear, models, end: float, clock=time.monotonic, log=print, trace=None):
        self.fetch, self.hear = fetch, hear
        self.fast, self.sure = models
        self.end, self.clock, self.log = end, clock, log
        self.trace = trace or (lambda msg: None)
        self.lock = threading.Lock()
        self.gate = threading.Semaphore(LISTENERS)
        self.settled: dict[str, list[tuple[int, float]]] = collections.defaultdict(list)
        self.failures = 0
        self.broken = ""

    # -- time, downloads and listening

    def left(self) -> float:
        return self.end - self.clock()

    def allow(self, want: float) -> float:
        t = min(want, self.left() - 1)
        if t < 3:
            raise Skip("out of time")
        return t

    def failed(self, exc: Exception) -> Skip:
        exc = exc if isinstance(exc, Skip) else Skip(f"{type(exc).__name__}: {exc}")
        if "out of time" not in str(exc):
            with self.lock:
                self.failures += 1
                if self.failures >= 4 and not self.broken:
                    self.broken = f"four downloads or transcriptions failed in a row (last: {exc})"
        return exc

    def get(self, vod: str, lo: int, hi: int):
        try:
            return self.fetch(vod, lo, hi, self.allow(FETCH_TIMEOUT))
        except Exception as exc:  # noqa: BLE001 - a window that cannot be had is a Skip
            raise self.failed(exc) from None

    def listen(self, wavs: list, model, seconds: float) -> list:
        with self.gate:
            try:
                out = self.hear(wavs, self.allow(20 + seconds * 0.5), model)
            except Exception as exc:  # noqa: BLE001
                raise self.failed(exc) from None
        with self.lock:
            self.failures = 0
        return out

    @staticmethod
    def discard(wav) -> None:
        if isinstance(wav, Path):
            wav.unlink(missing_ok=True)

    def hear_window(self, c: Card, lo: float, hi: float, models, enough=None) -> list[tuple[object, list]]:
        """[lo, hi] of the card's VOD heard by each model in turn, until `enough(toks)` says so."""
        lo, hi = max(0, int(lo)), int(math.ceil(hi))
        wav = self.get(c.vod, lo, hi)
        out: list[tuple[object, list]] = []
        try:
            for model in models:
                try:
                    words = self.listen([wav], model, hi - lo)[0]
                    if words is None:
                        raise Skip("the transcriber returned nothing")
                except Skip as exc:
                    if not out:
                        raise
                    c.trouble = str(exc)
                    break
                toks = [(lo + t, tok) for t, text in words for tok in tokens(text)]
                out.append((model, toks))
                if enough and enough(toks):
                    break
        finally:
            self.discard(wav)
        return out

    def name(self, model) -> str:
        return "turbo" if model == self.sure and self.sure != self.fast else "small"

    # -- what the VOD's other cards say

    def record(self, c: Card) -> None:
        res = c.result or {}
        if res.get("status") == "ok":
            shift = 0.0
        elif res.get("status") == "moved":
            shift = res["start"] - c.at
        else:
            return
        with self.lock:
            self.settled[c.vod].append((c.at, shift))

    def bracket(self, c: Card) -> tuple[float | None, float | None]:
        """The offsets of the settled cards before and after this one on its VOD. Lost audio only
        adds up, so this card's offset is at least the one before and at most the one after."""
        with self.lock:
            known = list(self.settled[c.vod])
        before = [s for t, s in known if t < c.at]
        after = [s for t, s in known if t > c.at]
        return (max(before) if before else None), (min(after) if after else None)

    def agrees(self, vod: str, shift: float) -> float | None:
        """The offset already moved on this VOD that `shift` is the same loss as, if any."""
        with self.lock:
            near = [s for _, s in self.settled[vod] if abs(s) > TOLERANCE and abs(shift - s) <= SAME_SHIFT]
        return min(near, key=lambda s: abs(shift - s)) if near else None

    def kind(self, c: Card) -> str:
        lower, upper = self.bracket(c)
        if upper is not None and upper <= TOLERANCE:
            return "bracketed"   # a later card was heard at its own time
        if lower is not None and lower > TOLERANCE:
            return "hinted"      # an earlier card moved
        return "leader"          # the first unexplained miss on its VOD goes alone

    # -- first look: every card at its own time, downloads and whisper in parallel

    def first_look(self, cards: list[Card]) -> None:
        fetchers = cf.ThreadPoolExecutor(FETCHERS, thread_name_prefix="vodcheck-get")
        listeners = cf.ThreadPoolExecutor(LISTENERS, thread_name_prefix="vodcheck-hear")
        ready: list = []
        try:
            pending = {fetchers.submit(self.get, vod, lo, hi): (vod, lo, hi, cs)
                       for vod, lo, hi, cs in first_windows(cards)}
            hearing: set = set()
            while (pending or ready or hearing) and not self.broken and self.left() > 3:
                if pending:
                    done, _ = cf.wait(pending, timeout=0.25, return_when=cf.FIRST_COMPLETED)
                    for f in done:
                        vod, lo, hi, cs = pending.pop(f)
                        try:
                            ready.append((f.result(), vod, lo, hi, cs))
                        except Exception as exc:  # noqa: BLE001
                            for c in cs:
                                c.trouble = str(exc)
                hearing = {h for h in hearing if not h.done()}
                while ready and len(hearing) < LISTENERS:
                    batch, ready = ready[:BATCH], ready[BATCH:]
                    hearing.add(listeners.submit(self.first_batch, batch))
                if hearing and not pending:
                    cf.wait(hearing, timeout=max(0.1, min(1.0, self.left() - 3)),
                            return_when=cf.FIRST_COMPLETED)
        finally:
            fetchers.shutdown(wait=True, cancel_futures=True)
            listeners.shutdown(wait=True, cancel_futures=True)
            for wav, *_ in ready:
                self.discard(wav)

    def first_batch(self, batch: list) -> None:
        try:
            self._first_batch(batch)
        except Exception as exc:  # noqa: BLE001 - these cards get their second look instead
            for *_, cs in batch:
                for c in cs:
                    c.trouble = c.trouble or f"{type(exc).__name__}: {exc}"
        finally:
            for wav, *_ in batch:
                self.discard(wav)

    def _first_batch(self, batch: list) -> None:
        try:
            heard = self.listen([w for w, *_ in batch], self.fast, sum(hi - lo for _, _, lo, hi, _ in batch))
        except Skip as exc:
            for *_, cs in batch:
                for c in cs:
                    c.trouble = str(exc)
            return
        for (_, vod, lo, hi, cs), words in zip(batch, heard):
            if words is None:
                for c in cs:
                    c.trouble = "the transcriber returned nothing"
                continue
            toks = [(lo + t, tok) for t, text in words for tok in tokens(text)]
            for c in cs:
                c.looked = True
                m = at_own_time(c, toks)
                if m:
                    c.done("ok", match=m)
                    self.record(c)
                    continue
                e = locate(c.words, toks, c.at - FIRST[0], c.at + FIRST[1])
                if e and e.score >= c.move:
                    c.found = e
                self.trace(f"#{c.n} first look: small {e.score if e else 0:.2f}"
                           + (f" at {stamp(e.start)}" if e else ""))

    # -- second look: the cards not heard at their time

    def second_look(self, cards: list[Card]) -> None:
        todo = sorted((c for c in cards if c.result is None), key=lambda c: (c.vod, c.at))
        running: dict[cf.Future, Card] = {}
        with cf.ThreadPoolExecutor(SEARCHERS, thread_name_prefix="vodcheck-search") as pool:
            while True:
                if not self.broken and self.left() >= 10:
                    leading = {c.vod for c in running.values() if c.leader}
                    for c in list(todo):
                        kind = self.kind(c)
                        if kind == "leader":
                            if c.vod in leading:
                                continue
                            leading.add(c.vod)
                        c.leader = kind == "leader"
                        todo.remove(c)
                        running[pool.submit(self.settle, c)] = c
                if not running:
                    break
                done, _ = cf.wait(list(running), return_when=cf.FIRST_COMPLETED)
                for f in done:
                    running.pop(f)

    def settle(self, c: Card) -> None:
        try:
            self._settle(c)
        except Skip as exc:
            c.trouble = str(exc)
        except Exception as exc:  # noqa: BLE001 - one card's trouble never stops the others
            c.trouble = f"{type(exc).__name__}: {exc}"
        if c.result is None:
            self.out_of_time(c)
        self.record(c)
        res = c.result or {}
        self.trace(f"#{c.n} {stamp(c.at)}: {res.get('status')}"
                   + (f" {signed(res['start'] - c.at)}" if res.get("start") is not None else "")
                   + (f" ({res['why']})" if res.get("why") else "") + (f" [{c.trouble}]" if c.trouble else ""))

    def _settle(self, c: Card) -> None:
        at = c.at
        lower, upper = self.bracket(c)
        # 1. An earlier card on this VOD moved: try its offset first, in two different windows
        #    (whisper can miss a sentence in one and hear it in the next).
        if lower is not None and lower > TOLERANCE:
            for before, after in HINTS:
                m = self.near(c, at + lower, before, after)
                self.trace(f"#{c.n} at the offset {signed(lower)}: turbo {m.score if m else 0:.2f}"
                           + (f" at {stamp(m.start)}" if m else ""))
                if m and m.score >= c.confirm and self.fits(m.start - at, lower, upper):
                    return self.moved(c, m)
        # 2. A longer look at its own time, both models, unless an earlier card's offset already
        #    rules its own time out (lost audio only adds up).
        found = [c.found] if c.found else []
        if self.fits(0, lower, upper):
            lo, hi = at - OWN[0], at + OWN[1]
            for model, toks in self.hear_window(c, lo, hi, [self.fast, self.sure],
                                                enough=lambda toks: at_own_time(c, toks) is not None):
                m = at_own_time(c, toks)
                e = locate(c.words, toks)
                self.trace(f"#{c.n} own time: {self.name(model)} {e.score if e else 0:.2f}"
                           + (f" at {stamp(e.start)}" if e else ""))
                if m:
                    return c.done("ok", match=m)
                if e and e.score >= c.move:
                    found.append(e)
        else:
            lo = at + lower - max(b for b, _ in HINTS)
            hi = at + lower + max(a for _, a in HINTS)
        # 3. A later card was heard at its own time: no audio was lost before it, so this
        #    quote cannot be later. Whisper missed it, or the card's words are not the audio's.
        if upper is not None and upper <= TOLERANCE:
            return c.done("unconfirmed", lo=lo, hi=hi)
        # 4. Search: later first, then a little earlier. Every match is heard again by the
        #    larger model in a fresh window before the card moves.
        doubt = None
        for cand in found:
            if self.verify(c, cand, lower, upper):
                return
            doubt = cand if doubt is None or cand.score > doubt.score else doubt
        for wlo, whi in self.windows(c, lower, upper):
            if self.broken or self.left() < 10:
                return c.done("unconfirmed", lo=lo, hi=hi, why="time")
            try:
                heard = self.hear_window(c, wlo, whi, [self.fast])
            except Skip as exc:
                c.trouble = str(exc)
                continue
            lo, hi = min(lo, wlo), max(hi, whi)
            cands = self.candidates(c, heard[0][1])
            self.trace(f"#{c.n} search {stamp(wlo)}-{stamp(whi)}: "
                       + (", ".join(f"small {m.score:.2f} at {stamp(m.start)}" for m in cands) or "nothing"))
            for cand in cands:
                if self.verify(c, cand, lower, upper):
                    return
                if cand.score >= c.move and (doubt is None or cand.score > doubt.score):
                    doubt = cand
        if doubt is not None and abs(doubt.start - at) > TOLERANCE:
            return c.done("unconfirmed", match=doubt, lo=lo, hi=hi, why="unproven")
        return c.done("unconfirmed", lo=lo, hi=hi, why="partial" if c.trouble else "")

    def candidates(self, c: Card, toks: list[tuple[float, str]]) -> list[Match]:
        """The two best separate places in a window the opening may start."""
        out: list[Match] = []
        rest = toks
        for _ in range(2):
            m = locate(c.words, rest)
            if not m or m.score < c.confirm:
                break
            out.append(m)
            rest = [(t, w) for t, w in rest if abs(t - m.start) > 15]
        return out

    def near(self, c: Card, t: float, before: float = NEAR[0], after: float = NEAR[1]) -> Match | None:
        """The larger model on a fresh window around `t`: where the opening starts in it."""
        try:
            heard = self.hear_window(c, t - before, t + after, [self.sure])
        except Skip as exc:
            c.trouble = str(exc)
            return None
        return locate(c.words, heard[0][1], t - before, t + after) if heard else None

    def verify(self, c: Card, cand: Match, lower: float | None, upper: float | None) -> bool:
        m = self.near(c, cand.start)
        self.trace(f"#{c.n} check {stamp(cand.start)}: turbo {m.score if m else 0:.2f}"
                   + (f" at {stamp(m.start)}" if m else ""))
        if not m or m.score < c.confirm or abs(m.start - cand.start) > SAME_SHIFT:
            return False
        shift = m.start - c.at
        if abs(shift) <= TOLERANCE:
            c.done("ok", match=m)
            return True
        # A new offset needs a clear match that starts on the quote's first words.
        same_loss = self.agrees(c.vod, shift)
        if same_loss is None and m.first > 2:
            return False
        if m.score >= (c.confirm if same_loss is not None else c.move) and self.fits(shift, lower, upper):
            self.moved(c, m)
            return True
        return False

    @staticmethod
    def fits(shift: float, lower: float | None, upper: float | None) -> bool:
        return ((lower is None or shift >= lower - SAME_SHIFT)
                and (upper is None or shift <= upper + SAME_SHIFT))

    def windows(self, c: Card, lower: float | None, upper: float | None) -> list[tuple[float, float]]:
        """Later first, from the offset before this card if any, up to LATER or the offset after
        it; then a little earlier, unless an earlier card already moved."""
        at = c.at
        s = at + max(OWN[1] - OVERLAP, (lower or 0) - SAME_SHIFT - NEAR[0])
        stop = at + LATER if upper is None else min(at + LATER, at + upper + NEAR[1] + SAME_SHIFT)
        tiles = []
        while s < stop:
            tiles.append((s, min(s + SPAN, stop)))
            s += SPAN - OVERLAP
        if lower is None or lower <= TOLERANCE:
            tiles.append((max(0, at - EARLIER), at - OWN[0] + OVERLAP))
        return tiles

    def moved(self, c: Card, m: Match) -> None:
        """A match timed from past the third word of the opening was heard without its first
        words, and its start is a guess; at an offset already moved on this VOD the card starts
        where that offset puts it instead (#40 on 18 Dec was heard from its sixth word, which
        would have put the link a second after "I got no idea")."""
        if m.first > 2:
            same_loss = self.agrees(c.vod, m.start - c.at)
            if same_loss is not None:
                m = m._replace(start=c.at + same_loss)
        c.done("moved", match=m)

    def out_of_time(self, c: Card) -> None:
        if c.looked and not self.broken:
            c.done("unconfirmed", lo=c.at - FIRST[0], hi=c.at + FIRST[1], why="time")
        else:
            c.done("unchecked", why="time" if (self.left() < 10 or "out of time" in c.trouble)
                   and not self.broken else "failed")


# ---------------------------------------------------------------- results

FINAL = ("ok", "moved", "unconfirmed")


def cacheable(res: dict) -> bool:
    return res.get("status") in FINAL and res.get("why") in ("", None, "unproven")


def load_cache(path: Path, today: str) -> dict:
    try:
        cards = json.loads(path.read_text()).get("cards") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    oldest = (dt.date.fromisoformat(today) - dt.timedelta(days=KEEP_DAYS)).isoformat()
    return {k: v for k, v in cards.items() if isinstance(v, dict) and str(v.get("day", "")) >= oldest}


def save_cache(path: Path, memo: dict) -> None:
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"cards": memo}, sort_keys=True))
        tmp.replace(path)
    except OSError as exc:
        print("VOD time cache not saved:", exc)


def note(c: Card, res: dict) -> str:
    status, why = res["status"], res.get("why") or ""
    if status == "moved":
        return (f"VOD time moved {signed(c.row['at'] - c.at)} after checking the stream audio "
                f"(deck said {stamp(c.at)})")
    if status == "unconfirmed":
        if why == "unproven":
            return (f"VOD time not confirmed: the quote may start at {stamp(res['start'])}, not "
                    f"{stamp(c.at)}; a second listen could not confirm it")
        if why == "time":
            return (f"VOD time not confirmed: quote not heard at {stamp(c.at)}; the check ran out of "
                    "time looking further")
        if why == "partial":
            return (f"VOD time not confirmed: quote not heard at {stamp(c.at)}; part of the stream audio "
                    "could not be downloaded")
        return f"VOD time not confirmed: quote not heard in the stream audio {stamp(res['lo'])}-{stamp(res['hi'])}"
    return UNCHECKED.get(why, UNCHECKED["failed"])


def apply(c: Card, res: dict) -> None:
    row, status = c.row, res["status"]
    if status == "unchecked" and "deckAt" in row:
        return   # an earlier run moved it; keep that rather than a guess
    notes = [n for n in row.get("notes") or [] if not (isinstance(n, str) and n.startswith(NOTE))]
    if status == "moved":
        row["deckAt"] = c.at
        row["at"] = max(0, int(round(res["start"] - BACKOFF)))
    elif "deckAt" in row:
        row["at"] = row.pop("deckAt")
    if status != "ok":
        notes.append(note(c, res))
    row["notes"] = notes
    row["atCheck"] = status


def check(rows: list[dict], *, cache: Path | None = None, budget: float = BUDGET, fetch=None,
          hear=None, models=("fast", "sure"), clock=time.monotonic, today: str | None = None,
          log=print, verbose: bool = False) -> dict:
    """Check and correct the VOD time of every Twitch card in `rows`, in place. Never raises for
    a download, a transcription or the budget; returns the counts it logged."""
    started = clock()
    cards = [Card(r) for r in rows if eligible(r)]
    if not cards:
        return {}
    place = desk_order(rows)
    for c in cards:
        c.place = place.get(id(c.row), c.n)
    today = today or dt.date.today().isoformat()
    memo = load_cache(cache, today) if cache else {}
    todo = []
    for c in cards:
        hit = memo.get(c.key) if c.key else None
        if hit and cacheable(hit):
            c.result, c.cached = dict(hit), True
        elif len(c.words) < SHORTEST:
            c.done("unchecked", why="short")
        else:
            todo.append(c)
    broken = ""
    with tempfile.TemporaryDirectory(prefix="vodcheck-") as tmp:
        if todo and budget < 20:
            log(f"VOD time check: {budget:.0f}s left in this run, so {len(todo)} card(s) were not checked")
            for c in todo:
                c.done("unchecked", why="time")
            todo = []
        if todo and (fetch is None or hear is None):
            found = {name: tool(name) for name in ("yt-dlp", "ffmpeg", "whisper-cli")}
            fast = next((MODELS / m for m in (FAST_MODEL, SURE_MODEL) if (MODELS / m).is_file()), None)
            sure = MODELS / SURE_MODEL if (MODELS / SURE_MODEL).is_file() else fast
            missing = [n for n, p in found.items() if not p] + ([] if fast else [f"a whisper model in {MODELS}"])
            if missing:
                log(f"WARNING: VOD time check skipped, {' and '.join(missing)} not found; "
                    "every card keeps the deck's time")
                todo = []
            else:
                audio = Audio(Path(tmp), found["yt-dlp"], found["ffmpeg"], found["whisper-cli"])
                fetch, hear, models = audio.fetch, audio.hear, (fast, sure)
        if todo:
            trace = (lambda msg: log(f"  [{clock() - started:5.1f}s] {msg}")) if verbose else None
            search = Search(fetch, hear, models, started + budget, clock, log, trace)
            for c in cards:
                if c.cached:
                    search.record(c)
            search.first_look(todo)
            search.second_look(todo)
            for c in todo:
                if c.result is None:
                    search.out_of_time(c)
            broken = search.broken
    counts = collections.Counter()
    for c in cards:
        if c.result is None:
            continue
        apply(c, c.result)
        counts[c.result["status"]] += 1
        if c.key and not c.cached and cacheable(c.result):
            memo[c.key] = {**c.result, "day": today}
    if cache:
        save_cache(cache, memo)
    cached = sum(c.cached for c in cards)
    log(f"VOD times: {len(cards)} Twitch card(s) in {clock() - started:.0f}s: {counts['ok']} right, "
        f"{counts['moved']} moved, {counts['unconfirmed']} not confirmed, {counts['unchecked']} not checked"
        + (f" ({cached} from the cache)" if cached else ""))
    if broken:
        log(f"WARNING: VOD time check stopped early: {broken}")
    for c in sorted(cards, key=lambda c: c.n):
        status = (c.result or {}).get("status")
        if status == "moved":
            log(f"  #{c.n} {c.row.get('speaker', '')}: {stamp(c.at)} -> {stamp(c.row['at'])} "
                f"({signed(c.row['at'] - c.at)})")
        elif status in ("unconfirmed", "unchecked"):
            log(f"  #{c.n} {c.row.get('speaker', '')} at {stamp(c.at)}: {note(c, c.result)}")
    return dict(counts, cached=cached, seconds=round(clock() - started, 1))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check the VOD times of a desk-data.json's Twitch cards.")
    ap.add_argument("desk_data", type=Path)
    ap.add_argument("--out", type=Path, help="write the checked cards here (default: report only)")
    ap.add_argument("--cache", type=Path, help="results cache (default: vodcheck.json beside --out, "
                                               "else beside the input)")
    ap.add_argument("--budget", type=float, default=BUDGET, help="seconds for the whole check")
    ap.add_argument("--verbose", action="store_true", help="say what each card's check heard")
    args = ap.parse_args(argv)
    rows = json.loads(args.desk_data.read_text())
    cache = args.cache or ((args.out or args.desk_data).parent / "vodcheck.json")
    check(rows, cache=cache, budget=args.budget, verbose=args.verbose,
          log=lambda msg: print(msg, flush=True))
    if args.out:
        args.out.write_text(json.dumps(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
