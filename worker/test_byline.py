"""The byline says the name the player is known by, not their Twitch login.

Twelve cards went out reading "🎙️ gofns on ..." when the desk has always
written FNS. The first attempt at this compared speaker_handle()'s output
against canonical_handle() of the same value — both already canonical, so the
condition was never true and nothing was rewritten. The comparison has to be
against what the DRAFT says, which is where the login actually appears.

This file used to hold its own COPY of the rewrite, which is why it passed
while production doubled Coach Mini's name: a test of a copy proves nothing
about the code that runs. It imports the real function now.
"""

from __future__ import annotations

import pytest

from enrich_cards import repair_byline_name


def rewrite_byline(draft: str, speaker: str) -> tuple[str, list[str]]:
    draft, note = repair_byline_name(draft, speaker)
    return draft, ([note] if note else [])


def test_a_twitch_login_becomes_the_known_name():
    draft, changes = rewrite_byline("🎙️ gofns on the Z-Lai incident:", "FNS")
    assert draft.startswith("🎙️ FNS on")
    assert changes == ["byline: gofns -> FNS"]


def test_a_correct_byline_is_left_alone():
    original = "🎙️ FNS 🇨🇦 on Paper Rex's problems:"
    draft, changes = rewrite_byline(original, "FNS")
    assert draft == original
    assert changes == []


def test_a_flag_after_the_name_survives_the_rewrite():
    """The flag belongs to the speaker and must not be eaten by the swap."""
    draft, _ = rewrite_byline("🎙️ sliggytv 🇬🇧 on EMEA's depth:", "Sliggy")
    assert draft.startswith("🎙️ Sliggy 🇬🇧 on")


def test_only_the_byline_is_touched():
    """A login appearing in the quote body is the speaker's own words."""
    draft, _ = rewrite_byline(
        '🎙️ gofns on chat:\n\n"Someone in chat said gofns is washed."', "FNS")
    assert draft.count("gofns") == 1, "the quoted mention must survive"
    assert draft.startswith("🎙️ FNS on")


@pytest.mark.parametrize("speaker", ["sinatraa", "thinkingmansvalo", "ardiis"])
def test_speakers_whose_login_is_their_name_are_untouched(speaker):
    original = f"🎙️ {speaker} 🇺🇸 on G2's depth:"
    draft, changes = rewrite_byline(original, speaker)
    assert draft == original
    assert changes == []


def test_case_differences_alone_do_not_trigger_a_rewrite():
    draft, changes = rewrite_byline("🎙️ Sliggy on EMEA:", "sliggy")
    assert changes == []
    assert draft == "🎙️ Sliggy on EMEA:"


# A handle with a space in it. Coach Mini was added as a source on 19
# September; on the 20th every one of his 65 cards read "🎙️ Coach Mini Mini
# 🇬🇧", failed the draft-structure audit, and took the whole deck down with
# them, because the rewrite matched the first word of the name only.

def test_a_two_word_handle_is_not_doubled():
    original = "🎙️ Coach Mini 🇬🇧 on roster flexibility in Japan tier two:"
    draft, changes = rewrite_byline(original, "Coach Mini")
    assert draft == original
    assert changes == []


def test_a_two_word_handle_without_a_flag_is_left_alone():
    original = "🎙️ Coach Mini on PRX roster pressure:"
    draft, changes = rewrite_byline(original, "Coach Mini")
    assert draft == original
    assert changes == []


def test_a_login_still_becomes_a_two_word_handle():
    draft, changes = rewrite_byline("🎙️ coachmini on PRX:", "Coach Mini")
    assert draft == "🎙️ Coach Mini on PRX:"
    assert changes == ["byline: coachmini -> Coach Mini"]


def test_a_lead_in_starting_with_on_does_not_confuse_the_parse():
    original = "🎙️ TenZ 🇨🇦 on on-site holds:"
    draft, changes = rewrite_byline(original, "TenZ")
    assert draft == original
    assert changes == []


def test_the_repaired_byline_passes_the_draft_structure_audit():
    """The check that actually gates the deck."""
    from audit import draft_structure_ok

    quote = {
        "_streamer": "coachmini",
        "leadIn": "PRX roster pressure next year",
        "sourceCredit": "Coach Mini Stream, Sep 19",
        "streamCredit": "",
        "closer": "",
    }
    draft, _ = rewrite_byline(
        '🎙️ Coach Mini 🇬🇧 on PRX roster pressure next year:\n\n'
        '"I don\'t think PRX can keep this roster next year"\n\n'
        '[Coach Mini Stream, Sep 19]', "Coach Mini")
    assert draft_structure_ok(draft, {"streamer": "coachmini"}, quote)
