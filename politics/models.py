"""The contract every politics module agrees on."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

DATA = Path(os.environ.get("POLITICS_DATA", str(Path.home() / "politics-data")))
HERE = Path(__file__).resolve().parent
REPO = HERE.parent

# How a byline is proven. Diarization alone names nobody; every card must carry
# one of these. "title" is deliberately absent: political channels title videos
# by who they are attacking.
ANCHORS = ("official_single_speaker", "host_introduction", "voiceprint", "self_introduction", "official_titled")
# official_titled: an official team, league or tournament channel whose press-conference
# title names the one speaker; the name must be a verified roster person and that voice
# must hold the video by the official margins. Added 11 Nov 2026 for the sports desks.


@dataclass
class Episode:
    id: str                    # stable: "<feed>-<guid hash>"
    feed: str
    show: str
    title: str
    published: str             # ISO date
    lang: str                  # ISO 639-1 of the speech
    page_url: str              # public page for the episode
    media_url: str             # direct audio, or the YouTube watch URL
    seconds: int = 0
    description: str = ""
    principal: str = ""        # the person the desk would byline, if the feed says
    audio_path: str = ""       # local file once fetched


@dataclass
class TWord:
    text: str
    start: float
    end: float


@dataclass
class Turn:
    speaker: str               # "SPK_0", never a person's name
    start: float
    end: float


@dataclass
class Binding:
    """Who a stretch of audio belongs to, or why the desk refuses to say.

    `start` and `end` are the stretch, in seconds. 0/0 means the whole episode,
    as for an official feed or a show's own host. A guest introduced on air is
    bound only from that introduction until the next one, so a binding with a
    window names nobody outside it: select, the rails and the proposals cache
    all read it.
    """
    name: str = ""             # empty means refused
    cluster: str = ""          # the SPK_n the name is bound to
    anchor: str = ""           # one of ANCHORS
    evidence: str = ""
    share: float = 0.0         # that cluster's fraction of speech (inside the window, when there is one)
    refusal: str = ""
    start: float = 0.0
    end: float = 0.0

    @property
    def windowed(self) -> bool:
        return bool(self.start or self.end)

    def holds(self, start: float, end: float) -> bool:
        """True when [start, end] lies wholly inside the window (always, for 0/0)."""
        if not self.windowed:
            return True
        return self.start - 1e-6 <= start and end <= self.end + 1e-6


@dataclass
class Candidate:
    episode_id: str
    quote: str                 # verbatim, original language
    question: str = ""         # what was being answered, verbatim
    subject: str = ""          # short lead-in, third person
    translation: str = ""      # English, only when lang != "en"
    market_hint: str = ""
    why: str = ""
    start: float = 0.0
    end: float = 0.0
    notes: list[str] = field(default_factory=list)
    refused: str = ""          # non-empty: which rail stopped it
    # The sentences to print, chosen by the model as runs copied from `quote`.
    # Resolved against the settled quote in run.build_card; a run that is not
    # whole sentences of it drops the whole plan and the full quote prints.
    print_runs: list[str] = field(default_factory=list)
    priority: int = 0          # 3 = top topic and a major figure, 1 = minor
    topic: str = ""


@dataclass
class Card:
    n: int
    id: str
    speaker: str
    office: str
    show: str
    episode_title: str
    date: str
    lang: str
    quote: str
    translation: str
    question: str
    subject: str
    text: str                  # paste-ready; no odds and no market link
    at: int
    link: str                  # lands 2s before the quote
    page_url: str
    anchor: str
    anchor_evidence: str
    market: dict = field(default_factory=dict)   # {title,url,price}
    notes: list[str] = field(default_factory=list)
    fit: int = 0
    thumbs: list[str] = field(default_factory=list)
    images: list[dict] = field(default_factory=list)  # {path,bytes,licence,credit,source}
    voiceHold: bool = False
    alive: bool = True
    printed: list[str] = field(default_factory=list)   # original-language runs that print
    english: list[str] = field(default_factory=list)   # the same runs in English
    flag: str = ""
    priority: int = 0
    topic: str = ""

    def to_json(self) -> dict:
        return asdict(self)
