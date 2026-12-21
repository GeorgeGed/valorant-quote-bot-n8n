#!/usr/bin/env python3
"""Run many VODs at once instead of one after another.

    python worker/run_batch.py --hours 30
    python worker/run_batch.py --vods gofns:2861009750 sinatraa:2860999192

Measured on the serial script: 224s downloading + 644s transcribing per VOD,
with the process using ~30% of an 8-core M1 Pro. Seven VODs took over two
hours, and most of that was one stage waiting on another.

**Downloads run in parallel; transcription does not.** That split is not a
guess — it was measured the hard way. Three concurrent MLX processes each load
distil-large-v3 into the same 16 GB of unified memory: swap went from 7 GB to
26 GB, every process fell to ~20% CPU waiting on the pager, and 33 minutes
produced no transcript at all where serial produced one in eleven. On a
unified-memory Mac the model is the constraint, not the cores.

So downloads are fetched ahead in a thread pool — network-bound, nearly free
to overlap, and the audio cache means a fetched VOD is never fetched twice —
while transcription takes a lock and runs one at a time. The win is real but
bounded: the download time of every VOD after the first disappears behind the
transcription of the one before it.

Each VOD is a separate subprocess: one bad stream cannot take the others down,
which is what the chunk-overrun guard exists for.
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

WORKER = Path(__file__).parent
REPO = WORKER.parent
WORK_DIR = Path(os.environ.get("VQD_WORK_DIR", "/tmp"))

# One transcription at a time, ACROSS PROCESSES.
#
# threading.Semaphore only guards threads inside a single process. Two
# run_batch.py processes — a manual run and the watcher's catch-up — each got
# their own semaphore and both transcribed at once. On 16GB of unified memory
# that thrashed the machine into 18.9GB of swap: two MLX processes burned six
# minutes of CPU across TWELVE HOURS and produced nothing, and the watcher
# stopped polling because the box had no memory left to run in.
#
# A file lock is held by the OS against the file, so every process sees it.
#
# The path must be FIXED, not tempfile.gettempdir(). On macOS that returns the
# per-user $TMPDIR (/var/folders/...) in a shell but falls back to /tmp when
# TMPDIR is unset — which is exactly the launchd/cron case. Two processes
# locking two different files is not a lock, and it would fail the same silent
# way as the bug this replaced. It lives beside the rest of the desk's state.
TRANSCRIBE_LOCKFILE = Path.home() / "vqd-data" / "transcribe.lock"
# How many transcriptions may run at once (VQD_TRANSCRIBE_SLOTS). One on the Mac, where MLX holds the GPU.
# The cloud job transcribes over the API and works several VODs at once (live_watch.VOD_WORKERS): with
# one slot each VOD would still wait for the last one's transcription. Slot 0 is the old lock file, so
# a Mac process on the old code and one on this code still exclude each other.
TRANSCRIBE_SLOTS = max(1, int(os.environ.get("VQD_TRANSCRIBE_SLOTS", "1")))


def _slot_path(slot: int) -> Path:
    return TRANSCRIBE_LOCKFILE if slot == 0 else TRANSCRIBE_LOCKFILE.with_name(
        f"{TRANSCRIBE_LOCKFILE.name}.{slot}")


@contextlib.contextmanager
def transcribe_lock(timeout: float = 7200):
    """Hold one of the machine-wide transcription slots, or wait for one.

    Waiting is correct here: the other holder is doing the same work this job
    needs done, and running anyway is how the box ends up in swap. A job that
    waits out the timeout reports honestly rather than piling on.
    """
    TRANSCRIBE_LOCKFILE.parent.mkdir(parents=True, exist_ok=True)
    handles = [open(_slot_path(slot), "a+") for slot in range(TRANSCRIBE_SLOTS)]
    handle = None
    deadline = time.monotonic() + timeout
    try:
        while handle is None:
            for candidate in handles:
                try:
                    fcntl.flock(candidate, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    continue
                handle = candidate
                break
            if handle is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "another process has been transcribing for "
                        f"{timeout / 60:.0f} min") from None
                time.sleep(5)
        for other in handles:
            if other is not handle:
                other.close()
        handles = [handle]
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()} {time.time():.0f}\n")
        handle.flush()
        yield
    finally:
        for held in handles:
            if held is handle:
                try:
                    fcntl.flock(held, fcntl.LOCK_UN)
                except OSError:
                    pass
            held.close()


@dataclass
class Job:
    login: str
    vod_id: str
    # Openings are part of the source.  johnqt's Sep 12 stream produced its only
    # verified candidate at 1256.7s, before the old 30-minute skip.  Setup chat
    # is cheap for the deterministic editorial gates to reject; silently losing
    # a pro's pre-ranked discussion is not.
    section_start: int = 0
    # Preserve the old 6.5-hour end boundary while adding the opening half-hour.
    # 7200 (2h) was chosen while
    # iterating on the pipeline and quietly became the ceiling for real runs —
    # johnqt's 4h50m VOD had more than half of it never transcribed, and
    # returned zero cards. Watchparties run 4-6h and the analysis is spread
    # throughout, so the cap now covers a full stream.
    # 6.5h was set because 2h "quietly became the ceiling for real runs". It
    # has happened again, and this time it is measurable: across the 9 November
    # deck no card in ANY VOD starts later than 6.4h in, because nothing past
    # 6.5h is ever fetched. florescent streamed 19h and the desk read 4.4h of
    # it; yayster 18.8h and 3.6h; subroza 13.4h and 6.4h. 117h of VOD came in
    # and at most 60h could be looked at.
    #
    # Cost is not what is holding it there: transcription runs about $16 a day
    # against a $250 DAILY_BUDGET_USD, so the cap is spending 8% of the budget
    # it was given. An env var now, so the ceiling is a decision someone makes
    # rather than a number that ages into one.
    section_duration: int = field(
        default_factory=lambda: int(os.environ.get("VQD_SECTION_SECONDS", "23400")))

    @property
    def url(self) -> str:
        return f"https://www.twitch.tv/videos/{self.vod_id}"

    @property
    def section_tag(self) -> str:
        """"-s23400" for a later section of a long VOD, "" for the opening one.

        A VOD longer than one section is read as several jobs. Each needs its own transcript, cards and
        lock: with one name per VOD, the second section's cards overwrote the first's.
        """
        return f"-s{int(self.section_start)}" if int(self.section_start or 0) > 0 else ""

    @property
    def transcript(self) -> Path:
        return WORK_DIR / f"n-{self.login}-{self.vod_id}{self.section_tag}.json"

    @property
    def cards(self) -> Path:
        return WORK_DIR / f"c-{self.login}-{self.vod_id}{self.section_tag}.json"

    @property
    def lock_path(self) -> Path:
        """One pipeline run per VOD, machine-wide.

        The cards path is derived from login+vod, so two processes working the
        same VOD write the same file and the last one wins. Tonight the
        watcher finished its johnqt run at 20:13 and overwrote a manual run's
        5 cards with its own 0 — the work was done correctly twice and the
        good result was destroyed.

        The download lock does not cover this: it is released as soon as the
        audio lands, while quote selection and card writing run after.
        """
        lock_dir = Path.home() / "vqd-data" / "locks"
        lock_dir.mkdir(parents=True, exist_ok=True)
        return lock_dir / f"job-{self.login}-{self.vod_id}{self.section_tag}.lock"


def run_step(args: list[str], label: str, timeout: int) -> tuple[bool, str]:
    """One pipeline invocation. Returns (ok, last line of output)."""
    try:
        proc = subprocess.run(
            [sys.executable, *args], cwd=REPO, capture_output=True, text=True,
            timeout=timeout, check=False, env=os.environ.copy(),
        )
    except subprocess.TimeoutExpired:
        return False, f"{label}: timed out after {timeout}s"
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return False, f"{label}: exit {proc.returncode} — {tail[-1] if tail else '?'}"
    return True, ""


def prefetch_audio(job: Job, timeout_seconds: int) -> tuple[bool, str]:
    """Download this VOD's audio into the cache. Safe to run in parallel.

    Network-bound, so several at once is a genuine win and costs the machine
    almost nothing. The pipeline will find the file in the cache and skip
    straight to transcription.

    The timeout is a BUDGET, not a stall detector. The original 420s was
    chosen when a stalled download could hang forever — yt-dlp's ffmpeg
    grandchild survived the timeout and held the stdout pipe open, so one hung
    fetch at 0% CPU blocked six healthy VODs for two hours. Now that the
    timeout kills the whole process group, a slow download costs exactly the
    timeout and nothing more.

    Measured: TenZ's VOD fetched in 408s — 12 seconds inside the old default.
    ardiis's stream of similar length was skipped as "stalled" when it was
    merely slower. A VOD that misses this window is skipped and reported.
    """
    sys.path.insert(0, str(WORKER))
    from audio import AudioError, _cached_audio, download_audio

    url = job.url
    # A transcript that already covers the window needs no audio: process() skips straight to
    # selection. Fetching it anyway spent bandwidth and memory-backed disk on nothing.
    if transcript_covers_window(job.transcript, job):
        return True, "transcript already saved"
    if _cached_audio(url, job.section_start, job.section_duration):
        return True, "cached"
    import tempfile
    with tempfile.TemporaryDirectory(prefix="vqd-prefetch-") as tmp:
        try:
            download_audio(url, Path(tmp), timeout_seconds=timeout_seconds,
                           section_start=job.section_start,
                           section_duration=job.section_duration,
                           require_cache=True)
        except AudioError as exc:
            return False, str(exc)[:110]
    return True, "fetched"


def transcript_covers_window(path: Path, job: Job) -> bool:
    """True when a cached transcript contains the exact interval this job wants.

    The cache is keyed by VOD id alone, so both ends of the requested interval
    are part of its identity. Duration-only checks once reused a two-hour cache
    for a six-hour job; after the opening moved from 1800s to zero they could
    also accept a long transcript that omitted the only useful opening quote.

    A transcript made with a containing requested interval is complete even
    when ``processedHours`` is shorter: the source VOD may simply have ended.
    Metadata-less transcripts fail closed because they cannot prove where their
    words begin. A legacy transcript that at least records ``sectionStart`` may
    use measured coverage with four minutes of chunk-boundary slack.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False

    try:
        covered = float(data.get("processedHours") or 0) * 3600
        wanted_start = float(job.section_start)
        wanted_end = wanted_start + float(job.section_duration)
    except (TypeError, ValueError):
        return False
    if covered <= 0 or "sectionStart" not in data:
        return False

    # A requested interval is not proof that every chunk inside it succeeded.
    # In particular, accepting a full-duration metadata record whose first
    # words begin at the old 30-minute boundary recreates the johnqt miss.
    # pipeline.py writes the failure COUNT (an int); an older format wrote a list. Either way only zero
    # failures is proof. Accepting only the list meant no transcript ever counted as cached: a VOD whose
    # selection step failed was downloaded and transcribed again from scratch.
    failures = data.get("chunkFailures")
    if ("chunkFailures" not in data or isinstance(failures, bool)
            or not isinstance(failures, (int, list)) or failures):
        return False
    words = data.get("words")
    if not isinstance(words, list):
        words = []
    if not words:
        words = [
            word
            for segment in (data.get("segments") or [])
            if isinstance(segment, dict)
            for word in (segment.get("words") or [])
        ]
    opening_proof_end = min(wanted_end, wanted_start + 1_800)
    opening_words = []
    for word in words:
        if not isinstance(word, dict):
            continue
        text = word.get("word", word.get("text"))
        if not isinstance(text, str) or not text.strip():
            continue
        try:
            start = float(word["start"])
            end = float(word["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if end < start:
            continue
        if wanted_start <= start < opening_proof_end:
            opening_words.append(word)
    if not opening_words:
        return False

    try:
        made_start = float(data["sectionStart"])
    except (TypeError, ValueError):
        return False
    if made_start > wanted_start:
        return False

    if "sectionDuration" in data:
        try:
            made_with = float(data["sectionDuration"])
        except (TypeError, ValueError):
            return False
        # A zero duration means pipeline.py was asked for the complete VOD.
        if made_with == 0:
            return True
        if made_with < 0:
            return False
        return made_start + made_with >= wanted_end

    # Incomplete legacy metadata: measured coverage is the only safe fallback.
    return made_start + covered >= wanted_end - 240


def _word_start(word) -> float | None:
    try:
        return float(word["start"])
    except (KeyError, TypeError, ValueError):
        return None


def fit_transcript_to_window(path: Path, job: Job) -> str:
    """Cut a cached transcript that reaches past this job's interval down to the interval.

    Returns what it did ("" when the transcript already is the job's interval). Raises OSError or
    ValueError when the file cannot be read or written; the caller then transcribes afresh.

    The cache is keyed by VOD and section start, not by length. On 20 Dec 2026 the sections went
    from 12 h to 4 h, and Zikz's opening section found the 11.8 h transcript a 12-hour job had
    left: it "covered" the 4-hour window, so selection ran over all 11.8 h and timed out three
    times (7200 s, then 3600 s twice), and the opening 4 h of the stream was given up. Selection
    reads every word of the file it is given, so the file has to be the job's interval: words from
    the job's start to its end, and sectionStart/sectionDuration/processedHours to match, which is
    also what next_section_key and section_read_end read to queue the rest of the VOD.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    wanted_start = float(job.section_start)
    wanted_duration = float(job.section_duration)
    wanted_end = wanted_start + wanted_duration
    made_start = float(data.get("sectionStart") or 0)
    made_with = float(data.get("sectionDuration") or 0)
    # A zero duration asks for the whole VOD: there is no end to cut at.
    if wanted_duration <= 0 or (made_start == wanted_start and made_with == wanted_duration):
        return ""
    hours = float(data.get("processedHours") or 0)
    covered_end = made_start + hours * 3600

    def inside(word) -> bool:
        start = _word_start(word)
        return start is not None and wanted_start <= start < wanted_end

    words = data.get("words") if isinstance(data.get("words"), list) else []
    kept = [word for word in words if isinstance(word, dict) and inside(word)]
    segments = []
    for segment in data.get("segments") or []:
        if not isinstance(segment, dict):
            continue
        try:
            seg_start = float(segment.get("startSeconds", 0))
            seg_end = float(segment.get("endSeconds", seg_start))
        except (TypeError, ValueError):
            continue
        if seg_end <= wanted_start or seg_start >= wanted_end:
            continue
        inner = segment.get("words")
        if isinstance(inner, list) and (seg_start < wanted_start or seg_end > wanted_end):
            inner = [word for word in inner if isinstance(word, dict) and inside(word)]
            segment = {**segment, "words": inner,
                       "text": " ".join(str(word.get("text", "")) for word in inner).strip()}
        segments.append(segment)
    data["cutFrom"] = {"sectionStart": made_start, "sectionDuration": made_with,
                       "processedHours": hours, "words": len(words)}
    data["sectionStart"] = int(wanted_start)
    data["sectionDuration"] = int(wanted_duration)
    data["processedHours"] = round(max(0.0, min(covered_end, wanted_end) - wanted_start) / 3600, 4)
    data["words"] = kept
    if "segments" in data:
        data["segments"] = segments
    mode = path.stat().st_mode & 0o777
    handle, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return (f"cut the cached {hours:.1f} h transcript (from {made_start / 3600:.1f} h) to this "
            f"section's {wanted_start / 3600:.1f}-{wanted_end / 3600:.1f} h: "
            f"{len(kept)} of {len(words)} words kept")


def process(job: Job, timeout: int, force: bool) -> dict:
    """Transcribe then select for one VOD. Never raises.

    Transcription takes TRANSCRIBE_LOCK so only one MLX process runs at a
    time; everything else here is free to overlap.

    The whole job also takes a per-VOD lock, because the cards path is derived
    from login+vod: two processes on the same VOD write the same file and the
    last writer wins. A watcher run overwrote a manual run's 5 johnqt cards
    with its own 0-card result at 20:13, and the good work was simply gone.
    """
    started = time.monotonic()
    result = {"login": job.login, "vod": job.vod_id, "ok": False, "why": "",
              "cards": 0, "seconds": 0.0, "skipped_transcribe": False,
              "warnings": []}

    with job_lock(job, result):
        if result["why"]:               # another process owns this VOD
            return result
        return _process_locked(job, timeout, force, result, started)


@contextlib.contextmanager
def job_lock(job: Job, result: dict):
    """Hold the VOD's job lock, or record why we are standing down.

    Non-blocking on purpose: if another process is already working this VOD,
    waiting for it just to redo the same work wastes 40 minutes of GPU. The
    caller returns and the queue moves on.
    """
    handle = open(job.lock_path, "a+")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            result["why"] = "another process is already working this VOD"
            yield
            return
        yield
    finally:
        try:
            fcntl.flock(handle, fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def _process_locked(job: Job, timeout: int, force: bool,
                    result: dict, started: float) -> dict:
    # Check the budget BEFORE spending 49 minutes on download and
    # transcription. Tonight a VOD was fetched and transcribed in full, then
    # failed at the selection step with "daily cap reached: $5.01 of $5.00" —
    # all of that work discarded for a limit that was already exceeded when
    # the job started. The cheap check belongs first.
    try:
        from budget import default_ledger
        default_ledger().check()
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "BudgetExceeded":
            print(f"  HELD {job.login:18} {exc}")
            result["why"] = f"daily cap reached: {exc}"
            result["seconds"] = round(time.monotonic() - started, 1)
            return result
        raise

    cached = (job.transcript.exists()
              and job.transcript.stat().st_size > 1000
              and not force
              and transcript_covers_window(job.transcript, job))
    if cached:
        # Selection reads the whole file: a longer cached transcript is cut to this job's interval.
        try:
            note = fit_transcript_to_window(job.transcript, job)
        except (OSError, ValueError, TypeError) as exc:
            note = f"could not cut the cached transcript ({type(exc).__name__}: {exc}); transcribing afresh"
            cached = False
        if note:
            print(f"  {job.login:18} {note}", flush=True)

    if cached:
        result["skipped_transcribe"] = True
    else:
        with transcribe_lock():
            ok, why = run_step(
                [str(WORKER / "pipeline.py"), job.url, "--streamer", job.login,
                 "--save-transcript", str(job.transcript),
                 "--section-start", str(job.section_start),
                 "--section-duration", str(job.section_duration)],
                "transcribe", timeout)
        if not ok:
            result["why"] = why
            result["seconds"] = round(time.monotonic() - started, 1)
            return result

    ok, why = run_step(
        [str(WORKER / "pipeline.py"), job.url, "--streamer", job.login,
         "--dry-run", "--from-transcript", str(job.transcript),
         "--output", str(job.cards)],
        "select", timeout)
    if not ok:
        result["why"] = why
        result["seconds"] = round(time.monotonic() - started, 1)
        return result

    try:
        payload = json.loads(job.cards.read_text(encoding="utf-8"))
        result["cards"] = len(payload.get("quotes", []))
        # "ok   fns   0 cards" is indistinguishable from a quiet stream. The
        # pipeline recorded why it was empty; a batch run must not lose it.
        result["warnings"] = list(payload.get("warnings") or [])
    except (OSError, ValueError):
        result["cards"] = 0

    try:
        from audio import purge_cached_audio
        removed, freed = purge_cached_audio(
            job.url, job.section_start, job.section_duration)
        if removed:
            print(f"  released {freed / 1e6:.1f} MB cached audio for {job.login}")
    except Exception as exc:  # cache cleanup must never invalidate good cards
        print(f"  warning: could not release {job.login} audio cache: "
              f"{type(exc).__name__}")

    result["ok"] = True
    result["seconds"] = round(time.monotonic() - started, 1)
    return result


def jobs_from_scan(hours: float, limit: int, per_streamer: int) -> list[Job]:
    """Last night's VODs, newest first, at most `per_streamer` each."""
    sys.path.insert(0, str(WORKER))
    proc = subprocess.run(
        [sys.executable, str(WORKER / "find_recent_vods.py"),
         "--hours", str(hours), "--json"],
        cwd=REPO, capture_output=True, text=True, check=False, timeout=900)
    if proc.returncode != 0:
        print(proc.stderr[-800:], file=sys.stderr)
        return []

    found = json.loads(proc.stdout or "[]")
    seen: dict[str, int] = {}
    jobs: list[Job] = []
    for vod in found:
        login = vod["login"]
        if seen.get(login, 0) >= per_streamer:
            continue
        seen[login] = seen.get(login, 0) + 1
        jobs.append(Job(login=login, vod_id=vod["id"]))
        if limit and len(jobs) >= limit:
            break
    return jobs


def _shutdown(signum=None, frame=None) -> None:
    """Kill in-flight downloads, then exit.

    launchd stops the watcher, the watcher kills this process group — but a
    download lives in its OWN group (so a timeout can take yt-dlp and its
    ffmpeg together), and a group kill does not cross that boundary. Without
    this bridge yt-dlp and ffmpeg survived as PPID 1 and the next start raced
    its own orphan for the same VOD.
    """
    from audio import terminate_downloads

    killed = terminate_downloads(permanent=signum is not None)
    if killed:
        print(f"stopped {killed} in-flight download(s)", flush=True)
    if signum is not None:
        os._exit(143)          # 128 + SIGTERM; skip atexit, already handled


def main() -> int:
    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    atexit.register(_shutdown)
    args = parse_args()
    jobs = jobs_from_args(args)
    return _run(args, jobs)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=float, default=30)
    parser.add_argument("--limit", type=int, default=0, help="max VODs")
    parser.add_argument("--per-streamer", type=int, default=1,
                        help="VODs per channel (newest first)")
    parser.add_argument("--workers", type=int, default=2,
                        help="VODs in flight (transcription is serialised "
                             "regardless; this only overlaps selection)")
    parser.add_argument("--download-workers", type=int, default=4,
                        help="parallel audio downloads — network-bound, safe")
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--download-timeout", type=int, default=3600,
                        help="per-VOD download budget; a stalled fetch is "
                             "skipped rather than blocking the batch")
    parser.add_argument("--force", action="store_true",
                        help="re-transcribe even if a transcript exists")
    parser.add_argument("--prefetch-only", action="store_true",
                        help="download audio into the shared cache, then exit; "
                             "never loads MLX")
    parser.add_argument("--vods", nargs="*", default=[],
                        help="explicit login:vod_id pairs instead of a scan; login:vod_id@seconds "
                             "starts that VOD's section at that second")
    parser.add_argument("--section-start", type=int, default=0)
    # The default is the job's VQD_SECTION_SECONDS, like Job's own. A fixed 23400 here overrode it for
    # every VOD the watcher sent (it passes no duration), so the job's 12 hours never applied and every
    # stream stopped at 6.5 h: on 19 Dec 2026 7.4 h of Sliggy's 13.9 h watch party was never read.
    parser.add_argument("--section-duration", type=int,
                        default=int(os.environ.get("VQD_SECTION_SECONDS", "23400")),
                        help="seconds of audio to transcribe per VOD "
                             "(default VQD_SECTION_SECONDS, else 6.5h)")
    return parser.parse_args(argv)


