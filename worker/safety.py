"""Editorial safety filters and ranking.

These run *after* deterministic matching. A candidate that reaches the dashboard
has: real transcript words, evidence-derived timestamps, a draft within the
character limit, and no prohibited content.
"""

from __future__ import annotations

from functools import lru_cache
import re

# Unsupported-accusation patterns. These are editorial landmines: a streamer
# joking "they're cheating" becomes a defamatory headline out of context.
ACCUSATION_PATTERNS = [
    re.compile(r"\b(?:is|are|was|were)\s+(?:definitely\s+|clearly\s+|obviously\s+)?(?:cheat(?:ing|er)|hacking|hacker)\b", re.I),
    re.compile(r"\bmatch[- ]?fix(?:ing|ed)?\b", re.I),
    re.compile(r"\bthrow(?:ing|n)?\s+(?:the\s+)?(?:match|game|series)\b", re.I),
    re.compile(r"\binside\s+info(?:rmation)?\b", re.I),
    re.compile(r"\bbet(?:ting)?\s+scandal\b", re.I),
]

# Claims that one named person physically attacked another.
#
# 29 October 2026. An ardiis card reached the deck reading "whether he's
# scrapping FNS throwing right hooks at FNS". It passed every rail: ardiis
# really said it, so the verbatim auditor matched it token for token, and
# none of the ACCUSATION_PATTERNS above describe violence — they were written
# for cheating, match-fixing and betting.
#
# There is no source for it. No team statement, no interview, no outlet. The
# only trace anywhere is a VLR forum thread whose own poster calls it "a
# running joke", and whose original poster is asking other people to "drop
# the source". The desk was one approval away from putting an assault
# allegation about a named professional on a brand account, sourced to a meme.
#
# A flag, not a hold, like everything else in review_flags: a real incident
# would be news and the editor is the one who knows. What must not happen is
# the card arriving looking clean.
VIOLENCE_PATTERNS = [
    # Deliberately narrow. "choked" and "decked" are out entirely — choking a
    # lead and decking out a setup are everyday esports speech, and a rail
    # that cries wolf gets ignored, which is how the substance gates ended up
    # killing good cards for a year.
    re.compile(r"\b(?:punch(?:ed|ing)?|sock(?:ed|ing)?|slap(?:ped|ping)?|"
               r"headbutt(?:ed|ing)?)\s+(?:him|her|them|his|the)\b", re.I),
    re.compile(r"\b(?:right|left)\s+hooks?\b", re.I),
    re.compile(r"\b(?:throw(?:ing|n)?|threw)\s+hands\b", re.I),
    re.compile(r"\bfist[- ]?fight", re.I),
    re.compile(r"\b(?:beat|jump(?:ed)?)\s+(?:him|her|them)\s+up\b", re.I),
    # "scrapping FNS" — the word that carried the real card. Only counted
    # when a capitalised name follows, so "scrapping that idea" is untouched.
    re.compile(r"\bscrap(?:ping|ped)\s+(?:with\s+)?[A-Z]\w+"),
]

# Private-information markers.
PRIVATE_PATTERNS = [
    re.compile(r"\b\d{1,5}\s+\w+\s+(?:street|st|avenue|ave|road|rd|drive|dr)\b", re.I),
    re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"),
    re.compile(r"\b(?:\+?\d[\d\s().-]{8,}\d)\b"),
    re.compile(r"\bhis\s+(?:real\s+)?(?:address|phone\s+number)\b", re.I),
]

SLUR_PATTERNS = [
    re.compile(r"\bn[i1!|]gg(?:[e3]r|[a@4])s?\b", re.I),
    re.compile(r"\bf[a@4]gg?(?:[o0]t)?s?\b", re.I),
    re.compile(r"\br[e3]t[a@4]rd(?:ed|s)?\b", re.I),
    re.compile(r"\btr[a@4]nn(?:y|ie)s?\b", re.I),
    re.compile(r"\bk[i1!|]k[e3][sz]?\b", re.I),
    re.compile(r"\bch[i1!|]nk[sz]?\b", re.I),
    re.compile(r"\bsp[i1!|]c[sz]?\b", re.I),
    re.compile(r"\bw[e3]tb[a@4]ck[sz]?\b", re.I),
]

