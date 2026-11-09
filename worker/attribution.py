"""Whose voice is this?

A co-stream is not one person talking. The streamer's microphone carries the
official broadcast — casters, analysis desks, interviews — plus guests in a
party, plus the streamer reading chat aloud. Every one of those reaches the
transcript identically, and the model attributed all of it to whoever owns the
channel.

Five cards went out wrong in one night:

    "my impact in the game is a need to be studied"   -> johnqt, not Zellsis
    "Time and time again, teams have tried..."        -> a caster, not Sliggy
    "I think I have good coach qualities"             -> Zellsis, not johnqt
    "they play so fundamentally ... boring to watch"  -> FNS reading CHAT
    "they don't have an agent who has verticality"    -> a commentator

Putting words in someone's mouth is the worst failure this desk has, worse
than a dull card, because it is defamatory-adjacent and unfixable after the
fact. So the bar here is deliberately asymmetric: when the voice is uncertain,
the card is held back for review rather than published with a byline.

The evidence is always in the surrounding transcript, never in the quote
itself — which is why the audit could not catch any of this. The quote matched
the audio word for word. The audio was somebody else.
"""

from __future__ import annotations

import re

# Broadcast furniture. A streamer alone in a room does not say these; a caster
# or a desk host says them constantly. "welcome back folks to the analysis den"
# sat 12 seconds before the Sliggy card.
# Caster and analyst ANALYSIS register — distinct from the play-by-play below.
#
# Ten of sixteen cards from a sliggytv #VCTWatchParty were the official
# broadcast rather than the streamer: "Every round is a war when you're facing
# NRG", "It would be unthinkable to not see G2 in a finals". Every existing
# pattern scored zero, because none of this is play-by-play — it is polished
# studio analysis, and the tells are register, not vocabulary.
#
# Three signals, all rare in a streamer talking to chat:
#   * broadcast superlatives and formal hedges ("unthinkable", "so impressive")
#   * league-insider first person ("our league", "in our region")
#   * addressing a co-panellist ("you guys played", "as you said")
CASTER_ANALYSIS = re.compile(
    r"\b(?:"
    # Formal evaluative openers a streamer almost never uses.
    r"it would be unthinkable|unthinkable to|so impressive|"
    r"what a (?:performance|series|map|round) (?:from|by)|"
    r"(?:the|a) (?:masterclass|statement win|storybook)|"
    r"any comeback is|every round is a war|"
    r"(?:he|she|they)'?s the player of the moment|"
    r"the standout (?:player|performer)|"
    r"credit (?:has to go|where credit)|"
    r"you have to (?:give|hand) it to (?:them|him|her)|"
    # Analyst-desk framing of the broadcast itself.
    r"coming into this (?:series|match|map)|"
    r"heading into (?:the )?(?:map|series) (?:two|three)|"
    r"as we (?:said|mentioned|discussed)|"
    r"talk(?:ing)? about (?:that|this) (?:play|round) again|"
    # League-insider first person: a watch-party streamer says "the league",
    # a broadcast analyst says "our league".
    r"(?:in|from) our (?:league|region|scene)|"
    r"some of the best (?:post ?plants|executes) in our|"
    # Addressing a fellow panellist or an interviewed player.
    r"in the series you guys played|"
    r"you guys (?:played|faced|beat) (?:them|him|it)|"
    r"as you (?:said|mentioned|pointed out)|"
    r"what (?:was|were) (?:the|your) (?:thinking|mindset|approach)"
    r")\b",
    re.I,
)

BROADCAST_VOICE = re.compile(
    r"\b(?:welcome back(?: folks)?|analysis desk|analysis den|"
    r"back to the desk|joining us|for a spot at|"
    r"do or die series|coming up after (?:the )?break|"
    r"let's send it (?:back )?(?:to|over)|over to you|"
    r"what a play by|ladies and gentlemen)\b",
    re.I,
)

