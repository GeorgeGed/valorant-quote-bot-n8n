#!/usr/bin/env python3
"""Who is talking in a curated clip, and what the desk is going by.

THE DEFECT THIS WAS WRITTEN FOR. Measured 9 November against the 359 clips in
the state bucket: 51.2 hours of YouTube audio fetched, 12.8 hours transcribed.
38.3 hours — three quarters of everything the Mac downloaded — were refused
before a transcriber ever saw them, and the refusals were not spread evenly:

    channel           clips  hours  processed  skipped   skipped hours
    PedroRomero1        151   34.5         13      138            32.0
    alotalksesports      33    5.1          3       30             4.6
    ValoCook             62    6.2         56        5             0.5
    AloneVal             83    4.4         68       15             0.5
    newsval              30    1.0         11       19             0.7

The two channels that publish sit-down interviews and post-match press
conferences lost 90% of their material. The three that re-cut Twitch clips
lost almost none. Nothing about quote SELECTION explains that — per word
transcribed, clips produce 1.81 cards per thousand words against a Twitch
VOD's 0.35. The selection stage was never the problem. Admission was.

Two causes, both in how the speaker was resolved:

1. THE UPLOADER WAS READ AS THE SPEAKER. `speaker_from_description` scanned
   the whole description for the first twitch.tv or youtube.com/@ link. Pedro
   Romero's descriptions end with a block of his own links, including
   "CS Channel: https://www.youtube.com/@PedroRomero-CS". The self-reference
   list held the five channel names, so "pedroromero1" was excluded and
   "pedroromero-cs" was not. 121 clips — every press conference of the season,
   Champions Shanghai, VCT Americas, Game Changers — were attributed to a
   journalist's Counter-Strike channel and then refused because that channel
   does not stream VALORANT on Twitch.

   So a credit is now only read where the description PRESENTS one: next to a
   credits, source or original-creator marker. That is what the three clip
   channels write ("Credits: https://www.twitch.tv/gofns", "credits:
   twitch.tv/Peterbot") and what the interview channels never write. Measured:
   111 of 359 descriptions carry a marked credit, 0 of them on PedroRomero1.

2. THE WATCHED TWITCH ROSTER WAS USED AS AN ADMISSION GATE. `watched_logins`
   answers "whose Twitch streams does the desk poll" — a bandwidth decision
   about eighteen channels. Applied to a YouTube interview it threw away every
   named professional who is not one of those eighteen: zekken, Sideshow,
   ohnePixel, stax, jawgemo, Avez, alexis, artzin, melya, JoshRT, dodonut.
   The code already knew this was wrong and had fixed it for guests only —
   "they were being thrown away because they are not themselves watched
   streamers" — while the host path kept the gate. On an interview channel
   every speaker is a guest; the channel is the host.

WHAT REPLACES IT. The bar is identity, not bandwidth: the speaker must resolve
to a real person on the roster, which is the same bar a guest already passed.
The watched roster stays where it belongs, as a PRIORITY signal for spending a
bounded budget, which is what `clip_channels.candidate_priority` already uses
it for.

WHAT HAPPENED TO THE CHANNEL. George dropped PedroRomero1 on 9 November 2026,
the same day this was written. The table and the worked example above are kept
deliberately: they are the evidence for every rule in this module, and all of
them still earn their place on the four channels that remain. The marked-credit
rule guards any uploader's footer, not only his; the interview-sentence parser
reads all 33 alotalksesports clips; and the press-conference lane stays because
it is a refusal, not a feature — the day newsval or AloneVal posts a presser,
the alternative is a panel attributed to one byline.

WHAT IS NOT RELAXED. Nothing about attribution. Each rule below records the
exact text it read, and a subject that does not resolve to a roster person is
returned unverified so the caller can flag the card rather than publish a
byline on a guess. The desk's own words on this: putting words in someone's
mouth is the worst failure it has.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


# ---------------------------------------------------------------- credits ----
# A credit is only a credit where the description says so. Bare domains are
# allowed because newsval writes "credits:  twitch.tv/Peterbot" with no scheme,
# and requiring https:// found 1 of its 30 descriptions instead of 24.
_CREDIT_MARKED = re.compile(
    r"(?:credits?|source|original\s+creator|clip(?:ped)?\s+from|vod)"
    r"\s*[:\-]?[^\n]{0,90}?"
    r"(?:https?://)?(?:www\.)?"
    r"(?:twitch\.tv/|youtube\.com/@|kick\.com/)"
    r"([A-Za-z0-9_\-]+)",
    re.I,
)
# A credit pointing at a platform this desk cannot read is a different answer
# from no credit at all, and saying so stopped a Portuguese Sacy clip being
# reported as a parse failure.
_CREDIT_UNREADABLE = re.compile(
    r"(?:credits?|source|original\s+creator)\s*[:\-]?\s*"
    r"((?:https?://)?(?:www\.)?(?:kick\.com|sooplive\.com|bilibili|douyu|huya)"
    r"[^\s]*|@[A-Za-z0-9_\-]+)",
    re.I,
)

# ------------------------------------------------------------- interviews ----
# alotalksesports opens with the subject stated in full:
#
#     I interviewed G2 Esports player Nathan "leaf" Orf after the team's 2-1
#     I spoke with NRG's Adam "mada" Pampuch shortly after facing LOUD
#
# Team, real name and handle in one sentence, with the handle in quotes, which
# is the standard way esports writes a name. All three are checkable against
# the roster, so this is the strongest speaker signal in the whole dataset —
# stronger than a credits line, which only says whose stream it came off.
# Measured: present in 33 of 33 alotalksesports descriptions, and in 16 on
# PedroRomero1 before that channel was dropped.
_INTERVIEW = re.compile(
    r"\bI\s+(?:"
    r"interviewed|spoke\s+(?:with|to)|sat\s+down\s+with|"
    r"talked\s+(?:with|to)|caught\s+up\s+with|"
    # "I had a chance to talk to Georgio \"keiko\" Sanassy of NRG" is the
    # commonest opener on PedroRomero1 and the first pattern missed it, so a
    # sentence carrying the real name, the handle and the team all three fell
    # through to the title.
    r"had\s+(?:a\s+(?:chance|chat|word|moment)\s+)?to\s+(?:talk|speak)\s+(?:with|to)|"
    r"had\s+a\s+(?:chat|word)\s+with|"
    r"got\s+to\s+(?:talk|speak)\s+(?:with|to)"
    r")\s+([^\n.]{3,160})",
    re.I,
)
# The quoted handle inside that sentence. Straight and curly quotes both.
_QUOTED_HANDLE = re.compile(r"[\"“‘']([\w\.\-]{2,20})[\"”’']")

# ----------------------------------------------------------------- titles ----
# Press conferences name a TEAM, never one person, and several players answer
# in turn. They are identified here and attributed elsewhere; guessing one
# speaker for a whole panel is the error this desk refuses to make.
_PRESSER = re.compile(
    r"\b(?:post-?match|pre-?event|pre-?match|media\s+day|press)\s*"
    r"(?:press\s*)?conference\b|\bpress\s*conference\b",
    re.I,
)

# "SRG alexis: \"Everyone was so locked in\"", "MIBR zekken: \"We were a bit
# hesitant\"", "GE xavi8k: \"This was such a good learning experience\"".
# A colon is not a speaking verb, which is why the old title regex — which
# required one — could not read any of them.
_TITLE_COLON = re.compile(
    r"^\s*(?:🚨\s*)?(?P<head>[^:\n]{2,60}?)\s*:\s*[\"“‘]", re.U)

# "\"I was thinking my career was over\" - rezq reflects on her season"
_TITLE_TRAILING = re.compile(
    r"[\"”’]\s*[-–—]\s*(?P<head>[@\w\.\-]{2,30})"
    r"(?:\s+[a-z]|\s*$)")

# The speaking verbs, kept from clip_channels and extended with the ones the
# interview channels actually use.
_VERB = (r"(?:on\b|talks?\b|talking\b|explains?\b|shares?\b|reveals?\b|"
         r"thinks?\b|says?\b|speaks?\b|praises?\b|admits?\b|gets?\b|"
         r"gives?\b|becomes?\b|breaks?\b|reacts?\b|calls?\b|names?\b|"
         r"picks?\b|wants?\b|regrets?\b|discuss\w*\b|reflects?\b|"
         r"describes?\b|addresses\b|responds?\b|ranks?\b|predicts?\b|"
         r"advice\b|plans?\b|before\b|opens?\s+up\b|"
         r"goes\s+in-?depth\b|takes?\s+(?:a\s+)?look\b|loses?\s+it\b|"
         # Verbs of SPEAKING only. A verb of doing — "TENZ IS OFFICIALLY BACK",
         # "So canezerra has joined Sentinels..." — is a channel narrating news
         # ABOUT someone, and reading the subject as the speaker there would
         # publish the uploader's words under a player's byline. Those stay
         # refused, which is why this list grows one speaking verb at a time.
         r"mentions?\b|claims?\b|confirms?\b|denies\b|jokes?\b|"
         r"clarifies\b|hints?\b|teases?\b|defends?\b|warns?\b|"
         r"doubles?\s+down\b|weighs?\s+in\b|questions?\b|"
         r"predictions?\b|message\b|thoughts\b|"
         # 18 Dec 2026, from that week's refusals: "Zikz Leaks The New Masterclass Roster",
         # "Sliggy Makes Fun of Mini", "Sliggy Reaction to VCT Pacific and EMEA Kick OFF DRAW".
         # Each is the named man talking on his own stream.
         r"leaks?\b|makes?\s+fun\s+of\b|reactions?\s+to\b|"
         # 20 Dec 2026: "Demon1 Asks Chat Which CN Team He Should Join" (AloneVal) was read as
         # naming nobody and went to the several-voices path, which made no card. Asking chat,
         # debating chat, rating teams, roasting chat: each is the named man talking.
         r"asks?\b|debates?\b|argues?\b|answers?\b|tells?\b|rants?\b|"
         r"roasts?\b|rates?\b|recalls?\b|compares?\b|has\s+something\s+to\s+say\b)")
# The name is the token immediately before the verb, not whatever word happens
# to sit there. A lazy ".{1,100}?" head read "ohnePixel Gives His Honest
# Opinion on the NEW Champions Bundle" as a speaker called "Opinion", because
# "on" is one of the verbs and the head swallowed everything up to it. So the
# head is one optional team, any number of role words, and exactly one name.
_TITLE_VERB = re.compile(
    r"^\s*(?:🚨\s*)?(?P<head>(?:[\w\.\-]+\s+){0,3}?"
    r"[@\w\.\-]{2,24})\s+" + _VERB, re.I)

# THE SPEAKER IS NOT ALWAYS THE FIRST NAME IN THE TITLE.
#
# 18 Dec 2026: "Phantom or Vandal: Which Is Better? JohnQT Explains", "T1 TenZ's FIRST GAME BACK in
# Pro Play! Shanks Reacts to T1 vs G2" and "PRIME TENZ IS BACK IN PRO! 34 KILLS on Omen | Shanks
# REACTS to T1 vs YFP" were refused as naming nobody, because the verb rule only reads from the start
# of the title. Each later piece of the title is read the same way, after the start has had its turn,
# and two different people found that way is a refusal, not a choice.
_SEGMENT = re.compile(r"\s*(?:[|!?:]+|\s[-\u2013\u2014]\s)\s*")

# A compilation names more than one voice and cannot be attributed to one.
#
# 13 Nov 2026: this ran BEFORE the credit link, but only caught "& streamers".
# With "Credits: twitch.tv/gofns" in the description, every group upload on the
# clip channels resolved to the credited streamer: "Valorant Streamers React To
# TenZ Joining T1", "Boaster & Yinsu Share Their Thoughts...", "FNS & Zikz
# React...", "35 Minutes of ... (ft. s0m, Yay)" and "(Streamers Reaction)" all
# came back as FNS. Each shape below is one of those titles.
_MULTI = re.compile(
    r"(?:&|\band\b)\s+streamers?\b"
    r"|\bstreamers?\s+(?:react|reacts|reacting|reaction|reactions|shocked)\b"
    r"|\(\s*streamers?\s+reactions?\s*\)"
    r"|\bft\.?\s|\bfeat\.?\s|\bfeaturing\b"
    r"|\b\d+\s+minutes?\s+of\b"
    r"|^\W*[\w.'\u2019-]+(?:\s*,\s*[\w.'\u2019-]+)*\s*(?:&|\band\b|\bx\b)\s*[\w.'\u2019-]+\s+"
    r"(?:react|reacts|reacting|share|shares|speak|speaks|talk|talks|discuss|discusses|on|reaction)\b",
    re.I)

# A streamer reacting to ANOTHER creator's video plays that creator's voice
# for long stretches: "FNS reacts to \"How far can FNS Team Masterclass
# Actually go?\"" is Thinking Man's Valorant narrating with FNS pausing it.
# A quoted video title, or a question for a title, is the tell.
_REACTS_TO_VIDEO = re.compile(r"\breacts?\s+to\s+(?:[\"\u201c].+[\"\u201d]|[^|]*\?)", re.I)

# Role words that sit in front of a name and are not the name.
_ROLE = re.compile(
    r"^(?:coach|head\s+coach|assistant\s+coach|igl|analyst|caster|"
    r"manager|pro|player|former|ex|retired|streamer|ceo|owner|co-owner|president|gm)$", re.I)


@dataclass
class Subject:
    """Who the desk believes is talking, and the text it read to decide."""

    handle: str = ""
    # The PLATFORM login, when the clip names one, kept separate from the
    # roster handle. pipeline.py looks a stream up by twitchLogin, so handing
    # it "FNS" where it expects "gofns" loses the stream's metadata; the card's
    # byline is repaired to the roster spelling later, by repair_byline_name.
    login: str = ""
    basis: str = ""
    evidence: str = ""
    team: str = ""
    host: str = ""
    verified: bool = False
    is_panel: bool = False
    refusal: str = ""
    notes: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.handle) or self.is_panel


# Channels that report ON players rather than being one. A credit link to any
# of these names the reporter, not the speaker, and the uploader rule alone
# stops covering them the moment the channel leaves CHANNELS: newsval credits
# "@PedroRomero1" on its own clips, so dropping Pedro Romero as a SOURCE would
# have turned him into a plausible SPEAKER on somebody else's upload.
_NEVER_A_SPEAKER = {"pedroromero", "paytherow"}


def uploader_handles(channel: str, channels: list[str] | None = None) -> set[str]:
    """Every handle that means "the person who uploaded this".

    The configured channel names, plus the variants a creator who runs more
    than one channel uses. Pedro Romero's VALORANT channel is @PedroRomero1
    and his Counter-Strike channel is @PedroRomero-CS; only the first was
    excluded, and the second was read as the speaker in 121 press conferences.

    The stem comparison is deliberately narrow: punctuation is dropped and a
    platform or ordinal suffix is dropped, nothing else. "pedroromero-cs" and
    "pedroromero1" both reduce to "pedroromero". It will not merge two people
    whose names merely resemble each other, because it never crosses a word.
    """
    from clip_channels import CHANNELS

    # A source with an owner is that pro's own channel: his name means the speaker, not the
    # person who uploaded someone else's clip. Without this, adding TenZ's channel as a source
    # (19 Dec 2026) refused every clipper's "TenZ on ..." and every credit to twitch.tv/tenz.
    names = [name for name in (channels if channels is not None else CHANNELS)
             if not channel_owner(name)]
    if channel:
        names.append(channel)
    out: set[str] = set()
    for name in names:
        lowered = (name or "").strip().lower()
        if not lowered:
            continue
        out.add(lowered)
        out.add(_stem(lowered))
    out |= _NEVER_A_SPEAKER
    out.discard("")
    return out


_SUFFIX = re.compile(r"(?:-?(?:cs|cs2|csgo|vlr|val|valorant|lol|tv|clips?|"
                     r"shorts?|second|2nd|main|official|yt|esports)|\d+)$")


def _stem(handle: str) -> str:
    """A handle reduced to its name, for comparing one creator's channels."""
    bare = re.sub(r"[^a-z0-9]+", "", (handle or "").lower())
    previous = None
    while previous != bare:
        previous = bare
        bare = _SUFFIX.sub("", bare)
    return bare


