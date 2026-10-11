"""Photo rotation across runs.

21 September: the rotation history lived in the image work folder, which the cloud job never saved, so
every run began with an empty history. curry's same two photos went out on three decks in a row and
johnqt's shoots on consecutive days. These tests pin the two fixes: the history file can live in the
saved state, and the saved decks rebuild it.
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hermes_images.rotation import Rotation  # noqa: E402


def _deck(path: Path, images: list[tuple[str, str]]) -> None:
    path.write_text(json.dumps({"streamer": "x", "quotes": [
        {"images": [{"subject": subject, "photoId": photo} for subject, photo in images]}]}))


def _candidate(photo: str, day: str) -> dict:
    return {"id": photo, "rotation_group": f"day:{day}"}


def test_saved_decks_rebuild_the_history(tmp_path):
    batches = tmp_path / "batches"
    batches.mkdir()
    _deck(batches / "sep19-full.json", [("curry", "53639138369"), ("curry", "53639019293")])
    _deck(batches / "sep20-full.json", [("curry", "53639138369"), ("team:paper rex", "55349679955")])
    rotation = Rotation(tmp_path / "state" / "photo-rotation.json")
    assert rotation.seed_from_decks(batches) == 3
    assert set(rotation.seen("curry")) == {"53639138369", "53639019293"}
    assert set(rotation.seen("team:Paper Rex")) == {"55349679955"}
    # Seeding again adds nothing new.
    assert rotation.seed_from_decks(batches) == 0


def test_a_used_shoot_goes_behind_every_fresh_one(tmp_path):
    batches = tmp_path / "batches"
    batches.mkdir()
    # johnqt: the Champions Paris shoot went out on the 16th.
    _deck(batches / "sep16-full.json", [("johnqt", "54782709735")])
    rotation = Rotation(tmp_path / "photo-rotation.json")
    rotation.seed_from_decks(batches)
    candidates = [
        _candidate("54782159271", "2025-09-13"),  # same Paris shoot, a different frame
        _candidate("54782709735", "2025-09-13"),  # the frame that went out
        _candidate("55432420858", "2026-07-30"),
        _candidate("55466609091", "2026-08-15"),
    ]
    order = [c["id"] for c in rotation.order(candidates, "johnqt")]
    assert order[:2] == ["55432420858", "55466609091"], "fresh shoots first"
    assert order.index("54782159271") < order.index("54782709735"), "an unused frame before the used one"


def test_history_survives_a_new_run(tmp_path):
    path = tmp_path / "state" / "photo-rotation.json"
    first = Rotation(path)
    picked = first.reserve([_candidate("a", "2026-08-01"), _candidate("b", "2026-08-02")], "curry", 1)
    assert [c["id"] for c in picked] == ["a"]
    second = Rotation(path)  # tomorrow's run, same saved file
    picked = second.reserve([_candidate("a", "2026-08-01"), _candidate("b", "2026-08-02")], "curry", 1)
    assert [c["id"] for c in picked] == ["b"]


def test_finder_uses_the_saved_history(tmp_path, monkeypatch):
    from hermes_images.finder import ImageFinder
    batches = tmp_path / "batches"
    batches.mkdir()
    _deck(batches / "sep21-full.json", [("johnqt", "55432420858")])
    saved = tmp_path / "vqd-data" / "photo-rotation.json"
    monkeypatch.setenv("VQD_PHOTO_ROTATION", str(saved))
    monkeypatch.setenv("VQD_ROTATION_SEED", str(batches))
    finder = ImageFinder("key", {"players": [], "teams": {}}, {"stars": {}}, workdir=tmp_path / "work")
    assert finder.rotation.path == saved
    assert "55432420858" in finder.rotation.seen("johnqt")


def test_a_wrapped_pool_comes_back_modern_first(tmp_path):
    """George, 28 September 2026: "always rotate images and use modern/updated ones".

    Every shoot has been used, so the pool wraps. The 2026 frame comes back before
    the 2024 one even though 2024's was used longer ago.
    """
    from hermes_images.rotation import Rotation
    store = Rotation(tmp_path / "used.json")
    old_photo = {"id": "1", "rotation_group": "day:2024-07-15",
                 "photo": {"datetaken": "2024-07-15 12:00:00"}}
    new_photo = {"id": "2", "rotation_group": "day:2026-09-27",
                 "photo": {"datetaken": "2026-09-27 12:00:00"}}
    # The old frame was used months ago; the new one yesterday. Both stamps are written
    # directly, because reserving them here instead would put both inside the reuse
    # cooldown and test the opposite rule: the gap is the whole point of this test.
    import datetime
    import json
    now = datetime.datetime.now(datetime.timezone.utc)
    stamp = lambda days: (now - datetime.timedelta(days=days)).isoformat(timespec="microseconds")
    json.dump({"sliggy": {
        "1": stamp(120), "shoot:day:2024-07-15": stamp(120),
        "2": stamp(1), "shoot:day:2026-09-27": stamp(1),
    }}, open(store.path, "w"))
    picked = store.reserve([old_photo, new_photo], "sliggy", 1)
    assert [p["id"] for p in picked] == ["2"]


def test_one_deck_never_shows_the_same_frame_twice(tmp_path):
    """George, 1 October 2026, on cards 4, 5 and 6 of that deck all being FNS and all
    leading with the same Golden Carpet photo: "remember we must be constantly
    rotating images".

    Every shoot has been used, so the pool wraps. Sorting the wrap on the date taken
    alone makes the newest shoot win every time, and a stamp written only to the
    second cannot break the tie between cards reserved in the same second. Across one
    deck the speaker must cycle through their shoots instead.
    """
    from hermes_images.rotation import Rotation
    store = Rotation(tmp_path / "used.json")
    shoots = [("54834813490", "2025-10-05"), ("54831589243", "2025-10-04"),
              ("54828672897", "2025-10-03"), ("54607296255", "2025-06-22")]
    cands = [{"id": pid, "rotation_group": "day:" + day,
              "photo": {"datetaken": day + " 12:00:00"}} for pid, day in shoots]
    store.remember_candidates("fns", cands)

    picked = [store.reserve(cands, "fns", 1)[0]["id"] for _ in range(6)]
    assert not any(a == b for a, b in zip(picked, picked[1:])), (
        "consecutive cards for one speaker repeated a frame: " + " ".join(picked))
    assert len(set(picked)) == len(shoots), (
        "the deck should cycle every shoot before reusing one: " + " ".join(picked))
    # The newest shoot still leads the deck, which is the modern-first rule above.
    assert picked[0] == "54834813490"
