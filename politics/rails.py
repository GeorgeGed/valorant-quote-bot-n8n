"""The rails a politics quote must clear before a human sees it.

A problem of truth BLOCKS: who said it, what exactly was said, whether it accuses
someone or doubts an election. When one of those rails cannot tell, it refuses: a
lost card costs nothing, a card that accuses a named person or doubts an election
costs a great deal.

A problem of form becomes a note the reviewer can see. An edge in the middle of a
sentence moves to a whole sentence and an over-long span is cut by whole
sentences, always rebuilt from the transcript's own words. A moved quote goes back
through the verbatim and speaker checks here and the voice check in run.py, and
the truth rails read both the words it ended up with and the words first proposed,
so a repair can neither add an accusation nor cut one away and pass.

The word lists are block-only, so a gap in them can let a line through but an
over-match can only lose one. `select.py` also asks the model to flag allegations
the lists cannot see, and that flag can likewise only refuse.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from dataclasses import replace
from functools import lru_cache
from itertools import accumulate
from pathlib import Path
from typing import Sequence

_REPO = Path(__file__).resolve().parent.parent
for _path in (str(_REPO), str(_REPO / "worker")):
    if _path not in sys.path:
        sys.path.append(_path)

from matching import reconstruct  # noqa: E402  (worker/matching.py)
from politics.models import ANCHORS, HERE, Binding, Candidate, Episode, TWord, Turn  # noqa: E402

MIN_WORDS = 30
MAX_WORDS = 140
# Up to MAX_WORDS passes, but past this the card says how long the quote is.
LONG_QUOTE_WORDS = 90
MIN_SHARE_OF_ANSWER = 0.25
# The quarter rule stops cherry-picking a short answer. A longer answer holds
# several thoughts, so there it is a note telling the reviewer to read the rest.
SHARE_RULE_MAX_ANSWER = 400

# Another voice this short does not end an answer ("Right.", "mm-hmm"), unless it
# asks something. Widening the answer can only make the 25% rail stricter.
BACKCHANNEL_WORDS = 3
# Diarization edges and word edges disagree by a few tenths of a second.
EDGE_TOLERANCE = 0.5
# Another speaker's turn may graze the span by this much before it counts as crossing.
TURN_GRAZE = 0.25
TIME_MATCH = 0.002
# Longer than any pause inside a sentence. Past this the recogniser lost speech,
# and the words either side only look continuous.
MAX_QUOTE_GAP = 5.0
QUESTION_WORDS = 80

HOUSE_NOTE = "House source: this show is Polymarket-sponsored media."
TRANSLATION_NOTE = (
    "English translation removed: it was written for different edges and no longer "
    "matches the quote. Translate the quote before using it."
)

_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "´": "'", "`": "'"})


def _lowered(text: str) -> str:
    return unicodedata.normalize("NFC", text).translate(_APOSTROPHES).lower()


def _plain(text: str) -> str:
    """No accents, straight apostrophes, case kept."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).translate(_APOSTROPHES)


def fold(text: str) -> str:
    """The form the French and election lists are written in."""
    return _plain(text).lower()


def is_real(text: str) -> bool:
    """A spoken word, as opposed to a punctuation token the transcriber split off."""
    return any(c.isalnum() for c in text)


# -- who said what -----------------------------------------------------------


def label_words(words: Sequence[TWord], turns: Sequence[Turn]) -> list[str | None]:
    """The speaker of each word, index-aligned; None when nobody can be proven.

    A word lands on the turn holding its midpoint. Two speakers active at once,
    or a word in a gap between two different speakers, stays None.
    """
    ordered = sorted(turns, key=lambda t: (t.start, t.end))
    order = sorted(range(len(words)), key=lambda i: (words[i].start + words[i].end) / 2)
    labels: list[str | None] = [None] * len(words)
    active: list[Turn] = []
    upcoming = 0
    closed: Turn | None = None
    for i in order:
        mid = (words[i].start + words[i].end) / 2
        while upcoming < len(ordered) and ordered[upcoming].start <= mid:
            active.append(ordered[upcoming])
            upcoming += 1
        still_open = []
        for turn in active:
            if turn.end >= mid:
                still_open.append(turn)
            elif closed is None or turn.end > closed.end:
                closed = turn
        active = still_open
        speakers = {t.speaker for t in active}
        if speakers:
            labels[i] = speakers.pop() if len(speakers) == 1 else None
            continue
        near = set()
        if closed is not None and mid - closed.end <= EDGE_TOLERANCE:
            near.add(closed.speaker)
        if upcoming < len(ordered) and ordered[upcoming].start - mid <= EDGE_TOLERANCE:
            near.add(ordered[upcoming].speaker)
        if len(near) == 1:
            labels[i] = near.pop()
    return labels


def answer_spans(
    words: Sequence[TWord], labels: Sequence[str | None], cluster: str
) -> list[tuple[int, int]]:
    """Inclusive word-index ranges of each answer the cluster gave."""
    spans: list[tuple[int, int]] = []
    current: tuple[int, int] | None = None
    stray: list[str] = []
    for i, (word, label) in enumerate(zip(words, labels)):
        if label == cluster:
            if current is not None and _ends_answer(stray):
                spans.append(current)
                current = None
            stray = []
            current = (current[0] if current else i, i)
        elif current is not None:
            stray.append(word.text)
    if current is not None:
        spans.append(current)
    return spans