def _is_uploader(handle: str, channel: str,
                 channels: list[str] | None = None) -> bool:
    own = uploader_handles(channel, channels)
    lowered = (handle or "").strip().lower()
    return bool(lowered) and (lowered in own or _stem(lowered) in own)


def credited_source(description: str, channel: str,
                    channels: list[str] | None = None) -> tuple[str, str]:
    """(login, evidence) from a MARKED credit, or ('', reason).

    Only a link the description presents as a credit counts. Scanning the
    whole description for any channel URL is what read a journalist's own
    Counter-Strike channel as the speaker of a team press conference.
    """
    text = description or ""
    for match in _CREDIT_MARKED.finditer(text):
        login = match.group(1).lower()
        if _is_uploader(login, channel, channels):
            continue
        return login, " ".join(match.group(0).split())[:120]
    unreadable = _CREDIT_UNREADABLE.search(text)
    if unreadable:
        return "", (f"credited to {unreadable.group(1)[:40]} — "
                    f"not a source we read")
    return "", "no credit marker naming a source channel"


def interview_subject(description: str) -> tuple[str, str, str, str]:
    """(handle, team, real_name, evidence) from an "I interviewed ..." line.

    The handle is the quoted nickname, which is how esports writes a name:
    Nathan "leaf" Orf. Team and real name come back too so the caller can
    cross-check all three against the roster instead of trusting one.
    """
    match = _INTERVIEW.search(description or "")
    if not match:
        return "", "", "", ""
    clause = " ".join(match.group(1).split())
    quoted = _QUOTED_HANDLE.search(clause)
    if not quoted:
        return "", "", "", ""
    handle = quoted.group(1)
    before = clause[: quoted.start()]
    team = _leading_team(before)
    real = re.sub(r"\s+", " ", before[len(team):] if team else before)
    real = re.sub(r"^(?:'s|’s)\s*", "", real.strip())
    real = re.sub(r"\b(?:player|coach|igl|analyst|caster|star|pro)\b", "",
                  real, flags=re.I).strip(" ,'’-")
    after = clause[quoted.end():].strip()
    surname = re.match(r"([A-Z][A-Za-z\-']+)", after)
    if surname:
        real = f"{real} {surname.group(1)}".strip()
    return handle, team, real, clause[:140]


