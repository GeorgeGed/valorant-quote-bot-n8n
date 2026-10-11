"""The deck is a window that appears, not a file that gets announced.

The editor's rule: "no point having it on disk — needs to be automatically
launched in Google Chrome when ready each time, do not send otherwise."

Before this, the watcher wrote ~/vqd-clips/sep02.html and logged a path. That
is not delivery: someone still has to be told it exists and go and open it,
which is the manual step the watcher was built to remove.

Two guards, because an unwanted window is worse than no window:

  * An EMPTY deck is never opened. A night with no usable cards should look
    like silence, not a blank page demanding attention.

  * The SAME deck is never opened twice. Catch-up runs on every restart, and
    the watcher restarts whenever the laptop wakes — without this, reopening
    the laptop would reopen this morning's deck every time.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

import live_watch
from live_watch import open_deck


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    return {}


@pytest.fixture
def opens(monkeypatch):
    """Record what would be handed to `open`, without opening anything."""
    calls = []

    class Done:
        returncode = 0
        stderr = ""
        # open_deck probes the display first; report awake so it proceeds.
        stdout = "   UserIsActive                   1\n"

    def fake(cmd, **kw):
        if cmd[:1] == ["open"]:
            calls.append(cmd)
        return Done()

    monkeypatch.setattr(live_watch.subprocess, "run", fake)
    return calls


def test_a_ready_deck_is_opened_in_chrome(tmp_path, state, opens):
    deck = tmp_path / "sep02.html"
    deck.write_text("<html></html>")

    assert open_deck(deck, state) is True
    assert opens == [["open", "-a", "Google Chrome", str(deck)]]


def test_the_same_deck_is_not_opened_twice(tmp_path, state, opens):
    """Catch-up reruns on every restart; the laptop waking must not reopen."""
    deck = tmp_path / "sep02.html"
    deck.write_text("<html></html>")

    open_deck(deck, state)
    assert open_deck(deck, state) is False
    assert len(opens) == 1


def test_same_size_same_second_different_content_has_new_fingerprint(tmp_path):
    deck = tmp_path / "sep07.html"
    fixed = 1_788_720_000
    deck.write_text("AAAA")
    os.utime(deck, (fixed, fixed))
    first = live_watch.deck_fingerprint(deck)

    deck.write_text("BBBB")
    os.utime(deck, (fixed, fixed))
    second = live_watch.deck_fingerprint(deck)

    assert second != first


def test_a_new_deck_opens_even_after_an_earlier_one(tmp_path, state, opens):
    first = tmp_path / "sep01.html"
    second = tmp_path / "sep02.html"
    for path in (first, second):
        path.write_text("<html></html>")

    open_deck(first, state)
    assert open_deck(second, state) is True
    assert len(opens) == 2


def test_a_missing_deck_opens_nothing(tmp_path, state, opens):
    assert open_deck(tmp_path / "gone.html", state) is False
    assert opens == []


def test_a_chrome_failure_is_reported_not_recorded(tmp_path, state, monkeypatch):
    """If Chrome did not open, the deck must not be marked as shown."""
    deck = tmp_path / "sep02.html"
    deck.write_text("<html></html>")

    class Failed:
        returncode = 1
        stderr = "Unable to find application named 'Google Chrome'"
        stdout = "   UserIsActive                   1\n"

    monkeypatch.setattr(live_watch.subprocess, "run", lambda *a, **k: Failed())

    assert open_deck(deck, state) is False
    assert "openedDeck" not in state, "a failed open must be retryable"


def test_an_empty_deck_is_not_delivered(tmp_path, monkeypatch):
    """A night with no cards should be silence, not a blank page."""
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches=None: tmp_path / "deck.html")
    monkeypatch.setattr(live_watch, "deck_card_count", lambda tag: 0)
    monkeypatch.setattr(live_watch, "recent_batches", lambda s, **k: [])

    opened = []
    monkeypatch.setattr(live_watch, "open_deck",
                        lambda d, s, **_k: opened.append(d) or True)

    assert live_watch.deliver({}) is None
    assert opened == [], "an empty deck must never take over the screen"


def test_a_deck_with_cards_is_delivered(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    deck = tmp_path / "deck.html"
    deck.write_text("<html></html>")
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches=None: deck)
    monkeypatch.setattr(live_watch, "deck_card_count", lambda tag: 7)
    monkeypatch.setattr(live_watch, "recent_batches", lambda s, **k: [])

    opened = []
    monkeypatch.setattr(
        live_watch,
        "open_deck",
        lambda d, s, **kwargs: opened.append((d, kwargs)) or True,
    )

    state = {}
    # Pin the clock inside the morning window. Before delivery was scheduled
    # this passed at any hour; now it would depend on when the suite is run.
    from datetime import datetime

    morning = datetime(2026, 9, 4, 9, 30)
    assert live_watch.deliver(state, now=morning) == deck
    assert opened == [(deck, {"cards": 7, "delivery_complete": True})]
    assert state["lastDeckCards"] == 7


def test_nothing_to_build_delivers_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(live_watch, "build_deck", lambda tag, batches=None: None)
    monkeypatch.setattr(live_watch, "recent_batches", lambda s, **k: [])

    opened = []
    monkeypatch.setattr(live_watch, "open_deck",
                        lambda d, s, **_k: opened.append(d) or True)

    assert live_watch.deliver({}) is None
    assert opened == []


# ------------------------------------------------------- asleep / wake


def test_a_deck_built_while_asleep_is_queued_not_fired(tmp_path, state,
                                                       opens, monkeypatch):
    """Most of these streams end overnight; this Mac sleeps after a minute."""
    monkeypatch.setattr(live_watch, "display_is_asleep", lambda: True)
    deck = tmp_path / "sep02.html"
    deck.write_text("<html></html>")

    assert open_deck(deck, state) is False
    assert opens == [], "opening into a sleeping display loses the window"
    assert state["pendingDeck"] == str(deck)


def test_the_queued_deck_opens_on_wake(tmp_path, state, opens, monkeypatch):
    deck = tmp_path / "sep02.html"
    deck.write_text("<html></html>")

    monkeypatch.setattr(live_watch, "display_is_asleep", lambda: True)
    open_deck(deck, state)

    monkeypatch.setattr(live_watch, "display_is_asleep", lambda: False)
    assert live_watch.open_pending_deck(state) is True
    assert opens == [["open", "-a", "Google Chrome", str(deck)]]
    assert "pendingDeck" not in state


def test_queued_deck_passes_its_bound_card_count_on_wake(
        tmp_path, state, monkeypatch):
    deck = tmp_path / "sep02.html"
    deck.write_text('<div data-review-card="1"></div>')
    state.update({"pendingDeck": str(deck), "pendingDeckCards": 7})
    monkeypatch.setattr(live_watch, "display_is_asleep", lambda: False)
    seen = []

    def show(path, _state, *, cards):
        seen.append((path, cards))
        return True

    monkeypatch.setattr(live_watch, "open_deck", show)

    assert live_watch.open_pending_deck(state) is True
    assert seen == [(deck, 7)]


def test_a_queued_deck_stays_queued_while_still_asleep(tmp_path, state,
                                                       opens, monkeypatch):
    monkeypatch.setattr(live_watch, "display_is_asleep", lambda: True)
    deck = tmp_path / "sep02.html"
    deck.write_text("<html></html>")
    open_deck(deck, state)

    assert live_watch.open_pending_deck(state) is False
    assert opens == []
    assert state["pendingDeck"] == str(deck)


def test_nothing_queued_is_a_no_op(state, monkeypatch):
    monkeypatch.setattr(live_watch, "display_is_asleep", lambda: False)
    assert live_watch.open_pending_deck(state) is False


def test_an_already_shown_deck_is_not_reopened_on_wake(tmp_path, state,
                                                       opens, monkeypatch):
    """Waking the laptop repeatedly must not reopen this morning's deck."""
    monkeypatch.setattr(live_watch, "display_is_asleep", lambda: False)
    deck = tmp_path / "sep02.html"
    deck.write_text("<html></html>")
    open_deck(deck, state)

    state["pendingDeck"] = str(deck)
    assert live_watch.open_pending_deck(state) is False
    assert len(opens) == 1