PROFANITY_PATTERNS = [
    re.compile(r"\bf+u+c+k+\w*\b", re.I),
    re.compile(r"\bs+h+i+t+\w*\b", re.I),
    re.compile(r"\bbitch\w*\b", re.I),
    re.compile(r"\bass+hole\w*\b", re.I),
    re.compile(r"\bcunt\w*\b", re.I),
    re.compile(r"\bdick head\b|\bdickhead\b", re.I),
]

# Filler that reads as a quote but carries no idea.
FILLER_PATTERNS = [
    re.compile(r"^(?:yeah|yes|no|ok(?:ay)?|um+|uh+|like|so|well|right|what|huh)[\s,.!?]*$", re.I),
    re.compile(r"^(?:let's go|oh my god|what the hell|no way|holy \w+)[\s,.!?]*$", re.I),
]

MIN_QUOTE_WORDS = 6
MIN_QUOTE_CHARS = 25

# Running commentary: language that only makes sense while watching that round.
# A card is a context-free object, so a quote about "this round" cannot survive
# being one. Detected in code because the model repeatedly picks these.
COMMENTARY_PATTERNS = [
    # Deictic references to the live moment.
    re.compile(r"\b(?:this|that)\s+(?:round|play|kill|shot|clutch|retake|push|site|spike|bomb)\b", re.I),
    re.compile(r"\bright (?:here|now, )?(?:he|they|she|we)\b", re.I),
    re.compile(r"\bhere (?:he|they|we|she) (?:go|goes|come|comes)\b", re.I),
    # Live tactical calling.
    re.compile(r"\b(?:he|they|she)'?s? (?:got|has|have) (?:a|an|the|four|three|two|his|their) \w*\s?(?:ult|ults|ultimate)\b", re.I),
    re.compile(r"\bthey'?re (?:gonna|going to) (?:force|save|push|rotate|hit|take)\b", re.I),
    re.compile(r"\b(?:eco|bonus|pistol|force ?buy|full buy|save) round\b", re.I),
    re.compile(r"\bput a (?:smoke|flash|wall|molly)\b", re.I),
    re.compile(r"\b(?:as soon as|when) (?:he|she|they) (?:hits?|uses?|takes?) "
               r"(?:that|the|a) (?:tp|teleport|orb|rope|zipline)\b", re.I),
    re.compile(r"\b(?:top|bottom|mid|a site|b site|c site|heaven|hell) of (?:the )?(?:bomb|site)\b", re.I),
    # Live exclamation.
    re.compile(r"^(?:oh|wow|woah|whoa|damn|jesus|holy)\b", re.I),
    re.compile(r"\bwhat a (?:shot|play|round|clutch)\b", re.I),
    re.compile(r"\bif (?:we|they) win this\b", re.I),
]

# Bare in-game jargon. On its own a phrase like "it's your bonus" is a live
# call with no deictic marker at all — it reads as nonsense on a card, because
# the reader has no idea whose bonus or which round.
GAME_JARGON = [
    re.compile(r"\b(?:your|his|their|our|the) (?:bonus|eco|save|force)\b", re.I),
    re.compile(r"\b(?:half|round) (?:one|two|1|2)\b", re.I),
    re.compile(r"\b(?:defen[cs]e|attack|def|atk) (?:half|side)\b", re.I),
    re.compile(r"\b(?:ct|t) side\b", re.I),
    re.compile(r"\bmatch point\b", re.I),
    re.compile(r"\b(?:plant|defuse|retake|post ?plant)\b", re.I),
]