# Live play-by-play. Present tense, spatial, round-scoped. A standalone take is
# never wrapped in this. The Zellsis card sat inside "Really cash out or not?
# ... Back into the site".
PLAY_BY_PLAY = re.compile(
    r"\b(?:back into the site|on(?:to)? the site|down the mid|"
    r"through (?:ramps|mid|screens|market)|"
    r"picks? up (?:the|a) (?:kill|frag)|"
    r"that'?s (?:two|three|four) kills|"
    # "planted", "defusing", "the spike is" and "spike down" used to be here as
    # bare alternations. They are not a caster's words — they are the GAME's own
    # announcer, audible in the audio of every VALORANT stream this desk
    # harvests, whether the streamer is playing, watching or talking over a
    # menu. Because this pattern is matched against an 85-second window rather
    # than the quote, any card cut near a round that ended in a plant was held.
    # On the 9 November deck that cost three bylines — Sliggy on a transfer
    # rumour, Subroza on match focus, Yay on what not to eat before playing —
    # none of which has anything to do with a spike.
    #
    # The case this protected against, a streamer reciting play-by-play, is
    # caught on the quote's OWN text by QUOTED_PLAY_BY_PLAY below, which
    # requires a named subject beside the live verb. That one is untouched.
    r"clutch(?:es)? (?:it|up)|and (?:he|she|they) (?:gets?|takes?) (?:the|another) one)\b",
    re.I,
)

# The streamer quoting someone else — chat, a tweet, another player. The words
# are real but they are not the speaker's opinion.
READING_ALOUD = re.compile(
    r"\b(?:chat says|someone (?:in chat )?(?:says|said)|"
    r"(?:this|the) (?:guy|chat|comment|tweet) (?:says|said)|"
    r"reading (?:the )?chat|"
    r"(?:he|she|they) (?:says?|said) quote|"
    r"let me read (?:this|that))\b",
    re.I,
)

# Two people in conversation. Only phrases that need a SECOND PERSON PRESENT
# belong here. "What do you think" and "do you remember what happened" were in
# an early version and produced false positives on two cards the editor
# approved — a streamer says both of those to their own chat all night.
# Direct address and reciprocal agreement are the real tells.
CONVERSATION = re.compile(
    r"\b(?:fair\.? i agree|no,? you'?re right|"
    r"best of luck,? bro|"
    r"i honestly feel the same|are you bored right now|"
    r"you'?re muted|can you hear me|"
    r"(?:go )?ahead,? (?:bro|man|dude)|"
    r"that'?s a good point,? (?:bro|man|yeah))\b",
    re.I,
)

# CASTER CAREER NARRATION.
#
# "Asuna, who came up during the double duelist meta in 2020. Now in his
# seventh year of VALORANT as a pro for 100 Thieves, peaking once again." A
# streamer watching a map does not narrate a player's career in the third
# person with dates; a desk host does it every broadcast. This used to be
# caught by holding everything on a watch party, so when that blanket came off
# it needed a pattern of its own or it would have gone out under a byline.
CASTER_NARRATION = re.compile(
    r"\bwho (?:came up|debuted|started|first joined|has been)\b"
    r"|\bin (?:his|her|their) (?:\w+|\d+(?:st|nd|rd|th)) (?:year|season)\b"
    r"|\bas a pro for\b|\bmade (?:his|her|their) (?:debut|name)\b"
    r"|\bpeaking once again\b|\bhas been with \w[\w .]{0,24} since\b"
    r"|\bveteran of\b|\bin (?:his|her|their) career\b",
    re.I,
)

PATTERNS = (
    ("broadcast", BROADCAST_VOICE, "a caster or desk host is speaking"),
    ("narration", CASTER_NARRATION, "a career is being narrated in the third person, which is desk talk"),
    ("caster-analysis", CASTER_ANALYSIS,
     "broadcast analysis register — this is the official cast, not the streamer"),
    ("play-by-play", PLAY_BY_PLAY, "live match commentary is running"),
    ("reading", READING_ALOUD, "the streamer is reading someone else's words"),
    ("conversation", CONVERSATION, "more than one person is talking"),
)