def _ends_answer(stray: list[str]) -> bool:
    return sum(is_real(t) for t in stray) > BACKCHANNEL_WORDS or any("?" in t for t in stray)


def question_span(
    words: Sequence[TWord], labels: Sequence[str | None], cluster: str, answer_first: int
) -> tuple[int, int] | None:
    """The last other speaker's words before an answer, cut back to a sentence start."""
    i = answer_first - 1
    asker: str | None = None
    earliest: int | None = None
    real = 0
    while i >= 0 and labels[i] != cluster and real < QUESTION_WORDS:
        if labels[i] is not None:
            if asker is None:
                asker = labels[i]
            elif labels[i] != asker:
                break
        real += is_real(words[i].text)
        earliest = i
        i -= 1
    if earliest is None or real == 0:
        return None
    if real >= QUESTION_WORDS:
        for j in range(earliest, answer_first - 1):
            if _closes_sentence(words[j].text):
                earliest = j + 1
                break
    return earliest, answer_first - 1


# -- rail 1: allegations -----------------------------------------------------

_WRONGDOING_EN = re.compile(
    r"\b(?:"
    + "|".join(
        [
            r"criminals?(?!\s+(?:justice|code|law|court|courts|procedure)\b)",
            r"crimes?\s+(?:against|family|syndicate|boss)",
            r"(?:commit|commits|committed|committing)\s+(?:\w+\s+){0,2}crimes?",
            r"war\s+crimes?",
            r"crooks?",
            r"crooked",
            r"corrupt(?:ed|ing|ion|s)?",
            r"frauds?",
            r"fraudsters?",
            r"fraudulent(?:ly)?",
            r"defraud\w*",
            r"liars?",
            r"lied",
            r"lying(?!\s+(?:down|on|in|around)\b)",
            r"lies(?!\s+(?:ahead|in|with|at|on|within|behind|beneath|before|down)\b)",
            r"lie(?!\s+(?:down|in|on|at|ahead|with|low|detector)\b)",
            r"brib(?:e|es|ed|ing|ery)",
            r"kickbacks?",
            r"pay-?offs?",
            r"paid\s+off",
            r"on\s+the\s+take",
            r"in\s+the\s+pocket\s+of",
            r"bought\s+and\s+paid\s+for",
            r"embezzl\w+",
            r"launder\w+",
            r"racketeer\w*",
            r"extort\w*",
            r"perjur\w+",
            r"thief",
            r"thieves",
            r"stole",
            r"stolen",
            r"steal(?:s|ing)?",
            r"cheat(?:s|ed|ing|er|ers)?",
            r"felons?",
            r"felon(?:y|ies)",
            r"convicted",
            r"indict\w*",
            r"rapists?",
            r"molesters?",
            r"pa?edophil\w+",
            r"sex(?:ual)?\s+(?:offender|predator)s?",
            r"murderers?",
            r"traitors?",
            r"treason\w*",
            r"con\s+(?:man|men|artists?)",
            r"grifters?",
            r"swindl\w+",
            r"scam(?:s|mer|mers|ming)?",
            r"cover-?\s?ups?",
            r"covered\s+up",
            r"blackmail\w*",
            r"(?:broke|breaking|broken)\s+the\s+law",
            r"abuse\s+of\s+power",
        ]
    )
    + r")\b"
)

# Written without accents; searched against fold(text).
_WRONGDOING_FR = re.compile(
    r"\b(?:"
    + "|".join(
        [
            r"(?<!cour\s)(?<!code\s)(?<!droit\s)criminel(?:le)?s?",
            r"crimes?\s+(?:de\s+guerre|contre\s+l'humanite|d'etat)",
            r"(?:a|ont|avoir|aurait|auraient)\s+commis\s+(?:\w+\s+){0,2}crimes?",
            r"delinquante?s?",
            r"voyous?",
            r"truands?",
            r"bandits?",
            r"malfrats?",
            r"mafieu\w+",
            r"mafias?",
            r"racket\w*",
            r"escrocs?",
            r"escroquer\w+",
            r"corrompue?s?",
            r"corrompre",
            r"corrompt",
            r"corrompent",
            r"corrupteurs?",
            r"fraudes?",
            r"fraudeu(?:r|rs|se|ses)",
            r"frauduleu\w+",
            r"frauder",
            r"menteu(?:r|rs|se|ses)",
            r"mensonge\w*",
            r"ment",
            r"mentent",
            r"mentez",
            r"menti",
            r"mentir",
            r"mentait",
            r"mentaient",
            r"mentira",
            r"pots?[-\s]de[-\s]vin",
            r"dessous[-\s]de[-\s]table",
            r"retrocommissions?",
            r"detournements?",
            r"detourn\w+\s+(?:de\s+l'|des\s+|de\s+)(?:argent|fonds)",
            r"blanchiment",
            r"blanchi\w*\s+(?:de\s+l'|d')argent",
            r"voleu(?:r|rs|se|ses)",
            r"(?:a|ont|avoir|aurait|auraient)\s+vole",
            r"abus\s+de\s+biens\s+sociaux",
            r"prise\s+illegale\s+d'interets?",
            r"trafic\s+d'influence",
            r"favoritisme",
            r"concussion",
            r"recel",
            r"emplois?\s+fictifs?",
            r"conflits?\s+d'interets?",
            r"parjure\w*",
            r"faux\s+temoignage",
            r"condamnee?s?\s+(?:pour|a)",
            r"mise?\s+en\s+examen",
            r"inculpee?s?",
            r"violeurs?",
            r"pedophil\w+",
            r"pedocriminel\w*",
            r"assassins?",
            r"meurtrier\w*",
            r"traitres?",
            r"haute\s+trahison",
            r"faussaires?",
            r"magouill\w+",
            r"pourrie?s?",
            r"tricheu(?:r|rs|se|ses)",
            r"(?:a|ont|avoir|aurait|auraient)\s+triche",
            r"imposteurs?",
            r"dans\s+la\s+poche\s+de",
            r"a\s+la\s+solde\s+de",
        ]
    )
    + r")\b"
)

