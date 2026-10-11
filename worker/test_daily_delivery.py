"""One deck a day, in the morning — work all night, deliver once.

    "you pull quotes essentially overnight for me - so say you send 1 deck per
     day you send it at 9-10am BST my time, but you still work in the
     background while those streams that happened the night before get
     qualified, transcribed, and made into quotes, we dont need multiple decks
     in one day, i just need one big deck with all of the streamers that went
     live and their quotes"

Before this, deliver() ran whenever the work queue emptied. A night with five
streamers finishing at different hours produced up to five decks, each with
one streamer's cards, several of them arriving while he was asleep.

The change separates PROCESSING from DELIVERY:

  * a stream ending at 3am is downloaded and transcribed at 3am
  * its cards sit in the batch directory
  * at 9am the deck is built from ALL of the night's batches and opened once

deliver() is called on every poll rather than at the end of a processing run.
If it hung off the end of the queue, a night whose last stream finished at 2am
would have nothing left to trigger the 9am delivery.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import live_watch  # noqa: E402
from live_watch import (  # noqa: E402
    DELIVER_FROM_HOUR,
    DELIVER_TO_HOUR,
    OVERNIGHT_HOURS,
    already_delivered_today,
    in_delivery_window,
)


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    return {}


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 9, 4, hour, minute)


# ------------------------------------------------------------ the window


@pytest.mark.parametrize("hour,inside", [
    (3, False),    # overnight: work happens, nothing opens
    (8, False),
    (9, True),     # the window
    (9, True),
    (10, False),   # closed again
    (14, False),
    (23, False),
])
def test_the_delivery_window_is_the_morning(hour, inside):
    assert in_delivery_window(at(hour)) is inside


def test_the_window_is_the_editors_hour():
    assert (DELIVER_FROM_HOUR, DELIVER_TO_HOUR) == (9, 10)


# ------------------------------------------------------- one deck per day


def test_a_second_delivery_on_the_same_day_is_refused(state, monkeypatch):
    """Otherwise the watcher reopens the deck every 5 minutes for an hour."""
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches: Path("/tmp/fake-deck.html"))
    monkeypatch.setattr(live_watch, "deck_card_count", lambda tag: 7)
    opened = []
    monkeypatch.setattr(live_watch, "open_deck",
                        lambda deck, st, **_k: opened.append(deck) or True)

    assert live_watch.deliver(state, now=at(9)) is not None
    assert live_watch.deliver(state, now=at(9, 30)) is None, \
        "delivered twice in one day"
    assert len(opened) == 1


def test_failed_publication_does_not_consume_daily_delivery(state, monkeypatch):
    deck = Path("/tmp/fake-deck.html")
    monkeypatch.setattr(live_watch, "build_deck", lambda *_: deck)
    monkeypatch.setattr(live_watch, "deck_card_count", lambda *_: 7)
    monkeypatch.setattr(live_watch, "open_deck", lambda *_a, **_k: False)

    assert live_watch.deliver(state, now=at(9)) == deck
    assert "deliveredOn" not in state


def test_tomorrow_delivers_again(state):
    state["deliveredOn"] = "2026-09-03"
    assert already_delivered_today(state, at(9)) is False


def test_today_is_recognised_as_delivered(state):
    state["deliveredOn"] = at(9).strftime("%Y-%m-%d")
    assert already_delivered_today(state, at(9)) is True


# ------------------------------------------------- work continues overnight


def test_nothing_is_delivered_at_3am(state, monkeypatch):
    """THE change: a stream ending overnight must not open a window."""
    built = []
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches: built.append(tag) or Path("/x"))

    assert live_watch.deliver(state, now=at(3)) is None
    assert built == [], "built a deck in the middle of the night"


def test_force_ignores_the_window(state, monkeypatch):
    """--deliver-now, for when the editor asks for it directly."""
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches: Path("/tmp/fake-deck.html"))
    monkeypatch.setattr(live_watch, "deck_card_count", lambda tag: 3)
    monkeypatch.setattr(live_watch, "open_deck", lambda deck, st, **_k: True)

    assert live_watch.deliver(state, force=True, now=at(3)) is not None


def test_a_missed_window_delivers_late(state, monkeypatch):
    """Asleep through 9-10am must not cost the whole day.

    A deck at 11:30 is useful. A silent day is not.
    """
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches: Path("/tmp/fake-deck.html"))
    monkeypatch.setattr(live_watch, "deck_card_count", lambda tag: 5)
    monkeypatch.setattr(live_watch, "open_deck", lambda deck, st, **_k: True)

    assert live_watch.deliver(state, now=at(11, 30)) is not None


def test_before_the_window_still_holds(state, monkeypatch):
    """8am is not 'missed' — it is 'not yet'."""
    built = []
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches: built.append(tag) or Path("/x"))

    assert live_watch.deliver(state, now=at(8)) is None
    assert built == []


def test_early_window_waits_for_priority_work(state, monkeypatch):
    """Opening at 09:00 while sliggy is still transcribing loses his cards.

    deliveredOn then suppresses every rebuild for the rest of the day. Hold
    the single daily deck until the priority wave clears or the 09:45 hard
    deadline forces a partial.
    """
    state["queue"] = [{"login": "sliggytv", "vod": "123"}]
    built = []
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches: built.append(tag) or Path("/x"))

    assert live_watch.deliver(state, now=at(9, 15)) is None
    assert built == []


def test_cloud_deck_below_the_daily_minimum_waits_until_the_hard_deadline(
        state, tmp_path, monkeypatch):
    """Six cards at 09:00 must not be declared the finished daily deck."""
    batches = []
    for index, count in enumerate((2, 4)):
        batch = tmp_path / f"c-{index}.json"
        batch.write_text(__import__("json").dumps({"quotes": [{}] * count}))
        batches.append(batch)
    built = []
    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")
    monkeypatch.setattr(live_watch, "recent_batches", lambda *a, **k: batches)
    monkeypatch.setattr(live_watch, "clip_batches", lambda *a, **k: [])
    monkeypatch.setattr(
        live_watch, "build_deck",
        lambda tag, inputs: built.append((tag, inputs)) or Path("/tmp/deck.html"),
    )

    assert live_watch.deliver(state, now=at(9, 15)) is None
    assert built == []
    assert state["volumeCandidateCards"] == 6
    assert state["volumeTargetMin"] == 30


def test_cloud_deck_below_minimum_still_delivers_at_deadline_with_alert_state(
        state, tmp_path, monkeypatch):
    batch = tmp_path / "c-thin.json"
    batch.write_text(__import__("json").dumps({"quotes": [{}] * 6}))
    deck_dir = tmp_path / "public-decks"

    def build_candidate(tag, _batches, **_kwargs):
        candidate = live_watch.delivery_candidate_path(tag)
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_text(
            '<article data-review-card="1" class="card"></article>' * 6)
        return candidate

    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    monkeypatch.setattr(live_watch, "recent_batches", lambda *a, **k: [batch])
    monkeypatch.setattr(live_watch, "clip_batches", lambda *a, **k: [])
    monkeypatch.setattr(live_watch, "build_delivery_deck", build_candidate)
    monkeypatch.setattr(live_watch, "open_deck", lambda *_a, **_k: True)

    deck = deck_dir / "sep04.html"
    assert live_watch.deliver(state, now=at(9, 45)) == deck
    assert state["lastDeckCards"] == 6
    assert state["volumeTargetMin"] == 30


def test_cloud_counts_only_selectable_cards_toward_the_daily_minimum(
        state, tmp_path, monkeypatch):
    """Voice holds are review leads, not suitable quotes toward the minimum."""
    batch = tmp_path / "c-thirty.json"
    batch.write_text(__import__("json").dumps({"quotes": [{}] * 30}))
    deck_dir = tmp_path / "public-decks"
    opened = []
    builds = []

    def build(tag, _batches, destination=None, **_kwargs):
        builds.append(tuple(_batches))
        path = Path(destination) if destination else deck_dir / f"{tag}.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        ready = '<article data-review-card="1" class="card"></article>' * 6
        holds = (
            '<article data-review-card="1" class="card voice-hold"></article>'
            * 24
        )
        path.write_text(ready + holds)
        return path

    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    monkeypatch.setattr(live_watch, "recent_batches", lambda *a, **k: [batch])
    monkeypatch.setattr(live_watch, "clip_batches", lambda *a, **k: [])
    monkeypatch.setattr(live_watch, "build_deck", build)
    monkeypatch.setattr(
        live_watch, "open_deck",
        lambda *a, **k: opened.append((a, k)) or True,
    )

    assert live_watch.deliver(state, now=at(9, 15)) is None
    assert live_watch.deliver(state, now=at(9, 20)) is None
    assert opened == []
    assert len(builds) == 1, "unchanged inputs must reuse the private audited preview"
    assert state["volumeCandidateCards"] == 30
    assert state["volumeSuitableCards"] == 6
    assert state["volumeHeldCards"] == 24
    assert state["volumePreviewOn"] == "2026-09-04"
    assert not (deck_dir / "sep04.html").exists(), \
        "a below-target preview must not enter the public deck directory"


def test_changed_preview_inputs_clear_stale_counts_if_rebuild_fails(
        state, tmp_path, monkeypatch):
    batch = tmp_path / "c-thirty.json"
    payload = {"quotes": [{"text": f"q-{index}"} for index in range(30)]}
    batch.write_text(__import__("json").dumps(payload))
    deck_dir = tmp_path / "public-decks"
    builds = 0

    def build(tag, _batches, destination=None, **_kwargs):
        nonlocal builds
        builds += 1
        if builds > 1:
            return None
        path = Path(destination) if destination else deck_dir / f"{tag}.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        ready = '<article data-review-card="1" class="card"></article>' * 6
        holds = (
            '<article data-review-card="1" class="card voice-hold"></article>'
            * 24
        )
        path.write_text(ready + holds)
        return path

    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    monkeypatch.setattr(live_watch, "recent_batches", lambda *a, **k: [batch])
    monkeypatch.setattr(live_watch, "clip_batches", lambda *a, **k: [])
    monkeypatch.setattr(live_watch, "build_deck", build)

    assert live_watch.deliver(state, now=at(9, 15)) is None
    assert state["volumeSuitableCards"] == 6
    payload["quotes"][0]["text"] = "changed"
    batch.write_text(__import__("json").dumps(payload))

    assert live_watch.deliver(state, now=at(9, 20)) is None
    assert builds == 2
    assert "volumePreviewInputs" not in state
    assert "volumePreviewOn" not in state
    assert "volumeSuitableCards" not in state
    assert "volumeHeldCards" not in state


def test_preview_changed_during_build_is_discarded(
        state, tmp_path, monkeypatch):
    batch = tmp_path / "c-thirty.json"
    payload = {"quotes": [{"text": f"q-{index}"} for index in range(30)]}
    batch.write_text(__import__("json").dumps(payload))
    deck_dir = tmp_path / "public-decks"
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    monkeypatch.setattr(live_watch, "recent_batches", lambda *a, **k: [batch])
    monkeypatch.setattr(live_watch, "clip_batches", lambda *a, **k: [])
    monkeypatch.setattr(live_watch, "_priority_work_pending", lambda *_: False)
    monkeypatch.setenv("VQD_CLOUD", "1")

    def build(tag, batches, destination=None, **_kwargs):
        assert destination is not None
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            "".join('<article data-review-card="1" class="card"></article>'
                    for _ in range(30))
        )
        payload["quotes"][0]["text"] = "changed during build"
        batch.write_text(__import__("json").dumps(payload))
        return destination

    monkeypatch.setattr(live_watch, "build_deck", build)

    assert live_watch.deliver(state, now=at(9, 45)) is None
    assert not (deck_dir / "sep04.html").exists()
    assert not live_watch.delivery_candidate_path("sep04").exists()
    assert "volumePreviewInputs" not in state
    assert "volumePreviewFingerprint" not in state


def test_aba_batch_rewrite_cannot_change_rendered_input(
        state, tmp_path, monkeypatch):
    import json

    batch = tmp_path / "c-thirty.json"
    original = {"quotes": [{"text": "version-a"}] + [
        {"text": f"q-{index}"} for index in range(1, 30)
    ]}
    batch.write_text(json.dumps(original))
    deck_dir = tmp_path / "public-decks"

    def build(tag, batches=None, destination=None, **_kwargs):
        assert destination is not None
        assert batches and len(batches) == 1
        assert Path(batches[0]).name == batch.name
        changed = {"quotes": [{"text": "version-b"}] + [
            {"text": f"q-{index}"} for index in range(1, 30)
        ]}
        batch.write_text(json.dumps(changed))
        consumed = json.loads(Path(batches[0]).read_text())["quotes"][0]["text"]
        batch.write_text(json.dumps(original))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            f"<p>{consumed}</p>"
            + "".join(
                '<article data-review-card="1" class="card"></article>'
                for _ in range(30)
            )
        )
        return destination

    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    monkeypatch.setattr(live_watch, "recent_batches", lambda *a, **k: [batch])
    monkeypatch.setattr(live_watch, "clip_batches", lambda *a, **k: [])
    monkeypatch.setattr(live_watch, "build_deck", build)
    monkeypatch.setattr(live_watch, "open_deck", lambda *a, **k: True)

    published = live_watch.deliver(state, now=at(9, 45), force=False)

    assert published == deck_dir / "sep04.html"
    assert published is not None
    assert "version-a" in published.read_text()
    assert "version-b" not in published.read_text()
    assert json.loads(batch.read_text())["quotes"][0]["text"] == "version-a"
    assert not list((deck_dir.parent / ".vqd-preview-inputs").glob("snapshot-*"))


def test_aba_builder_and_policy_rewrite_render_from_immutable_snapshot(
        state, tmp_path, monkeypatch):
    import json

    worker = tmp_path / "worker"
    worker.mkdir()
    policy = worker / "policy.txt"
    policy.write_text("worker-a")
    config = tmp_path / "config"
    config.mkdir()
    roster = config / "roster.json"
    roster.write_text('{"policy":"roster-a"}')
    batch = tmp_path / "c-thirty.json"
    batch.write_text(json.dumps({
        "quotes": [{"text": f"q-{index}"} for index in range(30)],
    }))
    deck_dir = tmp_path / "public-decks"

    def build(
            tag, batches=None, destination=None, *,
            worker_root=None, build_env=None):
        assert destination is not None
        assert batches and len(batches) == 1
        assert worker_root is not None
        assert build_env is not None
        policy.write_text("worker-b")
        roster.write_text('{"policy":"roster-b"}')
        consumed_worker = (Path(worker_root) / "policy.txt").read_text()
        staged_config = Path(build_env["EDITORIAL_CONFIG_DIR"])
        consumed_roster = (staged_config / "roster.json").read_text()
        policy.write_text("worker-a")
        roster.write_text('{"policy":"roster-a"}')
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            f"<p>{consumed_worker}</p><p>{consumed_roster}</p>"
            + '<article data-review-card="1" class="card"></article>' * 30
        )
        return destination

    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")
    monkeypatch.setenv("EDITORIAL_CONFIG_DIR", str(config))
    monkeypatch.setenv(
        "VQD_LIQUIPEDIA_NAMES_PATH", str(tmp_path / "missing-liquipedia.json"))
    monkeypatch.setenv(
        "VQD_VOD_DATES_PATH", str(tmp_path / "missing-vod-dates.json"))
    monkeypatch.setattr(live_watch, "WORKER", worker)
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    monkeypatch.setattr(live_watch, "recent_batches", lambda *a, **k: [batch])
    monkeypatch.setattr(live_watch, "clip_batches", lambda *a, **k: [])
    monkeypatch.setattr(live_watch, "build_deck", build)
    monkeypatch.setattr(live_watch, "open_deck", lambda *a, **k: True)

    published = live_watch.deliver(state, now=at(9, 45), force=False)

    assert published == deck_dir / "sep04.html"
    assert published is not None
    rendered = published.read_text()
    assert "worker-a" in rendered
    assert '"policy":"roster-a"' in rendered
    assert "worker-b" not in rendered
    assert "roster-b" not in rendered
    assert not list((deck_dir.parent / ".vqd-preview-inputs").glob("snapshot-*"))


def test_modified_private_candidate_is_rebuilt_before_reuse(
        state, tmp_path, monkeypatch):
    batch = tmp_path / "c-thirty.json"
    batch.write_text(
        __import__("json").dumps({"quotes": [{} for _ in range(30)]})
    )
    deck_dir = tmp_path / "public-decks"
    builds = 0

    def build(tag, _batches, destination=None, **_kwargs):
        nonlocal builds
        builds += 1
        path = Path(destination) if destination else deck_dir / f"{tag}.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        ready = '<article data-review-card="1" class="card"></article>' * 6
        holds = (
            '<article data-review-card="1" class="card voice-hold"></article>'
            * 24
        )
        path.write_text(ready + holds)
        return path

    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setenv("VQD_DAILY_MIN_CARDS", "30")
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    monkeypatch.setattr(live_watch, "recent_batches", lambda *a, **k: [batch])
    monkeypatch.setattr(live_watch, "clip_batches", lambda *a, **k: [])
    monkeypatch.setattr(live_watch, "build_deck", build)

    assert live_watch.deliver(state, now=at(9, 15)) is None
    candidate = live_watch.delivery_candidate_path("sep04")
    candidate.write_text(candidate.read_text() + "tampered")

    assert live_watch.deliver(state, now=at(9, 20)) is None
    assert builds == 2
    assert not candidate.read_text().endswith("tampered")


def test_hard_deadline_ships_partial_with_priority_work_left(state, monkeypatch):
    """A failed/slow VOD cannot hold every completed card hostage all day."""
    state["queue"] = [{"login": "sliggytv", "vod": "123"}]
    live_watch.save_state(state)
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches: Path("/tmp/fake-deck.html"))
    monkeypatch.setattr(live_watch, "deck_card_count", lambda tag: 9)
    opened = []
    monkeypatch.setattr(
        live_watch,
        "open_deck",
        lambda deck, st, **kwargs: opened.append(kwargs) or True,
    )

    assert live_watch.deliver(state, now=at(9, 45)) is not None
    assert opened == [{"cards": 9, "delivery_complete": False}]
    assert state["deliveredOn"] == "2026-09-04"
    assert state["deliveryComplete"] is False


def test_partial_is_not_rebuilt_until_priority_clears_then_upgrades(
        state, monkeypatch):
    state["queue"] = [{"login": "sliggytv", "vod": "123"}]
    live_watch.save_state(state)
    deck = Path("/tmp/fake-deck.html")
    builds = []
    opened = []
    monkeypatch.setattr(
        live_watch, "build_deck",
        lambda tag, batches: builds.append(tag) or deck,
    )
    monkeypatch.setattr(live_watch, "deck_card_count", lambda tag: 9)
    monkeypatch.setattr(
        live_watch, "open_deck",
        lambda _deck, _state, **kwargs: opened.append(kwargs) or True,
    )

    assert live_watch.deliver(state, now=at(9, 45)) == deck
    assert state["deliveryComplete"] is False
    assert live_watch.deliver(state, now=at(9, 50)) is None
    assert len(builds) == 1

    state["queue"] = []
    live_watch.save_state(state)
    assert live_watch.deliver(state, now=at(10, 5)) == deck
    assert len(builds) == 2
    assert opened == [
        {"cards": 9, "delivery_complete": False},
        {"cards": 9, "delivery_complete": True},
    ]
    assert state["deliveryComplete"] is True


def test_legacy_delivered_day_without_completion_field_stays_complete(state):
    state["deliveredOn"] = "2026-09-04"

    assert already_delivered_today(state, at(9, 30)) is True


@pytest.mark.parametrize("queue_before,queue_during,expected_complete", [
    ([], [{"login": "gofns", "vod": "new"}], False),
    ([{"login": "gofns", "vod": "done"}], [], True),
])
def test_completion_reloads_authoritative_queue_after_deck_construction(
        state, monkeypatch, queue_before, queue_during, expected_complete):
    state["queue"] = queue_before
    live_watch.save_state(state)
    deck = Path("/tmp/fake-deck.html")

    def build(_tag, _batches):
        fresh = live_watch.load_state()
        fresh["queue"] = queue_during
        live_watch.save_state(fresh)
        return deck

    monkeypatch.setattr(live_watch, "build_deck", build)
    monkeypatch.setattr(live_watch, "deck_card_count", lambda _tag: 9)
    opened = []
    monkeypatch.setattr(
        live_watch, "open_deck",
        lambda _deck, _state, **kwargs: opened.append(kwargs) or True,
    )

    assert live_watch.deliver(state, now=at(9, 45)) == deck
    assert opened == [{
        "cards": 9,
        "delivery_complete": expected_complete,
    }]
    assert state["deliveryComplete"] is expected_complete


def test_priority_batch_finishing_during_build_is_included_before_complete_publish(
        state, tmp_path, monkeypatch):
    existing = tmp_path / "c-gofns-existing.json"
    finished = tmp_path / "c-sliggytv-finished.json"
    existing.write_text("{}")
    finished.write_text("{}")
    state.update({
        "queue": [{"login": "sliggytv", "vod": "new"}],
        "processed": [{
            "login": "gofns", "vod": "old", "batch": str(existing),
            "at": at(8).replace(tzinfo=timezone.utc).isoformat(),
        }],
    })
    live_watch.save_state(state)
    monkeypatch.setattr(
        live_watch, "watched_logins", lambda: ["gofns", "sliggytv"]
    )
    deck = tmp_path / "sep04.html"
    builds = []

    def build(_tag, batches):
        builds.append(tuple(batches))
        if len(builds) == 1:
            fresh = live_watch.load_state()
            fresh["queue"] = []
            fresh["processed"].append({
                "login": "sliggytv", "vod": "new", "batch": str(finished),
                "at": at(9, 44).replace(tzinfo=timezone.utc).isoformat(),
            })
            live_watch.save_state(fresh)
        return deck

    monkeypatch.setattr(live_watch, "build_deck", build)
    monkeypatch.setattr(live_watch, "deck_card_count", lambda _tag: 2)
    opened = []
    monkeypatch.setattr(
        live_watch, "open_deck",
        lambda _deck, _state, **kwargs: opened.append(kwargs) or True,
    )

    assert live_watch.deliver(state, now=at(9, 45)) == deck
    assert builds == [(existing,), (existing, finished)]
    assert opened == [{"cards": 2, "delivery_complete": True}]


# ------------------------------------------------------ the whole night


def test_the_deck_reaches_back_across_the_whole_night():
    """One deck with every streamer means covering evening through dawn."""
    assert OVERNIGHT_HOURS >= 18, "would miss the start of an evening session"
    assert OVERNIGHT_HOURS <= 24, "would re-deliver yesterday's cards"


def test_late_recovery_keeps_the_mornings_fixed_overnight_window(
        state, tmp_path, monkeypatch):
    bst = timezone(timedelta(hours=1))
    clock = datetime(2026, 9, 7, 17, 0, tzinfo=bst)
    included = tmp_path / "c-ardiis-1.json"
    too_old = tmp_path / "c-old-2.json"
    included.write_text("{}")
    too_old.write_text("{}")
    state["processed"] = [
        {
            "login": "ardiis", "vod": "1", "batch": str(included),
            "at": datetime(2026, 9, 6, 19, 28, tzinfo=timezone.utc).isoformat(),
        },
        {
            "login": "old", "vod": "2", "batch": str(too_old),
            "at": datetime(2026, 9, 6, 11, 0, tzinfo=timezone.utc).isoformat(),
        },
    ]
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["ardiis", "old"])

    batches = live_watch.recent_batches(
        state, hours=OVERNIGHT_HOURS, now=clock)

    assert included in batches
    assert too_old not in batches


def test_previous_deck_watermark_excludes_already_delivered_batches(
        state, tmp_path, monkeypatch):
    bst = timezone(timedelta(hours=1))
    clock = datetime(2026, 9, 7, 17, 0, tzinfo=bst)
    old = tmp_path / "c-ardiis-old.json"
    fresh = tmp_path / "c-gofns-fresh.json"
    old.write_text("{}")
    fresh.write_text("{}")
    state.update({
        "lastDeckAt": datetime(
            2026, 9, 6, 20, 19, tzinfo=timezone.utc).isoformat(),
        "deliveredOn": "2026-09-06",
        "processed": [
            {
                "login": "ardiis", "vod": "1", "batch": str(old),
                "at": datetime(
                    2026, 9, 6, 19, 28, tzinfo=timezone.utc).isoformat(),
            },
            {
                "login": "gofns", "vod": "2", "batch": str(fresh),
                "at": datetime(
                    2026, 9, 6, 23, 22, tzinfo=timezone.utc).isoformat(),
            },
        ],
    })
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["ardiis", "gofns"])

    batches = live_watch.recent_batches(
        state, hours=OVERNIGHT_HOURS, now=clock)

    assert old not in batches
    assert fresh in batches


def test_same_day_rebuild_reuses_the_original_period_start(
        state, tmp_path, monkeypatch):
    bst = timezone(timedelta(hours=1))
    clock = datetime(2026, 9, 7, 17, 30, tzinfo=bst)
    old = tmp_path / "c-ardiis-old.json"
    fns = tmp_path / "c-gofns-fresh.json"
    john = tmp_path / "c-johnqtcs-later.json"
    for path in (old, fns, john):
        path.write_text('{"quotes": []}')
    state.update({
        "deliveryPeriodOn": "2026-09-07",
        "deliveryPeriodStart": "2026-09-06T20:19:00+00:00",
        "lastDeckAt": "2026-09-07T15:18:00+00:00",
        "deliveredOn": "2026-09-07",
        "processed": [
            {"login": "ardiis", "vod": "1", "batch": str(old),
             "at": "2026-09-06T19:28:00+00:00"},
            {"login": "gofns", "vod": "2", "batch": str(fns),
             "at": "2026-09-06T23:22:00+00:00"},
            {"login": "johnqtcs", "vod": "3", "batch": str(john),
             "at": "2026-09-07T15:29:00+00:00"},
        ],
    })
    monkeypatch.setattr(
        live_watch, "watched_logins", lambda: ["ardiis", "gofns", "johnqtcs"])

    batches = live_watch.recent_batches(
        state, hours=OVERNIGHT_HOURS, now=clock)

    assert old not in batches
    assert set(batches) == {fns, john}


def test_every_batch_from_the_night_is_included(state, monkeypatch):
    """Five streamers finishing at different hours = ONE deck of five."""
    now = datetime.now(timezone.utc)
    state["processed"] = [
        {"login": "tenz", "vod": "1", "at": (now - timedelta(hours=14)).isoformat()},
        {"login": "ardiis", "vod": "2", "at": (now - timedelta(hours=9)).isoformat()},
        {"login": "s0mcs", "vod": "3", "at": (now - timedelta(hours=4)).isoformat()},
        {"login": "old", "vod": "4", "at": (now - timedelta(hours=30)).isoformat()},
    ]
    seen = {}
    for entry in state["processed"]:
        path = Path("/tmp") / f"c-{entry['login']}-{entry['vod']}.json"
        path.write_text('{"quotes": []}', encoding="utf-8")
        seen[entry["vod"]] = path

    batches = live_watch.recent_batches(state, hours=OVERNIGHT_HOURS)
    names = {p.name for p in batches}
    assert seen["1"].name in names, "the evening's first streamer was dropped"
    assert seen["2"].name in names
    assert seen["3"].name in names
    assert seen["4"].name not in names, "reached back into yesterday"

    for path in seen.values():
        path.unlink(missing_ok=True)
