"""Enriching an already-enriched batch must not change it.

Every approved card shipped with its credit line twice:

    [Zellsis Stream, Aug 30]
    [Zellsis Stream, Aug 30]

The cause is that enrich_cards appends the credit unconditionally, and the
approved set gets rebuilt by re-running enrichment over output that already
carries one — which is exactly what happens after every fix. The operation has
to be idempotent, because re-running it is the normal workflow, not an error.
"""

from __future__ import annotations

import pytest


def append_credit(draft: str, credit: str) -> str:
    """The logic under test, matching enrich_cards."""
    if credit and not draft.rstrip().endswith(credit):
        return draft.rstrip() + f"\n\n{credit}"
    return draft


CREDIT = "[Zellsis Stream, Aug 30]"
BODY = '🎙️ Zellsis 🇺🇸 on coaching:\n\n"I couldn\'t be a coach."'


def test_a_credit_is_added_when_missing():
    out = append_credit(BODY, CREDIT)
    assert out.endswith(CREDIT)
    assert out.count(CREDIT) == 1


def test_running_twice_changes_nothing():
    once = append_credit(BODY, CREDIT)
    twice = append_credit(once, CREDIT)
    assert twice == once
    assert twice.count(CREDIT) == 1


def test_running_five_times_still_changes_nothing():
    """The approved set is re-enriched after every fix."""
    text = BODY
    for _ in range(5):
        text = append_credit(text, CREDIT)
    assert text.count(CREDIT) == 1


def test_trailing_whitespace_does_not_defeat_the_check():
    already = BODY + "\n\n" + CREDIT + "\n\n"
    assert append_credit(already, CREDIT).count(CREDIT) == 1


def test_a_different_credit_is_still_appended():
    """Idempotence must not block a genuinely different byline."""
    once = append_credit(BODY, CREDIT)
    other = append_credit(once, "[FNS Stream, Aug 30]")
    assert other.count(CREDIT) == 1
    assert other.count("[FNS Stream, Aug 30]") == 1


def test_no_credit_leaves_the_draft_alone():
    assert append_credit(BODY, "") == BODY


@pytest.mark.parametrize("credit", [
    "[Zellsis Stream, Aug 30]",
    "[JoshRT, Pedro Romero interview, Aug 30]",
    "[ardiis Stream, Aug 30]",
])
def test_every_credit_shape_is_idempotent(credit):
    once = append_credit(BODY, credit)
    assert append_credit(once, credit) == once