def test_unknown_power_state_counts_as_awake(monkeypatch):
    """A deck that never opens is worse than one opened at a bad moment."""
    class Broken:
        stdout = "Internal failure: Failed to get power state information"
    monkeypatch.setattr(live_watch.subprocess, "run", lambda *a, **k: Broken())
    assert live_watch.display_is_asleep() is False


def test_pmset_failure_counts_as_awake(monkeypatch):
    def boom(*a, **k):
        raise OSError("pmset missing")
    monkeypatch.setattr(live_watch.subprocess, "run", boom)
    assert live_watch.display_is_asleep() is False


def test_the_assertion_summary_is_parsed(monkeypatch):
    """The real shape of `pmset -g assertions` on this machine."""
    class Out:
        stdout = ("Assertion status system-wide:\n"
                  "   BackgroundTask                 0\n"
                  "   UserIsActive                   0\n"
                  "   PreventUserIdleDisplaySleep    0\n")
    monkeypatch.setattr(live_watch.subprocess, "run", lambda *a, **k: Out())
    assert live_watch.display_is_asleep() is True

    class Awake:
        stdout = "   UserIsActive                   1\n"
    monkeypatch.setattr(live_watch.subprocess, "run", lambda *a, **k: Awake())
    assert live_watch.display_is_asleep() is False