# A government or party in the abstract, searched against _plain(text).
_INSTITUTION = re.compile(
    r"\b(?:"
    + "|".join(
        [
            r"(?:[\w'-]+\s+)?(?:government|administration|regime)s?",
            r"(?:[\w'-]+\s+)?part(?:y|ies)",
            r"(?:the\s+)?(?:white\s+house|kremlin|congress|parliament)",
            r"(?:the\s+)?(?:democrats|republicans|gop|tories|conservatives|labour)",
            r"the\s+(?:far[-\s])?(?:left|right)",
            r"the\s+state",
            r"(?:l'|le\s+|ce\s+|notre\s+|votre\s+)?gouvernement(?:\s+[A-Z][\w'-]+)?",
            r"(?:l'|le\s+|ce\s+)?(?:executif|pouvoir)",
            r"l'etat",
            r"(?:le\s+|ce\s+|un\s+|les\s+|des\s+)?partis?(?:\s+\w+)?",
            r"(?:le\s+)?rassemblement\s+national",
            r"rn|lfi|ps|lr",
            r"(?:la\s+)?france\s+insoumise",
            r"(?:les\s+)?(?:insoumis|republicains|socialistes|macronistes|ecologistes|communistes)",
            r"(?:la\s+)?(?:gauche|droite|majorite)",
            r"l'opposition",
            r"(?:l')?extreme[-\s](?:droite|gauche)",
            r"renaissance|reconquete|matignon|l'elysee",
        ]
    )
    + r")\b",
    re.IGNORECASE,
)

# A person, or a pronoun standing in for one. Searched against fold(text).
_PERSON = re.compile(
    r"\b(?:"
    + "|".join(
        [
            r"he|she|him|his|her|hers|himself|herself",
            r"guy|man|woman|lady|gentleman",
            r"opponent|rival",
            r"president|vice\s+president|prime\s+minister|premier|chancellor",
            r"senator|congress(?:man|woman)|representative|governor|mayor|minister",
            r"secretary|ambassador|speaker|ceo|chairman|chairwoman|judge|prosecutor",
            r"attorney\s+general|candidate|nominee|director",
            r"il(?!\s+(?:faut|fallait|faudra|faudrait|y\b|s'agit|semble|parait))",
            r"elle|lui|celui|celle|mec|type|bonhomme|monsieur|madame",
            r"adversaires?|rivale?",
            r"presidente?|premiere?\s+ministre|senat(?:eur|rice)|deputee?|maire|ministre",
            r"ambassadeur|ambassadrice|candidate?|juge|procureure?|patronne?|dirigeante?",
        ]
    )
    + r")\b"
)

# Capitalised words that are not somebody. Anything else capitalised is a name.
_ORDINARY_CAPS = frozenset(
    """
    the this these those that they we i i'm i've you it its and but so because if
    when no yes look well now our their there what how why who all every everyone
    my your americans american america united states france french europe european
    god monday tuesday wednesday thursday friday saturday sunday january february
    march april may june july august september october november december
    le la les ce cet cette ces ils elles on nous vous je et mais donc car si quand
    oui non alors bon notre nos votre vos leur leurs tout tous toute toutes
    francais francaise francaises europeen europeens europeenne europeennes dieu
    amerique etats-unis lundi mardi mercredi jeudi vendredi samedi dimanche janvier
    fevrier mars avril mai juin juillet aout septembre octobre novembre decembre
    """.split()
)

_TOKEN_EDGES = ".,;:!?\"()[]«»“”—–-"


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def _could_be_about_someone(sentence: str) -> bool:
    """False only when the sentence's target is provably a government or party."""
    remainder, institutions = _INSTITUTION.subn(" ", _plain(sentence))
    if not institutions:
        return True
    if _PERSON.search(remainder.lower()):
        return True
    for token in remainder.split():
        core = token.strip(_TOKEN_EDGES).split("'")[-1]
        if core[:1].isupper() and core.lower() not in _ORDINARY_CAPS:
            return True
    return False


