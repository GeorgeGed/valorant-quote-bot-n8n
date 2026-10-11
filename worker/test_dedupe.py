"""Cross-streamer duplicate detection.

Co-streamers watch the same match and reach the same conclusion minutes apart.
The corpus shipped johnqt and Zellsis both saying a player who has been
negative for twenty games goes plus twenty against them — different words, same
card. Exact-match dedup never caught it, so both would have been posted.

The risk in the other direction is worse: two genuinely different takes about
the same team share a lot of vocabulary, and merging them silently loses a card.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collect_batches  # noqa: E402
from collect_batches import (  # noqa: E402
    duplicate_owner,
    fingerprint,
    shared_phrase_owner,
)

THRESHOLD = 0.5


def _is_dup(a: str, b: str) -> bool:
    by_words = duplicate_owner(
        fingerprint(b), [(fingerprint(a), "other")], THRESHOLD
    )
    by_phrase = shared_phrase_owner(b, [(a, "other")])
    return by_words is not None or by_phrase is not None


SAME_TAKE = [
    pytest.param(
        "I swear every time it's like a player that hasn't been positive for "
        "the best 20 games goes plus 20 against me",
        "I swear every time, it's like a player that hasn't been for the past "
        "20 games goes plus 20 against me",
        id="zellsis-and-johnqt-same-observation",
    ),
    pytest.param(
        "The way I got flamed this year for my team's mistakes",
        "The way I got flame this year for my team's mistakes, it's your fault",
        id="same-line-heard-twice",
    ),
    pytest.param(
        "I think Phoenix is the most fun agent to play. You need to play this every game.",
        "I think Phoenix is the most fun agent to play. I think I'm gonna dog again.",
        id="shanks-and-s0m-same-phoenix-take",
    ),
]

DIFFERENT_TAKES = [
    pytest.param(
        "Too many mistakes that they're making individually, which is overheating",
        "They're playing better for 70 percent of the round and the other 30 "
        "percent is abysmal",
        id="two-different-prx-criticisms",
    ),
    pytest.param(
        "I still think LEV is the best team in the world",
        "I think 100T is unbelievable, by far one of the best teams in the world",
        id="best-team-but-different-teams",
    ),
    pytest.param(
        "PRX and G2 are trying to get knocked out as soon as possible",
        "When it gets to this critical moment in Americas playoffs it is always "
        "G2 that step up",
        id="two-different-g2-takes",
    ),
    pytest.param(
        "Phoenix flash is extremely strong on Bind",
        "Phoenix flash is weak but his wall and ultimate need buffs on Bind",
        id="different-agent-balance-claims",
    ),
    pytest.param(
        "I think this is one of the best teams in the world",
        "I think this is one of the worst maps in the pool",
        id="generic-six-word-opening",
    ),
    pytest.param(
        "To be honest I think that the new roster can win Champions",
        "To be honest I think that the ranked system needs a rework",
        id="generic-seven-word-opening",
    ),
]


@pytest.mark.parametrize("first,second", SAME_TAKE)
def test_the_same_take_is_dropped_once(first, second):
    """Posting one take twice from two co-streamers reads as a bot."""
    assert _is_dup(first, second)


@pytest.mark.parametrize("first,second", DIFFERENT_TAKES)
def test_different_takes_about_the_same_team_survive(first, second):
    """Shared vocabulary is not a shared point."""
    assert not _is_dup(first, second)


def test_short_quotes_are_never_merged():
    """With four meaningful words, high overlap is coincidence."""
    assert not _is_dup("If we're going to lose, fast", "We're going to lose")


def test_the_strongest_version_survives():
    """Dedup runs in score order, so the better card is the one kept.

    Both streamers said it; the card that ranked higher is the one that should
    reach review, not whichever file was read first.
    """
    import collect_batches

    pool = [
        {"verbatimQuote": "a player that hasn't been positive for 20 games goes "
                          "plus 20 against me every single time",
         "_streamer": "zellsis", "_score": 1.9},
        {"verbatimQuote": "a player that hasn't been positive for 20 games goes "
                          "plus 20 against me every time",
         "_streamer": "johnqt", "_score": 1.1},
    ]
    pool.sort(key=lambda q: -q["_score"])
    prints: list[tuple[frozenset[str], str]] = []
    kept = []
    for quote in pool:
        fp = collect_batches.fingerprint(quote["verbatimQuote"])
        if collect_batches.duplicate_owner(fp, prints, THRESHOLD):
            continue
        prints.append((fp, quote["_streamer"]))
        kept.append(quote["_streamer"])

    assert kept == ["zellsis"], "the higher-scoring card must be the survivor"


def test_collection_score_preserves_zero_and_does_not_reweight_pipeline_rank():
    score = getattr(collect_batches, "collection_score", None)
    assert score is not None, "production needs one explicit collection-score contract"

    assert score({"_rank": 0.0, "shelfLife": "evergreen"}, 1.0) == 0.0
    assert score({"_rank": 2.0, "shelfLife": "evergreen"}, 1.0) == 2.0
    assert score({"_rank": 2.0, "shelfLife": "hours"}, 1.12) == 2.24
    assert score({"_rank": None, "shelfLife": "evergreen"}, 1.0) == 0.0
    assert score({"_rank": "nan", "shelfLife": "evergreen"}, 1.0) == 0.0
    # Legacy/manual batches without pipeline rank still receive shelf ordering.
    assert score({"shelfLife": "evergreen"}, 1.0) == 1.4


def test_voice_hold_requires_cross_stream_verbatim_overlap():
    retained = [{
        "_streamer": "shanks_ttv",
        "verbatimQuote": "I think Phoenix is the most fun agent to play every game",
    }]
    mark = collect_batches.mark_cross_stream_shared_audio

    assert not mark(
        retained, "shanks_ttv", "shanks_ttv",
        "I think Phoenix is the most fun agent to play every game",
    )
    assert not mark(
        retained, "shanks_ttv", "s0mcs",
        "Phoenix is strong because his flashes create space on every map",
    )
    assert "voiceUnverified" not in retained[0]
    assert mark(
        retained, "shanks_ttv", "s0mcs",
        "I think Phoenix is the most fun agent to play every game",
    )
    assert retained[0]["voiceUnverified"] is True
