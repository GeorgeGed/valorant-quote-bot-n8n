"""One pass over every politics feed: audio in, review cards out. Runs dark.

From the repo root, with the keys in the environment of that one command:
    OPENAI_API_KEY=... FLICKR_API_KEY=... politics/.venv/bin/python -m politics.run --max-hours 14 --fresh-select

A rerun over transcripts already paid for, into another folder, never calls the
transcriber and reuses the saved proposals:
    FLICKR_API_KEY=... politics/.venv/bin/python -m politics.run --max-hours 14 --cached-only --out DIR

Writes OUT/cards.json, OUT/held-quotes.json, OUT/img/ and OUT/run.json, where OUT
is --out or DATA/out. Every quote that cleared selection and was refused later is
in held-quotes.json with its words and its reason, so nothing is dropped unseen.
Photos come from the vetted pool at DATA/photos/pool/<slug>/pool.json first.
Nothing here posts, sends or deploys. A feed or an episode that fails is recorded
and the run carries on, because a partial deck that says what it is missing
beats no deck.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Sequence
from urllib.parse import unquote

if __package__ in (None, ""):
    # Run as a plain script: politics/ on sys.path would shadow the stdlib select.
    _here = str(Path(__file__).resolve().parent)
    sys.path[:] = [p for p in sys.path if os.path.realpath(p or os.curdir) != _here]
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "politics"

import importlib

asr = importlib.import_module("politics.asr")
frames = importlib.import_module("politics.frames")
market_data = importlib.import_module("politics.markets")
models = importlib.import_module("politics.models")
photos = importlib.import_module("politics.photos")
rails = importlib.import_module("politics.rails")
chooser = importlib.import_module("politics.select")
sources = importlib.import_module("politics.sources")
speakers = importlib.import_module("politics.speakers")

from politics.models import Binding, Candidate, Card, Episode, TWord, Turn  # noqa: E402

log = logging.getLogger("politics.run")

MAX_AUDIO_HOURS = 7.0
# Audio-seconds quotas reset on the hour, so one wait can be long. Past this the
# episode is reported as failed rather than holding the run indefinitely.
MAX_ASR_WAIT_S = 2 * 3600
# List prices per hour of audio, for the run's own cost line.
ASR_USD_PER_HOUR = {"groq": 0.111, "whisper-1": 0.36}
PHOTOS_PER_CARD = 2
# How deep each source's list goes for one speaker in one run.
COMMONS_POOL = 8
FLICKR_POOL = 8
STILLS_PER_EPISODE = 8
THUMB_WIDTH = 320
MAX_VOCAB_NAMES = 12

# Whisper's own confidence signals. no_speech_prob is shared across a 30-second
# decode window, so it stays high on real speech unless it is very high.
ASR_DOUBT = {"compression_ratio": 2.4, "avg_logprob": -0.8, "no_speech_prob": 0.8}

PODCAST_NOTE = "Podcast link: inserted ads can move this timestamp, so check it against the audio."
OFFICIAL_NOTE = (
    "Byline rests on an official channel and one dominant voice, not a voice match: "
    "confirm the speaker in the video."
)
DOUBT_NOTE = "The recogniser was unsure on this stretch: listen before using it."
ONE_PHOTO_NOTE = "Only one usable photo for this card: it needs a second one before it can run."
NO_CAMERA_NOTE = "The file has no camera data, so check it is a real photograph."

# The vetted pool: photos a person already cropped and checked, one folder per speaker.
VETTED_KINDS = ("commons", "flickr", "still", "official")
VETTED_SIZE = (1000, 1400)
VETTED_CHECKS = {"mouth": "closed", "eyes": "open", "one_person": True, "sharp": True, "lit": True}
VETTED_FIELDS = ("kind", "shoot", "date", "identity", "episode")
_NOT_FREE = re.compile(
    r"\b(?:nc|nd|non ?commercial|no ?derivs?|no ?derivatives|all rights|fair use|unknown|editorial|video still)\b"
)
_FREE_LICENCE = re.compile(
    r"(?:public domain|pd|cc0|cc 0|cc zero)(?: .*)?"
    r"|cc by(?: sa)?(?: \d(?: \d)?)?(?: [a-z]+)?"
    r"|(?:licen[cs]e ouverte|open licen[cs]e|etalab)(?: (?:licen[cs]e ouverte|open licen[cs]e|etalab))*(?: v?\d(?: \d)?)?"
)
_COMMONS_FILE = re.compile(r"commons\.wikimedia\.org/wiki/(?:file|fichier):([^?#]+)", re.I)

_TRY_AGAIN = re.compile(r"try again in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", re.I)
_KEY_LIKE = re.compile(r"\b(?:gsk|sk)[-_][A-Za-z0-9*_-]{6,}")
_NAME = re.compile(r"\b[A-ZÀ-ÖØ-Þ][\w'’-]*(?:\s+[A-ZÀ-ÖØ-Þ][\w'’-]*){1,3}")
_NOT_A_NAME_START = frozenset(
    "le la les l un une des du de au aux avec et ou dans pour sur en the a an and or with in on at for by to".split()
)
_TITLE_DATE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2}),?\s+(20\d\d)\b"
)
_LEAD_IN = re.compile(r"^(?:on|about|regarding|concerning|sur|concernant)\s+", re.I)
_PHOTO_NUMBER = re.compile(r"(?<![\d@])\d{9,12}(?![\d@])")

_PROBABILITY = re.compile(
    r"\b\d{1,3}(?:[.,]\d+)?\s?(?:%|percent\b|per cent\b|pour\s*cent\b)"
    r"|\b(?:odds|likelihood|fifty[- ]fifty|cinquante[- ]cinquante)\b"
    r"|\bprobabilit\w+"
    r"|\bchances?\s+(?:of|that|de|que|sur)\b"
    r"|\bone in (?:\d+|two|three|four|five|ten)\b"
)
_NUMBER = re.compile(
    r"\d|\b(?:hundred|thousand|million|billion|trillion|cent|mille|millions?|milliards?)\b"
)
_COMMITMENT = re.compile(
    r"\b(?:i|we)(?:'ll|'m going to|'re going to|'m not going to|'re not going to|'m gonna)\b"
    r"|\b(?:i|we)\s+(?:will|won't|will not|am going to|are going to|am not going to|are not going to"
    r"|promise|pledge|guarantee|commit|vow)\b"
    r"|\bje\s+(?:vais|ne vais pas|ferai|serai|ne serai pas|ne ferai pas|m'engage|promets|voterai"
    r"|soutiendrai|irai|n'irai pas)\b"
    r"|\bnous\s+(?:allons|n'allons pas|ferons|serons)\b"
    r"|\bon\s+(?:va|ne va pas)\b"
)
_DATE = re.compile(
    r"\b(?:january|february|april|june|july|august|september|october|november|december"
    r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|tonight"
    r"|janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre"
    r"|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|demain"
    r"|20[2-4]\d)\b"
    r"|\b(?:next|by the end of|end of|within)\s+(?:the\s+)?(?:\w+\s+)?"
    r"(?:days?|weeks?|months?|years?|spring|summer|fall|autumn|winter)\b"
    r"|\bd'ici\b"
    r"|\b(?:la\s+semaine|le\s+mois|l'an|l'annee)\s+prochaine?\b"
)
_RACE = re.compile(
    r"\b(?:election|elections|nominee|nomination|primary|primaries|presidential|president|prime minister"
    r"|senate|senator|governor|house|mayor|mayoral|winner|municipales)\b",
    re.I,
)


@dataclass
class Budget:
    limit: float
    used: float = 0.0
    fresh: float = 0.0

    def fits(self, seconds: float) -> bool:
        return self.used + seconds <= self.limit


# ---------------------------------------------------------------- pure parts


def retry_after(message: str) -> float | None:
    """Seconds a rate-limited provider asked for, when the message says."""
    found = _TRY_AGAIN.search(message or "")
    if not found or not any(found.groups()):
        return None
    hours, minutes, seconds = found.groups()
    return int(hours or 0) * 3600 + int(minutes or 0) * 60 + float(seconds or 0)


def clean(message: object, limit: int = 400) -> str:
    return _KEY_LIKE.sub("[redacted]", " ".join(str(message).split()))[:limit]


def names_in(text: str) -> list[str]:
    """Runs of capitalised words, without the article or preposition that opens one."""
    found = []
    for match in _NAME.finditer(text or ""):
        parts = match.group(0).split()
        while parts and parts[0].lower() in _NOT_A_NAME_START:
            parts.pop(0)
        if len(parts) >= 2:
            found.append(" ".join(parts).strip(" '’-"))
    return found


def build_vocab(ep: Episode, feed: dict, roster: Sequence[dict]) -> str:
    """Names for the recogniser, most relevant last: Whisper keeps only the end."""
    ordered = [person.get("name", "") for person in roster]
    ordered += names_in(ep.description)[:MAX_VOCAB_NAMES]
    ordered += names_in(ep.title)
    ordered += [feed.get("principal", "")]
    latest = {name: i for i, name in enumerate(ordered) if name}
    return ", ".join(sorted(latest, key=latest.get))


def roster_entry(name: str, roster: Sequence[dict]) -> dict | None:
    key = speakers._name_key(name)
    for person in roster:
        for known in [person.get("name", ""), *(person.get("aliases") or [])]:
            if known and speakers._name_key(known) == key:
                return person
    return None


def verified_office(name: str, roster: Sequence[dict]) -> str:
    person = roster_entry(name, roster)
    return (person.get("office") or "") if person and person.get("verified") else ""


def card_id(episode_id: str, start: float, quote: str) -> str:
    return hashlib.sha256(f"{episode_id}{start}{quote}".encode("utf-8")).hexdigest()[:12]


def short_date(published: str) -> str:
    try:
        day = datetime.fromisoformat(published)
    except (TypeError, ValueError):
        return ""
    return f"{day:%b} {day.day}"


def event_date(ep: Episode) -> str:
    """The date the title states, if any: a feed's stamp is the upload, in UTC.

    The White House posted its Nov. 8 gaggle after midnight UTC, so the feed says
    the 9th. A stated date more than three days from the upload is not trusted.
    """
    found = _TITLE_DATE.search(ep.title or "")
    if not found:
        return ep.published
    try:
        stated = datetime.strptime(f"{found.group(1)[:3]} {found.group(2)} {found.group(3)}", "%b %d %Y").date()
        upload = datetime.fromisoformat(ep.published).date()
    except (TypeError, ValueError):
        return ep.published
    return stated.isoformat() if abs((upload - stated).days) <= 3 else ep.published


Q_MAX_WORDS = 25
LONG_CARD_WORDS = 80
SHORT_CARD_WORDS = 18
_SWEARING = re.compile(r"\b(?:fuck\w*|shit\w*|bullshit|damn|goddamn|bitch\w*|asshole|dick|crap|merde|putain)\b", re.I)
_HONORIFICS = (("Governor", "governor"), ("Senator", "senator"), ("President", "president"),
               ("Prime Minister", "prime minister"), ("Secretary", "secretary"), ("Speaker", "speaker"),
               ("Leader", "leader"), ("Mayor", "mayor"), ("Chancellor", "chancellor"))
_NOT_NAME_WORDS = frozenset(
    """i i'm i've i'd i'll we you he she they it but and the so if then when what why how this that these those
    look well yeah yes no okay right now again also because there here my our your his her their
    mr mrs ms dr governor senator president minister secretary speaker leader mayor chancellor""".split()
)

# Surnames that name one person whenever a speaker says them alone. Any other
# roster surname heard alone gets a note, never a flag: "Cohen" or "Kelly" can
# be anyone.
SURNAME_OK = frozenset(
    """trump netanyahu putin zelensky zelenskyy vance rubio macron starmer erdogan erdoğan modi milei
    hegseth leavitt newsom obama biden khamenei pezeshkian araghchi lavrov peskov witkoff kushner mamdani
    schumer jeffries buttigieg pritzker whitmer desantis ramaswamy musk meloni merz orban orbán sheinbaum
    carney takaichi herzog smotrich ben-gvir lapid gantz dermer rutte guterres farage badenoch bessent
    lutnick gabbard thune sybiha ushakov dmitriev kallas tusk stubb poilievre ramaphosa maduro lula""".split()
)
_ABBREVIATION_END = re.compile(
    r"(?:\b(?:Mr|Mrs|Ms|Dr|St|Gen|Sen|Rep|Gov|Lt|Col|Sgt|Jr|Sr|vs|No|Prof|Rev|Adm|Capt|Ft|Mt)|"
    r"\b(?:[A-Z]\.){1,3}[A-Z]?|\b(?:a\.m|p\.m|e\.g|i\.e|etc))\.$"
)
_CONTRAST = re.compile(
    r"^\W*(?:but|however|although|though|except|unless|only|not|no|never|yet|still|otherwise|"
    r"mais|pourtant|cependant|sauf|sinon|non|jamais)\b|\b(?:kidding|joking|joke|plaisante|blague)\b",
    re.I,
)
_PLACE_WORDS = frozenset(
    """house east west north south strait war party states union nations court senate congress department
    republic kingdom council ministry bank street news times post day week talks force army navy guard city
    island sea ocean gulf bay valley coast america europe africa asia abu dhabi new york los angeles san saudi
    arabia middle gaza strip white oval office capitol pentagon kremlin downing knesset hamas hezbollah iran
    israel ukraine russia china france britain america american european israeli iranian russian ukrainian
    chinese fox cnn nbc abc cbs msnbc president minister secretary prime general supreme federal reserve
    world cup super bowl grand theft auto game awards""".split()
)


def english_sentences(text: str) -> list[str]:
    """English text cut at sentence ends, keeping "Mr. Putin" and "U.S. officials" whole."""
    parts = re.split(r"(?:(?<=[.!?…])|(?<=[.!?…][\"”’)]))\s+(?=[\"“‘(\[]?[A-Z0-9])", (text or "").strip())
    merged: list[str] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if merged and _ABBREVIATION_END.search(merged[-1]):
            merged[-1] += " " + part
        else:
            merged.append(part)
    return merged


# George, 10 Nov: a card opens on the point, not on "But if anything," and a long
# sentence breaks at its clause so each line reads on its own. Both are layout:
# nothing is reworded, a leading filler is only deleted.
_LEAD_FILLER = re.compile(
    r"^(?:(?:but|and|so|well|look|now|yeah|yes|okay|ok|listen|again|um|uh|oh|like|you know|i mean|if anything)"
    r"\b,?\s+)+",
    re.I,
)
# Only the joints George's own example used: a line that opens "And I was like"
# reads as a sentence broken in half (review, 11 Nov).
_CLAUSE_BREAK = re.compile(r",\s+(?=(?:but|so|which means|which is why)\b)|,?\s+(?=because\b)", re.I)
LONG_LINE_WORDS = 25


def trim_lead(text: str) -> str:
    """Drop opening fillers ("But if anything, this" -> "This"), keeping at least three words."""
    trimmed = _LEAD_FILLER.sub("", text, count=1)
    if trimmed == text or len(trimmed.split()) < 3:
        return text
    return trimmed[:1].upper() + trimmed[1:]


def break_long(line: str) -> list[str]:
    """A long sentence split at its clause breaks; the new line starts with its own capital."""
    if len(line.split()) <= LONG_LINE_WORDS:
        return [line]
    for match in _CLAUSE_BREAK.finditer(line):
        left, right = line[: match.start()].rstrip(" ,"), line[match.end():].lstrip()
        if len(left.split()) >= 8 and len(right.split()) >= 6:
            right = right[:1].upper() + right[1:]
            return break_long(left) + break_long(right)
    return [line]


def _source_sentences(text: str) -> list[str]:
    """Sentences of the spoken original, as the rails cut them: "Dr." ends none."""
    out: list[str] = []
    for part in re.split(r"(?<=[.!?…])\s+", (text or "").strip()):
        if not part.strip():
            continue
        if out and rails._is_abbreviation(out[-1].split()[-1]):
            out[-1] += " " + part
        else:
            out.append(part)
    return out


def _key(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", rails.fold(text))


def print_plan(quote: str, runs: Sequence[str]) -> tuple[list[str], list[str]]:
    """The runs of `quote` the card prints, as whole sentences of it, and notes.

    Every run must be one or more whole consecutive sentences of the settled
    quote, in order; otherwise the plan is dropped and the whole quote prints.
    A plan that leaves fewer than MIN_LINES sentences gets the speaker's own
    neighbouring sentences back, never new words.
    """
    sentences = _source_sentences(quote)
    keys = [_key(x) for x in sentences]
    if not runs or not sentences:
        return [quote], []
    chosen: list[tuple[int, int]] = []
    at = 0
    for run_text in runs:
        target = _key(run_text)
        hit = None
        for i in range(at, len(sentences)):
            joined = ""
            for j in range(i, len(sentences)):
                joined += keys[j]
                if joined == target:
                    hit = (i, j)
                    break
                if not target.startswith(joined):
                    break
            if hit:
                break
        if hit is None or not target:
            return [quote], ["Print plan dropped: a chosen run is not whole sentences of the quote, so the full quote prints."]
        chosen.append(hit)
        at = hit[1] + 1
    kept = sorted({k for i, j in chosen for k in range(i, j + 1)})
    notes: list[str] = []
    # Never widened to reach a line count: the trial of 10 Nov pulled in "My
    # father, my father's brother, Dr." that way. A short card is a note.
    if sum(len(sentences[k].split()) for k in kept) < SHORT_CARD_WORDS:
        notes.append(f"Short card: under {SHORT_CARD_WORDS} words. Check it still reads as a full thought.")
    groups: list[list[int]] = []
    for k in kept:
        if groups and k == groups[-1][-1] + 1:
            groups[-1].append(k)
        else:
            groups.append([k])
    printed = [" ".join(sentences[k] for k in g) for g in groups]
    dropped = [k for k in range(len(sentences)) if k not in kept]
    if dropped:
        total = len(quote.split())
        shown = sum(len(x.split()) for x in printed)
        notes.append(f"Cut: the card prints {shown} of the quote's {total} words; the link plays all of it.")
        for k in dropped:
            if k > kept[0] and _CONTRAST.search(" ".join(sentences[k].split()[:5]) + " " + sentences[k]):
                notes.append(f'Check the cut: a skipped sentence may change the meaning: "{sentences[k][:120]}"')
    return printed, notes


# Nicknames that name one person, for flags only: the roster keeps aliases of two
# words or more, because a one-word alias is never enough to bind a speaker.
FLAG_NICKNAMES = {
    "AOC": "Alexandria Ocasio-Cortez", "Ocasio-Cortez": "Alexandria Ocasio-Cortez", "MTG": "Marjorie Taylor Greene",
    "Lula": "Luiz Inácio Lula da Silva", "Bibi": "Benjamin Netanyahu", "Zelenskyy": "Volodymyr Zelenskyy",
    "Zelensky": "Volodymyr Zelenskyy", "Erdoğan": "Recep Tayyip Erdoğan", "Erdogan": "Recep Tayyip Erdoğan",
}


def _flag_forms(roster: Sequence[dict]) -> list[tuple[str, str, str]]:
    """(form, flag, name) for every verified roster person with a flag, longest form first."""
    forms: list[tuple[str, str, str]] = []
    # A surname said alone can carry a flag when every verified person with that
    # surname carries the same flag: "Trump" is 🇺🇸 whichever Trump is meant.
    surname_flags: dict[str, set] = {}
    for person in roster or []:
        if person.get("verified") and person.get("name"):
            surname_flags.setdefault(person["name"].split()[-1].lower(), set()).add(person.get("flag") or "")
    for person in roster or []:
        flag, name = person.get("flag") or "", person.get("name") or ""
        if not (flag and name and person.get("verified")):
            continue
        for form in [name, *(person.get("aliases") or [])]:
            if form:
                forms.append((form, flag, name))
        surname = name.split()[-1]
        if surname.lower() in SURNAME_OK and surname_flags.get(surname.lower()) == {flag}:
            forms.append((surname, flag, name))
        office = (person.get("office") or "").lower()
        for title, word in _HONORIFICS:
            if office.startswith(word) or f" {word}" in f" {office}":
                forms.append((f"{title} {surname}", flag, name))
    by_name = {f[2]: f[1] for f in forms}
    for nick, name in FLAG_NICKNAMES.items():
        if name in by_name:
            forms.append((nick, by_name[name], name))
    return sorted(forms, key=lambda f: -len(f[0]))


def add_flags(text: str, roster: Sequence[dict], done: set | None = None) -> tuple[str, set]:
    """Put each verified person's flag after their first mention: "Netanyahu 🇮🇱's"."""
    done = set() if done is None else done
    for form, flag, name in _flag_forms(roster):
        if name in done:
            continue
        pattern = re.compile(rf"(?<![\w-]){re.escape(form)}(?![\w-])")
        match = pattern.search(text)
        if not match:
            continue
        end = match.end()
        if text[end:end + 4].lstrip().startswith(flag):
            done.add(name)
            continue
        text = text[:end] + " " + flag + text[end:]
        done.add(name)
    return text, done


