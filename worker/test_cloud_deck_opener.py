"""The Mac bridge opens each new Railway deck once."""

from __future__ import annotations

import fcntl
import json
import sys
from pathlib import Path

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import cloud_deck_opener as opener  # noqa: E402


def test_new_nonempty_deck_resolves_to_public_latest_url():
    status = {
        "latestFingerprint": "sep07.html:1000:123",
        "latestBytes": 1000,
        "latestUrl": "/latest",
    }
    assert opener.desired_deck(
        status, previous={},
        status_url="https://quotes.example/status.json",
    ) == ("sep07.html:1000:123", "https://quotes.example/latest")


def test_status_cannot_redirect_chrome_off_origin():
    status = {
        "latestFingerprint": "new",
        "latestBytes": 1000,
        "latestUrl": "https://attacker.invalid/fake",
    }
    assert opener.desired_deck(
        status, {}, "https://quotes.example/status.json",
    ) == ("new", "https://quotes.example/latest")


def test_same_or_empty_deck_is_not_opened_again():
    previous = {"openedFingerprint": "same"}
    assert opener.desired_deck(
        {"latestFingerprint": "same", "latestBytes": 10, "latestUrl": "/latest"},
        previous,
        "https://quotes.example/status.json",
    ) is None
    assert opener.desired_deck(
        {"latestFingerprint": "new", "latestBytes": 0, "latestUrl": "/latest"},
        previous,
        "https://quotes.example/status.json",
    ) is None


def test_successful_open_is_persisted_atomically(tmp_path):
    state_path = tmp_path / "cloud-open.json"
    seen = []
    status = {
        "latestFingerprint": "sep07.html:1000:123",
        "latestBytes": 1000,
        "latestUrl": "/latest",
    }

    assert opener.run_once(
        "https://quotes.example/status.json",
        state_path,
        fetcher=lambda _url: status,
        validate_fn=lambda _url: True,
        open_fn=lambda url: seen.append(url) or True,
    ) is True
    assert seen == ["https://quotes.example/latest"]
    assert json.loads(state_path.read_text())["openedFingerprint"] == \
        "sep07.html:1000:123"


def test_invalid_latest_response_is_not_opened_or_recorded(tmp_path):
    state_path = tmp_path / "cloud-open.json"
    events = []
    status = {
        "latestFingerprint": "new-fingerprint",
        "latestBytes": 1000,
        "latestUrl": "/latest",
    }

    assert opener.run_once(
        "https://quotes.example/status.json",
        state_path,
        fetcher=lambda _url: status,
        validate_fn=lambda url: events.append(("validate", url)) or False,
        open_fn=lambda url: events.append(("open", url)) or True,
    ) is False
    assert events == [("validate", "https://quotes.example/latest")]
    assert not state_path.exists()


def test_existing_opener_lock_prevents_duplicate_open(tmp_path):
    state_path = tmp_path / "cloud-open.json"
    lock_path = state_path.with_suffix(".lock")
    events = []
    with lock_path.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert opener.run_once(
            "https://quotes.example/status.json",
            state_path,
            fetcher=lambda _url: events.append("fetch") or {},
            validate_fn=lambda _url: True,
            open_fn=lambda _url: events.append("open") or True,
        ) is False
    assert events == []


def test_cli_wires_status_url_and_state_path(tmp_path, monkeypatch):
    calls = []
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(
        opener, "run_once",
        lambda status_url, state: calls.append((status_url, state)) or False,
    )

    assert opener.main([
        "--status-url", "https://quotes.example/status.json",
        "--state", str(state_path),
    ]) == 0
    assert calls == [("https://quotes.example/status.json", state_path)]