def _leading_team(text: str) -> str:
    """The longest team form at the start of `text`, or ''.

    Driven by the roster's own team table rather than a list of codes in a
    regex, so a new org is readable the day it is added and another game's
    pack brings its own teams with it.
    """
    try:
        from editorial import team_forms
        forms = team_forms()
    except Exception:                                    # noqa: BLE001
        return ""
    words = (text or "").replace("'s", " ").replace("’s", " ").split()
    for size in range(min(4, len(words)), 0, -1):
        candidate = " ".join(words[:size])
        if candidate.lower().strip(",:'-") in forms:
            return candidate
    return ""


@lru_cache(maxsize=1)
def _two_word_handles() -> frozenset[str]:
    """Hand-verified roster handles of two words, lower-cased ("rob moore").

    A title can only offer one token per head, so "SEN CEO Rob Moore Talks About Demon1" offered
    "Moore", which is nobody, and the clip was refused (18 Dec 2026). Two words are offered only
    when they are exactly such a handle, and before the single word, so "Sentinels Rob Moore:" is
    Rob Moore and not a Liquipedia player called Rob.
    """
    try:
        from editorial import load_roster
        players = load_roster().get("players", [])
    except Exception:                                    # noqa: BLE001
        return frozenset()
    return frozenset(h.lower() for p in players if p.get("verified")
                     and len((h := str(p.get("handle") or "")).split()) == 2)