def unflagged_names(text: str, flagged: set) -> list[str]:
    """Two-word capitalised runs that look like people and carry no flag."""
    out = []
    for name in names_in(text):
        parts = [p.strip(".,;:!?'’").lower() for p in name.split()]
        if any(p in _PLACE_WORDS or p in _NOT_NAME_WORDS for p in parts):
            continue
        if any(name in f or f in name for f in flagged):
            continue
        out.append(name)
    return list(dict.fromkeys(out))


def card_text(
    speaker: str,
    subject: str,
    question: str,
    runs: Sequence[str],
    show: str,
    published: str,
    lang: str = "en",
    flag: str = "",
) -> str:
    """Paste-ready, in the VAL deck's layout: one sentence a paragraph, English only.

    `subject`, `question` and `runs` arrive in English, flags already added.
    Runs are separated by a cut, marked "..." at the end of the run before it.
    """
    lead = _LEAD_IN.sub("", subject.strip()).rstrip(" :.")
    head = f"🎙️ {speaker} {flag}".rstrip() + f" on {lead}:"
    blocks = [head]
    if question:
        blocks.append(f'Q: "{question}"')
    lines: list[str] = []
    for n, run_text in enumerate(runs):
        sentences = english_sentences(run_text)
        if not sentences:
            continue
        if not lines:
            sentences[0] = trim_lead(sentences[0])
        if n and lines:
            last = lines[-1].rstrip()
            lines[-1] = last if last.endswith(("...", "…")) else (last[:-1] if last.endswith(".") else last) + "..."
        for sentence in sentences:
            lines.extend(break_long(sentence))
    blocks.append('"' + "\n\n".join(lines) + '"')
    when = short_date(published)
    tail = [show] + ([when] if when else [])
    if lang and lang != "en":
        tail.append("translated from " + chooser.LANGUAGES.get(lang, lang))
    blocks.append("[" + ", ".join(tail) + "]")
    return "\n\n".join(blocks)


