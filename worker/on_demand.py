#!/usr/bin/env python3
"""Say the word, get a deck within the hour.

    "i will need those quotes about 1 hour after i say the word in chat"

The nightly watcher still runs and still delivers at 09:00-10:00. This is the
on-demand path: it finds every VOD from watched streamers in a recent window,
processes them newest-first, and builds a deck when the budget runs out rather
than when the queue empties.

WHY NEWEST-FIRST AND BUDGETED. A 6-hour VOD needs ~38 min download plus ~35
min transcription, and transcription is serial because two MLX processes put
this 16 GB machine into 18.9 GB of swap. So an hour buys roughly one or two
VODs, not five. Processing newest-first means the hour is spent on last
night's streams rather than on whatever happens to sort first, and a hard
deadline means a deck arrives on time with what is ready instead of arriving
late with everything.

It coexists with the watcher: every stage takes the same per-VOD locks, so
neither run can destroy the other's work. That was not true before today —
a manual run and the watcher writing the same cards file cost 5 finished
cards with no error anywhere.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

WORKER = Path(__file__).parent
REPO = WORKER.parent
sys.path.insert(0, str(WORKER))

import live_watch as lw  # noqa: E402
from twitch import TwitchClient  # noqa: E402

# Leave enough of the budget to build and open the deck: enrichment fetches
# two Flickr images per card and the render writes ~40 MB.
DECK_BUILD_RESERVE_SECONDS = 420



# Measured on this machine (M1 Pro, 16 GB) from real runs today. Only the
# uncached runs are informative — zellsis (62m -> 6min) and thinkingmansvalo
# (181m -> 16min) both reused audio already on disk:
#
#     johnqt   4h08m (248m) -> 59 min      0.238 min per VOD-minute
#     shahzam  5h12m (312m) -> 74 min      0.237 min per VOD-minute
#
# Strikingly linear, and steeper than the first guess of 2/11 = 0.18, which
# UNDER-estimated both — the dangerous direction, since it green-lights work
# that then gets killed at the deadline having produced nothing.
REALTIME_FACTOR = 0.24
SETUP_MINUTES = 2.0

# Cached audio skips the download entirely, roughly halving the cost.
CACHED_FACTOR = 0.13


def estimate_minutes(vod_minutes: int, cached: bool = False) -> float:
    """Roughly how long this VOD will take, for deciding what fits.

    Deliberately an estimate, not a promise: the deadline in run_one() is what
    actually enforces the budget. This only avoids STARTING work that provably
    cannot finish, which otherwise burns the rest of the hour producing
    nothing — the first on-demand run spent its last 26 minutes on a VOD
    needing 59.

    Erring high is correct here. Over-estimating skips a VOD that might have
    fitted; under-estimating wastes the whole remaining budget.
    """
    factor = CACHED_FACTOR if cached else REALTIME_FACTOR
    return SETUP_MINUTES + vod_minutes * factor


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def candidate_vods(client: TwitchClient, hours: float) -> list[tuple[str, str, int]]:
    """(login, vod_id, minutes) for every watched streamer, newest first."""
    found: list[tuple[str, str, int, datetime]] = []
    for login in lw.watched_logins():
        try:
            vods = lw.recent_vods(client, login, limit=4)
        except Exception as exc:  # noqa: BLE001
            log(f"  {login}: lookup failed ({exc})")
            continue
        for vod in vods:
            try:
                created = datetime.fromisoformat(
                    vod["created_at"].replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            age_h = (datetime.now(timezone.utc) - created).total_seconds() / 3600
            if age_h > hours:
                continue
            seconds = lw.parse_duration(vod.get("duration", "")) or 0
            minutes = int(seconds / 60)
            if minutes and minutes < lw.MIN_STREAM_MINUTES:
                continue
            # Still live: the artifact is still growing, and processing it now
            # marks the id done and skips the rest of the session forever.
            if "_live" in (vod.get("thumbnail_url") or ""):
                log(f"  {login}: still live, leaving it")
                continue
            found.append((login, vod["id"], minutes, created))

    found.sort(key=lambda r: r[3], reverse=True)      # newest first
    return [(login, vid, mins) for login, vid, mins, _ in found]


def audio_is_cached(login: str, vod_id: str) -> bool:
    """True when the audio is already on disk, so the estimate can drop the
    download half. A transcript on disk means the same thing for our purposes.
    """
    if Path(f"/tmp/n-{login}-{vod_id}.json").exists():
        return True
    try:
        import audio as audio_mod
        url = f"https://www.twitch.tv/videos/{vod_id}"
        return audio_mod._cached_audio(url, 1800, 21600) is not None
    except Exception:  # noqa: BLE001
        return False


def already_have_cards(login: str, vod_id: str) -> bool:
    cards = Path(f"/tmp/c-{login}-{vod_id}.json")
    if not cards.exists() or cards.stat().st_size < 500:
        return False
    import json
    try:
        return len(json.loads(cards.read_text())["quotes"]) > 0
    except (ValueError, KeyError, OSError):
        return False


# Below this there is not enough budget left to be worth starting a VOD —
# the download alone takes minutes. Injectable so the deadline tests can run
# in seconds instead of waiting out a real floor.
MIN_RUN_SECONDS = 300
_UNREAPED_RUNS: set[subprocess.Popen] = set()


def _retry_unreaped() -> None:
    for child in list(_UNREAPED_RUNS):
        with contextlib.suppress(subprocess.TimeoutExpired, OSError, ValueError):
            child.wait(timeout=0.1)
        if child.poll() is not None:
            _UNREAPED_RUNS.discard(child)


def _stop_and_reap(proc: subprocess.Popen) -> str:
    """Stop the wrapper group, close captured pipes, and return partial output."""
    try:
        group = os.getpgid(proc.pid)
    except (OSError, ProcessLookupError):
        group = proc.pid
    term_sent = False
    try:
        os.killpg(group, signal.SIGTERM)
        term_sent = True
    except (OSError, ProcessLookupError):
        pass
    if term_sent:
        time.sleep(3)
    try:
        os.killpg(group, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass

    out = ""
    try:
        out, _ = proc.communicate(timeout=30)
    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
        with contextlib.suppress(OSError):
            proc.kill()
        out = getattr(exc, "output", None) or ""
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        with contextlib.suppress(subprocess.TimeoutExpired, OSError, ValueError):
            proc.wait(timeout=5)
    finally:
        for stream in (proc.stdout, proc.stderr, proc.stdin):
            if stream is not None:
                with contextlib.suppress(OSError, ValueError):
                    stream.close()
    if proc.poll() is None:
        _UNREAPED_RUNS.add(proc)
    else:
        _UNREAPED_RUNS.discard(proc)
    return out or ""


def run_one(login: str, vod_id: str, deadline: float) -> tuple[bool, int]:
    """Process one VOD, killed hard at the deadline. Returns (ok, cards).

    The budget is enforced HERE, on the wall clock, not by passing --timeout
    to run_batch. That flag bounds each STEP — download, transcribe, select —
    so handing it 26 minutes permits 26 per step and up to 78 for the job.
    The first on-demand run overran a 60-minute budget by 27 minutes exactly
    that way: johnqt started with 26 minutes left and ran for 59.

    A per-step timeout cannot express "stop at 22:03". Only the caller knows
    the deadline, so the caller holds the axe.
    """
    _retry_unreaped()
    remaining = int(deadline - time.monotonic())
    if remaining < MIN_RUN_SECONDS:
        return False, 0

    proc = subprocess.Popen(
        [sys.executable, str(WORKER / "run_batch.py"),
         "--workers", "1",
         "--download-timeout", str(min(lw.DOWNLOAD_TIMEOUT_SECONDS, remaining)),
         "--timeout", str(remaining),
         "--vods", f"{login}:{vod_id}"],
        cwd=str(REPO), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, env=os.environ.copy(),
        start_new_session=True)          # own group, so the kill cascades
    try:
        out, _ = proc.communicate(timeout=remaining)
        timed_out = False
    except subprocess.TimeoutExpired:
        out = _stop_and_reap(proc)
        timed_out = True
    except BaseException:
        _stop_and_reap(proc)
        raise

    cards = 0
    for line in out.splitlines():
        if f" {login} " in line and " cards" in line:
            for tok in line.split():
                if tok.isdigit():
                    cards = int(tok)
                    break
    if timed_out:
        log(f"  {login}: stopped at the deadline")
        return False, 0
    ok = proc.returncode == 0 and "no audio could be fetched" not in out
    if ok and not cards:
        # A zero-card SUCCESS is the case George actually sees: he says the
        # word in chat and an hour later reads "fns: 0 cards", which looks
        # like a streamer who said nothing. run_batch now prints why, and the
        # reason is only interesting when there is nothing to show for it.
        for line in out.splitlines():
            if "WARNING" in line:
                log(f"  {login}: {line.strip()}")
    if not ok:
        interesting = [l for l in out.splitlines()
                       if any(w in l.lower() for w in
                              ("error", "failed", "timeout", "skip"))]
        log(f"  {login}: {' | '.join(interesting[-2:]) or 'failed'}")
    return ok, cards


def _run_bounded(cmd: list[str], deadline: float) -> subprocess.CompletedProcess[str]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return subprocess.CompletedProcess(cmd, 124, "", "deadline exhausted")
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(REPO),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=os.environ.copy(),
            start_new_session=True,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(cmd, 127, "", str(exc))
    try:
        stdout, stderr = proc.communicate(timeout=remaining)
    except subprocess.TimeoutExpired:
        stdout = _stop_and_reap(proc)
        return subprocess.CompletedProcess(cmd, 124, stdout, "deadline exceeded")
    except BaseException:
        _stop_and_reap(proc)
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def build_and_open(
    tag: str,
    card_files: list[Path],
    deadline: float | None = None,
) -> Path | None:
    """Collect, enrich, render, open. Returns the deck path if it opened."""
    if not card_files:
        return None
    if deadline is None:
        deadline = time.monotonic() + DECK_BUILD_RESERVE_SECONDS
    batches = Path.home() / "vqd-data" / "batches"
    batches.mkdir(parents=True, exist_ok=True)
    plain, full = batches / f"{tag}.json", batches / f"{tag}-full.json"
    deck = lw.DECK_DIR / f"{tag}.html"
    lw.DECK_DIR.mkdir(parents=True, exist_ok=True)

    for intermediate in (plain, full):
        intermediate.unlink(missing_ok=True)
    previous_deck = None
    if deck.is_file():
        stat = deck.stat()
        previous_deck = (stat.st_ino, stat.st_mtime_ns, stat.st_size)

    steps = [
        ([sys.executable, str(WORKER / "collect_batches.py"),
          *[str(f) for f in card_files], "--out", str(plain)], "collect", plain),
        ([sys.executable, str(WORKER / "enrich_cards.py"),
          str(plain), "--out", str(full)], "enrich", full),
        ([sys.executable, str(WORKER / "verified_render.py"), str(full),
          "--out", str(deck), "--transcripts-glob", "/tmp/n-*.json",
          *[item for card in card_files for item in ("--transcript", str(card))],
          "--only-complete", "--thumb-width", "200",
          "--with-images"], "verified render", deck),
    ]
    for cmd, label, expected in steps:
        r = _run_bounded(cmd, deadline)
        if r.returncode != 0 or not expected.is_file():
            log(f"{label} failed: {(r.stderr or r.stdout)[-300:]}")
            return None
    if previous_deck is not None:
        stat = deck.stat()
        if (stat.st_ino, stat.st_mtime_ns, stat.st_size) == previous_deck:
            log("verified renderer did not replace the existing deck")
            return None

    # Count the RENDERED deck, never the JSON — the renderer applies filters
    # the JSON knows nothing about, and an empty deck opened in Chrome once
    # already because the count came from upstream.
    count = lw.deck_card_count(tag)
    if count == 0:
        log("deck rendered empty — not opening it")
        return None

    open_timeout = max(1.0, min(30.0, deadline - time.monotonic()))
    try:
        opened = subprocess.run(
            ["open", "-a", "Google Chrome", str(deck)],
            check=False,
            timeout=open_timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        opened = subprocess.CompletedProcess([], 124)
    if opened.returncode != 0:
        log(f"could not open Chrome; the deck is at {deck}")
        return None
    log(f"deck ready: {deck} ({count} cards)")
    return deck


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--budget-minutes", type=float, default=60,
                    help="hard deadline; a deck is built with whatever is "
                         "ready when this expires")
    ap.add_argument("--window-hours", type=float, default=30,
                    help="how far back to look for VODs")
    ap.add_argument("--tag", default=None, help="deck name (default: ondemand-HHMM)")
    ap.add_argument("--max-vods", type=int, default=6)
    args = ap.parse_args()

    started = time.monotonic()
    deadline = started + args.budget_minutes * 60 - DECK_BUILD_RESERVE_SECONDS
    tag = args.tag or f"ondemand-{datetime.now():%H%M}"

    cid = os.environ.get("TWITCH_CLIENT_ID")
    secret = os.environ.get("TWITCH_CLIENT_SECRET")
    if not cid or not secret:
        print("TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET must be set")
        return 2

    log(f"budget {args.budget_minutes:.0f} min — looking back {args.window_hours:.0f}h")
    client = TwitchClient(cid, secret)
    candidates = candidate_vods(client, args.window_hours)[: args.max_vods]
    if not candidates:
        log("no finished VODs from watched streamers in the window")
        return 1

    log(f"{len(candidates)} VOD(s), newest first:")
    for login, vid, mins in candidates:
        log(f"  {login:16} {mins//60}h{mins%60:02d}m  {vid}")

    ready: list[Path] = []
    for login, vid, minutes in candidates:
        if already_have_cards(login, vid):
            log(f"{login}: already processed, reusing")
            ready.append(Path(f"/tmp/c-{login}-{vid}.json"))
            continue
        left = (deadline - time.monotonic()) / 60
        # Do not start what cannot finish. Measured on this machine: download
        # runs ~11x realtime and transcription ~11x, so a 3-hour VOD needs
        # roughly 33 minutes. Starting one with 20 minutes left guarantees a
        # kill at the deadline and wastes the whole slot — better to skip to a
        # shorter VOD that fits.
        needed = estimate_minutes(minutes, cached=audio_is_cached(login, vid))
        if needed > left:
            log(f"{login}: {minutes//60}h{minutes%60:02d}m needs ~{needed:.0f} "
                f"min, only {left:.0f} left — skipping to a shorter one")
            continue
        if left < 5:
            log(f"budget spent — stopping before {login}")
            break
        log(f"{login} {vid}: starting (~{needed:.0f} min of {left:.0f} left)")
        ok, cards = run_one(login, vid, deadline)
        if ok:
            log(f"{login}: {cards} cards")
            ready.append(Path(f"/tmp/c-{login}-{vid}.json"))

    if not ready:
        log("nothing produced cards")
        return 1

    elapsed = (time.monotonic() - started) / 60
    log(f"building deck from {len(ready)} batch(es) at {elapsed:.0f} min")
    deck = build_and_open(tag, ready, started + args.budget_minutes * 60)
    total = (time.monotonic() - started) / 60
    log(f"done in {total:.0f} min")
    return 0 if deck else 1


if __name__ == "__main__":
    sys.exit(main())