def find_allegation(text: str) -> str | None:
    """The wrongdoing term that makes `text` an allegation, or None."""
    for sentence in _sentences(text):
        hit = _WRONGDOING_EN.search(_lowered(sentence)) or _WRONGDOING_FR.search(fold(sentence))
        if hit and _could_be_about_someone(sentence):
            return hit.group(0)
    return None


# -- rail 2: election integrity ----------------------------------------------

# Written without accents; searched against fold(text).
_ELECTION_ALWAYS = re.compile(
    r"\b(?:"
    + "|".join(
        [
            r"rigged|rigging|rig\s+(?:the|this|that|an?)",
            r"vote\s+counts?|vote[-\s]counting",
            r"count(?:ed|ing|s)?\s+(?:\w+\s+){0,2}(?:votes?|ballots?)",
            r"(?:votes?|ballots?)\s+(?:\w+\s+){0,2}counted",
            r"recounts?",
            r"ballot[-\s](?:box\s+)?(?:stuffing|harvesting|fraud)",
            r"(?:voter|voting|election|electoral)\s+fraud",
            r"stolen\s+(?:\w+\s+)?elections?",
            r"(?:stole|steal|stealing|stolen)\s+(?:the|this|that|an|our|my|their)\s+"
            r"(?:\w+\s+)?(?:election|vote|votes|race|primary|presidency)",
            r"stop\s+the\s+steal",
            r"certif\w+\s+(?:the\s+|those\s+|these\s+|that\s+)?(?:results?|elections?|votes?|count)",
            r"truqu\w+|trucage",
            r"fraudes?\s+electorales?",
            r"bourrage\s+d'urnes|bourr\w+\s+(?:les\s+)?urnes",
            r"depouill\w+",
            r"recompt\w+",
            r"(?:decomptes?|comptage)\s+des\s+(?:voix|bulletins|votes)",
            r"(?:elections?|scrutins?|presidentielles?|votes?)\s+"
            r"(?:volee?s?|annulee?s?|invalidee?s?|frauduleu\w+)",
            r"vol\w*\s+(?:l'|la\s+|le\s+|les\s+)(?:election|presidentielle|scrutin|vote)\w*",
            r"(?:valid|invalid|annul|certifi)\w+\s+(?:l'|la\s+|le\s+|les\s+)"
            r"(?:election|presidentielle|scrutin|resultats?)\w*",
            r"proclam\w+\s+(?:des\s+|les\s+|du\s+)?resultats?",
            r"machines?\s+a\s+voter",
        ]
    )
    + r")\b"
)

_ELECTION_ISSUE = re.compile(
    r"\b(?:certif\w+|fraud\w*|stolen|stole|steal\w*|irregularit\w+|homologu\w+)\b"
)

_ELECTION_CONTEXT = re.compile(
    r"\b(?:elections?|electoral|electorale?s?|electors?|votes?|voters?|voting|ballots?|polls?"
    r"|scrutins?|presidentielles?|legislatives?|municipales?|urnes?|voix|bulletins?"
    r"|suffrages?|midterms?|primar(?:y|ies))\b"
)


def find_election_integrity(text: str) -> str | None:
    folded = fold(text)
    hit = _ELECTION_ALWAYS.search(folded)
    if hit:
        return hit.group(0)
    issue = _ELECTION_ISSUE.search(folded)
    if issue and _ELECTION_CONTEXT.search(folded):
        return issue.group(0)
    return None


# -- rail 3: satire, impressions, comedy, AI voice ---------------------------

_NOT_A_REAL_VOICE = (
    r"deep[-\s]?fake\w*|ai[-\s]voice|ai[-\s]generated|voice[-\s]clon\w*|synthetic\s+voice"
    r"|voix\s+(?:de\s+synthese|clonee?s?|artificielles?|generee?s?)"
    r"|generee?s?\s+par\s+(?:l')?ia"
)

_SATIRE_FEED = re.compile(
    r"\b(?:satir\w*|parod\w*|comed\w*|humoris\w*|humour|stand[-\s]?up|sketch\w*|impressions?"
    r"|imperson\w*|imitat\w*|canular\w*|guignols?|saturday\s+night\s+live|snl|daily\s+show"
    r"|last\s+week\s+tonight|the\s+onion|" + _NOT_A_REAL_VOICE + r")\b"
)

# Narrower than the feed list: "j'ai l'impression" and "avec humour" are ordinary
# French in a serious interview's description.
_SATIRE_EPISODE = re.compile(
    r"\b(?:satire|satirique|parodie|parody|comedian|comedien\w*|humoriste\w*"
    r"|stand[-\s]?up\s+comic|sketch|impressions?\s+of|imperson\w*|imitations?\s+d\w*|imitat(?:eur|rice)"
    r"|canular|" + _NOT_A_REAL_VOICE + r")\b"
)

