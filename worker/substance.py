"""Does a quote actually say something?

Two cards were rejected by the editor for reasons a commentary filter cannot
see. Both read as takes. Neither carried information:

    "This is why I'm washed up as fuck. Right here. These kids are way ahead
     of me."
        -> "this has no info, what is the example? we aren't describing
            anything here"

    "The game left me a long time ago. I don't know why I came back."
        -> "why i came back? he's retired, did he reference him coming back to
            play at a certain point?"

The first is pure deixis: "this", "right here" point at something on screen
that the reader cannot see. Strip the screen away and nothing remains.

The second has an unresolved referent — "came back" to what, and when? — and
the LEAD-IN quietly supplied an answer the quote never gave. That is the more
dangerous failure: the card asserts a context the speaker did not.

The two that were approved both name a subject and make a checkable claim:

    "...the same thing that's held them back this whole time, which is
     overheating."                                 (named team, named flaw)

    "dgzin ... has had more first kills versus aspas."
                                                   (named players, a number)

So the test is: does the quote name WHO or WHAT it is about, and say something
specific enough to be checked or argued with?
"""

from __future__ import annotations

import functools
import re

from agents import alternation as _agent_alternation
from dataclasses import dataclass
from typing import Sequence

# Words that point at something outside the text. A quote built only from these
# describes a moment the reader cannot see.
DEICTIC = re.compile(
    r"\b(?:this|that|these|those|here|there|right here|right there|"
    r"like this|like that|it)\b",
    re.I,
)

# A quote needs a subject the reader can identify without watching the stream.
_AGENT_ALTERNATION = _agent_alternation()

NAMES_A_SUBJECT = re.compile(
    r"\b(?:"
    # Team and org shorthands seen in this scene.
    r"prx|paper rex|sentinels|sen|nrg|g2|fnatic|fnc|loud|furia|mibr|leviatan|"
    r"kru|c9|cloud9|100t|eg|evil geniuses|drx|t1|gen\.?g|dfm|zeta|talon|rrq|"
    r"varrel|bbl|fut|kc|karmine|team liquid|tl|navi|vitality|heretics|apeks|"
    r"giantx|koi|secret|xlg|edg|bilibili|tec|nova|dgzin|aspas|"
    # Scene-level nouns.
    r"region|regions|emea|americas|pacific|china|na\b|eu\b|kr\b|br\b|"
    r"meta|patch|agent|map|split|season|year|tournament|champions|champs|"
    r"masters|playoffs|bracket|roster|team|teams|player|players|coach|"
    r"duelist|controller|initiator|sentinel|lurker|igl|"
    # The game itself and the people who run it. Measured 29 October 2026:
    # the subject rail was the third largest killer in the corpus and it had
    # no word for the thing half the scene talks about. FNS on the 2027
    # partnership cascade named no team, so a take about who gets a slot and
    # who plays open qualifiers "named nobody".
    #
    # Deliberately NOT added: game, fans, scene, community. They would make
    # "the game is in a weird spot right now" name a subject, which is the
    # card-about-nothing this gate exists to stop — and an unnamed subject
    # also costs the card its second photo, so the cost is not only editorial.
    r"riot|valorant|vct|qualifier|qualifiers|open qualifier|partnership|"
    r"partnered|franchis\w*|"
    # Jargon only, said this way nowhere else. An earlier version of this
    # block also carried utility, abilities, circuit, format and slots, and
    # the next deck proved why that was wrong: Sideshow streams Pokémon
    # between VALORANT, and "the utility of ice type coverage" and "enough
    # utility buying clothes that cannot be worn outside" both became cards
    # with a named subject. Ordinary English words do not belong in a list
    # whose job is to prove the card is about this scene.
    r"util\b|ult|ults|ultimate|ultimates|cooldown|"
    r"sens\b|sensitivity|crosshair|"
    # Ranks and queue types. "Radiant lobbies are full of smurfs" names a
    # real, checkable subject; the gate rejected it for naming nobody.
    r"radiant|immortal|ascendant|diamond|platinum|gold|silver|iron|"
    r"ranked|rank|solo ?queue|solo ?q|comp|competitive|lobby|lobbies|"
    r"matchmaking|mmr|elo|smurf|smurfs|smurfing|"
    # Agents by name — a take about Neon or Vyse has a subject. The list is
    # agents.py, because it was written out four times and each copy went
    # stale on its own; Hush shipped and was in none of them.
    + _AGENT_ALTERNATION + "|"
    # Weapons and economy.
    r"vandal|phantom|operator|odin|judge|sheriff|classic|econ|eco"
    r")\b",
    re.I,
)

# A claim worth posting says something measurable, comparative, or evaluative.
CARRIES_A_CLAIM = re.compile(
    r"\b(?:"
    r"most|least|best|worst|better|worse|more|less|fewer|first|only|never|"
    r"always|every|nobody|everyone|should|shouldn't|need|needs|has to|"
    r"underrated|overrated|washed|cracked|insane|broken|consistent|"
    r"inconsistent|problem|issue|mistake|flaw|strength|weakness|"
    r"because|reason|why|the thing is|held them back|"
    r"\d+"
    r")\b",
    re.I,
)

# A quote can also earn its place by stating a view about how the game or the
# scene works, even without a comparative. "You just get humbled sometimes" is
# a philosophy, not a measurement, and the editor approved it.
STATES_A_VIEW = re.compile(
    r"\b(?:"
    r"humbled|humbling|deserve|deserves|earned|proves|shows|means|"
    r"i think|i feel|i believe|honestly|genuinely|truly|"
    r"good thing|bad thing|the way|that's how|it's how|"
    r"can understand|makes sense|fair|unfair|concern|concerning|"
    r"impressive|disappointing|surprising|expected|"
    # Statements about the speaker's own future or career. A former pro
    # saying "I'll never go back to playing full time" is one of the most
    # postable things they can say, and it was rejected for stating no view.
    r"i'?ll never|i will never|i'?m never|i am never|i'?d never|"
    r"i'?ll always|i'?m done|i'?m finished|i quit|i retired|"
    r"never going back|not worth it|worth it|"
    r"i miss|i regret|i'?d rather|i used to|i don'?t think i|"
    # Verdicts delivered as a consequence rather than an opinion phrase.
    # "Radiant lobbies are full of smurfs and it's killing the game" states a
    # clear view and was rejected for stating none.
    r"killing the game|ruining|ruined|destroying|saved|carried|"
    r"full of|nobody|no one|everybody|everyone|always|never|"
    r"the problem|the issue|the worst|the best|so bad|so good"
    r")\b",
    re.I,
)

# Words that cannot legitimately end a sentence. A period after one of these
# is a transcription artifact, not a beat: "punish teams that maybe." is a
# fragment the speaker never finished.
DANGLING_BEFORE_BREAK = {
    "and", "but", "or", "so", "that", "which", "who", "the", "a", "an",
    "maybe", "like", "if", "when", "because", "to", "of", "in", "on", "at",
    "is", "was", "were", "with", "for", "my", "your", "their", "his", "her",
}

# Words that leave a quote hanging when it ends on them, beyond the dangling
# set above. "there's anyone better in" wants an object that never arrives.
TRAILING_INCOMPLETE = {
    "than", "about", "from", "into", "over", "under", "between", "against",
    "before", "after", "during", "without", "within", "through", "towards",
    "like", "versus", "vs", "per", "via", "upon", "unless", "until", "while",
    "whether", "though", "although", "since", "despite", "including",
    # Interrogatives and relatives cannot close a thought. A shanks card
    # ended "...when you're, like, doing it. Though what" — the span was cut
    # mid-word, and because the string had no trailing punctuation to check,
    # nothing caught it.
    "what", "why", "how", "where", "whose", "whom", "whatever", "however",
    # Bare comparatives and quantifiers wanting a noun that never arrives.
    "more", "less", "most", "least", "every", "each", "some", "any", "both",
}

# Above this length, a quote with no sentence break is a run-on. Cards 1-3
# lines long read well; a single thirty-word breath does not.
RUN_ON_WORD_LIMIT = 22

# A silence between two words long enough to be a beat the speaker gave. On a
# transcript whisper punctuated properly (TenZ, 30 September 2026: 71 marks
# over 480 words) 24 of the 479 word gaps clear this, against 71 marks — so it
# is a little stricter than his punctuation, which is the safe direction.
# Inside a continuous phrase the aligner reports 0.0-0.1s.
PAUSE_BREAK_SECONDS = 0.28

# The ceiling when a transcript offers NO evidence of beats at all: no
# punctuation anywhere AND a word alignment with no silence in it.
#
# This is deliberately NOT a run-on test. On the FNS clip of 30 September the
# five quotes the rail threw away ran 25-40 words and each contained four or
# five complete statements, while the genuine single-breath run-on in
# reads_as_a_run_on's docstring is 34 words. Length cannot tell those apart, so
# it is not asked to: it only caps how much unbroken text a card will carry.
# The prompt asks the model for 8-45 words, so 45 is the cap it already works
# to.
NO_EVIDENCE_WORD_LIMIT = 45

# Phrases that promise a point and never deliver one.
EMPTY_GESTURES = re.compile(
    r"\b(?:you know what i mean|if that makes sense|whatever|i don't know|"
    r"i dunno|or something|kind of thing|blah blah)\b",
    re.I,
)


def substance_score(text: str) -> dict:
    """Measure how much a quote stands on its own.

    Returns the raw counts so a rejection can explain itself rather than
    reporting an opaque score.
    """
    words = text.split()
    deictic = len(DEICTIC.findall(text))
    return {
        "words": len(words),
        "deictic": deictic,
        "deicticRatio": round(deictic / max(1, len(words)), 3),
        "namesSubject": bool(NAMES_A_SUBJECT.search(text)),
        "carriesClaim": bool(CARRIES_A_CLAIM.search(text)),
        "emptyGestures": len(EMPTY_GESTURES.findall(text)),
    }


