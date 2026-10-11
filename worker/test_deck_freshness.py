"""A deck must carry last night's takes, not last week's.

The first automatic deck shipped four ardiis cards from an Aug 31 watchparty
in a Sep 2 deck, each credited "[ardiis Stream, Aug 31]". build_deck globbed
/tmp/c-*.json — every batch ever written, with no date on any of them, because
the batch files carry a vod_id and a streamer and nothing about when.

The editor's instruction was explicit: "ensure you do not send me quotes that
are days old". A quote desk that serves three-day-old takes as today's is
worse than one that serves nothing, because the reader cannot tell.

Two layers, because one is not enough:

  * build_deck takes the night's batches explicitly, and its fallback glob is
    bounded by mtime.
  * recent_batches reads them from state with a time window, so a batch left
    in /tmp from last week cannot re-enter through the fallback.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

import pytest

import live_watch
import render_deck
from live_watch import DECK_MAX_AGE_HOURS, batch_for, recent_batches

NOW = datetime.now(timezone.utc)


def _entry(login, vod, hours_ago, tmp_path, exists=True):
    path = tmp_path / f"c-{login}-{vod}.json"
    if exists:
        path.write_text('{"quotes": []}')
    return {
        "login": login, "vod": vod, "batch": str(path),
        "at": (NOW - timedelta(hours=hours_ago)).isoformat(),
    }


def test_only_recent_batches_reach_the_deck(tmp_path):
    """The exact failure: an Aug 31 ardiis batch in a Sep 2 deck."""
    state = {"processed": [
        _entry("ardiis", "2861453674", 48, tmp_path),   # two days old
        _entry("tenz", "2862730447", 2, tmp_path),      # this morning
    ]}
    got = [p.name for p in recent_batches(state)]
    assert got == ["c-tenz-2862730447.json"]


def test_a_batch_just_inside_the_window_is_kept():
    """The boundary matters: a stream that ended last night is not old."""
    assert DECK_MAX_AGE_HOURS >= 24, "an overnight stream must still qualify"


@pytest.mark.parametrize("hours_ago,expected", [
    (0.5, 1),
    (12, 1),
    (29, 1),
    (31, 0),
    (72, 0),
])
def test_the_window_boundary(hours_ago, expected, tmp_path):
    state = {"processed": [_entry("tenz", "1", hours_ago, tmp_path)]}
    assert len(recent_batches(state)) == expected


def test_a_missing_batch_file_is_skipped(tmp_path):
    """macOS wipes /tmp; a recorded batch may no longer exist."""
    state = {"processed": [_entry("tenz", "1", 1, tmp_path, exists=False)]}
    assert recent_batches(state) == []


def test_duplicates_are_collapsed(tmp_path):
    """A retry records the same batch twice; the deck must not double it."""
    one = _entry("tenz", "1", 1, tmp_path)
    state = {"processed": [one, dict(one)]}
    assert len(recent_batches(state)) == 1


def test_an_unparseable_timestamp_is_not_trusted(tmp_path):
    path = tmp_path / "c-tenz-1.json"
    path.write_text("{}")
    state = {"processed": [{"login": "tenz", "vod": "1",
                            "batch": str(path), "at": "whenever"}]}
    assert recent_batches(state) == []


def test_empty_state_yields_nothing():
    assert recent_batches({}) == []
    assert recent_batches({"processed": []}) == []


def _count_fixture_card(index: int, held: bool = False) -> dict:
    return {
        "_streamer": "sliggytv" if held else "tenz",
        "tweetDraft": f"🎙️ Test on VALORANT:\n\n\"Quote {index}.\"",
        "verbatimQuote": f"Quote {index}.",
        "vodUrl": f"https://www.twitch.tv/videos/{index}",
        "startSeconds": float(index),
        "voiceUnverified": held,
        "images": [],
    }


def test_held_only_deck_counts_as_nonempty(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "DECK_DIR", tmp_path)
    (tmp_path / "held.html").write_text(
        render_deck.build([_count_fixture_card(1, held=True)]))
    assert live_watch.deck_card_count("held") == 1


def test_mixed_clean_and_held_cards_are_both_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "DECK_DIR", tmp_path)
    (tmp_path / "mixed.html").write_text(render_deck.build([
        _count_fixture_card(1, held=True),
        _count_fixture_card(2),
    ]))
    assert live_watch.deck_card_count("mixed") == 2


def test_batch_path_matches_run_batch_output():
    """If this drifts, every deck silently loses its cards."""
    assert batch_for("tenz", "123") == Path("/tmp/c-tenz-123.json")


def test_rendered_deck_counts_distinguish_selectable_cards_from_voice_holds(
        tmp_path):
    deck = tmp_path / "deck.html"
    deck.write_text(
        '<article data-review-card="1" class="card"></article>'
        '<article data-review-card="1" class="card name-check"></article>'
        '<article data-review-card="1" class="card voice-hold"></article>'
    )

    assert live_watch.rendered_deck_counts(deck) == (3, 2, 1)


def test_private_delivery_candidate_is_atomically_promoted_without_rewriting(
        tmp_path, monkeypatch):
    deck_dir = tmp_path / "public"
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    candidate = live_watch.delivery_candidate_path("sep14")
    candidate.parent.mkdir(parents=True)
    expected = b"exact immutable candidate bytes"
    candidate.write_bytes(expected)

    published = live_watch.publish_delivery_deck(
        "sep14", candidate, live_watch.deck_fingerprint(candidate)
    )

    assert published is not None
    assert published == deck_dir / "sep14.html"
    assert published.read_bytes() == expected
    assert not candidate.exists()


def test_delivery_publish_rejects_unexpected_candidate_path(tmp_path, monkeypatch):
    deck_dir = tmp_path / "public"
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    unexpected = tmp_path / "wrong" / "sep14.html"
    unexpected.parent.mkdir(parents=True)
    unexpected.write_text("not the accepted private candidate")

    assert live_watch.publish_delivery_deck(
        "sep14", unexpected, live_watch.deck_fingerprint(unexpected)
    ) is None
    assert unexpected.is_file()
    assert not (deck_dir / "sep14.html").exists()


def test_delivery_publish_rejects_expected_path_symlink(tmp_path, monkeypatch):
    deck_dir = tmp_path / "public"
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    outside = tmp_path / "outside.html"
    outside.write_text("not a private regular file")
    candidate = live_watch.delivery_candidate_path("sep14")
    candidate.parent.mkdir(parents=True)
    candidate.symlink_to(outside)

    assert live_watch.publish_delivery_deck(
        "sep14", candidate, live_watch.deck_fingerprint(candidate)
    ) is None
    assert candidate.is_symlink()
    assert outside.read_text() == "not a private regular file"
    assert not (deck_dir / "sep14.html").exists()


def test_delivery_publish_rejects_changed_candidate_bytes(tmp_path, monkeypatch):
    deck_dir = tmp_path / "public"
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    candidate = live_watch.delivery_candidate_path("sep14")
    candidate.parent.mkdir(parents=True)
    candidate.write_text("audited bytes")
    accepted = live_watch.deck_fingerprint(candidate)
    candidate.write_text("changed after audit")

    assert live_watch.publish_delivery_deck(
        "sep14", candidate, accepted
    ) is None
    assert candidate.read_text() == "changed after audit"
    assert not (deck_dir / "sep14.html").exists()


def _write_preview_builder_inputs(worker: Path) -> None:
    for relative in (
        "collect_batches.py",
        "enrich_cards.py",
        "verified_render.py",
        "render_deck.py",
        "live_watch.py",
        "hermes_images/renderer.py",
        "editorial.py",
        "hermes_images/assets/roster.json",
    ):
        path = worker / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"input:{relative}\n")


def test_preview_snapshot_hashes_batch_contents_not_only_metadata(
        tmp_path, monkeypatch):
    worker = tmp_path / "worker"
    _write_preview_builder_inputs(worker)
    monkeypatch.setattr(live_watch, "WORKER", worker)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setattr(live_watch, "WORK_DIR", work_dir)
    batch = work_dir / "batch.json"
    batch.write_text('{"quote":"alpha"}')
    original = batch.stat()
    before = live_watch.batch_file_snapshot([batch])

    batch.write_text('{"quote":"bravo"}')
    os.utime(batch, ns=(original.st_atime_ns, original.st_mtime_ns))

    assert live_watch.batch_file_snapshot([batch]) != before


@pytest.mark.parametrize(
    "dependency",
    ("editorial.py", "hermes_images/assets/roster.json"),
)
def test_preview_snapshot_hashes_policy_and_asset_dependencies(
        tmp_path, monkeypatch, dependency):
    worker = tmp_path / "worker"
    _write_preview_builder_inputs(worker)
    monkeypatch.setattr(live_watch, "WORKER", worker)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setattr(live_watch, "WORK_DIR", work_dir)
    batch = work_dir / "batch.json"
    batch.write_text("{}")
    before = live_watch.batch_file_snapshot([batch])
    path = worker / dependency
    original = path.stat()

    contents = path.read_text()
    path.write_text(contents.replace("input", "INPUT"))
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))

    assert live_watch.batch_file_snapshot([batch]) != before


def test_preview_snapshot_hashes_runtime_configuration(tmp_path, monkeypatch):
    worker = tmp_path / "worker"
    _write_preview_builder_inputs(worker)
    monkeypatch.setattr(live_watch, "WORKER", worker)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setattr(live_watch, "WORK_DIR", work_dir)
    batch = work_dir / "batch.json"
    batch.write_text("{}")
    monkeypatch.setenv("VQD_EDITORIAL_MODEL", "model-a")
    before = live_watch.batch_file_snapshot([batch])

    monkeypatch.setenv("VQD_EDITORIAL_MODEL", "model-b")

    assert live_watch.batch_file_snapshot([batch]) != before


def test_preview_snapshot_hashes_external_editorial_assets(tmp_path, monkeypatch):
    worker = tmp_path / "worker"
    _write_preview_builder_inputs(worker)
    monkeypatch.setattr(live_watch, "WORKER", worker)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setattr(live_watch, "WORK_DIR", work_dir)
    batch = work_dir / "batch.json"
    batch.write_text("{}")
    config = tmp_path / "config"
    config.mkdir()
    roster = config / "roster.json"
    roster.write_text('{"player":"alpha"}')
    monkeypatch.setenv("EDITORIAL_CONFIG_DIR", str(config))
    original = roster.stat()
    before = live_watch.batch_file_snapshot([batch])

    roster.write_text('{"player":"bravo"}')
    os.utime(roster, ns=(original.st_atime_ns, original.st_mtime_ns))

    assert live_watch.batch_file_snapshot([batch]) != before


def test_preview_snapshot_ignores_unselected_transcript_glob(tmp_path, monkeypatch):
    worker = tmp_path / "worker"
    _write_preview_builder_inputs(worker)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setattr(live_watch, "WORKER", worker)
    monkeypatch.setattr(live_watch, "WORK_DIR", work_dir)
    batch = work_dir / "batch.json"
    batch.write_text("{}")
    fallback = work_dir / "n-extra.json"
    fallback.write_text('{"words":"alpha"}')
    original = fallback.stat()
    before = live_watch.batch_file_snapshot([batch])

    fallback.write_text('{"words":"bravo"}')
    os.utime(fallback, ns=(original.st_atime_ns, original.st_mtime_ns))

    assert live_watch.batch_file_snapshot([batch]) == before


def test_build_deck_returns_none_when_given_nothing():
    assert live_watch.build_deck("sep02", []) is None


def test_live_deck_uses_the_nightly_twelve_card_speaker_cap(tmp_path, monkeypatch):
    batch = tmp_path / "c-gofns-123.json"
    batch.write_text('{"quotes": []}')
    monkeypatch.setattr(live_watch.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(live_watch, "DECK_DIR", tmp_path / "decks")
    calls = []

    class Done:
        returncode = 0
        stdout = ""

    def succeed(argv, **kwargs):
        call = [str(x) for x in argv]
        calls.append(call)
        if "--out" in call:
            out = Path(call[call.index("--out") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(
                '<article data-review-card="1"></article>'
                if out.suffix == ".html" else '{"quotes": []}'
            )
        return Done()

    monkeypatch.setattr(live_watch.subprocess, "run", succeed)
    live_watch.build_deck("sep11", [batch])

    collect = next(call for call in calls if call[1].endswith("collect_batches.py"))
    assert collect[collect.index("--per-streamer") + 1] == "12"


def test_build_deck_passes_transcripts_to_attribution_check(tmp_path, monkeypatch):
    batch = tmp_path / "c-sliggytv-2867028916.json"
    batch.write_text('{"quotes": []}')
    monkeypatch.setattr(live_watch.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(live_watch, "DECK_DIR", tmp_path / "decks")
    calls = []

    class Done:
        returncode = 0
        stdout = ""

    def succeed(argv, **kwargs):
        call = [str(x) for x in argv]
        calls.append(call)
        if "--out" in call:
            out = Path(call[call.index("--out") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(
                '<article class="quote-card"></article>'
                if out.suffix == ".html" else '{"quotes": []}'
            )
        return Done()

    monkeypatch.setattr(live_watch.subprocess, "run", succeed)

    live_watch.build_deck("sep07", [batch])

    enrich = next(call for call in calls if call[1].endswith("enrich_cards.py"))
    assert "--transcripts" in enrich
    patterns = enrich[enrich.index("--transcripts") + 1:]
    assert patterns == [str(batch)]


def test_build_deck_never_bypasses_verbatim_audit(tmp_path, monkeypatch):
    """The publishing path must not use collect_batches' unsafe escape hatch."""
    batch = tmp_path / "c-shanks_ttv-2868727686.json"
    batch.write_text('{"quotes": []}')
    monkeypatch.setattr(live_watch.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(live_watch, "DECK_DIR", tmp_path / "decks")
    calls = []

    class Done:
        returncode = 0
        stdout = ""

    monkeypatch.setattr(
        live_watch.subprocess, "run",
        lambda argv, **kwargs: calls.append([str(x) for x in argv]) or Done(),
    )

    live_watch.build_deck("sep09", [batch])

    collect = next(call for call in calls if call[1].endswith("collect_batches.py"))
    assert "--skip-audit" not in collect


def test_build_deck_audits_the_enriched_artifact_before_render(
    tmp_path, monkeypatch
):
    batch = tmp_path / "c-shanks_ttv-2868727686.json"
    batch.write_text('{"quotes": []}')
    monkeypatch.setattr(live_watch.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(live_watch, "DECK_DIR", tmp_path / "decks")
    calls = []

    class Done:
        returncode = 0
        stdout = ""

    def succeed(argv, **kwargs):
        call = [str(x) for x in argv]
        calls.append(call)
        if "--out" in call:
            out = Path(call[call.index("--out") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(
                '<article class="quote-card"></article>'
                if out.suffix == ".html" else '{"quotes": []}'
            )
        return Done()

    monkeypatch.setattr(live_watch.subprocess, "run", succeed)

    live_watch.build_deck("sep09", [batch])

    scripts = [Path(call[1]).name for call in calls]
    assert scripts == [
        "collect_batches.py",
        "enrich_cards.py",
        "verified_render.py",
    ]
    verified = calls[2]
    assert str(tmp_path / "vqd-data" / "batches" / "sep09-full.json") in verified
    assert "--transcripts-glob" not in verified
    assert "--transcript" in verified
    assert str(batch) in verified
    assert "--with-images" in verified


def test_build_deck_refuses_stale_intermediates_when_a_step_writes_nothing(
    tmp_path, monkeypatch
):
    batch = tmp_path / "c-shanks_ttv-2868727686.json"
    batch.write_text('{"quotes": []}')
    data = tmp_path / "vqd-data" / "batches"
    data.mkdir(parents=True)
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    (data / "sep09.json").write_text("stale merged")
    (data / "sep09-full.json").write_text("stale enriched")
    old_deck = deck_dir / "sep09.html"
    old_deck.write_text("last known good")
    calls = []

    class Done:
        returncode = 0
        stdout = ""

    monkeypatch.setattr(live_watch.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(live_watch, "DECK_DIR", deck_dir)
    monkeypatch.setattr(
        live_watch.subprocess,
        "run",
        lambda argv, **kwargs: calls.append(Path(str(argv[1])).name) or Done(),
    )

    assert live_watch.build_deck("sep09", [batch]) is None
    assert calls == ["collect_batches.py"]
    assert old_deck.read_text() == "last known good"


def test_build_deck_does_not_glob_when_given_batches(tmp_path, monkeypatch):
    """The glob is the bug; an explicit list must bypass it entirely."""
    called = []
    monkeypatch.setattr(live_watch.Path, "glob",
                        lambda self, pat: called.append(pat) or iter([]))
    live_watch.build_deck("sep02", [])
    assert called == [], "build_deck globbed despite being handed batches"