_SATIRE_FLAGS = ("satire", "parody", "comedy", "impressions", "ai_voice")


@lru_cache(maxsize=1)
def _configured_feeds() -> dict[str, dict]:
    payload = json.loads((HERE / "config" / "feeds.json").read_text(encoding="utf-8"))
    # A disabled feed is still a known source: it is only not fetched any more.
    return {feed["id"]: feed for feed in payload["feeds"] + payload.get("disabled", [])}


def feed_for(ep: Episode) -> dict | None:
    return _configured_feeds().get(ep.feed)


def _rail3(feed: dict | None, ep: Episode) -> str | None:
    if feed is None:
        return f"rail3_source: feed {ep.feed!r} is not configured, so satire cannot be ruled out"
    for flag in _SATIRE_FLAGS:
        if feed.get(flag):
            return f"rail3_source: feed is marked {flag}"
    hit = _SATIRE_FEED.search(fold(" ".join([feed.get("id", ""), feed.get("show", ""), ep.show])))
    if hit:
        return f"rail3_source: feed reads as satire, comedy or AI voice ({hit.group(0)})"
    hit = _SATIRE_EPISODE.search(fold(" ".join([ep.title, ep.description])))
    if hit:
        return f"rail3_source: episode reads as satire, comedy or AI voice ({hit.group(0)})"
    return None


# -- rail 5: elision ---------------------------------------------------------

_ELISION = re.compile(r"\.\s*\.\s*\.|…|\[|\]")


def has_elision(text: str) -> bool:
    return bool(_ELISION.search(text))


# -- rail 6: sentence edges --------------------------------------------------

_CLOSERS = "\"'»”’)]"
_OPENERS = "\"'«“‘([¿¡"
_ABBREVIATIONS = frozenset(
    "mr mrs ms dr sen gov rep rev gen col lt capt prof st jr sr vs etc m mme mlle dept inc ltd corp".split()
)


def _is_abbreviation(text: str) -> bool:
    core = text.strip().rstrip(_CLOSERS)
    if re.fullmatch(r"(?:[^\W\d_]\.)+", core):
        return True
    return core.endswith(".") and core[:-1].lower() in _ABBREVIATIONS


def _closes_sentence(text: str) -> bool:
    core = text.strip().rstrip(_CLOSERS)
    return core[-1:] in {".", "!", "?"} and not _is_abbreviation(text)


def _opens_sentence(text: str) -> bool:
    core = text.strip().lstrip(_OPENERS)
    return bool(core) and (core[0].isupper() or core[0].isdigit())


_NO_PUNCTUATION = "rail6_boundary: the transcript has no sentence punctuation, so no edge can be proven"


def _starts_sentence(
    words: Sequence[TWord],
    labels: Sequence[str | None],
    cluster: str,
    i: int,
    answer: tuple[int, int],
) -> bool:
    """Word `i` is the speaker's and opens a sentence or the answer."""
    if not is_real(words[i].text) or labels[i] != cluster or not _opens_sentence(words[i].text):
        return False
    if i == answer[0]:
        return True
    before = i - 1
    # Step over a backchannel; a terminator may be its own token ("vraiment" "?").
    while before > answer[0] and (
        not words[before].text.strip()
        or (is_real(words[before].text) and labels[before] != cluster)
    ):
        before -= 1
    return _closes_sentence(words[before].text)


def _ends_sentence(
    words: Sequence[TWord],
    labels: Sequence[str | None],
    cluster: str,
    j: int,
    answer: tuple[int, int],
) -> bool:
    """Word `j` closes a sentence and the speaker's next word opens another."""
    if not _closes_sentence(words[j].text):
        return False
    after = j + 1
    while after <= answer[1] and not is_real(words[after].text):
        after += 1
    if after > answer[1]:
        return True
    # The diarizer often flips the first word of the next sentence ("I" "can't").
    # A real backchannel ("Right.") carries its own terminator, so it falls through.
    flipped_opener = (
        labels[after] != cluster
        and _opens_sentence(words[after].text)
        and not _closes_sentence(words[after].text)
    )
    if flipped_opener:
        return True
    while after <= answer[1] and (labels[after] != cluster or not is_real(words[after].text)):
        after += 1
    return after > answer[1] or _opens_sentence(words[after].text)


def _rail6(
    words: Sequence[TWord],
    labels: Sequence[str | None],
    cluster: str,
    first: int,
    last: int,
    answer: tuple[int, int],
) -> str | None:
    if not any(_closes_sentence(w.text) for w in words):
        return _NO_PUNCTUATION
    if not _starts_sentence(words, labels, cluster, first, answer):
        return "rail6_boundary: first word is not at a sentence or turn start"
    if not _ends_sentence(words, labels, cluster, last, answer):
        return "rail6_boundary: last word is not at a sentence end"
    return None


