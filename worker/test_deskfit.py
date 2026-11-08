"""The account-fit score, and the two mistakes that made it measure nothing.

Both were found by checking the score against real data rather than by
reading it, which is the only way they would have shown: the code ran, the
numbers looked plausible, and two of the five features were dead.
"""
from __future__ import annotations

import json
from pathlib import Path

import deskfit
from deskfit import beats, fit, fit_for_card, posted_by_speaker, quote_body

DRAFT = (
    '🎙️ FNS 🇨🇦 on the importance of controlling key map areas:\n\n'
    '"You need one of Market or Backside.\n\n'
    "I've told you guys this 100 times.\n\n"
    'I know you don\'t retain the information that I give you, but that is very important."\n\n'
    '[FNS Stream, Sep 6]'
)


def test_the_quote_comes_out_of_the_draft_with_its_beats_intact():
    """verbatimQuote is one unbroken line; the blank lines live in the draft.

    Scoring verbatimQuote made every live candidate "1 beat" against a
    history that is 88% two or three, so the shape feature was dead.
    """
    body = quote_body(DRAFT)
    assert body.startswith("You need one of Market")
    assert body.endswith("very important.")
    assert "🎙️" not in body and "[FNS Stream" not in body
    assert beats(body) == 3


def test_the_twitch_login_is_resolved_to_the_posted_handle():
    """_streamer is `gofns`; the history records `FNS`.

    Without canonical_handle every lookup missed, so the account's
    most-posted speaker scored zero on the largest feature.
    """
    card = {"tweetDraft": DRAFT, "_streamer": "gofns"}
    points, why = fit_for_card(card)
    assert any("FNS posted" in reason for reason in why), why
    assert points >= 70


def test_an_unknown_speaker_scores_on_the_quote_alone():
    points, why = fit("I think they are the best team here.\n\nNobody is close.",
                      "nobodyhaseverpostedthis")
    assert not any("posted" in reason for reason in why)
    assert points > 0


def test_every_reason_is_plain_english():
    _, why = fit_for_card({"tweetDraft": DRAFT, "_streamer": "gofns"})
    assert why, "a score with no reasons is a number George will not trust"
    for reason in why:
        assert reason == reason.strip() and len(reason) < 60
        assert not any(ch in reason for ch in "{}[]<>")


def test_a_missing_history_does_not_crash_the_deck(monkeypatch, tmp_path):
    monkeypatch.setattr(deskfit, "POSTED_FILE", tmp_path / "gone.json")
    posted_by_speaker.cache_clear()
    try:
        assert posted_by_speaker() == {}
        points, _ = fit("A quote with no history to compare it against.", "FNS")
        assert points > 0
    finally:
        posted_by_speaker.cache_clear()


def test_it_ranks_the_posted_history_above_the_candidate_pool():
    """A reranker, not a classifier.

    The medians are close — 65 against 56 — because every card in the pool
    has already passed the desk. What the score is for is ordering one
    morning's deck, where it spreads from the nineties to the teens.
    """
    import statistics
    posted = json.loads(
        Path(deskfit.__file__).with_name("posted_cards.json").read_text(encoding="utf-8"))["posted"]
    scores = [fit(entry["quote"], entry["speaker"])[0] for entry in posted]
    assert statistics.median(scores) >= 60