def test_cloud_delivery_publishes_a_stable_url_not_macos_open(
        tmp_path, state, monkeypatch):
    deck = tmp_path / "sep07.html"
    deck.write_text('<div class="card"></div>')
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    monkeypatch.setattr(
        live_watch.subprocess, "run",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("cloud delivery tried to run macOS open/pmset")))

    assert open_deck(deck, state, cards=1, delivery_complete=True) is True
    assert state["publicDeckUrl"] == "https://quotes.example.railway.app/latest"
    assert state["openedDeck"] == str(deck)


def test_cloud_publish_registers_fingerprint_url_and_count_together(
        tmp_path, state, monkeypatch):
    deck = tmp_path / "sep08.html"
    deck.write_text('<div data-review-card="1"></div>')
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    monkeypatch.setattr(live_watch, "retry_cloud_notification", lambda _state: False)

    assert open_deck(deck, state, cards=2, delivery_complete=True) is True

    fresh = live_watch.load_state()
    fingerprint = live_watch.deck_fingerprint(deck)
    record = fresh["pendingCloudNotifications"][fingerprint]
    assert record["fingerprint"] == fingerprint
    assert record["url"] == "https://quotes.example.railway.app/latest"
    assert record["cards"] == 2
    assert record["complete"] is True
    assert fresh["openedFingerprint"] == fingerprint
    assert fresh["lastDeckCards"] == 2


def test_cloud_publish_rejects_malformed_suitable_card_state(
        tmp_path, state, monkeypatch):
    deck = tmp_path / "malformed-volume.html"
    deck.write_text('<div data-review-card="1"></div>' * 30)
    state.update({
        "volumeDeliveredCards": "not-a-number",
        "volumeHeldCards": 24,
    })
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    monkeypatch.setattr(live_watch, "retry_cloud_notification", lambda _state: False)

    assert open_deck(deck, state, cards=30, delivery_complete=True) is False
    assert "openedDeck" not in state
    assert not live_watch.STATE.exists()


def test_cloud_publish_rejects_inconsistent_suitable_and_held_counts(
        tmp_path, state, monkeypatch):
    deck = tmp_path / "inconsistent-volume.html"
    deck.write_text('<div data-review-card="1"></div>' * 30)
    state.update({
        "volumeDeliveredCards": 6,
        "volumeHeldCards": 23,
    })
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    monkeypatch.setattr(live_watch, "retry_cloud_notification", lambda _state: False)

    assert open_deck(deck, state, cards=30, delivery_complete=True) is False
    assert "openedDeck" not in state
    assert not live_watch.STATE.exists()


def test_incomplete_cloud_deck_updates_latest_without_notification_eligibility(
        tmp_path, state, monkeypatch):
    deck = tmp_path / "partial.html"
    deck.write_text('<div data-review-card="1"></div>')
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    notifications = []
    monkeypatch.setattr(
        live_watch,
        "retry_cloud_notification",
        lambda _state: notifications.append("called") or False,
    )

    assert open_deck(deck, state, cards=1, delivery_complete=False) is True
    fresh = live_watch.load_state()
    assert fresh["publicDeckUrl"].endswith("/latest")
    assert not fresh.get("pendingCloudNotifications")
    assert notifications == []


