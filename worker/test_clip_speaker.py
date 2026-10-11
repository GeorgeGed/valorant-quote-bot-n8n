"""Reading the speaker off a clip title.

Clip channels name the speaker in the title — "FNS On MIBR Getting Eliminated
By LOUD", "LEV spike: 'If there is one thing...'". The pipeline had no way to
use that, so running a clip with --streamer youtube produced ten cards bylined

    🎙️ youtube on the value of watching lower-tier playoff games:
    ...
    [youtube Stream, Aug 30]

which was patched by hand once. This is that mapping in code.

The bar is deliberately conservative. An unattributed card is an editor's
five-second fix; a confidently WRONG byline puts words in someone's mouth,
which is the failure that cost five cards in the Aug 30 deck. So a title that
does not clearly name a speaker returns "" and the run warns.

Every fixture below is a real title from the Aug 31 clip run.
"""

from __future__ import annotations

import pytest

from clip_speaker import credit_kind, speaker_from_title


@pytest.mark.parametrize("title,expected", [
    ("FNS On Shanks and s0m Gambling In Las Vegas", "FNS"),
    ("FNS Gives Tips For Aspiring Pro Players", "FNS"),
    ("FNS On MIBR Getting Eliminated By LOUD", "FNS"),
    ("FNS Makes Excuses For Missing Most VCT Matches", "FNS"),
    ("FNS Explains Why Karmine Corp Could Struggle at VCT Champions", "FNS"),
    ("FNS Talks About Top Contendors For VCT Champions Shanghai", "FNS"),
    # Verbs added after a real title went unattributed.
    ("t3xture Gets Real About How HARD This Year Has Been", "t3xture"),
    ("Zellsis Reveals the MOST Sought-After Players", "Zellsis"),
    ("Zellsis Shares His Thoughts on Sentinels' Future", "Zellsis"),
    ("aspas Opens Up About Leaving LEV", "aspas"),
    ("TenZ Ranks Every Duelist", "TenZ"),
    ("FNS Doubles Down On His MIBR Take", "FNS"),
])
def test_clip_titles_name_the_streamer(title, expected):
    assert speaker_from_title(title) == expected


@pytest.mark.parametrize("title,expected", [
    ('LEV spike: "If there is one thing that we can take from today"', "spike"),
    ("G2 jawgemo talks about qualifying to the VCTA Playoffs", "jawgemo"),
    ("KRÜ Dante talks about the team's focus for the Play-Ins", "Dante"),
])
def test_interview_titles_name_the_player_not_the_team(title, expected):
    """"LEV spike" is spike of LEV — the team is context, not the speaker."""
    assert speaker_from_title(title) == expected


@pytest.mark.parametrize("title,expected", [
    ("valyn speaks on returning to São Paulo for Americas Stage 2", "valyn"),
    ("Romanilly explains how LOUD eliminated MIBR", "Romanilly"),
    ("Darker speaks out on LOUD's close match vs NRG", "Darker"),
])
def test_plain_titles_name_the_speaker_first(title, expected):
    assert speaker_from_title(title) == expected


@pytest.mark.parametrize("title", [
    "The N4RRATE redemption arc is finally complete",
    "How the VCT format actually works",
    "Every Champions winner ranked",
    "VCT Americas Stage 2 highlights",
    "What Gets Lost In Translation",
    "",
    "   ",
])
def test_a_title_that_names_nobody_returns_nothing(title):
    """A guess here becomes a false byline.

    "The N4RRATE redemption arc" must not make "The" the speaker — that is how
    a card ends up quoting someone who never spoke.
    """
    assert speaker_from_title(title) == ""


def test_leading_emoji_does_not_hide_the_speaker():
    """Clip channels open titles with 🚨 constantly."""
    assert speaker_from_title("🚨 FNS LOSES IT After a BUG Screws Over PRX") == "FNS"


def test_none_is_safe():
    assert speaker_from_title(None) == ""


def test_an_interview_credits_the_interviewer():
    assert credit_kind("interviews") == "interview"


def test_a_clip_channel_credits_the_stream():
    """The clipper took it from the stream, so the stream gets the credit."""
    assert credit_kind("clips") == "Stream"
    assert credit_kind("news") == "Stream"
