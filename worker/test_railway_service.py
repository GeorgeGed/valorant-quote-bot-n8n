"""Railway serves one stable deck URL while the live watcher runs."""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

WORKER = Path(__file__).parent


def test_latest_deck_prefers_the_published_state_path(tmp_path):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    older = tmp_path / "sep06.html"
    newer = tmp_path / "sep07.html"
    older.write_text("old")
    newer.write_text("new")

    state = {
        "lastDeck": str(older),
        "openedDeck": str(older),
        "openedFingerprint": rs.lw.deck_fingerprint(older),
    }
    assert rs.latest_deck(state, tmp_path) == older


def test_latest_deck_keeps_previous_authorized_deck_until_new_is_opened(
        tmp_path):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    older = tmp_path / "sep06.html"
    newer = tmp_path / "sep07.html"
    older.write_text("old")
    newer.write_text("new but not yet authorized")
    state = {
        "lastDeck": str(newer),
        "openedDeck": str(older),
        "openedFingerprint": rs.lw.deck_fingerprint(older),
    }

    assert rs.latest_deck(state, tmp_path) == older


def test_latest_deck_requires_the_atomically_opened_path(tmp_path):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    deck = tmp_path / "sep08.html"
    deck.write_text("ready")
    state = {
        "lastDeck": str(deck),
        "openedFingerprint": rs.lw.deck_fingerprint(deck),
    }

    assert rs.latest_deck(state, tmp_path) is None


def test_latest_deck_rejects_state_path_outside_deck_directory(tmp_path):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    outside = tmp_path / "private.html"
    outside.write_text("must not be served")

    assert rs.latest_deck({"lastDeck": str(outside)}, deck_dir) is None
    assert rs.latest_deck({"lastDeck": None}, deck_dir) is None


def test_latest_deck_rejects_an_authorized_path_symlink(tmp_path):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    target = tmp_path / "target.html"
    target.write_text("real bytes")
    link = tmp_path / "sep07.html"
    link.symlink_to(target)
    state = {
        "openedDeck": str(link),
        "openedFingerprint": rs.lw.deck_fingerprint(target),
    }

    assert rs.latest_deck(state, tmp_path) is None


