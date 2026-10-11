"""A download timeout has to actually stop the download.

The first unattended night failed on this. TenZ streamed 11 hours of VALORANT,
the watcher correctly waited for him to go offline, and then:

    09:07:38 processing tenz (2862730447)
    09:49:02 pipeline failed: download timed out after 420s

Forty-one minutes for a seven-minute timeout, and no cards.

yt-dlp does not fetch the media itself — it spawns ffmpeg. subprocess.run's
timeout kills only the direct child, so the orphaned ffmpeg kept the inherited
stdout pipe open and communicate() went on waiting for EOF. The ffmpeg was
still alive hours later, reparented to PID 1, holding three TCP connections to
Twitch's CDN.

The fix is start_new_session plus killpg, so the timeout takes down the whole
download. Verified against a real spawned grandchild, not a mock: with a plain
kill the grandchild survives; with the group kill it does not.
"""

from __future__ import annotations

import contextlib
import dis
import io
import inspect
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import audio
from audio import _kill_process_group

# A parent that spawns a long-lived grandchild sharing its stdout, exactly the
# shape yt-dlp + ffmpeg makes.
SPAWNS_A_GRANDCHILD = """
import subprocess, time
g = subprocess.Popen(["sleep", "600"])
print("spawned", g.pid, flush=True)
time.sleep(600)
"""

# Same group, but the descendant ignores TERM and closes the tracked pipes.
# EOF from the leader therefore cannot be treated as proof that the group died.
SPAWNS_A_TERM_IGNORING_GRANDCHILD = r"""
import os, signal, subprocess, sys, time
child_code = '''
import os, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
os.kill(os.getpid(), signal.SIGSTOP)
time.sleep(600)
'''
g = subprocess.Popen(
    [sys.executable, '-c', child_code],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
os.waitpid(g.pid, os.WUNTRACED)
os.kill(g.pid, signal.SIGCONT)
print('spawned', g.pid, flush=True)
time.sleep(600)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _start():
    proc = subprocess.Popen(
        [sys.executable, "-c", SPAWNS_A_GRANDCHILD],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        start_new_session=True,
    )
    grandchild = int(proc.stdout.readline().split()[1])
    return proc, grandchild


def test_the_grandchild_dies_with_the_download():
    """The orphaned ffmpeg is what held the pipe open for 41 minutes."""
    proc, grandchild = _start()
    assert _alive(grandchild)

    _kill_process_group(proc)
    time.sleep(0.7)

    assert not _alive(grandchild), "ffmpeg survived the timeout"
    assert proc.poll() is not None, "yt-dlp survived the timeout"


def test_killing_returns_promptly():
    """It must not itself block; that was the original symptom."""
    proc, grandchild = _start()
    started = time.monotonic()
    _kill_process_group(proc)
    assert time.monotonic() - started < 6

    if _alive(grandchild):
        os.kill(grandchild, signal.SIGKILL)


def test_an_already_dead_process_is_not_an_error():
    proc, grandchild = _start()
    proc.kill()
    proc.wait()
    _kill_process_group(proc)          # must not raise
    if _alive(grandchild):
        os.kill(grandchild, signal.SIGKILL)


def test_a_dead_parent_still_kills_its_process_group():
    """ffmpeg may outlive yt-dlp, so the vanished group leader is not success."""
    proc, grandchild = _start()
    group = os.getpgid(proc.pid)
    try:
        proc.kill()                    # kill yt-dlp only; leave ffmpeg alive
        proc.wait(timeout=10)
        assert _alive(grandchild)

        _kill_process_group(proc)
        time.sleep(0.7)

        assert not _alive(grandchild), (
            "the grandchild survived because its group leader had already exited")
    finally:
        try:
            os.killpg(group, signal.SIGKILL)
        except OSError:
            pass
        for stream in (proc.stdout, proc.stderr):
            if stream is not None and not stream.closed:
                stream.close()


def test_term_ignoring_descendant_is_killed_after_leader_closes_its_pipes():
    proc = subprocess.Popen(
        [sys.executable, "-c", SPAWNS_A_TERM_IGNORING_GRANDCHILD],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        start_new_session=True,
    )
    group = os.getpgid(proc.pid)
    grandchild = int(proc.stdout.readline().split()[1])
    try:
        _kill_process_group(proc)
        time.sleep(0.7)
        assert not _alive(grandchild), (
            "SIGTERM ended the leader but its TERM-ignoring descendant survived")
    finally:
        try:
            os.killpg(group, signal.SIGKILL)
        except OSError:
            pass
        for stream in (proc.stdout, proc.stderr):
            if stream is not None and not stream.closed:
                stream.close()


def test_the_download_runs_in_its_own_group():
    """Without this the group kill would take down the pipeline too."""
    proc, grandchild = _start()
    try:
        assert os.getpgid(proc.pid) != os.getpgid(os.getpid())
    finally:
        _kill_process_group(proc)
        if _alive(grandchild):
            os.kill(grandchild, signal.SIGKILL)


def test_download_audio_uses_a_new_session():
    """Pinned in source: losing start_new_session silently restores the bug."""
    import audio
    text = Path(audio.__file__).read_text(encoding="utf-8")
    body = text.split('"""', 2)[-1]
    assert "start_new_session=True" in body
    assert "_kill_process_group" in body


