"""The approval gate, and the promise that nothing here posts.

These are the tests that matter most in the whole repo: everything else can be
fixed after the fact, but a tweet that goes out cannot be recalled.
"""

from __future__ import annotations

import pytest

from tweet_compose import (
    POST_SELECTORS,
    TWEET_LIMIT,
    Approvals,
    Draft,
    NotApproved,
    card_id,
    draft_for,
    fits,
    guard,
    weighted_length,
)

CARD = {
    "vodUrl": "https://www.twitch.tv/videos/2860048446",
    "startSeconds": 1234.5,
    "verbatimQuote": "Too many mistakes that they're making individually.",
    "tweetDraft": '🎙️ FNS 🇨🇦 on Paper Rex:\n\n"Too many mistakes."\n\n[FNS Stream, Aug 29]',
    "images": [],
    "verify": [],
    "_streamer": "fns",
}


@pytest.fixture
def approvals(tmp_path):
    return Approvals(tmp_path / "approved.json")


# ------------------------------------------------------------------ the gate

def test_composing_without_approval_raises(approvals):
    draft = draft_for(CARD)
    with pytest.raises(NotApproved):
        guard(draft, approvals)


def test_approval_lets_exactly_that_card_through(approvals):
    draft = draft_for(CARD)
    approvals.approve(draft.card_id, draft.text, draft.image_paths)
    guard(draft, approvals)          # must not raise


def test_voice_held_card_cannot_reach_direct_compose_even_if_approved(approvals):
    from compose_in_browser import plan

    held = dict(CARD, voiceUnverified=True)
    draft = draft_for(held)
    approvals.approve(draft.card_id, draft.text, draft.image_paths)

    with pytest.raises(ValueError, match="voice"):
        plan(held, approvals)


def test_editing_the_text_after_approval_revokes_it(approvals):
    """Approval binds to the words, not just the card.

    Otherwise an approved id could be used to compose a different sentence —
    the one failure mode where a human said yes to something they never saw.
    """
    draft = draft_for(CARD)
    approvals.approve(draft.card_id, draft.text, draft.image_paths)

    edited = Draft(card_id=draft.card_id, text=draft.text + " and one more thing",
                   image_paths=draft.image_paths)
    assert not approvals.is_approved(edited)
    with pytest.raises(NotApproved):
        guard(edited, approvals)


def test_revoking_an_approval_closes_the_gate(approvals):
    draft = draft_for(CARD)
    approvals.approve(draft.card_id, draft.text, draft.image_paths)
    approvals.revoke(draft.card_id)
    with pytest.raises(NotApproved):
        guard(draft, approvals)


def test_approving_one_card_does_not_approve_another(approvals):
    first = draft_for(CARD)
    other = dict(CARD, verbatimQuote="A completely different sentence.",
                 startSeconds=99.0)
    second = draft_for(other)
    approvals.approve(first.card_id, first.text, first.image_paths)
    assert first.card_id != second.card_id
    with pytest.raises(NotApproved):
        guard(second, approvals)


def test_card_id_is_stable_across_runs():
    assert card_id(CARD) == card_id(dict(CARD))


# ------------------------------------------------------- never press publish

def test_module_never_clicks_a_post_button():
    """The publish selectors exist only to be avoided.

    If a future edit adds a click on one of these, this test is the tripwire.
    """
    from pathlib import Path
    source = (Path(__file__).parent / "tweet_compose.py").read_text()
    for selector in POST_SELECTORS:
        # The selector may be NAMED (in the constant), but never clicked.
        assert f'click("{selector}")' not in source
        assert f"click('{selector}')" not in source
    assert ".click()" not in source


def test_browser_step_never_clicks_post():
    """Same tripwire over the module that actually drives the browser."""
    from pathlib import Path
    path = Path(__file__).parent / "compose_in_browser.py"
    if not path.exists():
        pytest.skip("browser step not present")
    source = path.read_text()
    assert "tweetButton" not in source.replace("POST_SELECTORS", "")
    # ⌘+Enter posts. It must never be sent to the composer.
    assert "cmd+enter" not in source.lower()
    assert "meta+enter" not in source.lower()


# ----------------------------------------------------------------- the draft

def test_over_length_is_caught_before_the_browser_opens():
    long_card = dict(CARD, tweetDraft="x" * (TWEET_LIMIT + 1))
    draft = draft_for(long_card)
    assert not draft.fits
    assert any("over" in w for w in draft.warnings)


def test_a_url_counts_as_23_characters_not_its_real_length():
    """X's own counting rule. A 90-character link still costs 23."""
    text = "See " + "https://www.twitch.tv/videos/2860048446?t=1h2m3s&x=" + "y" * 40
    assert weighted_length(text) == len("See ") + 23
    assert fits(text)


def test_missing_images_are_flagged_not_silently_accepted():
    draft = draft_for(dict(CARD, images=[]))
    assert any("image" in w for w in draft.warnings)


def test_verify_notes_are_carried_into_the_draft():
    card = dict(CARD, verify=["'Kyson' is not in roster.json"])
    draft = draft_for(card)
    assert any("Kyson" in w for w in draft.warnings)


def test_nonexistent_image_paths_are_dropped():
    card = dict(CARD, images=[{"path": "/nope/missing.jpg"}])
    draft = draft_for(card)
    assert draft.image_paths == []
