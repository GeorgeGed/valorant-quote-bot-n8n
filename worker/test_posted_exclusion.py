"""Never offer a card that is already live on the account.

The editor asked for a re-run "excluding the tweets I posted". Nothing tracked
that: the desk composes drafts and never presses Post, so it has no idea which
ones he chose. Every re-run risked re-offering a card already on the timeline.

The awkward part is that the desk re-cuts the same sentence with slightly
different boundaries on each run — a few words earlier, a few later. An exact
string match would let those straight through, and to a reader they are the
same card. So matching is on an 8-word overlap.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from posted import (  # noqa: E402
    POSTED_FILE,
    SHINGLE,
    already_posted,
    drop_posted,
    load_posted,
)
from test_authenticated_post_ids import (  # noqa: E402
    AUTHENTICATED_EXPORT_SHA256,
    EXPECTED_AUTHENTICATED_STATUS_IDS,
)


@pytest.mark.parametrize("quote,who", [
    ("I think LEV are probably clear favorites to win the tournament.", "FNS"),
    ("Masters and Champs games are way more fun to watch. They're way more "
     "hype, but getting insight on how these teams play and stuff.", "FNS"),
    ("Need Champs to be a success. Riot Games needs Champs to have like an "
     "all-time viewership, or like break a few records viewership-wise.",
     "ardiis"),
    ("I think NRG are gonna do good. They are just a well-rounded team. "
     "And Nongshim. I think Nongshim is peaking again.", "johnqt"),
])
def test_every_posted_card_is_recognised(quote, who):
    note = already_posted(quote)
    assert note, f"{who}'s posted card would have been offered again"
    assert who.lower() in note.lower()


def test_a_recut_of_the_same_sentence_is_caught():
    """THE reason this is not an exact match.

    The desk proposes a different span of the same sentence on every run.
    Three words earlier is not a new card.
    """
    recut = ("you know honestly I think LEV are probably clear favorites to "
             "win the tournament right now")
    assert already_posted(recut)


def test_a_genuinely_new_quote_is_not_dropped():
    for quote in [
        "I think Neon is the most broken agent in the game right now",
        "G2 always has the advantage of positional and the advantage of abilities",
        "Riot should add a separate solo queue for controller players next season",
    ]:
        assert already_posted(quote) == "", f"false positive on: {quote[:40]}"


def test_a_common_phrase_alone_does_not_collide():
    """'I think they are good' must not match everything ever posted."""
    assert already_posted("I think they are good") == ""
    assert already_posted("yeah I think so") == ""


def test_empty_input_is_safe():
    assert already_posted("") == ""
    assert already_posted("   ") == ""


def test_punctuation_and_casing_are_ignored():
    """The card is the words, not the transcriber's punctuation."""
    shouty = "I THINK LEV ARE PROBABLY CLEAR FAVORITES TO WIN THE TOURNAMENT!!!"
    assert already_posted(shouty)


@pytest.mark.parametrize("quote,speaker,who", [
    ("That was an expected win for us.", "rossy", "Envy Rossy"),
    ("Honestly, my only blunder was not keeping Demon1 there.",
     "zellsis", "Zellsis"),
    ("I think this is the most broken Agent ever released.",
     "johnqtcs", "JohnQT"),
])
def test_short_posted_quotes_still_catch_same_speaker_boundary_recuts(
        quote, speaker, who):
    note = already_posted(quote, speaker=speaker)
    assert note, f"{who}'s short posted card escaped after adding boundary words"
    assert who.lower() in note.lower()


def test_same_speaker_four_word_excerpt_of_long_post_is_excluded():
    note = already_posted("They're crazy hive mind.", speaker="gofns")

    assert note
    assert "FNS" in note


def test_three_word_fragment_is_too_short_for_boundary_recut_identity():
    assert already_posted("They're crazy hive.", speaker="gofns") == ""


def test_a_short_generic_quote_does_not_block_another_speaker():
    assert already_posted(
        "That was an expected win for us.", speaker="gofns"
    ) == ""


def test_a_shingle_shared_by_distinct_posts_is_not_identity_evidence():
    quote = (
        "But at the end of the day it was only a warmup and the real test "
        "comes tomorrow."
    )
    assert already_posted(quote) == ""