def test_registration_interrupt_kills_the_launched_process(monkeypatch, tmp_path):
    class Process:
        pid = 424242
        returncode = None
        stdout = io.StringIO()
        stderr = io.StringIO()
        stdin = None

        def poll(self):
            return self.returncode

    class ExplodingRegistry(set):
        def add(self, value):
            raise KeyboardInterrupt

    proc = Process()
    killed = []
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", ExplodingRegistry())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)

    def kill_process(candidate):
        candidate.returncode = -9
        killed.append(candidate)
        return True

    monkeypatch.setattr(audio, "_kill_process_group", kill_process)
    with pytest.raises(KeyboardInterrupt):
        audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")

    assert killed == [proc]
    assert audio._DOWNLOAD_LAUNCHES == 0


def test_unreaped_timed_out_download_remains_registered(monkeypatch, tmp_path):
    class Stuck:
        pid = 424242
        returncode = None
        stdout = io.StringIO()
        stderr = io.StringIO()
        stdin = None

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(["yt-dlp"], timeout or 0)

        def poll(self):
            return None

    proc = Stuck()
    audio._LIVE_DOWNLOADS.clear()
    audio._DOWNLOAD_SHUTTING_DOWN = False
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(audio, "_kill_process_group", lambda child: False)

    try:
        with pytest.raises(audio.AudioError, match="timed out"):
            audio.download_audio(
                "https://www.twitch.tv/videos/123456",
                tmp_path / "work",
                timeout_seconds=1,
            )
        assert proc in audio._LIVE_DOWNLOADS
    finally:
        audio._LIVE_DOWNLOADS.clear()


def test_interrupt_while_releasing_launch_guard_kills_process(monkeypatch, tmp_path):
    class Process:
        pid = 424242
        returncode = None
        stdout = io.StringIO()
        stderr = io.StringIO()
        stdin = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            raise AssertionError("download must not start after launch interruption")

    class InterruptingCondition:
        def __init__(self):
            self.entries = 0

        def __enter__(self):
            self.entries += 1
            if self.entries == 3:
                raise KeyboardInterrupt
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def notify_all(self):
            pass

    proc = Process()
    registry = set()
    killed = []
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", registry)
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS_CONDITION", InterruptingCondition())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)

    def kill_process(candidate):
        candidate.returncode = -signal.SIGKILL
        killed.append(candidate)
        return True

    monkeypatch.setattr(audio, "_kill_process_group", kill_process)

    with pytest.raises(KeyboardInterrupt):
        audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")

    assert killed == [proc]
    assert audio._DOWNLOAD_LAUNCHES == 0
    assert proc not in registry