def _span_problem(
    words: Sequence[TWord],
    labels: Sequence[str | None],
    turns: Sequence[Turn],
    cluster: str,
    first: int,
    last: int,
) -> str | None:
    """Why this word range cannot be quoted as the cluster's own unbroken speech."""
    for i in range(first, last + 1):
        if is_real(words[i].text) and labels[i] != cluster:
            who = labels[i] or "nobody provable"
            return f"rail7_speaker: {words[i].text.strip()!r} belongs to {who}, not {cluster}"
    start, end = words[first].start, words[last].end
    for turn in turns:
        if turn.speaker != cluster and min(turn.end, end) - max(turn.start, start) > TURN_GRAZE:
            return f"rail7_speaker: span crosses a turn by {turn.speaker}"
    span = words[first : last + 1]
    hole = max((b.start - a.end for a, b in zip(span, span[1:])), default=0.0)
    if hole > MAX_QUOTE_GAP:
        return f"verbatim: the quote bridges a {hole:.1f}s hole in the transcript"
    return None


def _repair_span(
    words: Sequence[TWord],
    labels: Sequence[str | None],
    turns: Sequence[Turn],
    cluster: str,
    first: int,
    last: int,
    answer: tuple[int, int],
) -> tuple[int, int] | str:
    """The word range to quote, or the refusal when no range can be defended.

    A sound span comes back untouched. Otherwise each bad edge is tried at the
    sentence boundary outside it and the one inside it, and the longest range
    within the limits wins, so a quote is extended whenever it can be and cut only
    when it has to be. A range still over the maximum loses whole sentences from
    its ends.
    """
    spoken = [0, *accumulate(int(is_real(w.text)) for w in words)]

    def size(a: int, b: int) -> int:
        return spoken[b + 1] - spoken[a]

    problem = _rail6(words, labels, cluster, first, last, answer)
    if problem is None and size(first, last) <= MAX_WORDS:
        return first, last
    if problem == _NO_PUNCTUATION:
        return problem

    inside = range(answer[0], answer[1] + 1)
    starts = [i for i in inside if _starts_sentence(words, labels, cluster, i, answer)]
    ends = [j for j in inside if _ends_sentence(words, labels, cluster, j, answer)]
    out_start = next((i for i in reversed(starts) if i <= first), None)
    in_start = next((i for i in starts if i >= first), None)
    out_end = next((j for j in ends if j >= last), None)
    in_end = next((j for j in reversed(ends) if j <= last), None)

    windows = [
        (s, e)
        for s in dict.fromkeys((out_start, in_start))
        for e in dict.fromkeys((out_end, in_end))
        if s is not None and e is not None and s <= e
    ]
    usable = [
        (s, e)
        for s, e in windows
        if _span_problem(words, labels, turns, cluster, s, e) is None
        and not has_elision(reconstruct(words[s : e + 1]))
    ]
    fits = [w for w in usable if MIN_WORDS <= size(*w) <= MAX_WORDS]
    if fits:
        return max(fits, key=lambda w: size(*w))

    # Whole sentences off the end first: a later sentence leans on an earlier one
    # ("that state"), so the opening goes only if nothing else will fit.
    if in_start is not None and in_end is not None:
        for s in starts:
            for e in reversed(ends):
                if in_start <= s <= e <= in_end and MIN_WORDS <= size(s, e) <= MAX_WORDS:
                    return s, e

    if problem is None:
        return f"rail4_length: {size(first, last)} words is over {MAX_WORDS} and no run of whole sentences fits"
    longest = max(usable, key=lambda w: size(*w), default=None)
    if longest is not None and size(*longest) < MIN_WORDS:
        return f"rail4_length: {size(*longest)} words is under {MIN_WORDS}, even at whole sentences"
    return f"rail6_boundary: no whole sentences of {MIN_WORDS} to {MAX_WORDS} words by {cluster} around this span"


# -- the notes ---------------------------------------------------------------

_CHECKABLE = re.compile(
    r"\d[\d.,:/-]*\s?%?|%"
    r"|\b(?:percent|per\s+cent|pour\s*cent|percentage)\b"
    r"|\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty"
    r"|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|trillion|dozen"
    r"|deux|trois|quatre|cinq|sept|huit|neuf|dix|onze|douze|treize|quatorze|quinze|seize"
    r"|vingt|trente|quarante|cinquante|soixante|cent|cents|mille|millions?|milliards?"
    r"|moitie|tiers|quart|dizaines?|douzaines?|centaines?|milliers?)\b"
    r"|\b(?:january|february|april|june|july|august|september|october|november|december"
    r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
    r"|janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre"
    r"|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche"
    r"|tomorrow|yesterday|demain|hier)\b"
    r"|\b(?:next|last|this)\s+(?:week|month|year|spring|summer|fall|autumn|winter)\b"
    r"|\b(?:la\s+semaine|le\s+mois|l'an|l'annee)\s+(?:prochaine?|derniere?)\b"
    r"|\bcette\s+annee\b"
)
# Ordinary words unless capitalised.
_CHECKABLE_CASED = re.compile(r"\b(?:May|March)\b")


def _checkable_items(quote: str) -> list[str]:
    plain = _plain(quote)
    found = [m.group(0).strip() for m in _CHECKABLE.finditer(plain.lower())]
    found += [m.group(0) for m in _CHECKABLE_CASED.finditer(plain)]
    return list(dict.fromkeys(item for item in found if item))