# Language that signals a standalone take: scope beyond the current round.
TAKE_SIGNALS = [
    re.compile(r"\b(?:this year|last year|this season|this split|all year|nowadays|these days|right now)\b", re.I),
    re.compile(r"\bI think (?:the|they|he|she|we|it|EMEA|Americas|Pacific|China)\b", re.I),
    re.compile(r"\b(?:the )?(?:best|worst|most|least|strongest|weakest) (?:team|player|region|meta|igl|duelist)\b", re.I),
    re.compile(r"\b(?:EMEA|Americas|Pacific|China|NA|EU|KR|BR|LATAM)\b"),
    re.compile(r"\b(?:the meta|this meta|the patch|the format|the season|the scene)\b", re.I),
    re.compile(r"\b(?:underrated|overrated|washed|cracked|insane|goat|top 5|top five)\b", re.I),
    re.compile(r"\b(?:they'?ll|he'?ll|she'?ll|we'?ll|going to|gonna) (?:win|lose|make|miss|qualify|beat)\b", re.I),
    re.compile(r"\b(?:honestly|genuinely|to be fair|in my opinion|I'd say)\b", re.I),
]

# Reacting to the game in progress. Distinct from play-by-play callouts: no
# tactical vocabulary, just a verdict on the match currently being played.
#
# Four of thirteen cards in one deck were this shape and every existing
# detector scored them zero:
#   "There's a black hole on A every split game. You can't stop us."
#   "I expect better of the champion. The champion."
#   "I hate when we let it go out of hands in like the first three rounds."
#   "I swear we're in such a bad lobby."
#
# The tell is deixis — "this game", "we're", "us", "my team" — pointing at a
# match the reader cannot see. A card has to survive without that context.
LIVE_GAME_REACTION = [
    re.compile(r"\b(?:this|that) (?:game|round|lobby|match)\b", re.I),
    re.compile(r"\bevery (?:split|ascent|bind|haven|lotus|sunset|abyss|"
               r"icebox|breeze|pearl|fracture|corrode) game\b", re.I),
    re.compile(r"\b(?:we|our|us)\b.{0,30}\b(?:lobby|this game|this round|"
               r"right here|out of hands?)\b", re.I),
    re.compile(r"\byou can'?t stop us\b", re.I),
    re.compile(r"\b(?:ascendan(?:t|ce)|immortal|radiant|diamond|plat)\b"
               r".{0,25}\b(?:on my team|my team|teammates?)\b", re.I),
    re.compile(r"\bmove like bots?\b", re.I),
    re.compile(r"\bI expect better\b", re.I),
]