def title_candidates(title: str) -> list[tuple[str, str, str]]:
    """Every name the title could be saying is talking, best first.

    Returns candidates rather than one answer, and the ROSTER arbitrates:
    `resolve` takes the first candidate that is a real person. That is not a
    fuzzy match — each candidate is a literal token from the title and the
    roster either holds it or does not — and it is what makes a single rule
    read all four shapes the clip channels write.

    Guessing instead of corroborating is what a first draft of this did. It
    took the last token before the colon, which is correct for "SRG alexis:"
    and wrong for every longer head:

        KRU PoniX shares her expectations for GCC: "..."   -> "GCC"
        NS Ivy on facing KC: "..."                          -> "KC"
        100T bang after facing G2: "..."                    -> "G2"
        M8 Ex6TenZ on making GCC grand finals: "..."        -> "finals"

    All four name the speaker as the first token after the team. Taking the
    first token alone then breaks "SRG alexis", because SRG is not in the
    team table. So both ends are offered and the roster decides, and a title
    where neither end is a person — "Plat Chat Shares Their Thoughts",
    "I go in-depth on the BONK cheating controversy" — yields nothing, which
    is the right answer for a podcast panel and for the uploader talking.
    """
    text = title or ""
    if _MULTI.search(text):
        return []
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    def offer(name: str, team: str, basis: str) -> None:
        name = (name or "").strip(" -\u2013\u2014,:'\u2019\"\u201c\u201d")
        if not name or _ROLE.match(name):
            return
        if not re.fullmatch(r"@?[\w\.\-]{2,24}", name) and name.lower() not in _two_word_handles():
            return
        key = name.lower().lstrip("@")
        if key in seen:
            return
        seen.add(key)
        out.append((name, team, basis))

    verb = _TITLE_VERB.match(text)
    if verb:
        head = verb.group("head").strip()
        if not re.search(r"(?:&|\band\b)", head, re.I):
            team = _leading_team(head)
            rest = (head[len(team):] if team else head).split()
            rest = [w for w in rest if not _ROLE.match(w)]
            if len(rest) >= 2:
                offer(" ".join(rest[-2:]), team, "title-verb")
            if rest:
                offer(rest[-1], team, "title-verb")

    trailing = _TITLE_TRAILING.search(text)
    if trailing:
        offer(trailing.group("head"), "", "title-trailing")

    for segment in _SEGMENT.split(text)[1:]:
        later = _TITLE_VERB.match(segment)
        if not later:
            continue
        head = later.group("head").strip()
        if re.search(r"(?:&|\band\b)", head, re.I):
            continue
        team = _leading_team(head)
        rest = [w for w in (head[len(team):] if team else head).split() if not _ROLE.match(w)]
        if len(rest) >= 2:
            offer(" ".join(rest[-2:]), team, "title-segment")
        if rest:
            offer(rest[-1], team, "title-segment")

    colon = _TITLE_COLON.search(text)
    if colon:
        head = colon.group("head").strip()
        if not re.search(r"(?:&|\band\b)", head, re.I):
            team = _leading_team(head)
            words = [w for w in (head[len(team):] if team else head).split()
                     if not _ROLE.match(w)]
            if len(words) >= 2:
                offer(" ".join(words[:2]), team, "title-colon")
            if words:
                offer(words[0], team, "title-colon")
                if len(words) > 1:
                    offer(words[-1], team, "title-colon")
    return out


def title_subject(title: str) -> tuple[str, str, str]:
    """The single best title candidate, for callers that want one answer."""
    candidates = title_candidates(title)
    return candidates[0] if candidates else ("", "", "")


