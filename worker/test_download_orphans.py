"""Two correct process-group fixes that composed into a bug.

The orphan survived a group kill and I could not see why, because both halves
were individually right:

  * audio.py starts yt-dlp with start_new_session so a download TIMEOUT can
    kill yt-dlp and its ffmpeg grandchild together (the 41-minute hang).
  * live_watch.py starts run_batch with start_new_session so stopping the
    watcher can kill the pipeline.

Each creates its own process group, so the tree is:

    watcher ──killpg──▶ run_batch (group A)   dies
                           └─ yt-dlp (group B)   SURVIVES → PPID 1
                                 └─ ffmpeg

A group kill does not cross a group boundary. launchd unloading the agent left
yt-dlp and ffmpeg running, and the restart's catch-up queued the same VOD, so
two downloads of s0m's stream ran at once and the run failed.

The earlier version of this fix PASSED four tests while failing in production,
because every one of them tested the mechanism (killpg kills a group) rather
than the scenario (stopping the watcher stops the download). These tests build
the real three-level chain and signal it.
"""

from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import audio  # noqa: E402


def alive(pid: int) -> bool:
    """True only if the process is running — a zombie is not alive.

    `ps -p` still lists a killed-but-unreaped child as STAT Z <defunct>, which
    made the first version of these tests report a successful kill as a
    failure.
    """
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                         capture_output=True, text=True)
    if out.returncode != 0:
        return False
    return not out.stdout.strip().startswith("Z")


def test_the_registry_is_bridged_across_the_group_boundary():
    """terminate_downloads() must reach a process in a DIFFERENT group."""
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    audio._LIVE_DOWNLOADS.add(proc)
    try:
        assert alive(proc.pid)
        assert audio.terminate_downloads() == 1
        time.sleep(1)
        assert not alive(proc.pid), "the download outlived terminate_downloads"
    finally:
        try:
            proc.kill()
        except OSError:
            pass
        audio._LIVE_DOWNLOADS.clear()


def test_terminate_downloads_is_safe_when_nothing_is_running():
    audio._LIVE_DOWNLOADS.clear()
    assert audio.terminate_downloads() == 0


def test_terminate_downloads_releases_terminator_state_if_snapshot_is_interrupted(
    monkeypatch,
):
    class InterruptedOwners(dict):
        def items(self):
            raise KeyboardInterrupt("interrupt during shutdown snapshot")

    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_OWNERS", InterruptedOwners())
    monkeypatch.setattr(audio, "_DOWNLOAD_LAUNCH_TOKENS", set())
    terminator_tokens = set()
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATOR_TOKENS", terminator_tokens)
    monkeypatch.setattr(audio, "_DOWNLOAD_TERMINATORS", 0)
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False)

    with pytest.raises(KeyboardInterrupt, match="shutdown snapshot"):
        audio.terminate_downloads()

    assert audio._DOWNLOAD_TERMINATORS == 0
    assert terminator_tokens == set()