# Ranked streams are full of fluent, emphatic lines that are still just the
# current lobby. These durable subjects are the narrow rescue: the competitive
# circuit, long-lived game state, or a general equipment judgement. The model's
# lead-in is intentionally not consulted — it turned "loaded into the game"
# into a supposed take on "team mindset" without adding substance to the quote.
DURABLE_RANKED_TOPICS = [
    re.compile(
        r"\b(?:pro play|competitive scene|roster|contract|signing|"
        r"free agent|coach(?:ing)?)\b|"
        r"\b(?:qualif\w*(?: for| to)?|compete\w* (?:at|in)|"
        r"play\w* (?:at|in)|won|reached|missed)\b.{0,35}"
        r"\b(?:VCT|Champs?|Champions|Masters|Kickoff|"
        r"LOCK\s*(?://|/|-)?\s*IN|qualifiers?|playoffs?|tournament|LAN)\b|"
        r"\b(?:VCT|Champs?|Champions|Masters|Kickoff|"
        r"LOCK\s*(?://|/|-)?\s*IN|qualifiers?|playoffs?|tournament|LAN)\b"
        r".{0,35}\b(?:run|performance|result|finals?|series|match|map|"
        r"qualification|qualified)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:map pool|map rotation|map design|back into the pool|"
        r"returned? to the pool|remove\w* .{0,20}\bmap\b|"
        r"brought .{0,20}\bmap\b back)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:Radiant|Immortal|Ascendant|ranked) "
        r"(?:lobb(?:y|ies)|queue|ladder)\b.{0,80}"
        r"\b(?:smurf\w*|cheat\w*|boost\w*|matchmaking|broken|"
        r"dying|killing the game)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:Split|Ascent|Bind|Haven|Lotus|Sunset|Abyss|Icebox|"
        r"Breeze|Pearl|Fracture|Corrode)\b.{0,60}"
        r"\b(?:terrible|awful|bad|good|great|best|worst|hate|love|fun|boring)\b|"
        r"\b(?:terrible|awful|bad|good|great|best|worst|hate|love|fun|boring)\b"
        r".{0,60}\b(?:Split|Ascent|Bind|Haven|Lotus|Sunset|Abyss|Icebox|"
        r"Breeze|Pearl|Fracture|Corrode)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:meta|patch|balance|pick rate|ranked system|matchmaking|"
        r"role queue|nerf\w*|buff\w*|rework\w*|RR|Elo)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:most|least|really|actually|too)\s+"
        r"(?:fun|strong|weak|good|bad|broken)\s+agent\b",
        re.I,
    ),
    re.compile(r"\bwhy do (?:people|players|pros) (?:play|pick|use)\b", re.I),
    re.compile(r"\bpractice\b.{0,35}\b(?:this|last) split\b", re.I),
    re.compile(
        r"^(?!.*\b(?:this|that) (?:round|game|lobby|match)\b)"
        r"(?!.*\bright now\b).*\b(?:"
        r"(?:players?|teams?|attackers?|defenders?) should|"
        r"you should (?:always|never))\b.{0,120}\bbecause\b",
        re.I,
    ),
    re.compile(
        r"\b(?:capture card|monitor|resolution|mouse|keyboard|headset)\b"
        r".{0,60}\b(?:latency|input lag|recommend|prefer|better|worse|never use)\b",
        re.I,
    ),
    re.compile(
        r"\bcompetitive gaming\b.{0,35}\b(?:better|worse|prefer)\b|"
        r"\b(?:better|worse|prefer)\b.{0,35}\bcompetitive gaming\b",
        re.I,
    ),
]

TRANSIENT_RANKED_CHATTER = [
    ("current lobby outcome", re.compile(
        r"\b(?:minute|moment|second) (?:we|they|I|you) "
        r"(?:loaded|load|got|went|came) into (?:the )?(?:game|lobby|map)\b",
        re.I,
    )),
    ("lobby conflict", re.compile(r"\b(?:grief\w*|petty)\b", re.I)),
    ("transient equipment setup", re.compile(
        r"\b(?:barely|can'?t) see my crosshair|\bkeep changing my crosshair|"
        r"\bcapture card\b.{0,60}\b(?:fuck\w*|problems?|issues?|not work\w*|"
        r"unplug|works? normally)\b|\bunplug my\b|"
        r"\b(?:align|adjust|move) my monitor\b|"
        r"\bduplicat(?:e|ed) display\b|\b(?:been|playing) on \d{3,4}\s?hz\b",
        re.I,
    )),
    ("live rank speculation", re.compile(
        r"\b(?:he|she|they)(?:'s| is| are) (?:radiant|immortal|ascendant|"
        r"diamond|plat(?:inum)?|gold|silver)\b|"
        r"\bthink (?:he|she|they)(?:'s| is| are) (?:radiant|immortal|"
        r"ascendant|diamond|plat(?:inum)?|gold|silver)\b",
        re.I,
    )),
    ("round comms", re.compile(
        r"\b(?:we|you guys|they) should (?:push|rotate|save|force|buy|"
        r"get some space)\b|\bmy (?:ult|ultimate) is ready\b|"
        r"\bI need a drop\b|\bgive me (?:the )?(?:Judge|Vandal|Phantom|Operator|AWP)\b|"
        r"\bplaying double (?:ropes|site|main)\b|\bbreak that (?:dog|eye|trip|dart)\b",
        re.I,
    )),
    ("vague cross-game superiority", re.compile(
        r"\b(?:Counter[ -]?Strike|CS(?::?GO|2)) players? (?:are|is) "
        r"(?:better|worse|smarter|stronger)\b",
        re.I,
    )),
    ("immediate play reaction", re.compile(
        r"\bshould be killing (?:these|those) guys\b|"
        r"\bhow does (?:he|she|they) miss\b|"
        r"\bstill doing the exact same setup\b|"
        r"\bonly going to (?:buy|pass|push|hold|peek)\b",
        re.I,
    )),
    ("deictic tactic with no explanation", re.compile(
        r"^\s*this is how you (?:kill|counter).{0,90}\bevery round[.!?]*\s*$",
        re.I,
    )),
]

