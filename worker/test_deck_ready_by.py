"""The morning deck is ready by 09:00 however many cards it has (George, 19 December 2026).

The enrich step is told when to stop taking cards (--stop-at), so a big deck goes out on time with
its best cards instead of finishing after the 08:35 page refresh, or being killed with no deck.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import enrich_cards  # noqa: E402
import live_watch  # noqa: E402

LONDON_0700 = datetime(2026, 12, 20, 7, 0, tzinfo=timezone.utc)   # GMT in December


def at(hour: int, minute: int) -> float:
    return datetime(2026, 12, 20, hour, minute, tzinfo=timezone.utc).timestamp()


def test_outside_the_morning_run_only_the_step_limit_counts(monkeypatch):
    monkeypatch.setattr(live_watch, "PROCESS_DEADLINE", None)
    monkeypatch.setattr(live_watch, "DECK_ENRICH_STOP", "08:20")
    assert live_watch.enrich_stop_at(5400, at(17, 0)) == at(17, 0) + 5400 - 300


def test_the_morning_run_stops_enriching_at_the_set_time(monkeypatch):
    monkeypatch.setattr(live_watch, "PROCESS_DEADLINE", LONDON_0700)
    monkeypatch.setattr(live_watch, "DECK_ENRICH_STOP", "08:20")
    assert live_watch.enrich_stop_at(5400, at(7, 5)) == at(8, 20)


def test_a_late_start_still_gets_twenty_minutes(monkeypatch):
    monkeypatch.setattr(live_watch, "PROCESS_DEADLINE", LONDON_0700)
    monkeypatch.setattr(live_watch, "DECK_ENRICH_STOP", "08:20")
    assert live_watch.enrich_stop_at(5400, at(8, 15)) == at(8, 15) + 1200


def test_the_step_limit_still_wins_when_it_is_sooner(monkeypatch):
    monkeypatch.setattr(live_watch, "PROCESS_DEADLINE", LONDON_0700)
    monkeypatch.setattr(live_watch, "DECK_ENRICH_STOP", "08:20")
    assert live_watch.enrich_stop_at(1800, at(7, 5)) == at(7, 5) + 1800 - 300


def test_summer_time_reads_the_clock_in_london(monkeypatch):
    monkeypatch.setattr(live_watch, "PROCESS_DEADLINE", datetime(2027, 6, 20, 6, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(live_watch, "DECK_ENRICH_STOP", "08:20")
    start = datetime(2027, 6, 20, 6, 5, tzinfo=timezone.utc).timestamp()
    assert live_watch.enrich_stop_at(5400, start) == datetime(
        2027, 6, 20, 7, 20, tzinfo=timezone.utc).timestamp()


def test_build_deck_hands_the_stop_time_to_enrich_before_the_transcripts(tmp_path, monkeypatch):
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
        out = Path(call[call.index("--out") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text('<article class="quote-card"></article>'
                       if out.suffix == ".html" else '{"quotes": []}')
        return Done()

    monkeypatch.setattr(live_watch.subprocess, "run", succeed)
    live_watch.build_deck("dec20", [batch])

    enrich = next(call for call in calls if call[1].endswith("enrich_cards.py"))
    assert enrich.index("--stop-at") < enrich.index("--transcripts")
    assert float(enrich[enrich.index("--stop-at") + 1]) > 0


def run_enrich(monkeypatch, tmp_path, stop_at: float) -> list[dict]:
    batch = tmp_path / "batch.json"
    out = tmp_path / "out.json"
    card = {
        "imagesComplete": True, "leadIn": "the match",
        "verbatimQuote": "we are definitely winning this one",
        "tweetDraft": '🎙️ tester on the match:\n\n"we are definitely winning this one"',
        "closer": "", "startSeconds": 1.0, "endSeconds": 2.0,
        "vodUrl": "https://example.invalid/videos/1",
        "speakerConfidence": 1.0, "speakerBasis": "stream owner",
    }
    batch.write_text(json.dumps({"streamer": "tester", "quotes": [card, dict(card, startSeconds=9.0)]}),
                     encoding="utf-8")

    class Verifier:
        index = {}

        def __init__(self, *args, **kwargs):
            pass

        def resolve(self, name):
            raise AssertionError(f"unexpected player lookup: {name}")

    monkeypatch.setattr(enrich_cards, "load_merged", lambda: ({}, {}))
    monkeypatch.setattr(enrich_cards, "load_or_refresh", lambda *a, **k: {})
    monkeypatch.setattr(enrich_cards, "LiquipediaNameVerifier", Verifier)
    monkeypatch.setattr(enrich_cards, "credit_line", lambda *a, **k: "[tester Stream, Dec 20]")
    monkeypatch.setattr(enrich_cards, "restore_speaker_flag", lambda draft, *a, **k: (draft, None))
    monkeypatch.setattr(sys, "argv", ["enrich_cards.py", str(batch), "--out", str(out),
                                      "--resume", "--no-images", "--stop-at", str(stop_at)])
    assert enrich_cards.main() == 0
    return json.loads(out.read_text(encoding="utf-8"))["quotes"]


def test_enrich_keeps_every_card_when_there_is_time(monkeypatch, tmp_path):
    assert len(run_enrich(monkeypatch, tmp_path, stop_at=4_000_000_000)) == 2


def test_enrich_leaves_out_the_cards_it_did_not_reach(monkeypatch, tmp_path, capsys):
    assert run_enrich(monkeypatch, tmp_path, stop_at=1) == []
    assert "time is up: the last 2 of 2 cards" in capsys.readouterr().out
