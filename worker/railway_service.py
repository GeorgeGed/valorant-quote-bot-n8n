#!/usr/bin/env python3
"""Railway entry point: continuous Twitch worker plus a stable deck URL.

The worker remains the only process that detects, queues, transcribes and
builds. A small stdlib HTTP server runs beside it:

    /healthz     deployment/readiness and current queue
    /status.json machine-readable watcher state
    /latest      the most recently published standalone HTML deck
    /decks/NAME  a dated deck retained on the Railway volume

Deck HTML already embeds both images, so no asset server or second Railway
service is required.
"""

from __future__ import annotations

import hashlib
import argparse
import json
import logging
import fcntl
import os
import shutil
import stat
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import live_watch as lw

log = logging.getLogger("vqd.railway")

AUDIO_CACHE_MAX_BYTES = int(os.environ.get(
    "VQD_AUDIO_CACHE_MAX_BYTES", "2500000000"))
STORAGE_MIN_FREE_BYTES = int(os.environ.get(
    "VQD_STORAGE_MIN_FREE_BYTES", "1000000000"))
_AUDIO_SUFFIXES = {".mp3", ".mp4", ".m4a", ".webm", ".wav"}


def _claim_audio_for_eviction(path: Path):
    """Return a held lock handle, or None when this cache key is active."""
    handle = None
    try:
        handle = open(path.with_suffix(".lock"), "a+")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        return None


def prune_audio_pressure(audio: Path, max_bytes: int = AUDIO_CACHE_MAX_BYTES,
                         min_free_bytes: int = STORAGE_MIN_FREE_BYTES,
                         free_bytes: int | None = None) -> tuple[int, int]:
    """Remove oldest audio until cache size and disk reserve are both safe."""
    if not audio.exists():
        return 0, 0
    entries: list[tuple[float, int, Path]] = []
    try:
        candidates = list(audio.iterdir())
    except OSError:
        return 0, 0
    for path in candidates:
        if path.suffix.lower() not in _AUDIO_SUFFIXES:
            continue
        try:
            info = path.stat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            entries.append((info.st_mtime, info.st_size, path))
    entries.sort(key=lambda item: item[0])
    total = sum(size for _mtime, size, _path in entries)
    measure_free = free_bytes is None
    free = (shutil.disk_usage(audio).free
            if measure_free else int(free_bytes))
    starting_free = free
    removed = 0
    for _mtime, _initial_size, path in entries:
        if total <= max_bytes and free >= min_free_bytes:
            break
        lock = _claim_audio_for_eviction(path)
        if lock is None:
            continue
        try:
            size = path.stat().st_size
            path.unlink()
        except OSError:
            continue
        finally:
            try:
                fcntl.flock(lock, fcntl.LOCK_UN)
            finally:
                lock.close()
        total -= size
        free = (shutil.disk_usage(audio).free
                if measure_free else free + size)
        removed += 1
    return removed, max(0, free - starting_free)


def prune_storage(audio: Path, work: Path, decks: Path, batches: Path,
                  images: Path | None = None,
                  now: float | None = None) -> int:
    """Bound the persistent Railway volume without touching locks/current work."""
    clock = time.time() if now is None else now
    removed = 0
    policies = [
        (audio, 48 * 3600, {".mp3", ".mp4", ".m4a", ".webm", ".wav"}),
        (work, 72 * 3600, {".json"}),
        (decks, 14 * 86400, {".html"}),
        (batches, 14 * 86400, {".json"}),
    ]
    if images is not None:
        policies.extend([
            (images / "cache/api", 8 * 86400, {".json"}),
            (images / "cache/photos", 14 * 86400,
             {".jpg", ".jpeg", ".png", ".webp"}),
            (images / "cards", 3 * 86400,
             {".jpg", ".jpeg", ".png", ".webp"}),
        ])
    for root, age, suffixes in policies:
        if not root.exists():
            continue
        for path in root.iterdir():
            if not path.is_file() or path.suffix.lower() not in suffixes:
                continue
            lock = None
            if root == audio:
                lock = _claim_audio_for_eviction(path)
                if lock is None:
                    continue
            try:
                if clock - path.stat().st_mtime > age:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
            finally:
                if lock is not None:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_UN)
                    finally:
                        lock.close()
    return removed


