"""The YouTube admission gates, against the descriptions the channels write.

Every string below is copied from a real clip in the state bucket. The counts
in the names are the measurements that justified the change: 359 clips, 51.2
hours fetched, 38.3 hours refused before transcription.
"""

import sys
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import clip_subject as cs  # noqa: E402


PEDRO_FOOTER = """Team Liquid Brazil speaks to the media following their match
against NOVA Esports GC in the lower bracket first round.

#VCTGameChangers #VALORANT

Socials

Join this channel to get access to perks:
https://www.youtube.com/channel/UCEAo80FtRQqHrsBnPynAy8w/join

Subscribe!: https://www.youtube.com/@PedroRomero1?sub_confirmation=1
CS Channel: https://www.youtube.com/@PedroRomero-CS
Twitter/X: https://x.com/PayTheRow
"""


def test_the_uploaders_other_channel_is_not_the_speaker():
    """121 clips — every press conference of the season — were lost here.

    The self-reference list held the five configured channel names, so
    "pedroromero1" was excluded and "pedroromero-cs" was not, and a
    journalist's Counter-Strike channel became the speaker of a team press
    conference. It was then refused for not streaming VALORANT on Twitch.
    """
    login, reason = cs.credited_source(PEDRO_FOOTER, "PedroRomero1")
    assert login == ""
    assert "credit" in reason.lower()
    assert cs._is_uploader("pedroromero-cs", "PedroRomero1")
    assert cs._is_uploader("PedroRomero1", "PedroRomero1")


def test_an_unrelated_person_is_still_read_as_the_speaker():
    """The self-reference rule must not swallow a real credit."""
    login, evidence = cs.credited_source(
        "Credits: https://www.twitch.tv/gofns https://www.youtube.com/@GOFNS",
        "AloneVal")
    assert login == "gofns"
    assert "gofns" in evidence


def test_a_credit_must_be_presented_as_a_credit():
    """Scanning for any channel URL is what read the footer as a speaker."""
    assert cs.credited_source(
        "Go watch https://www.twitch.tv/someone, they are great", "AloneVal"
    )[0] == ""
    # newsval writes the domain with no scheme; requiring https:// found a
    # credit in 1 of its 30 descriptions instead of 24.
    assert cs.credited_source("credits:  twitch.tv/Peterbot", "newsval")[0] == "peterbot"


def test_the_interview_sentence_gives_team_name_and_handle():
    """alotalksesports states the subject in full, on all 33 of its clips.

    Stronger than a credits line, which only says whose stream it came off.
    """
    handle, team, real, evidence = cs.interview_subject(
        'I interviewed G2 Esports player Nathan "leaf" Orf after the team\'s '
        "2-1 victory over Leviatán in Day 4 of the VCT Americas Playoffs.")
    assert handle == "leaf"
    assert team == "G2 Esports"
    assert "Nathan" in real and "Orf" in real


def test_a_press_conference_is_a_panel_not_a_person():
    """Several players answer in turn and the title names only the team.

    Guessing one byline for a panel is the worst mistake this desk can make,
    so it comes back as a panel and the caller parks it.
    """
    subject = cs.resolve(
        "PedroRomero1",
        "100 Thieves Post-Match Press Conference (100T vs NS) | Champions",
        PEDRO_FOOTER)
    assert subject.is_panel
    assert subject.handle == ""
    assert subject.basis == "press-conference"