def window_text(words: list[dict], start: float, before: float = 55.0,
                after: float = 30.0) -> str:
    """The transcript around a quote, which is where the evidence lives."""
    picked = [
        (w.get("text") or "")
        for w in words
        if start - before <= float(w.get("start", 0)) <= start + after
    ]
    return " ".join(picked)


# A stream title that advertises the official broadcast is playing. On these
# VODs the streamer's microphone is the MINORITY of the audio — most of it is
# the cast — so the burden of proof inverts: a card needs positive evidence
# the streamer is talking, not merely an absence of caster tells.
WATCH_PARTY_TITLE = re.compile(
    r"(?:#?\s*(?:vct)?\s*watch\s*part(?:y|ies)|co-?stream|"
    r"watching\s+(?:the\s+)?(?:vct|champions|masters)|"
    r"\bvct\b.{0,30}\b(?:playoffs?|stage \d|group|finals?)\b)",
    re.I,
)

# Positive proof the streamer is the one talking: addressing chat, reacting as
# a viewer, or referring to their own channel and career.
#
# This list is the thing that decides how much a watch party costs, so it has
# to cover how a streamer ACTUALLY talks. The first version was too narrow and
# would have held FNS saying "my stream is doing well" and "I've said this a
# billion times in my channel" — unmistakably his own voice.
STREAMER_OWN_VOICE = re.compile(
    r"\b(?:chat|guys)\b.{0,40}\?"                    # asking chat a question
    r"|\b(?:chat|my chat)\b\s*(?:,|\bsays?\b|\bthinks?\b)"
    # First person about their own channel, career or habits — a caster on the
    # official broadcast does not talk about "my stream" or "my channel".
    r"|\bmy (?:stream|channel|chat|viewers?|community|content|career|vods?)\b"
    r"|\bi'?ve said this\b|\bin my channel\b|\bon (?:my|this) stream\b"
    r"|\bi (?:stream|streamed|play|played) \w+\b"
    r"|\bwhen i (?:played|was playing|used to)\b"
    r"|\bmy (?:old |former )?team\b"
    # Viewer-reaction register.
    r"|\bi'?ve (?:seen|watched|played)\b"
    r"|\bin my opinion\b|\bif you ask me\b|\bi'?m telling you\b"
    r"|\b(?:let me|let's) (?:pull up|check|look)\b"
    r"|\b(?:subs?|subscribers?|donation|donos?|patreon|prime sub)\b",
    re.I,
)


# The desk handing off to the official feed: a caster, a stage host, or a
# post-match interview. On a watch party this OVERRIDES any streamer signal in
# the same window — 55 seconds easily contains sliggy asking chat a question
# and then the broadcast starting an interview, and the quote that followed
# was a 100T player's.
BROADCAST_HANDOFF = re.compile(
    r"\b(?:post ?match interview|send it (?:down|over|back)|"
    r"on the stage|to the (?:desk|booth|stage)|"
    r"joining (?:us|me) now|caster|casters|"
    r"back to (?:you|the) (?:desk|guys|booth)|"
    r"let'?s hear from|words with)\b",
    re.I,
)