def test_completed_boundary_upgrades_the_same_hosted_fingerprint(
        tmp_path, state, monkeypatch):
    deck = tmp_path / "same.html"
    deck.write_text('<div data-review-card="1"></div>')
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    notifications = []
    monkeypatch.setattr(
        live_watch,
        "retry_cloud_notification",
        lambda _state: notifications.append("called") or False,
    )

    assert open_deck(deck, state, cards=1, delivery_complete=False) is True
    assert open_deck(deck, state, cards=1, delivery_complete=True) is True
    fresh = live_watch.load_state()
    fingerprint = live_watch.deck_fingerprint(deck)
    assert fresh["pendingCloudNotifications"][fingerprint]["complete"] is True
    assert notifications == ["called"]


def test_completed_boundary_replaces_a_legacy_incomplete_record(
        tmp_path, state, monkeypatch):
    deck = tmp_path / "legacy.html"
    deck.write_text('<div data-review-card="1"></div>')
    fingerprint = live_watch.deck_fingerprint(deck)
    state.update({
        "openedFingerprint": fingerprint,
        "pendingCloudNotifications": {
            fingerprint: {
                "fingerprint": fingerprint,
                "url": "https://quotes.example.railway.app/latest",
                "cards": 1,
                "createdAt": "2026-09-10T08:00:00+00:00",
            }
        },
    })
    live_watch.save_state(state)
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    monkeypatch.setattr(live_watch, "retry_cloud_notification", lambda _state: False)

    assert open_deck(deck, state, cards=1, delivery_complete=True) is True
    fresh = live_watch.load_state()
    assert fresh["pendingCloudNotifications"][fingerprint]["complete"] is True


def test_new_completed_latest_supersedes_older_unnotified_latest(
        tmp_path, state, monkeypatch):
    old_fingerprint = "old.html:1:old"
    state.update({
        "openedFingerprint": old_fingerprint,
        "publicDeckUrl": "https://quotes.example.railway.app/latest",
        "pendingCloudNotifications": {
            old_fingerprint: {
                "fingerprint": old_fingerprint,
                "url": "https://quotes.example.railway.app/latest",
                "cards": 3,
                "complete": True,
                "createdAt": "2026-09-10T08:00:00+00:00",
            },
        },
    })
    live_watch.save_state(state)
    deck = tmp_path / "new.html"
    deck.write_text('<div data-review-card="1"></div>')
    new_fingerprint = live_watch.deck_fingerprint(deck)
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    monkeypatch.setattr(live_watch, "retry_cloud_notification", lambda _state: False)

    assert open_deck(deck, state, cards=8, delivery_complete=True) is True

    fresh = live_watch.load_state()
    old = fresh["pendingCloudNotifications"][old_fingerprint]
    assert old["supersededBy"] == new_fingerprint
    assert old["supersededAt"]
    selected = live_watch._pending_cloud_notification(fresh)
    assert selected is not None
    assert selected["fingerprint"] == new_fingerprint
    assert selected["cards"] == 8


def test_equivalent_latest_urls_are_superseded(
        tmp_path, state, monkeypatch):
    old_fingerprint = "old.html:1:old"
    state.update({
        "openedFingerprint": old_fingerprint,
        "publicDeckUrl": "https://quotes.example.railway.app/latest/",
        "pendingCloudNotifications": {
            old_fingerprint: {
                "fingerprint": old_fingerprint,
                "url": "https://quotes.example.railway.app/latest/?source=retry",
                "cards": 3,
                "complete": True,
                "createdAt": "2026-09-10T08:00:00+00:00",
            },
        },
    })
    live_watch.save_state(state)
    deck = tmp_path / "new.html"
    deck.write_text('<div data-review-card="1"></div>')
    new_fingerprint = live_watch.deck_fingerprint(deck)
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    monkeypatch.setattr(live_watch, "retry_cloud_notification", lambda _state: False)

    assert open_deck(deck, state, cards=8, delivery_complete=True) is True

    fresh = live_watch.load_state()
    old = fresh["pendingCloudNotifications"][old_fingerprint]
    assert old["supersededBy"] == new_fingerprint
    assert old["supersededAt"]
    selected = live_watch._pending_cloud_notification(fresh)
    assert selected is not None
    assert selected["fingerprint"] == new_fingerprint


