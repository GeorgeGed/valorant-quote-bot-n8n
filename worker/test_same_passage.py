"""One stretch of speech cut into two or three cards keeps one card.

George, 28 November 2026, on a 163-card deck: "a lot of random duplicates".
Most of them were one passage cut into consecutive cards, with each card's
"Next in the VOD" box showing the next card's words. The spans and gaps below
are the real ones from that deck's batches.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collect_batches  # noqa: E402
from collect_batches import passage_groups, same_passage, transcript_spans  # noqa: E402

BATCH = "c-marved6-2942295242.json"

# Marved, 0:38:52 and 0:39:07: two cards, five words apart ("It is what it is").
ATTITUDES = {
    "verbatimQuote": "I just wish they had better attitudes. I said it. "
                     "But that's what makes them them, right?",
    "startSeconds": 2333.0, "endSeconds": 2344.0, "_batch": BATCH,
}
EGO = {
    "verbatimQuote": "Lowkey they ego too high. It's okay to have that ego, but "
                     "I'm telling you bro, I wish they were.",
    "startSeconds": 2347.0, "endSeconds": 2362.0, "_batch": BATCH,
}


def _bridge(start: float, count: int, step: float = 0.5) -> list[tuple[float, float]]:
    """`count` words spread evenly from `start`, `step` seconds apart."""
    return [(start + i * step, start + i * step + step * 0.8) for i in range(count)]


def test_two_halves_of_one_thought_are_one_passage():
    hit = same_passage(ATTITUDES, EGO, _bridge(2344.2, 5))
    assert hit is not None
    gap, bridge = hit
    assert bridge == 5
    assert round(gap) == 3


def test_order_in_the_vod_does_not_matter():
    assert same_passage(EGO, ATTITUDES, _bridge(2344.2, 5)) is not None


def test_a_long_bridge_is_somebody_moving_on():
    """Twenty-six words between them is past the line, even 10 seconds apart."""
    late = {**EGO, "startSeconds": 2354.0, "endSeconds": 2370.0}
    assert same_passage(ATTITUDES, late, _bridge(2344.2, 26, step=0.35)) is None


def test_more_than_twenty_seconds_is_the_next_take():
    late = {**EGO, "startSeconds": 2366.0, "endSeconds": 2380.0}
    assert same_passage(ATTITUDES, late, []) is None


def test_without_a_transcript_only_overlap_counts():
    assert same_passage(ATTITUDES, EGO, None) is None
    assert same_passage(ATTITUDES, {**EGO, "startSeconds": 2340.0}, None) is not None


def test_a_different_vod_is_never_the_same_passage():
    other = {**EGO, "_batch": "c-marved6-2942846594.json"}
    groups = passage_groups([ATTITUDES, other], {BATCH: _bridge(2344.2, 2)})
    assert groups[id(ATTITUDES)] != groups[id(other)]


def test_a_run_of_three_cuts_is_one_passage():
    """Yay's Breach rant: 4:02:17, 4:02:46 and 4:02:56.

    The third card starts 27 seconds after the first ends, past the line, but
    5 words after the second, so all three are one passage.
    """
    batch = "c-yayster-2942444415.json"
    first = {"startSeconds": 14538.0, "endSeconds": 14550.0, "_batch": batch}
    second = {"startSeconds": 14567.0, "endSeconds": 14573.0, "_batch": batch}
    third = {"startSeconds": 14577.0, "endSeconds": 14590.0, "_batch": batch}
    apart = {"startSeconds": 14640.0, "endSeconds": 14650.0, "_batch": batch}
    words = _bridge(14550.5, 21) + _bridge(14573.5, 5)
    groups = passage_groups([third, apart, first, second], {batch: words})
    assert groups[id(first)] == groups[id(second)] == groups[id(third)]
    assert groups[id(apart)] != groups[id(first)]


def test_chunk_overlap_words_are_counted_once():
    data = {"transcript_segments": [
        {"words": [{"start": 10.0, "end": 10.3}, {"start": 10.5, "end": 10.8}]},
        {"words": [{"start": 10.5, "end": 10.8}, {"start": 11.0, "end": 11.2}]},
    ]}
    assert transcript_spans(data) == [(10.0, 10.3), (10.5, 10.8), (11.0, 11.2)]


def _run(tmp_path, monkeypatch, quotes, words, streamer="marved6", name=BATCH):
    batch = tmp_path / name
    out = tmp_path / "deck.json"
    batch.write_text(json.dumps({
        "streamer": streamer,
        "transcript_segments": [{"words": [
            {"text": "w", "start": s, "end": e} for s, e in words]}],
        "quotes": quotes,
    }))
    monkeypatch.setattr(
        collect_batches, "_audited_batch",
        lambda path: (json.loads(path.read_text()), set()))
    monkeypatch.setattr(collect_batches, "drop_posted", lambda cards: (cards, []))
    monkeypatch.setattr(collect_batches, "collection_score",
                        lambda quote, evidence, streamer: quote["_rank"])
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(batch), "--out", str(out)])
    assert collect_batches.main() == 0
    return json.loads(out.read_text())["quotes"]


def _card(spec: dict, lead: str, rank: float) -> dict:
    return {**{k: v for k, v in spec.items() if k != "_batch"},
            "leadIn": lead, "shelfLife": "evergreen", "_rank": rank}


def test_the_deck_keeps_the_stronger_half_and_says_so(tmp_path, monkeypatch, capsys):
    kept = _run(tmp_path, monkeypatch, [
        _card(ATTITUDES, "top players' attitudes", 0.6),
        _card(EGO, "young pros' egos", 0.9),
    ], _bridge(2344.2, 5))
    printed = capsys.readouterr().out
    assert ("SAME PASSAGE marved6 0:38:53 is the same passage as the stronger "
            "card at 0:39:07") in printed
    assert [q["leadIn"] for q in kept] == ["young pros' egos"]


def test_two_takes_far_apart_both_stay(tmp_path, monkeypatch, capsys):
    later = {**EGO, "startSeconds": 2400.0, "endSeconds": 2412.0}
    kept = _run(tmp_path, monkeypatch, [
        _card(ATTITUDES, "top players' attitudes", 0.6),
        _card(later, "young pros' egos", 0.9),
    ], _bridge(2344.2, 5))
    assert "SAME PASSAGE" not in capsys.readouterr().out
    assert len(kept) == 2


# The second gate: one take said twice inside a minute and a half, with
# somebody else talking in between. Real quotes from the 28 November deck.
SLIGGY = "c-sliggytv-2942304443.json"
JETT_THIS_MAP = {
    "verbatimQuote": "Like Jett in pro play? I like watching Jett. I think the only time "
                     "you can really warrant a Jett is this map first of all. I'm a big "
                     "Jett believer on this map.",
    "startSeconds": 14701.0, "endSeconds": 14730.0, "_batch": SLIGGY,
}
JETT_ASCENT = {
    "verbatimQuote": "I'm a big Jett believer on Ascent as well. Even though I know the "
                     "numbers suggest that it's not good. But I would blame the Jett "
                     "players and not Jett itself.",
    "startSeconds": 14751.0, "endSeconds": 14765.0, "_batch": SLIGGY,
}


def test_the_same_agent_inside_the_minute_is_one_take():
    from collect_batches import named_things, same_minute_owner

    things = named_things(JETT_THIS_MAP["verbatimQuote"], "sliggytv")
    assert "agent:jett" in things
    seen = [(JETT_THIS_MAP, things)]
    hit = same_minute_owner(JETT_ASCENT, named_things(JETT_ASCENT["verbatimQuote"], "sliggytv"), seen)
    assert hit is not None and "agent:jett" in hit[1]


def test_the_same_agent_later_in_the_stream_is_a_new_card():
    from collect_batches import named_things, same_minute_owner

    later = {**JETT_ASCENT, "startSeconds": 14701.0 + 600}
    seen = [(JETT_THIS_MAP, named_things(JETT_THIS_MAP["verbatimQuote"], "sliggytv"))]
    assert same_minute_owner(later, named_things(later["verbatimQuote"], "sliggytv"), seen) is None


def test_nothing_named_means_nothing_shared():
    from collect_batches import named_things, same_minute_owner

    plain = {**JETT_ASCENT, "verbatimQuote": "It's an attack sided map. No doubt about it."}
    seen = [(JETT_THIS_MAP, named_things(JETT_THIS_MAP["verbatimQuote"], "sliggytv"))]
    assert same_minute_owner(plain, named_things(plain["verbatimQuote"], "sliggytv"), seen) is None


def test_the_deck_reports_a_take_said_twice(tmp_path, monkeypatch, capsys):
    kept = _run(tmp_path, monkeypatch, [
        _card(JETT_THIS_MAP, "Jett's place in the current meta", 0.9),
        _card(JETT_ASCENT, "Jett still being good on Ascent", 0.7),
    ], [(14731.0 + i * 0.3, 14731.2 + i * 0.3) for i in range(60)],
        streamer="sliggytv", name=SLIGGY)
    printed = capsys.readouterr().out
    assert "SAME SUBJECT sliggytv 4:05:51 is the same subject (agent:jett)" in printed
    assert [q["leadIn"] for q in kept] == ["Jett's place in the current meta"]
