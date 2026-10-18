"""An English-only model on Portuguese audio is worse than a failure.

Three of the streamers added on 2 Sep do not broadcast in English: mixwell
(Spanish), TcK and Sacy (Portuguese). The configured model, distil-large-v3,
is English-only — and it does not raise on other languages. It half-translates
and then degenerates.

Two minutes of Sacy's stream through distil-large-v3:

    "in the middle, in Leviot If a Leviot Gast a lobo, nobara, because the guy
     can't be to beoperator cord, recuado and all the time ...
     camp camp camp camp camp camp camp"

The same audio through large-v3-turbo:

    "eles voltam pro meio pra redominar meio, correto? Nessa volta pro meio se
     a Leviathan gasta um lobo não tem como lobar, porque o cara pode estar de
     operator corda, recuado e tudo mais"

124 words of nonsense versus 188 coherent ones, with Leviathan and Paper Rex
correctly heard.

The failure mode is what makes this worth a guard: the verbatim matcher would
reject every candidate built on that first transcript, so the night produces
ZERO cards and no error. A silent empty deck looks exactly like a quiet night.
"""

from __future__ import annotations

import pytest

from transcribe import (
    ENGLISH_ONLY_MODELS,
    MULTILINGUAL_FALLBACK,
    MLX_MODELS,
    NON_ENGLISH_STREAMERS,
    language_for_streamer,
    model_for_streamer,
)


@pytest.mark.parametrize("login", ["sacy", "tck10", "mixwell"])
def test_non_english_streamers_do_not_get_the_english_only_model(login):
    got = model_for_streamer(login, "distil-large-v3")
    assert got not in ENGLISH_ONLY_MODELS
    assert got == MULTILINGUAL_FALLBACK


@pytest.mark.parametrize("login", ["gofns", "zellsis", "tenz", "shahzam",
                                   "johnqtcs", "ardiis"])
def test_english_streamers_keep_the_fast_model(login):
    """distil is ~2.5x faster; swapping everyone would cost hours a night."""
    assert model_for_streamer(login, "distil-large-v3") == "distil-large-v3"


def test_the_case_of_the_login_does_not_matter():
    assert model_for_streamer("SACY", "distil-large-v3") == MULTILINGUAL_FALLBACK
    assert model_for_streamer("  TcK10 ", "distil-large-v3") == MULTILINGUAL_FALLBACK


def test_an_unknown_streamer_keeps_the_configured_model():
    assert model_for_streamer("somebodynew", "distil-large-v3") == "distil-large-v3"
    assert model_for_streamer("", "distil-large-v3") == "distil-large-v3"


def test_an_already_multilingual_choice_is_left_alone():
    """If the operator has set large-v3 globally, do not override it."""
    assert model_for_streamer("sacy", "large-v3") == "large-v3"


def test_the_fallback_model_actually_exists():
    """A typo here would fail at runtime, mid-VOD, on the slowest step."""
    assert MULTILINGUAL_FALLBACK in MLX_MODELS


def test_english_only_models_are_named_not_guessed():
    assert "distil-large-v3" in ENGLISH_ONLY_MODELS
    # The multilingual weights must never be listed as English-only.
    assert "large-v3" not in ENGLISH_ONLY_MODELS
    assert MULTILINGUAL_FALLBACK not in ENGLISH_ONLY_MODELS


@pytest.mark.parametrize("login,lang", [
    ("mixwell", "es"),
    ("tck10", "pt"),
    ("sacy", "pt"),
])
def test_the_language_is_stated_not_detected(login, lang):
    """Auto-detect flips mid-watchparty when an English clip plays."""
    assert language_for_streamer(login) == lang


def test_english_streamers_have_no_pinned_language():
    assert language_for_streamer("gofns") is None
    assert language_for_streamer("zellsis") is None


def test_every_non_english_streamer_is_in_the_desk():
    """An entry here for someone the watcher never polls is dead config."""
    import sqlite3
    from pathlib import Path

    db = Path(__file__).resolve().parent.parent / "data" / "desk.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    logins = {r[0] for r in con.execute("select twitch_login from streamers")}
    con.close()
    for login in NON_ENGLISH_STREAMERS:
        assert login in logins, f"{login} has a language but is not a streamer"