def test_cloud_publish_repairs_a_malformed_pending_queue(
        tmp_path, state, monkeypatch):
    deck = tmp_path / "complete.html"
    deck.write_text('<div data-review-card="1"></div>')
    state["pendingCloudNotifications"] = [{"malformed": True}]
    live_watch.save_state(state)
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    monkeypatch.setattr(live_watch, "retry_cloud_notification", lambda _state: False)

    assert open_deck(deck, state, cards=1, delivery_complete=True) is True
    fresh = live_watch.load_state()
    fingerprint = live_watch.deck_fingerprint(deck)
    assert fresh["pendingCloudNotifications"][fingerprint]["complete"] is True


def test_cloud_publish_rejects_an_empty_fingerprint_before_state_or_notify(
        tmp_path, state, monkeypatch):
    deck = tmp_path / "sep08.html"
    deck.write_text('<div data-review-card="1"></div>')
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    monkeypatch.setattr(live_watch, "deck_fingerprint", lambda _deck: "")
    notifications = []
    monkeypatch.setattr(
        live_watch,
        "retry_cloud_notification",
        lambda _state: notifications.append("called") or False,
    )

    assert open_deck(deck, state, cards=1, delivery_complete=True) is False

    fresh = live_watch.load_state()
    assert "openedFingerprint" not in fresh
    assert "pendingCloudNotifications" not in fresh
    assert "lastDeck" not in fresh
    assert notifications == []


def test_cloud_notification_sends_the_stable_url_and_marks_it(monkeypatch, state):
    sent = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class Requests:
        @staticmethod
        def post(url, data, timeout):
            sent.append((url, data, timeout))
            return Response()

    fingerprint = "sep07.html:123:9"
    state.update({
        "pendingCloudNotifications": {
            fingerprint: {
                "fingerprint": fingerprint,
                "url": "https://quotes.example.railway.app/latest",
                "cards": 24,
                "complete": True,
                "createdAt": "2026-09-07T22:00:00+00:00",
            }
        },
    })
    live_watch.save_state(state)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("VQD_TELEGRAM_CHAT_ID", "123456789")
    monkeypatch.setitem(__import__("sys").modules, "requests", Requests)

    assert live_watch.retry_cloud_notification(state)
    assert sent[0][1]["chat_id"] == "123456789"
    assert "24 cards" in sent[0][1]["text"]
    assert state["notifiedFingerprint"] == fingerprint


def test_notification_uses_the_count_bound_to_its_fingerprint(monkeypatch, state):
    sent = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class Requests:
        @staticmethod
        def post(_url, data, timeout):
            sent.append((data, timeout))
            return Response()

    state.update({
        "lastDeckCards": 58,
        "pendingCloudNotifications": {
            "new-deck-fingerprint": {
                "fingerprint": "new-deck-fingerprint",
                "url": "https://quotes.example.railway.app/latest",
                "cards": 2,
                "complete": True,
                "createdAt": "2026-09-07T22:00:00+00:00",
            }
        },
    })
    live_watch.save_state(state)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("VQD_TELEGRAM_CHAT_ID", "123456789")
    monkeypatch.setitem(__import__("sys").modules, "requests", Requests)

    assert live_watch.retry_cloud_notification(state) is True
    assert "2 cards" in sent[0][0]["text"]
    assert "58 cards" not in sent[0][0]["text"]


def test_under_target_notification_says_exactly_how_short_it_is(monkeypatch):
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")

    message = live_watch.cloud_notification_message(
        6, "https://quotes.example/latest")

    assert "6 cards" in message
    assert "UNDER 30-card minimum" in message
    assert "24 short" in message


def test_notification_never_counts_voice_holds_as_suitable(monkeypatch):
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")

    message = live_watch.cloud_notification_message(
        30,
        "https://quotes.example/latest",
        suitable=6,
        held=24,
    )

    assert "6 suitable cards" in message
    assert "30 total" in message
    assert "24 voice holds" in message
    assert "24 short" in message


def test_notification_rejects_malformed_suitable_card_metadata(
        monkeypatch, state):
    sent = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class Requests:
        @staticmethod
        def post(_url, data, timeout):
            sent.append((data, timeout))
            return Response()

    state["pendingCloudNotifications"] = {
        "broken-counts": {
            "fingerprint": "broken-counts",
            "url": "https://quotes.example.railway.app/latest",
            "cards": 30,
            "suitableCards": "not-a-number",
            "heldCards": 24,
            "targetMin": 30,
            "complete": True,
            "createdAt": "2026-09-14T08:45:00+00:00",
        },
    }
    live_watch.save_state(state)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("VQD_TELEGRAM_CHAT_ID", "123456789")
    monkeypatch.setitem(__import__("sys").modules, "requests", Requests)

    assert live_watch.retry_cloud_notification(state) is False
    assert sent == []
    assert not state.get("notifiedFingerprint")


