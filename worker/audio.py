"""Audio acquisition: public VOD download and overlapping chunk creation.

Two safety properties matter here:
  1. The VOD URL is validated against a strict allowlist before any subprocess
     runs, and arguments are always passed as an array — never a shell string.
  2. Chunk offsets are measured from the real segmentation, not assumed to be
     `index * chunk_seconds`, so a quote's absolute timestamp is always right.
"""

from __future__ import annotations

import contextlib
import json
import logging
import fcntl
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("vqd.audio")

VOD_URL_ALLOWLIST = re.compile(r"^https://(?:www\.)?twitch\.tv/videos/\d+(?:\?.*)?$")

# Public YouTube videos. Interviews and clip channels carry a far higher take
# density than a watchparty, so they are worth processing — but the allowlist
# stays an allowlist: a specific video URL on a known host, never an arbitrary
# address handed to a subprocess.
YOUTUBE_URL_ALLOWLIST = re.compile(
    r"^https://(?:www\.)?(?:youtube\.com/watch\?v=[\w-]{11}(?:&\S*)?"
    r"|youtu\.be/[\w-]{11}(?:\?\S*)?)$"
)


# An X post (21 Dec 2026). Its video is never fetched here: worker/x_inbox.py copied it from the VAL
# Board into the clip inbox, and clip_channels.stage_inbox_audio put that copy in the audio cache under
# this URL. No copy cached is an error, never a yt-dlp call, which would be a request to X.
X_POST_URL_ALLOWLIST = re.compile(r"^https://x\.com/[A-Za-z0-9_]{1,15}/status/\d{5,25}$")


class AudioError(RuntimeError):
    """Download or transcode failure, already sanitized for logging."""


# A SECTION DOWNLOAD CAN COME BACK SHORT AND STILL EXIT 0.
#
# 18 Dec 2026: 17 of Sliggy's 18 cards that morning were stamped three minutes off. yt-dlp's
# --download-sections hands the job to ffmpeg and checks only its exit code, and ffmpeg's HLS
# demuxer gives up on a segment it cannot open (seg_max_retry defaults to 0): the VOD's muted
# runs, segments 756-773 and 2214-2231, were skipped, the file came out short, every word after
# the gap moved earlier, and the short file was cached so each retry reused it. Reproduced: three
# refused segments in a 40-segment playlist gave 369.99 s for 400 s asked, exit 0. A section is
# now measured against what was asked for, both when it is downloaded and when it is reused.
SECTION_SHORTFALL_SECONDS = 2.0


def _section_want(section_start: float, section_duration: float | None,
                  vod_seconds: float | None) -> float:
    """Seconds a section download should hold: up to the VOD's own end, never past it."""
    end = section_start + (section_duration if section_duration is not None else 600)
    if vod_seconds:
        end = min(end, vod_seconds)
    return max(0.0, end - section_start)


def _section_shortfall(path: Path, section_start: float, section_duration: float | None,
                       vod_seconds: float | None) -> float:
    """How many seconds the section file is missing (0.0 when it is whole)."""
    return max(0.0, _section_want(section_start, section_duration, vod_seconds)
               - probe_duration(path))


def _vod_seconds_printed(stdout: str | None) -> float | None:
    """The VOD length yt-dlp printed before downloading (--print before_dl:%(duration)s)."""
    for line in reversed((stdout or "").splitlines()):
        try:
            value = float(line.strip())
        except ValueError:
            continue
        return value if value > 0 else None
    return None


def _vod_seconds_path(cached: Path) -> Path:
    """Where the VOD length is kept beside a cached section (its own name; never matched as audio)."""
    return cached.with_name(cached.stem.split(".")[0] + ".vodseconds")


@dataclass
class Chunk:
    """One audio chunk plus its measured absolute offset in the VOD."""

    index: int
    path: Path
    offset_seconds: float
    duration_seconds: float


def _sanitize(text: str, limit: int = 800) -> str:
    """Strip anything credential-shaped out of tool output before logging."""
    cleaned = re.sub(r"(?i)(authorization|cookie|token|secret|api[_-]?key)[=:]\s*\S+",
                     r"\1=[redacted]", text)
    cleaned = re.sub(r"https?://\S*[?&](?:token|sig|secret)=\S*", "[redacted-url]", cleaned)
    return cleaned.strip()[-limit:]