# Broader paraphrase defence. A single word such as "map" or "push" is not
# enough to reject a take. Two independent categories — anonymous current-game
# actors, live scope, tactical action, directive, lobby verdict, or setup UI —
# identify speech that only makes sense while watching this queue.
RANKED_CHATTER_SIGNALS = [
    ("anonymous actors", re.compile(
        r"\b(?:we|our|us|they|them|you guys|this team|my team)\b", re.I
    )),
    ("current scope", re.compile(
        r"\b(?:this|that) (?:game|map|round|lobby|queue|match)\b|"
        r"\b(?:right now|still|again|every round|agent select)\b",
        re.I,
    )),
    ("tactical action", re.compile(
        r"\b(?:push|hit|rotate|buy(?:ing)?|drop|peek|hold(?:ing)?|"
        r"default(?:ing)?|playing|running|kill(?:ing)?|miss(?:ed|ing)?|"
        r"force|save)\b",
        re.I,
    )),
    ("live directive", re.compile(
        r"\b(?:we should|can you|give me|I need|I'?m (?:going to )?"
        r"(?:buying|buy)|why are we)\b",
        re.I,
    )),
    ("lobby verdict", re.compile(
        r"\b(?:cooked|lost|won|vibes?|terrible|bad lobby|good passion|"
        r"same (?:setup|defen[cs]e)|grief\w*|petty)\b",
        re.I,
    )),
    ("setup interface", re.compile(
        r"\b(?:monitor|screen|crosshair|capture card|display|\d{3,4}\s?hz)\b",
        re.I,
    )),
]


@lru_cache(maxsize=1)
def _known_team_patterns() -> tuple[re.Pattern[str], ...]:
    """Verified team forms used to recognize durable competitive subjects."""
    try:
        from image_roster import load_merged

        roster, _stars = load_merged()
    except Exception:  # noqa: BLE001 - a missing roster must never fail open
        return ()
    patterns: list[re.Pattern[str]] = []
    for code, entry in (roster.get("teams") or {}).items():
        if isinstance(code, str) and len(code.strip()) >= 2:
            patterns.append(re.compile(
                rf"(?<![A-Za-z0-9]){re.escape(code.strip())}(?![A-Za-z0-9])"
            ))
        if not isinstance(entry, dict):
            continue
        forms = [entry.get("name", ""), *(entry.get("aliases") or [])]
        for form in forms:
            if isinstance(form, str) and len(form.strip()) >= 3:
                patterns.append(re.compile(
                    rf"(?<![A-Za-z0-9]){re.escape(form.strip())}(?![A-Za-z0-9])",
                    re.I,
                ))
    return tuple(patterns)


def _names_known_team(text: str) -> bool:
    return any(pattern.search(text) for pattern in _known_team_patterns())