def question_line(question: str) -> str:
    """The question itself: the last sentence or two that end in a question mark.

    What precedes an answer is often a long preamble, or a stray fragment when the
    turn edges slipped. Cutting to the question is deletion only; a stretch with
    no question mark means no question was found, so the card leaves the line out.
    """
    sentences = [piece.strip() for piece in re.findall(r"[^.?!…]+[.?!…]+|[^.?!…]+$", question or "")]
    last = next((i for i in range(len(sentences) - 1, -1, -1) if sentences[i].endswith("?")), None)
    if last is None:
        return ""
    first = last
    if len(sentences[last].split()) < 12 and last > 0 and sentences[last - 1].endswith("?"):
        first = last - 1
    kept = " ".join(sentences[first : last + 1])
    return kept if kept[:1].isupper() or kept[:1].isdigit() else ""


def is_youtube(ep: Episode) -> bool:
    return bool(sources._YOUTUBE_WATCH.fullmatch(ep.media_url))


def link_for(ep: Episode, at: int) -> str:
    lead = max(0, at - 2)
    return f"{ep.media_url}&t={lead}s" if is_youtube(ep) else f"{ep.media_url}#t={lead}"


_ENVELOPES: dict[str, object] = {}


def _envelope_of(path: str):
    if path not in _ENVELOPES:
        _ENVELOPES[path] = frames.envelope(frames._pcm(path))
    return _ENVELOPES[path]