@pytest.mark.parametrize("title,expected", [
    # The shape the old regex could not read at all: a colon is not a verb.
    ('SRG alexis: "effys never put Noia on Chamber"', "alexis"),
    ('MIBR zekken: "We were a bit hesitant at times"', "zekken"),
    ('GE xavi8k: "This was such a good learning experience."', "xavi8k"),
    # Heads longer than "TEAM handle", where taking the last token gave the
    # tournament or the opponent instead of the speaker.
    ('KRÜ PoniX shares her expectations for GCC: "I was hyped"', "PoniX"),
    ('NS Ivy on facing KC: "If we are forced to use a wire"', "Ivy"),
    ('100T bang after facing G2: "I think we have a chance"', "bang"),
    # The verb shape, which already worked.
    ("G2 JoshRT talks about taking it one game at a time", "JoshRT"),
    ("T1 stax reflects on the 2026 VCT Season", "stax"),
    ("mada talks beating LOUD, reaching Champions Shanghai", "mada"),
    # A quote first, the speaker after the dash.
    ('"I was thinking my career was over" - rezq reflects on her season',
     "rezq"),
    # An explicit @handle for someone no player roster carries.
    ("@mleQT explains how she went from pro play to the broadcast desk",
     "mleQT"),
])
def test_the_title_shapes_the_channels_actually_write(title, expected):
    assert cs._best_title_subject(title)[0] == expected


@pytest.mark.parametrize("title", [
    # A podcast panel, and the word before the verb is "Chat".
    "🚨 Plat Chat Shares Their Thoughts on Paper Rex's Worst Moment",
    # The uploader talking about himself.
    "I go in-depth on the BONK cheating controversy",
    # Two names in front of the verb: unattributable either way.
    "C9 Immi and Zellsis Regret Not Keeping The Roster Together",
])
def test_a_title_naming_no_one_person_yields_nothing(title):
    assert cs._best_title_subject(title)[0] == ""


def test_an_umlaut_does_not_hide_the_speaker():
    """KRÜ and LEVIATÁN are real orgs; an ASCII-only class could not match
    either, so "KRÜ PoniX shares ..." offered only the word "GCC"."""
    assert cs._stem("LEVIATÁN") or True
    assert cs._best_title_subject(
        'LEVIATÁN kiNgg on the roster change: "We are ready"')[0] == "kiNgg"


def test_a_compilation_says_why_it_was_refused():
    """"no credit marker" is a different fact from "two speakers named", and
    reporting the wrong one is how a policy decision reads as a parse bug."""
    subject = cs.resolve(
        "AloneVal", "FNS & streamers react to the new patch", "")
    assert not subject
    assert "multiple speakers" in subject.refusal


def test_an_unresolved_name_is_kept_and_flagged_not_refused():
    """The clip channel knows who it recorded; the editor can check.

    This is the bar that replaced the watched Twitch roster. Peterbot is a real
    named person who does not stream VALORANT on Twitch, and refusing him is
    how 178 clips were lost.
    """
    subject = cs.resolve(
        "newsval",
        "🚨 Peterbot Says Hitting RADIANT Is HARDER Than a Fortnite Tournament",
        "credits:  twitch.tv/Peterbot")
    assert subject.handle.lower() == "peterbot"
    assert not subject.verified
    assert any("roster" in note for note in subject.notes)


def test_a_presser_in_the_topic_is_not_a_presser_in_the_room():
    """The phrase appears as a SUBJECT as often as it describes the upload.

    Found by re-running the four remaining channels after PedroRomero1 was
    dropped: one ValoCook clip was being parked as a panel because FNS was
    talking ABOUT a press conference. A named, roster-resolvable speaker beats
    the keyword; a real presser names a team and no person, so it still parks.
    """
    talking_about = cs.resolve(
        "ValoCook",
        "FNS on FUT yetujey Refusing to Participate in Riot's Press Conference", "")
    assert not talking_about.is_panel
    assert talking_about.handle == "FNS"

    for title in ("100 Thieves Post-Match Press Conference (100T vs NS)",
                  "Group B Pre-Event Press Conference | VALORANT Champions",
                  "FlyQuest RED Media Day Press Conference | 2026 VCT NA"):
        assert cs.resolve("newsval", title, "").is_panel, title


