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


def test_the_prompt_is_built_for_one_recording_not_for_the_game():
    """223 tokens, 321 handles — no fixed list can ever be the right list.

    Measured on the 9 November deck, against the 27 handles a Liquipedia check
    confirmed the desk had mis-spelt: the shipped global top-12 carried 2.
    Spending every available token on players instead of agent names carried 4,
    which is why "just cut the agent list" was not the fix.

    What works is nearness. The names in tonight's audio are the names in last
    night's cards, plus whoever the title is about. That carries 9.
    """
    import transcribe as T
    assert hasattr(T, "build_vocab") and hasattr(T, "recent_subjects")
    # the fixed tail keeps only the three terms ever observed mangled
    assert "KAY/O" in T._VOCAB_TAIL and "Gekko" in T._VOCAB_TAIL
    assert "Haven" not in T._VOCAB_TAIL and "Jett" not in T._VOCAB_TAIL


def test_the_title_names_pull_in_that_player_and_their_team():
    """A clip title is the one place the subject is written down in advance.

    "Boaster Opens Up About His Fnatic Career" is why that card said "Kron"
    instead of Chronicle: the name the decoder most needed was in the filename
    and nothing read it.
    """
    import transcribe as T
    names = [n.lower() for n in T.vocab_for("", "Boaster Opens Up About His Fnatic Career")]
    assert "boaster" in names
    assert len(names) > 1, "the team in the title should pull its roster in"


def test_an_empty_context_still_produces_a_usable_prompt():
    """No streamer, no title, no batches — it must not return nothing."""
    import transcribe as T
    vocab = T.build_vocab("", "")
    assert len(vocab) > 50
    assert T._token_count(vocab) <= T._VOCAB_TOKEN_BUDGET


def test_word_handles_never_enter_from_mined_prose():
    """"signed", "basic" and "nobody" are real handles AND ordinary English.

    Mining lead-ins for roster names matched them on the ordinary usage, which
    primes the decoder to hear a player every time a sentence uses the word —
    the exact failure that turned "next" into the player Nex on card 6.
    """
    import editorial as ed
    import transcribe as T
    gated = ed.HANDLES_THAT_ARE_WORDS
    for handle in T.recent_subjects():
        assert handle.lower() not in gated, handle