# THE STREAMER TALKING OVER THE FEED.
#
# George, 25 September 2026, on a 200-card deck where almost every card came
# back VOICE HOLD: "why are these unverified? fix - quote deck was good last
# night". Champions is the reason. Every VOD that fortnight is titled
# #VCTWatchParty, so the inverted rule below asks each card to prove the
# streamer is talking — and the proof it accepted was only stream furniture
# ("my chat", "my stream", "subs"), which nobody says while watching a map.
#
# A co-stream is not the broadcast OR the streamer; it is both, interleaved.
# Sliggy says "Dude, this is the most classic PRX" straight over the caster's
# play-by-play. So the register of the quoted words themselves is evidence:
# the official broadcast does not swear, does not say bro, dude, lowkey or
# ngl, and does not talk about its own winnings. A caster line has none of
# these, which is why "Every round is a war when you're facing NRG" and an
# interviewed player's "slow and steady improvement" still hold.
STREAMER_REGISTER = re.compile(
    # Only markers the official broadcast never produces. "honestly" and "to be
    # honest" were in this list for one run and let a caster's "masterclass in
    # long term roster building" through, so weak casual words are out: a word
    # earns its place here by being unsayable on a Riot broadcast.
    r"\b(?:dude|bro|bruh|bruv|lowkey|ngl|deadass|fr fr|"
    r"holy|wtf|damn|"
    r"fuck\w*|shit\w*|shite|bullshit|"
    r"winnings?|free bread|parlay|my bet)\b"
    r"|,\s*man\b|\bman[,.!?]|\byo\b|\bnah\b"
    r"|\bi (?:swear|hate|love) \w+",
    re.I,
)

# ------------------------------------------------------------- THE QUOTE ITSELF
# Every pattern above reads the transcript AROUND the quote. The quote reaches
# this module through exactly one expression — STREAMER_REGISTER — and its only
# possible effect is to SUPPRESS a hold. So the register of the words actually
# being published is admissible as a defence and inadmissible as evidence.
#
# Card 43 of George's deck of 30 October 2026 is textbook play-by-play and scored
# zero on every detector in this file: "Tway is holding that line to C Mountain,
# not going to be able to connect, but that is going to be information here for
# SK." It went out under Sliggy's byline, while seven weaker cards on the same
# deck carried a co-stream warning.
QUOTED_PLAY_BY_PLAY = re.compile(
    r"(?!He|She|They|It|We|You|I|That|This|There)[A-Z][\w']{1,15}\s"
    r"(?:is|was)\s"
    r"(?:holding|rotating|pushing|peeking|swinging|lurking|clearing|defusing|"
    r"planting|flanking|falling|retaking|crossing|wrapping|"
    r"coming (?:through|around|back))"
)

# A handoff, a stat read, a desk throw. Nobody says these on their own stream.
QUOTED_DESK_FURNITURE = re.compile(
    r"information (?:here )?for"
    r"|send it (?:over|back|down).{0,40}(?:floor|desk|stage|booth)"
    r"|post ?match interview",
    re.I,
)

# Never fires alone: on its own it caught advice like "Rotate to B site, that's
# the whole problem with the map." It only ever adds a second reason.
QUOTED_MAP_CALLOUT = re.compile(
    r"\bto [A-C] (?:Mountain|Site|Long|Short|Main|Heaven|Link|Lobby)\b"
    r"|\bon (?:the )?[ABC] site\b",
    re.I,
)


def _first_person():
    """expand's first-person test, imported late to keep the modules apart."""
    import expand  # noqa: PLC0415

    return expand._FIRST_PERSON


def quoted_words_are_broadcast(quote_text: str) -> tuple[bool, str]:
    """Is the QUOTE itself a caster's words? Positive evidence, not absence.

    First person clears it outright. Absence of first person is far too common
    to hold on — 32 of the 204 cards the desk has published have none — so it is
    only ever a precondition for the grammar below, never a reason by itself.
    """
    body = quote_text or ""
    if not body or _first_person().search(body):
        return False, ""
    reasons = []
    action = QUOTED_PLAY_BY_PLAY.search(body)
    if action:
        reasons.append(f"a player beside a live action verb ({action.group(0)!r})")
    desk = QUOTED_DESK_FURNITURE.search(body)
    if desk:
        reasons.append(f"broadcast furniture inside the quote ({desk.group(0)!r})")
    if not reasons:
        return False, ""
    callout = QUOTED_MAP_CALLOUT.search(body)
    if callout:
        reasons.append(f"a map callout ({callout.group(0)!r})")
    return True, ("voice unverified — the quoted words are play-by-play: "
                  + "; ".join(reasons))