def channel_owner(channel: str) -> str:
    """The roster handle that owns this source folder, or ''.

    The owner is set per source in config/video_sources.json (see
    worker/video_sources.py). VQD_CHANNEL_OWNERS="folder=handle;folder=handle"
    adds or overrides entries without a rebuild. Lookup ignores case.
    """
    owners: dict[str, str] = {}
    try:
        import video_sources
        owners.update(video_sources.owners())
    except Exception:                                    # noqa: BLE001
        pass
    for pair in (os.environ.get("VQD_CHANNEL_OWNERS") or "").split(";"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            if k.strip() and v.strip():
                owners[k.strip()] = v.strip()
    want = (channel or "").strip().lower()
    return next((v for k, v in owners.items() if k.lower() == want), "")


# A whole team in front of one microphone: "The new FNATIC roster talks about their offseason",
# "The Entire FNATIC Roster reflects on their dominant victory over G2", "The new G2 Esports talks
# about expectations". alotalksesports posted seven of these between 11 and 15 Dec 2026 and every one
# was refused as naming no one speaker, which is true: it names a team, like a press conference.
_TEAM_PANEL = re.compile(
    r"^\W*the\s+(?:new\s+|entire\s+|whole\s+|full\s+)?(?P<team>[^:|\n]{2,40}?)\s+"
    r"(?:(?:roster|team|squad|lineup|line-up|players)\s+)?"
    r"(?:talks?|reflects?|discuss(?:es)?|speaks?|opens?\s+up|breaks?\s+down|explains?|reacts?)\b",
    re.I,
)


def team_panel_team(title: str) -> str:
    """The team a "The new <team> roster talks about ..." title names, or '' when it is not one.

    Only a title that starts with a team counts, so "The new meta talks about itself" is not a panel.
    """
    m = _TEAM_PANEL.search(title or "")
    if not m:
        return ""
    head = m.group("team").strip()
    team = _leading_team(head)
    # The whole head must be the team ("FNATIC", "G2 Esports"), not a team plus a person.
    if not team or len(team.split()) != len(re.sub(r"\s+(?:roster|team|squad)$", "", head, flags=re.I).split()):
        return ""
    return team


def is_press_conference(title: str) -> bool:
    """A panel, not a person. Attributed per answer, never as a whole."""
    return bool(_PRESSER.search(title or "")) or bool(team_panel_team(title))


def resolve(channel: str, title: str, description: str = "",
            channels: list[str] | None = None) -> Subject:
    """Who is talking in this clip, by the strongest signal available.

    Order is reliability, measured, not convenience:

      1. an "I interviewed <TEAM> <Real Name> \"<handle>\"" sentence, which
         states team, real name and handle together and can be checked three
         ways;
      2. a MARKED credit link, which says whose stream the audio came off;
      3. the title, which names the subject on every clip channel.

    A press conference short-circuits all three: the title names a team and
    several people answer, so it is returned as a panel for the caller to
    attribute answer by answer.
    """
    if _MULTI.search(title or ""):
        return Subject(refusal="multiple speakers named in title; "
                               "attribution uncertain")
    if _REACTS_TO_VIDEO.search(title or ""):
        return Subject(refusal="a reaction to another creator's video: their "
                               "narration would be under this byline")

    handle, team, real, evidence = interview_subject(description)
    if not handle:
        owner = channel_owner(channel)
        if owner:
            # A person's OWN channel (their VODs, highlights, shorts): the owner
            # is the speaker on every upload, the way a Twitch VOD is the
            # streamer's. Titles on these channels name the topic, not the
            # speaker ("Boaster RETIRES?!" on TenZ's channel is TenZ talking),
            # so the title is not read for a speaker here. Guests can still be
            # heard on stream, which the note says, as on any Twitch card.
            subject = _verify(Subject(handle=owner, basis="channel-owner",
                                      evidence=f"{channel} is {owner}'s own channel"))
            subject.notes.append(
                f"speaker is the channel owner ({owner}); guests can be heard on stream, "
                f"so check the voice before posting")
            return subject
    if handle:
        return _verify(Subject(handle=handle, team=team, basis="interview-line",
                               evidence=evidence), real)

    login, credit_evidence = credited_source(description, channel, channels)
    named, title_team, title_basis = _best_title_subject(title)

    # A NAMED, roster-resolvable speaker beats the presser keyword, because the
    # phrase appears as a TOPIC at least as often as it describes the upload:
    # "FNS on FUT yetujey Refusing to Participate in Riot's Press Conference"
    # is one man talking about a presser, and parking it threw away a good card.
    # A real presser title — "100 Thieves Post-Match Press Conference (100T vs
    # NS)" — names a team and no person, so nothing resolves and it still parks.
    if is_press_conference(title) and not named:
        return Subject(basis="press-conference",
                       team=team_panel_team(title) or _leading_team(title or ""),
                       is_panel=True,
                       evidence=" ".join((title or "").split())[:140])

    if login:
        # The credits say whose STREAM it is; the title says who is TALKING.
        # When they differ the speaker is a guest, and the byline belongs to
        # the guest with the host recorded as provenance.
        if named and _canonical(named) != _canonical(login):
            return _verify(Subject(handle=named, team=title_team,
                                   basis=f"{title_basis}+credited-host",
                                   evidence=f"{evidence or credit_evidence}",
                                   host=login))
        return _verify(Subject(handle=login, login=login,
                               basis="credited-source",
                               evidence=credit_evidence))

    if named:
        subject = _verify(Subject(handle=named, team=title_team,
                                  basis=title_basis,
                                  evidence=" ".join((title or "").split())[:140]))
        subject.notes.append(
            "speaker taken from the clip title; no credit marker in the "
            "description names a source stream")
        return subject

    # Say which of the two signals was missing, both when both were. "no
    # credit marker" alone read as a parse failure on a title that simply
    # names nobody — a podcast panel, or the channel narrating its own news.
    missing = ("nothing in the title names one identified speaker, and "
               f"{credit_evidence or 'no credit marker names a source stream'}")
    return Subject(refusal=missing)


def _best_title_subject(title: str) -> tuple[str, str, str]:
    """The title candidate the roster recognises, else an explicit @handle.

    A token the roster does not hold is only accepted when the title marks it
    as a handle with a leading "@" — "@mleQT explains how she went from pro
    play to the broadcast desk" is plainly a name even though broadcast talent
    is not on a player roster. Anything else is dropped rather than flagged,
    because an unrecognised word pulled out of a long phrase is far more
    likely to be a word than a person.
    """
    from editorial import find_person

    # "Coach mini explains..." must resolve to Coach Mini (British coach), not
    # strip "Coach" and land on Mini, a Turkish player (13 Nov 2026). A role
    # word that is part of a roster handle is tried with the name first.
    role_named = re.search(r"\b(coach|analyst|caster)\s+([\w.'-]{2,24})", title or "", re.I)
    if role_named:
        full = f"{role_named.group(1)} {role_named.group(2)}"
        person = find_person(full) or find_person(_canonical(full))
        if person:
            return person.handle, "", "title-role-name"

    candidates = title_candidates(title)
    resolved = []
    for name, team, basis in candidates:
        bare = name.lstrip("@")
        person = find_person(_canonical(bare)) or find_person(bare)
        if person:
            resolved.append((person.handle.lower(), bare, team, basis))
    if resolved:
        handle, bare, team, basis = resolved[0]
        later = {who for who, _b, _t, how in resolved if how == "title-segment"}
        if basis == "title-segment" and len(later) > 1:
            return "", "", ""  # two speakers named later in the title: no telling which
        return bare, team, basis
    for name, team, basis in candidates:
        if name.startswith("@"):
            return name.lstrip("@"), team, basis
    return "", "", ""


def _canonical(name: str) -> str:
    try:
        from clip_channels import canonical_handle
        return canonical_handle(name)
    except Exception:                                    # noqa: BLE001
        return (name or "").strip().lower()


def _watched_login_for(handle: str) -> str:
    """The Twitch login this desk polls for a person, or ''.

    Only to keep pipeline.py's stream lookup working. It is NOT a gate: a
    person with no watched login is quoted exactly the same way, which is the
    whole point of the change this module exists for.
    """
    try:
        import live_watch as lw
        for login in lw.watched_logins():
            if _canonical(login) == _canonical(handle):
                return login
    except Exception:                                    # noqa: BLE001
        pass
    return ""


def _verify(subject: Subject, real_name: str = "") -> Subject:
    """Resolve the handle against the roster and record what disagreed.

    Identity is the bar, not the watched Twitch roster. A name that resolves
    is verified; one that does not is KEPT and flagged, because the clip
    channel plainly knows who it recorded and the editor can check — the same
    judgement the guest path already made.
    """
    from editorial import find_person

    person = find_person(_canonical(subject.handle)) or find_person(subject.handle)
    if person is None:
        subject.notes.append(
            f"{subject.handle} does not resolve to anyone on the roster — "
            f"verify the speaker before publishing a byline")
        return subject

    subject.handle = person.handle
    subject.verified = True
    if not subject.login:
        subject.login = _watched_login_for(person.handle)
    if person.team and subject.team:
        try:
            from editorial import team_forms
            stated = team_forms().get(subject.team.lower().strip(",:'-"))
            actual = team_forms().get((person.team or "").lower())
            if stated and actual and stated != actual:
                subject.notes.append(
                    f"the clip says {stated} and the roster says {actual} "
                    f"for {person.handle} — check which is current")
        except Exception:                                # noqa: BLE001
            pass
    if not subject.team and person.team:
        subject.team = person.team
    return subject


# ----------------------------------------------------------------- X posts ----
# George, 21 Dec 2026: yes to X videos (worker/x_inbox.py copies the VAL Board's). A post is not a
# clip title. A clip channel writes "<Name> On <topic>" to mean the man is talking; a league or
# team account writes the same shapes about a PLAY: "NIZ gets the 1V4 clutch to close out the half",
# "Laz gets the kill onto Swifty", "Three kills for @ptcishere_". Read with the title rules above,
# 23 of the 801 video posts the board held for 16-20 Dec named a speaker, and 18 of the 23 were
# wrong: plays, quote-posts ("Quoting @TrickVAL on ..."), and @nAts__ss read as nAts's YouTube
# channel. So in a post only SPEECH names a speaker:
#
#   "lukxo on SEN canezerra: \"Makes sense...\""     a quoted line given to one name
#   "\"...\" - @TenZ"                                  the same, after the quote
#   "@valynfps finally said the thing"                 a verb of speaking (never gets/takes/picks)
#   "A quick chat with our new IGL, @xavi8k_ !"        a chat, interview or sit-down with one name
#   "Hear from @TenZ after the win"
#   "🗣️🗣️ @ToozyVAL 🗣️🗣️"                            a speaking emoji and one name, nothing else
#   "🎙️ @TenZ on the new map"                          "on" counts only beside a speaking emoji
#
# Each name must be a person: a roster handle, or an @account the VAL Board lists as that player's
# (config/x_accounts.json, George's own list). A listed account whose player the quote roster lacks
# is kept with the roster's "verify the speaker" note, as a YouTube title's name is: the cloud's
# roster has no xavi8k or Autumn, and RRQ's chats with both were two of the five days' six. Words in
# front of the name must be a team, a role or "our": "FIFTY FIFTY's Athena talks about her agents" is
# a singer, not the roster's Athena. Two speakers named is nobody, and so is a post that labels two
# voices ("lukxo: ..." then "shaW: ..."), and team voice comms, podcasts, pressers and watch parties.
# The ACCOUNT is the speaker only when it is a player's own (x_accounts) and the post says the video
# is him talking (🎙️, "me explaining", Q&A); a pro's own clip of a play carries the casters.
_X_ACCOUNTS_PATH = Path(__file__).resolve().parent.parent / "config" / "x_accounts.json"
_X_LINK = re.compile(r"https?://\S+")
_X_QUOTING = re.compile(r"\bQuoting\s+@\w+\s+on\s+\d{4}-\d{2}-\d{2}\b.*$", re.S)
_X_HASHTAG = re.compile(r"#\w+")
_X_SPEECH_EMOJI = re.compile("[\U0001F399\U0001F5E3\U0001F3A4\U0001F4AC]")
_X_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3]+")
_X_POSSESSIVE = re.compile(r"(?<=\w)['\u2019]s\b", re.I)
_X_MENTION = re.compile(r"@([A-Za-z0-9_]{1,15})\b")
_X_NAME = r"[\w.\-]{2,24}"
_X_ADVERB = r"(?:(?:finally|just|really|actually|officially|now|also|then|openly|candidly|briefly)\s+)?"
_X_VERB = (
    r"(?:says?|said|saying|talks?|talked|talking|speaks?|spoke|speaking|explains?|explained|"
    r"explaining|discuss(?:es|ed|ing)?|reflects?|reflected|reflecting|opens?\s+up|opened\s+up|"
    r"breaks?\s+down|broke\s+down|weighs?\s+in|answers?|answered|answering|responds?|responded|"
    r"reacts?|reacted|reacting|tells?|told|recalls?|recalled|admits?|admitted|reveals?|revealed|"
    r"shares?\s+(?:his|her|their|some|a\s+few)?\s*(?:thoughts|take|story|experience|journey|"
    r"opinion|views?|feelings)|gives?\s+(?:his|her|their|an?)?\s*(?:thoughts|take|opinion|"
    r"verdict|honest\s+\w+|update|message)|thoughts\s+on|opinions?\s+on|take\s+on|"
    r"reactions?\s+to|message\s+to|interview)\b")