def visual_link(ep: Episode, name: str, start: float, end: float) -> tuple[str, str]:
    """A video link at the quote, and a note; ("", why) when no video can be shown.

    George, 11 Nov: every card must open something he can watch. A YouTube episode
    links to itself. A podcast is matched to its own YouTube upload and lined up by
    its audio at this quote, so the link lands on the same words.
    """
    if is_youtube(ep):
        return link_for(ep, int(start)), ""
    if not ep.audio_path:
        return "", "the episode's audio is not on disk"
    try:
        first = frames.video_for(ep, name)
    except Exception:  # noqa: BLE001 - a failed lookup is no video, never a guess
        first = ""
    tried, why = [], "no YouTube upload of this episode was found"
    for video in [first] + _video_candidates(ep, name):
        if not video or video in tried:
            continue
        tried.append(video)
        source = frames._video_audio(video)
        if source is None:
            why = "the YouTube upload's audio could not be fetched"
            continue
        try:
            shift = frames.window_offset(_envelope_of(ep.audio_path), _envelope_of(str(source)), start, end)
        except Exception as exc:  # noqa: BLE001
            why = f"the upload could not be lined up ({type(exc).__name__})"
            continue
        if shift is None:
            why = "no YouTube upload lined up with the audio at this quote"
            continue
        at = max(0, int(start + shift) - 2)
        return (f"https://www.youtube.com/watch?v={video}&t={at}s",
                f"Video link lined up with the podcast audio at the quote ({shift:+.0f}s).")
    return "", why


def _video_candidates(ep: Episode, name: str, limit: int = 6) -> list[str]:
    """Uploads that may hold this quote: the full episode or a clip of the interview.

    Only a candidate; visual_link keeps one only if its audio lines up with the
    podcast's at the quote, so a wrong video can never be linked.
    """
    surname = photos.surname_of(name)
    show = re.sub(r"\s*\([^)]*\)", "", ep.show or "").strip()
    try:
        day = datetime.fromisoformat(ep.published).date()
    except (TypeError, ValueError):
        return []
    found: list[str] = []
    for query in (f"{name} {show}", f"{show} {name} full interview", ep.title):
        for row in frames._search(query):
            video = str(row.get("id") or "")
            if not video or video in found:
                continue
            title = row.get("title") or ""
            same_title = difflib.SequenceMatcher(None, photos._fold(title), photos._fold(ep.title or "")).ratio() >= 0.6
            if not (same_title or photos._contains(title, surname) or photos._contains(title, show)):
                continue
            try:
                uploaded = datetime.strptime(str(row.get("upload_date")), "%Y%m%d").date()
                length = float(row.get("duration") or 0)
            except (TypeError, ValueError):
                continue
            if abs((uploaded - day).days) <= 4 and length >= 90:
                found.append(video)
        if len(found) >= limit:
            break
    return found[:limit]


def fit_of(candidate: Candidate, market: dict | None) -> tuple[int, list[str]]:
    """A 0-100 score from what the line plainly contains, with its reasons."""
    text = rails.fold(candidate.quote)
    score = 0
    reasons: list[str] = []
    found = _PROBABILITY.search(text)
    if found:
        score += 35
        reasons.append(f'Fit +35: states a probability or odds ("{found.group(0)}").')
    elif _NUMBER.search(text):
        score += 10
        reasons.append("Fit +10: contains a number.")
    if market:
        score += 25
        reasons.append(f"Fit +25: ties to a live market ({market.get('title', '')}).")
        if _RACE.search(market.get("title", "")):
            score += 15
            reasons.append("Fit +15: that market is a named race.")
    found = _COMMITMENT.search(text)
    if found:
        score += 20
        reasons.append(f'Fit +20: a commitment ("{found.group(0)}").')
    found = _DATE.search(text)
    if found:
        score += 15
        reasons.append(f'Fit +15: names a date or deadline ("{found.group(0)}").')
    return min(score, 100), reasons


def doubts_asr(segments: Sequence[dict], start: float, end: float) -> bool:
    for segment in segments:
        if float(segment.get("end", 0)) <= start or float(segment.get("start", 0)) >= end:
            continue
        if segment.get("compression_ratio", 0) > ASR_DOUBT["compression_ratio"]:
            return True
        if segment.get("no_speech_prob", 0) > ASR_DOUBT["no_speech_prob"]:
            return True
        if segment.get("avg_logprob", 0) < ASR_DOUBT["avg_logprob"]:
            return True
    return False


def crosses_bad_seam(seams: Sequence[dict], start: float, end: float) -> bool:
    return any(s.get("method") == "timestamp" and start <= float(s.get("at", -1)) <= end for s in seams)


def rail_key(refusal: str) -> str:
    return refusal.split(":", 1)[0].strip() or "unspecified"


def held_quote(ep: Episode, binding: Binding, candidate: Candidate, reason: str) -> dict:
    """A refused quote as a reader needs it: its words, where it is, and what stopped it."""
    return {
        "speaker": binding.name,
        "episode_id": ep.id,
        "show": ep.show,
        "episode_title": ep.title,
        "date": event_date(ep),
        "lang": ep.lang,
        "start": candidate.start,
        "end": candidate.end,
        "link": link_for(ep, int(candidate.start)),
        "quote": candidate.quote,
        "translation": candidate.translation,
        "question": candidate.question,
        "subject": candidate.subject,
        "why": candidate.why,
        "notes": list(candidate.notes),
        "rail": rail_key(reason),
        "reason": clean(reason, 2000),
    }


# ---------------------------------------------------------------- images


