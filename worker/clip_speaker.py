"""Who is actually speaking in a YouTube clip.

Clip channels title their uploads after the speaker — "FNS On MIBR Getting
Eliminated By LOUD", "LEV spike: 'If there is one thing...'" — and the rules
say to credit the streamer, not the re-uploader, because the YouTuber took it
from the stream.

The pipeline had no way to know that. Running a clip meant passing
`--streamer youtube`, so ten cards came out bylined "🎙️ youtube on ..." with
a credit reading "[youtube Stream, Aug 30]". That was patched by hand once;
this is the same mapping in code so it survives the next run.

A title that does not clearly name a speaker returns "" rather than a guess.
An unattributed card can be fixed by an editor; a confidently wrong byline is
the attribution bug all over again.
"""

from __future__ import annotations

import re

# "FNS On MIBR ...", "FNS Explains Why ...", "FNS Gives Tips ..."
# The speaker is whatever precedes the verb.
#
# The verb list is the whole mechanism, so it has to cover how clip channels
# actually write. "t3xture Gets Real About How HARD This Year Has Been" went
# unattributed because "Gets" was missing — the run warned instead of guessing,
# which is right, but the card would have needed a manual byline.
CLIP_TITLE = re.compile(
    r"^(?P<who>[\w0-9]{2,16})\s+"
    r"(?:On|Explains?|Talks?|Gives?|Makes?|Reacts?|Thoughts|Takes?|Becomes?|"
    r"Glazes?|Says?|Breaks?|Reveals?|Answers?|Responds?|Shares?|Loses?|"
    r"Gets|Opens|Admits|Claims|Calls|Picks|Ranks|Predicts|Compares|"
    r"Defends|Questions|Doubles|Weighs|Addresses|Confirms|Denies)\b",
    re.I,
)

# "LEV spike: \"If there is one thing...\"" — team then player, then a colon.
# "G2 jawgemo talks about ..." — team then player, then a verb.
INTERVIEW_TITLE = re.compile(
    r"^(?P<team>[A-Z0-9ÜÖÄ]{2,4})\s+(?P<who>[\w0-9]{2,16})\s*(?::|\btalks\b|\bspeaks\b)",
)

# "valyn speaks on ...", "Romanilly explains how ...", "Darker speaks out on ..."
PLAIN_TITLE = re.compile(
    r"^(?P<who>[\w0-9]{2,16})\s+"
    r"(?:speaks?|explains?|talks?|reflects?|discusses)\b",
    re.I,
)

# Words that look like handles but never are. A title starting "The N4RRATE
# redemption arc" must not make "The" the speaker.
NOT_A_SPEAKER = {
    "the", "how", "why", "what", "when", "who", "this", "that", "his", "her",
    "new", "top", "best", "worst", "every", "all", "our", "their", "vct",
    "valorant", "champions", "masters", "watch", "full", "live", "breaking",
}


def speaker_from_title(title: str) -> str:
    """The handle of whoever is talking, or "" when the title does not say.

    Deliberately conservative: a wrong byline puts words in someone's mouth,
    which is the worst failure this desk has.
    """
    text = (title or "").strip()
    if not text:
        return ""
    # Strip leading emoji/punctuation noise like "🚨 " before matching.
    text = re.sub(r"^[^\w]+", "", text)

    for pattern in (INTERVIEW_TITLE, CLIP_TITLE, PLAIN_TITLE):
        found = pattern.match(text)
        if not found:
            continue
        who = found.group("who")
        if who.lower() in NOT_A_SPEAKER:
            continue
        return who
    return ""


def credit_kind(channel_kind: str) -> str:
    """How to describe the source in the credit line.

    An interview credits the interviewer alongside the speaker; a clip channel
    gets no credit at all, because the clipper took it from the stream.
    """
    return "interview" if channel_kind == "interviews" else "Stream"
