"""No single voice should own the feed.

FNS was 40 of 92 cards — 43% — because he streams the most, not because his
takes were the best 43%. The cap is applied after scoring and deduping, so
what a speaker keeps is their strongest work rather than whatever was read
first.
"""

from __future__ import annotations

import pytest

from collect_batches import cap_per_streamer


def cards(**counts) -> list[dict]:
    """Cards in descending score order, interleaved across speakers."""
    out = []
    remaining = dict(counts)
    index = 0
    while any(remaining.values()):
        for who in list(remaining):
            if remaining[who] <= 0:
                continue
            out.append({
                "_streamer": who,
                "verbatimQuote": f"{who} take {index}",
                "_score": 1000 - len(out),
            })
            remaining[who] -= 1
        index += 1
    return out


def by_speaker(quotes):
    counts: dict[str, int] = {}
    for q in quotes:
        counts[q["_streamer"]] = counts.get(q["_streamer"], 0) + 1
    return counts


def test_no_speaker_exceeds_the_cap():
    kept, _ = cap_per_streamer(cards(fns=40, sliggy=18, zellsis=10), 12)
    assert max(by_speaker(kept).values()) == 12


def test_speakers_under_the_cap_are_untouched():
    """A quiet night for someone must not cost them cards."""
    kept, _ = cap_per_streamer(cards(fns=40, johnqt=8, ardiis=8), 12)
    counts = by_speaker(kept)
    assert counts["johnqt"] == 8
    assert counts["ardiis"] == 8


def test_the_strongest_cards_survive_the_cap():
    """Input is score-ordered, so the cap must keep the head, not the tail."""
    pool = [
        {"_streamer": "fns", "verbatimQuote": "best", "_score": 9},
        {"_streamer": "fns", "verbatimQuote": "second", "_score": 8},
        {"_streamer": "fns", "verbatimQuote": "worst", "_score": 1},
    ]
    kept, dropped = cap_per_streamer(pool, 2)
    assert [q["verbatimQuote"] for q in kept] == ["best", "second"]
    assert len(dropped) == 1
    assert "worst" in dropped[0]


def test_overall_order_is_preserved():
    """The deck still reads best-first across every speaker."""
    pool = cards(fns=5, sliggy=5)
    kept, _ = cap_per_streamer(pool, 3)
    scores = [q["_score"] for q in kept]
    assert scores == sorted(scores, reverse=True)


def test_dropped_cards_are_reported_with_a_reason():
    _, dropped = cap_per_streamer(cards(fns=20), 12)
    assert len(dropped) == 8
    assert all("cap" in line for line in dropped)


def test_a_zero_cap_is_handled_by_the_caller_not_here():
    """cap_per_streamer(…, 0) would drop everything, so main() must not call
    it with 0 — this documents that the guard lives at the call site."""
    kept, _ = cap_per_streamer(cards(fns=3), 0)
    assert kept == []


@pytest.mark.parametrize("cap,expected_total", [(1, 3), (5, 13), (100, 23)])
def test_totals_are_what_the_cap_implies(cap, expected_total):
    kept, _ = cap_per_streamer(cards(fns=15, sliggy=5, ardiis=3), cap)
    assert len(kept) == expected_total