_X_HEAD = r"(?P<head>(?:[\w.\-]+[\s,]+){0,4}?" + _X_NAME + r")"
_X_VERB_LINE = re.compile(r"^\W*" + _X_HEAD + r"\s+" + _X_ADVERB + _X_VERB, re.I)
_X_ON_LINE = re.compile(r"^\W*" + _X_HEAD + r"\s+on\b", re.I)
_X_COLON = re.compile(r'^[^\w@"\n]*(?P<head>[^:"\n]{2,80}?)[ \t]*:[ \t]*\n*[ \t]*"', re.M)
_X_TRAILING = re.compile(r'"\s*[-\u2013\u2014~]+\s*(?P<head>@?' + _X_NAME + r"(?:\s+" + _X_NAME + r")?)")
_X_END_MENTION = re.compile(r'"\s*(?P<head>@[A-Za-z0-9_]{2,15})\s*$')
_X_WITH = re.compile(
    r"\b(?:chat(?:ting)?|chats|interview(?:ed|ing)?|conversation|sit-?down|catch(?:ing)?[\s-]*up|"
    r"q\s*&\s*a|a\s+(?:few\s+)?words?|words|minutes?|sat\s+down|sits?\s+down|spoke|spoken|"
    r"speaking|talked|talking)\s+with\s+(?P<tail>[^.!?\n]{2,80})", re.I)
