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


def test_the_clip_channels_are_pinned_to_english():
    """A Korean trailer at the head of a clip must not capture the transcript.

    FNS's clip about the agent Hush (ValoCook, 18 October 2026) opened on
    Riot's Korean reveal trailer. Whisper auto-detects per chunk, took Korean,
    and returned 438 words of it with FNS's English commentary swept in. The
    batch came back with zero quotes AND zero rejections — nothing was ever
    proposed, so there was no warning anywhere, just an empty file.
    """
    from transcribe import ENGLISH_CLIP_CHANNELS, language_for_streamer

    for channel in ENGLISH_CLIP_CHANNELS:
        assert language_for_streamer(channel) == "en", channel
    # case does not matter: clip_channels passes the channel name as written
    assert language_for_streamer("ValoCook") == "en"
    assert language_for_streamer("AloneVal") == "en"
    # the non-English streamers keep their own language, and Twitch streamers
    # the desk has no reason to pin stay on auto-detect
    assert language_for_streamer("sacy") == "pt"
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