def storage_janitor(stop: threading.Event) -> None:
    roots = (
        Path.home() / ".cache/vqd-audio",
        Path(os.environ.get("VQD_WORK_DIR", "/tmp")),
        lw.DECK_DIR,
        Path.home() / "vqd-data/batches",
        Path.home() / "vqd-images",
    )
    while not stop.is_set():
        try:
            removed = prune_storage(*roots)
            pressure_removed, pressure_bytes = prune_audio_pressure(roots[0])
            if removed:
                log.info("storage retention removed %d expired file(s)", removed)
            if pressure_removed:
                log.warning(
                    "storage pressure removed %d audio file(s), freed %.1f MB",
                    pressure_removed, pressure_bytes / 1e6)
        except Exception:
            log.exception("storage janitor cycle failed; retrying")
        stop.wait(60)


def latest_deck(state: dict, deck_dir: Path | None = None) -> Path | None:
    """Return only the deck atomically authorized by open_deck state."""
    root = (deck_dir or lw.DECK_DIR).resolve()
    opened_path = str(state.get("openedDeck") or "")
    if not opened_path:
        return None
    selected_path = Path(opened_path)
    if selected_path.is_symlink():
        return None
    selected = selected_path.resolve()
    expected_fingerprint = str(state.get("openedFingerprint") or "")
    try:
        selected.relative_to(root)
    except ValueError:
        return None
    if (not expected_fingerprint
            or selected.suffix != ".html"
            or not selected.is_file()
            or lw.deck_fingerprint(selected) != expected_fingerprint):
        return None
    return selected


def image_assets_available() -> bool:
    try:
        from hermes_images import load_data
        roster, stars = load_data()
        return bool(roster) and bool(stars)
    except (ImportError, OSError, ValueError, json.JSONDecodeError):
        return False


def storage_status(root: Path | None = None) -> dict:
    target = root or Path.home()
    try:
        usage = shutil.disk_usage(target)
        return {
            "ok": usage.free >= STORAGE_MIN_FREE_BYTES,
            "freeBytes": usage.free,
            "capacityBytes": usage.total,
        }
    except OSError:
        return {"ok": False, "freeBytes": 0, "capacityBytes": 0}