_X_FROM = re.compile(r"\b(?:hear|hearing|listen|listening)\s+(?:from|to)\s+(?P<tail>[^.!?\n]{2,80})", re.I)
_X_LEAD = re.compile(r"^(?:(?:our|the|new|own|very|young|veteran|star|captain|igl|coach|head|"
                     r"assistant|analyst|player|pro|duelist|controller|initiator|sentinel|flex|"
                     r"rookie|former|ex|in-game|leader|shotcaller)\b[\s,]*)+", re.I)
_X_SEVERAL = re.compile(
    r"\b(?:comms|mic['\u2019]?d\s+up|mic\s+check|voice\s+comms|press\s+conference|presser|"
    r"media\s+day|podcast|watch\s*-?\s*party|watch\s*-?\s*along|co-?stream|roster\s+(?:talks|reacts|"
    r"answers|reflects|discuss\w*)|the\s+(?:boys|team|squad|players|roster)\s+(?:talk|react|answer|"
    r"reflect|discuss)\w*|everyone|we\s+asked|street\s+interview|fans\s+(?:react|answer))\b", re.I)
# The account speaks only when the post says the VIDEO is him talking. "here my thoughts about not
# smoking the bomb" (@alexRr, 18 Dec) is his text under a clip of the round, so "my thoughts" is not it.
_X_SELF_SPEECH = re.compile(
    r"\b(?:me\s+(?:talking|explaining|answering|reacting)|i\s+(?:talk|talked|explain|explained|"
    r"answer|answered|sat\s+down|spoke|discuss)\w*\s+(?:about|with|on|why|how|what|your|my)|"
    r"let\s+me\s+explain|story\s*time|q\s*&\s*a|\bama\b|vlog)\b", re.I)
_X_STEM = re.compile(r"(?:_+|\d+|val|vlr|fps|ttv|tv|gg|yt|official|lol)$", re.I)


@lru_cache(maxsize=1)
def x_accounts() -> dict[str, str]:
    """Lower-cased X handle -> roster handle, for accounts that are one player's own."""
    try:
        return dict(json.loads(_X_ACCOUNTS_PATH.read_text()).get("accounts") or {})
    except (OSError, ValueError, AttributeError):
        return {}


@dataclass
class _XName:
    handle: str
    listed: bool                 # on the quote roster; False only for an account the board lists


def _x_person(token: str) -> _XName | None:
    """Who a token names: an @account the board lists, a roster handle, or a stemmed @handle."""
    from editorial import find_person

    raw = (token or "").strip(" ,:;!?.'\"()[]")
    if not raw:
        return None
    bare = raw.lstrip("@")
    mapped = x_accounts().get(bare.lower())
    if mapped:
        person = find_person(mapped)
        return _XName(person.handle, True) if person else _XName(mapped, False)
    person = find_person(bare)
    if person is None and raw.startswith("@"):
        stem = bare
        while True:
            shorter = _X_STEM.sub("", stem)
            if shorter == stem or len(shorter) < 2:
                break
            stem = shorter
            person = find_person(stem)
            if person is not None:
                break
    return _XName(person.handle, True) if person else None


