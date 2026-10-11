"""One-shot recovery decks open themselves when fresh priority VODs finish."""

from __future__ import annotations

import contextlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import deliver_when_ready as dwr  # noqa: E402


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(dwr, "DATA", tmp_path)
    monkeypatch.setattr(dwr, "REQUEST", tmp_path / "request.json")
    monkeypatch.setattr(dwr, "LOCK", tmp_path / "request.lock")
    monkeypatch.setattr(dwr, "LOG", tmp_path / "request.log")
    return tmp_path


def req(vods, *, deadline_hours=1):
    t = datetime.now(timezone.utc)
    return {
        "status": "waiting",
        "tag": "fresh-test",
        "requestedAt": t.isoformat(),
        "deadlineAt": (t + timedelta(hours=deadline_hours)).isoformat(),
        "vods": [{"login": login, "vod": vod} for login, vod in vods],
    }


def fake_state(tmp_path, completed):
    rows = []
    for login, vod in completed:
        batch = tmp_path / f"c-{login}-{vod}.json"
        batch.write_text('{"quotes": [{"verbatimQuote": "x"}]}')
        rows.append({"login": login, "vod": vod, "batch": str(batch)})
    return {"processed": rows, "queue": []}


def wire_state(monkeypatch, state):
    monkeypatch.setattr(dwr.lw, "load_state", lambda: dict(state))

    @contextlib.contextmanager
    def transaction():
        yield state

    monkeypatch.setattr(dwr.lw, "state_transaction", transaction)


def test_pending_is_silent_and_does_not_build(isolated, monkeypatch):
    dwr.save_request(req([("gofns", "100"), ("sliggytv", "200")]))
    wire_state(monkeypatch, fake_state(isolated, [("gofns", "100")]))
    monkeypatch.setattr(dwr.lw, "build_deck",
                        lambda *a, **k: pytest.fail("built before ready"))

    assert dwr.tick() == 0
    assert dwr.load_request()["status"] == "waiting"


def test_ready_builds_only_the_explicit_target_batches(isolated, monkeypatch):
    request = req([("gofns", "100"), ("sliggytv", "200")])
    dwr.save_request(request)
    state = fake_state(isolated, [("gofns", "100"),
                                  ("sliggytv", "200"),
                                  ("old", "999")])
    wire_state(monkeypatch, state)

    deck = isolated / "fresh-test.html"
    deck.write_text('<div class="card"></div>')
    built = []

    def build(tag, batches):
        built.extend(Path(p).name for p in batches)
        return deck

    monkeypatch.setattr(dwr.lw, "build_deck", build)
    monkeypatch.setattr(dwr.lw, "deck_card_count", lambda tag: 2)
    monkeypatch.setattr(dwr.lw, "open_deck", lambda deck, state, **_k: True)

    assert dwr.tick() == 0
    assert set(built) == {"c-gofns-100.json", "c-sliggytv-200.json"}
    assert "c-old-999.json" not in built, "old recent output leaked into recovery"
    done = dwr.load_request()
    assert done["status"] == "delivered"
    assert done["cards"] == 2


def test_deadline_builds_the_completed_subset(isolated, monkeypatch):
    request = req([("gofns", "100"), ("sliggytv", "200")], deadline_hours=-1)
    dwr.save_request(request)
    state = fake_state(isolated, [("gofns", "100")])
    wire_state(monkeypatch, state)

    deck = isolated / "fresh-test.html"
    deck.write_text('<div class="card"></div>')
    monkeypatch.setattr(dwr.lw, "build_deck", lambda tag, batches: deck)
    monkeypatch.setattr(dwr.lw, "deck_card_count", lambda tag: 1)
    published = []
    monkeypatch.setattr(
        dwr.lw,
        "open_deck",
        lambda deck, state, **kwargs: published.append(kwargs) or True,
    )

    assert dwr.tick() == 0
    done = dwr.load_request()
    assert done["status"] == "delivered"
    assert done["missingVods"] == ["200"]
    assert published == [{"cards": 1, "delivery_complete": False}]
    assert state["deliveryComplete"] is False


def test_zero_completed_at_deadline_stays_retryable(isolated, monkeypatch):
    dwr.save_request(req([("gofns", "100")], deadline_hours=-1))
    wire_state(monkeypatch, fake_state(isolated, []))
    monkeypatch.setattr(dwr.lw, "build_deck",
                        lambda *a, **k: pytest.fail("nothing to build"))

    assert dwr.tick() == 1
    assert dwr.load_request()["status"] == "waiting"


def test_recovery_persists_new_card_count_before_cloud_publish(isolated, monkeypatch):
    dwr.save_request(req([("gofns", "100")]))
    state: dict = fake_state(isolated, [("gofns", "100")])
    state["lastDeckCards"] = 58
    wire_state(monkeypatch, state)
    deck = isolated / "fresh-test.html"
    deck.write_text('<div class="card"></div>')
    monkeypatch.setattr(dwr.lw, "build_deck", lambda tag, batches: deck)
    monkeypatch.setattr(dwr.lw, "deck_card_count", lambda tag: 2)

    def publish(_deck, live, *, cards, delivery_complete):
        assert cards == 2
        assert delivery_complete is True
        assert live["lastDeckCards"] == 2
        assert live["lastDeck"] == str(deck)
        return True

    monkeypatch.setattr(dwr.lw, "open_deck", publish)

    assert dwr.tick() == 0


def test_open_failure_still_leaves_the_deck_pending(isolated, monkeypatch):
    dwr.save_request(req([("gofns", "100")]))
    state = fake_state(isolated, [("gofns", "100")])
    wire_state(monkeypatch, state)
    deck = isolated / "fresh-test.html"
    deck.write_text('<div class="card"></div>')
    monkeypatch.setattr(dwr.lw, "build_deck", lambda tag, batches: deck)
    monkeypatch.setattr(dwr.lw, "deck_card_count", lambda tag: 1)

    def deferred(path, live, **_kwargs):
        live["pendingDeck"] = str(path)
        return False

    monkeypatch.setattr(dwr.lw, "open_deck", deferred)
    assert dwr.tick() == 0
    assert dwr.load_request()["openedNow"] is False


def test_normal_build_cap_limits_speaker_overconcentration():
    """The overnight deck caps how many cards one speaker can fill it with.

    The cap is configurable now (VQD_DECK_PER_STREAMER, set to 0 on the cloud
    desk, which wants every card that passes the gates), so this asserts the
    contract rather than the literal: the collect step is always given the
    configured cap, and the built-in default is still twelve.
    """
    source = (WORKER / "live_watch.py").read_text()
    assert '"--per-streamer", str(DECK_PER_STREAMER)' in source
    assert 'DECK_PER_STREAMER = int(os.environ.get("VQD_DECK_PER_STREAMER", "12"))' \
        in source