def validate_vod_url(url: str) -> str:
    """Return the URL only if it is a canonical public source URL.

    Twitch VODs and public YouTube videos are both accepted; anything else is
    refused before it can reach a subprocess. The two hosts are checked
    separately so a malformed Twitch URL cannot pass as a YouTube one.
    """
    candidate = url.strip() if isinstance(url, str) else ""
    if (VOD_URL_ALLOWLIST.match(candidate) or YOUTUBE_URL_ALLOWLIST.match(candidate)
            or X_POST_URL_ALLOWLIST.match(candidate)):
        return candidate
    raise AudioError("refusing to process a URL outside the source allowlist")


@contextlib.contextmanager
def work_directory(base: str | None = None):
    """Isolated temp dir, always removed — even when the job fails."""
    if base:
        Path(base).mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="vqd-", dir=base or None))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


# Downloaded audio survives the working directory, because the same section of
# the same VOD is identical every time. Re-running a stream after a fix used to
# re-download 90 MB and wait ~200 seconds for bytes already on the disk.
AUDIO_CACHE = Path(
    os.environ.get("VQD_AUDIO_CACHE", Path.home() / ".cache" / "vqd-audio")
)
AUDIO_CACHE_MAX_BYTES = int(os.environ.get(
    "VQD_AUDIO_CACHE_MAX_BYTES", "2500000000"))
STORAGE_MIN_FREE_BYTES = int(os.environ.get(
    "VQD_STORAGE_MIN_FREE_BYTES", "1000000000"))


def _cache_key(url: str, start: float | None, duration: float | None) -> str:
    """One key per (VOD, section). A different section is a different file."""
    head = "full" if start is None else f"{float(start):.0f}"
    span = "all" if duration is None else f"{float(duration):.0f}"
    return hashlib.sha256(f"{url}|{head}|{span}".encode()).hexdigest()[:24]


def _cached_audio(url: str, start: float | None,
                  duration: float | None, *, check_length: bool = False) -> Path | None:
    """The cached file for this exact request, or None.

    Matches ANY extension: skipping the MP3 transcode means the cached file is
    whatever container Twitch served (.mp4/.m4a), and a hardcoded .mp3 lookup
    would miss every time and re-download.

    With check_length, a cached SECTION shorter than what was asked for is passed over, so a copy
    cached before the short-download guard existed is downloaded again rather than reused. It is
    never deleted: the cache lives in George's bucket, and a better copy simply replaces it.
    """
    key = _cache_key(url, start, duration)
    for path in sorted(AUDIO_CACHE.glob(f"{key}.*")):
        if path.suffix.lower() in (".lock", ".vodseconds"):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size <= 100_000:
            continue
        if check_length and start is not None:
            try:
                vod_seconds = float(_vod_seconds_path(path).read_text().strip())
            except (OSError, ValueError):
                vod_seconds = None
            try:
                short = _section_shortfall(path, float(start), duration, vod_seconds)
            except AudioError as exc:
                log.warning("cached audio %s could not be measured (%s); downloading again",
                            path.name, exc)
                continue
            if short > SECTION_SHORTFALL_SECONDS:
                log.warning("cached audio %s is %.0fs short of the section asked for; "
                            "downloading again", path.name, short)
                continue
        return path
    return None