def test_interrupt_during_download_kills_and_unregisters_process(monkeypatch, tmp_path):
    class Process:
        pid = 424242
        returncode = None
        stdout = io.StringIO()
        stderr = io.StringIO()
        stdin = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            raise KeyboardInterrupt

    proc = Process()
    registry = set()
    killed = []
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", registry)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", set())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)

    def kill_process(candidate):
        candidate.returncode = -signal.SIGKILL
        killed.append(candidate)
        return True

    monkeypatch.setattr(audio, "_kill_process_group", kill_process)

    with pytest.raises(KeyboardInterrupt):
        audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")

    assert killed == [proc]
    assert proc not in registry


def test_interrupt_while_reserving_launch_releases_token(monkeypatch, tmp_path):
    class InterruptingCondition:
        def __init__(self):
            self.exits = 0

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            self.exits += 1
            if self.exits == 1:
                raise KeyboardInterrupt
            return False

        def notify_all(self):
            pass

    launch_tokens = set()
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", launch_tokens)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS_CONDITION", InterruptingCondition())
    monkeypatch.setattr(
        audio.subprocess,
        "Popen",
        lambda *a, **k: pytest.fail("Popen must not run without a reservation"),
    )

    with pytest.raises(KeyboardInterrupt):
        audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")

    assert launch_tokens == set()
    assert audio._DOWNLOAD_LAUNCHES == 0


def test_reservation_cleanup_failure_does_not_replace_primary_interrupt(
    monkeypatch, tmp_path
):
    class InterruptingCondition:
        def __init__(self):
            self.exits = 0

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            self.exits += 1
            if self.exits == 1:
                raise KeyboardInterrupt("primary reservation interruption")
            return False

        def notify_all(self):
            pass

    launch_tokens = set()
    original_release = audio._release_download_launch
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", launch_tokens)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_OWNERS", {})
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS_CONDITION", InterruptingCondition())
    monkeypatch.setattr(
        audio.subprocess,
        "Popen",
        lambda *a, **k: pytest.fail("Popen must not run without a reservation"),
    )

    def release_then_fail(token):
        original_release(token)
        raise RuntimeError("secondary reservation cleanup failure")

    monkeypatch.setattr(audio, "_release_download_launch", release_then_fail)

    with pytest.raises(KeyboardInterrupt, match="primary reservation interruption"):
        audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")

    assert launch_tokens == set()