def health_payload() -> dict:
    state = lw.load_state()
    beat = state.get("heartbeat")
    healthy = False
    if beat:
        try:
            stamp = datetime.fromisoformat(beat)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - stamp).total_seconds()
            healthy = -60 <= age < 15 * 60
        except (TypeError, ValueError):
            pass
    cloud = os.environ.get("VQD_CLOUD", "").lower() in {
        "1", "true", "yes", "on"}
    watched = len(lw.watched_logins()) if cloud else None
    storage = (storage_status() if cloud else
               {"ok": True, "freeBytes": None, "capacityBytes": None})
    missing = []
    if cloud:
        for key in ("TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET",
                    "FLICKR_API_KEY"):
            if not os.environ.get(key):
                missing.append(key)
        if (os.environ.get("TRANSCRIBE_BACKEND", "openai") == "openai"
                or os.environ.get("QUOTE_BACKEND", "openai") == "openai"):
            if not os.environ.get("OPENAI_API_KEY"):
                missing.append("OPENAI_API_KEY")
        if (os.environ.get("QUOTE_BACKEND") == "anthropic"
                and not os.environ.get("ANTHROPIC_API_KEY")):
            missing.append("ANTHROPIC_API_KEY")
        if not image_assets_available():
            missing.append("HERMES_IMAGE_DATA")
        healthy = (healthy and bool(watched) and not missing
                   and bool(storage["ok"]))
    deck = latest_deck(state)
    try:
        latest_bytes = deck.stat().st_size if deck else 0
        latest_fingerprint = lw.deck_fingerprint(deck) if deck else None
    except OSError:
        deck = None
        latest_bytes = 0
        latest_fingerprint = None
    target_min, target_goal = lw.daily_card_targets()
    parsed_cards = lw.nonnegative_card_count(state.get("lastDeckCards", 0))
    card_count = parsed_cards if parsed_cards is not None else 0
    parsed_candidates = lw.nonnegative_card_count(
        state.get("volumeCandidateCards", 0))
    candidate_cards = parsed_candidates if parsed_candidates is not None else 0
    today = datetime.now().strftime("%Y-%m-%d")
    delivered_today = state.get("deliveredOn") == today
    preview_measured_today = state.get("volumePreviewOn") == today
    if delivered_today:
        raw_suitable = state.get("volumeDeliveredCards")
    elif preview_measured_today:
        raw_suitable = state.get("volumeSuitableCards")
    else:
        raw_suitable = 0
    raw_held = (
        state.get("volumeHeldCards")
        if delivered_today or preview_measured_today
        else 0
    )
    if delivered_today:
        counts = lw.validated_card_counts(
            state.get("lastDeckCards"), raw_suitable, raw_held,
            allow_legacy_missing=True,
        )
    elif preview_measured_today:
        counts = lw.validated_card_counts(
            state.get("volumeCandidateCards"), raw_suitable, raw_held,
        )
    else:
        counts = (0, 0, 0)
    volume_counts_valid = counts is not None
    if counts is None:
        suitable_cards, held_cards = 0, 0
    else:
        _total_cards, suitable_cards, held_cards = counts
    if not volume_counts_valid:
        volume_status = "invalid_counts"
        volume_ok = False
        card_shortfall = target_min
    elif delivered_today:
        volume_status = (
            "met" if suitable_cards >= target_min else "under_target")
        volume_ok: bool | None = suitable_cards >= target_min
        card_shortfall = max(0, target_min - suitable_cards)
    else:
        volume_status = "pending"
        volume_ok = None
        card_shortfall = max(0, target_min - suitable_cards)
    return {
        "ok": healthy,
        "service": "valorant-quote-desk",
        "heartbeat": state.get("heartbeat"),
        "lastPoll": state.get("lastPoll"),
        "watched": watched,
        "missingConfig": missing,
        "storageOk": storage["ok"],
        "storageFreeBytes": storage["freeBytes"],
        "storageCapacityBytes": storage["capacityBytes"],
        "queue": len(state.get("queue", [])),
        "storageHold": state.get("storageHold"),
        "live": sorted(state.get("live", {})),
        "processed": len(state.get("processed", [])),
        "lastDeck": Path(state.get("lastDeck", "")).name or None,
        "cards": card_count,
        "candidateCards": candidate_cards,
        "suitableCards": suitable_cards,
        "heldCards": held_cards,
        "volumeCountsValid": volume_counts_valid,
        "volumeOk": volume_ok,
        "volumeStatus": volume_status,
        "cardTargetMin": target_min,
        "cardTargetGoal": target_goal,
        "cardShortfall": card_shortfall,
        "latestDeck": deck.name if deck else None,
        "latestFingerprint": latest_fingerprint,
        "latestBytes": latest_bytes,
        "latestUrl": state.get("publicDeckUrl", "/latest"),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "VQD/1"

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        self.end_headers()
        self.wfile.write(body)

    def _deck(
        self,
        path: Path,
        expected_fingerprint: str,
        send_body: bool = True,
    ) -> None:
        try:
            root = lw.DECK_DIR.resolve(strict=True)
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root) or resolved.suffix != ".html":
                raise OSError("deck path escapes configured directory")
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fh = os.fdopen(os.open(resolved, flags), "rb")
        except (OSError, ValueError):
            self.send_error(HTTPStatus.NOT_FOUND, "No quote deck is ready yet")
            return
        with fh:
            opened = os.fstat(fh.fileno())
            if not stat.S_ISREG(opened.st_mode):
                self.send_error(HTTPStatus.NOT_FOUND,
                                "No quote deck is ready yet")
                return
            digest = hashlib.sha256()
            size = 0
            while chunk := fh.read(1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
            actual_fingerprint = f"{resolved.name}:{size}:{digest.hexdigest()}"
            if (size != opened.st_size
                    or actual_fingerprint != expected_fingerprint):
                self.send_error(HTTPStatus.NOT_FOUND,
                                "No quote deck is ready yet")
                return
            fh.seek(0)
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
            self.end_headers()
            if not send_body:
                return
            # Decks can exceed 50 MB because both 5:7 images are embedded.
            # Stream rather than allocating a second full copy in a Hobby
            # container.
            while chunk := fh.read(1024 * 1024):
                self.wfile.write(chunk)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        route = urlparse(self.path).path
        if route == "/":
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", "/latest")
            self.end_headers()
            return
        if route in {"/health", "/healthz"}:
            payload = health_payload()
            self._json(payload, HTTPStatus.OK if payload["ok"]
                       else HTTPStatus.SERVICE_UNAVAILABLE)
            return
        if route == "/status.json":
            self._json(health_payload())
            return
        if route == "/latest":
            state = lw.load_state()
            self._deck(
                latest_deck(state) or Path("/nonexistent"),
                str(state.get("openedFingerprint") or ""),
            )
            return
        if route.startswith("/decks/"):
            name = Path(unquote(route.removeprefix("/decks/"))).name
            if not name.endswith(".html"):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            state = lw.load_state()
            authorized = latest_deck(state)
            self._deck(
                authorized
                if authorized is not None and authorized.name == name
                else Path("/nonexistent"),
                str(state.get("openedFingerprint") or ""),
            )
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_HEAD(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        route = urlparse(self.path).path
        if route == "/latest":
            state = lw.load_state()
            self._deck(
                latest_deck(state) or Path("/nonexistent"),
                str(state.get("openedFingerprint") or ""),
                send_body=False,
            )
            return
        if route.startswith("/decks/"):
            name = Path(unquote(route.removeprefix("/decks/"))).name
            if name.endswith(".html"):
                state = lw.load_state()
                authorized = latest_deck(state)
                self._deck(
                    authorized
                    if authorized is not None and authorized.name == name
                    else Path("/nonexistent"),
                    str(state.get("openedFingerprint") or ""),
                    send_body=False,
                )
                return
        self.send_error(HTTPStatus.NOT_FOUND)

    def log_message(self, format: str, *args) -> None:
        log.info("http %s", format % args)


def make_server(host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Telegram's Bot API token is part of the request path. Never allow a
    # future DEBUG switch to emit provider URLs into Railway logs.
    for name in ("urllib3", "httpx", "httpcore", "openai", "requests"):
        logging.getLogger(name).setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serve quote-desk health and decks")
    parser.add_argument(
        "--serve-only",
        action="store_true",
        help="serve health/deck endpoints without starting the live watcher",
    )
    args = parser.parse_args(argv)

    configure_logging(os.environ.get("LOG_LEVEL", "INFO"))
    lw.DECK_DIR.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("PORT", "8080"))
    server = make_server("0.0.0.0", port)
    stop_janitor = threading.Event()
    janitor = threading.Thread(target=storage_janitor, args=(stop_janitor,),
                               daemon=True, name="vqd-storage-janitor")
    janitor.start()
    log.info("HTTP ready on :%d; /latest serves the morning deck", port)

    if args.serve_only:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop_janitor.set()
            janitor.join(timeout=5)
            server.shutdown()
            server.server_close()
        return 0

    thread = threading.Thread(target=server.serve_forever, daemon=True,
                              name="vqd-http")
    thread.start()
    try:
        return lw.main()
    finally:
        stop_janitor.set()
        janitor.join(timeout=5)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