def test_the_clip_channels_are_NOT_pinned_to_a_language():
    """Reversed the same day it was added, and the reason is worth keeping.

    Pinning "en" on the clip channels was my fix for FNS's Hush clip coming
    back in Korean. It is the wrong fix: Whisper does not refuse audio that is
    not the pinned language, it TRANSLATES it. Pinned to English, the LOUD half
    of the Champions Shanghai grand final presser came back as fluent English
    that the Brazilian players never said — and a verbatim desk publishing a
    machine translation under a player's face is worse than publishing nothing.

    What is pinned is only what is KNOWN about the person: the non-English
    streamers. Everything else is detected and then checked by
    transcript_language_warning, which reports a wrong-language transcript
    instead of inventing a right-language one.
    """
    from transcribe import ENGLISH_CLIP_CHANNELS, language_for_streamer

    assert ENGLISH_CLIP_CHANNELS == set()
    for channel in ("ValoCook", "AloneVal", "PedroRomero1"):
        assert language_for_streamer(channel) is None, channel
    # the facts about people stay pinned
    assert language_for_streamer("sacy") == "pt"
    assert language_for_streamer("mixwell") == "es"
    assert language_for_streamer("gofns") is None


def test_the_pinned_language_actually_reaches_the_transcriber():
    """language_for_streamer existed for this and only the tests ever called it.

    It was written with a docstring about auto-detection flipping mid-stream,
    and then never wired into pipeline.py, so every chunk the desk has ever
    transcribed was auto-detected. This asserts the wiring, not the function.
    """
    import inspect

    import pipeline
    from transcribe import transcribe_chunk, transcribe_chunk_mlx

    assert "language" in inspect.signature(transcribe_chunk).parameters
    assert "language" in inspect.signature(transcribe_chunk_mlx).parameters
    source = inspect.getsource(pipeline)
    assert "language=language_for_streamer(streamer)" in source


# ------------------------------------- a wrong-language transcript says so


def test_a_korean_transcript_is_reported_not_swallowed():
    """FNS's Hush clip opened on Riot's Korean reveal trailer.

    Whisper took Korean for the whole clip, every word failed the verbatim
    matcher, and the batch came back with zero quotes AND zero rejections —
    an empty file with no warning anywhere. This rail does not fix the
    transcript, it makes the failure name itself.
    """
    from transcribe import transcript_language_warning

    korean = "꼴찌 딜 미키 수정 여 수정할 수 있습니다 앵커를 공간에 지정하고 " * 6
    note = transcript_language_warning(korean)
    assert note and "Korean" in note


def test_a_translated_transcript_is_reported():
    """Pinning "en" does not make Whisper refuse Portuguese — it TRANSLATES it.

    The LOUD half of the Champions Shanghai grand final presser came back as
    fluent English the players never said. A verbatim desk must never publish
    that, and a wrong transcript announces itself where an invented one does
    not. This is why the clip channels are no longer pinned to a language.
    """
    from transcribe import ENGLISH_CLIP_CHANNELS, transcript_language_warning

    assert ENGLISH_CLIP_CHANNELS == set(), "clip channels must not be pinned"
    portuguese = (
        "minha pergunta vai principalmente pelo que o erde falou em algumas "
        "entrevistas dizendo que ganhar o champions era facil e eu queria "
        "saber de voce porque tudo isso aqui agora para nos e muito mais "
        "do que isso entao obrigado gente quando vocês estão la nao e tao "
        "facil assim como as pessoas pensam sempre "
    ) * 2
    note = transcript_language_warning(portuguese)
    assert note and "English" in note


@pytest.mark.parametrize("text", [
    # Real English transcripts from the desk must never trip the rail.
    "I think they could run it back this was not a bad result this was not a "
    "bad year for them by any means I think it's the same as PRX for me I "
    "think they could run it back but I do understand that there's a lot of "
    "talent out there that needs to be considered going into next season",
    "what do we think usable this character definitely not a solo duelist "
    "that's for sure i like the door thing though i like the idea of that i "
    "really like the idea of the you could open the door and you could just "
    "do weird shit like that you could open up way more options for your caller",
])
def test_real_english_transcripts_are_clean(text):
    from transcribe import transcript_language_warning
    assert transcript_language_warning(text) is None


def test_the_warning_reaches_the_run(monkeypatch):
    """It has to be in run_warnings, not just exist. That was the last bug."""
    import inspect

    import pipeline
    assert "transcript_language_warning" in inspect.getsource(pipeline.run_warnings)