def test_group_cleanup_escalates_if_term_communicate_stream_is_closed(monkeypatch):
    class Process:
        pid = 424242
        returncode = None
        stdout = io.StringIO()
        stderr = io.StringIO()
        stdin = None

        def __init__(self):
            self.communicate_calls = 0

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            self.communicate_calls += 1
            if self.communicate_calls == 1:
                raise ValueError("I/O operation on closed file")
            return "", ""

        def kill(self):
            self.returncode = -signal.SIGKILL

    proc = Process()
    signals = []
    monkeypatch.setattr(audio.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(
        audio.os,
        "killpg",
        lambda group, sent_signal: signals.append(sent_signal),
    )

    assert audio._kill_process_group(proc) is True  # type: ignore[arg-type]
    assert signals == [signal.SIGTERM, signal.SIGKILL]
    assert proc.communicate_calls == 2


def test_interrupt_between_launch_and_communicate_is_contained(monkeypatch, tmp_path):
    class Process:
        pid = 424242
        returncode = None
        stdout = io.StringIO()
        stderr = io.StringIO()
        stdin = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            raise AssertionError("trace interruption should run first")

    proc = Process()
    registry = set()
    killed = []
    source, first_line = inspect.getsourcelines(audio.download_audio)
    interrupt_line = next(
        first_line + index
        for index, line in enumerate(source)
        if line.strip() == "reaped = False"
    )

    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", registry)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", set())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)

    def kill_process(candidate):
        candidate.returncode = -signal.SIGKILL
        killed.append(candidate)
        return True

    def interrupt(frame, event, arg):
        if (
            event == "line"
            and frame.f_code is audio.download_audio.__code__
            and frame.f_lineno == interrupt_line
        ):
            sys.settrace(None)
            raise KeyboardInterrupt
        return interrupt

    monkeypatch.setattr(audio, "_kill_process_group", kill_process)
    sys.settrace(interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")
    finally:
        sys.settrace(None)

    assert killed == [proc]
    assert proc not in registry


def test_interrupt_after_launch_reservation_releases_token(monkeypatch, tmp_path):
    """A signal after reservation but before caller assignment cannot leak."""
    launch_tokens = set()
    original_reserve = audio._reserve_download_launch

    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", launch_tokens)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)

    def reserve_then_interrupt(*args, **kwargs):
        original_reserve(*args, **kwargs)
        raise KeyboardInterrupt("probe before reservation tuple assignment")

    monkeypatch.setattr(audio, "_reserve_download_launch", reserve_then_interrupt)
    monkeypatch.setattr(
        audio.subprocess,
        "Popen",
        lambda *a, **k: pytest.fail("Popen must not run after reservation interruption"),
    )

    with pytest.raises(KeyboardInterrupt, match="reservation tuple assignment"):
        audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")

    assert launch_tokens == set()
    assert audio._DOWNLOAD_LAUNCHES == 0


def test_interrupt_after_reservation_try_is_still_inside_lifecycle_guard(
    monkeypatch, tmp_path
):
    """The post-reservation bytecode cannot sit outside token cleanup."""
    launch_tokens = set()
    instructions = list(dis.get_instructions(audio.download_audio))
    reserve_store = next(
        index
        for index, instruction in enumerate(instructions)
        if instruction.opname == "STORE_FAST" and instruction.argval == "launch_epoch"
    )
    target_offset = instructions[reserve_store + 1].offset

    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", launch_tokens)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(
        audio.subprocess,
        "Popen",
        lambda *a, **k: pytest.fail("Popen must not run after reservation interruption"),
    )

    def interrupt(frame, event, arg):
        if event == "call" and frame.f_code is audio.download_audio.__code__:
            frame.f_trace_opcodes = True
            return interrupt
        if (
            event == "opcode"
            and frame.f_code is audio.download_audio.__code__
            and frame.f_lasti == target_offset
        ):
            sys.settrace(None)
            raise KeyboardInterrupt("probe after reservation try")
        return interrupt

    sys.settrace(interrupt)
    try:
        with pytest.raises(KeyboardInterrupt, match="after reservation try"):
            audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")
    finally:
        sys.settrace(None)

    assert launch_tokens == set()
    assert audio._DOWNLOAD_LAUNCHES == 0


def test_interrupt_during_final_release_still_cleans_process_and_token(
    monkeypatch, tmp_path
):
    """One cleanup interruption cannot skip group reaping or token release."""
    class Process:
        pid = 424242
        returncode = 0

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            return "", ""

    proc = Process()
    registry = set()
    launch_tokens = set()
    killed = []
    release_calls = 0
    original_release = audio._release_download_launch
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "source.webm").write_bytes(b"audio")

    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", registry)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", launch_tokens)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(audio, "_store_audio", lambda *a, **k: True)

    def interrupting_release(token):
        nonlocal release_calls
        release_calls += 1
        if release_calls == 2:
            raise KeyboardInterrupt("probe during final release")
        return original_release(token)

    def kill_process(candidate):
        candidate.returncode = -signal.SIGKILL
        killed.append(candidate)
        return True

    monkeypatch.setattr(audio, "_release_download_launch", interrupting_release)
    monkeypatch.setattr(audio, "_kill_process_group", kill_process)

    with pytest.raises(KeyboardInterrupt, match="during final release"):
        audio.download_audio("https://www.twitch.tv/videos/123", dest)

    assert killed == [proc]
    assert registry == set()
    assert launch_tokens == set()
    assert audio._DOWNLOAD_LAUNCHES == 0
    assert release_calls >= 3