def test_malformed_completed_record_cannot_starve_a_later_valid_notification(
        monkeypatch, state):
    sent = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class Requests:
        @staticmethod
        def post(_url, data, timeout):
            sent.append((data, timeout))
            return Response()

    state["pendingCloudNotifications"] = {
        "broken": {
            "fingerprint": "broken",
            "url": "",
            "cards": 0,
            "complete": True,
            "createdAt": "2026-09-07T21:00:00+00:00",
        },
        "valid": {
            "fingerprint": "valid",
            "url": "https://quotes.example.railway.app/latest",
            "cards": 7,
            "complete": True,
            "createdAt": "2026-09-07T22:00:00+00:00",
        },
    }
    live_watch.save_state(state)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("VQD_TELEGRAM_CHAT_ID", "123456789")
    monkeypatch.setitem(__import__("sys").modules, "requests", Requests)

    assert live_watch.retry_cloud_notification(state) is True
    assert len(sent) == 1
    assert "7 cards" in sent[0][0]["text"]
    assert state["notifiedFingerprint"] == "valid"


def test_unhashable_notification_fingerprint_is_skipped(monkeypatch, state):
    sent = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class Requests:
        @staticmethod
        def post(_url, data, timeout):
            sent.append((data, timeout))
            return Response()

    state["pendingCloudNotifications"] = {
        "broken": {
            "fingerprint": ["not", "hashable"],
            "url": "https://quotes.example.railway.app/latest",
            "cards": 3,
            "complete": True,
            "createdAt": "2026-09-07T21:00:00+00:00",
        },
        "valid": {
            "fingerprint": "valid",
            "url": "https://quotes.example.railway.app/latest",
            "cards": 7,
            "complete": True,
            "createdAt": "2026-09-07T22:00:00+00:00",
        },
    }
    live_watch.save_state(state)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("VQD_TELEGRAM_CHAT_ID", "123456789")
    monkeypatch.setitem(__import__("sys").modules, "requests", Requests)

    assert live_watch.retry_cloud_notification(state) is True
    assert len(sent) == 1
    assert "7 cards" in sent[0][0]["text"]
    assert state["notifiedFingerprint"] == "valid"


def test_notification_record_key_must_match_its_fingerprint(monkeypatch, state):
    sent = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class Requests:
        @staticmethod
        def post(_url, data, timeout):
            sent.append((data, timeout))
            return Response()

    state["pendingCloudNotifications"] = {
        "broken-key": {
            "fingerprint": "different-fingerprint",
            "url": "https://quotes.example.railway.app/latest",
            "cards": 3,
            "complete": True,
            "createdAt": "2026-09-07T21:00:00+00:00",
        },
        "valid": {
            "fingerprint": "valid",
            "url": "https://quotes.example.railway.app/latest",
            "cards": 7,
            "complete": True,
            "createdAt": "2026-09-07T22:00:00+00:00",
        },
    }
    live_watch.save_state(state)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("VQD_TELEGRAM_CHAT_ID", "123456789")
    monkeypatch.setitem(__import__("sys").modules, "requests", Requests)

    assert live_watch.retry_cloud_notification(state) is True
    assert len(sent) == 1
    assert "7 cards" in sent[0][0]["text"]
    assert state["notifiedFingerprint"] == "valid"


