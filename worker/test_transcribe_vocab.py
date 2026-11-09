"""The decoder prompt, and the arithmetic that silently threw half of it away.

Whisper reads the LAST 223 tokens of the prompt and drops the rest without a
word. The budget here was computed at four characters per token; this
vocabulary runs at 2.24, so an 891-character string the file believed was 222
tokens was 397, and the 174 that fell off the front were every name the desk
cares about — FNS, TenZ, Sliggy, Subroza, Marved, Sentinels, NRG, LOUD,
Cloud9, FNATIC, Paper Rex, T1, Gen.G. What reached the model was the tail:
Chinese and Japanese team tags.
"""
from __future__ import annotations

import pytest

import transcribe as T


def whisper_tokens(text: str) -> int:
    mlx = pytest.importorskip("mlx_whisper.tokenizer")
    return len(mlx.get_tokenizer(multilingual=True, language="en",
                                 task="transcribe").encode(text))


def test_the_whole_prompt_reaches_the_decoder():
    """Not "mostly fits". Anything over the cap is lost from the FRONT."""
    assert whisper_tokens(T.VALORANT_VOCAB) <= 223


def test_the_streamers_are_in_what_the_decoder_reads():
    """They were the first thing dropped, and they are the people speaking."""
    mlx = pytest.importorskip("mlx_whisper.tokenizer")
    tok = mlx.get_tokenizer(multilingual=True, language="en", task="transcribe")
    ids = tok.encode(T.VALORANT_VOCAB)
    reaches = tok.decode(ids[-223:])
    for name in ("FNS", "TenZ", "tarik", "s0m", "Sliggy", "Subroza", "Marved"):
        assert name in reaches, name


def test_the_agents_that_were_mangled_are_primed():
    """KAY/O came out "Kayle", Gekko "Gecko", Corrode "Corotta"."""
    for agent in ("KAY/O", "Gekko", "Corrode"):
        assert agent in T.VALORANT_VOCAB, agent


def test_the_fallback_count_over_estimates_rather_than_under():
    """Under-counting is what caused this. Over-counting only trims.

    The fallback divides by 2.0 against a measured 2.24 chars per token, so
    it reports more tokens than there are, never fewer.
    """
    sample = T.VALORANT_VOCAB
    assert int(len(sample) / 2.0) + 1 >= whisper_tokens(sample)


def test_team_names_are_not_spent_on_the_prompt():
    """48 of them cost 169 of 223 tokens, and a mangled team is repairable.

    fix_team_casing and team_spelling_conflicts both run on every card. A
    mangled player handle has no such rail — automatic respelling has failed
    four measured times — so the budget goes where nothing downstream helps.
    """
    for team in ("100 Thieves", "KRÜ Esports", "Team Liquid", "KIWOOM DRX"):
        assert team not in T.VALORANT_VOCAB, team