def test_current_thread_shutdown_at_signal_unmask_does_not_wait_on_own_launch(
    monkeypatch, tmp_path
):
    """A pending SIGTERM after Popen ownership becomes durable cannot deadlock."""
    class Process:
        pid = 424242
        returncode = None
        stdout = io.StringIO()
        stderr = io.StringIO()
        stdin = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            raise AssertionError("shutdown must abort before communicate")

        def wait(self, timeout=None):
            self.returncode = -signal.SIGKILL
            return self.returncode

    proc = Process()
    killed = []
    signals = []
    errors = []
    launch_tokens = set()
    launch_owners = {}

    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", set())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", launch_tokens)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_OWNERS", launch_owners, raising=False)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(audio.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(
        audio.os,
        "killpg",
        lambda group, sent_signal: signals.append((group, sent_signal)),
    )

    def kill_process(candidate):
        candidate.returncode = -signal.SIGKILL
        killed.append(candidate)
        return True

    def signal_mask(how, mask):
        if how == signal.SIG_BLOCK:
            return set()
        audio.terminate_downloads(permanent=True)
        return set()

    def run():
        try:
            audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")
        except BaseException as exc:
            errors.append(exc)

    monkeypatch.setattr(audio, "_kill_process_group", kill_process)
    monkeypatch.setattr(audio.signal, "pthread_sigmask", signal_mask)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=0.5)
    finished_without_external_unblock = not thread.is_alive()
    if thread.is_alive():
        with audio._LIVE_DOWNLOADS_CONDITION:
            launch_tokens.clear()
            launch_owners.clear()
            audio._DOWNLOAD_LAUNCHES = 0
            audio._LIVE_DOWNLOADS_CONDITION.notify_all()
        thread.join(timeout=2)
    audio._DOWNLOAD_SHUTTING_DOWN = False

    assert finished_without_external_unblock
    assert not thread.is_alive()
    assert signals == [(proc.pid, signal.SIGKILL)]
    assert killed == [proc]
    assert launch_tokens == set()
    assert launch_owners == {}
    assert audio._DOWNLOAD_TERMINATORS == 0
    assert errors and isinstance(errors[0], audio.AudioError)


def test_current_thread_shutdown_after_reservation_does_not_wait_on_own_token(
    monkeypatch, tmp_path
):
    """A signal before Popen exists must drop its interrupted thread's token."""
    launch_tokens = set()
    launch_owners = {}
    errors = []
    original_reserve = audio._reserve_download_launch

    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", set())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", launch_tokens)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_OWNERS", launch_owners, raising=False)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(
        audio.subprocess,
        "Popen",
        lambda *a, **k: pytest.fail("Popen must not run after shutdown interruption"),
    )

    def reserve_then_shutdown(*args, **kwargs):
        epoch = original_reserve(*args, **kwargs)
        audio.terminate_downloads(permanent=True)
        raise KeyboardInterrupt("signal after reservation")

    def run():
        try:
            audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")
        except BaseException as exc:
            errors.append(exc)

    monkeypatch.setattr(audio, "_reserve_download_launch", reserve_then_shutdown)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=0.5)
    finished_without_external_unblock = not thread.is_alive()
    if thread.is_alive():
        with audio._LIVE_DOWNLOADS_CONDITION:
            launch_tokens.clear()
            launch_owners.clear()
            audio._DOWNLOAD_LAUNCHES = 0
            audio._LIVE_DOWNLOADS_CONDITION.notify_all()
        thread.join(timeout=2)
    audio._DOWNLOAD_SHUTTING_DOWN = False

    assert finished_without_external_unblock
    assert not thread.is_alive()
    assert launch_tokens == set()
    assert launch_owners == {}
    assert audio._DOWNLOAD_TERMINATORS == 0
    assert errors and isinstance(errors[0], KeyboardInterrupt)