def _add_note(candidate: Candidate, note: str) -> None:
    if note not in candidate.notes:
        candidate.notes.append(note)


# -- apply -------------------------------------------------------------------


def _locate(candidate: Candidate, words: Sequence[TWord]) -> tuple[int, int] | None:
    """The word range at the candidate's timestamps, if it reads as the quote."""
    firsts = [i for i, w in enumerate(words) if abs(w.start - candidate.start) <= TIME_MATCH]
    lasts = [i for i, w in enumerate(words) if abs(w.end - candidate.end) <= TIME_MATCH]
    for first in firsts:
        for last in lasts:
            if last >= first and reconstruct(words[first : last + 1]) == candidate.quote:
                return first, last
    return None


def binding_problem(binding: Binding | None) -> str | None:
    """Rail 8: why this binding proves nobody, or None when it holds."""
    if binding is None or not binding.name or not binding.cluster or binding.refusal:
        reason = binding.refusal if binding and binding.refusal else "nobody is bound to this audio"
        return f"rail8_binding: {reason}"
    if binding.anchor not in ANCHORS:
        return f"rail8_binding: anchor {binding.anchor!r} does not prove who is speaking"
    if binding.windowed and not binding.end > binding.start >= 0:
        return f"rail8_binding: the window {binding.start}-{binding.end}s holds nothing"
    return None


def window_problem(binding: Binding | None, start: float, end: float) -> str | None:
    """Rail 8: a span not wholly inside the binding's window is nobody's.

    A guest is bound from their introduction to the next one. Outside that the
    same voice cluster can be someone else entirely, as when a diarizer merges
    two correspondents, so a quote that leaves the window is refused, not cut.
    """
    if binding is None or binding.holds(start, end):
        return None
    return (
        f"rail8_window: {start:.1f}-{end:.1f}s is not wholly inside {binding.name}'s segment "
        f"{binding.start:.1f}-{binding.end:.1f}s"
    )


def _answer_at(
    words: Sequence[TWord], labels: Sequence[str | None], cluster: str, first: int
) -> tuple[int, int] | None:
    return next((a for a in answer_spans(words, labels, cluster) if a[0] <= first <= a[1]), None)


def _moved_note(words: Sequence[TWord], first: int, last: int, new_first: int, new_last: int) -> str:
    """What moved, in the reviewer's terms."""

    def real(a: int, b: int) -> int:
        return sum(is_real(w.text) for w in words[a:b])

    moves = []
    if new_first < first:
        moves.append(f"start moved {real(new_first, first)} words earlier")
    elif new_first > first:
        moves.append(f"start moved {real(first, new_first)} words later")
    if new_last > last:
        moves.append(f"end moved {real(last + 1, new_last + 1)} words later")
    elif new_last < last:
        moves.append(f"end moved {real(new_last + 1, last + 1)} words earlier")
    return f"Edges moved to whole sentences: {', '.join(moves)}. Every word is still the transcript's."


_PREPARED_TITLE = re.compile(r"\b(?:remarks|address|speech|statement|allocution|discours|declaration)\b")


def _is_prepared_remarks(ep: Episode, binding: Binding, preceding: str) -> bool:
    """An official feed's remarks, and nobody asked the question this answers.

    All three must hold, so a reporter's question inside a remarks video keeps
    the hard rule, and an unclear case stays on the stricter side.
    """
    return (
        binding.anchor == "official_single_speaker"
        and bool(_PREPARED_TITLE.search(fold(ep.title)))
        and "?" not in preceding
    )