def _x_from_head(head: str):
    """The one person a head phrase names: [team] [role words] NAME, nothing else in front."""
    words = [w for w in re.split(r"[\s,]+", head.strip()) if w.strip(" ,:;!?.'\"()")]
    if not words:
        return None
    lead = _X_LEAD.match(" ".join(words))
    if lead:
        words = " ".join(words)[lead.end():].split()
    team = _leading_team(" ".join(words))
    if team:
        words = words[len(team.split()):]
    words = [w for w in words if not _ROLE.match(w.strip(" ,"))]
    lead = _X_LEAD.match(" ".join(words))
    if lead:
        words = " ".join(words)[lead.end():].split()
    if not words or len(words) > 2:
        return None
    if len(words) == 2:
        person = _x_person(" ".join(words))      # a two-word handle ("Rob Moore")
        if person is not None:
            return person
        return None
    return _x_person(words[0])


def _x_from_tail(tail: str):
    """The person right after "with"/"from": role words, then one name. Two names is nobody."""
    rest = _X_LEAD.sub("", tail.strip(), count=1)
    team = _leading_team(rest)
    if team:
        rest = rest[len(team):]
    rest = _X_LEAD.sub("", rest.strip(" ,"), count=1)
    names = re.split(r"\s*(?:,|&|\band\b|\bx\b|\+)\s*", rest.strip(), maxsplit=1)
    first = names[0].split()
    if not first:
        return None, False
    person = (_x_person(" ".join(first[:2])) if len(first) >= 2 else None) or _x_person(first[0])
    several = len(names) > 1 and bool(names[1].split()) and _x_person(names[1].split()[0]) is not None
    return person, several


def x_post_text(text: str) -> str:
    """The post's own words for reading a speaker: links, quoted posts, hashtags and flags out."""
    body = _X_QUOTING.sub(" ", text or "")
    body = _X_LINK.sub(" ", body)
    body = _X_HASHTAG.sub(" ", body)
    body = body.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    body = _X_POSSESSIVE.sub("", body)
    return body


def resolve_x(account: str, text: str) -> Subject:
    """Who is talking in an X video post, by the post's own words or its account. See above."""
    raw = x_post_text(text)
    if _X_SEVERAL.search(raw) or _MULTI.search(_X_EMOJI.sub(" ", raw)):
        return Subject(refusal="the post describes several voices (comms, a panel, a watch party)")
    speech_emoji = bool(_X_SPEECH_EMOJI.search(raw))
    found: dict[str, tuple[str, str]] = {}           # roster handle -> (basis, evidence)

    def take(person, basis: str, line: str) -> None:
        if person is not None:
            found.setdefault(person.handle, (basis, " ".join(line.split())[:140]))

    # A quoted line given to a name, also when the quote starts on the next line ("lukxo on SEN
    # canezerra :" then the quote). Every short label counts, named on the roster or not: a post
    # that writes out two voices (RocketBullets, 17 Dec: lukxo's lines, then "shaW: ...") is nobody's.
    labels = set()
    for colon in _X_COLON.finditer(_X_EMOJI.sub(" ", raw)):
        head = re.split(r"\s+on\s+", colon.group("head"), maxsplit=1, flags=re.I)[0].strip()
        if 1 <= len(head.split()) <= 3:
            labels.add(head.split()[-1].lower().lstrip("@"))
        take(_x_from_head(head), "x-post-quote", colon.group(0))
    if len(labels) > 1:
        return Subject(refusal=f"the post quotes several voices: {', '.join(sorted(labels))}")
    for line in re.split(r"\n+|\s\|\s|\s[\u2022\u00b7]\s", raw):
        plain_line = " ".join(_X_EMOJI.sub(" ", line).split())
        if not plain_line:
            continue
        for pattern in (_X_TRAILING, _X_END_MENTION):
            for m in pattern.finditer(plain_line):
                take(_x_from_head(m.group("head")), "x-post-quote", plain_line)
        verb = _X_VERB_LINE.match(plain_line)
        if verb:
            head = verb.group("head")
            person = _x_from_head(head)
            if person is None and head.lower().endswith("s") and re.search(
                    r"\s(?:thoughts|opinions?|take|reactions?|message)\s", plain_line[len(head):] + " ", re.I):
                person = _x_from_head(head[:-1])     # "Lukxos opinion on ...": a possessive without its '
            take(person, "x-post-verb", plain_line)
        for pattern in (_X_WITH, _X_FROM):
            for m in pattern.finditer(plain_line):
                person, several = _x_from_tail(m.group("tail"))
                if several:
                    return Subject(refusal="the post names several speakers")
                take(person, "x-post-with", plain_line)
        if speech_emoji:
            on = _X_ON_LINE.match(plain_line)
            if on:
                take(_x_from_head(on.group("head")), "x-post-emoji", plain_line)
            words = [w for w in re.split(r"[\s,]+", plain_line) if w.strip(" ,:;!?.'\"()")]
            if len(words) == 1:
                take(_x_person(words[0]), "x-post-emoji", plain_line)

    if len(found) > 1:
        return Subject(refusal=f"the post names several speakers: {', '.join(sorted(found))}")
    if found:
        # Unverified only for an account the board lists (_x_person): _verify keeps it with its
        # "verify the speaker before publishing a byline" note.
        handle, (basis, evidence) = next(iter(found.items()))
        return _verify(Subject(handle=handle, basis=basis, evidence=evidence))

    owner = x_accounts().get((account or "").lstrip("@").lower())
    if owner and (speech_emoji or _X_SELF_SPEECH.search(raw)):
        subject = _verify(Subject(handle=owner, basis="x-account-owner",
                                  evidence=f"@{account} is {owner}'s own X account"))
        subject.notes.append(f"speaker is the account owner ({subject.handle}); "
                             "others can be heard in a clip, so check the voice before posting")
        return subject
    return Subject(refusal="the post does not say who is talking")
