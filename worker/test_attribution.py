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

from attribution import PLAY_BY_PLAY, voice_is_uncertain, window_text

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


def test_the_games_own_announcer_is_not_a_caster():
    """"Planted", "defusing", "spike down" are VALORANT's voice, not a human's.

    They were bare alternations in PLAY_BY_PLAY, which is matched against an
    85-second window rather than the quote, so a card cut anywhere near a round
    that ended in a plant lost its byline. On the 9 November deck that held
    three: Sliggy on a transfer rumour, Subroza on match focus, Yay on what not
    to eat before playing. None mentions a spike; all three sat near one.

    Every VALORANT stream has this audio in it, so the detector fired on the one
    thing common to the entire corpus.
    """
    for game_audio in ("the spike is down and they are defusing",
                       "planted B, two players left",
                       "spike down, round over"):
        assert not PLAY_BY_PLAY.search(game_audio), game_audio


def test_a_human_calling_the_game_is_still_caught():
    """The real case — a person narrating play — keeps its detector.

    This is the card the alternation was added for: a named subject beside a
    live verb. Removing the game's own vocabulary must not reopen it.
    """
    assert PLAY_BY_PLAY.search(
        "Tway is holding that line to C Mountain and picks up the kill")
    assert PLAY_BY_PLAY.search("and he takes another one")
    assert PLAY_BY_PLAY.search("back into the site")


def test_the_six_held_cards_do_not_trip_any_detector_on_their_own_words():
    """Every hold on the 9 November deck came from audio AROUND the quote.

    Not one of the six quotes trips a detector on its own text, which is what
    made them worth re-examining: the evidence was never in the published words.
    """
    quotes = [
        "Apparently this leaker is pretty consistently correct. Mate.",
        "I'm not gonna lie matches like matches level of focus.",
        "Don't eat pasta before you play Valorant.",
        "Like, TenZ going to T1 is already nuts enough.",
        "I think you should play Hush.",
        "They do not make it look broken bro",
    ]
    for q in quotes:
        assert not PLAY_BY_PLAY.search(q), q