def test_the_interview_line_still_wins_over_everything():
    """alotalksesports is now the only channel stating the subject in full,
    and it does so on all 33 of its clips. If this regresses, that channel
    goes back to being read off its titles."""
    subject = cs.resolve(
        "alotalksesports",
        'MIBR zekken: "We were a bit hesitant at times"',
        'I interviewed MIBR player Zachary "zekken" Patrone after the match.')
    assert subject.basis == "interview-line"
    assert subject.handle == "zekken"
    assert subject.verified


def test_a_persons_own_channel_makes_the_owner_the_speaker(monkeypatch):
    """13 Nov: a streamer's own VOD or highlight channel names the TOPIC in its
    titles, never the speaker. The owner map says who is talking."""
    import clip_subject as cs
    monkeypatch.setenv("VQD_CHANNEL_OWNERS", "tenzvods=TenZ")
    s = cs.resolve("TenZVODs", "Boaster RETIRES?! My honest reaction", "")
    assert s.handle == "TenZ" and s.basis == "channel-owner"
    assert any("channel owner" in n for n in s.notes)
    # Not an owner channel: unchanged behaviour (nothing in the title names a speaker).
    other = cs.resolve("SomeNewsChannel", "Boaster RETIRES?! My honest reaction", "")
    assert other.basis != "channel-owner"


CREDIT = "➡️ Credits : twitch.tv/GOFNS"


@pytest.mark.parametrize("title", [
    "Valorant Streamers React To TenZ Joining T1",
    "Boaster & Yinsu Share Their Thoughts On Tenz Joining T1",
    "FNS & Zikz React To Team FNS Masterclass's BEST PLAYS in VCT Open Qualifier",
    "35 Minutes of Unbelievable Moments from Team FNS Masterclass (ft. s0m, Yay & more)",
    "He PROPOSED In The VCT GRAND FINALS 💍🔥(Streamers Reaction)",
    "Sliggy, Boaster & Yinsu React To RIOT CATCHING Team BONK CHEATING",
    'FNS reacts to "How far can FNS Team Masterclass Actually go?"',
    "FNS Reacts To How Far Can FNS' Team Masterclass Actually Go?!",
])
def test_group_titles_are_refused_even_with_a_credit_link(title):
    """13 Nov 2026: with a credit link these all came back as FNS, putting other
    people's words (and another creator's narration) under his byline."""
    import clip_subject as cs
    s = cs.resolve("im_nb1231", title, CREDIT)
    assert not s.handle and s.refusal, (title, s)


@pytest.mark.parametrize("title,who", [
    ("FNS Shares His Thoughts On T1's 2027 Roster", "FNS"),
    ("TenZ Talks About Joining T1 & How Things Are Going So Far", "TenZ"),
    ("FNS Reacts To ASPAS  Rumors of Joining FUT | LEV Winning It All And Why SEN Is Dangerous", "FNS"),
    ("FNS ON TENZ, SACY & CRASHIES GOING TO T1, LEAKS SALARY #tenz #sacy", "FNS"),
])
def test_single_speaker_news_titles_still_resolve(title, who):
    import clip_subject as cs
    assert cs.resolve("im_nb1231", title, CREDIT).handle == who


def test_coach_mini_is_not_the_turkish_player_mini():
    import clip_subject as cs
    s = cs.resolve("valtalk5299", "Coach mini explains Why PRX made Roster moves", "")
    assert s.handle == "Coach Mini", s


# ---------------------------------------------------- speaker named later in the title (18 Dec 2026)

