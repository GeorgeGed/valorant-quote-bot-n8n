#!/usr/bin/env python3
"""Open each new hosted quote deck once on this Mac.

Two services publish a deck. The Railway worker, which this opener was written
for, and the Cloud Run job, which is where the deck is actually built now. On
27 September 2026 the Cloud Run deck had 148 cards and Railway's had one, and
because the launchd job still pointed at Railway that is the one that opened.
George: "i only got 1 quote card this morning". So the opener now reads either
shape of status document: Railway's latestFingerprint/latestBytes, or the
cloud deck's fingerprint/bytes/url written next to the deck in its bucket.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin


def desired_deck(status: dict, previous: dict,
                 status_url: str) -> tuple[str, str] | None:
    """Return ``(fingerprint, URL)`` only for a new non-empty deck."""
    fingerprint = str(status.get("latestFingerprint") or status.get("fingerprint") or "")
    try:
        size = int(status.get("latestBytes") or status.get("bytes") or 0)
    except (TypeError, ValueError):
        size = 0
    if not fingerprint or size <= 0:
        return None
    if previous.get("openedFingerprint") == fingerprint:
        return None
    # The configured status origin is trusted; status data is not. The deck is
    # opened on that same origin — the fixed /latest path, or the url the
    # status names when it points at the very same host — so no status
    # document can redirect Chrome somewhere else.
    named = str(status.get("url") or "")
    if named:
        from urllib.parse import urlsplit
        here, there = urlsplit(status_url), urlsplit(named)
        if (there.scheme, there.netloc) == (here.scheme, here.netloc):
            return fingerprint, named
    return fingerprint, urljoin(status_url, "/latest")


def run_once(status_url: str, state_path: Path, *, fetcher=None,
             validate_fn=None, open_fn=None) -> bool:
    """Serialize the complete open transaction across launchd/manual runs."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = state_path.with_suffix(".lock")
    with lock_path.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return _run_locked(
            status_url, state_path, fetcher=fetcher,
            validate_fn=validate_fn, open_fn=open_fn)


def _run_locked(status_url: str, state_path: Path, *, fetcher=None,
                validate_fn=None, open_fn=None) -> bool:
    """Open one changed deck and record it only after Chrome accepts it."""
    try:
        previous = json.loads(state_path.read_text())
    except (OSError, ValueError, TypeError):
        previous = {}

    if fetcher is None:
        request = urllib.request.Request(status_url, headers={
            "User-Agent": "vqd-cloud-opener/1.0"})
        with urllib.request.urlopen(request, timeout=30) as response:
            status = json.loads(response.read())
    else:
        status = fetcher(status_url)

    wanted = desired_deck(status, previous, status_url)
    if not wanted:
        return False
    fingerprint, deck_url = wanted
    if validate_fn is None:
        request = urllib.request.Request(deck_url, method="HEAD", headers={
            "User-Agent": "vqd-cloud-opener/1.0"})
        with urllib.request.urlopen(request, timeout=30) as response:
            content_type = response.headers.get("Content-Type", "")
            content_length = int(response.headers.get("Content-Length", "0"))
            validated = (
                response.status == 200
                and content_type.startswith("text/html")
                # Same two shapes as desired_deck: Railway names it latestBytes,
                # the cloud deck names it bytes. A KeyError here would have made
                # every cloud deck fail its check instead of opening.
                and content_length == int(status.get("latestBytes")
                                          or status.get("bytes") or 0)
            )
    else:
        validated = bool(validate_fn(deck_url))
    if not validated:
        return False
    if open_fn is None:
        if sys.platform != "darwin":
            return False
        result = subprocess.run(
            ["/usr/bin/open", "-a", "Google Chrome", deck_url],
            check=False,
            timeout=30,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        opened = result.returncode == 0
    else:
        opened = bool(open_fn(deck_url))
    if not opened:
        return False

    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "openedFingerprint": fingerprint,
        "openedUrl": deck_url,
        "openedAt": datetime.now(timezone.utc).isoformat(),
    }
    fd, tmp_name = tempfile.mkstemp(prefix=state_path.name + ".",
                                    dir=state_path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(payload, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, state_path)
    finally:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--status-url",
        default=os.environ.get(
            "VQD_CLOUD_STATUS_URL",
            "https://quote-desk-worker-production.up.railway.app/status.json",
        ),
    )
    parser.add_argument(
        "--state",
        type=Path,
        default=Path.home() / "vqd-data" / "cloud_deck_open.json",
    )
    args = parser.parse_args(argv)
    try:
        run_once(args.status_url, args.state)
    except Exception as exc:  # the next five-minute tick retries
        print(f"cloud deck check failed: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