def is_watch_party(stream_title: str) -> bool:
    """True when this VOD's audio carries the official broadcast."""
    return bool(WATCH_PARTY_TITLE.search(stream_title or ""))


def voice_is_uncertain(context: str, stream_title: str = "",
                       quote_text: str = "") -> tuple[bool, str]:
    """True when the surrounding audio suggests someone else is speaking.

    Returns (uncertain, why). The caller holds uncertain cards for review
    rather than dropping them: a real take sometimes sits next to commentary,
    and only a human can tell which.

    On a WATCH PARTY the test inverts. Ten of sixteen cards from a sliggytv
    #VCTWatchParty were the broadcast — casters, and a 100T player being
    interviewed ("the only secret is slow and steady improvement and that's
    what WE show this year"). None tripped a pattern, because polished studio
    analysis has no tells in common with play-by-play. Where most of the audio
    is not the streamer, absence of evidence is not evidence.
    """
    watch_party = is_watch_party(stream_title)
    # The words being attributed, in their own register. A co-stream's audio
    # alternates between the feed and the streamer, so what the quote itself
    # sounds like separates them better than what sits 30 seconds away.
    own_words = bool(quote_text and STREAMER_REGISTER.search(quote_text))
    # The quote's own words, this time as evidence AGAINST the byline. It does
    # not depend on the transcript window, so it is computed outside the context
    # branches; and it is deliberately not suppressed by own_words, because a
    # caster line that happens to carry a casual word is still a caster line.
    quoted, quoted_why = quoted_words_are_broadcast(quote_text)
    if not context:
        if quoted:
            return True, quoted_why
        if watch_party and not own_words:
            return True, ("voice unverified — watch party, but there are no "
                          "transcript words near this timestamp")
        return False, ""
    hits = [(name, why) for name, pattern, why in PATTERNS if pattern.search(context)]
    if hits and not own_words:
        reasons = "; ".join(sorted({why for _, why in hits}))
        return True, f"voice unverified — {reasons}"
    # After the window patterns, not before: card 45's casting phrase is already
    # caught there, and leading with this one would only reword the same hold.
    if quoted:
        return True, quoted_why

    if watch_party and not own_words:
        # A handoff to the official feed beats any streamer signal nearby. The
        # window is 55 seconds, easily long enough to contain sliggy asking
        # chat a question AND the desk sending it to a post-match interview —
        # which is exactly how a 100T player's words ("that's what WE show
        # this year") reached a card bylined to sliggy.
        handoff = BROADCAST_HANDOFF.search(context)
        if handoff:
            return True, ("voice unverified — the broadcast takes over here "
                          f"({handoff.group(0)!r}); the quote may be a caster "
                          "or an interviewed player")
        if not STREAMER_OWN_VOICE.search(context) and not STREAMER_REGISTER.search(context):
            # NOT PROOF EITHER WAY.
            #
            # Through Champions every VOD is titled #VCTWatchParty, so this
            # branch caught 44 of 58 holds in one night's deck and George read
            # a deck that was almost entirely VOICE HOLD: "why are these
            # unverified? quote deck was good last night". Nothing here says
            # the broadcast is talking — no caster register, no play-by-play,
            # no handoff — so a hold is too strong. The card ships with the
            # doubt printed on it and the editor decides, which is what the
            # deck is for.
            return False, ("co-stream: nothing in the audio proves this is the "
                           "streamer rather than the broadcast")
    return False, ""


def check_card(card: dict, words: list[dict],
               stream_title: str = "") -> tuple[bool, str]:
    """Convenience wrapper: does this card's neighbourhood look like one voice?

    Returns (hold, why). A why with hold False is a note for the editor: the
    card ships carrying it.
    """
    start = float(card.get("startSeconds") or 0)
    title = stream_title or card.get("streamTitle") or ""
    quote = card.get("verbatimQuote") or card.get("quote") or ""
    return voice_is_uncertain(window_text(words, start), title, quote)