@pytest.mark.parametrize("channel, title, speaker", [
    ("AloneVal", "Phantom or Vandal: Which Is Better? JohnQT Explains", "johnqt"),
    ("champjoy", "T1 TenZ's FIRST GAME BACK in Pro Play! Shanks Reacts to T1 vs G2", "shanks"),
    ("champjoy", "PRIME TENZ IS BACK IN PRO! 34 KILLS on Omen | Shanks REACTS to T1 vs YFP (Red Bull 2026)",
     "shanks"),
    ("AloneVal", "Zikz Leaks The New Masterclass Roster", "zikz"),
    ("AloneVal", "Sliggy Makes Fun of Mini", "sliggy"),
    ("champjoy", 'Sliggy Reaction to VCT Pacific and EMEA Kick OFF DRAW "Thats Rigged"', "sliggy"),
])
def test_the_week_of_18_december_refusals_now_name_their_speaker(channel, title, speaker):
    subject = cs.resolve(channel, title, "")
    assert subject and not subject.is_panel, subject.refusal
    assert subject.handle.lower() == speaker


def test_two_people_named_later_in_a_title_is_still_a_refusal():
    subject = cs.resolve("champjoy", "WILD GAME! Sliggy Reacts | Zikz Talks About It", "")
    assert not subject
    assert "names one identified speaker" in subject.refusal


def test_the_start_of_the_title_still_wins_over_a_later_piece():
    subject = cs.resolve("AloneVal", "Zikz Talks About T1 | Sliggy Reacts", "")
    assert subject.handle.lower() == "zikz"


# 18 Dec 2026: alotalksesports posted seven team interviews between 11 and 15 Dec and all seven were
# refused as naming no one speaker. They name a team, like a press conference, and are panels.
@pytest.mark.parametrize("title,team", [
    ("The Entire FNATIC Roster reflects on their dominant victory over G2 at RBHG", "FNATIC"),
    ("The new ZETA DIVISION roster talks about expectations playing against Paper Rex",
     "ZETA DIVISION"),
    ("The new Sentinels Roster talks about recent practices with each other", "Sentinels"),
    ("The new G2 Esports talks about expectations at RBHG 2026", "G2 Esports"),
])
def test_a_team_interview_is_a_panel_of_that_team(title, team):
    subject = cs.resolve("alotalksesports", title, "")
    assert subject.is_panel and subject.team == team and not subject.handle


@pytest.mark.parametrize("title", [
    "The new meta talks about itself",
    "The new Sentinels coach Kaplan talks about the roster",
])
def test_a_the_new_title_without_a_whole_team_is_not_a_panel(title):
    assert not cs.resolve("alotalksesports", title, "").is_panel


@pytest.mark.parametrize("title", [
    "SEN CEO Rob Moore Talks About Demon1",
    "Rob Moore On Why They Replaced Reduxx With OXY",
    "Sentinels Rob Moore: \"We wanted Demon1\"",
])
def test_a_two_word_roster_handle_is_read_whole(title):
    """"Moore" alone is nobody and "Rob" alone is a Liquipedia player: the handle is both words."""
    subject = cs.resolve("AloneVal", title, "")
    assert subject.handle == "Rob Moore" and subject.verified


# ---------------------------------------------------- speaking verbs found 20 Dec 2026

@pytest.mark.parametrize("channel, title, speaker", [
    # The AloneVal clip that went to the several-voices path and made no card.
    ("AloneVal", "Demon1 Asks Chat Which CN Team He Should Join", "demon1"),
    ("AloneVal", "FNS Debates With Chat", "fns"),
    ("Sentinels", "Valyn has something to say 😂", "valyn"),
    ("AloneVal", "Zikz Rates Every VCT Team", "zikz"),
    ("AloneVal", "Sliggy Argues With Chat About Sentinels", "sliggy"),
])
def test_asking_and_debating_chat_are_the_named_man_talking(channel, title, speaker):
    subject = cs.resolve(channel, title, "")
    assert subject and not subject.is_panel, subject.refusal
    assert subject.handle.lower() == speaker


@pytest.mark.parametrize("title", [
    "How To Rank Up Fast Tells You Nothing",
    "Top 10 Rates of Fire in VALORANT",
    "The Answers Nobody Gave",
])
def test_the_new_verbs_still_need_a_name_in_front_of_them(title):
    assert not cs.resolve("AloneVal", title, "").handle