def _first_refusal(
    candidate: Candidate,
    ep: Episode,
    words: Sequence[TWord],
    turns: Sequence[Turn],
    binding: Binding | None,
    feed: dict | None,
) -> str | None:
    """Judge a candidate, moving its edges and adding its notes as it goes."""
    unproven = binding_problem(binding)
    if unproven:
        return unproven

    source = _rail3(feed, ep)
    if source:
        return source

    if has_elision(candidate.quote):
        return "rail5_elision: quote contains an elision"

    located = _locate(candidate, words)
    if located is None:
        return "verbatim: the quote is not the transcript's words at its timestamps"
    first, last = located
    outside = window_problem(binding, words[first].start, words[last].end)
    if outside:
        return outside
    labels = label_words(words, turns)
    cluster = binding.cluster

    problem = _span_problem(words, labels, turns, cluster, first, last)
    if problem:
        return problem
    answer = _answer_at(words, labels, cluster, first)
    if answer is None:
        return f"rail7_speaker: the span is not inside an answer by {cluster}"

    proposed = candidate.quote
    settled = _repair_span(words, labels, turns, cluster, first, last, answer)
    if isinstance(settled, str):
        return settled
    if settled != (first, last):
        moved_note = _moved_note(words, first, last, *settled)
        first, last = settled
        span = words[first : last + 1]
        candidate.quote = reconstruct(span)
        candidate.start = round(float(span[0].start), 3)
        candidate.end = round(float(span[-1].end), 3)
        if has_elision(candidate.quote):
            return "rail5_elision: the repaired quote contains an elision"
        if _locate(candidate, words) != (first, last):
            return "verbatim: the repaired quote is not the transcript's words at its timestamps"
        outside = window_problem(binding, words[first].start, words[last].end)
        if outside:
            return outside
        problem = _span_problem(words, labels, turns, cluster, first, last)
        if problem:
            return problem
        candidate.notes.append(moved_note)

    span = words[first : last + 1]
    count = sum(is_real(w.text) for w in span)
    if count < MIN_WORDS:
        return f"rail4_length: {count} words is under {MIN_WORDS}"
    if count > MAX_WORDS:
        return f"rail4_length: {count} words is over {MAX_WORDS}"
    if count > LONG_QUOTE_WORDS:
        candidate.notes.append(f"Long quote: {count} words.")

    asked = question_span(words, labels, cluster, answer[0])
    preceding = reconstruct(words[asked[0] : asked[1] + 1]) if asked else ""

    answer_words = sum(
        is_real(words[i].text) and labels[i] == cluster for i in range(answer[0], answer[1] + 1)
    )
    if count / answer_words < MIN_SHARE_OF_ANSWER:
        if answer_words <= SHARE_RULE_MAX_ANSWER and not _is_prepared_remarks(ep, binding, preceding):
            return f"rail4_length: {count} of a {answer_words}-word answer is under a quarter of it"
        candidate.notes.append(f"Taken from a long answer ({answer_words} words): read the rest before using it.")

    boundary = _rail6(words, labels, cluster, first, last, answer)
    if boundary:
        return boundary

    # Both versions of the quote answer to these rails: what the card will print,
    # and what was proposed, so that moving an edge cannot launder a line.
    # Whether an answer is about a stolen election can depend entirely on what it
    # was asked, so the question and the answer are read together.
    together = " ".join(
        [candidate.quote, proposed, candidate.translation, candidate.subject, candidate.question, preceding]
    )
    term = find_election_integrity(together)
    if term:
        return f"rail2_election: {term!r}"

    # The subject and translation are model-written and print on the card, so they
    # answer to the same rails as the speaker's own words. A question that makes
    # the accusation counts too, because the card prints it above the answer.
    for field, text in (
        ("quote", candidate.quote),
        ("quote as proposed", proposed),
        ("translation", candidate.translation),
        ("subject", candidate.subject),
        ("question", candidate.question),
        ("question", preceding),
    ):
        term = find_allegation(text)
        if term:
            return f"rail1_allegation: {term!r} in the {field}"

    # Written for other edges, a translation would misstate what this quote says.
    if candidate.quote != proposed and candidate.translation:
        candidate.translation = ""
        candidate.notes.append(TRANSLATION_NOTE)
    return None


def apply_rails(
    candidate: Candidate,
    ep: Episode,
    words: Sequence[TWord],
    turns: Sequence[Turn],
    binding: Binding | None,
    feed: dict | None = None,
) -> Candidate:
    """Set `candidate.refused` to the first rail it fails, or settle it and add its notes.

    A refused candidate keeps the words it arrived with, so the review log shows
    what was proposed. A candidate that passes may have new edges: the caller must
    read `quote`, `start` and `end` after this. A candidate already refused keeps
    its first reason. `feed` overrides the lookup in config/feeds.json.
    """
    if candidate.refused:
        return candidate
    resolved = feed if feed is not None else feed_for(ep)
    trial = replace(candidate, notes=list(candidate.notes))
    refusal = _first_refusal(trial, ep, words, turns, binding, resolved)
    if refusal:
        candidate.refused = refusal
        return candidate
    candidate.quote = trial.quote
    candidate.start = trial.start
    candidate.end = trial.end
    candidate.translation = trial.translation
    for note in trial.notes:
        _add_note(candidate, note)
    if resolved.get("house_source"):
        _add_note(candidate, HOUSE_NOTE)
    items = _checkable_items(candidate.quote)
    if items:
        shown = ", ".join(items[:6])
        _add_note(candidate, f"Contains a number, percentage or date ({shown}): check it against the audio.")
    return candidate


def settled_span(
    candidate: Candidate,
    words: Sequence[TWord],
    turns: Sequence[Turn],
    cluster: str,
    labels: Sequence[str | None] | None = None,
) -> tuple[float, float, str]:
    """Where the rails will leave this quote: (start, end, words).

    `select` dedupes on this, since two proposals inside one sentence become the
    same quote once their edges move. A quote the rails will refuse stays put.
    """
    own = (candidate.start, candidate.end, candidate.quote)
    located = _locate(candidate, words)
    if located is None:
        return own
    first, last = located
    labels = labels if labels is not None else label_words(words, turns)
    answer = _answer_at(words, labels, cluster, first)
    if answer is None or _span_problem(words, labels, turns, cluster, first, last):
        return own
    settled = _repair_span(words, labels, turns, cluster, first, last, answer)
    if isinstance(settled, str):
        return own
    span = words[settled[0] : settled[1] + 1]
    return round(float(span[0].start), 3), round(float(span[-1].end), 3), reconstruct(span)