def jobs_from_args(args: argparse.Namespace) -> list[Job]:
    if args.vods:
        jobs = []
        for spec in args.vods:
            login, _, vod = spec.partition(":")
            vod, _, at = vod.partition("@")
            start = int(at) if at.isdigit() else args.section_start
            if login and vod:
                jobs.append(Job(login, vod, start, args.section_duration))
    else:
        jobs = jobs_from_scan(args.hours, args.limit, args.per_streamer)
        for job in jobs:
            job.section_start = args.section_start
            job.section_duration = args.section_duration
    return jobs


def _run(args: argparse.Namespace, jobs: list[Job]) -> int:
    if not jobs:
        print("nothing to process")
        return 0

    print(f"{len(jobs)} VOD(s) — downloads in parallel, transcription one at a time:")
    for job in jobs:
        print(f"  {job.login:18s} {job.vod_id}")
    print(flush=True)

    started = time.monotonic()

    # Fetch every VOD's audio first, in parallel. This is the part that
    # genuinely overlaps: by the time the first transcription finishes, the
    # rest of the audio is already on disk and no later VOD waits on network.
    print("prefetching audio...", flush=True)
    ready: list[Job] = []
    with ThreadPoolExecutor(max_workers=args.download_workers) as pool:
        fetches = {pool.submit(prefetch_audio, j, args.download_timeout): j
                   for j in jobs}
        for future in as_completed(fetches):
            job = fetches[future]
            ok, note = future.result()
            print(f"  {'ok  ' if ok else 'SKIP'} {job.login:18s} {note}", flush=True)
            if ok:
                ready.append(job)

    if not ready:
        print("no audio could be fetched")
        return 1
    missing = len(jobs) - len(ready)
    prefetch_seconds = time.monotonic() - started
    print(f"audio ready for {len(ready)}/{len(jobs)} in "
          f"{prefetch_seconds/60:.1f} min"
          f"{f' ({missing} skipped)' if missing else ''}\n", flush=True)
    jobs = ready

    if args.prefetch_only:
        print(f"prefetch complete: {len(ready)}/{len(ready) + missing} audio file(s) cached")
        return 0 if ready else 1

    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(process, j, args.timeout, args.force): j for j in jobs}
        for future in as_completed(futures):
            outcome = future.result()
            results.append(outcome)
            mark = "ok  " if outcome["ok"] else "FAIL"
            note = " (cached transcript)" if outcome["skipped_transcribe"] else ""
            print(f"[{len(results)}/{len(jobs)}] {mark} {outcome['login']:18s} "
                  f"{outcome['cards']:3d} cards  {outcome['seconds']:6.0f}s{note}"
                  f"{'  ' + outcome['why'] if outcome['why'] else ''}", flush=True)

    elapsed = time.monotonic() - started
    good = [r for r in results if r["ok"]]

    # What a serial run would have cost: every VOD's own time PLUS the
    # downloads, which the prefetch stage overlapped. Leaving prefetch out of
    # the baseline while leaving it inside the wall clock made a single-VOD
    # run report "0.8x" — slower than serial, which is impossible when there
    # is nothing to run in parallel.
    serial = sum(r["seconds"] for r in results) + prefetch_seconds
    speedup = serial / max(elapsed, 1)
    print(f"\n{len(good)}/{len(results)} succeeded, {sum(r['cards'] for r in good)} "
          f"cards, {elapsed/60:.1f} min wall "
          f"(serial would be {serial/60:.1f} min — {speedup:.1f}x)")
    if len(results) < 2:
        print("  (one VOD: nothing to overlap, so the speedup is ~1x by definition)")
    for bad in (r for r in results if not r["ok"]):
        print(f"  FAILED {bad['login']} {bad['vod']}: {bad['why']}")
    for noisy in (r for r in results if r.get("warnings")):
        print(f"  {noisy['login']} {noisy['vod']}:")
        for note in noisy["warnings"]:
            print(f"    WARNING {note}")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