def test_shutdown_catches_a_download_between_launch_and_registration(
    monkeypatch, tmp_path
):
    real_popen = subprocess.Popen
    launched = threading.Event()
    release = threading.Event()
    processes = []
    outcome = []

    def paused_popen(*args, **kwargs):
        proc = real_popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        processes.append(proc)
        launched.set()
        assert release.wait(5)
        return proc

    def download():
        try:
            audio.download_audio(
                "https://www.twitch.tv/videos/123456",
                tmp_path / "work",
                timeout_seconds=30,
            )
        except Exception as exc:  # the shutdown should abort the download
            outcome.append(exc)

    audio._LIVE_DOWNLOADS.clear()
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio.subprocess, "Popen", paused_popen)
    thread = threading.Thread(target=download)
    thread.start()
    terminated = []
    terminator = threading.Thread(
        target=lambda: terminated.append(audio.terminate_downloads(permanent=True))
    )
    try:
        assert launched.wait(5)
        terminator.start()
        time.sleep(0.05)
        assert terminator.is_alive(), "shutdown returned before the launch was contained"
        release.set()
        terminator.join(2)
        thread.join(2)
        assert not terminator.is_alive()
        assert not thread.is_alive(), "late-launched download escaped shutdown"
        assert terminated == [0]
        assert outcome
        assert processes[0].poll() is not None
    finally:
        release.set()
        for proc in processes:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.communicate(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        thread.join(5)
        terminator.join(5)
        audio._LIVE_DOWNLOADS.clear()
        audio._DOWNLOAD_SHUTTING_DOWN = False


def test_terminate_downloads_is_safe_twice():
    proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
    audio._LIVE_DOWNLOADS.add(proc)
    audio.terminate_downloads()
    assert audio.terminate_downloads() == 0     # must not raise
    proc.wait(timeout=10)


def test_unreaped_download_stays_registered(monkeypatch):
    class Unreaped:
        pid = 424242
        stdout = io.StringIO()
        stderr = io.StringIO()
        stdin = None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(["yt-dlp"], timeout or 0)

        def poll(self):
            return None

    proc = Unreaped()
    audio._LIVE_DOWNLOADS.clear()
    audio._LIVE_DOWNLOADS.add(proc)  # type: ignore[arg-type]
    monkeypatch.setattr(audio.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(audio.os, "killpg", lambda *args: None)

    try:
        audio.terminate_downloads()
        assert proc in audio._LIVE_DOWNLOADS
        assert proc.stdout.closed
        assert proc.stderr.closed
    finally:
        audio._LIVE_DOWNLOADS.clear()


def test_shutdown_signals_every_download_before_waiting(monkeypatch):
    kill_count = 0
    waits_after = []

    class Download:
        stdout = None
        stderr = None
        stdin = None

        def __init__(self, pid):
            self.pid = pid

        def wait(self, timeout=None):
            waits_after.append(kill_count)
            return 0

        def poll(self):
            return 0

    downloads = [Download(101), Download(202)]
    audio._LIVE_DOWNLOADS.clear()
    audio._LIVE_DOWNLOADS.update(downloads)  # type: ignore[arg-type]
    monkeypatch.setattr(audio.os, "getpgid", lambda pid: pid)

    def killpg(group, sig):
        nonlocal kill_count
        kill_count += 1

    monkeypatch.setattr(audio.os, "killpg", killpg)
    try:
        assert audio.terminate_downloads() == 2
        assert waits_after == [2, 2]
    finally:
        audio._LIVE_DOWNLOADS.clear()


def test_permanent_shutdown_refuses_a_late_download(monkeypatch, tmp_path):
    audio._LIVE_DOWNLOADS.clear()
    monkeypatch.setattr(audio, "_DOWNLOAD_SHUTTING_DOWN", False, raising=False)

    audio.terminate_downloads(permanent=True)

    def forbidden_popen(*args, **kwargs):
        raise AssertionError("Popen must not run after permanent shutdown")

    monkeypatch.setattr(audio.subprocess, "Popen", forbidden_popen)
    try:
        with pytest.raises(audio.AudioError, match="shutdown"):
            audio.download_audio(
                "https://www.twitch.tv/videos/123",
                tmp_path / "late.mp3",
            )
    finally:
        audio._DOWNLOAD_SHUTTING_DOWN = False


def test_a_dead_download_does_not_break_shutdown():
    proc = subprocess.Popen(["true"], start_new_session=True)
    proc.wait(timeout=10)
    audio._LIVE_DOWNLOADS.add(proc)
    audio.terminate_downloads()                 # must not raise
    audio._LIVE_DOWNLOADS.clear()


def test_shutdown_kills_a_download_group_after_its_leader_exits():
    """A vanished yt-dlp must not hide its still-running ffmpeg group."""
    script = (
        "import subprocess,time; "
        "child=subprocess.Popen(['sleep','60']); "
        "print(child.pid,flush=True); time.sleep(60)"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script], stdout=subprocess.PIPE, text=True,
        start_new_session=True,
    )
    assert proc.stdout is not None
    grandchild = int(proc.stdout.readline().strip())
    group = os.getpgid(proc.pid)
    proc.kill()                                  # leader only
    proc.wait(timeout=10)
    audio._LIVE_DOWNLOADS.add(proc)
    try:
        assert alive(grandchild)
        assert audio.terminate_downloads() == 1
        time.sleep(0.7)
        assert not alive(grandchild), "orphaned ffmpeg group survived shutdown"
    finally:
        try:
            os.killpg(group, signal.SIGKILL)
        except OSError:
            pass
        proc.stdout.close()
        audio._LIVE_DOWNLOADS.clear()


def test_the_whole_chain_dies_on_sigterm():
    """THE regression, end to end, with three real process levels.

    Mirrors production exactly: a parent in its own group spawns a child in
    ANOTHER group, which spawns a grandchild. SIGTERM to the parent must leave
    nothing behind. Without the bridge the child and grandchild survive — which
    is precisely what happened when launchd unloaded the agent.
    """
    script = textwrap.dedent(f"""
        import signal, subprocess, sys, time
        sys.path.insert(0, {str(WORKER)!r})
        import audio

        def shutdown(signum, frame):
            audio.terminate_downloads()
            sys.exit(143)

        signal.signal(signal.SIGTERM, shutdown)

        # A download: its own group, with a grandchild, exactly like
        # yt-dlp spawning ffmpeg.
        proc = subprocess.Popen(
            [sys.executable, "-c",
             "import subprocess,time; subprocess.Popen(['sleep','120']); time.sleep(120)"],
            start_new_session=True)
        audio._LIVE_DOWNLOADS.add(proc)
        print(proc.pid, flush=True)
        time.sleep(120)
    """)
    parent = subprocess.Popen([sys.executable, "-c", script],
                              stdout=subprocess.PIPE, text=True,
                              start_new_session=True)
    try:
        download_pid = int(parent.stdout.readline().strip())
        time.sleep(1.5)
        download_group = os.getpgid(download_pid)

        members = subprocess.run(["pgrep", "-g", str(download_group)],
                                 capture_output=True, text=True).stdout.split()
        assert len(members) >= 2, "the test did not build a grandchild"

        parent.send_signal(signal.SIGTERM)
        time.sleep(2.5)

        survivors = subprocess.run(["pgrep", "-g", str(download_group)],
                                   capture_output=True, text=True).stdout.split()
        assert not survivors, (
            f"orphans survived SIGTERM: {survivors} — this is the bug that "
            "left yt-dlp and ffmpeg at PPID 1")
    finally:
        try:
            os.killpg(os.getpgid(parent.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
        try:
            parent.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            parent.kill()
            parent.communicate(timeout=10)


def test_sigterm_after_launch_reservation_cannot_self_deadlock(tmp_path):
    script = textwrap.dedent(f"""
        import os, signal, sys
        from pathlib import Path
        sys.path.insert(0, {str(WORKER)!r})
        import audio

        original_reserve = audio._reserve_download_launch

        def shutdown(signum, frame):
            audio.terminate_downloads(permanent=True)
            os._exit(143)

        def reserve_then_signal(token, owner):
            epoch = original_reserve(token, owner)
            os.kill(os.getpid(), signal.SIGTERM)
            return epoch

        signal.signal(signal.SIGTERM, shutdown)
        audio._reserve_download_launch = reserve_then_signal
        audio.download_audio(
            "https://www.twitch.tv/videos/123456",
            Path({str(tmp_path / "reservation")!r}),
        )
    """)
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert completed.returncode == 143, completed.stderr


def test_pending_sigterm_at_spawn_unmask_sees_and_kills_the_owned_group(tmp_path):
    leader_marker = tmp_path / "leader.pid"
    child_marker = tmp_path / "child.pid"
    result_marker = tmp_path / "terminated.txt"
    helper = (
        "import subprocess,sys,time; from pathlib import Path; "
        "child=subprocess.Popen(['sleep','60']); "
        "Path(sys.argv[1]).write_text(str(child.pid)); time.sleep(60)"
    )
    script = textwrap.dedent(f"""
        import os, signal, subprocess, sys, time
        from pathlib import Path
        sys.path.insert(0, {str(WORKER)!r})
        import audio

        original_popen = subprocess.Popen
        original_mask = signal.pthread_sigmask
        sent = False

        def shutdown(signum, frame):
            count = audio.terminate_downloads(permanent=True)
            Path({str(result_marker)!r}).write_text(str(count))
            os._exit(143)

        def spawn_owned(*args, **kwargs):
            proc = original_popen(
                [sys.executable, "-c", {helper!r}, {str(child_marker)!r}],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                start_new_session=True,
            )
            Path({str(leader_marker)!r}).write_text(str(proc.pid))
            deadline = time.monotonic() + 3
            while not Path({str(child_marker)!r}).exists():
                if time.monotonic() >= deadline:
                    raise RuntimeError("descendant did not start")
                time.sleep(0.01)
            return proc

        def restore_with_pending_signal(how, blocked):
            global sent
            if how == signal.SIG_SETMASK and not sent:
                sent = True
                os.kill(os.getpid(), signal.SIGTERM)
            return original_mask(how, blocked)

        signal.signal(signal.SIGTERM, shutdown)
        audio.subprocess.Popen = spawn_owned
        audio.signal.pthread_sigmask = restore_with_pending_signal
        audio.download_audio(
            "https://www.twitch.tv/videos/123456",
            Path({str(tmp_path / "unmask")!r}),
        )
    """)

    try:
        completed = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=8,
        )
        assert completed.returncode == 143, completed.stderr
        assert result_marker.read_text(encoding="utf-8") == "1"
        leader = int(leader_marker.read_text(encoding="utf-8"))
        descendant = int(child_marker.read_text(encoding="utf-8"))
        deadline = time.monotonic() + 3
        while (alive(leader) or alive(descendant)) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not alive(leader)
        assert not alive(descendant)
    finally:
        if leader_marker.exists():
            try:
                os.killpg(
                    int(leader_marker.read_text(encoding="utf-8")),
                    signal.SIGKILL,
                )
            except (OSError, ValueError):
                pass


def test_run_batch_registers_a_shutdown_handler():
    """Pinned in source: losing this silently restores the orphan bug."""
    body = (WORKER / "run_batch.py").read_text(encoding="utf-8")
    assert "signal.signal(signal.SIGTERM, _shutdown)" in body
    assert "terminate_downloads" in body


def test_the_handler_runs_before_any_argument_parsing():
    """A SIGTERM during setup must still clean up.

    Registering after the work begins leaves a window where a stop signal
    orphans whatever is already running.
    """
    body = (WORKER / "run_batch.py").read_text(encoding="utf-8")
    start = body.index("def main() -> int:")
    handler = body.index("signal.signal(signal.SIGTERM", start)
    parser = body.index("argparse.ArgumentParser", start)
    assert handler < parser, "handlers registered too late in main()"
