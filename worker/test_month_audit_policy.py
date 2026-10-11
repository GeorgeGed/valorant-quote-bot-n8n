"""Selection policy calibrated against the published month audit."""

from __future__ import annotations

import pytest


def test_prompt_requires_consequences_not_generic_self_criticism():
    from quotes import BASE_PROMPT

    prompt = " ".join(BASE_PROMPT.lower().split())
    assert "self-criticism outperforms everything" not in prompt
    assert "self-criticism of any kind" not in prompt
    assert "decision, failure, or consequence" in prompt
    assert "we need to improve" in prompt
    assert "bare map-pool complaint" in prompt
    assert "unnamed problem" in prompt
    assert "they've peaked" in prompt


def test_consequential_roster_stake_gets_a_small_boost():
    from collect_batches import month_audit_multiplier

    quote = (
        "I regret not keeping Demon1 because losing that role forced us to "
        "rebuild the roster."
    )
    assert 1.0 < month_audit_multiplier(quote) < 1.25


@pytest.mark.parametrize("quote", [
    (
        "Since I didn't perform well this year, I'm not sure if any team will "
        "even want me. I might not be able to find a team next year."
    ),
    "Only way OXY stays on C9 is if they get partnered, or they pay him $30k per month.",
    (
        "After I got kicked, I didn't know if I wanted to keep competing. "
        "I might have just benched myself."
    ),
    "My only blunder was not keeping Demon1.",
])
def test_published_consequential_examples_receive_the_boost(quote):
    from collect_batches import month_audit_multiplier

    assert month_audit_multiplier(quote) > 1.0


def test_generic_self_criticism_is_downranked():
    from collect_batches import month_audit_multiplier

    assert month_audit_multiplier(
        "I'm disappointed in myself. We just need to keep improving."
    ) < 1.0


@pytest.mark.parametrize("quote", [
    "We are hungry and ready for the next match.",
    "The vibes are good and everyone feels confident.",
    "We are focused on the next match.",
    "We gave everything, but now we need to improve.",
])
def test_generic_form_and_motivation_are_downranked(quote):
    from collect_batches import month_audit_multiplier

    assert month_audit_multiplier(quote) < 1.0


def test_actionable_advice_with_a_method_gets_a_small_boost():
    from collect_batches import month_audit_multiplier

    quote = (
        "You should review your VOD after every loss because it shows which "
        "decisions you repeat."
    )
    assert 1.0 < month_audit_multiplier(quote) < 1.2


@pytest.mark.parametrize("quote", [
    (
        "Watch VODS of your favourite player in the role that you are trying "
        "to play. Your brain will expand."
    ),
    (
        "You just need to find a good duo or a good trio, people that are "
        "trying to win and have the same mentality."
    ),
])
def test_published_actionable_advice_receives_the_boost(quote):
    from collect_batches import month_audit_multiplier

    assert month_audit_multiplier(quote) > 1.0


def test_bare_map_pool_complaint_is_downranked():
    from collect_batches import month_audit_multiplier

    quote = "Every map feels bad. This is the worst map pool ever."
    assert month_audit_multiplier(quote) < 1.0


def test_named_map_pool_decision_is_not_downranked():
    from collect_batches import month_audit_multiplier

    quote = (
        "Abyss is terrible. I can't believe they brought Abyss back into the "
        "competitive map pool."
    )
    assert month_audit_multiplier(quote) >= 1.0


def test_generic_prediction_without_an_outcome_is_downranked():
    from collect_batches import month_audit_multiplier

    assert month_audit_multiplier("I think they're going to do well.") < 1.0


def test_vague_unnamed_problem_is_downranked():
    from collect_batches import month_audit_multiplier

    quote = "This is a problem that will never disappear. Nobody talks about it."
    assert month_audit_multiplier(quote) < 1.0


@pytest.mark.parametrize("quote", [
    (
        "The problem is there, and the problem is always going to be there. "
        "The problem we have is never ever, ever going to disappear."
    ),
    "LOUD is looking too good. They've peaked. They peaked at the right time.",
    (
        "Ever since London, a lot of things have been going wrong, and you "
        "cannot point out why. I cannot find a way to fix it."
    ),
])
def test_published_generic_or_vague_examples_are_downranked(quote):
    from collect_batches import month_audit_multiplier

    assert month_audit_multiplier(quote) < 1.0


def test_month_policy_is_applied_to_final_evidence_score():
    from collect_batches import evidence_multiplier

    quote = "I'm disappointed in myself. We just need to keep improving."
    assert evidence_multiplier(quote) < 1.0