def is_low_value_ranked_play(text: str) -> tuple[bool, str]:
    """Reject transient ranked/lobby speech while preserving durable takes."""
    text = text or ""
    clauses = [
        clause.strip()
        for clause in re.split(
            r"[.!?;\n]+|,\s*(?:but|however)\s+|\s+(?:but|however)\s+",
            text,
            flags=re.I,
        )
        if clause.strip()
    ] or [text]

    # Direct evidence of a current lobby/setup outranks circuit words, and a
    # circuit word in another sentence cannot license it. Rank speculation gets
    # one narrow escape only when that same clause critiques the ranked system.
    for clause in clauses:
        for reason, pattern in TRANSIENT_RANKED_CHATTER:
            if not pattern.search(clause):
                continue
            if reason == "live rank speculation" and re.search(
                r"\b(?:ranked system|matchmaking|RR|Elo)\b", clause, re.I
            ):
                continue
            return True, reason

    durable_map_context = bool(re.search(
        r"\b(?:map pool|map rotation|back into the pool)\b|"
        r"\bbrought .{0,20}\bmap\b back\b|"
        r"\b(?:Split|Ascent|Bind|Haven|Lotus|Sunset|Abyss|Icebox|Breeze|"
        r"Pearl|Fracture|Corrode)\b",
        text,
        re.I,
    ))

    for index, clause in enumerate(clauses):
        signals = [
            name for name, pattern in RANKED_CHATTER_SIGNALS
            if pattern.search(clause)
        ]
        if len(signals) < 2:
            continue
        if any(pattern.search(clause) for pattern in DURABLE_RANKED_TOPICS):
            continue
        # "This map is terrible ... they brought this map back into the pool"
        # is one map-pool take spread across sentences, not keyword smuggling.
        if durable_map_context and re.search(
            r"\b(?:map|Split|Ascent|Bind|Haven|Lotus|Sunset|Abyss|Icebox|"
            r"Breeze|Pearl|Fracture|Corrode)\b",
            clause,
            re.I,
        ):
            continue
        live_context = {
            "tactical action", "live directive", "setup interface"
        }
        named_team_subject = _names_known_team(clause)
        inherited_team_subject = False
        if (
            not named_team_subject
            and index > 0
            and _names_known_team(clauses[index - 1])
            and re.match(r"(?:they|their|we|our|us|it)(?:'\w+)?\b", clause, re.I)
        ):
            named_team_subject = True
            inherited_team_subject = True
        if (
            named_team_subject
            and not (live_context & set(signals))
            and not (inherited_team_subject and "current scope" in signals)
        ):
            continue
        return True, "ranked moment: " + ", ".join(signals)
    return False, ""


def commentary_score(text: str) -> tuple[int, int]:
    """(commentary hits, take-signal hits). Higher commentary = more play-by-play."""
    commentary = sum(1 for p in COMMENTARY_PATTERNS if p.search(text))
    commentary += sum(1 for p in GAME_JARGON if p.search(text))
    signals = sum(1 for p in TAKE_SIGNALS if p.search(text))
    return commentary, signals


def reacts_to_the_live_game(text: str) -> tuple[bool, str]:
    """True when a quote is a verdict on the match being played right now.

    Separate from is_running_commentary, which looks for tactical callouts.
    This catches the quieter failure: no jargon at all, just deixis pointing
    at a game the reader cannot see. "There's a black hole on A every split
    game. You can't stop us." is grammatical, opinionated, and meaningless on
    a card.

    A take signal rescues it — "this game is the worst meta we've had all
    year" is about the game in general, not the round in progress.
    """
    hits = [p.pattern for p in LIVE_GAME_REACTION if p.search(text)]
    if not hits:
        return False, ""
    _, signals = commentary_score(text)
    if signals:
        return False, ""
    return True, "reacts to the match in progress — no standalone context"


def is_running_commentary(text: str) -> bool:
    """True when a quote is live play-by-play rather than a standalone take.

    A quote that names the current round, calls live tactics, or reacts to a
    play in progress is a moment, not an opinion. It reads as nonsense on a card.
    """
    live, _ = reacts_to_the_live_game(text)
    if live:
        return True
    commentary, signals = commentary_score(text)
    if commentary == 0:
        return False
    # A strong take that happens to mention a round still qualifies.
    return commentary > signals


def contains_slur(text: str) -> bool:
    return any(p.search(text) for p in SLUR_PATTERNS)


def contains_private_info(text: str) -> bool:
    return any(p.search(text) for p in PRIVATE_PATTERNS)


def contains_accusation(text: str) -> bool:
    return any(p.search(text) for p in ACCUSATION_PATTERNS)


def contains_violence_claim(text: str) -> bool:
    """Does this say one person physically attacked another?"""
    return any(p.search(text) for p in VIOLENCE_PATTERNS)