def test_shutdown_during_token_publication_uses_the_authoritative_owner_registry(
    monkeypatch, tmp_path
):
    """A signal between compatibility-token and owner writes cannot deadlock."""
    launch_owners = {}
    errors = []

    class InterruptAfterAdd(set):
        def add(self, token):
            super().add(token)
            audio.terminate_downloads(permanent=True)
            raise KeyboardInterrupt("signal during token publication")

    launch_tokens = InterruptAfterAdd()
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", set())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", launch_tokens)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_OWNERS", launch_owners)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(
        audio.subprocess,
        "Popen",
        lambda *a, **k: pytest.fail("Popen must not run after publication interrupt"),
    )

    def run():
        try:
            audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=0.5)
    finished_without_external_unblock = not thread.is_alive()
    if thread.is_alive():
        with audio._LIVE_DOWNLOADS_CONDITION:
            launch_tokens.clear()
            launch_owners.clear()
            audio._DOWNLOAD_LAUNCHES = 0
            audio._LIVE_DOWNLOADS_CONDITION.notify_all()
        thread.join(timeout=2)
    audio._DOWNLOAD_SHUTTING_DOWN = False

    assert finished_without_external_unblock
    assert not thread.is_alive()
    assert launch_tokens == set()
    assert launch_owners == {}
    assert audio._DOWNLOAD_TERMINATORS == 0
    assert errors and isinstance(errors[0], KeyboardInterrupt)


def test_success_cleanup_failure_is_reported_as_audio_error(monkeypatch, tmp_path):
    class Process:
        pid = 424242
        returncode = 0
        stdout = None
        stderr = None
        stdin = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            (tmp_path / "work" / "source.m4a").write_bytes(b"audio")
            return "", ""

    proc = Process()
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(
        audio,
        "_kill_process_group",
        lambda candidate: (_ for _ in ()).throw(RuntimeError("cleanup exploded")),
    )

    try:
        with pytest.raises(audio.AudioError, match="download cleanup failed") as caught:
            audio.download_audio(
                "https://www.twitch.tv/videos/123456",
                tmp_path / "work",
                timeout_seconds=1,
            )
        assert isinstance(caught.value.__cause__, RuntimeError)
        assert proc in audio._LIVE_DOWNLOADS
    finally:
        audio._LIVE_DOWNLOADS.discard(proc)


def test_success_with_unreaped_group_is_reported_as_cleanup_failure(
        monkeypatch, tmp_path):
    class Process:
        pid = 424242
        returncode = 0
        stdout = None
        stderr = None
        stdin = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            (tmp_path / "work" / "source.m4a").write_bytes(b"audio")
            return "", ""

    proc = Process()
    registry = set()
    attempts = []
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", registry)
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(audio, "_store_audio", lambda *a, **k: True)

    def leave_unreaped(candidate):
        attempts.append(candidate)
        return False

    monkeypatch.setattr(audio, "_kill_process_group", leave_unreaped)

    with pytest.raises(audio.AudioError, match="download cleanup failed") as caught:
        audio.download_audio(
            "https://www.twitch.tv/videos/123456",
            tmp_path / "work",
            timeout_seconds=1,
        )

    assert isinstance(caught.value.__cause__, audio.AudioError)
    assert "remained unreaped" in str(caught.value.__cause__)
    assert attempts == [proc, proc]
    assert proc in registry


def test_timeout_survives_group_cleanup_failure(monkeypatch, tmp_path):
    class Process:
        pid = 424242
        returncode = None
        stdout = None
        stderr = None
        stdin = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(["yt-dlp"], timeout or 0)

    proc = Process()
    attempts = []
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)

    def fail_cleanup(candidate):
        attempts.append(candidate)
        raise RuntimeError("cleanup exploded")

    monkeypatch.setattr(audio, "_kill_process_group", fail_cleanup)
    try:
        with pytest.raises(audio.AudioError, match="download timed out") as caught:
            audio.download_audio(
                "https://www.twitch.tv/videos/123456",
                tmp_path / "work",
                timeout_seconds=1,
            )
        assert len(attempts) == 3
        assert proc in audio._LIVE_DOWNLOADS
        assert any("cleanup also raised RuntimeError" in note for note in caught.value.__notes__)
    finally:
        audio._LIVE_DOWNLOADS.discard(proc)