def repeated_sentence_note(text: str) -> str | None:
    """Flag an identical sentence said twice in a row.

    A speaker really does repeat themselves for emphasis, and whisper really
    does loop on sparse audio — from text alone the two are indistinguishable.
    Cutting the repeat would edit a quote that might be accurate; keeping it
    silently ships a possible artifact. So the card keeps the words and the
    reviewer gets told to listen, which is what the clip is for.
    """
    sentences = [s.strip().lower() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    for index, later in enumerate(sentences):
        b = re.sub(r"^(?:but|and|or|so)\s+", "", later).rstrip(".!?")
        if not b or len(b.split()) < 3:
            continue
        # Three back, not one. Card 6 of George's deck of 30 October 2026 says
        # "We are literally all friends." at positions 1 and 4 — an exact repeat,
        # missed because only adjacent sentences were ever compared.
        for earlier in sentences[max(0, index - 3):index]:
            a = re.sub(r"^(?:but|and|or|so)\s+", "", earlier).rstrip(".!?")
            # The repeat is often a trailing clause of the previous sentence
            # rather than a whole sentence: "...aren't great, but they just know
            # what they're doing. But they just know what they're doing."
            # Comparing the tail of the earlier sentence catches that; comparing
            # whole sentences missed it entirely.
            if a == b or a.endswith(b):
                return (
                    f"the line '{later.rstrip('.!?')}' appears twice in a row — "
                    "he may have repeated himself, or the transcriber may have "
                    "looped. Listen to the clip before posting."
                )
    return looped_phrase_note(text)


# Everything above needs a full stop to work with, and the cards that repeat
# worst have none: seven bodies on George's deck of 30 October 2026 are
# comma-spliced monologues with no ".", "?" or "!" in them at all, so the split
# produced one sentence, the comparison never ran, and card 1 shipped "i think
# you'd rather have brawk" three times.
#
# These two rules read tokens instead of sentences.

# A run has to be long enough that a speaker would not say it twice by accident.
# Six is the measured floor: at five it fires on real English anaphora — "this
# was not a bad result this was not a bad year" is pinned in test_language_model.
_LOOP_RUN = 6
# And the two copies have to be back to back. A phrase that returns later in the
# quote is rhetoric, not a loop: card 15's repeat is 40 tokens apart and card
# 22's is 16, and both read fine.
_LOOP_GAP = 2


def looped_phrase_note(text: str) -> str | None:
    """Flag a phrase said twice back to back, or a word stuttered in place."""
    tokens = re.findall(r"[a-z0-9']+", (text or "").lower())
    if not tokens:
        return None

    # A run of >= 6 tokens repeated almost immediately.
    positions: dict[tuple, list[int]] = {}
    for start in range(len(tokens) - _LOOP_RUN + 1):
        positions.setdefault(tuple(tokens[start:start + _LOOP_RUN]), []).append(start)
    for run, seen in positions.items():
        for first, second in zip(seen, seen[1:]):
            if second - first - _LOOP_RUN <= _LOOP_GAP:
                return (
                    f"the line '{' '.join(run)}' is repeated back to back — "
                    "he may have repeated himself, or the transcriber may have "
                    "looped. Listen to the clip before posting."
                )

    # A short group stuttered in place: "i, i, i, i" or "see how, see how, see how".
    for period in range(1, 6):
        begin = 0
        for start in range(len(tokens) - period + 1):
            if start + period < len(tokens) and tokens[start] == tokens[start + period]:
                matched = start + period - begin + 1
            else:
                begin = start + 1
                continue
            if matched >= period * 2.5 and matched >= 4:
                group = tokens[begin:begin + period]
                # "worse and worse and worse", "better and better", "more and
                # more" — emphasis every speaker uses, not a transcriber looping.
                if period == 2 and {"and", "or"} & set(group):
                    break
                return (
                    f"'{' '.join(group)}' is repeated on the spot — "
                    "he may have repeated himself, or the transcriber may have "
                    "looped. Listen to the clip before posting."
                )
    return None


# Explicit discussion of a different game. Generic competitive words such as
# "rank", "pro", "team", and "game" do not turn FIFA chat into VALORANT
# content; that exact card shipped because ON_TOPIC accepted all four.
OTHER_GAME = re.compile(
    r"\b(?:FIFA|EA\s*FC|League of Legends|Dota\s*2?|GTA\s*(?:V|5)?|"
    r"Minecraft|Apex(?: Legends)?|Overwatch\s*2?|Fortnite|Clash Royale|"
    r"PUBG|Rocket League|Marvel Rivals|Call of Duty|Warzone|mobile games?)\b",
    re.I,
)

# A cross-game comparison is still useful only when it literally anchors itself
# to VALORANT or VCT. Event/rank/map words are shared by other games: FIFA has
# champions, Apex has Masters, and generic names such as Haven are ambiguous.
# Another game's own vocabulary, for talk that never names the game. trent, 21 September: "If those heroes hadn't
# been meta he would have been even more broken", on "Techies surviving the TI meta". Dota, not VALORANT, and it
# passed because "meta" is a scene word. VALORANT says agents, never heroes.
OTHER_GAME_TERMS = re.compile(
    r"\b(?:heroes|hero pool|techies|roshan|aegis|invoker|pudge|the international|"
    r"mid lane|top lane|bot lane|laning|last hits?|creeps?|baron|dragon soul|summoners?)\b",
    re.I,
)
# Dota's world championship, written TI or TI12. Case-sensitive: "ti" in speech is not the event.
TI_EVENT = re.compile(r"\bTI\s?\d{0,2}\b")

# Another sport, which the game words never caught: ardiis on a Liverpool defender —
# "If he didn't have his height He might be one of the worst football players" — shipped
# on George's deck of 28 September 2026 because "players" is a scene word.
OTHER_SPORT = re.compile(
    r"\b(?:football|footballer|footballers|soccer|basketball|baseball|cricket|rugby|"
    r"golf|tennis|boxing|mma|ufc|nba|nfl|mlb|nhl|premier league|champions league|"
    r"la liga|serie a|bundesliga|formula\s?1|f1 (?:race|driver|team|season))\b",
    re.I,
)

VALORANT_SPECIFIC = re.compile(r"\b(?:VALORANT|VCT)\b", re.I)


# Words that make a quote about VALORANT or the VCT scene. A watchparty stream
# is hours of life chat around the match, and the model will happily surface a
# sharp take about YouTube monetisation that has nothing to do with the game.
ON_TOPIC = re.compile(
    r"\b(?:valorant|vct|val|champs?|champions|masters|kickoff|split|stage|"
    r"playoff|playoffs|bracket|seed|group|groups|lan|"
    r"team|teams|roster|rosters|org|orgs|player|players|pro|pros|igl|"
    r"coach|coaching|coached|sub|benched|signing|signed|"
    r"map|maps|round|rounds|pistol|eco|retake|postplant|post-plant|"
    r"site|sites|plant|defuse|spike|clutch|ace|entry|trade|"
    r"agent|agents|duelist|duelists|controller|initiator|sentinel|"
    r"aim|mechanics|util|utility|comp|comps|meta|strat|strats|default|"
    r"region|regions|emea|americas|pacific|china|apac|"
    r"scrim|scrims|ranked|radiant|immortal|rank|elo|"
    r"win|wins|won|lose|loses|lost|beat|beating|series|match|matches|game|games|"
    r"frag|frags|kill|kills|deaths|adr|acs|kd|stat|stats|"
    r"attack|defense|defence|aggro|aggressive|passive|tempo|"
    r"esports|tournament|crowd|caster|watchparty|"
    # The professional life around the game. The editor kept cards about
    # gambling and about balance as a gamer — those are scene commentary, not
    # off-topic life chat, and a filter that cut them would cost real material.
    r"gamer|gamers|gaming|streamer|streamers|stream|streaming|"
    r"career|retire|retired|retirement|burnout|discipline|practice|practise|"
    r"gambling|betting|sponsor|sponsorship|contract|salary|"
    r"audience|viewer|viewers|kick|twitch|subs|"
    r"prx|sen|nrg|g2|c9|100t|loud|mibr|furia|lev|kru|tl|fnc|kc|nav|bbl|fut|"
    r"drx|gen\.?g|t1|nsr|zeta|dfm|rrq|paper\s?rex|talon|boom)\b",
    re.I,
)


# Region names from ON_TOPIC are VALORANT talk only in company. "China" is a VCT region and also the country in a
# tangent about UK credit scores, which went out on the 22 September deck under Sideshow's name. The editor:
# "why was this a quote? useless info". A region name alone no longer makes a quote topical. Any other ON_TOPIC
# word does, and so does an agent, map or weapon (VALORANT_TERMS): "Americas have strength with the Phantom,
# Phoenix and Harbor" is a scene take. Everyday words like "team", "rank" and "map" were tried as weak too and
# would have cut 62 of the week's 236 cards, nearly all real takes, so they still count on their own.
WEAK_TOPIC = frozenset({"china", "pacific", "americas", "emea", "apac"})
VALORANT_TERMS = re.compile(
    r"\b(?:" + _AGENT_ALTERNATION + "|"
    r"ascent|abyss|bind|breeze|corrode|fracture|haven|icebox|lotus|pearl|split|sunset|summit|"
    r"vandal|phantom|operator|op|sheriff|ghost|classic|spectre|stinger|odin|ares|judge|bucky|marshal|marshall|outlaw|guardian|bulldog|frenzy|shorty|warden)\b",
    re.I,
)


# Streamers whose life outside the game is itself the story.
#
# The editor: "if tenz is showing something cool its still applicable, he's a
# big former valorant pro - so anything tenz lifestyle related is useful."
#
# TenZ's "FINALLY BACK HOME!!! *LIFE UPDATES*" stream produced zero cards —
# "valorant" appears once in 10,637 words, so the topicality gate rejected the
# whole thing. That was the gate working as written and the rule being wrong:
# for a name this size, a house tour IS content for a VALORANT audience.
#
# Kept deliberately small. This is not "big streamer" — it is "the audience
# follows this person, not just their opinions on the meta". Anyone added here
# gets their off-topic material through, which is exactly what nobody wants
# from a mid-tier account.
LIFESTYLE_STREAMERS = {"tenz"}

# Life content that is genuinely interesting: what they own, where they live,
# what they are doing next. NOT a licence for the hard blocks — family, faith,
# health and minors are still refused in editorial.py, and a "life update"
# stream is exactly where those come up.
LIFESTYLE_TOPIC = re.compile(
    r"\b(?:house|home|apartment|move|moved|moving|city|country|"
    r"setup|desk|monitor|keyboard|mouse|pc|rig|room|studio|"
    r"car|drive|driving|travel|trip|flight|hotel|"
    r"food|cook|cooking|eat|restaurant|coffee|"
    r"dog|cat|pet|"
    r"shoes|clothes|fit|watch|collection|shelf|award|trophy|"
    r"content|youtube|video|vlog|editing|camera|"
    r"schedule|routine|sleep|gym|training|hobby|hobbies|"
    r"money|bought|buy|expensive|worth|paid)\b",
    re.I,
)


def names_the_game(text: str, speaker: str = "") -> str:
    """An agent, map or gun, another player, or a team: VALORANT on its own.

    ON_TOPIC is everyday scene words ("team", "map", "pro"), so a take that only
    NAMES things was dropped as not about VALORANT. Measured 8 December 2026 on
    the week's batches: 316 off-topic drops, 223 of them naming an agent, map,
    gun, player or team, among them OXY's "How we got Robin, Kostya, and Fnatic.
    They suck now", Cane's "I'd take Timotino over Alch right now" and Sideshow
    on the Hush nerf. George, 25 November: "we like players talking about
    whether champions are broken, or other players, or other teams".

    Regions stay out on purpose: "China" alone is still the UK credit-score
    tangent of 22 September. A team counts only when the transcript writes it
    as a name (any capital letter), so "I envy you" is not Envy, and "haven't"
    is not the map Haven.
    """
    for hit in VALORANT_TERMS.finditer(text):
        if not re.match(r"['\u2019]t\b", text[hit.end():hit.end() + 3]):
            return "names an agent, map or gun"
    try:
        from topic import _team_patterns
        if _names_a_player(text, speaker):
            return "names another player"
        for pattern in _team_patterns():
            if any(not hit.group(0).islower() for hit in pattern.finditer(text)):
                return "names a team"
    except Exception:  # a roster read must never decide a card on its own
        pass
    return ""


# A number with a unit on it ("10k steps", "1hp") is a quantity, whatever handle it also spells.
_QUANTITY = re.compile(r"\d+[a-z]{0,2}", re.I)


def _names_a_player(text: str, speaker: str = "") -> str:
    """Another player's handle, used as a name, that cannot also be an everyday word.

    editorial.named_player_handles reads "<handle>'s" as a possessive, which is
    right for a card already known to be about VALORANT and wrong here: the
    roster has players called Let, Life, nobody and nothing, and "Let's be
    honest" fired this rule in 286 of 5,407 random stretches of the week's chat
    that named nothing else. So a handle that is also an English word
    (editorial.HANDLES_THAT_ARE_WORDS) does not count here, nor does one shaped
    like a quantity (10K, 1hp), nor any of the speaker's own names.
    """
    from editorial import HANDLES_THAT_ARE_WORDS, find_person, named_player_handles

    login = (speaker or "").strip().lower()
    mine = {login}
    try:
        from image_roster import HANDLE_ALIASES
        if HANDLE_ALIASES.get(login):
            mine.add(HANDLE_ALIASES[login].lower())
    except Exception:  # an alias table is a convenience, never a reason to fail
        pass
    for name in list(mine):
        me = find_person(name) if name else None
        if me:
            mine |= {me.handle.lower(), *(a.lower() for a in me.aliases)}
    for handle in sorted(named_player_handles(text)):
        low = handle.lower()
        if low in mine or low in HANDLES_THAT_ARE_WORDS or _QUANTITY.fullmatch(low):
            continue
        return handle
    return ""


def is_off_topic(text: str, lead_in: str = "", streamer: str = "") -> tuple[bool, str]:
    """True when a quote is not about VALORANT or the scene.

    Streamers talk about everything for hours. The model found real takes about
    faceless AI YouTube channels, gym habits, and sleep quality — all sharp,
    all standalone, none of them about VALORANT. On a VALORANT quote account
    they are noise, and three near-identical YouTube-monetisation cards from one
    stream is worse than noise.

    Deliberately generous: one topical word anywhere in the quote or the lead-in
    is enough, unless it is only a region name (WEAK_TOPIC), which needs an agent,
    map, weapon or another topical word beside it. The cost of dropping a real VALORANT take is far
    higher than the cost of letting a borderline one through to human review.

    For a LIFESTYLE_STREAMERS name the bar is different again. The audience
    follows TenZ himself, so what he is doing, buying, or showing off is
    material whether or not the game comes up. His house-tour stream produced
    nothing under the old rule.
    """
    haystack = f"{lead_in} {text}"
    other_game = (OTHER_GAME.search(haystack) or OTHER_GAME_TERMS.search(haystack)
                  or TI_EVENT.search(haystack) or OTHER_SPORT.search(haystack))
    if other_game and not VALORANT_SPECIFIC.search(haystack):
        return True, (f"explicitly about {other_game.group(0)} rather than "
                      "VALORANT or the VCT scene")
    hits = {m.group(0).lower() for m in ON_TOPIC.finditer(haystack)}
    if hits - WEAK_TOPIC or (hits and VALORANT_TERMS.search(haystack)):
        return False, ""
    if names_the_game(haystack, streamer):
        return False, ""

    if streamer.strip().lower() in LIFESTYLE_STREAMERS:
        if LIFESTYLE_TOPIC.search(haystack):
            return False, ""
        return True, "off-topic even for a lifestyle stream"

    return True, "not about VALORANT or the VCT scene"


def is_mood_without_example(text: str, lead_in: str = "") -> tuple[bool, str]:
    """True when a quote is a feeling with nothing to look at.

    The editor rejected this twice in the same words: "this has no info, what
    is the example? we aren't describing anything here."

        "This is why I'm washed up as fuck. Right here. These kids are way
        ahead of me."

    It names a subject (himself), states a view, and is evergreen, so every
    other filter passes it. What it lacks is anything a reader could picture:
    no team, no player, no number, no named thing. A self-assessment with no
    evidence attached is a mood, not a take.

    Only applies to self-directed quotes. "PRX are overheating" is also a
    judgement, but it is about someone else and can be checked.
    """
    lowered = text.lower()
    about_self = re.search(
        r"\b(?:i'm|i am|im|my|me|myself|i've|i have|i)\b", lowered
    ) is not None
    if not about_self:
        return False, ""

    # Anything concrete rescues it: a number, or a proper noun that is not just
    # a sentence-initial capital. Splitting into sentences first is what makes
    # "This is why..." and "Right here." stop counting as named things.
    if re.search(r"\d", text):
        return False, ""
    combined = f"{lead_in}. {text}"
    for sentence in re.split(r"(?<=[.!?])\s+", combined):
        words = sentence.split()
        for word in words[1:]:  # skip the sentence-initial capital
            bare = word.strip(".,!?;:\"'")
            if len(bare) > 1 and bare[0].isupper() and bare.lower() not in {
                "i", "i'm", "i've", "id", "im", "valorant"
            }:
                return False, ""

    feeling = re.search(
        r"\b(?:washed|washed up|done|finished|over|old|slow|bad at|terrible at|"
        r"trash|cooked|fell off|falling off|not good|can't do|cannot do|"
        r"left me|came back|gave up|quit|tired of|sick of)\b",
        lowered,
    )
    if feeling:
        return True, "a feeling about himself with no example attached"
    return False, ""


def ends_mid_sentence(text: str) -> tuple[bool, str]:
    """True when a quote stops in the middle of a thought.

    ardiis's card ended on "I don't think there's anyone better in" — the model
    cut the span one word short of the object. Every word is real so the
    verbatim check passes at 1.0, but the reader is left hanging. Completing it
    would mean inventing words; the honest move is to not ship it.
    """
    stripped = text.strip().rstrip('"\u201d')
    if not stripped:
        return False, ""
    last = stripped.split()[-1].lower().strip(".,!?;:")
    if stripped[-1] in ".!?":
        return False, ""
    if last in DANGLING_BEFORE_BREAK or last in TRAILING_INCOMPLETE:
        return True, f"ends on '{last}' — the thought is unfinished"
    return False, ""


@dataclass(frozen=True)
class BeatEvidence:
    """What a whole transcript can tell us about where the speaker's beats fall.

    Built once per transcript, because the question is about the transcriber,
    not about any one quote. A span with no full stop inside it means something
    quite different depending on whether full stops exist in the document at
    all.
    """

    #: Any of . ? ! anywhere in the transcript.
    punctuated: bool
    #: The word alignment reports real silence somewhere in the transcript.
    timed: bool

    @property
    def silent(self) -> bool:
        """The transcript marks no beats at all, by either route."""
        return not self.punctuated and not self.timed


def has_sentence_marks(text: str) -> bool:
    """True when a text carries any sentence-ending punctuation."""
    return any(mark in (text or "") for mark in ".?!")


def count_pause_breaks(
    word_times: Sequence[tuple[float, float]],
    threshold: float = PAUSE_BREAK_SECONDS,
) -> int:
    """How many times the speaker stopped long enough to start a new sentence.

    `word_times` is (start, end) per word, in order. Gaps are measured between
    one word's end and the next word's start, so a single word carries no gap
    and returns zero.
    """
    breaks = 0
    for (_, end), (start, _) in zip(word_times, word_times[1:]):
        if start - end >= threshold:
            breaks += 1
    return breaks


def beat_evidence(
    transcript_text: str,
    word_times: Sequence[tuple[float, float]] = (),
) -> BeatEvidence:
    """Read a transcript once and record what it can prove about beats.

    A transcript can be unpunctuated and still be perfectly usable, because
    whisper's word timestamps carry the pauses. It can also come back with
    neither: on the FNS clip of 30 September 2026 every one of the 297 word
    gaps was 0.0s except a single 0.1s, so the same audio that lost the
    punctuation also flattened the alignment. That case is recorded honestly as
    "no evidence" rather than being read as "he never paused".
    """
    return BeatEvidence(
        punctuated=has_sentence_marks(transcript_text),
        timed=count_pause_breaks(word_times) > 0,
    )


def reads_as_a_run_on(
    text: str,
    *,
    word_times: Sequence[tuple[float, float]] | None = None,
    evidence: BeatEvidence | None = None,
) -> tuple[bool, str]:
    """True when a quote is too long to carry with no sentence breaks.

    Card line beats come from the speaker's own punctuation. Transcription
    quality varies a lot by source — one stream came back 17.2% punctuated and
    another 7.6% — and on the sparse ones the model returns thirty-word spans
    with nothing to break on:

        "Kicks has gone from been someone who i think was almost purely in
        that supportive element like i'm the smokes guy i'm the throwing the
        paranoia guy to actually putting up positive stat lines"

    Every word is real, so verbatim checks pass and the auditor stays quiet.
    It is simply unreadable as a card. Better to drop it than to ship it or,
    worse, to invent punctuation the speaker never gave.

    That reasoning holds only while the punctuation is the SPEAKER'S. On 30
    September 2026 the same 83-second FNS clip was run four times and returned
    0, 1, 0 and 1 quotes; whisper-1 came back entirely lowercase with no full
    stop anywhere, and up to five candidates a pass died here. One of them was:

        "this is the first time their team is dead so they're not dipping in
        form anymore they're not looking for perfection they're trialing for
        other teams and therefore all their individual capabilities are going
        to be at their best"

    That is five complete statements. Nothing about it is a run-on except the
    transcript, and the TenZ clip from the same channel minutes later came back
    fully punctuated — so the fault was the transcriber's and the quote was
    made to pay for it. Pass `evidence` and the rail stops charging a quote for
    punctuation the document never had:

      * transcript punctuated — unchanged; absence of a mark in this span is a
        real signal, so count marks as before.
      * unpunctuated but timed — count the speaker's PAUSES in this span
        instead. None at all really is one unbroken breath, and is rejected.
      * neither — there is no evidence either way, so the rail cannot judge it
        and does not pretend to. Only NO_EVIDENCE_WORD_LIMIT applies, as a
        ceiling on unbroken text rather than as a run-on test.

    `word_times` is (start, end) per word of `text`, from the matched
    transcript tokens. Both arguments are optional: with neither, the original
    punctuation-only behaviour applies exactly.

    The reason always leads with a STABLE label before a colon — "no sentence
    break", "no pause", "no beats at all" — because the caller tallies
    rejections by reason and a word count in the key would give every dropped
    quote a bucket of its own.
    """
    words = text.split()
    if len(words) <= RUN_ON_WORD_LIMIT:
        return False, ""

    if evidence is not None and not evidence.punctuated:
        if evidence.timed:
            if count_pause_breaks(word_times or ()):
                return False, ""
            return True, (
                f"no pause: {len(words)} words with no silence anywhere in "
                "them — one unbroken breath, unreadable as a card"
            )
        if len(words) > NO_EVIDENCE_WORD_LIMIT:
            return True, (
                f"no beats at all: {len(words)} words, and the transcript "
                "marks none by punctuation or by pause — too long to carry "
                "unbroken"
            )
        return False, ""

    # Sentence-ending marks only: commas do not create a line beat.
    body = text.strip()[:-1] if text.strip() else ""
    # A period the transcriber dropped mid-clause is not a beat. "punish teams
    # that maybe. Have a permabands" reads as two broken fragments, not two
    # sentences, so a mark followed by a lowercase word or preceded by a
    # dangling conjunction does not count.
    real_breaks = 0
    for match in re.finditer(r"[.!?;:]", body):
        after = body[match.end():].lstrip()
        before = body[:match.start()].rstrip().split()
        if after and after[0].islower():
            continue
        if before and before[-1].lower() in DANGLING_BEFORE_BREAK:
            continue
        real_breaks += 1
    if real_breaks == 0:
        # A mark is not the only thing that breaks a line. compose_card also
        # breaks unpunctuated speech on its CAPITALISATION, and this rail was
        # rejecting quotes the card then went on to break cleanly: of 65
        # run_on-rejected samples saved from four real VODs, 34 split into
        # three or more readable lines. "I don't think Nongshim needs a change
        # / Take whatever you want Next year is a completely different format
        # / We don't even know who's going to be partnered" is three
        # statements, and the card shows them as three.
        #
        # So the question is not "did the transcriber leave a full stop" but
        # "can this be broken at all" — the same principle as standing the
        # rail down on a document that never had punctuation, applied to the
        # evidence the composer actually uses.
        if _composer_can_break(text):
            return False, ""
        return True, (
            f"no sentence break: {len(words)} words — unreadable as a card"
        )
    return False, ""


def _composer_can_break(text: str) -> bool:
    """Will the card show this quote as a proper multi-line card?

    Asks the composer's own splitter, so the rail cannot reject text the card
    visibly breaks. The floor is MIN_LINES, not two, and that matters: the
    Kicks run-on splits in two at a mid-clause "i think" ("...someone who / i
    think was almost purely in that supportive element...") which is a false
    break, and two lines is not a card here anyway. Demanding the full three
    keeps the rail's verdict and the deck's format the same question.
    """
    import editorial as _ed
    try:
        beats = _ed.split_into_beats(text, max_beats=_ed.beat_budget(text))
    except Exception:
        return False
    return len(beats) >= MIN_LINES


def unpunctuated_card_note(text: str, evidence: BeatEvidence | None) -> str | None:
    """Warn the reviewer that a card will render as one block, and why.

    A quote the rail now lets through on a transcript with no punctuation has
    no paragraph beats for compose_card to use, so it ships as a single
    unbroken paragraph. George reads every card; the rule in this codebase is
    that he is given more, not fewer, so the missing beats are stated rather
    than hidden.
    """
    if evidence is None or evidence.punctuated:
        return None
    if has_sentence_marks(text) or len(text.split()) <= RUN_ON_WORD_LIMIT:
        return None
    return (
        "the transcriber returned this stream with no punctuation at all, so "
        "the card has no line breaks and no capitals of its own. Listen to the "
        "clip and add the beats before posting."
    )


# ------------------------------------------------------- the source register
#
# Whether a second microphone is in the audio is a fact about the SOURCE, not
# about the words, and the rail below used to assert it from a question mark
# alone. attribution.is_watch_party is the register this codebase already
# keeps for that question — it is what inverts the burden of proof on a
# #VCTWatchParty — and a title's own "w/", "duo", "ft." or "interview" credit
# is the same kind of evidence for a party. Shape, not topic: no esports
# vocabulary appears here, so the register cannot be fooled by what the stream
# happens to be about.
#
# Measured over the 445 distinct (login, title) pairs in the 530 candidate
# work files: 99 titles are watch parties, 14 more declare a second mic
# ("100T DUO GRINDING RANKED w/ ASUNA", "SEN ss2johnqt // duo w/ oxydize",
# "COACH 5 STACK SUPERTEAM w/ sliggy neil weber doombros"), and the rest are
# solo. This is deliberately NOT a per-login list: a streamer is co-hosted on
# the VODs where his own title says he is, not for ever.
SECOND_MIC_TITLE = re.compile(
    r"\bw/\s*\S|\bwith\s+@|\bduos?\b|\btrio\b|\b\d\s*stack\b|"
    r"\bft\.?\s*\S|\bfeat(?:uring)?\.?\s*\S|\bco-?host\b|"
    r"\bpodcast\b|\binterview\b|\bguests?\b",
    re.I,
)


def source_register(stream_title: str) -> tuple[str, str]:
    """Is a second microphone in this source's audio: "second_mic"/"solo"/"unknown".

    "unknown" is the honest answer when no title reached the rail, and it is
    not the same answer as "solo": a caller that forgets to pass the title is
    told so on the card instead of quietly receiving the solo verdict.
    """
    title = str(stream_title or "").strip()
    if not title:
        return "unknown", ""
    # A co-stream is read off the register attribution already keeps. If that
    # module cannot be imported the title test below still stands on its own:
    # giving up here would answer "unknown" for every card and put the old
    # noise straight back.
    try:
        from attribution import is_watch_party
    except Exception:          # pragma: no cover - attribution always imports
        is_watch_party = None
    if is_watch_party is not None and is_watch_party(title):
        return "second_mic", "this VOD is a co-stream, so the broadcast is in the audio"
    declared = SECOND_MIC_TITLE.search(title)
    if declared:
        return "second_mic", f"the title declares a second mic ({declared.group(0).strip()!r})"
    return "solo", "a solo stream by its own title"


def self_answered_question(text: str) -> tuple[str, str] | None:
    """The first punctuated question with speech after it, and that speech."""
    body = str(text or "").strip()
    parts = [p for p in re.split(r"(?<=[.!?])\s+", body) if p.strip()]
    if len(parts) < 2:
        return None
    for index, part in enumerate(parts[:-1]):
        if part.rstrip().endswith("?"):
            return part.strip(), parts[index + 1].strip()
    return None


def swallowed_question_note(text: str, stream_title: str = "") -> str | None:
    """Warn when a quote may contain the interviewer's question, not the speaker's.

    These transcripts carry no speaker markers, and asking for three sentences
    makes a span more likely to cross a turn. Two of 26 measured cards opened
    on a question the HOST asked: "What makes brawk so good? / Why is he not
    highly rated by the community? / The community does highly rate brawk" is
    a question and an answer by two different people, bylined to one.

    This NOTES rather than rejects, deliberately. A speaker asking his own
    question and answering it is ordinary speech ("Why is that? Because they
    overheat"), and no text rule separates the two reliably — the last attempt
    to gate on a signal this weak reached 40% precision against a 19% base
    rate. George reads every card, so the cheap and honest move is to point at
    it. A question that is the LAST thing said is left alone: there is no
    answer after it, so nobody else has spoken.

    It needed a second route. Asking for a "?" means this rail can only see a
    question the transcriber punctuated, and on George's deck of 15 October
    2026 it got the answer exactly backwards: it fired on card 5 ("This agent
    is so shit. What does my agent even do?"), which is johnqt asking his own
    question and a card the desk wanted, and said nothing about cards 2, 9 and
    11, which really are two voices:

        card 9  "...that's not the same time for them though is it / Well yeah
                 but it's the same shit though"      (zellsis and someone else)
        card 11 "Thoughts on the map change You like them Nope"  (chat, read out)
        card 2  "Just pick your poison brother Why are you guys getting excited"

    None of those three carries a single "?" — whisper returned all three
    streams unpunctuated. crosses_a_speaker_turn reads the clauses instead, and
    only counts a "you" that is aimed at somebody, because the generic "you"
    that means "one" is all over the approved cards.

    Measured over the 339 batches in the state bucket, 15 October 2026: the new
    route fires on 46 of 3240 accepted quotes (1.4%). Reading all 46, about
    half are real turn crossings and about half are the speaker's own
    rhetorical question to chat ("What do you bet against Nongshim? They're
    literally the best team in the world"). That is far too thin to reject on —
    it is the same trap as the overlap gate, which the sweep that followed
    found 81% wrong — so it stays a note, and the note names the question and
    the answer so George can settle it by eye.

    THE PUNCTUATED ROUTE WAS NOT A ROUTE. It fired on any non-final sentence
    ending in "?" — no second person, no answer, no source — and then asserted
    "a host that is usually two people talking", which is a claim about the
    CHANNEL that nothing in the text can support. Measured over the 4,748
    stored cards in the 530 candidate work files, 4 November 2026:

        fires on                                      accepted   rejected
        punctuated "?"                                442/4,707   801/13,814
        crosses_a_speaker_turn (the shape route)       175/4,707   396/13,814

    It fires MORE often on quotes the desk ACCEPTED (9.4%) than on quotes it
    threw away (5.8%), which is the signature of a rail measuring "this is a
    take with a question in it" rather than a turn crossing. Of the 321
    accepted spans it flagged that the shape route does not, 282 (88%) carry
    none of the three second-voice tells this file already knows — no "you"
    aimed at anybody, no tag question, no bare "Nope" answering — and 0 carry
    any attribution.CONVERSATION tell. 190 of the 281 notes actually stored on
    cards sit on a title the register below calls solo, so the sentence was
    false on its face (68 are on an outright watch party and 23 more on a
    title that declares a duo or a stack); and reading the real transcript
    window around all 281,
    attribution.check_card finds anything at all to say about the voice on 25.

    On the deck George pasted on 4 November it fired on 13 of 72 cards — 12
    through this punctuated route and one through the shape route — including
    ardiis's "CS 2 is so shit, bro. So shit. Why? Because CS GO is 10 times
    the game CS 2 will ever be" and tarik's "So help me God, they nerfed the
    Odin now? I'll legit freak out" — one voice each, on ranked and chatting
    titles. Of the 27 candidates in that run carrying the note, 5 are
    corroborated by the shape route, 2 are on a title that declares a duo, and
    20 are a solo streamer answering his own question, which is the format.

    So: the shape route speaks FIRST — it used to be shadowed, and the 121
    accepted spans that trip both routes all got the weaker sentence, which
    names no answer — and the co-host claim is only made when the SOURCE
    REGISTER says a second microphone is in this audio. Across the 4,748
    stored cards that takes the co-host sentence from 442 to 111, every one of
    the 111 on a title that is a co-stream (99 of the 445 titles) or declares
    a duo, a stack or an interview (14). The number of cards carrying a
    two-voice warning WITH evidence rises from 55 to 176. 210 cards lose a
    note; all 210 are the punctuation-only claim on a solo title and none of
    them carried the shape route's wording, and no card gains a note it did
    not have. On the 3-4 November batches the 27 stored notes become 5 shape
    notes, 2 register notes and 20 silences.

    Not rejecting, still: 1 plausible case in the newest run is a bare
    "Which guy? Which guy? Stalker." on a solo title, which only the window
    can settle. Extending the shape route to fire on any bare yes/no answer
    would reach 24 more accepted spans and almost all of them are the streamer
    answering his own chat ("Do I think MiniBoo is good enough for Tier 2?
    Yes, obviously"), so that bound was measured and left out.
    """
    body = str(text or "").strip()
    if not body:
        return None
    pair = self_answered_question(body)
    crossed, why = crosses_a_speaker_turn(body)
    if crossed and pair is None:
        return (
            f"this may be two people, not one: {why}. The transcriber left no "
            "question mark to go on, so listen to the clip and check nobody "
            "else is speaking before posting."
        )
    if crossed:
        # The mark IS there on these spans, so do not tell George it is
        # missing. That sentence was written for the unpunctuated route, and
        # 121 of the 176 notes this rail emits are these spans: reading "the
        # transcriber left no question mark" on a card that carries a "?" is
        # the same kind of unfounded claim this change exists to remove.
        return (
            f"this may be two people, not one: {why}. Read the question with "
            "the answer and check who asked before posting."
        )
    if pair is None:
        return None
    question, answer = pair
    register, register_why = source_register(stream_title)
    if register == "solo":
        # A solo streamer reading a question aloud and answering it is the
        # dominant format on these channels, not a second speaker.
        return None
    if register == "second_mic":
        return (
            "this quote asks a question and then answers it, and "
            f"{register_why} — {question[:60]!r} answered by {answer[:40]!r}. "
            "Check who asked before posting."
        )
    return (
        "this quote asks a question and then answers it "
        f"({question[:60]!r} answered by {answer[:40]!r}), and no stream title "
        "reached this rail, so the desk cannot tell whether this source has a "
        "second microphone. Check who asked before posting."
    )


# ---------------------------------------------------------------- one voice
#
# George's deck of 15 October 2026 shipped four cards that are not a quote at
# all. Two shapes, and they need different answers:
#
#   Card 7 (subroza, on Riot's anti-cheat) stops being an opinion halfway
#   through and becomes live comms to his team: "They're not doing shit dude,
#   every fucking game is shit / Alright guys get up / Get the AWP man, get the
#   AWP / I fucking hate that shit". The AWP has nothing to do with anti-cheat.
#
#   Cards 9 and 11 (zellsis) and card 2 (subroza) cross a speaker turn: a chat
#   question read aloud and answered, or two people talking published as one
#   quote.
#
# The first shape can be proved from the words and is REJECTED below. The
# second cannot, and is NOTED by swallowed_question_note instead — see the
# measurement in its docstring.


def speech_clauses(text: str) -> list[str]:
    """Split stream speech into clause-ish beats.

    Whisper hands these transcripts capitals and almost no terminators, so a
    clause boundary is a terminator OR a capitalised word mid-line. Counting
    only terminators finds one clause in a 60-word zellsis span and sees
    nothing at all.

    An ALL-CAPS token is not a boundary, because team names (NRG, PRX, EDG,
    G2) are written that way and would split every card about a team. A
    capitalised player name still over-splits, which costs this rail recall
    and never costs it precision: a command cut away from its object stops
    matching, so the quote survives.
    """
    body = re.sub(r"\s+", " ", str(text or "").strip())
    if not body:
        return []
    out: list[str] = []
    for segment in re.split(r"(?<=[.!?])\s+", body):
        buf: list[str] = []
        for word in segment.split():
            if buf and len(buf) >= 2 and re.match(r"^[A-Z][a-z']", word):
                out.append(" ".join(buf))
                buf = [word]
            else:
                buf.append(word)
        if buf:
            out.append(" ".join(buf))
    return [c for c in out if c.strip()]


# Verbs a player barks at his team inside a live round.
_COMMAND = (
    r"get|grab|pick|take|drop|buy|save|push|go|rush|rotate|hold|swing|peek|"
    r"jiggle|plant|defuse|flash|smoke|molly|wall|res|revive|watch|cover|"
    r"clear|boost|lurk|dash|send"
)

# Complements that only exist inside a live round. Weapons, utility, and the
# positions players call.
#
# Generic adverbs were tried here and had to come out. "in", "out", "back",
# "up" and "around" turned ordinary speech into comms: "Back in my days,
# brother" (subroza, on GPU prices) and "Just go back to rushing bombsites"
# (shanks, on T1's defaults) both matched, and neither is a command.
_ROUND_OBJECT = (
    r"awp|op|operator|vandal|phantom|sheriff|ghost|classic|spectre|judge|"
    r"bucky|odin|ares|marshal|marshall|outlaw|bulldog|guardian|frenzy|shorty|"
    r"stinger|spike|ult|ultimate|flash|flashes|smoke|smokes|molly|mollies|"
    r"wall|orb|util|utility|armor|armour|shield|shields|creds|bomb|defuse"
)
_ROUND_POSITION = r"mid|site|long|short|heaven|flank|spawn|main|lurk|rafters|nest"

# Fillers and vocatives that can sit in front of a command.
#
# This scene uses "bro", "man", "guys" and "chat" as SENTENCE-FINAL particles,
# not as vocatives, so they are allowed here as lead-in noise and are never
# themselves the signal. An earlier version keyed on a nearby vocative and
# fired on 38 of 3240 real cards, of which about three were commands:
# "I wonder how that one's going to turn out bro", "the teams just need to get
# better man", "They need to get rid of this agent, bro".
_COMMS_LEAD = (
    r"(?:alright|all right|ok|okay|right|yo|hey|come on|just|and|so|but|now|"
    r"dude|bro|man|guys|boys|brother|chat|please)"
)
_COMMS_DET = r"(?:the\s+|a\s+|my\s+|your\s+|his\s+|that\s+|this\s+|some\s+|me\s+(?:a|the)\s+)?"

# A clause-initial command with a round object: "Get the AWP man", "push mid".
_LIVE_COMMS = re.compile(
    rf"^\s*(?:{_COMMS_LEAD}[,\s]+){{0,2}}"
    rf"(?:{_COMMAND})\s+{_COMMS_DET}"
    rf"(?:(?:{_ROUND_OBJECT})|(?:{_ROUND_POSITION}))\b",
    re.I,
)

# "Alright guys get up" — telling a downed teammate to stand. A fixed comms
# phrase, and the one place a bare adverb is allowed, because "get up" has no
# innocent reading inside a span of opinion.
_GET_UP = re.compile(rf"^\s*(?:{_COMMS_LEAD}[,\s]+){{0,3}}(?:get|stand)\s+up\b", re.I)

# ------------------------------------------------- comms that is not a command
#
# Everything above looks for an IMPERATIVE. George's deck of 15 October 2026
# shipped two more comms splices that are not imperative at all, so none of it
# fired:
#
#   card 4 (zellsis, on Skye): "Sky is just the most broken, broken agent in
#   the game, possibly. / Droning, droning, not breaking. / It's on me, it's
#   on me." The middle beat is a bare callout — the round narrated in gerunds.
#
#   card 8 (zellsis, on the map pool): "We didn't say we were rushing / We
#   said we were contacting / ... And then I got pushed to mid". Two shapes
#   here: a player replaying a comms argument, and a player narrating what
#   happened to him in the round.
#
# What a round action is called when nobody is being told to do it. Deliberately
# the gerund, not the stem: the stem is _COMMAND above and is handled there, and
# admitting stems here would make "I rush site every time" — an opinion about
# how he plays — look like comms.
_ROUND_ACTION = (
    r"droning|rushing|pushing|contacting|rotating|planting|defusing|flashing|"
    r"smoking|mollying|walling|lurking|peeking|swinging|jiggling|boosting|"
    r"clearing|holding|saving|trading|baiting|anchoring|retaking|dashing|"
    r"reviving|breaking|crossing|entrying|refragging"
)

# Words that carry no content of their own and so cannot keep a clause out of
# the bare-callout class below.
_CALLOUT_FILLER = frozenset(
    "not no and or just like the a is it im i'm we they he she there here".split()
)

# "Droning, droning, not breaking." — a clause with nothing in it but round
# actions. This is the tightest rail in the file on purpose: a quote is the
# speaker's stance about the game, and a beat with no subject, no verb tense
# and no stance is not a stance, it is the round. Two content words minimum,
# because a lone "Rushing" is as likely to be a fragment of ordinary speech.
_BARE_WORD = re.compile(r"[A-Za-z']+")
_IS_ROUND_ACTION = re.compile(rf"^(?:{_ROUND_ACTION})$", re.I)


def _is_bare_callout(clause: str) -> bool:
    # The floor is two CONTENT words, which is what the paragraph above says
    # and what the first version of this did not do: it counted every word, so
    # any filler in front of a lone action cleared the bar. "Just rushing",
    # "No rushing", "Not holding", "I'm trading" and "Like, it is just
    # trading" all read as comms on one content word. Measured below: this is
    # the whole hole, and closing it costs nothing on the real defect, whose
    # content words are droning/droning/breaking.
    content = [w for w in _BARE_WORD.findall(clause)
               if w.lower() not in _CALLOUT_FILLER]
    if len(content) < 2:
        return False
    return all(_IS_ROUND_ACTION.match(w) for w in content)


# Where a player can be pushed to inside a round. Deliberately NOT
# _ROUND_POSITION, which this rail used to borrow: that set carries "main",
# for the "A main" callout, but bare "main" is also the main ROSTER, and
# roster moves are the desk's own subject. "I got moved to main", "We got
# promoted to main" and "I was benched to main" all read as a narrated round
# on the borrowed set. "long" and "short" come out for the same reason — "a
# long, long time" runs through the good cards — and neither buys any recall
# here. The callout sense of "main" only ever appears as A/B/C main, which has
# no roster reading, so that form stays.
_NARRATED_POSITION = r"mid|site|heaven|flank|spawn|rafters|nest|[abc]\s+main"

# "And then I got pushed to mid" — the speaker narrating what the round did to
# him, in the middle of talking about something else. Requires the round
# POSITION as well as the verb, which is what keeps "I got dropped from the
# team" and "we got pushed around all series" out of it.
_ROUND_SELF_NARRATION = re.compile(
    rf"^\s*(?:and\s+|then\s+|so\s+|but\s+){{0,2}}(?:i|we)\s+"
    rf"(?:got|get|just\s+got|was|were)\s+\w+ed\s+"
    rf"(?:to|on|into|out\s+of|off)\s+(?:the\s+)?(?:{_NARRATED_POSITION})\b",
    re.I,
)

# "We didn't say we were rushing" / "We said we were contacting" — the comms
# argument itself, quoted. Needs both the reporting verb and a round action,
# so "I said their defaults were bad" stays a take.
# The ".*" this used to carry between the reporting verb and the round action
# admitted any clause with an esports gerund anywhere in it, and five of the
# gerunds above — trading, holding, saving, breaking, crossing — are ordinary
# roster and contract vocabulary. "They said they were trading aspas", "He
# said they were holding onto him for a year", "He told me they were saving
# him for Champions" and "They said they were breaking the record" are all
# transfer news and all read as comms. The corpus has one real span a single
# token away from this: coachmini's "Like I said yesterday I think they need
# some ideas to fall back on their attack side when things are breaking"
# (c-coachmini-2895006027.json), which survives only because "Like" happens to
# sit in front of the anchor.
#
# Two bounds replace the ".*", and the defect needs neither relaxed:
#   - the reported speech FRAME must follow the reporting verb directly —
#     a pronoun and "was"/"were", as in "we were rushing";
#   - the round action must END the clause, give or take a bare round object
#     or position ("I said I was rushing B"). "trading aspas", "holding onto
#     him for a year" and "breaking the record" all carry a tail that is
#     neither, which is exactly what tells transfer news from comms.
_REPORTED_COMMS = re.compile(
    rf"^\s*(?:and\s+|but\s+|so\s+)?(?:i|we|he|they)\s+"
    rf"(?:said|didn'?t\s+say|told|was\s+saying|were\s+saying)\s+"
    rf"(?:me\s+|him\s+|her\s+|them\s+|us\s+|you\s+)?"
    rf"(?:i|we|he|they|you)\s+(?:was|were|am|are)\s+"
    rf"(?:{_ROUND_ACTION})"
    rf"(?:\s+(?:the\s+|a\s+)?(?:{_ROUND_OBJECT}|{_NARRATED_POSITION}))?"
    rf"[\s,.!?]*$",
    re.I,
)

# The register a card is supposed to be in: the speaker asserting something.
_OPINION_CLAUSE = re.compile(
    r"\bi think\b|\bi feel\b|\bi hate\b|\bi love\b|\bi'?m\b|\bi don'?t\b|"
    r"\bhonestly\b|\bgenuinely\b|\bi believe\b|\bi reckon\b|"
    r"\bthey'?re\b|\bit'?s\b|\bis so\b|\bare so\b|\bthe worst\b|\bthe best\b",
    re.I,
)


def _comms_kind(clause: str) -> str:
    """What kind of comms this clause is, or "" when it is not comms at all.

    The kind is carried into the rejection line so the editor can see which
    rail fired without reading this file.
    """
    if _LIVE_COMMS.search(clause) or _GET_UP.search(clause):
        return "a command to a teammate"
    if _is_bare_callout(clause):
        return "a round callout"
    if _ROUND_SELF_NARRATION.search(clause):
        return "the speaker narrating his own round"
    if _REPORTED_COMMS.search(clause):
        return "a comms argument quoted back"
    return ""


def _is_live_comms(clause: str) -> bool:
    return bool(_comms_kind(clause))


def crosses_into_live_comms(text: str) -> tuple[bool, str]:
    """True when a span of opinion also contains a command to a teammate.

    The card is meant to be one person saying one thing. Card 7 of the 15
    October 2026 deck is a rant about Riot's anti-cheat with two rounds of
    comms wedged into the middle of it, and every word verifies, so the
    auditor stays quiet and the reader gets a card about an AWP.

    A CROSSING is required, not just a command. "Go back to B and never touch
    this damn site ever again" (sideshow, on EDG's A site) is the whole quote:
    rhetorical advice to a team he is watching, one register, no crossing, and
    a good card. Requiring a command clause AND an opinion clause in the same
    span is what separates the two, and it is the whole reason this rejects
    rather than notes.

    Measured over the 339 batches in the state bucket, 15 October 2026:
    1 of 3240 accepted quotes (card 7, the defect) and 0 of 10,395 rejected
    samples. No false positive in 13,635 real spans. On this deck it rejects
    card 7 and nothing else; cards 1, 3, 5, 6, 8 and 10 are untouched, and so
    are cards 2, 9 and 11, which are the turn-crossing shape and are noted by
    swallowed_question_note instead.

    Re-measured the same evening over every span in the bucket, after the
    three non-imperative rails above were added and then BOUNDED: 2,222 unique
    card texts from the 58 archived decks, 3,208 accepted-at-build quotes and
    10,181 rejected samples from all 357 candidate work files. 15,611 spans.

        rails                           shipped   accepted   rejected
        imperative only                 1/2,222    1/3,208    0/10,181
        + the three, unbounded          3/2,222    3/3,208    1/10,181
        + the three, bounded            3/2,222    3/3,208    0/10,181

    All three hits are the 15 October 2026 defects: cards 7, 10 and 12 of that
    deck. No false positive in 15,611 spans, and the one rejected-corpus hit
    the bounds give up ("It's like I'm playing fucking Abyss again Just
    rotating", c-zellsis-2889211184.json) was already rejected at build for
    no_substance, so it costs no card.

    The unbounded version measured clean only because this corpus holds no
    roster news. It rejected eleven of the near-miss shapes in
    test_roster_and_contract_takes_are_not_comms, including a realistic card
    built on a REAL coachmini clause, and that is what the bounds are for: a
    rail keyed on esports topic rather than on grammatical shape has a corpus
    for an alibi, not a defence. The near-misses the comments above record
    ("Back in my days, brother", "Just go back to rushing bombsites", "Go back
    to B and never touch this damn site ever again") stay clear, along with
    the 69 near-miss texts collected from the sweep of the archive.
    """
    clauses = speech_clauses(text)
    commands = [c for c in clauses if _is_live_comms(c)]
    if not commands:
        return False, ""
    opinions = [c for c in clauses if not _is_live_comms(c) and _OPINION_CLAUSE.search(c)]
    if not opinions:
        return False, ""
    return True, (
        f"live comms: {commands[0].strip()[:48]!r} is "
        f"{_comms_kind(commands[0])}, "
        f"not part of {opinions[0].strip()[:48]!r} — two things in one card"
    )


# ------------------------------------------------------- crossing a turn
#
# "you" is the problem word. Half of this scene's best takes use it to mean
# "one" — "You just get humbled sometimes" is an APPROVED card — so a quote
# only crosses a turn when the "you" is aimed at somebody. These are the
# frames where it means "one", checked before any address is counted.
_GENERIC_YOU = re.compile(
    r"\bif you\b|\bwhen you\b|\bwhenever you\b|\bonce you\b|\bbefore you\b|"
    r"\bunless you\b|\bthan you\b|\blike you\b|\bwhat you\b|"
    r"\byou just (?:get|have|gotta|end up|start|need)\b|"
    r"\byou know\b|\byou can tell\b|\byou see\b|\byou end up\b|\byou start\b|"
    r"\byou have to\b|\byou gotta\b|\byou need to\b|\byou never\b|"
    r"\byou always\b|\byou can'?t\b|\byou'?re like\b|"
    r"\byou don'?t (?:even )?(?:know|realise|realize|get)\b",
    re.I,
)
_SECOND_PERSON = re.compile(r"\byou\b|\byour\b|\byou guys\b|\by'?all\b", re.I)

_WH = r"what|why|how|where|who|whose|which|when"
_AUX = (
    r"is|are|was|were|am|do|does|did|can|could|will|would|should|shall|have|"
    r"has|had|ain'?t|don'?t|doesn'?t|didn'?t|can'?t|won'?t|wouldn'?t|"
    r"shouldn'?t|haven'?t|hasn'?t|isn'?t|aren'?t|wasn'?t|weren'?t"
)
# A clause that opens like a question, with or without the mark whisper lost.
_QUESTION_HEAD = re.compile(
    rf"^\s*(?:so|and|but|like|ok|okay|alright|well)?\s*(?:{_WH})\b"
    rf"|^\s*(?:{_AUX})\s+you\b",
    re.I,
)
# A tag question. Only another person can answer "is it" or "isn't he", so a
# tag with speech after it is two voices by construction.
_TAG_QUESTION = re.compile(rf"\b(?:{_AUX})\s+(?:it|he|she|they|you|we|i)\s*\??\s*$", re.I)
_TAG_THOUGH = re.compile(rf"\bthough\s+(?:{_AUX})\s+(?:it|he|she|they|you|we)\b", re.I)
# A bare yes/no opening the next clause. A rhetorical question gets answered
# with a statement; "Nope" and "No" answer somebody else's question.
_BARE_ANSWER = re.compile(
    r"^(?:nope|yep|yup|nah|no|yes|yeah|right|correct|exactly)\b", re.I)


def _addressed_second_person(clause: str) -> bool:
    """A "you" aimed at a listener rather than meaning "one"."""
    generic = [m.span() for m in _GENERIC_YOU.finditer(clause)]
    return any(
        not any(a <= m.start() < b for a, b in generic)
        for m in _SECOND_PERSON.finditer(clause)
    )


def crosses_a_speaker_turn(text: str) -> tuple[bool, str]:
    """True when a span looks like a question somebody ELSE answered.

    Two routes, both needing speech after the question so there is an answer
    in the span at all:

      * a clause aimed at a second person that is shaped like a question, or
        is followed by a bare "Nope"/"No"/"Yes";
      * a tag question, which nobody asks themselves.

    This is the signal behind cards 2, 9 and 11 of the 15 October 2026 deck.
    It does NOT reject — see swallowed_question_note for the measurement.
    """
    clauses = speech_clauses(text)
    for i, clause in enumerate(clauses[:-1]):
        following = clauses[i + 1]
        if _TAG_QUESTION.search(clause) or _TAG_THOUGH.search(clause):
            return True, (
                f"{clause.strip()[:52]!r} is a tag question, answered by "
                f"{following.strip()[:40]!r}"
            )
        if not _addressed_second_person(clause):
            continue
        shaped = bool(_QUESTION_HEAD.search(clause)) or clause.rstrip().endswith("?")
        if shaped or _BARE_ANSWER.match(following):
            return True, (
                f"{clause.strip()[:52]!r} is aimed at someone else and "
                f"{following.strip()[:40]!r} answers it"
            )
    return False, ""


# Words that only exist because the transcriber failed. A card containing one
# of these is not a selection mistake — the words on the page are not the words
# that were said, and no amount of good judgement upstream can fix that.
#
# VALORANT is the tell that matters: a stream about the game says its name
# constantly, so a stretch that renders it "Valerant" is a stretch the
# transcriber lost, and the sentence around it is usually mangled too.
#
# Every entry must be a spelling that CANNOT be correct. "Valorant" is the
# real word and is deliberately absent; an early version matched it via a
# loose character class and would have rejected true cards.
#
# "leviathan" was added here and REMOVED for the same reason: it is a real
# English word, and rejecting on it cost mixwell four cards in one night on a
# Spanish-language stream where the transcriber writes it constantly. It is
# handled by REPAIR instead (editorial.TEAM_MANGLINGS, corroborated), which is
# where an ambiguous form belongs. Rejection is for spellings with no innocent
# reading.
GARBLED_VOCABULARY = re.compile(
    r"\b(?:valerant|valarant|valorent|valorant e|volarant|balorant|valorente|"
    # "Valerance" and "Valence" appear in johnqt's and ardiis's transcripts
    # where the speaker said VALORANT. Neither is a word, so neither can be
    # what he actually said.
    r"valerance|valorance|valence(?= (?:is|was|has|players|pros))|"
    r"vandel|phantum|jettsie|sagemode|"
    r"jewelist|jewelists|duelist e|duallist|"
    r"leviatan s|"
    # "voicemand" for "voice-banned". Shipped in a shanks card reading "I'd
    # probably be voicemand every game" — no such word, and the meaning
    # (muted in voice chat) is only recoverable by guessing, so the card goes
    # rather than a repair.
    r"voicemand|voice mand|"
    r"imortal|ascendent)\b",
    re.I,
)

# A clause that cannot be parsed as English, because the transcriber dropped
# the words in the middle of it. "let me know nothing about X" is the shape:
# an imperative expecting an object, then a bare negation.
#
# Article and pronoun stutters ("the the best", "a a really") are NOT here.
# Real speech repeats constantly, and rejecting it would eat good cards to
# fix a rarer problem.
BROKEN_CLAUSE = re.compile(
    r"\b(?:let me know|tell me|makes me)\s+(?:nothing|no one|nobody)\b"
    r"|\b(?:he|she|they|we)\s+(?:is|are|was|were)\s+(?:is|are|was|were)\b"
    # A quantifier with nothing to quantify. "they have so much useful" ends on
    # an adjective where a noun belongs — the transcriber dropped the word.
    # This shipped in a published mixwell card and the editor flagged it as
    # broken English, correctly.
    r"|\b(?:so|too|very|much|more)\s+much\s+"
    r"(?:useful|good|bad|strong|hard|easy|nice|clean)\b"
    r"|\bso much\s+(?:useful|difficult|easy|strong|clean)\b"
    # A dangling possessive: "all his players, and they have" — "all his
    # players" is fine, but "all his players and they" joins two subjects with
    # no verb between them.
    r"|\ball\s+(?:his|her|their)\s+\w+,?\s+and\s+(?:they|he|she)\s+(?:have|has)\b"
    # "I need to, two weeks bro" — a modal or infinitive with its verb missing.
    # The editor called this one "wrong context": it reads as a considered
    # take about needing a break, and in the transcript it is mid-round tilt
    # with the sentence never finished.
    r"|\b(?:need|want|have|going|try|about)\s+to,\s*\w+\s+\w+\b"
    r"|\b(?:i|we|they)\s+need\s+to,\s"
    # "if I was lose" — a copula followed by a bare verb. English needs
    # "was losing" or "was to lose"; the transcriber dropped the inflection.
    # Shipped as a shanks card reading "I think if I was lose, I think I
    # would rage more off stream", which is not a sentence.
    r"|\b(?:was|were|is|are|am)\s+"
    r"(?:lose|win|play|go|come|make|take|do|say|get|run|know)\b",
    re.I,
)


# Names the transcriber reliably mangles, with the spelling the roster uses.
#
# These are repairs, not rejections: the lead-in is written by the model, not
# quoted from the stream, so fixing "Leviathan" to "Leviatán" changes no
# quoted words. Only spellings that cannot be correct belong here — the same
# bar as GARBLED_VOCABULARY. A quote body is never touched by this.
MANGLED_NAMES = {
    "leviathan": "Leviatán",
    "levitan": "Leviatán",
    "sentinals": "Sentinels",
    "karmine korp": "Karmine Corp",
    "team liquide": "Team Liquid",
    "fanatick": "Fnatic",
    "g-2": "G2",
    # Riot style the game's name in full caps and the desk follows suit.
    "valorant": "VALORANT",
    # The transcriber hears the NRG player "brawk" as an English name.
    "brock": "brawk",
    # KC is Karmine Corp. johnqt says "good luck to KC and him at champs" and
    # the transcriber renders it as a first name.
    "casey": "KC",
    # Player handles the transcriber garbles. Each is checked against
    # roster.json below — the roster, not this table, is the authority on
    # spelling and flag.
    #
    # shanks named four retired players in one breath and two came out wrong:
    # "Zbroza" for Subroza 🇲🇦 and "Marv" for Marved 🇨🇦. Neither garble is a
    # real handle, so there is nothing to lose by repairing them. "Zander" is
    # the same failure for Xander 🇨🇴 — note the roster's flag is Colombia,
    # not Canada.
    "zbroza": "Subroza",
    "sabroza": "Subroza",
    "marv": "Marved",
    "zander": "Xander",
}

# Repairs allowed INSIDE a quote body, which is otherwise never rewritten.
#
# The bar is higher than MANGLED_NAMES because these are the speaker's own
# words: the wrong spelling must be one that cannot be what he said, and the
# right one must be corroborated elsewhere in the same transcript.
#
# Each entry here comes from a card the editor corrected by hand:
#   "outload"  -> ardiis says "outlaw" seven times in the same rant
#   "the all"  -> TenZ means the ultimate; "ult" and "ultimate" both appear
#   "Brock"    -> the roster player is brawk (NRG), and ardiis names Odin
#                 and MVP in the same breath
#   "Casey"    -> johnqt is talking about KC, which he also says outright
QUOTE_REPAIRS = {
    "outload": ("Outlaw", r"\boutlaw\b"),
    "brock": ("brawk", r"\bbrawk\b|\bodin\b|\bmvp\b"),
    "casey": ("KC", r"\bKC\b"),
    "valerance": ("VALORANT", r"\bvalorant\b"),
    "valence": ("VALORANT", r"\bvalorant\b"),
}

# "on the all" is the transcriber losing "ult". Handled separately because it
# is a phrase rather than a word, and only fires next to ability vocabulary.
_ULT_CONFUSION = re.compile(
    r"\b(?:on|of|off|remove[ds]?|removing)\s+the\s+all\b", re.I)


def repair_quote_words(text: str, full_transcript: str = "") -> tuple[str, list[str]]:
    """Fix words inside a quote that the transcriber demonstrably lost.

    The desk's standing rule is that a quote body is never rewritten. This is
    the narrow exception the editor asked for after four cards in one deck
    carried the same class of error:

        "got paid to add the outload to this game"   -> Outlaw
        "removed the movement speed on the all"      -> the ult
        "a guy like Brock who only uses Odin"        -> brawk
        "good luck to Casey and him and Champs"      -> KC

    Every repair needs corroboration in the same transcript, so a word is only
    changed when the speaker demonstrably used the correct form elsewhere.
    Each change is reported and shows on the card, so nothing is silent.
    """
    out = text or ""
    changes: list[str] = []
    evidence = f"{out}\n{full_transcript}"

    for wrong, (right, corroboration) in QUOTE_REPAIRS.items():
        pattern = re.compile(rf"\b{re.escape(wrong)}\b", re.I)
        if not pattern.search(out):
            continue
        if not re.search(corroboration, evidence, re.I):
            continue
        out = pattern.sub(right, out)
        changes.append(f"{wrong} → {right}")

    if _ULT_CONFUSION.search(out) and re.search(
            r"\bult\b|\bultimate\b|\bability\b|\babilities\b", evidence, re.I):
        out = _ULT_CONFUSION.sub(
            lambda m: m.group(0)[:-3] + "ult", out)
        changes.append("the all → the ult")

    return out, changes


def repair_names(text: str) -> tuple[str, list[str]]:
    """Fix names the transcriber mangled. Returns (text, what_changed).

    Applied to lead-ins only. The rules say a mangled name is flagged for
    Verify and never silently rewritten — so every repair is reported back to
    the caller and shows on the card as a warning.

    Text that is ALREADY correct is left alone and reported as no change: a
    case-insensitive match on "valorant" otherwise "repairs" a correct
    VALORANT into itself and files a warning about it.
    """
    if not text:
        return text, []
    changed: list[str] = []
    for wrong, right in MANGLED_NAMES.items():
        pattern = re.compile(rf"(?<![\w-]){re.escape(wrong)}(?![\w-])", re.I)
        found = pattern.findall(text)
        if not found:
            continue
        # Only the occurrences that differ from the target are repairs.
        if all(hit == right for hit in found):
            continue
        text = pattern.sub(right, text)
        changed.append(f"{wrong} -> {right}")
    return text, changed


# Claims that cannot be published without checking a record book. From the
# rules: any "first/most/only/record/best ever" claim goes to Verify.
#
# The desk shipped "G2, who have never missed a final here" as an evergreen
# card — a factual assertion about a team's entire history, stated by a
# streamer mid-watchparty, with nothing verifying it. If it is wrong the card
# is wrong forever, which is the whole reason evergreen cards carry more risk
# than match reactions.
# "Every time you watch this team it's just the Meteor show" is a figure of speech,
# not a record, and it was the only thing flagged on that card. A count claim is the
# opposite: "15 out of 16 wins now for 100 Thieves" and "Eight rounds is the most the
# only Chinese team has scored" are numbers a reader can look up, and neither was
# flagged. Both measured on George's deck of 28 September 2026.
SUPERLATIVE_CLAIM = re.compile(
    r"\b(?:never (?:missed|lost|won|dropped|been|had|failed)|"
    r"always (?:made|won|beaten|qualified)|"
    r"first (?:team|player|time) (?:ever|in)|"
    r"first time\b[^.!?]{0,30}\b(?:has|have|had) \w+|"
    r"only (?:team|player) (?:to|who|that)|"
    r"best (?:ever|of all time|in history)|"
    r"worst (?:ever|of all time|in history)|"
    r"greatest (?:ever|of all time)|"
    r"record(?:-| )(?:holder|breaking)|"
    r"undefeated|unbeaten|"
    r"no (?:team|player|one) has ever|"
    r"\d+ out of \d+|"
    r"the most\b[^.!?]{0,40}\b(?:has|have|had) (?:ever )?(?:scored|won|lost|dropped|conceded|beaten)|"
    r"every (?:single )?(?:year|split|season)|"
    r"every (?:single )?time (?:they|he|she|it|we) "
    r"(?:has|have|had|play|plays|played|win|wins|won|lose|loses|lost|beat|beats|meet|meets|met))\b",
    re.I,
)


def makes_a_checkable_record_claim(text: str) -> tuple[bool, str]:
    """True when the quote asserts a record that a reader could look up.

    These are not rejected — a good take often rests on a real record — but
    they must not go out unchecked, so the caller flags them for Verify.
    """
    found = SUPERLATIVE_CLAIM.search(text or "")
    if not found:
        return False, ""
    return True, (f"VERIFY: claims a record ({found.group(0)!r}) — "
                  f"check before posting")


def names_nobody_real(text: str) -> tuple[bool, str]:
    """True when a quote leans on a name that is in no roster and is no word.

    Distinct from GARBLED_VOCABULARY, which catches misspellings of words the
    desk knows. This is the opposite failure: the transcriber inventing a name
    outright. Three shipped in one deck —

        "That's an all time low, like, causey."
        "...into fucking Brimsyio Q stack to me every day."
        "...playing aspas and fucking, and Dirk it into..."

    — and each reads as a person being addressed, so the card looks like a
    real take about a real player until you look for the player.

    This FLAGS, it does not reject. A new signing is not in the roster either,
    and silently dropping a card about a player who joined last week is the
    same mistake as the blanket agent exclusion that would have killed every
    card about LEV's Neon. The editor decides.

    Narrow by construction: the token must be used as a name (an address or
    preposition frame), be absent from the roster's 3,802 entries, and not
    look like an English word.
    """
    from collect_batches import _known_names

    known = set(_known_names())
    try:
        # The trust-gated catalog above answers "may this name carry a flag", which
        # is a stricter question than "is this a real name". inspire is in the
        # roster with his nationality unverified, so his card read "'Inspire' is not
        # a player, team, or word" on George's deck of 28 September 2026. The desk's
        # own vocabulary belongs here too: Valorant and Tier were flagged as invented
        # people on the same deck.
        from editorial import NOT_A_NAME_VOCABULARY, roster_name_forms
        known |= set(roster_name_forms()) | set(NOT_A_NAME_VOCABULARY)
    except Exception:  # noqa: BLE001 - the flag must survive a missing roster
        pass
    for match in _NAME_FRAME.finditer(text or ""):
        token = match.group("name")
        low = token.lower().strip(".,!?'")
        if len(low) < 4:
            continue
        # Contractions are never names: "like you're drunk" flagged the best
        # card in the deck.
        if "'" in token:
            continue
        if low in known or low in _ENGLISH_COMMON or _looks_like_a_word(low):
            continue
        # A name is capitalised, or is being addressed directly ("bro, cosy").
        # Mid-sentence lowercase words are adjectives far more often than
        # handles — "like actually insane movement" is not a person.
        addressed = match.group(0).rstrip().endswith(token) and (
            "," in match.group(0))
        if not token[0].isupper() and not addressed:
            continue
        return True, (f"{token!r} is not a player, team, or word — "
                      f"likely a transcription invention")
    return False, ""


# "like causey", "bro cosy", "into Brimsyio" — a name being addressed or
# referred to, which is where the transcriber's inventions land.
_NAME_FRAME = re.compile(
    r"\b(?:like|bro|into|with|against|beat|beating)[,\s]+"
    r"(?:fucking|fuckin|freaking|damn|literally|actually|just)?[,\s]*"
    r"(?P<name>[A-Za-z][\w'-]{3,15})\b",
    re.I,
)

# Words that land in those frames constantly and are not names. Kept explicit
# rather than pulling a dictionary dependency for one check.
_ENGLISH_COMMON = {
    "that", "this", "them", "they", "there", "then", "these", "those",
    "what", "when", "where", "which", "while", "with", "would", "will",
    "just", "like", "really", "actually", "maybe", "because", "before",
    "after", "again", "always", "never", "every", "some", "much", "many",
    "more", "most", "less", "their", "your", "yours", "mine", "them",
    "him", "her", "his", "hers", "himself", "herself", "myself", "yourself",
    "game", "games", "team", "teams", "round", "rounds", "match", "series",
    "season", "stack", "stacks", "rank", "ranked", "coach", "time", "times",
    "year", "years", "week", "weeks", "days", "level", "levels", "site",
    "map", "maps", "agent", "agents", "meta", "metas", "shit", "fuck",
    "damn", "hell", "guys", "dude", "dudes", "everyone", "someone",
    "anyone", "nobody", "people", "person", "everything", "something",
    "anything", "nothing", "myself", "point", "points", "kill", "kills",
    "half", "clip", "clips", "stream", "chat", "bruh", "yeah", "okay",
}


def _looks_like_a_word(token: str) -> bool:
    """A cheap English-shape test, so ordinary words are never flagged.

    The desk carries no dictionary dependency, so this leans on the roster and
    the list above; anything with a normal English suffix is treated as a word
    rather than an invented name.
    """
    return token.endswith(("ing", "ed", "ly", "tion", "ness", "ment", "able",
                           "ers", "est", "ful", "ity", "ous", "ive"))


# Punctuation the transcriber emits when it loses the audio. A real sentence
# never ends ".!" or "?!!" or ",!". These shipped verbatim into a published
# card: "I actually Haven't had that much fun in a while.!" — the editor read
# it as broken text, correctly.
MANGLED_PUNCTUATION = re.compile(
    # ".!" / ",!" / "?!!" followed by more speech
    r"[.,?!]\s*[.!?]{1,}\s*(?=[a-z])"
    r"|[.,]\s*!"
    # an exclamation mark floating between words: " ! "
    r"|\s!\s"
    # "been! out" — a bang glued to the end of a word mid-sentence, with the
    # sentence carrying on in lower case afterwards
    r"|[a-z]!\s+(?=[a-z])",
)

# A quote made mostly of one-word and two-word fragments is a stutter, not a
# take: "Fun. Too fun." reads as filler even though each fragment is real.
_FRAGMENT = re.compile(r"[^.!?]+")


def reads_as_fragments(text: str) -> tuple[bool, str]:
    """True when the quote is mostly stutter rather than sentences.

    The published johnqt card ran:

        "I actually Haven't had that much fun in a while.!
         Fun.
         Too fun.
         Most broken agent ever."

    Three of its four sentences are one or two words. The claim at the end is
    real, but the body around it is the transcriber capturing excitement, not
    the speaker making a point.
    """
    pieces = [p.strip() for p in _FRAGMENT.findall(text) if p.strip()]
    if len(pieces) < 3:
        return False, ""
    short = [p for p in pieces if len(p.split()) <= 2]
    if len(short) >= 2 and len(short) / len(pieces) >= 0.4:
        return True, (f"{len(short)} of {len(pieces)} sentences are fragments "
                      f"({', '.join(repr(p) for p in short[:3])})")
    return False, ""


def reads_as_garbled(text: str) -> tuple[bool, str]:
    """True when the transcription failed, not the selection.

    These cards pass every other filter — they name a subject, make a claim,
    and verify word-for-word against the transcript — because the transcript
    itself is what is wrong. The audit can only prove the card matches what
    was heard; it cannot prove what was heard is what was said.

    The editor caught these by eye ("18 is kinda broken with agent names").
    This is that judgement in code, kept narrow: only spellings that cannot be
    a real word, never a guess at what someone meant.
    """
    found = GARBLED_VOCABULARY.search(text)
    if found:
        return True, f"transcription failure: {found.group(0)!r} is not a real spelling"

    broken = BROKEN_CLAUSE.search(text)
    if broken:
        return True, f"clause does not parse: {broken.group(0)!r} — words were lost"

    mangled = MANGLED_PUNCTUATION.search(text)
    if mangled:
        return True, (f"mangled punctuation {mangled.group(0)!r} — the "
                      "transcriber lost the audio here")

    # reads_as_fragments used to be held here. It is an editorial judgement
    # about rhythm, not a transcription failure, and reporting it as "garbled"
    # dressed an opinion up as a fault in the audio. It is a note now — see
    # fragment_flag(). The two shapes this file really does catch, a clause
    # that does not parse and mangled punctuation, stay holds above.

    return False, ""


def claim_flag(text: str) -> str:
    """A warning when a quote makes no checkable claim and states no view.

    NOT a rejection, since 29 October 2026. It was the largest single source
    of rejections in the corpus and it was wrong most of the time it fired:
    judged against a 30-card sample, 17 were clearly good and 5 more were
    arguable, against 8 that were genuinely junk. It killed "the closest thing
    to a Dynasty in Valorant was Fnatic" and "anytime that Meteor has an AWP
    they play slowly, anytime that Meteor doesn't have an AWP they play
    quickly" — a comparison and a tell, both perfectly postable.

    It cannot be fixed by growing the vocabulary either. Adding -est
    superlatives recovers 12% of the bucket and negated assertions 47%, and
    the residue after both is still mostly good, which is the signature of a
    rail bound to words rather than to shape. Flag it and let the editor look.
    """
    if not text or not text.strip():
        return ""
    s = substance_score(text)
    if s["carriesClaim"] or STATES_A_VIEW.search(text):
        return ""
    return "no checkable claim and no stated view — check it is worth a card"


def fragment_flag(text: str) -> str:
    """A warning when a quote is mostly one- and two-word sentences.

    NOT a rejection, since 29 October 2026. Of every sample the gate recorded,
    12 of 14 would have made good cards — including FNS answering the question
    his own clip was titled after: "Trials? Probably. A partnered roster?
    Likely no. But possible. Very, very possible." Staccato is a register, and
    on a quote card it is usually the good one.

    The shape it was written for — johnqt's "Fun. Too fun." — is still worth
    seeing, so the note survives even though the hold does not. The two junk
    samples it caught are already diagnosed by repeated_sentence_note and the
    unfinished-clause rail.
    """
    fragments, why = reads_as_fragments(text or "")
    return why if fragments else ""


# Words that describe a KIND of subject without identifying one. Matching only
# these means the card points at nobody: "on a player thriving after moving to
# Europe" reads as though it names someone and does not.
_GENERIC_SUBJECT = re.compile(
    r"^(?:player|players|team|teams|teammate|teammates|guy|guys|"
    r"someone|somebody|people|person|org|orgs|roster|rosters|"
    r"pro|pros|streamer|streamers|caster|casters|coach|coaches|"
    # Time periods. "this split" says WHEN, never WHO — pairing one with a
    # generic noun ("a team improving this split") still names nobody.
    r"split|season|year|patch)$",
    re.I,
)


# A generic noun becomes a real subject when something concrete qualifies it.
# "Turkish players in ranked" and "VALORANT's player population" are about a
# named population; "a player thriving after moving to Europe" is about nobody.
# The distinction is whether the lead-in says WHICH.
_QUALIFIED_GENERIC = re.compile(
    r"\b(?:population|pool|base|scene|count|numbers|retention|"
    r"turkish|korean|brazilian|japanese|chinese|american|european|"
    r"emea|americas|pacific|china|na|eu|kr|br|"
    r"ranked|radiant|immortal|pro play|tier ?2|t2|academy|"
    r"every|all|most|young|new|retired|veteran)\b",
    re.I,
)


def _names_a_real_person(text: str) -> bool:
    """True when any word in the text resolves to someone in the roster.

    NAMES_A_SUBJECT is a hand-written list of teams and concepts. It cannot
    know the 3,732 players the roster does, so "on N4RRATE moving to Europe"
    looked subject-less while "on a player thriving" passed on the generic
    word "player" — exactly backwards.

    The roster is the authority on who is real. Short tokens are ignored so
    ordinary words ("map", "the") cannot collide with a handle.
    """
    from editorial import find_person

    for token in re.findall(r"[A-Za-z0-9_]{4,}", text):
        if token.lower() in _ENGLISH_COMMON:
            continue
        if find_person(token) is not None:
            return True
    return False


@functools.lru_cache(maxsize=1)
def _roster_team_names() -> re.Pattern[str] | None:
    """Every team the roster knows, as one pattern. The same idea as above.

    NAMES_A_SUBJECT is hand-written and has drifted from the roster. It carries
    `100t` and not `100 thieves`, so George's clip of Zikz talking about 100
    Thieves fans — the words "100 Thieves" three times in the quote and once in
    the lead-in — was rejected for naming nobody. Checked against the roster,
    71 of its team names and aliases are unrecognised across 48 teams: Cloud 9,
    Leviatán, KRÜ, Liquid, Envy, Nongshim, TYLOO, Trace, Wolves, Xi Lai, JD
    Gaming, Edward Gaming, Natus Vincere, Full Sense, Gentle Mates, Global
    Esports, Made in Brazil, DetonatioN FocusMe.

    Four characters or a space, and nothing shorter. The roster's two- and
    three-letter codes are ordinary words — GE, NS, TE, FS, AG, NV, EF, M8, TL
    — and the shorthands people actually type (prx, sen, nrg, g2, c9, eg, t1,
    kc) are already in NAMES_A_SUBJECT, which stays as the authority on scene
    nouns, agents, ranks and weapons. The roster is the authority on who plays.

    Measured over a 90-batch sample of the candidate files: 31 of 307 quotes
    rejected for "names nobody" do name a rostered team. The editor's approved
    cards are untouched — none of them names a team.
    """
    try:
        from editorial import load_roster
        teams = (load_roster().get("teams") or {}).values()
    except Exception:
        return None
    names = {
        name.strip()
        for team in teams
        for name in [team.get("name", "")] + [str(a) for a in (team.get("aliases") or [])]
        if name and (len(name.strip()) >= 4 or " " in name.strip())
    }
    if not names:
        return None
    return re.compile(
        r"(?<!\w)(?:" + "|".join(
            re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")(?!\w)",
        re.I,
    )


def _names_a_real_team(text: str) -> bool:
    """True when the text names a team the roster knows."""
    pattern = _roster_team_names()
    return bool(pattern and pattern.search(text))


def _only_generic_subject(text: str, lead_in: str) -> bool:
    """True when every 'subject' found is a generic noun, not a name.

    A card may legitimately be about "the meta" or "Champions" — those are
    real subjects. This fires only when the sole thing that made the card look
    subject-bearing was a word like "player".

    Two escapes, both from false positives on real cards:

    * A generic noun QUALIFIED by something concrete is a subject. "Turkish
      players in ranked", "VALORANT's player population" and "the player pool"
      are about a real population; only a bare "a player" points at nobody.
    * A roster name anywhere means the card is identified (checked by the
      caller before this runs).
    """
    hits = NAMES_A_SUBJECT.findall(f"{lead_in} {text}")
    if not hits:
        return False
    if not all(_GENERIC_SUBJECT.match(h.strip()) for h in hits):
        return False
    return not _QUALIFIED_GENERIC.search(lead_in or "")


# Placeholder subjects: words a lead-in uses INSTEAD of a name. "on a teammate
# stepping up" and "on someone leaving the roster" read as though they identify
# a person and do not.
_PLACEHOLDER_SUBJECT = re.compile(
    r"\b(?:a|an|his|her|their|the|some)\s+"
    r"(?:player|teammate|guy|pro|streamer|coach|org|team)\b"
    r"|\bsomeone\b|\bsomebody\b|\bthis guy\b",
    re.I,
)


def subject_flag(text: str, lead_in: str = "") -> str:
    """A warning when the lead-in names nobody. "" when it is fine.

    NOT a rejection. "on a player thriving after moving to Europe" shipped and
    the editor named him himself — N4RRATE, who moved to KC — in seconds,
    because he could SEE the card. Holding it in code would have hidden a card
    that was one word away from good, and his rule is to err toward more cards.

    Worth flagging loudly though: the second photo comes from about_person()
    reading the lead-in, so an unnamed subject also costs the card its picture
    of the person it is about.
    """
    if _names_a_real_person(f"{lead_in} {text}"):
        return ""
    if _QUALIFIED_GENERIC.search(lead_in or ""):
        return ""

    # Either the only "subject" found was a generic noun, or the lead-in leans
    # on a placeholder word ("a teammate", "someone") that NAMES_A_SUBJECT does
    # not even list. Both leave the reader with no idea who this is about.
    hits = NAMES_A_SUBJECT.findall(f"{lead_in} {text}")
    only_generic = bool(hits) and all(
        _GENERIC_SUBJECT.match(h.strip()) for h in hits)
    placeholder = bool(_PLACEHOLDER_SUBJECT.search(lead_in or ""))
    if not (only_generic or placeholder):
        return ""

    return ("NAME THE SUBJECT — lead-in says 'a player'/'a team' and names "
            "nobody; the name is usually in the question being answered "
            "(this also costs the card its second photo)")


# George, 12 October, on a deck where 88 of 99 cards were a single line and the
# one he approved was five: "i want my quote deck to provide quotes that are
# multiple lines, not just one line - they must all follow the same format like
# the subroza quote is perfect".
#
# The prompt asks for three lines, but a prompt is a request. This is the
# gate, because the previous floor ("aim for 8-45 words") was also only a request
# and the deck came back at a median of 153 characters.
#
# It REJECTS rather than pads. Padding was measured on 85 real expansions and 69
# changed the subject or trailed off, so a one-line card is dropped and the
# picker is sent to find a passage where the speaker actually talked. Fewer
# cards, every one of them postable — he approved 2 of the 99.
MIN_LINES = 3


def _rendered_lines(text: str) -> int:
    """How many lines this quote will become on the card.

    Deliberately the SAME call the composer makes, so the gate and the card can
    never disagree: editorial.split_into_beats splits on terminators, then on a
    strong internal boundary, then on the capitalisation of unpunctuated speech.
    Counting full stops instead would have rejected 84 of last night's 99 cards,
    because Whisper gave them capitals and no terminators at all.
    """
    import editorial as _ed
    body = str(text or "").strip()
    if not body:
        return 0
    try:
        return len(_ed.split_into_beats(body, max_beats=_ed.beat_budget(body)))
    except Exception:
        return len([p for p in re.split(r"(?<=[.!?])\s+", body) if p.strip()])


def is_one_liner(text: str) -> tuple[bool, str]:
    """True when the card would render as fewer than MIN_LINES lines."""
    n = _rendered_lines(text)
    if n >= MIN_LINES:
        return False, ""
    return True, f"renders as {n} line{'' if n == 1 else 's'}; the deck needs {MIN_LINES}"


def lacks_substance(text: str, lead_in: str = "",
                    streamer: str = "") -> tuple[bool, str]:
    """True when the quote would not inform a reader who missed the stream.

    The subject may live in the lead-in rather than the quote — "on what Paper
    Rex is struggling with" names the team, so the quote is free to say "they".
    What must never happen is BOTH being vague, which is the "right here /
    these kids" shape the editor rejected.

    Deliberately conservative about what it keeps: the editor asked for volume,
    but a card describing nothing wastes a review slot and invites a lead-in
    that invents the missing context.

    For a LIFESTYLE_STREAMERS name, a concrete THING counts as a subject. A
    house tour names a trophy shelf and a car, not a team — four of TenZ's
    lifestyle cards died here after the topicality gate had correctly let them
    through, which is the same fix half-applied.
    """
    # A card whose words are not the speaker's words fails before anything
    # else is worth asking about it.
    garbled, why = reads_as_garbled(text)
    if garbled:
        return True, why

    # One person, saying one thing. A rant that turns into "Get the AWP man"
    # is two things, and no lead-in can cover both. Card 7 of the 15 October
    # 2026 deck shipped that way; this is the only one of the four bad cards
    # on that deck whose fault can be PROVED from the words, so it is the only
    # one rejected. Cards 2, 9 and 11 are noted by swallowed_question_note.
    comms, why = crosses_into_live_comms(text)
    if comms:
        return True, why

    s = substance_score(text)
    subject_named = (s["namesSubject"]
                     or bool(NAMES_A_SUBJECT.search(lead_in))
                     or _names_a_real_person(f"{lead_in} {text}")
                     or _names_a_real_team(f"{lead_in} {text}"))

    if (not subject_named
            and streamer.strip().lower() in LIFESTYLE_STREAMERS
            and LIFESTYLE_TOPIC.search(f"{lead_in} {text}")):
        subject_named = True

    # The generic-subject case is FLAGGED, not held — see subject_flag().
    # The editor fixed exactly that card by hand in seconds, which he could
    # only do because he saw it.

    if s["words"] < 8:
        return True, f"too short to carry a thought ({s['words']} words)"

    if not subject_named:
        return True, "neither quote nor lead-in names a team, player, or subject"

    # The "no checkable claim and no view" case is FLAGGED, not held — see
    # claim_flag(). It was the single biggest killer in the corpus and it was
    # wrong most of the time it fired.

    if s["deicticRatio"] > 0.14 and not s["namesSubject"] and not subject_named:
        return True, f"mostly deictic ({s['deictic']} pointers, no named subject)"

    if s["emptyGestures"] >= 2:
        return True, "trails off without landing a point"

    return False, ""


# A lead-in may only describe what the quote actually contains. The rejected
# card was headed "on his return to competitive VALORANT" while the quote said
# only "I don't know why I came back" — the heading supplied a fact the speaker
# never gave, which is the card putting words in his mouth.
UNRESOLVED_REFERENTS = re.compile(
    r"\b(?:came back|went back|came in|left|returned|did it|"
    r"that happened|this happened)\b",
    re.I,
)


def lead_in_overreaches(lead_in: str, quote: str, support: str = "") -> tuple[bool, str]:
    """True when the lead-in asserts context the quote does not support.

    Content words in the lead-in must be traceable to the quote itself, to the
    speaker's name, or to ordinary framing vocabulary. Anything else is the
    card explaining something the reader is told the speaker said.

    `support` is other transcript text the lead-in may lean on (the question a
    panel answer was given to). It can support a word; it never decides whether
    the quote needs checking. On 18 Dec 2026 the question "You left G2,
    obviously" put "left" into the text being checked, and valyn's answer about
    setting FNATIC's culture, which says nothing about leaving, was refused.
    """
    if not UNRESOLVED_REFERENTS.search(quote):
        return False, ""

    quote_words = set(re.findall(r"[a-z0-9']+", f"{quote} {support}".lower()))
    framing = {
        "on", "his", "her", "their", "the", "a", "an", "of", "to", "for",
        "and", "or", "in", "at", "about", "why", "how", "what", "when",
        "being", "not", "with", "after", "before", "he", "she", "they",
        "it", "is", "was", "that", "this",
    }
    lead_words = [w for w in re.findall(r"[a-z0-9']+", lead_in.lower())]
    unsupported = [
        w for w in lead_words
        if w not in framing and w not in quote_words and len(w) > 3
    ]

    # One unsupported word is a paraphrase; several is an invented premise.
    if len(unsupported) >= 2:
        return True, (
            "lead-in supplies context the quote does not contain: "
            + ", ".join(unsupported[:4])
        )
    return False, ""