def _link_or_copy(source: Path, target: Path) -> None:
    """Materialize atomically, sharing blocks when both paths use one volume."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", dir=target.parent)
    os.close(fd)
    temp = Path(temp_name)
    temp.unlink()
    try:
        try:
            os.link(source, temp)
        except OSError:
            shutil.copy2(source, temp)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def _materialize_cached_audio(cached: Path, dest_dir: Path) -> Path:
    target = dest_dir / f"source{cached.suffix}"
    if cached != target:
        _link_or_copy(cached, target)
    return target


def _same_volume(source: Path, target_dir: Path) -> bool:
    return source.stat().st_dev == target_dir.stat().st_dev


@contextlib.contextmanager
def _cache_capacity_lock():
    AUDIO_CACHE.mkdir(parents=True, exist_ok=True)
    handle = open(AUDIO_CACHE / ".capacity.lock", "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def prune_audio_pressure(*args, **kwargs):
    """Late import keeps the cache policy shared with the Railway janitor."""
    from railway_service import prune_audio_pressure as prune
    return prune(*args, **kwargs)


def _store_audio(url: str, start: float | None, duration: float | None,
                 audio: Path) -> bool:
    """Cache one download without letting concurrent copies consume reserve."""
    try:
        AUDIO_CACHE.mkdir(parents=True, exist_ok=True)
        key = _cache_key(url, start, duration)
        size = audio.stat().st_size
        same_volume = _same_volume(audio, AUDIO_CACHE)
        required_free = STORAGE_MIN_FREE_BYTES + (0 if same_volume else size)
        with _cache_capacity_lock():
            # Make room for both this entry and the physical copy when needed.
            prune_audio_pressure(
                AUDIO_CACHE,
                max_bytes=max(0, AUDIO_CACHE_MAX_BYTES - size),
                min_free_bytes=required_free,
            )
            if shutil.disk_usage(AUDIO_CACHE).free < required_free:
                log.warning(
                    "storage capacity held audio cache publication: need %.1f MB",
                    required_free / 1e6)
                return False
            _link_or_copy(audio, AUDIO_CACHE / f"{key}{audio.suffix}")
        return True
    except OSError as exc:  # a full disk must not publish a partial cache file
        log.warning("could not cache audio: %s", exc)
        return False


def purge_cached_audio(url: str, start: float | None,
                       duration: float | None) -> tuple[int, int]:
    """Release one completed VOD's cache while preserving any work hard link."""
    key = _cache_key(url, start, duration)
    removed = 0
    freed = 0
    try:
        with _download_lock(url, start, duration):
            for path in AUDIO_CACHE.glob(f"{key}.*"):
                if path.suffix.lower() == ".lock" or not path.is_file():
                    continue
                size = path.stat().st_size
                path.unlink()
                removed += 1
                freed += size
    except OSError as exc:
        log.warning("could not release cached audio: %s", exc)
    return removed, freed