def thumb_uri(path: Path) -> str:
    from PIL import Image

    with Image.open(path) as image:
        rgb = image.convert("RGB")
        height = max(1, round(rgb.height * THUMB_WIDTH / rgb.width))
        small = rgb.resize((THUMB_WIDTH, height), Image.LANCZOS)
        buffer = io.BytesIO()
        small.save(buffer, "JPEG", quality=82, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def publish_images(card_key: str, found: Sequence[dict], out: Path) -> tuple[list[dict], list[str]]:
    """The 5:7 crops as JPEG under out/img, with their thumbnails."""
    from PIL import Image

    directory = out / "img"
    directory.mkdir(parents=True, exist_ok=True)
    images: list[dict] = []
    thumbs: list[str] = []
    for i, photo in enumerate(found):
        target = directory / f"pol-{card_key}-{i}.jpg"
        with Image.open(photo["path"]) as image:
            if photo.get("vetted") and image.format == "JPEG" and image.mode == "RGB":
                shutil.copyfile(photo["path"], target)  # the checked crop itself, not a second encode
            else:
                image.convert("RGB").save(target, "JPEG", quality=92)
        vetted = {key: photo[key] for key in VETTED_FIELDS if photo.get(key)} if photo.get("vetted") else {}
        images.append(
            {
                "path": f"img/pol-{card_key}-{i}.jpg",
                "bytes": target.stat().st_size,
                "licence": photo.get("licence", ""),
                "credit": photo.get("credit", ""),
                "source": photo.get("source", ""),
                **vetted,
                **{flag: True for flag in ("still", "no_camera", "vetted") if photo.get(flag)},
            }
        )
        thumbs.append(thumb_uri(target))
    return images, thumbs


def _mark(photo: dict) -> int:
    """The photo's dHash, worked out once."""
    if "dhash" not in photo:
        photo["dhash"] = photos._dhash(Path(photo["path"]))
    return photo["dhash"]


def same_photo(a: dict, b: dict) -> bool:
    """One picture by file, by look, or by the Flickr number a Commons copy keeps in its name."""
    both_stills = bool(a.get("still") and b.get("still"))
    # One set and one outfit bring two moments of a broadcast within 9 bits, so stills use frames.py's own bar.
    limit = frames.SAME_PHOTO_BITS if both_stills else photos.SAME_PHOTO_BITS
    if a["path"] == b["path"] or photos._hamming(_mark(a), _mark(b)) <= limit:
        return True
    if a.get("still") or b.get("still"):
        return False
    page = commons_file(a.get("source", ""))
    if page and page == commons_file(b.get("source", "")):
        return True
    return bool(set(_PHOTO_NUMBER.findall(a.get("source", ""))) & set(_PHOTO_NUMBER.findall(b.get("source", ""))))


def commons_file(source: str) -> str:
    """The Commons file a source page names, folded and without a "(cropped)" tail; "" for any other page.

    A vetted crop and the lane's own crop of one Commons file can sit far apart
    by dHash, so the file page is what makes them one photo.
    """
    found = _COMMONS_FILE.search(unquote(source or ""))
    if not found:
        return ""
    name = re.sub(r"\s*\(cropped(?:\s*\d+)?\)(?=\.\w+$)", "", found.group(1).replace("_", " "), flags=re.I)
    return photos._fold(name)


# ---------------------------------------------------------------- the vetted pool


def pool_slug(name: str) -> str:
    """The speaker's folder name: folded to ASCII, lower case, every other run of characters a hyphen."""
    return photos._fold(name).replace(" ", "-")


def free_licence(licence: str) -> bool:
    """Public domain, CC0, CC BY, CC BY-SA of any version, or Licence Ouverte / Etalab. Nothing else."""
    folded = photos._fold(licence)
    return bool(folded) and not _NOT_FREE.search(folded) and bool(_FREE_LICENCE.fullmatch(folded))


def shoot_of(photo: dict) -> str:
    """The event-and-day key. A still that names none is its episode's; any other photo, a shoot of its own."""
    shoot = (photo.get("shoot") or "").strip().lower()
    if not shoot and photo.get("still") and photo.get("episode"):
        shoot = f"episode:{photo['episode']}"
    return shoot or f"file:{photo.get('path', '')}"


def vetted_problem(entry: object, folder: Path) -> str:
    """Why one pool.json row cannot be used, or "" when it can."""
    from PIL import Image

    if not isinstance(entry, dict):
        return "not an object"
    file = entry.get("file")
    if not isinstance(file, str) or not file or Path(file).name != file or file.startswith("."):
        return "file must be a plain name in the pool folder"
    if entry.get("kind") not in VETTED_KINDS:
        return f"kind {entry.get('kind')!r} is not one of {', '.join(VETTED_KINDS)}"
    for field in ("source", "licence", "credit", "identity"):
        if not isinstance(entry.get(field), str) or not entry[field].strip():
            return f"no {field}"
    for field in ("shoot", "date", "episode"):
        if entry.get(field) is not None and not isinstance(entry[field], str):
            return f"{field} is not text"
    if not entry["source"].startswith(("https://", "http://")):
        return "source is not a page URL"
    # George, 10 Nov 2026: a still from the speaker's own video is allowed although
    # YouTube is not a free licence; it is credited "Video still, <show> / YouTube".
    own_still = (
        entry.get("kind") == "still"
        and entry["licence"].strip().lower().startswith("video still")
        and re.match(r"https?://(?:www\.)?(?:youtube\.com|youtu\.be)/", entry["source"])
    )
    if not own_still and not free_licence(entry["licence"]):
        return f"licence {entry['licence']!r} is not a free licence"
    checked = entry.get("checked")
    if not isinstance(checked, dict):
        return "no checked record"
    for field, wanted in VETTED_CHECKS.items():
        seen = checked.get(field)
        if (seen.strip().lower() if isinstance(seen, str) else seen) != wanted:
            return f"checked.{field} is {seen!r}, not {wanted!r}"
    target = folder / file
    try:
        with Image.open(target) as image:
            if image.format != "JPEG" or image.size != VETTED_SIZE:
                return f"{image.format} {image.size[0]}x{image.size[1]}, not a {VETTED_SIZE[0]}x{VETTED_SIZE[1]} JPEG"
    except (OSError, ValueError) as exc:
        return f"file unreadable ({type(exc).__name__})"
    return ""


def load_vetted(root: Path, name: str) -> list[dict]:
    """The checked photos prepared for this speaker, in the pool's own order.

    A missing or malformed pool.json is not an error: it is logged, and the
    speaker's cards use the usual sources. A bad row costs only that row.
    """
    folder = Path(root) / pool_slug(name)
    path = folder / "pool.json"
    if not path.is_file():
        log.info("%s: no vetted pool at %s", name, path)
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("%s: vetted pool unreadable (%s); using the usual sources", name, type(exc).__name__)
        return []
    if not isinstance(data, dict) or not isinstance(data.get("photos"), list):
        log.warning("%s: vetted pool has no photos list; using the usual sources", name)
        return []
    if photos._fold(str(data.get("speaker") or "")) != photos._fold(name):
        log.warning("%s: vetted pool is for %r; using the usual sources", name, data.get("speaker"))
        return []
    kept: list[dict] = []
    files: set[str] = set()
    for number, entry in enumerate(data["photos"], 1):
        problem = vetted_problem(entry, folder)
        if not problem and entry["file"] in files:
            problem = "listed twice"
        if problem:
            log.warning("%s: vetted photo %d left out: %s", name, number, problem)
            continue
        files.add(entry["file"])
        photo = {
            "path": str(folder / entry["file"]),
            "licence": entry["licence"].strip(),
            "credit": entry["credit"].strip(),
            "source": entry["source"].strip(),
            **{key: (entry.get(key) or "").strip() for key in VETTED_FIELDS},
            "vetted": True,
        }
        if entry["kind"] == "still":
            photo["still"] = True
        kept.append(photo)
    log.info("%s: %d vetted photos from %s", name, len(kept), path)
    return kept


class PhotoPool:
    """What one run can still show of each speaker, so no card repeats a photo.

    The vetted pool first, then Commons, then stills from this episode's own
    video, then Flickr, each asked only when the one before it runs short. From
    the vetted pool a card takes files no earlier card of that speaker used, each
    from its own shoot, the shoots that speaker's cards have shown least first,
    and a photo before a still while one is left. A card's photos are never all
    stills while a Commons or Flickr image is left, so identity does not rest on
    a still alone.
    """

    def __init__(self, vetted_root: Path | str | None = None) -> None:
        self._vetted_root = Path(vetted_root) if vetted_root else models.DATA / "photos" / "pool"
        self._vetted: dict[str, list[dict]] = {}
        self._shoots: dict[str, Counter] = {}
        self._commons: dict[str, list[dict]] = {}
        self._flickr: dict[str, list[dict]] = {}
        self._stills: dict[str, list[dict]] = {}
        self._used: dict[str, list[dict]] = {}
        self.built: set[str] = set()

    def avoid(self, cards_path: Path | str) -> int:
        """Count every photo on already-built cards as used, so a later run never repeats one.

        For a run that tops up a deck: the cards file's images sit relative to its folder.
        """
        path = Path(cards_path)
        data = json.loads(path.read_text(encoding="utf-8"))
        cards = data.get("cards", []) if isinstance(data, dict) else data
        seeded = 0
        for card in cards:
            if card.get("id"):
                self.built.add(card["id"])
            for image in card.get("images", []):
                file = path.parent / image.get("path", "")
                if file.is_file():
                    self._used.setdefault(card.get("speaker", ""), []).append(
                        {"path": str(file), "source": image.get("source", ""), "shoot": image.get("shoot", "")}
                    )
                    seeded += 1
        return seeded

    def _vetted_of(self, name: str) -> list[dict]:
        if name not in self._vetted:
            self._vetted[name] = load_vetted(self._vetted_root, name)
        return self._vetted[name]

    def _vetted_pick(self, name: str, used: Sequence[dict], n: int) -> list[dict]:
        worn = self._shoots.setdefault(name, Counter())
        taken: list[dict] = []
        while len(taken) < n:
            shoots = {shoot_of(photo) for photo in taken}
            options = [
                photo for photo in self._vetted_of(name)
                if shoot_of(photo) not in shoots and not any(same_photo(photo, other) for other in [*used, *taken])
            ]
            if not taken and any(not photo.get("still") for photo in options):
                options = [photo for photo in options if not photo.get("still")]
            if not options:
                break
            taken.append(min(options, key=lambda photo: worn[shoot_of(photo)]))  # min keeps pool order on a tie
        return taken

    def _commons_of(self, name: str) -> list[dict]:
        if name not in self._commons:
            self._commons[name] = photos.photos_for(name, n=COMMONS_POOL)
        return self._commons[name]

    def _flickr_of(self, name: str) -> list[dict]:
        if name not in self._flickr:
            try:
                self._flickr[name] = photos.flickr_for(name, n=FLICKR_POOL)
            except Exception as exc:  # the type only: a Flickr URL in a message would carry the key
                log.warning("%s: flickr failed (%s)", name, type(exc).__name__)
                self._flickr[name] = []
        return self._flickr[name]

    def _stills_of(self, ep: Episode, binding: Binding, turns: Sequence[Turn]) -> list[dict]:
        # One episode can bind several guests: each gets stills of their own voice's
        # stretch, never the first guest's.
        key = f"{ep.id}|{binding.name}|{binding.cluster}|{binding.start}|{binding.end}"
        if key not in self._stills:
            self._stills[key] = self._find_stills(ep, binding, turns)
        return self._stills[key]

    @staticmethod
    def _find_stills(ep: Episode, binding: Binding, turns: Sequence[Turn]) -> list[dict]:
        turns = [t for t in turns if binding.holds(t.start, t.end)]
        if not turns:
            return []
        try:
            video = frames.youtube_id(ep.media_url) if is_youtube(ep) else frames.video_for(ep, binding.name)
            if not video:
                return []
            # A feed's own video is the transcribed file, so its times are the video's.
            audio = None if is_youtube(ep) else ep.audio_path
            found = frames.stills_for(video, turns, binding.cluster, n=STILLS_PER_EPISODE, audio=audio)
        except Exception as exc:  # a still is a bonus: failing to get one is not a failed card
            log.warning("%s: stills failed (%s)", ep.id, type(exc).__name__)
            return []
        return [{**still, "credit": still.get("credit") or f"Video still, {ep.show}"} for still in found]

    def pick(self, ep: Episode, binding: Binding, turns: Sequence[Turn] = (), n: int = PHOTOS_PER_CARD) -> list[dict]:
        name = binding.name
        used = self._used.setdefault(name, [])
        taken: list[dict] = self._vetted_pick(name, used, n)

        def unused(photo: dict) -> bool:
            return not any(same_photo(photo, other) for other in [*used, *taken])

        def fill(source: Sequence[dict]) -> None:
            for photo in source:
                if len(taken) >= n:
                    return
                if unused(photo):
                    taken.append(photo)

        if len(taken) < n:
            fill(self._commons_of(name))
        if len(taken) < n:
            fill(self._stills_of(ep, binding, turns))
        if len(taken) < n:
            fill(self._flickr_of(name))
        elif all(photo.get("still") for photo in taken):
            # Commons was already read through unless the vetted pool filled the card with stills.
            verified = next(
                (photo for photo in [*self._commons_of(name), *self._flickr_of(name)]
                 if not photo.get("still") and unused(photo)),
                None,
            )
            if verified is not None:
                taken[-1] = verified
        taken.sort(key=lambda photo: bool(photo.get("still")))  # verified first, otherwise in pool order
        used.extend(taken)
        self._shoots.setdefault(name, Counter()).update(shoot_of(photo) for photo in taken if photo.get("vetted"))
        return taken


def photo_notes(found: Sequence[dict]) -> list[str]:
    """One note for every photo the reviewer has to check, naming which one."""
    notes: list[str] = []
    for number, photo in enumerate(found, 1):
        if photo.get("still"):
            notes.append(f"Photo {number}: {frames.STILL_NOTE}")
        if photo.get("no_camera"):
            notes.append(f"Photo {number}: {NO_CAMERA_NOTE}")
    if len(found) == 1:
        notes.append(ONE_PHOTO_NOTE)
    return notes


# ---------------------------------------------------------------- one card


def build_card(
    ep: Episode,
    binding: Binding,
    candidate: Candidate,
    roster: Sequence[dict],
    live_markets: Sequence[dict],
    transcript: dict,
    out: Path,
    turns: Sequence[Turn] = (),
    pool: PhotoPool | None = None,
    translator=None,
    visual: bool | None = None,
) -> tuple[Card | None, str]:
    """A card, or None and the reason it is held out."""
    if visual is None:
        visual = os.environ.get("POLITICS_REQUIRE_VIDEO", "1") != "0"
    if crosses_bad_seam(transcript.get("seams") or [], candidate.start, candidate.end):
        return None, "verbatim_seam"

    question = question_line(candidate.question)
    when = event_date(ep)
    printed, cut_notes = print_plan(candidate.quote, candidate.print_runs)
    english = list(printed)
    question_en = question
    if ep.lang != "en":
        # The card prints English only. A whole-quote card can use the translation
        # the selector wrote for exactly these words; anything cut is translated
        # again, run by run, so no translation ever covers words it does not print.
        known = [candidate.translation] if printed == [candidate.quote] and candidate.translation else None
        need = ([] if known else printed) + ([question] if question else [])
        try:
            got = (translator or chooser.translate)(need, ep.lang) if need else []
        except Exception as exc:  # noqa: BLE001 - a card without English cannot print
            return None, f"translation_failed: {clean(exc, 160)}"
        english = known or got[: len(printed)]
        question_en = got[-1] if question else ""
    cut_notes = list(cut_notes)
    if question_en and len(question_en.split()) > Q_MAX_WORDS:
        cut_notes.append(f'Question left off the card ({len(question_en.split())} words): "{question_en[:200]}"')
        question_en = ""
    person = roster_entry(binding.name, roster)
    flag = (person or {}).get("flag", "") if (person or {}).get("verified") else ""
    if not flag:
        cut_notes.append(f"No flag for {binding.name}: not in the verified roster with a flag. Add them before posting.")
    # The header and the quote each flag a person at their first mention, as the
    # VAL cards do: a screenshot of the quote alone still carries the flags.
    flagged = {binding.name} if flag else set()
    subject_en, in_subject = add_flags(candidate.subject, roster, set(flagged))
    question_en, in_body = add_flags(question_en, roster, set(flagged))
    flagged_runs = []
    for run_text in english:
        run_text, in_body = add_flags(run_text, roster, in_body)
        flagged_runs.append(run_text)
    flagged = in_subject | in_body
    missing = unflagged_names(" | ".join([candidate.subject, question_en, *english]), flagged)
    if missing:
        cut_notes.append("No flag (not in the verified roster): " + ", ".join(missing[:6]) + ". Check who they are before posting.")
    text = card_text(binding.name, subject_en, question_en, flagged_runs, ep.show, when, ep.lang, flag)
    if "polymarket" in " ".join([text, candidate.quote, *printed]).lower():
        return None, "card_polymarket_mention"
    if _SWEARING.search(" ".join(english)):
        cut_notes.append("Contains swearing: decide whether to print it as said or pick another card.")
    body_words = sum(len(r.split()) for r in english)
    if body_words > LONG_CARD_WORDS:
        cut_notes.append(f"Long card: {body_words} words. Cut further before posting.")

    watch, watch_note = visual_link(ep, binding.name, candidate.start, candidate.end) if visual else (link_for(ep, int(candidate.start)), "")
    if not watch:
        return None, f"no_visual_source: {watch_note}"
    if watch_note:
        cut_notes.append(watch_note)

    found = (pool or PhotoPool()).pick(ep, binding, turns)
    if not found:
        return None, "no_photo"

    spoken = " ".join(part for part in (candidate.quote, candidate.translation) if part)
    matched = market_data.match_market(spoken, candidate.market_hint, list(live_markets))
    market = (
        {"title": matched.get("title", ""), "url": matched.get("url", ""), "price": matched.get("price")}
        if matched
        else {}
    )

    at = int(candidate.start)
    key = card_id(ep.id, candidate.start, candidate.quote)
    fit, reasons = fit_of(candidate, market or None)
    notes = list(candidate.notes) + cut_notes
    if candidate.why:
        notes.append(f"Why: {candidate.why}")
    notes += reasons
    if binding.anchor == "official_single_speaker":
        notes.append(OFFICIAL_NOTE)
    if not is_youtube(ep):
        notes.append(PODCAST_NOTE)
    if doubts_asr(transcript.get("segments") or [], candidate.start, candidate.end):
        notes.append(DOUBT_NOTE)
    notes += photo_notes(found)

    images, thumbs = publish_images(key, found, out)
    return (
        Card(
            n=0,
            id=key,
            speaker=binding.name,
            office=verified_office(binding.name, roster),
            show=ep.show,
            episode_title=ep.title,
            date=when,
            lang=ep.lang,
            quote=candidate.quote,
            translation=" ... ".join(english) if ep.lang != "en" else "",
            question=question_en,
            subject=candidate.subject,
            text=text,
            at=at,
            link=watch,
            page_url=ep.page_url,
            anchor=binding.anchor,
            anchor_evidence=binding.evidence,
            market=market,
            notes=notes,
            fit=fit,
            thumbs=thumbs,
            images=images,
            printed=printed,
            english=english,
            flag=flag,
            priority=candidate.priority,
            topic=candidate.topic,
        ),
        "",
    )


def flag_card(card: dict, roster: Sequence[dict]) -> dict:
    """Redo a saved card's flags, office and text from the roster as it is now.

    Words never change here: only flags, the office and the flag notes. Used when
    the roster grows after cards were built.
    """
    person = roster_entry(card["speaker"], roster)
    flag = (person or {}).get("flag", "") if (person or {}).get("verified") else ""
    notes = [n for n in card.get("notes", []) if not n.startswith("No flag")]
    if not flag:
        notes.append(f"No flag for {card['speaker']}: not in the verified roster with a flag. Add them before posting.")
    flagged = {card["speaker"]} if flag else set()
    subject, in_subject = add_flags(card.get("subject", ""), roster, set(flagged))
    question, in_body = add_flags(card.get("question", ""), roster, set(flagged))
    runs = []
    for run_text in card.get("english") or [card.get("quote", "")]:
        run_text, in_body = add_flags(run_text, roster, in_body)
        runs.append(run_text)
    flagged = in_subject | in_body
    missing = unflagged_names(" | ".join([card.get("subject", ""), question, *(card.get("english") or [])]), flagged)
    if missing:
        notes.append("No flag (not in the verified roster): " + ", ".join(missing[:6]) + ". Check who they are before posting.")
    card = dict(card)
    card["flag"] = flag
    card["office"] = verified_office(card["speaker"], roster)
    card["notes"] = notes
    card["text"] = card_text(card["speaker"], subject, question, runs, card["show"], card["date"], card.get("lang", "en"), flag)
    return card


# ---------------------------------------------------------------- one episode


def transcribe_patiently(ep: Episode, vocab: str, sleep=time.sleep) -> list[TWord]:
    """Transcribe, waiting out a provider's quota when it says how long."""
    waited = 0.0
    while True:
        try:
            return asr.transcribe(ep, vocab)
        except asr.AsrError as exc:
            pause = retry_after(str(exc))
            if pause is None or waited + pause > MAX_ASR_WAIT_S:
                raise
            log.warning("%s: rate limited, waiting %.0fs", ep.id, pause + 5)
            sleep(pause + 5)
            waited += pause + 5


def proposals_path(ep: Episode, words: Sequence[TWord], binding: Binding) -> Path:
    """Where select()'s answer for this transcript and binding is kept.

    A windowed binding keys on its window too, so two guests in one voice, or one
    guest bound over a different stretch, never share proposals. A whole-episode
    binding (0/0) keeps the key it always had, so saved proposals stay usable.
    """
    parts: list = [binding.name, binding.cluster]
    if binding.windowed:
        parts.append([round(binding.start, 3), round(binding.end, 3)])
    parts += [os.environ.get("OPENAI_QUOTE_MODEL", ""), chooser.PROMPT_VERSION, [[w.text, w.start] for w in words]]
    signature = hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    return models.DATA / "proposals" / f"{ep.id}.{signature}.json"


def _selected(
    ep: Episode,
    words: Sequence[TWord],
    turns: Sequence[Turn],
    binding: Binding,
    live_markets: Sequence[dict],
    fresh: bool,
) -> list[Candidate]:
    """select(), remembered per transcript so a rerun does not pay for it twice."""
    path = proposals_path(ep, words, binding)
    if not fresh and path.exists():
        return [Candidate(**row) for row in json.loads(path.read_text(encoding="utf-8"))]
    chosen = chooser.select(ep, words, turns, binding, live_markets)
    _write_json(path, [asdict(c) for c in chosen])
    return chosen


def process_episode(
    ep: Episode,
    feed: dict,
    roster: Sequence[dict],
    live_markets: Sequence[dict],
    budget: Budget,
    out: Path,
    fresh_select: bool = False,
    pool: PhotoPool | None = None,
    cached_only: bool = False,
    held: list[dict] | None = None,
) -> tuple[dict, list[Card], Counter]:
    """One episode's cards. Every candidate refused after selection is appended to `held`.

    With cached_only, an episode whose transcript is not already on disk for the
    backend in use is skipped before its audio is fetched: the transcriber is
    never called.
    """
    record = {
        "id": ep.id,
        "feed": ep.feed,
        "show": ep.show,
        "title": ep.title,
        "published": ep.published,
        "lang": ep.lang,
        "seconds": ep.seconds,
        "status": "",
        "reason": "",
        "binding": {},
        "bindings": [],
        "segments": [],
        "words": 0,
        "proposals": 0,
        "proposals_saved": False,
        "passed_rails": 0,
        "cards": 0,
        "refused": [],
    }
    tally: Counter = Counter()
    cards: list[Card] = []
    pool = pool if pool is not None else PhotoPool()
    held = held if held is not None else []
    backend = os.environ.get("POLITICS_ASR", "whisper-1").strip() or "whisper-1"

    def stop(status: str, reason: str = "") -> tuple[dict, list[Card], Counter]:
        record["status"], record["reason"] = status, clean(reason)
        log.info("%s: %s %s", ep.id, status, record["reason"])
        return record, cards, tally

    if cached_only and asr.will_call(ep, backend):
        return stop("skipped_not_cached", f"no reusable {backend} transcript on disk, and the run is cached-only")
    if ep.seconds and not budget.fits(ep.seconds):
        return stop("skipped_audio_budget", f"{ep.seconds}s would pass the {budget.limit:.0f}s cap")
    try:
        sources.fetch_audio(ep)
    except sources.EpisodeTooShort as exc:
        record["seconds"] = ep.seconds
        return stop("too_short", str(exc))
    except sources.SourceError as exc:
        return stop("audio_failed", str(exc))
    record["seconds"] = ep.seconds
    if not budget.fits(ep.seconds):
        return stop("skipped_audio_budget", f"{ep.seconds}s would pass the {budget.limit:.0f}s cap")

    is_fresh = asr.will_call(ep, backend)
    if cached_only and is_fresh:  # the transcript went between the two looks: still never pay for one
        return stop("skipped_not_cached", f"no reusable {backend} transcript on disk, and the run is cached-only")
    try:
        words = transcribe_patiently(ep, build_vocab(ep, feed, roster))
    except asr.AsrError as exc:
        return stop("asr_failed", str(exc))
    budget.used += ep.seconds
    if is_fresh:
        budget.fresh += ep.seconds
    record["words"] = len(words)

    turns = speakers.diarize(ep.audio_path, words)
    bindings = speakers.bind_all(ep, words, turns, feed, roster)
    record["bindings"] = [asdict(b) for b in bindings]
    bound = [b for b in bindings if not rails.binding_problem(b)]
    refusals = [rails.binding_problem(b) for b in bindings if rails.binding_problem(b)]
    for b, problem in ((b, rails.binding_problem(b)) for b in bindings):
        if problem:
            log.info("%s: segment %.0f-%.0fs refused: %s", ep.id, b.start, b.end, clean(problem, 300))
    record["binding"] = asdict(bound[0]) if bound else (asdict(bindings[0]) if bindings else {})
    if not bound:
        return stop("unbound", "; ".join(dict.fromkeys(refusals)) or "rail8_binding: nobody is bound to this audio")

    transcript = asr._read(asr.transcript_path(ep)) or {}
    failures: list[str] = []
    saved_all = not fresh_select
    # Every bound segment is its own selection: one that fails costs only itself.
    for binding in bound:
        segment = {
            "name": binding.name, "cluster": binding.cluster, "start": binding.start, "end": binding.end,
            "anchor": binding.anchor, "evidence": clean(binding.evidence, 400),
            "status": "", "proposals": 0, "passed_rails": 0, "cards": 0,
        }
        record["segments"].append(segment)
        saved_all = saved_all and proposals_path(ep, words, binding).exists()
        try:
            candidates = _selected(ep, words, turns, binding, live_markets, fresh_select)
        except Exception as exc:  # QuoteModelError, RateLimited: must not read as a quiet episode
            failure = f"{binding.name} {binding.start:.0f}-{binding.end:.0f}s: {type(exc).__name__}: {exc}"
            failures.append(failure)
            segment["status"] = "select_failed"
            log.warning("%s: select failed for %s", ep.id, clean(failure, 300))
            continue
        segment["proposals"] = len(candidates)
        record["proposals"] += len(candidates)
        made_before = len(cards)
        for candidate in candidates:
            try:
                rails.apply_rails(candidate, ep, words, turns, binding, feed)
            except Exception as exc:  # unproven is refused, and one broken candidate costs only itself
                log.exception("%s: rails failed", ep.id)
                candidate.refused = candidate.refused or f"rail_error: could not check ({type(exc).__name__})"
            if not candidate.refused:
                try:
                    candidate.refused = (
                        speakers.voice_problem(ep.audio_path, words, turns, binding.cluster, candidate.start, candidate.end)
                        or ""
                    )
                except Exception as exc:  # unproven is refused, never waved through
                    log.exception("%s: voice check failed", ep.id)
                    candidate.refused = f"rail7_voice: could not check ({type(exc).__name__})"
            if candidate.refused:
                tally[rail_key(candidate.refused)] += 1
                record["refused"].append({"rail": clean(candidate.refused, 200), "quote": clean(candidate.quote, 160)})
                held.append(held_quote(ep, binding, candidate, candidate.refused))
                continue
            record["passed_rails"] += 1
            segment["passed_rails"] += 1
            if card_id(ep.id, candidate.start, candidate.quote) in (pool.built if pool else ()):
                # Topping up a deck: this card is already built and reviewed, so it takes no photos.
                tally["already_built"] += 1
                continue
            try:
                card, held_for = build_card(ep, binding, candidate, roster, live_markets, transcript, out, turns, pool)
            except Exception as exc:
                log.exception("%s: card build failed", ep.id)
                card, held_for = None, f"card_error: {clean(exc, 120)}"
            if card is None:
                tally[rail_key(held_for)] += 1
                record["refused"].append({"rail": held_for, "quote": clean(candidate.quote, 160)})
                held.append(held_quote(ep, binding, candidate, held_for))
            else:
                cards.append(card)
        segment["cards"] = len(cards) - made_before
        segment["status"] = "cards" if segment["cards"] else "no_cards"
    record["proposals_saved"] = saved_all
    record["cards"] = len(cards)
    if failures:
        # A partly read episode must not look like a quiet one, even with cards from other segments.
        return stop("select_failed", "; ".join(failures))
    return stop("cards" if cards else "no_cards")


# ---------------------------------------------------------------- the run


class _TokenTally(logging.Handler):
    """select.py logs its usage; the run adds it up."""

    _USAGE = re.compile(r"(\d+) in / (\d+) out")

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.prompt = self.completion = self.calls = 0

    def emit(self, record: logging.LogRecord) -> None:
        found = self._USAGE.search(record.getMessage())
        if found:
            self.prompt += int(found.group(1))
            self.completion += int(found.group(2))
            self.calls += 1


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=1)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _save(out: Path, cards: list[Card], refused: Counter, episodes: list[dict], held: Sequence[dict] = ()) -> None:
    ranked = sorted(cards, key=lambda c: (-c.fit, c.date, c.id))
    for n, card in enumerate(ranked, 1):
        card.n = n
    _write_json(
        out / "cards.json",
        {
            "vertical": "politics",
            "cards": [card.to_json() for card in ranked],
            "refused": dict(sorted(refused.items())),
            "episodes": episodes,
        },
    )
    _write_json(
        out / "held-quotes.json",
        {
            "vertical": "politics",
            "refused": dict(sorted(refused.items())),
            "count": len(held),
            "held": [{"n": n, **row} for n, row in enumerate(held, 1)],
        },
    )


