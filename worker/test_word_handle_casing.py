"""Everyday words stay everyday words, even when a player happens to be called that.

The cloud image had no system dictionary, so the guard that stops "real" becoming the player "Real" had only a
short hand list. The 19 September preview deck shipped "CrosshaiR", "people think you're Real", "spam is King",
"anything can Happen" and "having a Duo".
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import editorial  # noqa: E402
from card_polish import fix_word_handle_casing  # noqa: E402


def test_the_words_that_shipped_are_guarded_even_without_a_dictionary():
    for word in ("crosshair", "fragger", "nerf", "real", "king", "happen", "duo"):
        assert word in editorial._MANUAL_WORD_HANDLES, word


def test_casing_no_longer_turns_crosshair_into_a_player():
    out = editorial.apply_casing("what's your crosshair code. i use a bigger crosshair")
    assert "CrosshaiR" not in out and "crosshair" in out


def test_already_miscased_text_is_repaired_mid_sentence():
    text = '🎙️ Hiko 🇺🇸 on when he switches CrosshaiR styles:\n\n"people think you\'re Real and you\'re not Real"'
    fixed, changes = fix_word_handle_casing(text)
    assert "switches crosshair styles" in fixed
    assert "you're real and you're not real" in fixed
    assert len(changes) == 3


def test_sentence_starts_bylines_and_other_names_are_left_alone():
    for text in ("Real talk, that map is bad.", "🎙️ Boo 🇱🇹 on the meta:", "I think Boo is the best IGL", "Spike planted."):
        assert fix_word_handle_casing(text) == (text, []), text


def test_the_quote_and_its_paragraph_split_draft_get_identical_repairs():
    # The audit collapses whitespace and then requires the draft body to equal the quote exactly.
    import audit
    quote = "It's the best skin, Real talk. People think you're Real and you're not Real"
    draft = "It's the best skin,\n\nReal talk.\n\nPeople think you're Real and you're not Real"
    fixed_quote, _ = fix_word_handle_casing(quote)
    fixed_draft, _ = fix_word_handle_casing(draft)
    assert audit.published_quote(fixed_quote) == audit.published_quote(fixed_draft)
    assert "you're real and you're not real" in fixed_quote