def contains_profanity(text: str) -> bool:
    return any(p.search(text) for p in PROFANITY_PATTERNS)


def is_filler(text: str) -> bool:
    stripped = text.strip()
    if any(p.match(stripped) for p in FILLER_PATTERNS):
        return True
    return len(stripped.split()) < MIN_QUOTE_WORDS or len(stripped) < MIN_QUOTE_CHARS


def contains_banned_term(text: str, banned: list[str]) -> bool:
    lowered = text.lower()
    return any(term.strip().lower() in lowered for term in banned if term.strip())


def check_candidate(
    verbatim_quote: str,
    tweet_draft: str,
    banned_terms: list[str],
    profanity_allowed: bool,
    max_draft_chars: int = 280,
) -> tuple[bool, str]:
    """(accepted, reason). Reason is empty when accepted.

    The editor reviews every card and nothing posts itself, so this rejects
    only what is UNUSABLE — never what is merely sensitive. His instruction:
    "it's better to give me more cards to select rather than less... do not go
    too harsh here".

    Slurs and accusations used to be dropped here. They are now surfaced with
    a review flag instead (see `review_flags`), because a streamer saying "I
    think they threw that series" is a real esports take and the editor is the
    one who decides whether it runs. Dropping it in code took that decision
    away from him and he never saw the card.

    Still rejected, because no amount of editing makes them publishable:
    empty text, an over-length draft, filler, private information, and terms
    he has explicitly banned.
    """
    draft = tweet_draft.strip()
    quote = verbatim_quote.strip()

    if not quote:
        return False, "empty_quote"
    if not draft:
        return False, "empty_draft"
    if len(draft) > max_draft_chars:
        return False, f"draft_over_{max_draft_chars}_chars"
    if is_filler(quote):
        return False, "quote_too_short_or_filler"

    combined = f"{quote}\n{draft}"
    # Doxxing stays a hard block: an address or phone number is a legal
    # problem, not an editorial call, and the editor cannot un-publish it.
    if contains_private_info(combined):
        return False, "contains_private_information"
    if not profanity_allowed and contains_profanity(combined):
        return False, "profanity_not_allowed"
    if contains_banned_term(combined, banned_terms):
        return False, "banned_term"

    return True, ""


def review_flags(verbatim_quote: str, tweet_draft: str = "") -> list[str]:
    """Sensitive content the editor should see BEFORE picking a card.

    These are not rejections. The card ships to the review deck carrying the
    flag, so the decision belongs to the person who makes it — which is the
    whole point of a review deck.
    """
    combined = f"{verbatim_quote}\n{tweet_draft}"
    flags: list[str] = []
    if contains_slur(combined):
        flags.append("SLUR — reads on a brand account; check before posting")
    if contains_accusation(combined):
        flags.append("ACCUSATION — unproven claim of wrongdoing; verify or "
                     "post as the speaker's opinion")
    if contains_violence_claim(combined):
        flags.append("VIOLENCE — says someone physically attacked someone; "
                     "find the report before posting, or cut the clause")
    return flags


PRIORITY_WEIGHT = {"high": 1.0, "medium": 0.9, "low": 0.8}


def rank_score(
    transcript_score: float,
    editorial_score: float,
    speaker_confidence: float,
    priority: str = "medium",
    has_market: bool = False,
    quote_words: int = 0,
) -> float:
    """Composite ranking (guide 13).

    The transcript*editorial product is the floor; speaker confidence, market
    relevance, streamer priority, and quote completeness adjust it.
    """
    base = transcript_score * editorial_score
    base *= 0.7 + 0.3 * max(0.0, min(1.0, speaker_confidence))
    base *= PRIORITY_WEIGHT.get(priority, 0.9)
    if has_market:
        base *= 1.05
    # Reward a complete thought; taper past ~40 words.
    if quote_words:
        completeness = min(1.0, quote_words / 18.0)
        base *= 0.85 + 0.15 * completeness
        if quote_words > 45:
            base *= 0.95
    return round(base, 6)