def work_order(listed: Sequence[tuple[dict, list[Episode]]]) -> list[tuple[Episode, dict]]:
    """Every feed's newest first, then the rest in config order.

    The audio cap should cost the oldest backlog, not a whole feed: spent strictly
    in config order, it left the last feed with nothing read at all.
    """
    newest = [(items[0], feed) for feed, items in listed if items]
    backlog = [(ep, feed) for feed, items in listed for ep in items[1:]]
    return newest + backlog


def load_roster() -> list[dict]:
    return json.loads((models.HERE / "config" / "roster.json").read_text(encoding="utf-8"))


def run(
    feed_ids: Sequence[str] | None = None,
    max_hours: float = MAX_AUDIO_HOURS,
    fresh_select: bool = False,
    cached_only: bool = False,
    out_dir: Path | str | None = None,
    avoid_photos: Path | str | None = None,
) -> dict:
    out = Path(out_dir).expanduser() if out_dir else models.DATA / "out"
    out.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(out / "img", ignore_errors=True)
    tokens = _TokenTally()
    logging.getLogger("politics.select").addHandler(tokens)
    started = time.time()

    roster = load_roster()
    live_markets = market_data.politics_markets()
    log.info("%d live markets", len(live_markets))
    budget = Budget(limit=max_hours * 3600)
    pool = PhotoPool()
    if avoid_photos:
        log.info("%d photos on earlier cards counted as used", pool.avoid(avoid_photos))
    cards: list[Card] = []
    refused: Counter = Counter()
    episodes: list[dict] = []
    held: list[dict] = []
    feeds_seen: list[dict] = []

    listed: list[tuple[dict, list[Episode]]] = []
    for feed in sources.load_feeds():
        if feed_ids and feed["id"] not in feed_ids:
            continue
        try:
            items = sources.fetch_feed(feed)
        except Exception as exc:  # one feed failing never stops the others
            detail = clean(exc)
            log.warning("%s: feed failed: %s", feed["id"], detail)
            feeds_seen.append({"id": feed["id"], "error": detail, "fetched": 0})
            continue
        feeds_seen.append(
            {"id": feed["id"], "error": "", "fetched": len(items), "skipped": dict(getattr(items, "skipped", {}))}
        )
        listed.append((feed, items))

    for ep, feed in work_order(listed):
        log.info("%s: start %r", ep.id, ep.title[:80])
        vertical = feed.get("vertical", "politics")
        markets_here = live_markets if vertical == "politics" else market_data.vertical_markets(vertical)
        try:
            record, made, tally = process_episode(
                ep, feed, roster, markets_here, budget, out, fresh_select, pool,
                cached_only=cached_only, held=held,
            )
        except Exception as exc:
            log.exception("%s: failed", ep.id)
            record = {
                "id": ep.id, "feed": ep.feed, "show": ep.show, "title": ep.title,
                "published": ep.published, "lang": ep.lang, "seconds": ep.seconds,
                "status": "failed", "reason": clean(f"{type(exc).__name__}: {exc}"),
                "binding": {}, "words": 0, "proposals": 0, "passed_rails": 0, "cards": 0, "refused": [],
            }
            made, tally = [], Counter()
        episodes.append(record)
        cards += made
        refused.update(tally)
        _save(out, cards, refused, episodes, held)
        log.info("%.1f of %.1f audio hours used", budget.used / 3600, max_hours)

    _save(out, cards, refused, episodes, held)
    backend = os.environ.get("POLITICS_ASR", "whisper-1").strip() or "whisper-1"
    summary = {
        "backend": backend,
        "cached_only": cached_only,
        "out": str(out),
        "cards": len(cards),
        "held_quotes": len(held),
        "refused": dict(sorted(refused.items())),
        "feeds": feeds_seen,
        "audio_minutes": round(budget.used / 60, 1),
        "fresh_audio_minutes": round(budget.fresh / 60, 1),
        "asr_cost_usd": round(budget.fresh / 3600 * ASR_USD_PER_HOUR.get(backend, 0), 4),
        "quote_model_calls": tokens.calls,
        "quote_model_tokens": {"prompt": tokens.prompt, "completion": tokens.completion},
        "wall_seconds": round(time.time() - started),
    }
    _write_json(out / "run.json", summary)
    return summary


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the politics lane, dark.")
    parser.add_argument("--feed", action="append", help="only this feed id; repeatable")
    parser.add_argument("--max-hours", type=float, default=MAX_AUDIO_HOURS)
    parser.add_argument("--fresh-select", action="store_true",
                        help="ask the quote model again instead of reusing saved proposals")
    parser.add_argument("--cached-only", action="store_true",
                        help="process only episodes whose transcript for the backend in use (whisper-1 unless "
                             "POLITICS_ASR says otherwise) is already on disk; never call the transcriber")
    parser.add_argument("--avoid-photos", type=Path, default=None, metavar="CARDS_JSON",
                        help="count every photo on these cards as already used (topping up a reviewed deck)")
    parser.add_argument("--out", type=Path, default=None, metavar="DIR",
                        help="write cards, held quotes, images and run.json here (default DATA/out)")
    args = parser.parse_args(argv)
    if args.cached_only and args.fresh_select:
        parser.error("--cached-only reuses the saved proposals, so it cannot be combined with --fresh-select")
    return args


def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stderr)],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("speechbrain").setLevel(logging.WARNING)
    summary = run(args.feed, args.max_hours, args.fresh_select, cached_only=args.cached_only, out_dir=args.out,
                  avoid_photos=args.avoid_photos)
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