def test_drop_posted_splits_and_explains():
    cards = [
        {"verbatimQuote": "I think LEV are probably clear favorites to win "
                          "the tournament.", "leadIn": "on who wins Champions"},
        {"verbatimQuote": "Neon is completely broken and everyone can see it "
                          "right now in ranked.", "leadIn": "on the Neon meta"},
    ]
    fresh, dropped = drop_posted(cards)
    assert len(fresh) == 1
    assert len(dropped) == 1
    assert "FNS" in dropped[0]


def test_the_posted_file_is_readable_and_populated():
    posted = load_posted()
    assert posted, "posted_cards.json is empty — re-runs will repeat the account"
    for entry in posted:
        assert entry.get("quote"), f"entry with no quote: {entry}"
        assert entry.get("speaker")


def test_authenticated_month_audit_is_fully_imported():
    root = json.loads(POSTED_FILE.read_text(encoding="utf-8"))
    posted = root["posted"]
    audited = [entry for entry in posted if entry.get("audit") == "2026-08-10/2026-09-10"]
    ids = {entry.get("status_id") for entry in audited}

    assert len(audited) == 203
    assert len(ids) == 203
    assert None not in ids
    assert ids == EXPECTED_AUTHENTICATED_STATUS_IDS
    assert all(re.fullmatch(r"\d{19}", status_id) for status_id in ids)
    assert all(
        entry["url"] == f"https://x.com/PolymarketVAL/status/{entry['status_id']}"
        for entry in audited
    )
    assert min(entry["date"] for entry in audited) == "2026-08-10"
    assert max(entry["date"] for entry in audited) == "2026-09-10"

    canonical = [
        {key: entry[key] for key in
         ("status_id", "url", "date", "speaker", "quote")}
        for entry in audited
    ]
    canonical.sort(key=lambda entry: entry["status_id"])
    encoded = json.dumps(
        canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    assert digest == "7a2e7d6326afc302e480cb67ac74ffa0303aa2b8a03e77fb5633e6e6053ee810"
    assert root["_meta"]["audit_rows_sha256"] == digest
    assert root["_meta"]["authenticated_corpus_sha256"] == (
        AUTHENTICATED_EXPORT_SHA256
    )


def test_authenticated_export_matches_the_frozen_provenance_anchor():
    configured = os.environ.get("VQD_AUTHENTICATED_POSTS_EXPORT")
    if not configured:
        pytest.skip("set VQD_AUTHENTICATED_POSTS_EXPORT for the release provenance gate")
    assert configured is not None

    export = Path(configured)
    payload = export.read_bytes()
    rows = json.loads(payload)
    source_ids = {
        str(row.get("status_id") or row.get("id") or row.get("rest_id") or "")
        for row in rows
    }

    assert hashlib.sha256(payload).hexdigest() == AUTHENTICATED_EXPORT_SHA256
    assert source_ids == EXPECTED_AUTHENTICATED_STATUS_IDS


def test_authenticated_import_preserves_legacy_non_microphone_posts():
    quote = (
        "I am genuinely sorry to everyone who supported us and forever grateful "
        "to those who supported. For me personally it was a tough year in and "
        "out of the game."
    )
    assert already_posted(quote), "the month import erased Tex's manual posted entry"


def test_the_shingle_is_long_enough_to_be_safe():
    """Too short and ordinary speech collides; too long and re-cuts escape."""
    assert 6 <= SHINGLE <= 12


def test_posted_cards_do_not_consume_the_speaker_cap():
    from collect_batches import apply_posted_and_cap

    cards = [
        {"_streamer": "fns", "verbatimQuote": "posted one", "_posted": True},
        {"_streamer": "fns", "verbatimQuote": "posted two", "_posted": True},
        {"_streamer": "fns", "verbatimQuote": "fresh one"},
        {"_streamer": "fns", "verbatimQuote": "fresh two"},
        {"_streamer": "fns", "verbatimQuote": "fresh three"},
    ]

    def fake_drop_posted(pool):
        return ([card for card in pool if not card.get("_posted")],
                ["already posted" for card in pool if card.get("_posted")])

    kept, dropped = apply_posted_and_cap(cards, 2, posted_filter=fake_drop_posted)
    assert [card["verbatimQuote"] for card in kept] == ["fresh one", "fresh two"]
    assert len(dropped) == 3