def test_cloud_publication_waits_for_inflight_notification(
        tmp_path, monkeypatch, state):
    complete_fingerprint = "complete-deck-fingerprint"
    state.update({
        "openedFingerprint": complete_fingerprint,
        "publicDeckUrl": "https://quotes.example.railway.app/latest",
        "pendingCloudNotifications": {
            complete_fingerprint: {
                "fingerprint": complete_fingerprint,
                "url": "https://quotes.example.railway.app/latest",
                "cards": 12,
                "complete": True,
                "createdAt": "2026-09-07T22:00:00+00:00",
            }
        },
    })
    live_watch.save_state(state)
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "quotes.example.railway.app")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("VQD_TELEGRAM_CHAT_ID", "123456789")

    post_started = threading.Event()
    allow_post = threading.Event()
    publish_finished = threading.Event()
    sent = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class Requests:
        @staticmethod
        def post(_url, data, timeout):
            sent.append((data, timeout))
            post_started.set()
            assert allow_post.wait(timeout=5)
            return Response()

    monkeypatch.setitem(__import__("sys").modules, "requests", Requests)
    partial = tmp_path / "partial.html"
    partial.write_text('<div data-review-card="1"></div>')
    notification_result = []
    publication_result = []

    notifier = threading.Thread(
        target=lambda: notification_result.append(
            live_watch.retry_cloud_notification(live_watch.load_state())
        )
    )
    publisher = threading.Thread(
        target=lambda: (
            publication_result.append(
                live_watch.open_deck(
                    partial,
                    live_watch.load_state(),
                    cards=1,
                    delivery_complete=False,
                )
            ),
            publish_finished.set(),
        )
    )
    notifier.start()
    assert post_started.wait(timeout=5)
    publisher.start()
    try:
        assert not publish_finished.wait(timeout=0.1)
    finally:
        allow_post.set()
    notifier.join(timeout=5)
    publisher.join(timeout=5)

    assert notification_result == [True]
    assert publication_result == [True]
    assert len(sent) == 1


def test_concurrent_notification_callers_send_one_message(monkeypatch, state):
    sent = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class Requests:
        @staticmethod
        def post(_url, data, timeout):
            sent.append((data, timeout))
            time.sleep(0.05)
            return Response()

    fingerprint = "same-deck-fingerprint"
    state.update({
        "openedFingerprint": fingerprint,
        "publicDeckUrl": "https://quotes.example.railway.app/latest",
        "lastDeckCards": 12,
        "pendingCloudNotifications": {
            fingerprint: {
                "fingerprint": fingerprint,
                "url": "https://quotes.example.railway.app/latest",
                "cards": 12,
                "complete": True,
                "createdAt": "2026-09-07T22:00:00+00:00",
            }
        },
    })
    live_watch.save_state(state)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("VQD_TELEGRAM_CHAT_ID", "123456789")
    monkeypatch.setitem(__import__("sys").modules, "requests", Requests)

    callers = [live_watch.load_state(), live_watch.load_state()]
    results = []
    threads = [
        threading.Thread(
            target=lambda snapshot=snapshot: results.append(
                live_watch.retry_cloud_notification(snapshot)
            )
        )
        for snapshot in callers
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert results == [True, True]
    assert len(sent) == 1
    fresh = live_watch.load_state()
    assert fresh["notifiedFingerprint"] == fingerprint
    assert fresh["pendingCloudNotifications"][fingerprint]["notifiedAt"]


def test_cloud_notification_refuses_zero_card_deck(monkeypatch, state):
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class Requests:
        @staticmethod
        def post(*args, **kwargs):
            calls.append((args, kwargs))
            return Response()

    state.update({
        "publicDeckUrl": "https://quotes.example.railway.app/latest",
        "openedFingerprint": "empty.html:0:deadbeef",
        "lastDeckCards": 0,
    })
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("VQD_TELEGRAM_CHAT_ID", "123456789")
    monkeypatch.setitem(__import__("sys").modules, "requests", Requests)

    assert live_watch.retry_cloud_notification(state) is False
    assert calls == []
    assert "notifiedFingerprint" not in state


def test_cloud_notification_ignores_legacy_and_incomplete_records(
        monkeypatch, state):
    calls = []

    class Requests:
        @staticmethod
        def post(*args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("an incomplete deck reached Telegram")

    state.update({
        "publicDeckUrl": "https://quotes.example.railway.app/latest",
        "openedFingerprint": "legacy-unverified",
        "lastDeckCards": 4,
        "pendingCloudNotifications": {
            "partial": {
                "fingerprint": "partial",
                "url": "https://quotes.example.railway.app/latest",
                "cards": 4,
                "createdAt": "2026-09-10T08:00:00+00:00",
            }
        },
    })
    live_watch.save_state(state)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("VQD_TELEGRAM_CHAT_ID", "123456789")
    monkeypatch.setitem(__import__("sys").modules, "requests", Requests)

    assert live_watch.retry_cloud_notification(state) is False
    assert calls == []


def test_cloud_notification_is_retried_from_the_main_loop():
    import inspect
    source = inspect.getsource(live_watch.main)
    assert "retry_cloud_notification(state)" in source