def _kill_process_group(proc: subprocess.Popen) -> bool:
    """Kill a download and everything it spawned, then reap its pipes.

    yt-dlp delegates the actual fetch to ffmpeg. Killing only yt-dlp leaves
    ffmpeg running against Twitch's CDN with the pipe still open, which is how
    a 420s timeout turned into 41 minutes and left an orphan holding TCP
    connections for hours.

    SIGTERM to the group first so ffmpeg can close its file cleanly, then
    SIGKILL anything that ignored it. ``communicate`` is required after either
    signal: ``wait`` reaps the process but does not close captured pipe handles,
    so repeated timeouts otherwise leak descriptors in the long-lived worker.
    """
    try:
        group = os.getpgid(proc.pid)
    except (ProcessLookupError, PermissionError, OSError):
        # start_new_session=True makes the child's PID its process-group ID.
        # The leader can exit before ffmpeg; its group still exists and remains
        # addressable by that original ID even though getpgid(leader) now fails.
        group = proc.pid

    term_reaped = False
    try:
        os.killpg(group, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    else:
        # Launch hand-off masks can be inherited until exec. Keep TERM grace
        # deliberately short so shutdown does not wait on a signal the child
        # cannot observe; SIGKILL below is the authoritative containment step.
        try:
            proc.communicate(timeout=0.25)
            term_reaped = True
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass

    # Always attempt the hard group kill. The leader and every captured pipe
    # can close after TERM while a same-group descendant ignores TERM with its
    # output redirected; EOF is not proof that the process group is empty.
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(group, signal.SIGKILL)
    if term_reaped:
        return True

    with contextlib.suppress(AttributeError, OSError):
        proc.kill()
    try:
        proc.communicate(timeout=5)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        # Last-resort descriptor hygiene. A surviving descendant may still own
        # the write end, so do not let cleanup wedge this process indefinitely.
        for stream in (proc.stdout, proc.stderr, proc.stdin):
            if stream is not None:
                with contextlib.suppress(OSError, ValueError):
                    stream.close()
        with contextlib.suppress(subprocess.TimeoutExpired, OSError, ValueError):
            proc.wait(timeout=5)
    return proc.poll() is not None


# Downloads currently in flight, so a shutdown can kill them.
#
# Each download runs in its OWN process group (see download_audio) so a
# timeout can take yt-dlp and its ffmpeg grandchild together. That group
# boundary has a cost: killing run_batch's group does NOT cascade into the
# download, so launchd stopping the watcher left yt-dlp and ffmpeg alive with
# PPID 1, and the next start raced its own orphan for the same VOD.
#
# Two individually correct fixes composing into a bug. The seam needs an
# explicit bridge, which is what this registry and terminate_downloads() are.
_LIVE_DOWNLOADS: set[subprocess.Popen] = set()
_LIVE_DOWNLOADS_LOCK = threading.RLock()
_LIVE_DOWNLOADS_CONDITION = threading.Condition(_LIVE_DOWNLOADS_LOCK)
_DOWNLOAD_SHUTDOWN_EPOCH = 0
_DOWNLOAD_TERMINATORS = 0
_DOWNLOAD_TERMINATOR_TOKENS: set[object] = set()
_DOWNLOAD_LAUNCHES = 0
_DOWNLOAD_LAUNCH_TOKENS: set[object] = set()
_DOWNLOAD_LAUNCH_OWNERS: dict[
    object,
    tuple[int, list[subprocess.Popen[str] | None]],
] = {}
_DOWNLOAD_SHUTTING_DOWN = False


def _reserve_download_launch(
    token: object,
    owner: list[subprocess.Popen[str] | None],
) -> int:
    """Reserve one launch and publish ownership before a child can exist."""
    global _DOWNLOAD_LAUNCHES
    try:
        with _LIVE_DOWNLOADS_CONDITION:
            if (
                _DOWNLOAD_TERMINATOR_TOKENS
                or _DOWNLOAD_TERMINATORS
                or _DOWNLOAD_SHUTTING_DOWN
            ):
                raise AudioError("download interrupted by shutdown")
            launch_epoch = _DOWNLOAD_SHUTDOWN_EPOCH
            _DOWNLOAD_LAUNCH_OWNERS[token] = (threading.get_ident(), owner)
            _DOWNLOAD_LAUNCH_TOKENS.add(token)
            _DOWNLOAD_LAUNCHES = len(_DOWNLOAD_LAUNCH_OWNERS)
        return launch_epoch
    except BaseException as primary_error:
        try:
            _release_download_launch(token)
        except BaseException as cleanup_error:
            with contextlib.suppress(AttributeError):
                primary_error.add_note(
                    "reservation cleanup also raised "
                    f"{type(cleanup_error).__name__}"
                )
        raise


def _release_download_launch(token: object) -> None:
    """Release a launch reservation safely even when cleanup retries."""
    global _DOWNLOAD_LAUNCHES
    with _LIVE_DOWNLOADS_CONDITION:
        _DOWNLOAD_LAUNCH_OWNERS.pop(token, None)
        _DOWNLOAD_LAUNCH_TOKENS.discard(token)
        _DOWNLOAD_LAUNCHES = len(_DOWNLOAD_LAUNCH_OWNERS)
        _LIVE_DOWNLOADS_CONDITION.notify_all()


def _spawn_owned_download_process(
    cmd: list[str],
    owner: list[subprocess.Popen[str] | None],
) -> subprocess.Popen[str]:
    """Spawn while deferring shutdown signals until ownership is durable."""
    blocked = {
        candidate
        for candidate in (
            getattr(signal, "SIGINT", None),
            getattr(signal, "SIGTERM", None),
            getattr(signal, "SIGHUP", None),
        )
        if candidate is not None
    }
    previous_mask = None
    if blocked and hasattr(signal, "pthread_sigmask"):
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, blocked)
    try:
        try:
            proc = subprocess.Popen(  # noqa: S603 - argument array, validated URL
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except FileNotFoundError:
            raise AudioError(f"{cmd[0]} is not installed or not on PATH") from None
        owner[0] = proc
    finally:
        if previous_mask is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
    return proc


def terminate_downloads(*, permanent: bool = False) -> int:
    """Kill every in-flight or durably owned download process group."""
    global _DOWNLOAD_SHUTDOWN_EPOCH, _DOWNLOAD_TERMINATORS
    global _DOWNLOAD_SHUTTING_DOWN, _DOWNLOAD_LAUNCHES
    caller_thread = threading.get_ident()
    terminator_token = object()
    try:
        with _LIVE_DOWNLOADS_CONDITION:
            if permanent:
                _DOWNLOAD_SHUTTING_DOWN = True
            # The token set is authoritative. An asynchronous exception can
            # arrive after set.add() mutates but before the next bytecode; the
            # enclosing finally can still discard this exact token without a
            # fragile "registered" flag or an increment/decrement imbalance.
            _DOWNLOAD_TERMINATOR_TOKENS.add(terminator_token)
            _DOWNLOAD_TERMINATORS = len(_DOWNLOAD_TERMINATOR_TOKENS)
            _DOWNLOAD_SHUTDOWN_EPOCH += 1

            # A Python signal handler runs on the interrupted main thread. Waiting
            # for that thread's own reservation would deadlock the frame that must
            # release it. Ownership is published before Popen, so the handler can
            # adopt any already-created child and retire its token itself.
            pending_downloads: list[subprocess.Popen] = []
            caller_tokens: list[object] = []
            for token, (owner_thread, owner) in tuple(
                _DOWNLOAD_LAUNCH_OWNERS.items()
            ):
                if owner[0] is not None:
                    pending_downloads.append(owner[0])
                if owner_thread == caller_thread:
                    caller_tokens.append(token)
            for token in caller_tokens:
                _DOWNLOAD_LAUNCH_OWNERS.pop(token, None)
                _DOWNLOAD_LAUNCH_TOKENS.discard(token)
            _DOWNLOAD_LAUNCHES = len(_DOWNLOAD_LAUNCH_OWNERS)

            downloads: list[subprocess.Popen] = []
            seen: set[int] = set()
            for proc in (*_LIVE_DOWNLOADS, *pending_downloads):
                if id(proc) in seen:
                    continue
                seen.add(id(proc))
                downloads.append(proc)
            _LIVE_DOWNLOADS_CONDITION.notify_all()

        killed = 0
        groups: list[tuple[subprocess.Popen, int]] = []
        for proc in downloads:
            try:
                group = os.getpgid(proc.pid)
            except (OSError, ProcessLookupError):
                # start_new_session=True makes the original leader PID the
                # durable group ID even after that leader has exited.
                group = proc.pid
            groups.append((proc, group))

        # Signal every group before waiting on any one process. Otherwise one
        # stuck process serialises shutdown and leaves the rest downloading.
        for _, group in groups:
            try:
                os.killpg(group, signal.SIGKILL)
                killed += 1
            except (OSError, ProcessLookupError):
                pass

        for proc, _ in groups:
            reaped = False
            try:
                proc.wait(timeout=5)
                reaped = True
            except (subprocess.TimeoutExpired, OSError):
                reaped = proc.poll() is not None
            for stream in (proc.stdout, proc.stderr, proc.stdin):
                if stream is not None:
                    with contextlib.suppress(OSError, ValueError):
                        stream.close()
            if not reaped:
                continue
            with _LIVE_DOWNLOADS_LOCK:
                _LIVE_DOWNLOADS.discard(proc)
        with _LIVE_DOWNLOADS_CONDITION:
            while _DOWNLOAD_LAUNCH_OWNERS:
                _LIVE_DOWNLOADS_CONDITION.wait()
        return killed
    finally:
        with _LIVE_DOWNLOADS_CONDITION:
            _DOWNLOAD_TERMINATOR_TOKENS.discard(terminator_token)
            _DOWNLOAD_TERMINATORS = len(_DOWNLOAD_TERMINATOR_TOKENS)
            _LIVE_DOWNLOADS_CONDITION.notify_all()


@contextlib.contextmanager
def _download_lock(url: str, start: float | None, duration: float | None):
    """One download per VOD, machine-wide.

    Two processes downloading the same VOD is not a race the cache can fix:
    both write into the same working directory, both call the same ffmpeg
    output path, and both fail. It happened three times tonight — a watcher
    retry overlapping its own earlier attempt, and later a manual run
    overlapping the watcher — and each collision was logged only as
    "pipeline failed", which reads like a bad VOD rather than self-inflicted.

    The waiter does not re-download: it blocks until the holder finishes and
    then finds the finished audio in the cache.
    """
    AUDIO_CACHE.mkdir(parents=True, exist_ok=True)
    lock_path = AUDIO_CACHE / f"{_cache_key(url, start, duration)}.lock"
    handle = open(lock_path, "a+")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
        except OSError:
            pass                       # a broken lock must not block the run
        yield
    finally:
        try:
            fcntl.flock(handle, fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def download_audio(
    vod_url: str,
    dest_dir: Path,
    timeout_seconds: int = 7200,
    ytdlp_bin: str = "yt-dlp",
    section_start: float | None = None,
    section_duration: float | None = None,
    skip_transcode: bool = True,
    require_cache: bool = False,
) -> Path:
    """Download public VOD audio as MP3. Returns the source file path.

    `section_start`/`section_duration` fetch only part of the VOD. That is for
    auditing a specific moment and for bounded testing; the caller must add
    `section_start` back as an absolute offset so timestamps stay VOD-absolute.
    """
    url = validate_vod_url(vod_url)
    dest_dir.mkdir(parents=True, exist_ok=True)

    # A downloaded section never changes, so keep it. Re-running a VOD — to
    # retry a failed selection, or to re-transcribe after a fix — reuses the
    # cached section under the per-key lock below.
    output_template = str(dest_dir / "source.%(ext)s")

    cmd = [
        ytdlp_bin,
        "--no-playlist",
        "--no-progress",
        "--no-warnings",
        "-f", "bestaudio/best",
        "-o", output_template,
    ]
    if YOUTUBE_URL_ALLOWLIST.match(url):
        # Current YouTube extraction requires an external JS runtime for its
        # player challenge. The Railway image installs Node plus yt-dlp's EJS
        # component; without this, every curated fast-lane download fails before
        # transcription and the morning deck silently loses the entire source.
        cmd[1:1] = ["--js-runtimes", "node"]
        # YOUTUBE 403s THE DEFAULT CLIENT IN BURSTS.
        #
        # 27 September 2026: three clips from AloneVal downloaded and the
        # fourth answered "HTTP Error 403: Forbidden" on every attempt, an hour
        # apart, while the same URL played fine in a browser. The default web
        # client is the one being refused; the embedded-player client serves
        # the same audio. ios offers no audio-only format and tv asks for a
        # page reload, so this is the one worth carrying.
        cmd[1:1] = ["--extractor-args", "youtube:player_client=web_embedded"]
        # Listing "default,web_embedded" is not a fallback: yt-dlp fails on the
        # default client before it reaches the second, so the 403 came back
        # unchanged. The embedded client alone is what downloads.

    # Do NOT re-encode to MP3 here. Twitch serves AAC audio that ffmpeg can
    # copy straight through; transcoding it costs 15x the wall time (52.7s vs
    # 3.5s for a 15-minute section, measured). On a 5-hour VOD that is ~1,100s
    # of pure CPU re-encode, which is what pushed every download past the
    # 1200s timeout and produced 24 consecutive pipeline failures with no
    # cards. The pipeline chunks and converts downstream anyway, so the MP3
    # step here was buying nothing.
    if not skip_transcode:
        cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "5"]

    if section_start is not None:
        end = (
            section_start + section_duration
            if section_duration is not None
            else section_start + 600
        )
        # Do NOT add --force-keyframes-at-cuts. yt-dlp documents that it
        # re-encodes; on the same 10-minute Twitch audio section it took
        # 13.13s versus 2.72s for stream copy (4.8x), while output duration
        # differed by only 0.004s. This is audio-only and split_audio re-encodes
        # it to 16 kHz downstream anyway, so video keyframes buy nothing.
        cmd += ["--download-sections", f"*{float(section_start):.0f}-{float(end):.0f}"]
        # The VOD's length, printed before the download starts, so a section that runs past
        # the end of the VOD is not mistaken for a short download. --print implies --quiet only.
        cmd += ["--print", "before_dl:%(duration)s", "--no-simulate"]
        if VOD_URL_ALLOWLIST.match(url):
            # A segment ffmpeg cannot open is skipped without a word unless it may retry.
            # Retries cover a one-off network error; a muted run that never serves is still
            # caught by the length check below.
            #
            # -live_start_index 0: a stream still on air has a playlist with no end, which ffmpeg
            # reads as live and starts three segments from its END. Measured on 20 Dec 2026 on a
            # live Twitch VOD: a section from second 0 came back as the live edge, captured in real
            # time (720 s took 703 s), and one from second 600 landed 5.4 s off. With this option the
            # same sections read from the recording's start, exact to the sample, in 11.5 s and
            # 2.8 s. A finished VOD's playlist ends, and ffmpeg ignores the option for it.
            cmd += ["--downloader-args", "ffmpeg_i:-seg_max_retry 3 -live_start_index 0"]

    cmd.append(url)

    # One download per VOD, machine-wide. Two processes pulling the same VOD
    # write to the same paths and both fail; this blocks the second until the
    # first finishes, and the re-check below then finds its output.
    with _download_lock(url, section_start, section_duration):
        cached = _cached_audio(url, section_start, section_duration, check_length=True)
        if cached is not None:
            log.info("using cached audio for %s (%.1f MB)", url,
                     cached.stat().st_size / 1e6)
            return _materialize_cached_audio(cached, dest_dir)
        if X_POST_URL_ALLOWLIST.match(url):
            raise AudioError("an X post is read only from its inbox copy, and none is cached")

        log.info("downloading audio for %s", url)
        # yt-dlp spawns ffmpeg as a grandchild. subprocess.run(timeout=...) kills
        # only yt-dlp, so the orphaned ffmpeg keeps the stdout pipe open and the
        # capture blocks long past the deadline — a 420s timeout took 41 minutes
        # to return, and the ffmpeg was still running (reparented to PID 1) hours
        # later holding three TCP connections.
        #
        # start_new_session puts the whole download in its own process group so
        # the timeout can kill every part of it.
        launch_token = object()
        proc_owner: list[subprocess.Popen[str] | None] = [None]
        proc = None
        reaped: bool | None = None
        primary_error: BaseException | None = None
        cleanup_errors: list[BaseException] = []
        try:
            # Reservation and every following bytecode share this lifecycle
            # guard. An asynchronous interruption after the helper returns but
            # before caller assignment must still release its token.
            launch_epoch = _reserve_download_launch(launch_token, proc_owner)
            proc = _spawn_owned_download_process(cmd, proc_owner)
            with _LIVE_DOWNLOADS_CONDITION:
                launched_during_shutdown = (
                    bool(_DOWNLOAD_TERMINATORS)
                    or _DOWNLOAD_SHUTTING_DOWN
                    or launch_epoch != _DOWNLOAD_SHUTDOWN_EPOCH
                )
                if not launched_during_shutdown:
                    _LIVE_DOWNLOADS.add(proc)
            if launched_during_shutdown:
                raise AudioError("download interrupted by shutdown")
            _release_download_launch(launch_token)

            # Keep every bytecode after Popen inside this lifecycle guard. A
            # signal in the tiny hand-off between launch and communicate must
            # still kill the process group rather than orphan yt-dlp/ffmpeg.
            reaped = False
            try:
                stdout, stderr = proc.communicate(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                raise AudioError(
                    f"download timed out after {timeout_seconds}s"
                ) from None

            if proc.returncode != 0:
                raise AudioError(
                    f"yt-dlp failed (exit {proc.returncode}): {_sanitize(stderr)}"
                )

            produced = sorted(dest_dir.glob("source.*"))
            audio = next((p for p in produced if p.suffix.lower() == ".mp3"), None)
            if audio is None:
                audio = next(iter(produced), None)
            if audio is None or not audio.exists() or audio.stat().st_size == 0:
                raise AudioError("download produced no audio file")

            log.info("downloaded %.1f MB", audio.stat().st_size / 1e6)
            vod_seconds = None
            if section_start is not None:
                vod_seconds = _vod_seconds_printed(stdout)
                short = _section_shortfall(audio, float(section_start), section_duration,
                                           vod_seconds)
                if short > SECTION_SHORTFALL_SECONDS:
                    # Never cached: the next attempt downloads again instead of reusing it.
                    raise AudioError(
                        f"download came out {short:.0f}s short: HLS segments were skipped")
            cached = _store_audio(url, section_start, section_duration, audio)
            if cached and section_start is not None and vod_seconds:
                with contextlib.suppress(OSError):
                    (AUDIO_CACHE / f"{_cache_key(url, section_start, section_duration)}.vodseconds"
                     ).write_text(f"{vod_seconds}")
            if require_cache and not cached:
                raise AudioError("storage capacity held")
            return audio
        except BaseException as exc:
            primary_error = exc
            owned_proc = proc if proc is not None else proc_owner[0]
            if owned_proc is not None and owned_proc.poll() is None:
                try:
                    reaped = _kill_process_group(owned_proc)
                except BaseException as cleanup_error:
                    cleanup_errors.append(cleanup_error)
            raise
        finally:
            # Every cleanup stage is best-effort and idempotent. Secondary
            # cleanup failures are retained as notes but never replace the
            # timeout, AudioError, or interruption that caused unwinding.
            active_error = primary_error if primary_error is not None else sys.exception()
            try:
                _release_download_launch(launch_token)
            except BaseException as cleanup_error:
                cleanup_errors.append(cleanup_error)

            owned_proc = proc if proc is not None else proc_owner[0]
            for _ in range(2):
                if owned_proc is None or reaped:
                    break
                try:
                    reaped = _kill_process_group(owned_proc)
                except BaseException as cleanup_error:
                    cleanup_errors.append(cleanup_error)
            if owned_proc is not None and not reaped:
                cleanup_errors.append(
                    AudioError("download process group remained unreaped")
                )

            if owned_proc is not None and reaped:
                for _ in range(2):
                    try:
                        with _LIVE_DOWNLOADS_LOCK:
                            _LIVE_DOWNLOADS.discard(owned_proc)
                        break
                    except BaseException as cleanup_error:
                        cleanup_errors.append(cleanup_error)

            for _ in range(2):
                try:
                    _release_download_launch(launch_token)
                    break
                except BaseException as cleanup_error:
                    cleanup_errors.append(cleanup_error)

            if active_error is not None:
                for cleanup_error in cleanup_errors:
                    with contextlib.suppress(AttributeError):
                        active_error.add_note(
                            "download cleanup also raised "
                            f"{type(cleanup_error).__name__}"
                        )
            elif cleanup_errors:
                cleanup_error = cleanup_errors[0]
                if isinstance(
                    cleanup_error, (KeyboardInterrupt, SystemExit, GeneratorExit)
                ):
                    raise cleanup_error
                raise AudioError("download cleanup failed") from cleanup_error


def probe_duration(path: Path, ffprobe_bin: str = "ffprobe") -> float:
    """Media duration in seconds via ffprobe."""
    cmd = [
        ffprobe_bin, "-v", "error",
        "-show_entries", "format=duration",
        "-of", "json",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        raise AudioError(f"ffprobe unavailable: {type(exc).__name__}") from None
    if proc.returncode != 0:
        raise AudioError(f"ffprobe failed: {_sanitize(proc.stderr)}")
    try:
        return float(json.loads(proc.stdout)["format"]["duration"])
    except (KeyError, ValueError, json.JSONDecodeError):
        raise AudioError("ffprobe returned no usable duration") from None


def split_audio(
    source: Path,
    dest_dir: Path,
    chunk_seconds: int = 1170,
    overlap_seconds: int = 15,
    ffmpeg_bin: str = "ffmpeg",
) -> list[Chunk]:
    """Cut mono 16 kHz MP3 chunks with a deliberate overlap.

    Each chunk is produced by its own seek, so its offset is exact and known
    rather than inferred. The overlap means a quote spanning a boundary appears
    whole in at least one chunk (gap #12); duplicates are removed later by
    matching.merge_overlapping_words / dedupe_matches.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    total = probe_duration(source)
    if total <= 0:
        raise AudioError("source audio has zero duration")

    stride = max(1, chunk_seconds - max(0, overlap_seconds))
    chunks: list[Chunk] = []
    index = 0
    offset = 0.0

    while offset < total:
        length = min(float(chunk_seconds), total - offset)
        # A sliver at the end is already covered by the previous chunk's overlap.
        if length < 1.0 and chunks:
            break
        out_path = dest_dir / f"chunk-{index:04d}.mp3"
        cmd = [
            ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{offset:.3f}",
            "-t", f"{length:.3f}",
            "-i", str(source),
            "-ac", "1",
            "-ar", "16000",
            "-b:a", "48k",
            str(out_path),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, check=False)
        except subprocess.TimeoutExpired:
            raise AudioError(f"ffmpeg timed out on chunk {index}") from None
        except FileNotFoundError:
            raise AudioError(f"{ffmpeg_bin} is not installed or not on PATH") from None
        if proc.returncode != 0:
            raise AudioError(f"ffmpeg failed on chunk {index}: {_sanitize(proc.stderr)}")
        if not out_path.exists() or out_path.stat().st_size == 0:
            raise AudioError(f"ffmpeg produced no output for chunk {index}")

        # Measure what was actually written rather than trusting the request.
        try:
            actual = probe_duration(out_path)
        except AudioError:
            actual = length

        chunks.append(
            Chunk(
                index=index,
                path=out_path,
                offset_seconds=round(offset, 3),
                duration_seconds=round(actual, 3),
            )
        )
        index += 1
        offset += stride

    if not chunks:
        raise AudioError("no chunks were produced")
    log.info("split into %d chunks (%.2f h)", len(chunks), total / 3600)
    return chunks


def ensure_tools(ytdlp_bin: str = "yt-dlp", ffmpeg_bin: str = "ffmpeg") -> list[str]:
    """Names of required external tools that are missing from PATH."""
    missing = []
    for tool in (ytdlp_bin, ffmpeg_bin, "ffprobe"):
        if shutil.which(tool) is None:
            missing.append(tool)
    return missing


def audio_hours(source: Path) -> float:
    """Measured audio hours — the real number behind run statistics (gap #7)."""
    try:
        return round(probe_duration(source) / 3600.0, 4)
    except AudioError:
        return 0.0


def file_size_mb(path: Path) -> float:
    with contextlib.suppress(OSError):
        return round(os.path.getsize(path) / 1e6, 2)
    return 0.0
