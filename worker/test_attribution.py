"""Whose voice is this — the five cards that went out wrong.

The editor caught every one of these by hand:

    "my impact in the game is a need to be studied"   -> johnqt, not Zellsis
    "Time and time again, teams have tried..."        -> a caster, not Sliggy
    "I think I have good coach qualities"             -> Zellsis, not johnqt
    "they play so fundamentally ... boring to watch"  -> FNS reading CHAT
    "they don't have an agent who has verticality"    -> a commentator

The evidence is never in the quote — it matched the audio word for word, which
is why the audit passed all five. It is in the surrounding transcript.

The fixtures below are real transcript windows from the run, trimmed. The
suite pins both directions: every misattributed card must be held, and the
eight cards the editor approved must stay clean. Two of those eight were
false positives in the first version, from "what do you think" and "do you
remember what happened" — phrases a streamer says to their own chat all night.
"""

from __future__ import annotations

import pytest

from attribution import voice_is_uncertain, window_text

# --- real windows from the 2026-08-30 run -----------------------------------

ZELLSIS_PLAY_BY_PLAY = (
    "Really cash out or not? I thought that might have been an overplay at the "
    "hands. No, man. No. Okay. Back into the site, tucking in that close. "
    "Honestly, my impact in the game is a need to be studied. I made too many "
    "memes in my lifetime. Wait, they gave them a free sight."
)

SLIGGY_CASTER = (
    "And welcome back folks to the analysis den. After a very competitive first "
    "map in this do or die series, for a spot at Sao Paulo. It's the same story "
    "for Lev, isn't it? Time and time again, teams have tried to answer them."
)

JOHNQT_GUEST = (
    "Fair. I agree. I think Lev was getting flanked way too much. Best of luck, "
    "bro. Best of luck map two. I think I have good coach qualities, but I don't "
    "think I could sit there and watch screens for six hours a day."
)

FNS_MULTI_VOICE = (
    "Support staff of G2 that is always calm in these crazy moments. I think "
    "because they play so fundamentally that they become so boring to watch. "
    "Well, you wouldn't say this game is boring, though, no? Are you bored right "
    "now?"
)

SINATRAA_COMMENTATOR = (
    "Do you remember what happened last map? His timeouts have been immaculate. "
    "I honestly feel the same. I would love to see them just try. The biggest "
    "issue is they don't have an agent who has verticality."
)

MISATTRIBUTED = [
    pytest.param(ZELLSIS_PLAY_BY_PLAY, id="zellsis-play-by-play"),
    pytest.param(SLIGGY_CASTER, id="sliggy-caster"),
    pytest.param(JOHNQT_GUEST, id="johnqt-guest-in-party"),
    pytest.param(FNS_MULTI_VOICE, id="fns-second-voice"),
    pytest.param(SINATRAA_COMMENTATOR, id="sinatraa-commentator"),
]


@pytest.mark.parametrize("context", MISATTRIBUTED)
def test_another_voice_is_always_held(context):
    uncertain, why = voice_is_uncertain(context)
    assert uncertain is True
    assert why.startswith("voice unverified")


# --- windows around cards the editor APPROVED -------------------------------

APPROVED_WINDOWS = [
    pytest.param(
        "A Kit Kat time up, bro. It does feel a bit early and it has been so back "
        "and forth. What do you think the conversation looks like, right? "
        "Everyone in the game shit, not everyone, but most people on the game "
        "show are brilliant players.",
        id="ardiis-talking-to-chat"),
    pytest.param(
        "G2 with a big lead. Who's fault is that? Do you remember what happened "
        "last map? Well, they turned the entire half around. Tired of them having "
        "a good performance and still getting hated on.",
        id="fns-rhetorical-question"),
    pytest.param(
        "I actually think Oxy would fit more on NRG for Keiko than he would "
        "anywhere else, because Keiko legit runs it down.",
        id="zellsis-monologue"),
]


@pytest.mark.parametrize("context", APPROVED_WINDOWS)
def test_a_streamer_talking_to_chat_is_not_held(context):
    """Rhetorical questions are not a second person.

    "What do you think" and "do you remember what happened" were in the first
    version of the conversation pattern and held two approved cards.
    """
    uncertain, why = voice_is_uncertain(context)
    assert uncertain is False, why


def test_empty_context_is_not_a_signal():
    assert voice_is_uncertain("") == (False, "")


def test_the_reason_names_what_was_heard():
    _, why = voice_is_uncertain(SLIGGY_CASTER)
    assert "caster" in why or "desk host" in why


def test_window_covers_before_and_after_the_quote():
    words = [
        {"text": "early", "start": 100.0},
        {"text": "inside", "start": 160.0},
        {"text": "late", "start": 400.0},
    ]
    text = window_text(words, 160.0, before=55, after=30)
    assert "inside" in text
    assert "early" not in text and "late" not in text


def test_a_quote_at_the_very_start_does_not_crash():
    words = [{"text": "hello", "start": 0.0}]
    assert "hello" in window_text(words, 0.0)