def test_decks_route_rejects_symlink_outside_deck_directory(
        tmp_path, monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    outside = tmp_path / "private.html"
    outside.write_text("must not be served")
    (deck_dir / "leak.html").symlink_to(outside)
    monkeypatch.setattr(rs.lw, "DECK_DIR", deck_dir)

    server = rs.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/decks/leak.html")
        try:
            assert error.value.code == 404
        finally:
            error.value.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_decks_route_serves_only_the_atomically_authorized_deck(
        tmp_path, monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    old = tmp_path / "sep06.html"
    new = tmp_path / "sep07.html"
    old.write_text("authorized")
    new.write_text("promoted but not opened")
    state = {
        "lastDeck": str(new),
        "openedDeck": str(old),
        "openedFingerprint": rs.lw.deck_fingerprint(old),
    }
    monkeypatch.setattr(rs.lw, "DECK_DIR", tmp_path)
    monkeypatch.setattr(rs.lw, "load_state", lambda: state)
    server = rs.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/decks/sep06.html") as response:
            assert response.read() == b"authorized"
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/decks/sep07.html")
        try:
            assert error.value.code == 404
        finally:
            error.value.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_decks_route_rejects_encoded_nul_as_not_found(tmp_path, monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    monkeypatch.setattr(rs.lw, "DECK_DIR", tmp_path)
    server = rs.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/decks/x%00.html")
        try:
            assert error.value.code == 404
        finally:
            error.value.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_http_service_exposes_health_and_latest(tmp_path, monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    deck = tmp_path / "sep07.html"
    deck.write_text('<html><div class="card">fresh</div></html>')
    state = {
        "heartbeat": datetime.now(timezone.utc).isoformat(),
        "lastDeck": str(deck),
        "openedDeck": str(deck),
        "openedFingerprint": rs.lw.deck_fingerprint(deck),
        "lastDeckCards": 1,
        "queue": [{"login": "gofns", "vod": "123"}],
    }
    monkeypatch.setattr(rs.lw, "load_state", lambda: state)
    monkeypatch.setattr(rs.lw, "DECK_DIR", tmp_path)

    server = rs.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz") as res:
            health = json.loads(res.read())
            assert res.status == 200
            assert health["ok"] is True
            assert health["queue"] == 1
            assert health["latestDeck"] == "sep07.html"
            assert health["latestBytes"] == deck.stat().st_size
            assert health["latestFingerprint"]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/latest") as res:
            assert res.status == 200
            assert res.headers["X-Robots-Tag"] == "noindex, nofollow, noarchive"
            assert b"fresh" in res.read()
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/latest", method="HEAD")
        with urllib.request.urlopen(request) as res:
            assert res.status == 200
            assert res.headers["Content-Type"].startswith("text/html")
            assert int(res.headers["Content-Length"]) == deck.stat().st_size
            assert res.read() == b""
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_deck_response_length_and_body_use_the_same_open_file(
        tmp_path, monkeypatch):
    """An atomic replace during GET must return one complete deck version."""
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    deck = tmp_path / "race.html"
    deck.write_bytes(b"old")
    replacement = tmp_path / "replacement.html"
    replacement.write_bytes(b"new-complete-deck")
    real_fstat = rs.os.fstat
    replaced = False

    def replace_after_open(fd):
        nonlocal replaced
        result = real_fstat(fd)
        os.replace(replacement, deck)
        replaced = True
        return result

    monkeypatch.setattr(rs.os, "fstat", replace_after_open)
    monkeypatch.setattr(rs.lw, "DECK_DIR", tmp_path)
    monkeypatch.setattr(
        rs.lw,
        "load_state",
        lambda: {
            "lastDeck": str(deck),
            "openedDeck": str(deck),
            "openedFingerprint": rs.lw.deck_fingerprint(deck),
        },
    )
    server = rs.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/decks/race.html") as response:
            body = response.read()
            assert replaced is True
            assert int(response.headers["Content-Length"]) == len(body)
            assert body == b"old"
            assert deck.read_bytes() == b"new-complete-deck"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_deck_handler_rechecks_fingerprint_after_authorization(
        tmp_path, monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    deck = tmp_path / "race-before-open.html"
    deck.write_bytes(b"authorized")
    state = {
        "lastDeck": str(deck),
        "openedDeck": str(deck),
        "openedFingerprint": rs.lw.deck_fingerprint(deck),
    }
    original_latest = rs.latest_deck

    def replace_after_authorization(current_state):
        selected = original_latest(current_state)
        deck.write_bytes(b"unauthorized")
        return selected

    monkeypatch.setattr(rs, "latest_deck", replace_after_authorization)
    monkeypatch.setattr(rs.lw, "load_state", lambda: state)
    monkeypatch.setattr(rs.lw, "DECK_DIR", tmp_path)
    server = rs.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/latest")
        assert error.value.code == 404
        error.value.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_status_exposes_daily_volume_shortfall_without_restart_loop(
        tmp_path, monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    deck = tmp_path / "sep14.html"
    deck.write_text('<div class="card"></div>')
    state = {
        "heartbeat": datetime.now(timezone.utc).isoformat(),
        "deliveredOn": datetime.now().strftime("%Y-%m-%d"),
        "lastDeck": str(deck),
        "lastDeckCards": 6,
        "volumeDeliveredCards": 5,
        "volumeHeldCards": 1,
    }
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")
    monkeypatch.setenv("VQD_DAILY_GOAL_CARDS", "40")
    monkeypatch.setattr(rs.lw, "load_state", lambda: state)
    monkeypatch.setattr(rs.lw, "DECK_DIR", tmp_path)

    payload = rs.health_payload()

    assert payload["ok"] is True, "volume shortage must not trigger restart churn"
    assert payload["volumeOk"] is False
    assert payload["volumeStatus"] == "under_target"
    assert payload["cardTargetMin"] == 30
    assert payload["cardTargetGoal"] == 40
    assert payload["suitableCards"] == 5
    assert payload["heldCards"] == 1
    assert payload["cardShortfall"] == 25


def test_status_fails_closed_on_malformed_delivered_volume_counts(
        tmp_path, monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    deck = tmp_path / "sep14.html"
    deck.write_text('<div class="card"></div>' * 30)
    state = {
        "heartbeat": datetime.now(timezone.utc).isoformat(),
        "deliveredOn": datetime.now().strftime("%Y-%m-%d"),
        "lastDeck": str(deck),
        "lastDeckCards": 30,
        "volumeDeliveredCards": "not-a-number",
        "volumeHeldCards": 24,
    }
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")
    monkeypatch.setenv("VQD_DAILY_GOAL_CARDS", "40")
    monkeypatch.setattr(rs.lw, "load_state", lambda: state)
    monkeypatch.setattr(rs.lw, "DECK_DIR", tmp_path)

    payload = rs.health_payload()

    assert payload["ok"] is True, "bad count state must not trigger restart churn"
    assert payload["volumeCountsValid"] is False
    assert payload["volumeOk"] is False
    assert payload["volumeStatus"] == "invalid_counts"
    assert payload["suitableCards"] == 0
    assert payload["heldCards"] == 0
    assert payload["cardShortfall"] == 30


def test_pending_status_uses_exact_private_preview_counts(tmp_path, monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    state = {
        "heartbeat": datetime.now(timezone.utc).isoformat(),
        "volumeCandidateCards": 30,
        "volumeSuitableCards": 6,
        "volumeHeldCards": 24,
        "volumePreviewOn": datetime.now().strftime("%Y-%m-%d"),
    }
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")
    monkeypatch.setenv("VQD_DAILY_GOAL_CARDS", "40")
    monkeypatch.setattr(rs.lw, "load_state", lambda: state)
    monkeypatch.setattr(rs.lw, "DECK_DIR", tmp_path)

    payload = rs.health_payload()

    assert payload["volumeStatus"] == "pending"
    assert payload["candidateCards"] == 30
    assert payload["suitableCards"] == 6
    assert payload["heldCards"] == 24
    assert payload["cardShortfall"] == 24


def test_storage_pruning_keeps_current_files_and_deletes_expired(tmp_path):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs
    import os

    audio = tmp_path / "audio"
    work = tmp_path / "work"
    decks = tmp_path / "decks"
    batches = tmp_path / "batches"
    images = tmp_path / "images"
    for root in (audio, work, decks, batches):
        root.mkdir()
    for root in (images / "cache/api", images / "cache/photos", images / "cards"):
        root.mkdir(parents=True)

    old_audio = audio / "old.mp4"
    old_lock = audio / "old.lock"
    new_audio = audio / "new.mp4"
    old_work = work / "c-old.json"
    old_deck = decks / "aug01.html"
    old_batch = batches / "aug01.json"
    old_api = images / "cache/api/old.json"
    old_photo = images / "cache/photos/old.jpg"
    new_photo = images / "cache/photos/new.jpg"
    old_card = images / "cards/old.jpg"
    rotation = images / "used.json"
    for p in (old_audio, old_lock, new_audio, old_work, old_deck, old_batch,
              old_api, old_photo, new_photo, old_card, rotation):
        p.write_text("x")

    now = 2_000_000_000.0
    os.utime(old_audio, (now - 49 * 3600, now - 49 * 3600))
    os.utime(old_lock, (now - 100 * 3600, now - 100 * 3600))
    os.utime(new_audio, (now - 1 * 3600, now - 1 * 3600))
    os.utime(old_work, (now - 73 * 3600, now - 73 * 3600))
    os.utime(old_deck, (now - 15 * 86400, now - 15 * 86400))
    os.utime(old_batch, (now - 15 * 86400, now - 15 * 86400))
    os.utime(old_api, (now - 9 * 86400, now - 9 * 86400))
    os.utime(old_photo, (now - 15 * 86400, now - 15 * 86400))
    os.utime(new_photo, (now - 1 * 86400, now - 1 * 86400))
    os.utime(old_card, (now - 4 * 86400, now - 4 * 86400))
    os.utime(rotation, (now - 100 * 86400, now - 100 * 86400))

    removed = rs.prune_storage(audio, work, decks, batches, images=images,
                               now=now)

    assert removed == 7
    assert not old_audio.exists() and not old_work.exists()
    assert not old_deck.exists() and not old_batch.exists()
    assert old_lock.exists(), "lock sidecars are never pruned"
    assert new_audio.exists()
    assert not old_api.exists() and not old_photo.exists() and not old_card.exists()
    assert new_photo.exists()
    assert rotation.exists(), "image rotation history must never be pruned"


def test_age_retention_never_deletes_locked_audio(tmp_path):
    sys.path.insert(0, str(WORKER))
    import fcntl
    import railway_service as rs

    audio = tmp_path / "audio"
    work = tmp_path / "work"
    decks = tmp_path / "decks"
    batches = tmp_path / "batches"
    for root in (audio, work, decks, batches):
        root.mkdir()
    cached = audio / "active.mp4"
    cached.write_bytes(b"x" * 200_000)
    os.utime(cached, (100, 100))
    handle = open(cached.with_suffix(".lock"), "a+")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        removed = rs.prune_storage(
            audio, work, decks, batches, now=100 + 49 * 3600)
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()

    assert removed == 0
    assert cached.exists()


def test_young_audio_is_pruned_under_storage_pressure(tmp_path):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs
    import os

    audio = tmp_path / "audio"
    audio.mkdir()
    old = audio / "old.mp4"
    middle = audio / "middle.mp4"
    newest = audio / "newest.mp4"
    for path in (old, middle, newest):
        path.write_bytes(b"x" * 60)
    os.utime(old, (100, 100))
    os.utime(middle, (200, 200))
    os.utime(newest, (300, 300))

    removed, freed = rs.prune_audio_pressure(
        audio, max_bytes=100, min_free_bytes=80, free_bytes=0)

    assert (removed, freed) == (2, 120)
    assert not old.exists() and not middle.exists()
    assert newest.exists()


def test_storage_pressure_never_deletes_locked_audio(tmp_path):
    sys.path.insert(0, str(WORKER))
    import fcntl
    import os
    import railway_service as rs

    audio = tmp_path / "audio"
    audio.mkdir()
    locked = audio / "locked.mp4"
    disposable = audio / "disposable.mp4"
    locked.write_bytes(b"x" * 60)
    disposable.write_bytes(b"x" * 60)
    os.utime(locked, (100, 100))
    os.utime(disposable, (200, 200))
    handle = open(audio / "locked.lock", "a+")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        removed, freed = rs.prune_audio_pressure(
            audio, max_bytes=0, min_free_bytes=1, free_bytes=0)
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()

    assert (removed, freed) == (1, 60)
    assert locked.exists()
    assert not disposable.exists()


def test_pressure_rechecks_real_free_space_after_unlink(monkeypatch, tmp_path):
    sys.path.insert(0, str(WORKER))
    import os
    import railway_service as rs
    from collections import namedtuple

    audio = tmp_path / "audio"
    audio.mkdir()
    first = audio / "first.mp4"
    second = audio / "second.mp4"
    for path in (first, second):
        path.write_bytes(b"x" * 60)
    os.utime(first, (100, 100))
    os.utime(second, (200, 200))
    usage = namedtuple("usage", "total used free")
    frees = iter((0, 0, 60))
    monkeypatch.setattr(
        rs.shutil, "disk_usage", lambda _path: usage(1_000, 1_000, next(frees)))

    removed, freed = rs.prune_audio_pressure(
        audio, max_bytes=1_000, min_free_bytes=50)

    assert removed == 2
    assert freed == 60
    assert not first.exists() and not second.exists()


def test_disappearing_cache_entry_does_not_kill_pressure_cleanup(
        monkeypatch, tmp_path):
    sys.path.insert(0, str(WORKER))
    import os
    import railway_service as rs

    audio = tmp_path / "audio"
    audio.mkdir()
    doomed = audio / "doomed.mp4"
    survivor = audio / "survivor.mp4"
    doomed.write_bytes(b"x" * 60)
    survivor.write_bytes(b"y" * 60)
    os.utime(doomed, (100, 100))
    os.utime(survivor, (200, 200))
    original_stat = rs.Path.stat
    calls = 0

    def disappearing_stat(path, *args, **kwargs):
        nonlocal calls
        if path == doomed:
            calls += 1
            if calls == 2:
                doomed.unlink(missing_ok=True)
                raise FileNotFoundError(doomed)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(rs.Path, "stat", disappearing_stat)

    removed, _freed = rs.prune_audio_pressure(
        audio, max_bytes=1_000, min_free_bytes=0, free_bytes=1_000)

    assert removed == 0
    assert survivor.exists()


def test_storage_janitor_retries_after_cleanup_exception(monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs
    from typing import Any, cast

    calls = 0

    def flaky_prune(*_roots):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("transient mount race")
        return 0

    class StopAfterTwo:
        def __init__(self):
            self.waits = []

        def is_set(self):
            return len(self.waits) >= 2

        def wait(self, seconds):
            self.waits.append(seconds)

    stop = StopAfterTwo()
    monkeypatch.setattr(rs, "prune_storage", flaky_prune)
    monkeypatch.setattr(rs, "prune_audio_pressure", lambda _audio: (0, 0))

    rs.storage_janitor(cast(Any, stop))

    assert calls == 2
    assert stop.waits == [60, 60]


def test_storage_janitor_checks_pressure_every_minute(monkeypatch, tmp_path):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs
    from typing import Any, cast

    pressure_calls = []
    waits = []

    class StopAfterOne:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            waits.append(seconds)
            self.stopped = True
            return True

    monkeypatch.setattr(rs.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(rs, "prune_storage", lambda *_args: 0)
    monkeypatch.setattr(
        rs, "prune_audio_pressure",
        lambda audio: pressure_calls.append(audio) or (0, 0),
    )

    rs.storage_janitor(cast(Any, StopAfterOne()))

    assert pressure_calls == [tmp_path / ".cache/vqd-audio"]
    assert waits == [60]


def test_docker_image_runs_the_continuous_cloud_service():
    dockerfile = (WORKER / "Dockerfile").read_text()
    assert "railway_service.py" in dockerfile
    assert "HOME=/data" in dockerfile
    assert "TZ=Europe/London" in dockerfile
    assert "TRANSCRIBE_BACKEND=openai" in dockerfile
    assert "VQD_AUDIO_CACHE_MAX_BYTES=2500000000" in dockerfile
    assert "VQD_STORAGE_MIN_FREE_BYTES=1000000000" in dockerfile
    assert "nightly.py" not in dockerfile.split("CMD", 1)[-1]
    assert "useradd" in dockerfile and "gosu" in dockerfile
    entrypoint = (WORKER / "railway_entrypoint.sh").read_text()
    assert 'exec gosu worker "$@"' in entrypoint


def test_debug_mode_cannot_expose_provider_request_urls():
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    for name in ("urllib3", "httpx", "httpcore", "openai", "requests"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    rs.configure_logging("DEBUG")
    for name in ("urllib3", "httpx", "httpcore", "openai", "requests"):
        assert logging.getLogger(name).level >= logging.WARNING


def test_health_is_not_ok_before_or_after_a_stale_heartbeat(monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    monkeypatch.setattr(rs.lw, "load_state", lambda: {})
    assert rs.health_payload()["ok"] is False

    monkeypatch.setattr(
        rs.lw, "load_state",
        lambda: {"heartbeat": "2020-01-01T00:00:00+00:00"},
    )
    assert rs.health_payload()["ok"] is False


def test_low_disk_space_makes_health_explicitly_unhealthy(monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    monkeypatch.setattr(
        rs.lw, "load_state",
        lambda: {"heartbeat": datetime.now(timezone.utc).isoformat()},
    )
    monkeypatch.setattr(rs.lw, "watched_logins", lambda: ["gofns"])
    monkeypatch.setattr(rs, "image_assets_available", lambda: True)
    monkeypatch.setattr(
        rs, "storage_status",
        lambda: {"ok": False, "freeBytes": 0, "capacityBytes": 5_000_000_000},
    )
    monkeypatch.setenv("VQD_CLOUD", "1")
    for key in ("OPENAI_API_KEY", "TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET",
                "FLICKR_API_KEY"):
        monkeypatch.setenv(key, "present")

    health = rs.health_payload()

    assert health["ok"] is False
    assert health["storageOk"] is False
    assert health["storageFreeBytes"] == 0


def test_status_payload_surfaces_storage_hold(monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    hold = {
        "login": "tenz", "vod": "2863596479",
        "until": "2026-09-07T16:17:00+00:00",
    }
    monkeypatch.setattr(
        rs.lw, "load_state",
        lambda: {
            "heartbeat": datetime.now(timezone.utc).isoformat(),
            "storageHold": hold,
        },
    )
    monkeypatch.delenv("VQD_CLOUD", raising=False)

    assert rs.health_payload()["storageHold"] == hold


def test_fresh_heartbeat_with_empty_roster_is_unhealthy(monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    monkeypatch.setattr(
        rs.lw, "load_state",
        lambda: {"heartbeat": datetime.now(timezone.utc).isoformat()},
    )
    monkeypatch.setattr(rs.lw, "watched_logins", lambda: [])
    monkeypatch.setenv("VQD_CLOUD", "1")
    for key in ("OPENAI_API_KEY", "TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET",
                "FLICKR_API_KEY"):
        monkeypatch.setenv(key, "present")

    health = rs.health_payload()
    assert health["ok"] is False
    assert health["watched"] == 0


def test_fresh_heartbeat_with_missing_processing_config_is_unhealthy(monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    monkeypatch.setattr(
        rs.lw, "load_state",
        lambda: {"heartbeat": datetime.now(timezone.utc).isoformat()},
    )
    monkeypatch.setattr(rs.lw, "watched_logins", lambda: ["gofns"])
    monkeypatch.setenv("VQD_CLOUD", "1")
    for key in ("OPENAI_API_KEY", "TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET"):
        monkeypatch.setenv(key, "present")
    monkeypatch.delenv("FLICKR_API_KEY", raising=False)

    health = rs.health_payload()
    assert health["ok"] is False
    assert health["missingConfig"] == ["FLICKR_API_KEY"]


def test_fresh_heartbeat_without_bundled_image_data_is_unhealthy(monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    monkeypatch.setattr(
        rs.lw, "load_state",
        lambda: {"heartbeat": datetime.now(timezone.utc).isoformat()},
    )
    monkeypatch.setattr(rs.lw, "watched_logins", lambda: ["gofns"])
    monkeypatch.setattr(rs, "image_assets_available", lambda: False,
                        raising=False)
    monkeypatch.setenv("VQD_CLOUD", "1")
    for key in ("OPENAI_API_KEY", "TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET",
                "FLICKR_API_KEY"):
        monkeypatch.setenv(key, "present")

    health = rs.health_payload()
    assert health["ok"] is False
    assert health["missingConfig"] == ["HERMES_IMAGE_DATA"]


def test_stale_health_endpoint_returns_service_unavailable(monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    monkeypatch.setattr(rs.lw, "load_state", lambda: {})
    server = rs.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(
                f"http://127.0.0.1:{server.server_port}/healthz")
        try:
            assert error.value.code == 503
        finally:
            error.value.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_serve_only_never_starts_the_live_watcher(monkeypatch):
    sys.path.insert(0, str(WORKER))
    import railway_service as rs

    events = []

    class FakeServer:
        def serve_forever(self):
            events.append("serve")

        def shutdown(self):
            events.append("shutdown")

        def server_close(self):
            events.append("close")

    monkeypatch.setattr(rs, "make_server", lambda *_args: FakeServer())
    monkeypatch.setattr(rs, "storage_janitor", lambda _stop: events.append("janitor"))
    monkeypatch.setattr(rs.lw, "main", lambda: events.append("watcher") or 0)

    assert rs.main(["--serve-only"]) == 0
    assert "serve" in events
    assert "janitor" in events
    assert "watcher" not in events