def test_cleanup_failure_does_not_replace_primary_timeout(monkeypatch, tmp_path):
    class Process:
        pid = 424242
        returncode = None
        stdout = io.StringIO()
        stderr = io.StringIO()
        stdin = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(["yt-dlp"], timeout or 0)

    proc = Process()
    release_calls = 0
    original_release = audio._release_download_launch
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", set())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", set())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_OWNERS", {}, raising=False)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: proc)

    def release_then_fail(token):
        nonlocal release_calls
        release_calls += 1
        original_release(token)
        if release_calls > 1:
            raise RuntimeError("secondary cleanup failure")

    def kill_process(candidate):
        candidate.returncode = -signal.SIGKILL
        return True

    monkeypatch.setattr(audio, "_release_download_launch", release_then_fail)
    monkeypatch.setattr(audio, "_kill_process_group", kill_process)

    with pytest.raises(audio.AudioError, match="timed out"):
        audio.download_audio(
            "https://www.twitch.tv/videos/123",
            tmp_path / "dest",
            timeout_seconds=1,
        )

    assert release_calls >= 3
    assert audio._DOWNLOAD_LAUNCH_TOKENS == set()


def test_interrupt_before_popen_assignment_reaps_spawned_child(monkeypatch, tmp_path):
    """A child is still owned if caller assignment is interrupted."""
    original_popen = audio.subprocess.Popen
    created = []
    registry = set()
    store_offset = max(
        instruction.offset
        for instruction in dis.get_instructions(audio.download_audio)
        if instruction.opname == "STORE_FAST" and instruction.argval == "proc"
    )

    def fake_popen(*args, **kwargs):
        proc = original_popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        created.append(proc)
        return proc

    def interrupt(frame, event, arg):
        if event == "call" and frame.f_code is audio.download_audio.__code__:
            frame.f_trace_opcodes = True
            return interrupt
        if (
            event == "opcode"
            and frame.f_code is audio.download_audio.__code__
            and frame.f_lasti == store_offset
        ):
            raise KeyboardInterrupt("probe before proc local assignment")
        return interrupt

    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", registry)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", set())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio.subprocess, "Popen", fake_popen)

    sys.settrace(interrupt)
    try:
        with pytest.raises(KeyboardInterrupt, match="proc local assignment"):
            audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")
    finally:
        sys.settrace(None)

    assert created, "test failed to launch a child"
    proc = created[0]
    try:
        assert proc.poll() is not None, "spawned child survived assignment interruption"
        assert proc not in registry
        assert audio._DOWNLOAD_LAUNCH_TOKENS == set()
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.communicate(timeout=5)


def test_successful_leader_exit_does_not_leave_live_descendant(monkeypatch, tmp_path):
    """A zero-exit leader cannot make its surviving process group unowned."""
    original_popen = audio.subprocess.Popen
    registry = set()
    child_pid_path = tmp_path / "child.pid"
    leader_script = tmp_path / "leader.py"
    leader_script.write_text(
        "import pathlib, signal, subprocess, sys\n"
        "child = subprocess.Popen(\n"
        "    [sys.executable, '-c', "
        "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'],\n"
        "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, "
        "stderr=subprocess.DEVNULL,\n"
        ")\n"
        f"pathlib.Path({str(child_pid_path)!r}).write_text(str(child.pid))\n"
    )

    def fake_popen(*args, **kwargs):
        return original_popen(
            [sys.executable, str(leader_script)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )

    def child_is_alive(pid):
        checker = original_popen(
            ["ps", "-o", "stat=", "-p", str(pid)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        status, _ = checker.communicate(timeout=5)
        return bool(status.strip()) and not status.lstrip().startswith("Z")

    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_LIVE_DOWNLOADS", registry)
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", set())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCHES", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)
    monkeypatch.setattr(audio.subprocess, "Popen", fake_popen)

    with pytest.raises(audio.AudioError, match="produced no audio file"):
        audio.download_audio("https://www.twitch.tv/videos/123", tmp_path / "dest")

    child_pid = int(child_pid_path.read_text())
    deadline = time.monotonic() + 2
    while child_is_alive(child_pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    try:
        assert not child_is_alive(child_pid), "leader descendant survived cleanup"
        assert registry == set()
    finally:
        if child_is_alive(child_pid):
            with contextlib.suppress(OSError):
                os.kill(child_pid, signal.SIGKILL)
