"""A Twitch login is not a person's name.

Three johnqt cards shipped reading "🎙️ johnqtcs on Neon being overpowered" —
no flag, and a byline naming a CHANNEL rather than a person. The editor's own
published card reads:

    🎙️ JohnQT 🇲🇦 on NRG 🇺🇸 and Nongshim 🇰🇷's chances at Champions:

The roster had johnqt with a verified 🇲🇦 the whole time, and the alias table
knew johnqtcs -> johnqt. Nothing joined them up: restore_speaker_flag() looked
the speaker up directly, missed, and returned the draft untouched. The card
then failed the "is this person in the roster?" check and collected a VERIFY
note complaining that johnqtcs is not a real handle — which was true, and
useless.

Two rules, both from the published cards:
  * resolve the login to the person before deciding there is no flag
  * write the person's name in the byline, not the channel it came from
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from card_polish import restore_speaker_flag  # noqa: E402


def test_the_real_johnqt_byline_matches_the_published_card():
    """The exact failure, against the editor's own output."""
    out, note = restore_speaker_flag(
        "🎙️ johnqtcs on Neon being overpowered in the current meta:",
        "johnqtcs")
    assert out.startswith("🎙️ JohnQT 🇲🇦 on ")
    assert "johnqtcs" not in out
    assert note


def test_tenz_flagless_byline_restoration():
    tenz, tenz_note = restore_speaker_flag(
        "🎙️ tenz on life after competition:", "tenz")

    assert tenz.startswith("🎙️ TenZ 🇨🇦 on ")
    assert tenz_note


def test_a_login_resolves_for_every_streamer_with_an_alias():
    """gofns -> FNS, tck10 -> TcK: the same class of bug for each."""
    out, _ = restore_speaker_flag("🎙️ FNS on who wins Champions 🏆:", "gofns")
    assert "🇨🇦" in out

    out, _ = restore_speaker_flag("🎙️ tck10 on LOUD:", "tck10")
    assert out.startswith("🎙️ TcK 🇧🇷 on ")


def test_an_already_flagged_byline_is_left_alone():
    """Polish must be idempotent — it runs over decks more than once."""
    original = "🎙️ FNS 🇨🇦 on who wins Champions 🏆:"
    out, note = restore_speaker_flag(original, "gofns")
    assert out == original
    assert note == ""


def test_running_polish_twice_changes_nothing_the_second_time():
    draft = "🎙️ johnqtcs on Neon being overpowered:"
    once, _ = restore_speaker_flag(draft, "johnqtcs")
    twice, note = restore_speaker_flag(once, "johnqtcs")
    assert once == twice
    assert note == ""


def test_an_unknown_speaker_gets_no_flag_and_no_rename():
    """The no-guessing rule is not relaxed by alias resolution."""
    draft = "🎙️ someone on something:"
    out, note = restore_speaker_flag(draft, "nobodyknowsthisperson")
    assert out == draft
    assert note == ""


def test_a_person_without_a_verified_flag_keeps_none():
    """Resolving the login must not smuggle in an unverified flag."""
    import editorial

    people = editorial.load_roster().get("players", [])
    unverified = next((p for p in people
                       if p.get("flag") and not p.get("flag_verified")), None)
    if unverified is None:
        pytest.skip("no unverified-flag player in the roster to test with")

    handle = unverified["handle"]
    draft = f"🎙️ {handle} on something:"
    out, _ = restore_speaker_flag(draft, handle)
    assert out == draft


def test_the_body_of_the_card_is_never_touched():
    draft = ("🎙️ johnqtcs on Neon:\n"
             "\n"
             '"Most broken agent ever."\n'
             "\n"
             "[johnqt Stream, Sep 2]")
    out, _ = restore_speaker_flag(draft, "johnqtcs")
    assert '"Most broken agent ever."' in out
    assert "[johnqt Stream, Sep 2]" in out


def test_the_composer_resolves_a_login_at_source():
    """card_polish repairs after the fact; the composer should not need it.

    The same alias gap existed in compose_card(), which is why the enriched
    cards still carried "'johnqtcs' is not in roster.json" as a VERIFY note
    even after the byline had been corrected downstream.
    """
    import editorial

    card = editorial.compose_card(
        speaker="johnqtcs",
        lead_in="on Neon being overpowered in the current meta",
        quote="Most broken agent ever.",
        speaker_confident=True,
    )
    assert card.text.startswith("🎙️ JohnQT 🇲🇦 on ")
    assert card.speaker == "JohnQT"
    assert not any("johnqtcs" in note for note in card.verify), \
        "the composer still complains about a login it can resolve"


def test_display_casing_lives_in_one_place():
    """Two copies of the same table drift. It is defined in editorial."""
    import editorial
    import card_polish

    assert hasattr(editorial, "DISPLAY_CASING")
    assert not hasattr(card_polish, "_DISPLAY_CASING")
    assert editorial.display_handle("johnqt") == "JohnQT"
    assert editorial.display_handle("FNS") == "FNS"
