"""Who is speaking, and whether the desk may say so.

Two separate jobs. `diarize` splits audio into anonymous voices, SPK_0, SPK_1 and
so on, and knows nobody's name. `bind` is the only place a name is attached to a
voice, and it does that from evidence the feed or the audio itself supplies. When
that evidence is missing the answer is a `Binding` with a specific `refusal`, never
a best guess: a wrong byline on a politician is worse than no card.

Heavy imports (torch, speechbrain, sklearn) stay inside the functions that need
them, so everything except the embedding step runs without the model.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Sequence

if TYPE_CHECKING:
    import numpy as np

_REPO = Path(__file__).resolve().parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from politics.models import DATA, Binding, Episode, Turn, TWord  # noqa: E402

MODEL = "speechbrain/spkrec-ecapa-voxceleb"
MODEL_REVISION = "0f99f2d0ebe89ac095bcc5903c4dd8f72b367286"  # thresholds below were set on this
# Bump when any tunable below changes what diarize returns, so old caches retire.
DIARIZE_VERSION = 1

SAMPLE_RATE = 16_000
WINDOW_S = 1.5
HOP_S = 0.5
MIN_WINDOW_S = 0.6          # a shorter burst of speech is too little to embed
SPEECH_GAP_S = 0.5          # words closer than this are one stretch of speech
MIN_WINDOWS = 4             # below this there is nothing to cluster
BATCH_SIZE = 8              # measured, torch 2.8 arm64 CPU: 0.2s at 8, 44s at 16
MAX_CLUSTER_WINDOWS = 8000  # clustering is quadratic; past this the rest join by centroid
# Voices stay apart while their windows average further than this in cosine
# distance. Fixed from two real items, a studio interview and an outdoor gaggle:
# picking the count by silhouette folded a reporter into the President.
SAME_VOICE_DISTANCE = 0.80
SMOOTH_MAX_S = 0.8          # a flip this short, and at most SMOOTH_MAX_WORDS,
SMOOTH_MAX_WORDS = 2        # between two runs of one voice, is embedding noise

# A silence this long ends a turn even if the same voice carries on. Reporters'
# off-mic questions are not transcribed, so the gap is often where one was asked.
MAX_TURN_GAP_S = 3.0

SPAN_OVERLAP = 0.90

OFFICIAL_MIN_SHARE = 0.55
OFFICIAL_MIN_RATIO = 2.5

SELF_INTRO_SECONDS = 240.0   # a host's own "I'm X" comes in the cold open or not at all
GUEST_MIN_SHARE = 0.40       # of all the speech inside the guest's segment
INTRODUCER_MIN_SHARE = 0.05  # a voice-over intro says nothing about who the host is
MIN_REPLY_WORDS = 12         # "Bonjour" back is not a reply worth binding on
REPLY_HORIZON_S = 180.0
ADDRESS_WORDS = 20           # someone saying the guest's name this early is talking to them

# A guest is bound from their introduction until the next introduction, panel or
# the end, never across the whole episode: Sunday shows run four guests in a row.
SEGMENT_MIN_GUEST_S = 60.0   # a teaser answered by a clip is not an interview
SEGMENT_DOMINANCE = 0.66     # of the speech in the segment that is not the hosts'
SEGMENT_SILENCE_S = 360.0    # the guest silent this long has left: measured 245s max inside a real interview, 663s after one
OUTSIDE_MAX_S = 90.0         # the bound voice talking this long where nobody introduced it,
OUTSIDE_MAX_FRACTION = 0.25  # and this share of what it says inside, is two people merged
GREETING_LOOKBACK_S = 60.0   # "Leader Jeffries, thank you" looks this far back for "Hakeem Jeffries"
LOOSE_NAME_TOKENS = 14       # how far past "joining me is" a name is looked for when it is not straight after
COURTESY_VOICE_S = 30.0      # a voice saying "thank you" is a real person once it holds this much speech
PANEL_TEASER_S = 30.0        # a panel cue with nobody named holds the next introduction only this close

SURNAME_MAX_EDITS = 2
SURNAME_MIN_LETTERS = 4      # under this, two edits turn any name into any other
SOUND_MIN_LETTERS = 3        # "Roy" and "Ray" are both just r, which proves nothing


# --- diarization ---------------------------------------------------------


def _turns_dir() -> Path:
    return DATA / "turns"


def _load_pcm(audio_path: str | os.PathLike) -> "np.ndarray":
    """Decode any audio or video container to mono 16 kHz float samples."""
    import numpy as np

    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(audio_path),
         "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "pipe:1"],
        capture_output=True,
    )
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace")[-300:]
        raise RuntimeError(f"ffmpeg could not decode {audio_path}: {tail}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


_encoder_singleton = None


def _encoder():
    global _encoder_singleton
    if _encoder_singleton is None:
        # speechbrain only passes its cache argument to some downloads, so the
        # checkpoints would land in ~/.cache without this set before the import.
        hub_cache = str(DATA / "models" / "huggingface")
        os.environ["HF_HUB_CACHE"] = hub_cache
        from speechbrain.inference.speaker import EncoderClassifier

        _encoder_singleton = EncoderClassifier.from_hparams(
            source=MODEL,
            revision=MODEL_REVISION,
            savedir=str(DATA / "models" / "spkrec-ecapa-voxceleb"),
            huggingface_cache_dir=hub_cache,
            run_opts={"device": "cpu"},
        )
    return _encoder_singleton


def _embed(pcm: "np.ndarray", windows: Sequence[tuple[float, float]]) -> "np.ndarray":
    """One unit-length speaker embedding per (start, end) window."""
    import numpy as np
    import torch

    encoder = _encoder()
    chunks = []
    for i in range(0, len(windows), BATCH_SIZE):
        slices = [pcm[int(s * SAMPLE_RATE):int(e * SAMPLE_RATE)] for s, e in windows[i:i + BATCH_SIZE]]
        longest = max(len(x) for x in slices)
        batch = np.zeros((len(slices), longest), dtype=np.float32)
        for row, x in zip(batch, slices):
            row[:len(x)] = x
        lengths = torch.tensor([len(x) / longest for x in slices], dtype=torch.float32)
        with torch.no_grad():
            chunks.append(encoder.encode_batch(torch.from_numpy(batch), lengths).squeeze(1).cpu().numpy())
    vectors = np.vstack(chunks)
    return vectors / np.clip(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9, None)


def _speech_windows(words: Sequence[TWord], duration: float) -> list[tuple[float, float]]:
    """Sliding windows over the stretches where the transcript says someone spoke."""
    windows: list[tuple[float, float]] = []
    stretches: list[list[float]] = []
    for w in words:
        if stretches and w.start - stretches[-1][1] <= SPEECH_GAP_S:
            stretches[-1][1] = max(stretches[-1][1], w.end)
        else:
            stretches.append([w.start, w.end])
    for start, end in stretches:
        end = min(end, duration)
        if end - start < MIN_WINDOW_S:
            continue
        if end - start <= WINDOW_S:
            windows.append((start, end))
            continue
        at = start
        while at + WINDOW_S < end:
            windows.append((round(at, 3), round(at + WINDOW_S, 3)))
            at += HOP_S
        windows.append((round(end - WINDOW_S, 3), round(end, 3)))
    return windows


def _cluster(vectors: "np.ndarray") -> "np.ndarray":
    """Label each window with a voice. How many voices falls out of the distances.

    Average-linkage clustering cut at SAME_VOICE_DISTANCE. A wrongly split voice
    costs a card; a reporter merged into a principal puts words in their mouth, so
    the cut errs towards more voices and leaves small clusters standing.
    """
    import numpy as np
    from scipy.cluster.hierarchy import fcluster, linkage
    from scipy.spatial.distance import pdist

    n = len(vectors)
    if n < 2:
        return np.zeros(n, dtype=int)
    picked = np.linspace(0, n - 1, min(n, MAX_CLUSTER_WINDOWS)).astype(int)
    sample = vectors[picked]
    cut = fcluster(linkage(pdist(sample, "cosine"), method="average"), SAME_VOICE_DISTANCE, "distance")
    if len(sample) == n:
        return cut - 1
    centroids = np.stack([sample[cut == c].mean(axis=0) for c in sorted(set(cut))])
    centroids /= np.clip(np.linalg.norm(centroids, axis=1, keepdims=True), 1e-9, None)
    labels = (vectors @ centroids.T).argmax(axis=1)
    labels[picked] = cut - 1
    return labels


def _label_words(
    words: Sequence[TWord],
    windows: Sequence[tuple[float, float]],
    labels: Sequence[int],
) -> list[int]:
    """Give each word the voice of the windows around it, the nearest counting most."""
    centres = [(s + e) / 2 for s, e in windows]
    assigned: list[int | None] = []
    for w in words:
        mid = (w.start + w.end) / 2
        votes: dict[int, float] = defaultdict(float)
        for i in range(bisect_right(centres, mid - WINDOW_S), bisect_right(centres, mid + WINDOW_S)):
            s, e = windows[i]
            if s <= mid <= e:
                half = max((e - s) / 2, 1e-3)
                votes[int(labels[i])] += 1.0 - abs(mid - centres[i]) / half + 1e-3
        assigned.append(max(sorted(votes), key=votes.get) if votes else None)

    # A word no window covered takes the nearest word that has a voice.
    known = [i for i, label in enumerate(assigned) if label is not None]
    if not known:
        return []
    for i, label in enumerate(assigned):
        if label is None:
            nearest = min(known, key=lambda k: abs(words[k].start - words[i].start))
            assigned[i] = assigned[nearest]
    return [int(x) for x in assigned]  # type: ignore[arg-type]


def _smooth(words: Sequence[TWord], labels: list[int]) -> list[int]:
    """Remove a flip of a word or two sitting between two runs of the same voice."""
    labels = list(labels)
    for _ in range(3):
        changed = False
        runs = _runs(labels)
        for before, run, after in zip(runs, runs[1:], runs[2:]):
            first, last = run
            if labels[before[0]] != labels[after[0]] or labels[first] == labels[before[0]]:
                continue
            if last - first + 1 <= SMOOTH_MAX_WORDS and words[last].end - words[first].start <= SMOOTH_MAX_S:
                labels[first:last + 1] = [labels[before[0]]] * (last - first + 1)
                changed = True
        if not changed:
            break
    return labels


def _runs(labels: Sequence[int]) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    start = 0
    for i in range(1, len(labels) + 1):
        if i == len(labels) or labels[i] != labels[start]:
            runs.append((start, i - 1))
            start = i
    return runs


def _turns_from_labels(words: Sequence[TWord], labels: Sequence[int]) -> list[Turn]:
    """Runs of one voice become turns, cut wherever a long silence interrupts."""
    order: dict[int, int] = {}
    turns: list[Turn] = []
    for i, (w, label) in enumerate(zip(words, labels)):
        name = f"SPK_{order.setdefault(label, len(order))}"
        if turns and turns[-1].speaker == name and w.start - turns[-1].end <= MAX_TURN_GAP_S:
            turns[-1].end = max(turns[-1].end, w.end)
        else:
            turns.append(Turn(speaker=name, start=w.start, end=w.end))
    return turns


def _cache_path(audio_path: str | os.PathLike, words: Sequence[TWord]) -> Path:
    digest = hashlib.sha256()
    digest.update(f"v{DIARIZE_VERSION}|{MODEL}|".encode())
    path = Path(audio_path)
    digest.update(str(path.stat().st_size).encode())
    with path.open("rb") as handle:
        digest.update(handle.read(2_000_000))
    for w in words:
        digest.update(f"{w.text}|{w.start:.3f}|{w.end:.3f}\n".encode())
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", path.stem)[:60]
    return _turns_dir() / f"{stem}-{digest.hexdigest()[:16]}.json"


def _read_cache(path: Path) -> list[Turn] | None:
    try:
        return [Turn(**row) for row in json.loads(path.read_text())]
    except (OSError, ValueError, TypeError):
        return None


def _write_cache(path: Path, turns: Sequence[Turn]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as handle:
        json.dump([t.__dict__ for t in turns], handle)
    os.replace(tmp, path)


def diarize(audio_path: str | os.PathLike, words: list[TWord]) -> list[Turn]:
    """Anonymous speaker turns for the transcribed speech in `audio_path`.

    Turn edges sit on word edges, and windows are only taken where the transcript
    has words, so silence and music never form a voice. Returns [] when there is
    too little speech to say anything, which `bind` then refuses on.
    """
    # Whisper emits some words with no duration; they still belong to a turn.
    ordered = sorted((w for w in words if w.end >= w.start), key=lambda w: (w.start, w.end))
    if not ordered:
        return []
    cache = _cache_path(audio_path, ordered)
    cached = _read_cache(cache)
    if cached is not None:
        return cached

    pcm = _load_pcm(audio_path)
    windows = _speech_windows(ordered, len(pcm) / SAMPLE_RATE)
    if len(windows) < MIN_WINDOWS:
        return []
    labels = _cluster(_embed(pcm, windows))
    word_labels = _label_words(ordered, windows, labels)
    if not word_labels:
        return []
    turns = _turns_from_labels(ordered, _smooth(ordered, word_labels))
    _write_cache(cache, turns)
    return turns


# --- questions about turns ------------------------------------------------


# --- proving a quote's voice, sentence by sentence ---------------------------

# Turn clustering reads 1.5-second windows, so a host's short question inside a
# guest's turn comes out as the guest ("Et vous, quelle est votre position ?" was
# printed inside Thierry Breton's quote). Embedding each sentence whole, against
# each voice's average, puts those lines back on their real owner: on that episode
# every host interruption landed on the host and every Breton sentence on Breton.
VOICE_CONTEXT_S = 1.0        # a sentence shorter than MIN_WINDOW_S borrows the silence around it
VOICE_CEILING = 0.62         # measured own-voice sentences reach 0.54; another person's start near 0.70
SELF_NAME_CEILING = 0.70     # one short cold-open line sits further off its own voice than a quote does
MAX_PROFILE_WINDOWS = 200

_profile_cache: tuple | None = None


def _voice_profile(audio_path: str | os.PathLike, turns: Sequence[Turn]) -> tuple["np.ndarray", dict]:
    """The episode's samples and one average embedding per voice."""
    global _profile_cache
    import numpy as np

    key = (str(audio_path), tuple((t.speaker, t.start, t.end) for t in turns))
    if _profile_cache is not None and _profile_cache[0] == key:
        return _profile_cache[1], _profile_cache[2]
    pcm = _load_pcm(audio_path)
    spans: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for turn in turns:
        at = turn.start
        while at + WINDOW_S <= turn.end:
            spans[turn.speaker].append((at, at + WINDOW_S))
            at += WINDOW_S
    centroids = {}
    for speaker, windows in spans.items():
        if len(windows) < MIN_WINDOWS:
            continue
        picked = np.linspace(0, len(windows) - 1, min(len(windows), MAX_PROFILE_WINDOWS)).astype(int)
        mean = _embed(pcm, [windows[i] for i in picked]).mean(axis=0)
        centroids[speaker] = mean / np.clip(np.linalg.norm(mean), 1e-9, None)
    _profile_cache = (key, pcm, centroids)
    return pcm, centroids


def _sentence_window(words: Sequence[TWord], first: int, last: int, duration: float) -> tuple[float, float]:
    """The sentence's own time; a very short one borrows the audio around it.

    Silence first: an interjection nearly always has some, and that is what caught
    "Dommage.". With none on either side the line is measured with its neighbours,
    since a staccato "They choose." inside one person's run has no other reading.
    """
    start, end = words[first].start, words[last].end
    if end - start >= MIN_WINDOW_S:
        return start, end
    earliest = words[first - 1].end if first > 0 else 0.0
    latest = words[last + 1].start if last + 1 < len(words) else duration
    quiet_end = min(latest, start + VOICE_CONTEXT_S)
    quiet_start = max(earliest, quiet_end - VOICE_CONTEXT_S)
    if quiet_end - quiet_start >= MIN_WINDOW_S:
        return quiet_start, quiet_end
    middle = (start + end) / 2
    return max(0.0, middle - VOICE_CONTEXT_S / 2), min(duration, middle + VOICE_CONTEXT_S / 2)


def voice_problem(
    audio_path: str | os.PathLike,
    words: Sequence[TWord],
    turns: Sequence[Turn],
    cluster: str,
    start: float,
    end: float,
    ceiling: float = VOICE_CEILING,
) -> str | None:
    """Why a sentence in [start, end] cannot be shown to be `cluster`'s voice, or None."""
    from politics.rails import _closes_sentence, is_real

    inside = [i for i, w in enumerate(words) if start - 0.002 <= w.start and w.end <= end + 0.002]
    if not inside:
        return "rail7_voice: no words at the quote's timestamps"
    pcm, centroids = _voice_profile(audio_path, turns)
    if cluster not in centroids:
        return f"rail7_voice: {cluster} has too little speech to compare against"
    duration = len(pcm) / SAMPLE_RATE

    sentences: list[list[int]] = []
    current: list[int] = []
    for i in inside:
        current.append(i)
        if _closes_sentence(words[i].text):
            sentences.append(current)
            current = []
    if current:
        sentences.append(current)

    for sentence in sentences:
        if not any(is_real(words[i].text) for i in sentence):
            continue
        said = " ".join(words[i].text.strip() for i in sentence)[:60]
        low, high = _sentence_window(words, sentence[0], sentence[-1], duration)
        if high - low < MIN_WINDOW_S:
            return f"rail7_voice: {said!r} is too short to prove whose voice it is"
        vector = _embed(pcm, [(low, high)])[0]
        distances = {name: float(1.0 - vector @ centre) for name, centre in centroids.items()}
        nearest = min(sorted(distances), key=distances.get)
        if nearest != cluster:
            return f"rail7_voice: {said!r} sounds like {nearest}, not {cluster}"
        if distances[cluster] > ceiling:
            return f"rail7_voice: {said!r} is too far from {cluster}'s voice ({distances[cluster]:.2f})"
    return None


def _sorted(turns: Iterable[Turn]) -> list[Turn]:
    return sorted(turns, key=lambda t: (t.start, t.end))


def _overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def spans_one_turn(turns: Sequence[Turn], start: float, end: float) -> str | None:
    """The cluster of the single turn holding at least 90% of the span, else None.

    One turn, not the sum of a cluster's turns: a quote with someone else cutting
    in halfway is not one person's sentence, however much of it they said.
    """
    length = end - start
    if length <= 0:
        return None
    best: Turn | None = None
    best_overlap = 0.0
    for turn in turns:
        shared = _overlap(start, end, turn.start, turn.end)
        if shared > best_overlap:
            best, best_overlap = turn, shared
    if best is None or best_overlap / length < SPAN_OVERLAP - 1e-9:
        return None
    # Turns from one diarization never overlap, but anyone else's may.
    held_from, held_to = max(start, best.start), min(end, best.end)
    for turn in turns:
        if turn.speaker != best.speaker and _overlap(held_from, held_to, turn.start, turn.end) > (1 - SPAN_OVERLAP) * length:
            return None
    return best.speaker


def turn_containing(turns: Sequence[Turn], t: float) -> Turn | None:
    """The turn in progress at time t. On a shared edge the later turn wins."""
    found: Turn | None = None
    for turn in _sorted(turns):
        if turn.start <= t < turn.end:
            found = turn
        elif t == turn.end and found is None:
            found = turn
    return found


def _words_between(words: Sequence[TWord], start: float, end: float) -> list[TWord]:
    return [w for w in sorted(words, key=lambda w: w.start) if start <= (w.start + w.end) / 2 <= end]


def _run_around(turns: list[Turn], index: int) -> tuple[int, int]:
    """Indices of the unbroken run of one voice around `index` in sorted turns."""
    first = last = index
    while first > 0 and turns[first - 1].speaker == turns[first].speaker \
            and turns[first].start - turns[first - 1].end <= MAX_TURN_GAP_S:
        first -= 1
    while last + 1 < len(turns) and turns[last + 1].speaker == turns[last].speaker \
            and turns[last + 1].start - turns[last].end <= MAX_TURN_GAP_S:
        last += 1
    return first, last


def answer_turn_words(
    words: Sequence[TWord], turns: Sequence[Turn], start: float, end: float
) -> list[TWord]:
    """Everything the same voice said in the unbroken run around a span.

    Empty when the span does not sit inside one speaker's turn.
    """
    ordered = _sorted(turns)
    speaker = spans_one_turn(ordered, start, end)
    if speaker is None:
        return []
    index = max(
        (i for i, t in enumerate(ordered) if t.speaker == speaker),
        key=lambda i: _overlap(start, end, ordered[i].start, ordered[i].end),
    )
    first, last = _run_around(ordered, index)
    return _words_between(words, ordered[first].start, ordered[last].end)


def preceding_other_turn(
    words: Sequence[TWord], turns: Sequence[Turn], start: float
) -> list[TWord]:
    """The words of the other voice's turn just before `start`: the question.

    Empty when the question was not heard. Off-mic questions are simply missing
    from the transcript, and reaching back past that silence would pair an answer
    with the question before it.
    """
    ordered = _sorted(turns)
    index = next((i for i, t in enumerate(ordered) if t.start <= start < t.end), None)
    if index is None:
        # A word can begin a hair before the turn cut around it.
        index = next((i for i, t in enumerate(ordered) if 0 <= t.start - start <= 0.5), None)
    if index is None:
        return []
    first, _ = _run_around(ordered, index)
    if first == 0:
        return []
    before = ordered[first - 1]
    if before.speaker == ordered[first].speaker or ordered[first].start - before.end > MAX_TURN_GAP_S:
        return []
    return _words_between(words, before.start, before.end)


# --- binding a name to a voice ---------------------------------------------


def _shares(turns: Sequence[Turn]) -> dict[str, float]:
    spoken: dict[str, float] = defaultdict(float)
    for turn in turns:
        spoken[turn.speaker] += max(0.0, turn.end - turn.start)
    total = sum(spoken.values())
    if total <= 0:
        return {}
    return {speaker: seconds / total for speaker, seconds in spoken.items()}


def _fold(text: str) -> str:
    """Lowercase with accents gone, so 'Noël' and 'Noel' compare equal."""
    decomposed = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_JOINERS = frozenset("-\u2010\u2011'\u2019")
_BREAK = re.compile(r"[.?!,;:…]\W*$")
_ELIDED_BEFORE = re.compile(r"(?:^|\W)(?:[dlnsjmtc]|qu)['\u2019]$", re.I)


def _name_key(text: str) -> tuple[str, ...]:
    return tuple(_fold(part) for part in _WORD.findall(text))


@dataclass
class _Token:
    text: str
    fold: str
    word: int                # index into the word list
    stop: bool = False       # punctuation directly after this token
    full_stop: bool = False  # and that punctuation ends a sentence
    apostrophe: bool = False  # an apostrophe straight after the word: "Sanders'", "Harris’"

    @property
    def capital(self) -> bool:
        return self.text[:1].isupper()


_FULL_STOP = re.compile(r"[.?!…]\W*$")
_APOSTROPHES = ("'", "\u2019")


def _intro_tokens(words: Sequence[TWord], until: float = float("inf")) -> list[_Token]:
    """Spoken words split the way names split, hyphens and apostrophes included.

    Some transcribers keep "Jean-Noël" and "d'être" whole, others emit them in
    pieces and drop punctuation altogether, so nothing here may rely on either.
    """
    tokens: list[_Token] = []
    for index, word in enumerate(words):
        if word.start >= until:
            break
        parts = list(_WORD.finditer(word.text))
        for number, part in enumerate(parts):
            rest = word.text[part.end():] if number == len(parts) - 1 else ""
            tokens.append(_Token(
                part.group(), _fold(part.group()), index,
                bool(rest and _BREAK.search(rest)), bool(rest and _FULL_STOP.search(rest)),
                rest.startswith(_APOSTROPHES),
            ))
    return tokens


# --- the spoken phrases that introduce someone --------------------------------


@dataclass(frozen=True)
class _Gap:
    """Up to `most` words between two parts of a phrase, from `allowed` (any word if None)."""
    allowed: frozenset | None
    most: int


def _match(tokens: Sequence[_Token], i: int, pattern: Sequence) -> int:
    """Index just past `pattern` read from token i, or -1. A phrase never crosses a sentence end."""

    def fits(token: _Token, element) -> bool:
        return token.fold == element if isinstance(element, str) else token.fold in element

    def walk(at: int, k: int) -> int:
        if k == len(pattern):
            return at
        element = pattern[k]
        if isinstance(element, _Gap):
            for n in range(element.most + 1):
                if n:
                    if at + n > len(tokens):
                        break
                    added = tokens[at + n - 1]
                    if added.full_stop or (element.allowed is not None and (added.fold not in element.allowed or added.stop)):
                        break
                got = walk(at + n, k + 1)
                if got >= 0:
                    return got
            return -1
        if at >= len(tokens) or not fits(tokens[at], element):
            return -1
        if k + 1 < len(pattern) and tokens[at].full_stop:
            return -1
        return walk(at + 1, k + 1)

    return walk(i, 0)


_ME_US = frozenset(("me", "us"))
_IS = "is"
_ARE = "are"          # "joining me now are X and Y" is always more than one person
_MUCH = frozenset(("so", "very", "much"))
_FILL = frozenset("now right today tonight here again once also this morning evening week in studio on set".split())

_FORWARD = [
    # (spoken phrase, names a guest?, may words sit before the name?, several guests?)
    (("joined", _Gap(_FILL, 3), "by"), True, True, False),
    # "Joining me now to discuss all this is X", "Here with me now is X": the name
    # must come straight after "is", so whatever the gap talks about is never it.
    (("joining", _ME_US, _Gap(None, 12), _IS), True, False, False),
    (("joining", _ME_US, _Gap(None, 12), _ARE), True, False, True),
    (("with", "me", _Gap(None, 6), _IS), True, False, False),
    (("with", "me", _Gap(None, 6), _ARE), True, False, True),
    (("m", "here", "with"), True, False, False),        # "I'm here with Ryan Giggs"
    (("re", "here", "with"), True, False, False),
    (("m", frozenset(("talking", "speaking")), frozenset(("to", "with"))), True, False, False),
    ((frozenset(("my", "our")), "conversation", "with"), True, False, False),
    (("my", "guest"), True, True, False),
    (("our", "guest"), True, True, False),
    (("notre", "invite"), True, True, False),
    (("notre", "invitee"), True, True, False),
    (("my", "guests"), True, True, True),
    (("our", "guests"), True, True, True),
    (("nos", "invites"), True, True, True),
    (("nos", "invitees"), True, True, True),
    # After an ad break, and only directly before the name. Real Call Me Back opening:
    # "joined by longtime political journalist and analyst X", then "we're back with X".
    (("back", "with"), True, False, False),
    (("welcome",), False, True, False),
    # These two take the name directly: "Bonjour, c'est X" is X introducing himself.
    (("bonjour",), False, False, False),
    (("vous", "etes"), False, False, False),
]
_BACKWARD = [
    # (spoken phrase after the name, names a guest?)
    (("thank", "you", _Gap(_MUCH, 2), "for"), False),
    (("thanks", _Gap(_MUCH, 2), "for"), False),
    (("bonjour",), False),
    (("welcome", frozenset(("to", "back"))), False),
    ((frozenset(("great", "good", "nice", "wonderful")), "to", frozenset(("have", "see")), "you"), False),
    ((frozenset(("joins", "join")), _ME_US), True),        # "Paul Krugman joins us now"
    (("is", "here"), True),                                 # "Doc Rivers is here."
]
# A panel is announced, not introduced: these end any guest's stretch and bind nobody.
_PANEL = [
    # "our panel", "our political panel", "my distinguished panel"
    (frozenset(("my", "our")), _Gap(None, 2), "panel"),
    ("the", "panel", "is"),
    (frozenset(("roundtable", "panelists")),),
    ("round", "table"),
]
# In the words that introduce a guest, these say more than one person is being spoken to.
_SEVERAL_CUES = [
    ("you", "both"), ("both", "of", "you"), ("all", "of", "you"), ("you", "two"), ("two", "of", "you"),
    ("each", "of", "you"), (frozenset(("panel", "roundtable", "panelists")),),
    (frozenset(("my", "our", "two", "three", "four")), "guests"),
]
_COURTESY = frozenset(
    "thank thanks pleasure honor honour morning evening afternoon hello hi hey glad happy nice great good "
    "bonjour merci ravi ravie plaisir".split()
)

# What may follow "X is here" before the sentence ends: "Doc Rivers is here with us
# in the studio." Anything else, "Donald Trump is here in Davos", is news, not a guest.
_HERE_TAIL = frozenset("with me us today tonight now right again in the studio this morning evening".split())
_HERE_TAIL_MAX = 5
# How far past an introduced name the same sentence is read for a second person,
# and the words that put a second name in the same list.
SAME_SENTENCE_TOKENS = 24
_LIST_JOINERS = frozenset(("and", "et", "plus", "with", "&"))

# What may sit between a phrase and the name. A closed list on purpose: "my guest
# today is an expert on Donald Trump" must not read as an introduction of Trump.
_CONNECTORS = frozenset((
    "today tonight now this week morning evening afternoon is are again once back on the show "
    "program programme podcast episode here with to in studio my friend good dear old great "
    "ce cette matin soir midi aujourd hui est c semaine"
).split())
_HONORIFICS = frozenset((
    "senator sen congressman congresswoman representative rep governor gov mayor secretary "
    "ambassador president vice prime minister premier chancellor general gen admiral justice "
    "judge speaker leader chairman chairwoman chair dr doctor professor prof mr mrs ms miss "
    "sir dame lord lady former reverend rev rabbi pastor bishop commissioner councilman councilwoman "
    "lieutenant colonel captain monsieur madame mademoiselle m mme mlle presidente ministre "
    "senateur senatrice depute deputee maire ancien ancienne premiere secretaire ambassadeur "
    "ambassadrice"
).split())
# Words of an office that are not honorifics, which "Director Patel", "Majority Leader
# Thune", "PM Modi" and "Ayatollah Khamenei" put before a surname. A title and a surname
# are not a full name, so every place a name is cut out of words steps over these too.
_OFFICE_WORDS = frozenset((
    "director majority minority whip chief pm sec ayatollah envoy attorney defense defence foreign "
    "commerce crown prince princess king queen pope deputy acting assistant special national security "
    "press treasury interior labor labour energy health homeland agriculture transportation education "
    "housing veterans war cardinal archbishop sheikh sheikha emir sultan imam coach commander sergeant "
    "sgt major marshal field first mp mep mk ceo cfo coo cto"
).split())
_TITLES = _HONORIFICS | _OFFICE_WORDS
# Lowercase words a title may carry: "independent Senator", "Governor elect", "retired Admiral".
_TITLE_MODIFIERS = frozenset("retired incoming outgoing independent newly elected".split())
_TITLE_TAILS = frozenset(("elect", "designate"))
_PARTICLES = frozenset("de du des d la le von van der den di da bin al ibn".split())
_NOT_PEOPLE = frozenset(
    _name_key(x) for x in (
        "France Inter", "France Info", "France Culture", "France Bleu", "Radio France", "Etats Unis",
        "United States", "White House", "Maison Blanche", "Union Europeenne", "European Union",
        "Assemblee Nationale", "National Assembly", "Grand Jury", "Le Grand Jury", "Public Senat",
    )
)
# A capitalised run with one of these in it is an organisation or a job, not a person.
_ORG_WORDS = frozenset("""
    news network times post journal committee house senate congress institute center centre council
    university college school party department office agency association foundation company group club
    show podcast magazine administration campaign fund bank inc corp corporation media radio tv
    television channel union league federation commission court bureau ministry government state states
    city county republic kingdom nations games studios entertainment interactive capital partners exchange
    executive vice president director chairman ceo cfo coo cto founder cofounder editor chief officer
    correspondent reporter anchor host producer analyst strategist adviser advisor spokesman spokeswoman
    spokesperson manager attorney champion
""".split())
# Capitalised only because they open a sentence.
_LEAD_WORDS = frozenset("""
    so and but now well ok okay all right alright yes no look listen thank thanks welcome good hi hello
    hey joining here let lets i we you it this that the a an today tonight first then also oh dear great
    bonjour merci salut
""".split())
_SUFFIXES = frozenset(("jr", "sr", "ii", "iii", "iv"))


@dataclass
class _Found:
    written: str
    where: str
    key: tuple[str, ...]
    heard: str = ""
    why: str = ""


# --- spellings of one surname ------------------------------------------------

_FRENCH_ENDINGS = (
    (r"(?:eaux?|aux|aults?|auds?|auts?|ots?|os)$", "o"),  # Barrot Barraud Barreau
    (r"(?:er|ez|et|ed|ay|ey)$", "e"),
)
_FRENCH_SOUNDS = (
    (r"ph", "f"), (r"sch|ch", "S"), (r"ck|qu|q", "k"), (r"c(?=[eiy])", "s"), (r"c", "k"),
    (r"gu(?=[ei])", "g"), (r"th", "t"), (r"h", ""), (r"w", "v"), (r"z", "s"), (r"y", "i"),
    (r"(?:ain|ein|in)(?![aeiou])", "I"), (r"[ae]n(?![aeiou])|[ae]m(?=[bp])", "A"),
    (r"on(?![aeiou])|om(?=[bp])", "O"), (r"eau|au", "o"), (r"ai|ei", "e"), (r"ou", "U"),
)
_ENGLISH_SOUNDS = (
    (r"^(?:kn|gn|pn)", "n"), (r"^wr", "r"), (r"ph", "f"), (r"gh", ""), (r"tch|sh|ch", "X"),
    (r"sch", "sk"), (r"th", "0"), (r"dg(?=[eiy])", "j"), (r"ck|q", "k"),
    (r"c(?=[eiy])", "s"), (r"c", "k"), (r"x", "ks"), (r"z", "s"),
)


def _squeezed(text: str) -> str:
    return re.sub(r"(.)\1+", r"\1", text)


def _french_sound(name: str) -> str:
    """How a folded surname is said in French, enough to compare two spellings."""
    sound = _squeezed(name)
    for pattern, replacement in _FRENCH_ENDINGS + _FRENCH_SOUNDS:
        sound = re.sub(pattern, replacement, sound)
    sound = re.sub(r"(?<=[aeiouAOIUr])[tdpsx]$", "", _squeezed(sound))
    return sound.rstrip("e")


def _english_sound(name: str) -> str:
    """A consonant skeleton: Halperin and Halpern are both h-l-p-r-n."""
    sound = name
    for pattern, replacement in _ENGLISH_SOUNDS:
        sound = re.sub(pattern, replacement, sound)
    return _squeezed(sound[:1] + re.sub(r"[aeiouywh]", "", sound[1:]))


def _edit_distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (ca != cb))
    return row[-1]


def _surname_match(written: str, heard: str) -> str:
    """Why `heard` can be a mishearing of `written`, or "" when it can't."""
    if written == heard:
        return ""
    for language, sound in (("French", _french_sound), ("English", _english_sound)):
        if sound(written) == sound(heard) and len(sound(written)) >= SOUND_MIN_LETTERS:
            return f"surname sounds the same in {language}"
    if min(len(written), len(heard)) >= SURNAME_MIN_LETTERS:
        edits = _edit_distance(written, heard)
        if edits <= SURNAME_MAX_EDITS:
            return f"surname {edits} letter{'s' if edits > 1 else ''} away"
    return ""


def _sublist_at(haystack: Sequence[str], needle: Sequence[str]) -> int:
    for i in range(len(haystack) - len(needle) + 1):
        if tuple(haystack[i:i + len(needle)]) == tuple(needle):
            return i
    return -1


def _without_titles(key: Sequence[str]) -> tuple[str, ...]:
    key = list(key)
    while key and (key[0] in _TITLES or (key[0] == "of" and len(key) > 1)):
        key.pop(0)
    return tuple(key)


def _is_full_name(key: Sequence[str]) -> bool:
    """A given name and a surname at least, with no title in front.

    "Director Patel", "Majority Leader Thune" and "PM Modi" are a title and a surname,
    and name nobody however they are corroborated.
    """
    return bool(key) and key[0] not in _TITLES and len([part for part in key if part not in _SUFFIXES]) >= 2


def _roster_index(roster: Sequence[dict]) -> dict[tuple[str, ...], str]:
    """Every verified, bylinable person by each spelling of two words or more, titles off.

    "Leader Jeffries" and "President Trump" fall away here: a title and a surname
    are not a full name. A spelling two people share proves neither.
    """
    index: dict[tuple[str, ...], str] = {}
    clashes: set[tuple[str, ...]] = set()
    for person in roster or []:
        if not person.get("verified") or person.get("byline") is False or not person.get("name"):
            continue
        for known in {person["name"], *(person.get("aliases") or [])}:
            key = _without_titles(_name_key(known))
            if len([part for part in key if part not in _SUFFIXES]) < 2:
                continue
            if index.get(key, person["name"]) != person["name"]:
                clashes.add(key)
            index[key] = person["name"]
    for key in clashes:
        index.pop(key, None)
    return index


class _Sources:
    """What can corroborate a spoken name: the episode's title and description, and
    the verified roster. A name found in none of them names nobody."""

    def __init__(self, ep: Episode, feed: dict, roster: Sequence[dict] = ()):
        self.texts = [("title", ep.title or ""), ("description", ep.description or "")]
        self.tokens = {
            source: ([_fold(m.group()) for m in _WORD.finditer(text)], [m.span() for m in _WORD.finditer(text)])
            for source, text in self.texts
        }
        self.show = [_fold(m.group()) for m in _WORD.finditer(f"{ep.show or ''} {feed.get('show', '')}")]
        self.roster = _roster_index(roster)

    def locate(self, key: Sequence[str]) -> _Found | None:
        """The whole name as the title or description writes it, or None.

        Whole means two space-separated parts cut at their edges. "Jean-Noël" alone
        is a first name and "Nicolas Dupont" half of "Nicolas Dupont-Aignan", and a
        transcriber that mangles the rest of the name must not leave those standing.
        """
        if not _is_full_name(key) or self._not_a_person(key):
            return None
        for source, text in self.texts:
            folded, spans = self.tokens[source]
            at = _sublist_at(folded, key)
            if at < 0:
                continue
            start, end = spans[at][0], spans[at + len(key) - 1][1]
            # "executive vice president" in a description is a job, not "Executive Vice President".
            capitalised = text[start].isupper() and text[spans[at + len(key) - 1][0]].isupper()
            if capitalised and self._whole(text, start, end):
                return _Found(text[start:end], source, tuple(key))
        return None

    def in_roster(self, key: Sequence[str]) -> _Found | None:
        """A verified roster person spelled exactly this way, titles off."""
        if not _is_full_name(key) or self._not_a_person(key):
            return None
        name = self.roster.get(_without_titles(key))
        return _Found(name, "roster", _name_key(name)) if name else None

    def locate_near(self, key: Sequence[str]) -> _Found | None:
        """A name the same but for a misheard surname, if exactly one fits.

        The forename must match outright and the surname must be a capitalised
        word in the text. Two people fitting is no evidence for either of them.
        """
        if not _is_full_name(key):
            return None
        forename, heard = tuple(key[:-1]), key[-1]
        found: dict[tuple[str, ...], _Found] = {}
        for source, text in self.texts:
            folded, spans = self.tokens[source]
            for at in range(len(folded) - len(key) + 1):
                if tuple(folded[at:at + len(forename)]) != forename:
                    continue
                last = at + len(forename)
                why = _surname_match(folded[last], heard)
                written_key = (*forename, folded[last])
                start, end = spans[at][0], spans[last][1]
                if (
                    why
                    and text[start].isupper()
                    and text[spans[last][0]].isupper()
                    and self._whole(text, start, end)
                    and not self._not_a_person(written_key)
                ):
                    found.setdefault(written_key, _Found(text[start:end], source, written_key, why=why))
        return next(iter(found.values())) if len(found) == 1 else None

    def finders(self):
        return (self.locate, self.in_roster, self.locate_near)

    def _not_a_person(self, key: Sequence[str]) -> bool:
        return tuple(key) in _NOT_PEOPLE or _sublist_at(self.show, key) >= 0

    @staticmethod
    def _whole(text: str, start: int, end: int) -> bool:
        # A name right after an elision is whole: the real "Le grand jury d'Olivier Faure".
        elided = _ELIDED_BEFORE.search(text[max(start - 4, 0):start])
        cut_left = text[max(start - 1, 0):start] in _JOINERS and not elided
        return len(text[start:end].split()) >= 2 and text[end:end + 1] not in _JOINERS and not cut_left

    def team(self) -> set[tuple[str, ...]]:
        """The staff a France Inter description lists under "équipe :"."""
        keys: set[tuple[str, ...]] = set()
        for found in _TEAM_LIST.finditer(self.texts[1][1]):
            listed = found.group().split(":", 1)[-1]
            for part in re.split(r"[,;]| et ", listed):
                key = _without_titles(_name_key(part))
                if len(key) >= 2:
                    keys.add(key)
        return keys

    def people_described(self, roster: Sequence[dict]) -> dict[tuple[str, ...], str]:
        """Who the description names, roster hosts and its own team list left out.

        Anything capitalised that reads like a two-word name counts, so an
        organisation counts as a person. Counting too many costs a binding;
        counting too few could put the wrong name on a voice. France Inter labels
        its staff "équipe :", which says more than the roster's gaps do.
        """
        text = _TEAM_LIST.sub(" ", self.texts[1][1])
        marks = [m for m in _WORD.finditer(text)]
        people: dict[tuple[str, ...], str] = {}
        i = 0
        while i < len(marks):
            if not _reads_as_name_word(marks[i].group()):
                i += 1
                continue
            last = i
            while last + 1 < len(marks) and _JOINED.fullmatch(text[marks[last].end():marks[last + 1].start()]):
                following = marks[last + 1].group()
                beyond = marks[last + 2].group() if last + 2 < len(marks) else ""
                if _reads_as_name_word(following) or (following in _PARTICLES and _reads_as_name_word(beyond)):
                    last += 1
                else:
                    break
            words = [m.group() for m in marks[i:last + 1]]
            while words and _fold(words[0]) in _TITLES:
                words.pop(0)
            key = tuple(_fold(w) for w in words)
            if len(key) >= 2 and not self._not_a_person(key) and not _is_host(key, roster):
                people.setdefault(key, " ".join(words))
            i = last + 1
        return people


_JOINED = re.compile(r"[  ]|-|['’]")
_TEAM_LIST = re.compile(r"[-–]\s*[ée]quipe\s*:.*?(?=\s[-–]\s|$)", re.I)
_NOT_NAME_WORDS = frozenset((
    "le la les l un une des du de d au aux avec et ou dans pour sur en par vous nous il elle ils "
    "elles on ce cette ces son sa ses leur the a an and or with in on at for by to this that "
    "these those he she they we you his her their"
).split())


def _reads_as_name_word(word: str) -> bool:
    return bool(word) and word[0].isupper() and _fold(word) not in _NOT_NAME_WORDS


def _is_name_part(tokens: Sequence[_Token], i: int) -> bool:
    if tokens[i].capital:
        return True
    return tokens[i].fold in _PARTICLES and i + 1 < len(tokens) and (
        tokens[i + 1].capital or tokens[i + 1].fold in _PARTICLES
    )


def _as_heard(found: _Found, spoken: Sequence[_Token]) -> _Found:
    heard = " ".join(t.text for t in spoken)
    differs = found.why or (found.where == "roster" and tuple(t.fold for t in spoken) != found.key)
    return replace(found, heard=heard) if differs else found


def _after_titles(tokens: Sequence[_Token], at: int) -> int:
    """Past a title: "Senator", "Reverend and Senator elect", "independent Senator"."""
    start = at
    while at < len(tokens):
        fold = tokens[at].fold
        nxt = tokens[at + 1].fold if at + 1 < len(tokens) else ""
        if fold in _TITLES:
            at += 1
        elif fold in _TITLE_TAILS and at > start and tokens[at - 1].fold in _TITLES:
            at += 1
        elif fold in _TITLE_MODIFIERS and (nxt in _TITLES or nxt in _TITLE_MODIFIERS):
            at += 1
        elif fold in ("and", "et") and at > start and tokens[at - 1].fold in _TITLES and nxt in _TITLES:
            at += 1
        elif fold == "of" and at > start and tokens[at - 1].fold in _TITLES and at + 1 < len(tokens) \
                and tokens[at + 1].capital:
            # "Secretary of State Marco Rubio": the department is stepped over by _name_after,
            # which then needs the name to run to the end of the capitalised words.
            at += 1
        else:
            break
    return at


def _possessive(tokens: Sequence[_Token], end: int) -> bool:
    """"joined by Donald Trump's lawyer" is not an introduction of Donald Trump, and
    "Bernie Sanders' campaign manager" is not one of Bernie Sanders."""
    if end <= 0:
        return False
    return (end < len(tokens) and tokens[end].word == tokens[end - 1].word) or tokens[end - 1].apostrophe


def _name_after(
    tokens: Sequence[_Token], start: int, sources: _Sources
) -> tuple[list[_Token], _Found, int] | None:
    """The full name that begins at `start`, once titles are stepped over.

    A short capitalised lead-in before it, "NBC News Kelly O'Donnell" or "Attorney
    General Todd Blanche", is stepped over too, but then the name must run to the
    end of the capitalised run.
    """
    at = _after_titles(tokens, start)
    run = at
    while run < len(tokens) and _is_name_part(tokens, run):
        run += 1
        if tokens[run - 1].stop:
            break
    for finder in sources.finders():
        for first in range(at, min(run - 1, at + 4)):
            if tokens[first].fold in _TITLES:
                continue
            ends = range(min(run, first + 5), first + 1, -1) if first == at else (run,)
            for end in ends:
                if end - first < 2 or _possessive(tokens, end):
                    continue
                found = finder([t.fold for t in tokens[first:end]])
                if found:
                    return list(tokens[first:end]), _as_heard(found, tokens[first:end]), end
    return None


def _name_before(
    tokens: Sequence[_Token], end: int, sources: _Sources
) -> tuple[list[_Token], _Found] | None:
    """The full name that finishes just before `end`, as in "X, thank you for"."""
    run = end
    while run > 0 and _is_name_part(tokens, run - 1):
        if run < end and tokens[run - 1].stop:
            break
        run -= 1
    for finder in sources.finders():
        for start in range(max(run, end - 5), end - 1):
            if tokens[start].fold in _TITLES:
                continue
            found = finder([t.fold for t in tokens[start:end]])
            if found:
                return list(tokens[start:end]), _as_heard(found, tokens[start:end])
    return None


def _heard_run(tokens: Sequence[_Token], start: int, end: int) -> str:
    """A capitalised run of two words or more that matched nothing, for the refusal."""
    return " ".join(t.text for t in tokens[start:end]) if end - start >= 2 else ""


def _unmatched_after(tokens: Sequence[_Token], start: int) -> str:
    at = _after_titles(tokens, start)
    run = at
    while run < len(tokens) and run - at < 5 and _is_name_part(tokens, run):
        run += 1
        if tokens[run - 1].stop:
            break
    # "Bernie Sanders' campaign manager" names the manager, who went unheard.
    return "" if _possessive(tokens, run) else _heard_run(tokens, at, run)


def _person_runs(
    tokens: Sequence[_Token], lo: int, hi: int, sources: _Sources, roster: Sequence[dict], hosts: bool = False
) -> list[tuple[int, int]]:
    """Capitalised runs in tokens[lo:hi] that read as somebody's full name.

    Leading sentence openers and titles are trimmed; organisations, jobs, the
    show and possessives are not people. Roster hosts are left out unless asked for.
    """
    runs: list[tuple[int, int]] = []
    i = lo
    while i < hi:
        if not tokens[i].capital:
            i += 1
            continue
        j = i
        while j < hi and _is_name_part(tokens, j):
            j += 1
            if tokens[j - 1].stop:
                break
        first = i
        # Openers, titles and an organisation in front: "And", "Senator", "NBC News Kelly
        # O'Donnell", "Attorney General Todd Blanche". The person is what is left.
        while first < j and (
            tokens[first].fold in _LEAD_WORDS or tokens[first].fold in _TITLES
            or any(t.fold in _ORG_WORDS for t in tokens[first:j])
        ):
            first += 1
        key = tuple(t.fold for t in tokens[first:j])
        if (
            len(key) >= 2
            and not _possessive(tokens, j)
            and not sources._not_a_person(key)
            and not any(part in _ORG_WORDS for part in key)
            and (hosts or not _is_host(key, roster))
        ):
            runs.append((first, j))
        i = max(j, i + 1)
    return runs


# --- the introductions in an episode ------------------------------------------


@dataclass
class _Event:
    """One spoken introduction, or a cue that a panel starts."""
    kind: str                  # "guest", "host", "unknown", "aside" (named mid-sentence) or "panel"
    first_word: int
    last_word: int
    key: tuple[str, ...] = ()
    name: str = ""             # as the title, description or roster writes it
    where: str = ""            # "title", "description" or "roster"
    guest_phrase: bool = False
    several: bool = False      # the same breath names someone else as well
    others: tuple[str, ...] = ()
    heard: str = ""            # what the transcriber wrote, when it differs from `name`
    why: str = ""              # why the two were taken for one name
    loose: bool = False        # found past a description: "is the top Democrat on X, Y"
    greeted_as: str = ""       # "Leader Jeffries", completed from a full name said just before
    cue: str = ""              # for a panel, the words that announced it
    farewell: bool = False     # a greeting of someone who already answered an earlier introduction

    @property
    def label(self) -> str:
        return self.name or self.heard or self.cue


def _joined_after(tokens: Sequence[_Token], end: int, sources: _Sources, roster: Sequence[dict]) -> str:
    """A second person named straight after the first: "X and Y", "X, Y"."""
    if end >= len(tokens):
        return ""
    if tokens[end].fold in ("and", "et", "&"):
        nxt = end + 1
    elif tokens[end - 1].stop and not tokens[end - 1].full_stop:
        nxt = end
    else:
        return ""
    hit = _name_after(tokens, nxt, sources)
    if hit and not set(hit[1].key) & _ORG_WORDS:
        return hit[1].written
    at = _after_titles(tokens, nxt)
    runs = [r for r in _person_runs(tokens, at, min(len(tokens), at + 5), sources, roster, hosts=True) if r[0] == at]
    return " ".join(t.text for t in tokens[runs[0][0]:runs[0][1]]) if runs else ""


def _joined_before(tokens: Sequence[_Token], first: int, sources: _Sources, roster: Sequence[dict]) -> str:
    """A person named straight before the first: "Laura Burns, Dahlia Ziada, welcome"."""
    at = first
    while at > 0 and tokens[at - 1].fold in _TITLES:
        at -= 1
    if at == 0:
        return ""
    before = tokens[at - 1]
    if before.fold in ("and", "et", "&"):
        end = at - 1
    elif before.stop and not before.full_stop:
        end = at
    else:
        return ""
    hit = _name_before(tokens, end, sources)
    if hit and not set(hit[1].key) & _ORG_WORDS:
        return hit[1].written
    runs = [r for r in _person_runs(tokens, max(0, end - 5), end, sources, roster, hosts=True) if r[1] == end]
    return " ".join(t.text for t in tokens[runs[-1][0]:end]) if runs else ""


def _here_ends(tokens: Sequence[_Token], end: int) -> bool:
    """After "X is here": only "with us", "today", "in the studio" and the like, then the sentence ends."""
    if tokens[end - 1].full_stop:
        return True
    at = end
    while at < len(tokens) and at - end < _HERE_TAIL_MAX and tokens[at].fold in _HERE_TAIL:
        if tokens[at].full_stop:
            return True
        if tokens[at].stop:
            return False
        at += 1
    return False


def _later_in_sentence(
    tokens: Sequence[_Token], start: int, key: Sequence[str], sources: _Sources, roster: Sequence[dict]
) -> str:
    """Another person listed later in the sentence that introduces `key`, or "".

    "Joining me for insight and analysis are Jonathan Martin of Politico, Ashley
    Etienne, ... and Mark Short": a second full name in the same list, after "and"
    or a comma, corroborated or not, says more than one person is being introduced.
    "joins us from New York" or "adviser to Donald Trump" lists nobody.
    """
    if start <= 0 or start >= len(tokens) or tokens[start - 1].full_stop:
        return ""
    hi = start
    while hi < len(tokens) and hi - start < SAME_SENTENCE_TOKENS:
        hi += 1
        if tokens[hi - 1].full_stop:
            break
    for first, last in _person_runs(tokens, start, hi, sources, roster, hosts=True):
        run = tuple(t.fold for t in tokens[first:last])
        if _sublist_at(run, key) >= 0 or _sublist_at(key, run) >= 0:
            continue
        lead = first
        while lead > start and tokens[lead - 1].fold in _TITLES:
            lead -= 1
        before = tokens[lead - 1]
        if before.fold in _LIST_JOINERS or (before.stop and not before.full_stop):
            return " ".join(t.text for t in tokens[first:last])
    return ""


# What may open a sentence before a greeted name: "And so, good morning, Senator Bernie Sanders, thank you",
# "All right, Thursday afternoon, Doc Rivers is here."
_OPENERS = frozenset((
    "and so now well ok okay oh also then but first alright right all good morning evening afternoon "
    "hello hi hey dear today tonight again once more bonjour this week weekend finally look yes "
    "monday tuesday wednesday thursday friday saturday sunday everybody everyone folks listeners guys "
    "friends ladies gentlemen"
).split())


def _opens_sentence(tokens: Sequence[_Token], first: int, voices: Sequence[str | None]) -> bool:
    """True when the name at `first` opens its sentence or its speaker's turn, or is
    set off by a comma as someone spoken to.

    "Donald Trump, thank you for joining us" and "joined by the governor elect of
    Georgia, Keisha Lance Bottoms, thanks so much" greet. "I just want to say Donald
    Trump, thank you for the leadership" is a guest mid-answer about somebody absent.
    """
    at = first
    while at > 0 and (
        tokens[at - 1].fold in _TITLES or tokens[at - 1].fold in _TITLE_MODIFIERS
        or tokens[at - 1].fold in _TITLE_TAILS or tokens[at - 1].fold in _OPENERS
    ) and not tokens[at - 1].stop:
        at -= 1
    if at == 0 or tokens[at - 1].stop:
        return True
    return voices[tokens[at - 1].word] != voices[tokens[at].word]


def _ends_elsewhere(tokens: Sequence[_Token], first: int, last: int) -> bool:
    """A name that closes somebody else's sentence: "the man who beat Bernie Sanders. Thank you"."""
    if not tokens[last].full_stop:
        return False
    at = first
    while at > 0 and tokens[at - 1].fold in _TITLES:
        at -= 1
    return at > 0 and not tokens[at - 1].full_stop


def _completed(
    tokens: Sequence[_Token], greeted: int, sources: _Sources, words: Sequence[TWord], voices: Sequence[str | None]
) -> tuple[list[_Token], _Found] | None:
    """The full name a one-word greeting stands for, said by the same voice just before.

    "Hakeem Jeffries. Leader Jeffries, thank you for joining us." Exactly one
    full name carrying that word may fit, or the greeting proves nothing.
    """
    voice = voices[tokens[greeted].word]
    if voice is None:
        return None
    part = tokens[greeted].fold
    since = words[tokens[greeted].word].start - GREETING_LOOKBACK_S
    lo = greeted
    while lo > 0 and words[tokens[lo - 1].word].start >= since:
        lo -= 1
    fits: dict[tuple[str, ...], tuple[list[_Token], _Found]] = {}
    for first, _ in _person_runs(tokens, lo, greeted, sources, [], hosts=True):
        hit = _name_after(tokens, first, sources)
        if not hit or voices[hit[0][0].word] != voice:
            continue
        spoken, found = hit[0], hit[1]
        if part in (found.key[0], found.key[-1], spoken[0].fold, spoken[-1].fold):
            fits.setdefault(found.key, (spoken, found))
    return next(iter(fits.values())) if len(fits) == 1 else None


def _find_events(
    tokens: Sequence[_Token],
    sources: _Sources,
    roster: Sequence[dict],
    words: Sequence[TWord],
    voices: Sequence[str | None],
) -> tuple[list[_Event], list[str]]:
    """Every introduction in the episode, corroborated or not, and the names heard that matched nothing."""
    folded = [t.fold for t in tokens]
    events: list[_Event] = []
    heard: list[str] = []

    def person(found: _Found, first: int, last: int, guest_phrase: bool, **extra) -> _Event:
        event = _Event(
            kind="host" if _is_host(found.key, roster) else "guest",
            first_word=tokens[first].word, last_word=tokens[last].word, key=found.key, name=found.written,
            where=found.where, guest_phrase=guest_phrase, heard=found.heard, why=found.why, **extra,
        )
        events.append(event)
        return event

    def unknown(name: str, first: int, last: int, guest_phrase: bool, **extra) -> None:
        events.append(_Event(kind="unknown", first_word=tokens[first].word, last_word=tokens[last].word,
                             heard=name, guest_phrase=guest_phrase, **extra))

    for i in range(len(tokens)):
        for pattern in _PANEL:
            end = _match(tokens, i, pattern)
            if end > 0:
                events.append(_Event(kind="panel", first_word=tokens[i].word, last_word=tokens[end - 1].word,
                                     cue=" ".join(t.text for t in tokens[i:end])))
        for pattern, guest_phrase, connectors, several in _FORWARD:
            end = _match(tokens, i, pattern)
            if end < 0 or tokens[end - 1].full_stop:
                continue
            at = end
            steps = 0
            while connectors and at < len(tokens) and folded[at] in _CONNECTORS and not tokens[at - 1].stop and steps < 6:
                at += 1
                steps += 1
            hit = _name_after(tokens, at, sources)
            if hit:
                spoken, found, name_end = hit
                second = _joined_after(tokens, name_end, sources, roster) or (
                    _later_in_sentence(tokens, name_end, found.key, sources, roster) if guest_phrase else ""
                )
                person(found, i, name_end - 1, guest_phrase, several=several or bool(second),
                       others=(second,) if second else ())
                continue
            unmatched = _unmatched_after(tokens, at)
            if unmatched:
                heard.append(unmatched)
            if not guest_phrase:
                runs = _person_runs(tokens, _after_titles(tokens, at), min(len(tokens), at + 6), sources, roster)
                if runs and runs[0][0] == _after_titles(tokens, at):
                    unknown(_heard_run(tokens, *runs[0]), i, runs[0][1] - 1, False)
                continue
            # A guest phrase with a description before the name: "joining us is the
            # top Democrat on the committee, Robert Garcia". Who that is stays open.
            limit = at
            while limit < len(tokens) and limit - at < LOOSE_NAME_TOKENS:
                limit += 1
                if tokens[limit - 1].full_stop:
                    break
            runs = _person_runs(tokens, at, limit, sources, roster, hosts=True)
            if not runs:
                if several:
                    unknown("", i, end - 1, True, several=True)
                continue
            loose = next((hit for hit in (_name_after(tokens, first, sources) for first, _ in runs) if hit), None)
            if loose:
                person(loose[1], i, loose[2] - 1, True, loose=True, several=several)
            else:
                first, last = runs[0]
                unknown(_heard_run(tokens, first, last), i, last - 1, True, several=several)
        if i == 0:
            continue
        for pattern, guest_phrase in _BACKWARD:
            end = _match(tokens, i, pattern)
            if end < 0:
                continue
            # "...présenté par X. Bonjour à tous" greets the audience, not X.
            if folded[i:i + 1] == ["bonjour"] and folded[end:end + 1] == ["a"]:
                continue
            # "Doc Rivers is here." but not "is here to stay" or "is here in Davos".
            if pattern == ("is", "here") and not _here_ends(tokens, end):
                continue
            hit = _name_before(tokens, i, sources)
            if hit:
                spoken = hit[0]
                first = i - len(spoken)
                if _ends_elsewhere(tokens, first, i - 1):
                    continue
                before = _joined_before(tokens, first, sources, roster) or (
                    _later_in_sentence(tokens, end, hit[1].key, sources, roster) if guest_phrase else ""
                )
                if not before and not _opens_sentence(tokens, first, voices):
                    # Mid-sentence: someone talking about this person, not to them. It still
                    # ends the stretch before it, and binds nobody.
                    events.append(_Event(kind="aside", first_word=tokens[first].word, last_word=tokens[end - 1].word,
                                         key=hit[1].key, heard=" ".join(t.text for t in spoken),
                                         guest_phrase=guest_phrase))
                    continue
                person(hit[1], first, end - 1, guest_phrase, several=bool(before), others=(before,) if before else ())
                continue
            greeted = i - 1
            single = tokens[greeted]
            if (
                single.capital and single.fold not in _TITLES and single.fold not in _LEAD_WORDS
                and not _ends_elsewhere(tokens, greeted, greeted)
                and not (greeted > 0 and tokens[greeted - 1].capital and not tokens[greeted - 1].stop
                         and tokens[greeted - 1].fold not in _TITLES and tokens[greeted - 1].fold not in _LEAD_WORDS)
            ):
                completion = _completed(tokens, greeted, sources, words, voices) \
                    if _opens_sentence(tokens, greeted, voices) else None
                if completion:
                    spoken, found = completion
                    lead = greeted
                    while lead > 0 and tokens[lead - 1].fold in _TITLES:
                        lead -= 1
                    said = " ".join(t.text for t in tokens[lead:greeted + 1])
                    full = " ".join(t.text for t in spoken)
                    at_s = words[spoken[0].word].start
                    person(found, lead, end - 1, guest_phrase,
                           greeted_as=f'"{said}", after "{full}" at {at_s:.1f}s')
                    continue
            runs = [r for r in _person_runs(tokens, max(0, i - 5), i, sources, roster) if r[1] == i]
            if runs and not _ends_elsewhere(tokens, runs[-1][0], i - 1):
                unknown(_heard_run(tokens, *runs[-1]), runs[-1][0], end - 1, guest_phrase)
    events.sort(key=lambda e: (e.first_word, e.last_word))
    return events, heard


# --- who said which word -------------------------------------------------------


def _addresses(reply: Sequence[TWord], names: Iterable[str]) -> bool:
    """True when a turn opens by saying the guest's name, so it isn't the guest."""
    wanted = {part for part in names if len(part) > 2 and part not in _PARTICLES}
    opening = [_fold(part) for w in reply[:ADDRESS_WORDS] for part in _WORD.findall(w.text)]
    return any(part in wanted for part in opening)


class _Scene:
    """One episode's words and turns, indexed for the questions binding asks."""

    def __init__(self, ep: Episode, words: Sequence[TWord], turns: Sequence[Turn], feed: dict, roster: Sequence[dict]):
        self.ep, self.feed, self.roster = ep, feed, roster
        self.words = sorted(words, key=lambda w: (w.start, w.end))
        self.turns = _sorted(turns)
        self.mids = [(w.start + w.end) / 2 for w in self.words]
        starts = [t.start for t in self.turns]
        self.voices: list[str | None] = []
        for mid in self.mids:
            latest = bisect_right(starts, mid) - 1
            self.voices.append(next(
                (self.turns[k].speaker for k in range(latest, max(-1, latest - 4), -1)
                 if self.turns[k].start <= mid <= self.turns[k].end),
                None,
            ))
        self.spoken: dict[str, float] = defaultdict(float)
        for turn in self.turns:
            self.spoken[turn.speaker] += max(0.0, turn.end - turn.start)
        total = sum(self.spoken.values())
        self.shares = {s: v / total for s, v in self.spoken.items()} if total > 0 else {}
        self.end = max([w.end for w in self.words] + [t.end for t in self.turns])
        self.sources = _Sources(ep, feed, roster)
        self.tokens = _intro_tokens(self.words)

    def words_in(self, start: float, end: float) -> list[TWord]:
        return self.words[bisect_left(self.mids, start):bisect_right(self.mids, end)]

    def voice_of(self, first_word: int, last_word: int) -> str | None:
        tally: dict[str, int] = defaultdict(int)
        for voice in self.voices[first_word:last_word + 1]:
            if voice:
                tally[voice] += 1
        return max(sorted(tally), key=tally.get) if tally else None

    def speech_in(self, start: float, end: float) -> dict[str, float]:
        spoken: dict[str, float] = defaultdict(float)
        for turn in self.turns:
            if turn.start >= end:
                break
            if turn.end > start:
                spoken[turn.speaker] += max(0.0, min(turn.end, end) - max(turn.start, start))
        return spoken

    def said(self, first_word: int, last_word: int) -> str:
        return " ".join(w.text.strip() for w in self.words[first_word:last_word + 1])

    _claims_cache: dict | None = None

    def host_claims(self) -> dict[str, tuple[float, str]]:
        """Each voice that says it hosts this show, with when and the words it used."""
        if self._claims_cache is None:
            self._claims_cache = _host_claims(self)
        return self._claims_cache

    def spoke_before(self, cluster: str, before: float) -> list[Turn]:
        """The substantial turns this voice took before a moment."""
        out: list[Turn] = []
        for turn in self.turns:
            if turn.start >= before:
                break
            if turn.speaker == cluster and len(self.words_in(turn.start, turn.end)) >= MIN_REPLY_WORDS:
                out.append(turn)
        return out


# How a host says whose show it is: "I'm Margaret Hoover. This is the Firing Line podcast.",
# "Hi, listeners, welcome back to No Priors." A guest says "thanks for having me".
_HOST_CLAIM_PHRASES = [
    ("i", "m"), ("i", "am"), ("my", "name", "is"), ("je", "suis"),
]
_SHOW_CLAIM_PHRASES = [
    ("this", "is"), ("welcome", _Gap(frozenset(("back",)), 1), "to"),
    (frozenset(("listening", "watching")), "to"), ("you", "re", "watching"),
]
_SHOW_FILLER = frozenset("the a an with and of on show podcast program programme episode".split())


def _show_run(tokens: Sequence[_Token], at: int, shows: Sequence[tuple[str, ...]]) -> int:
    """How many tokens from `at` read as the show's name: two or more in a row, not all filler."""
    while at < len(tokens) and tokens[at].fold in ("the", "a"):
        at += 1
    best = 0
    for show in shows:
        for k in range(len(show)):
            n = 0
            while at + n < len(tokens) and k + n < len(show) and tokens[at + n].fold == show[k + n]:
                n += 1
            if n >= 2 and any(t.fold not in _SHOW_FILLER for t in tokens[at:at + n]):
                best = max(best, n)
    return best


def _host_claims(scene: "_Scene") -> dict[str, tuple[float, str]]:
    """Voices that name themselves as one of the show's hosts, or say the show is theirs.

    "I'm X" counts only for a roster host or a name the show's own title carries
    ("Firing Line with Margaret Hoover"); "this is" / "welcome to" only before the
    show's own name.
    """
    tokens = scene.tokens
    shows = _show_names(scene.ep, scene.feed)
    claims: dict[str, tuple[float, str]] = {}

    def claim(first: int, last: int) -> None:
        voice = scene.voice_of(tokens[first].word, tokens[last].word)
        if voice and voice not in claims:
            claims[voice] = (scene.words[tokens[first].word].start, scene.said(tokens[first].word, tokens[last].word))

    for i in range(len(tokens)):
        for pattern in _HOST_CLAIM_PHRASES:
            end = _match(tokens, i, pattern)
            if end < 0:
                continue
            at = _after_titles(tokens, end)
            run = at
            while run < len(tokens) and run - at < 4 and _is_name_part(tokens, run):
                run += 1
                if tokens[run - 1].stop:
                    break
            key = tuple(t.fold for t in tokens[at:run])
            if len(key) >= 2 and not _possessive(tokens, run) and (
                _is_host(key, scene.roster) or any(_sublist_at(show, key) >= 0 for show in shows)
            ):
                claim(i, run - 1)
        for pattern in _SHOW_CLAIM_PHRASES:
            end = _match(tokens, i, pattern)
            if end < 0:
                continue
            n = _show_run(tokens, end, shows)
            if n:
                last = end
                while last < len(tokens) and tokens[last].fold in ("the", "a"):
                    last += 1
                claim(i, last + n - 1)
    return claims


def _reply(
    scene: _Scene, after: float, until: float, hosts: set[str], address: set[str]
) -> tuple[Turn | None, list[TWord], list[Turn], set[str]]:
    """The first substantial turn by a voice that is not a host, the short courtesies
    before it, and the hosts once voices talking to the guest are counted in."""
    hosts = set(hosts)
    courtesy: list[Turn] = []
    for turn in scene.turns:
        if turn.start < after - 0.25 or turn.speaker in hosts:
            continue
        if turn.start > until:
            break
        spoken = scene.words_in(turn.start, turn.end)
        if len(spoken) < MIN_REPLY_WORDS:
            said = [_fold(part) for w in spoken for part in _WORD.findall(w.text)]
            # "Good morning, Senator" or "Welcome, Michael" from a co-host greets the guest;
            # only an unaddressed "Thank you" can be the guest answering their own name.
            if _addresses(spoken, address) or any(part in _TITLES for part in said):
                continue
            if any(part in _COURTESY for part in said):
                courtesy.append(turn)
            continue
        if _addresses(spoken, address):
            hosts.add(turn.speaker)
            continue
        return turn, spoken, courtesy, hosts
    return None, [], courtesy, hosts


# --- official feeds, and what the roster says ------------------------------


def _bind_official(ep: Episode, turns: Sequence[Turn], feed: dict) -> Binding:
    principal = (feed.get("principal") or "").strip()
    if not principal:
        return Binding(refusal=f"feed {feed.get('id', '?')} is anchored as official but names no principal")
    shares = _shares(turns)
    if not shares:
        return Binding(refusal="no speaker turns, so no dominant voice to bind")
    ranked = sorted(shares.items(), key=lambda kv: (-kv[1], kv[0]))
    top, top_share = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    if top_share < OFFICIAL_MIN_SHARE:
        return Binding(refusal=(
            f"dominant voice {top} holds {top_share:.0%} of speech, below the "
            f"{OFFICIAL_MIN_SHARE:.0%} an official single-speaker binding needs"
        ))
    if runner_up > 0 and top_share / runner_up < OFFICIAL_MIN_RATIO:
        return Binding(refusal=(
            f"dominant voice {top} holds {top_share:.0%} against {runner_up:.0%} for the next, "
            f"{top_share / runner_up:.1f}x where {OFFICIAL_MIN_RATIO}x is needed"
        ))
    return Binding(
        name=principal,
        cluster=top,
        anchor="official_single_speaker",
        share=round(top_share, 4),
        evidence=(
            f"official feed {feed.get('id', '?')} ({ep.show}); {top} holds {top_share:.0%} of speech "
            f"across {len(ranked)} voice(s), next {runner_up:.0%}"
        ),
    )


def _roster_name(key: Sequence[str], roster: Sequence[dict]) -> str | None:
    for person in roster or []:
        for known in [person.get("name", ""), *(person.get("aliases") or [])]:
            if known and _name_key(known) == tuple(key):
                return person.get("name") or known
    return None


def _is_only_person_described(greeted: dict, described: dict) -> bool:
    """One greeted name, and everyone described is that name. "invités : Laurent Joly
    Historien" is the same person with a capitalised job after the name."""
    if len(greeted) != 1:
        return False
    key = next(iter(greeted))
    return bool(described) and all(person[:len(key)] == key for person in described)


def _is_host(key: Sequence[str], roster: Sequence[dict]) -> bool:
    return any(
        person.get("byline") is False
        and any(known and _name_key(known) == tuple(key) for known in [person.get("name", ""), *(person.get("aliases") or [])])
        for person in roster or []
    )


# --- host_introduction: one guest per segment -----------------------------------


@dataclass
class _Group:
    """Introductions said before anyone answered: one segment's opening."""
    events: list[_Event]
    start: float
    end: float = 0.0
    introducers: set = field(default_factory=set)
    reply: Turn | None = None

    @property
    def last_word(self) -> int:
        return max(e.last_word for e in self.events)

    def people(self) -> set[tuple[str, ...]]:
        return {e.key for e in self.events if e.key}


def _address_parts(events: Iterable[_Event]) -> set[str]:
    parts: set[str] = set()
    for event in events:
        parts.update(event.key)
        parts.update(_name_key(event.heard))
    return parts


def _groups(scene: _Scene, events: Sequence[_Event]) -> list[_Group]:
    """Introductions one after another, with no answer between them, open one segment."""
    groups: list[_Group] = []

    def settle(group: _Group) -> None:
        group.introducers = {scene.voice_of(e.first_word, e.last_word) for e in group.events} - {None}
        after = scene.words[group.last_word].end
        group.reply = _reply(scene, after, float("inf"), group.introducers, _address_parts(group.events))[0]

    for event in events:
        at = scene.words[event.first_word].start
        answered = groups[-1].reply.start if groups and groups[-1].reply is not None else float("inf")
        # "Plus, our roundtable" in a cold open is a teaser: three minutes later it
        # is not part of the next guest's introduction.
        teaser = groups and all(e.kind == "panel" for e in groups[-1].events) \
            and at - scene.words[groups[-1].last_word].end > PANEL_TEASER_S
        if groups and at < answered and not teaser:
            groups[-1].events.append(event)
        else:
            groups.append(_Group([event], start=at))
        settle(groups[-1])
    for group, following in zip(groups, groups[1:] + [None]):
        group.end = following.start if following else scene.end
    return groups


def _sentence_start(tokens: Sequence[_Token], at: int) -> int:
    floor = max(0, at - 40)
    while at > floor and not tokens[at - 1].full_stop:
        at -= 1
    return at


def _stretch(scene: _Scene, first_word: int, until: float, sentences_before: int = 0) -> tuple[int, int]:
    """Token range from the sentence the introduction starts in (or that many sentences
    earlier) to `until`."""
    tokens = scene.tokens
    lo = next((i for i, t in enumerate(tokens) if t.word >= first_word), len(tokens))
    lo = _sentence_start(tokens, lo)
    start = lo
    for _ in range(sentences_before):
        if start > 0:
            start = _sentence_start(tokens, start - 1)
    hi = lo
    while hi < len(tokens) and scene.words[tokens[hi].word].start < until:
        hi += 1
    return start, hi


def _crowded(scene: _Scene, first_word: int, key: tuple[str, ...], own: set[str], until: float) -> str:
    """Why the words introducing this guest show someone else is being spoken to, or ""."""
    tokens = scene.tokens
    # "Let's bring in our political panel. Joining me now are ...": the cue may sit
    # in the sentence before the introduction.
    cue_lo, hi = _stretch(scene, first_word, until, sentences_before=1)
    lo, _ = _stretch(scene, first_word, until)
    for i in range(cue_lo, hi):
        for cue in _SEVERAL_CUES:
            end = _match(tokens, i, cue)
            if 0 < end <= hi:
                return f'the introduction speaks to more than one person ("{" ".join(t.text for t in tokens[i:end])}")'
    team = scene.sources.team()
    others: dict[str, str] = {}
    for first, last in _person_runs(tokens, lo, hi, scene.sources, scene.roster):
        run = tuple(t.fold for t in tokens[first:last])
        if run in team or not set(run) - own or _sublist_at(run, key) >= 0:
            continue
        name = " ".join(t.text for t in tokens[first:last])
        for part in set(run) - own:
            others.setdefault(part, name)
    for k in range(lo, hi):
        t, before = tokens[k], tokens[k - 1] if k > 0 else None
        # A name said on its own, "So Abby, what's the headline?", not the end of a full name.
        alone = before is None or before.stop or not before.capital or before.fold in _LEAD_WORDS \
            or before.fold in _TITLES
        # Set off by a comma, or after one: "So Abby, what's", "Welcome to all of you, Dasha."
        # "It was Thomas." is the name in a sentence, not someone spoken to.
        called = (t.stop and not t.full_stop) or (before is not None and before.stop and not before.full_stop)
        if alone and called and t.capital and t.fold in others and t.fold not in _TITLES:
            at = scene.words[t.word].start
            return (
                f'before the first answer the host turns to "{t.text}" at {at:.1f}s, '
                f"from {others[t.fold]}, named in the same introduction"
            )
    return ""


def _silence_cut(scene: _Scene, cluster: str, reply: Turn, end: float) -> float:
    """Where the guest stops for good: a silence longer than SEGMENT_SILENCE_S ends the segment."""
    last = reply.end
    for turn in scene.turns:
        if turn.start >= end:
            break
        if turn.speaker != cluster or turn.start < reply.start:
            continue
        if turn.start - last > SEGMENT_SILENCE_S:
            return last
        last = max(last, turn.end)
    return end


def _bind_group(
    scene: _Scene, group: _Group, introducers_elsewhere: set[str], earlier_replies: dict[str, float] | None = None,
    all_groups: Sequence[_Group] = (),
) -> tuple[Binding, tuple[str, ...]]:
    """The guest this group introduces, bound for its segment, and their key; or a refusal and ().

    `earlier_replies` maps each voice that answered an earlier introduction to when it did.
    """
    earlier_replies = earlier_replies or {}
    span = f"{group.start:.0f}-{group.end:.0f}s"

    def refuse(reason: str) -> tuple[Binding, tuple[str, ...]]:
        return Binding(refusal=f"segment {span}: {reason}", start=round(group.start, 3), end=round(group.end, 3)), ()

    events = group.events
    at = f"{group.start:.1f}s"
    panel = [e for e in events if e.kind == "panel"]
    if panel:
        return refuse(f'a panel starts at {at} ("{panel[0].cue}"): a panel binds nobody')
    several = [e for e in events if e.several]
    if several:
        names = sorted({n for e in several for n in (e.label, *e.others) if n})
        return refuse("the introduction names several guests: " + (", ".join(names) or "not all of them understood"))
    people = [e for e in events if e.kind == "guest" and not e.farewell]
    hosts_named = sorted({e.name for e in events if e.kind == "host"})
    if not people:
        unknown = sorted({e.heard for e in events if e.kind == "unknown" and e.heard})
        if unknown:
            return refuse(
                f"introduced at {at}: {', '.join(unknown)}, found in neither the title, the description "
                "nor the verified roster"
            )
        farewells = sorted({e.name for e in events if e.kind == "guest" and e.farewell})
        if farewells:
            return refuse(
                f"{', '.join(farewells)} greeted at {at} after already answering an earlier introduction: "
                "a farewell closes their segment and names nobody new"
            )
        asides = sorted({e.heard for e in events if e.kind == "aside"})
        if asides:
            return refuse(
                f"{', '.join(asides)} named at {at} in the middle of a sentence: someone talking about a person, "
                "not to them"
            )
        return refuse("only roster hosts were introduced, and hosts are never bylined: " + ", ".join(hosts_named))

    # A guest phrase outranks a greeting, because hosts greet each other too. A bare
    # greeting counts for a name the title carries or the verified roster holds:
    # descriptions list the whole team, so a colleague could otherwise be left standing.
    strict = [e for e in people if not e.loose]
    guest_phrases = {e.key: e for e in strict if e.guest_phrase}
    if guest_phrases:
        # A guest phrase outranks a greeting said before it, a farewell to the last guest.
        # A different person greeted after it, closer to the answer, may be who answers.
        first_phrase = min(e.first_word for e in strict if e.guest_phrase)
        later = sorted({
            e.name for e in strict
            if not e.guest_phrase and e.key not in guest_phrases and e.first_word > first_phrase
        })
        if later:
            introduced = ", ".join(sorted(e.name for e in guest_phrases.values()))
            return refuse(
                f"several people introduced: {introduced} by a guest phrase, then {', '.join(later)} greeted "
                "before anyone answered, so either could be the voice that answers"
            )
    titled = {e.key: e for e in strict if e.where == "title"}
    rostered = {e.key: e for e in strict if e.where == "roster" or scene.sources.in_roster(e.key)}
    pool = guest_phrases or titled or rostered
    lone_in_description = False
    if not pool and not strict:
        names = ", ".join(sorted({e.name for e in people}))
        return refuse(
            f"{names} is named at {at} only after a description of someone, and a name reached that way "
            "may be who the description is about rather than the guest"
        )
    if not pool:
        greeted = {e.key: e for e in strict}
        if not _is_only_person_described(greeted, scene.sources.people_described(scene.roster)):
            names = ", ".join(sorted({e.name for e in strict}))
            return refuse(f"only greeted, and named only in the description, which names others besides the hosts: {names}")
        pool, lone_in_description = greeted, True
    if len(pool) > 1:
        names = ", ".join(sorted(e.name for e in pool.values()))
        return refuse(f"several people introduced and nothing singles out the guest: {names}")
    key = next(iter(pool))
    display = pool[key].name
    co_guests = sorted({
        e.label for e in events
        if e.label and (
            (e.kind == "unknown" and e.guest_phrase) or (e.kind == "guest" and e.key != key and e.loose)
            or (e.kind == "aside" and e.key != key and not e.farewell)
        )
    })
    if co_guests:
        return refuse(f"several people introduced and nothing singles out the guest: {display}, {', '.join(co_guests)}")

    mentions = [e for e in events if e.key == key and e.kind == "guest" and not e.farewell]
    mention = next((e for e in mentions if not e.loose), mentions[0])
    # The segment opens on this guest's own introduction: a cold-open clip of
    # them, or a show name greeted before it, is outside it.
    start = scene.words[mention.first_word].start
    span = f"{start:.0f}-{group.end:.0f}s"
    introducer = scene.voice_of(mention.first_word, mention.last_word)
    if introducer is None:
        return refuse(f"could not tell which voice introduced {display}")
    if scene.shares.get(introducer, 0.0) < INTRODUCER_MIN_SHARE:
        return refuse(
            f"{display} was introduced by {introducer}, a voice with only "
            f"{scene.shares.get(introducer, 0.0):.0%} of speech: a voice-over cannot show who is host and who is guest"
        )
    if introducer in earlier_replies:
        return refuse(
            f"{display} was named by {introducer}, the voice that answered an earlier introduction at "
            f"{earlier_replies[introducer]:.1f}s: a guest mid-answer is not introducing anyone"
        )

    intro_end = scene.words[group.last_word].end
    own = _address_parts(mentions)
    hosts = set(group.introducers) | {introducer}
    reply, reply_words, courtesy, hosts = _reply(
        scene, intro_end, min(intro_end + REPLY_HORIZON_S, group.end), hosts, own
    )
    if reply is None:
        return refuse(
            f"{display} was introduced by {introducer} at {at} but no other voice gave a substantial reply "
            f"within {REPLY_HORIZON_S:.0f}s, before the segment ends (voices that addressed them: {sorted(hosts)})"
        )
    cluster = reply.speaker
    if cluster in introducers_elsewhere:
        return refuse(
            f"first reply to {display} came from {cluster}, a voice that itself introduces a guest elsewhere "
            "in the episode: a host's voice is never the guest's"
        )
    for turn in courtesy:
        if turn.speaker != cluster and scene.spoken.get(turn.speaker, 0.0) >= COURTESY_VOICE_S:
            said = " ".join(w.text.strip() for w in scene.words_in(turn.start, turn.end))
            return refuse(
                f'{turn.speaker} answered the greeting of {display} at {turn.start:.1f}s ("{said}") but '
                f"{cluster} gave the first answer: whoever was greeted is not shown to be the voice that answered"
            )
    crowded = _crowded(scene, mention.first_word, key, own, reply.start)
    if crowded:
        return refuse(f"{display}: {crowded}")
    claims = scene.host_claims()
    if cluster in claims:
        return refuse(
            f'first reply to {display} came from {cluster}, which says it hosts the show at {claims[cluster][0]:.1f}s '
            f'("{claims[cluster][1]}"): a host\'s voice is never a guest\'s'
        )
    # A guest is new at their introduction. A voice heard before it is a cold-open
    # clip only when the introducer has shown itself to be the show's host, or the
    # earlier words sit inside this same guest's earlier segment ("back with Ezra
    # Klein"); otherwise the introducer may be a guest mid-answer and the voice
    # answering them the host.
    returning = [
        g for g in all_groups
        if g is not group and g.start < start and g.reply is not None and g.reply.speaker == cluster
        and any(e.kind == "guest" and not e.loose and not e.farewell and e.key == key for e in g.events)
    ]
    heard = [t for t in scene.spoke_before(cluster, start) if not any(g.start <= t.start < g.end for g in returning)]
    hosted = introducer in claims and claims[introducer][0] < start
    if heard and not hosted:
        first = heard[0]
        said = " ".join(w.text.strip() for w in scene.words_in(first.start, first.end)[:10])
        return refuse(
            f"first reply to {display} came from {cluster}, already heard at length before the introduction "
            f'({first.start:.1f}s: "{said}"), and {introducer}, who introduced {display}, never said it hosts the '
            "show: a guest is new at their introduction, so the introducer may be a guest and the voice answering the host"
        )

    end = _silence_cut(scene, cluster, reply, group.end)
    speech = scene.speech_in(start, end)
    total = sum(speech.values())
    guest = speech.get(cluster, 0.0)
    where = f"from {start:.0f}s to {end:.0f}s"
    if guest < SEGMENT_MIN_GUEST_S:
        return refuse(
            f"first reply to {display} came from {cluster}, which says only {guest:.0f}s {where}: "
            f"under the {SEGMENT_MIN_GUEST_S:.0f}s of an interview, so a teaser or a clip"
        )
    share = guest / total if total else 0.0
    if share < GUEST_MIN_SHARE:
        return refuse(
            f"first reply to {display} came from {cluster}, which holds {share:.0%} of the speech {where}, "
            f"below the {GUEST_MIN_SHARE:.0%} a guest binding needs"
        )
    rivals = {s: v for s, v in speech.items() if s != cluster and s not in hosts}
    if rivals and max(rivals.values()) > guest:
        rival = max(sorted(rivals), key=rivals.get)
        return refuse(
            f"first reply to {display} came from {cluster} ({share:.0%}), but {rival} holds more "
            f"({rivals[rival] / total:.0%}) {where}: several hosts, guest not identifiable"
        )
    others = total - sum(speech.get(h, 0.0) for h in hosts)
    dominance = guest / others if others > 0 else 0.0
    if dominance < SEGMENT_DOMINANCE:
        return refuse(
            f"{cluster} holds {dominance:.0%} of the speech {where} that is not the hosts', below the "
            f"{SEGMENT_DOMINANCE:.0%} that shows one guest is answering"
        )

    name = _roster_name(key, scene.roster) or (display if not display.isupper() else " ".join(
        w.text.strip() for w in scene.words[mention.first_word:mention.last_word + 1]
    ))
    found_in = f"name found in the {pool[key].where}" if pool[key].where != "roster" else "name found in the verified roster"
    if lone_in_description:
        found_in = "only greeted, but the description names nobody else who is not a roster host"
    if mention.heard:
        found_in += f'; transcriber heard "{mention.heard}", taken as {display}'
        if mention.why:
            found_in += f" ({mention.why})"
    if mention.greeted_as:
        found_in += f"; greeted as {mention.greeted_as}"
    spoken_intro = scene.said(mention.first_word, mention.last_word)
    opening = " ".join(w.text.strip() for w in reply_words[:12])
    return Binding(
        name=name,
        cluster=cluster,
        anchor="host_introduction",
        share=round(share, 4),
        start=round(start, 3),
        end=round(end, 3),
        evidence=(
            f'{introducer} at {scene.words[mention.first_word].start:.1f}s: "{spoken_intro}"; {found_in}; '
            f'first reply by {cluster} at {reply.start:.1f}s: "{opening}"; {cluster} holds {share:.0%} of the '
            f"speech {where} and {dominance:.0%} of what the hosts did not say"
        ),
    ), key


def _merged(found: list[tuple[Binding, tuple[str, ...]]]) -> list[tuple[Binding, tuple[str, ...]]]:
    """Back-to-back segments of one guest in one voice, as after "we're back with X", are one."""
    out: list[tuple[Binding, tuple[str, ...]]] = []
    for binding, key in found:
        last = out[-1][0] if out else None
        if (
            last is not None and binding.name and last.name == binding.name
            and last.cluster == binding.cluster and abs(last.end - binding.start) < 1e-3
        ):
            out[-1] = (replace(
                last, end=binding.end,
                evidence=f"{last.evidence}; continued at {binding.start:.1f}s: {binding.evidence}",
            ), out[-1][1])
        else:
            out.append((binding, key))
    return out


def _bind_segments(
    ep: Episode, words: Sequence[TWord], turns: Sequence[Turn], feed: dict, roster: Sequence[dict]
) -> list[Binding]:
    """One binding per introduced guest, each with the stretch it holds, and a
    refusal with its reason for every stretch that names nobody."""
    if not turns:
        return [Binding(refusal="no speaker turns, so no voice to bind an introduction to")]
    scene = _Scene(ep, words, turns, feed, roster)
    events, heard = _find_events(scene.tokens, scene.sources, roster, scene.words, scene.voices)
    groups = _groups(scene, events)
    if not any(e.kind == "guest" and not e.loose for e in events):
        heard = heard + [f"{e.name} (only after a description)" for e in events if e.kind == "guest" and e.loose]
        near = "; heard, but not in any: " + ", ".join(dict.fromkeys(heard[:4])) if heard else ""
        # Nobody can bind, but each stretch that was introduced still says why.
        return [Binding(refusal=(
            "no spoken introduction anywhere in the episode names a full name also found in the episode "
            f"title, the description or the verified roster{near}"
        ))] + [_bind_group(scene, group, set())[0] for group in groups]

    _mark_farewells(scene, groups)
    results: list[tuple[Binding, tuple[str, ...]]] = []
    for number, group in enumerate(groups):
        # Whoever introduces or greets anybody anywhere, even a name nothing corroborates,
        # speaks as a host there; a host's voice is never a guest's.
        elsewhere: set[str] = set()
        for other in groups:
            if other is not group:
                elsewhere |= other.introducers
        # A voice that answered someone's corroborated introduction is that guest; an ad's
        # or a teaser's "introduction" answered by the host proves nothing about the host.
        earlier: dict[str, float] = {}
        for other in groups[:number]:
            if other.reply is not None and other.reply.start < group.start and any(
                e.kind == "guest" and not e.loose and not e.farewell for e in other.events
            ):
                earlier.setdefault(other.reply.speaker, other.reply.start)
        results.append(_bind_group(scene, group, elsewhere, earlier, groups))
    results = _merged(results)

    # One voice is one person. A voice that also answers somebody else's
    # introduction, or talks at length where nobody introduced it, may be two
    # people the clustering merged, and then no window can keep them apart.
    checked: list[Binding] = []
    for binding, key in results:
        if not binding.name:
            checked.append(binding)
            continue
        span = f"segment {binding.start:.0f}-{binding.end:.0f}s"
        own = {key, _name_key(binding.name)}
        crossed = [
            g for g in groups
            if g.reply is not None and g.reply.speaker == binding.cluster
            # an answer only counts inside that introduction's own segment
            and g.reply.start < g.end and g.reply.start <= scene.words[g.last_word].end + REPLY_HORIZON_S
            and not (binding.start <= g.start < binding.end)
            and not own & g.people()
            and not any(_sublist_at(k, _name_key(e.heard)) >= 0 or _sublist_at(_name_key(e.heard), k) >= 0
                        for e in g.events if e.heard and len(_name_key(e.heard)) >= 2 for k in own)
        ]
        if crossed:
            other = crossed[0]
            label = next((e.label for e in other.events if e.label), "someone else")
            checked.append(Binding(refusal=(
                f"{span}: {binding.cluster} answers {binding.name}'s introduction and also {label}'s at "
                f"{other.start:.1f}s: one voice cannot be two people, so the clustering merged them"
            ), start=binding.start, end=binding.end))
            continue
        inside = sum(
            scene.speech_in(b.start, b.end).get(binding.cluster, 0.0)
            for b, _ in results if b.name == binding.name and b.cluster == binding.cluster
        )
        outside = scene.spoken.get(binding.cluster, 0.0) - inside
        if outside > max(OUTSIDE_MAX_S, OUTSIDE_MAX_FRACTION * inside):
            checked.append(Binding(refusal=(
                f"{span}: {binding.cluster} answers {binding.name} but also speaks {outside:.0f}s outside "
                f"{binding.name}'s segments (against {inside:.0f}s inside), where nobody introduced it: "
                "it may be two people merged"
            ), start=binding.start, end=binding.end))
            continue
        checked.append(binding)
    return _one_voice_per_name(checked)


def _one_voice_per_name(found: list[Binding]) -> list[Binding]:
    """A name bound to two voices in one episode is wrong at least once, and nothing
    shows which: every binding of that name is refused."""
    voices: dict[str, set[str]] = defaultdict(set)
    for binding in found:
        if binding.name:
            voices[binding.name].add(binding.cluster)
    out: list[Binding] = []
    for binding in found:
        if binding.name and len(voices[binding.name]) > 1:
            out.append(Binding(refusal=(
                f"segment {binding.start:.0f}-{binding.end:.0f}s: {binding.name} is bound to more than one voice in "
                f"this episode ({', '.join(sorted(voices[binding.name]))}): one name is one voice, so none is kept"
            ), start=binding.start, end=binding.end))
        else:
            out.append(binding)
    return out


def _mark_farewells(scene: _Scene, groups: Sequence[_Group]) -> None:
    """"Hakeem Jeffries, thank you for joining us", said after he has answered, is a
    goodbye. It may close his segment; it never opens one for whoever speaks next."""
    for number, group in enumerate(groups):
        for event in group.events:
            # A greeting, or a mention in passing, of someone already answered.
            if not event.key or not (event.kind == "aside" or (event.kind == "guest" and not event.guest_phrase)):
                continue
            said_at = scene.words[event.first_word].start
            for earlier in groups[:number]:
                if earlier.reply is not None and earlier.reply.start < said_at and event.key in earlier.people():
                    event.farewell = True
                    break


# --- a voice stating its own name ---------------------------------------------

_SELF_CLAIMS = (("i", "m"), ("i", "am"), ("this", "is"), ("je", "suis"))
# "welcome to This Is Gavin Newsom" says the show's name, not the speaker's.
_NOT_A_SELF_CLAIM_AFTER = frozenset("to on of from for with at in about called listening".split())
# "I'm a relatively sleepless Nate Silver." "I'm a friend of Nate Silver" is not.
_MODIFIER_OPENERS = frozenset(("a", "an", "the"))
_MODIFIER_BREAKS = frozenset("of with like to for from about and or but not".split())
_MAX_MODIFIER_WORDS = 3


def _after_honorifics(tokens: Sequence[_Token], at: int) -> int:
    while at < len(tokens) and tokens[at].fold in _TITLES:
        at += 1
    return at


def _claimed_end(tokens: Sequence[_Token], at: int, key: Sequence[str]) -> int | None:
    """Where `key` finishes if the phrase ending just before `at` claims that name."""
    folded = [t.fold for t in tokens]
    start = _after_honorifics(tokens, at)
    if tuple(folded[start:start + len(key)]) == tuple(key):
        end = start + len(key)
    elif at < len(tokens) and folded[at] in _MODIFIER_OPENERS:
        # Only with the name ending the sentence, or "a big Nate Silver fan" would count.
        for start in range(at + 1, min(at + 2 + _MAX_MODIFIER_WORDS, len(tokens))):
            if tuple(folded[start:start + len(key)]) == tuple(key):
                end = start + len(key)
                if not tokens[end - 1].stop:
                    return None
                break
            if folded[start] in _MODIFIER_BREAKS or tokens[start].capital or tokens[start].stop:
                return None
        else:
            return None
    else:
        return None
    # "this is Nate Silver's podcast" is about him, and is not him.
    if _possessive(tokens, end):
        return None
    return end


def _single_voice(
    words: Sequence[TWord], turns: Sequence[Turn], first_word: int, last_word: int
) -> str | None:
    """The one voice that said all of these words, or None."""
    voices = set()
    for word in words[first_word:last_word + 1]:
        turn = turn_containing(turns, (word.start + word.end) / 2)
        if turn is None:
            return None
        voices.add(turn.speaker)
    return voices.pop() if len(voices) == 1 else None


def _other_name_claimed(
    tokens: Sequence[_Token], at: int, key: Sequence[str], show: Sequence[str]
) -> str:
    """A different full name straight after a self-claim, as in "this is Mike Murphy"."""
    start = _after_honorifics(tokens, at)
    end = start
    while end < len(tokens) and end - start < 4 and _is_name_part(tokens, end):
        end += 1
        if tokens[end - 1].stop:
            break
    folded = tuple(t.fold for t in tokens[start:end])
    if len(folded) < 2 or folded == tuple(key) or _sublist_at(show, folded) >= 0:
        return ""
    return " ".join(t.text for t in tokens[start:end])


# --- a show's own host, introduced by a co-host -------------------------------

# "Welcome back, Senator Ted Cruz" or "joined by Senator Ted Cruz": the principal is
# addressed by somebody else, and the voice that answers is theirs. "Welcome, it is
# Verdict with Senator Ted Cruz" is the show's own name and addresses nobody.
_COHOST_LEADS = frozenset(("with", "welcome", "by"))
# Bare titles that can stand for a principal, and the verified office each must
# fit. George, 10 Nov 2026: a bare "Senator" or "Mr. President" names nobody,
# except on a feed whose principal verifiably holds that office. Every co-host
# address, by title or by name, then needs the answering voice to hold most of the
# episode by the official margins (OFFICIAL_MIN_SHARE, OFFICIAL_MIN_RATIO), because
# a guest of the same rank answers to the same title and a long interview can make
# the guest the main voice.
_TITLE_OFFICES = {
    "senator": r"\bsenator\b", "sen": r"\bsenator\b",
    "president": r"^president\b",
    "governor": r"\bgovernor\b", "gov": r"\bgovernor\b",
    "mayor": r"\bmayor\b",
    "secretary": r"\bsecretary\b",
    "ambassador": r"\bambassador\b",
    "chancellor": r"\bchancellor\b",
    "speaker": r"\bspeaker\b",
    "leader": r"\bleader\b",
    "congressman": r"\b(?:representative|congress)", "congresswoman": r"\b(?:representative|congress)",
}


def _verified_office(principal: str, roster: Sequence[dict]) -> str:
    key = _name_key(principal)
    for person in roster or []:
        if not person.get("verified") or person.get("byline") is False:
            continue
        if any(known and _name_key(known) == key for known in [person.get("name", ""), *(person.get("aliases") or [])]):
            return person.get("office") or ""
    return ""


def _titles_for(office: str) -> frozenset:
    """The bare titles that fit a verified office."""
    if not office:
        return frozenset()
    folded = _fold(office)
    return frozenset(title for title, fits in _TITLE_OFFICES.items() if re.search(fits, folded))


def _show_names(ep: Episode, feed: dict) -> list[tuple[str, ...]]:
    return [key for key in {_name_key(ep.show or ""), _name_key(feed.get("show") or "")} if key]


def _in_show_name(tokens: Sequence[_Token], lead: int, i: int, n: int, shows: Sequence[tuple[str, ...]]) -> bool:
    """The principal's name read as part of the show's own name.

    "Welcome, it is Verdict with Senator Ted Cruz" is the show, read the same way
    whether or not the senator is in the room. A misheard "Vertic" changes nothing:
    the word joining the show to the name is enough.
    """
    key = tuple(t.fold for t in tokens[i:i + n])
    before = tokens[lead - 1].fold if lead > 0 else ""
    after = tokens[i + n].fold if i + n < len(tokens) else ""
    for show in shows:
        at = _sublist_at(show, key)
        if at < 0:
            continue
        if (at > 0 and show[at - 1] == before) or (at + n < len(show) and show[at + n] == after):
            return True
    return False


# "Ted Cruz, thank you", "Senator Ted Cruz, good to have you with us", "Ted Cruz joins us".
_COHOST_GREETINGS = [pattern for pattern, _ in _BACKWARD if pattern != ("is", "here")]

# Words in the title or description that announce a guest on a host's own show:
# "Senator Ted Cruz and Ben Ferguson welcome Sir Jacob Rees-Mogg", "sit down with
# Senator Eric Schmidt", "One-on-One".
_GUEST_MARKERS = [
    (frozenset(("welcome", "welcomes", "welcoming")),),
    (frozenset(("sit", "sits", "sat", "sitting")), "down", "with"),
    ("joined", "by"),
    (frozenset(("joins", "join")),),
    (frozenset(("interview", "interviews", "conversation", "conversations", "chat", "chats", "talk", "talks",
                "speak", "speaks", "speaking", "talking")), "with"),
    ("featuring",),
]
_GUEST_WORDS = frozenset("guest guests invite invitee invites invitees".split())
_ONE_ON_ONE = ("one", "on", "one")


def _announced_guest(sources: _Sources, principal: tuple[str, ...], roster: Sequence[dict]) -> str:
    """Where the title or description says someone other than the principal is on, or ""."""
    for where, text in sources.texts:
        tokens = _intro_tokens([TWord(part, 0.0, 0.0) for part in text.split()])
        folded = [t.fold for t in tokens]
        for i, fold in enumerate(folded):
            if fold in _GUEST_WORDS:
                return f'the {where} speaks of a guest ("{tokens[i].text}")'
            if tuple(folded[i:i + 3]) == _ONE_ON_ONE:
                return f'the {where} announces a one-on-one'
            for marker in _GUEST_MARKERS:
                end = _match(tokens, i, marker)
                if end < 0:
                    continue
                for first, last in _person_runs(tokens, end, min(len(tokens), end + 6), sources, roster):
                    run = tuple(t.fold for t in tokens[first:last])
                    if _sublist_at(run, principal) >= 0 or _sublist_at(principal, run) >= 0:
                        continue
                    said = " ".join(t.text for t in tokens[i:last])
                    return f'the {where} announces someone else ("{said}")'
    return ""


def _bind_cohost_introduced(
    ep: Episode, words: Sequence[TWord], turns: Sequence[Turn], feed: dict, roster: Sequence[dict],
    principal: str, key: tuple[str, ...],
) -> Binding:
    """The principal addressed by another voice in the cold open, and the voice that answers.

    The show's own name read aloud ("it is Verdict with Senator Ted Cruz") addresses
    nobody: it is said the same way with the principal away and a guest in the chair.
    What counts is the name said to someone, led by "welcome"/"by"/"with" outside the
    show name or followed by a greeting, or a bare title fitting the principal's
    verified office said as a vocative. Then the voice that answers must be the
    episode's main voice by the official margins, no guest may be introduced or
    announced, and the voice that did the introducing must never answer to the name.
    """
    scene = _Scene(ep, words, turns, feed, roster)
    tokens = _intro_tokens(scene.words, SELF_INTRO_SECONDS)
    folded = [t.fold for t in tokens]
    shows = _show_names(ep, feed)

    announced = _announced_guest(scene.sources, key, roster)
    if announced:
        return Binding(refusal=f"another voice cannot be shown to address {principal}: {announced}")
    events, _ = _find_events(tokens, scene.sources, roster, scene.words, scene.voices)
    others = [
        e for e in events
        if e.kind in ("guest", "unknown", "aside", "panel") and e.key != key and (e.guest_phrase or e.key or e.cue)
    ]
    if others:
        first = others[0]
        return Binding(refusal=(
            f"another voice cannot be shown to address {principal}: someone else is introduced in the cold open "
            f'at {scene.words[first.first_word].start:.1f}s ("{scene.said(first.first_word, first.last_word)}")'
        ))
    guest_word = next((t for t in tokens if t.fold in _GUEST_WORDS), None)
    if guest_word is not None:
        return Binding(refusal=(
            f"another voice cannot be shown to address {principal}: a guest is spoken of in the cold open at "
            f'{scene.words[guest_word.word].start:.1f}s ("{guest_word.text}")'
        ))

    found: list[tuple[str, int, int, str]] = []    # (introducer, first word, last word, how)
    in_show = 0
    n = len(key)
    for i in range(len(tokens) - n + 1):
        if tuple(folded[i:i + n]) != key or _possessive(tokens, i + n):
            continue
        lead = i
        while lead > 0 and (folded[lead - 1] in _TITLES or folded[lead - 1] in _TITLE_TAILS):
            lead -= 1
        if _in_show_name(tokens, lead, i, n, shows):
            in_show += 1
            continue
        greeted_after = any(_match(tokens, i + n, pattern) > 0 for pattern in _COHOST_GREETINGS)
        if not (lead > 0 and folded[lead - 1] in _COHOST_LEADS and not tokens[lead - 1].full_stop) and not greeted_after:
            continue
        first = tokens[lead - 1].word if lead > 0 and folded[lead - 1] in _COHOST_LEADS else tokens[lead].word
        voice = _single_voice(scene.words, scene.turns, first, tokens[i + n - 1].word)
        if voice:
            found.append((voice, first, tokens[i + n - 1].word, "name"))
    titles = _titles_for(_verified_office(principal, roster))
    for i, token in enumerate(tokens):
        if titles and token.fold in titles and token.capital and token.stop and not token.full_stop:
            voice = _single_voice(scene.words, scene.turns, token.word, token.word)
            if voice:
                found.append((voice, token.word, token.word, "title"))
    if not found:
        office = f" or by a title fitting {principal}'s verified office" if titles else ""
        show = " (the show's own name read aloud is not an introduction)" if in_show else ""
        return Binding(refusal=(
            f"nor does another voice address {principal} by name{office} in the first "
            f"{SELF_INTRO_SECONDS:.0f}s{show}"
        ))

    answers: dict[str, tuple[str, int, int, str, Turn, list[TWord]]] = {}
    last_problem = ""
    introducers = {introducer for introducer, *_ in found}
    for introducer, first, last, how in found:
        if scene.shares.get(introducer, 0.0) < INTRODUCER_MIN_SHARE:
            last_problem = f"{principal} was named by {introducer}, a voice-over with {scene.shares.get(introducer, 0.0):.0%} of speech"
            continue
        after = scene.words[last].end
        reply, reply_words, courtesy, hosts = _reply(scene, after, after + REPLY_HORIZON_S, {introducer}, set(key))
        if reply is None:
            last_problem = f"{principal} was named by {introducer} but no other voice gave a substantial reply"
            continue
        cluster = reply.speaker
        if cluster in introducers:
            return Binding(refusal=(
                f"{cluster} addresses {principal} at one point and answers to the name at another "
                f"({reply.start:.1f}s): the voice that introduces the principal cannot be the principal"
            ))
        stray = [t for t in courtesy if t.speaker != cluster and scene.spoken.get(t.speaker, 0.0) >= COURTESY_VOICE_S]
        if stray:
            last_problem = f"{stray[0].speaker} answered the greeting but {cluster} gave the first answer"
            continue
        answers.setdefault(cluster, (introducer, first, last, how, reply, reply_words))
    if not answers:
        return Binding(refusal=f"a co-host introduction proves nothing: {last_problem}")
    if len(answers) > 1:
        return Binding(refusal=(
            f"{principal} was addressed more than once and different voices answered: {', '.join(sorted(answers))}"
        ))
    cluster, (introducer, first, last, how, reply, reply_words) = next(iter(answers.items()))
    ranked = sorted(scene.shares.items(), key=lambda kv: (-kv[1], kv[0]))
    share = scene.shares.get(cluster, 0.0)
    top = ranked[0][0] if ranked else ""
    runner_up = next((v for s, v in ranked if s != cluster), 0.0)
    if cluster != top or share < OFFICIAL_MIN_SHARE:
        return Binding(refusal=(
            f"{introducer} addressed {principal} and {cluster} answered, but {cluster} holds {share:.0%} of speech "
            f"and the main voice is {top}: a show's own host must be its main voice, with at least "
            f"{OFFICIAL_MIN_SHARE:.0%}"
        ))
    if runner_up > 0 and share / runner_up < OFFICIAL_MIN_RATIO:
        return Binding(refusal=(
            f"{introducer} addressed {principal} and {cluster} answered, but {cluster} holds {share:.0%} against "
            f"{runner_up:.0%} for the next voice, {share / runner_up:.1f}x where {OFFICIAL_MIN_RATIO}x is needed: "
            "a guest interviewed at length can hold that much"
        ))
    said = scene.said(first, last)
    opening = " ".join(w.text.strip() for w in reply_words[:12])
    named = (
        f'by a bare title fitting {principal}\'s verified office ("{_verified_office(principal, roster)}")'
        if how == "title" else "by name"
    )
    margin = f", {share / runner_up:.1f}x the next voice" if runner_up > 0 else ", the only other voice silent"
    return Binding(
        name=_roster_name(key, roster) or principal,
        cluster=cluster,
        anchor="host_introduction",
        share=round(share, 4),
        evidence=(
            f'{introducer} at {scene.words[first].start:.1f}s addresses the show\'s principal {named}: "{said}"; '
            f"feed {feed.get('id', '?')} names {principal} as its principal; first reply by {cluster} at "
            f'{reply.start:.1f}s: "{opening}"; {cluster} is the main voice with {share:.0%} of speech{margin}'
        ),
    )


def _bind_self_introduced(
    ep: Episode, words: Sequence[TWord], turns: Sequence[Turn], feed: dict, roster: Sequence[dict]
) -> Binding:
    principal = (feed.get("principal") or "").strip()
    if not principal:
        return Binding(refusal=f"feed {feed.get('id', '?')} is anchored as self_introduction but names no principal")
    ordered_turns = _sorted(turns)
    if not ordered_turns:
        return Binding(refusal="no speaker turns, so no voice to bind a self-introduction to")
    key = _name_key(principal)
    if _is_host(key, roster):
        return Binding(refusal=f"{principal} is a roster host, and hosts are never bylined")

    ordered_words = sorted(words, key=lambda w: w.start)
    tokens = _intro_tokens(ordered_words, SELF_INTRO_SECONDS)
    folded = [t.fold for t in tokens]
    show = _Sources(ep, feed).show
    claims: list[tuple[str, int, int]] = []
    other_names: dict[str, set[str]] = defaultdict(set)
    mixed = False
    for i in range(len(tokens)):
        phrase = next((p for p in _SELF_CLAIMS if tuple(folded[i:i + len(p)]) == p), None)
        if phrase is None or (phrase == ("this", "is") and i and folded[i - 1] in _NOT_A_SELF_CLAIM_AFTER):
            continue
        at = i + len(phrase)
        end = _claimed_end(tokens, at, key)
        if end is None:
            other = _other_name_claimed(tokens, at, key, show)
            voice = _single_voice(ordered_words, ordered_turns, tokens[i].word, tokens[at].word) if other else None
            if other and voice:
                other_names[voice].add(other)
            continue
        voice = _single_voice(ordered_words, ordered_turns, tokens[i].word, tokens[end - 1].word)
        if voice is None:
            mixed = True
            continue
        claims.append((voice, tokens[i].word, tokens[end - 1].word))

    if not claims:
        reason = "the words were split across voices" if mixed else f"no voice says so in the first {SELF_INTRO_SECONDS:.0f}s"
        if mixed:
            return Binding(refusal=f"no voice can be shown stating the name {principal}: {reason}")
        cohost = _bind_cohost_introduced(ep, ordered_words, ordered_turns, feed, roster, principal, key)
        if cohost.name:
            return cohost
        return Binding(refusal=f"no voice can be shown stating the name {principal}: {reason}; {cohost.refusal}")
    voices = sorted({voice for voice, _, _ in claims})
    if len(voices) > 1:
        return Binding(refusal=f"several voices say they are {principal}: {', '.join(voices)}")
    cluster, first_word, last_word = claims[0]
    if other_names.get(cluster):
        return Binding(refusal=(
            f"{cluster} says it is {principal} and also {', '.join(sorted(other_names[cluster]))}: "
            "one voice naming two people may be introducing someone, or two voices merged"
        ))

    said = " ".join(w.text.strip() for w in ordered_words[first_word:last_word + 1])
    start, end = ordered_words[first_word].start, ordered_words[last_word].end
    if ep.audio_path:
        # Turns come from 1.5s windows and these openers change voice every second, so
        # the sentence itself is measured against each voice before it can name one.
        problem = voice_problem(ep.audio_path, ordered_words, ordered_turns, cluster, start, end, SELF_NAME_CEILING)
        if problem:
            return Binding(refusal=f'"{said}" cannot be shown to be {cluster}\'s own voice: {problem}')
    share = _shares(ordered_turns).get(cluster, 0.0)
    return Binding(
        name=_roster_name(key, roster) or principal,
        cluster=cluster,
        anchor="self_introduction",
        share=round(share, 4),
        evidence=(
            f'{cluster} at {start:.1f}s, in its own voice: "{said}"; '
            f"feed {feed.get('id', '?')} names {principal} as its principal; {cluster} holds {share:.0%} of speech"
        ),
    )


def bind_all(
    ep: Episode,
    words: list[TWord],
    turns: list[Turn],
    feed: dict,
    roster: list[dict],
) -> list[Binding]:
    """Every person this episode can be shown to contain, each with the stretch they hold.

    An introduced guest is bound for their segment only. A refused stretch is a
    Binding with its `refusal`, so every stretch the desk will not name says why.
    """
    anchor = feed.get("anchor", "")
    if anchor == "host_introduction":
        bound = _bind_segments(ep, words, turns, feed, roster)
        if any(b.name for b in bound):
            return bound
        first = _bind_first_name_greeting(ep, words, turns, roster)
        return [first] if first.name else bound
    if anchor == "official_single_speaker":
        return [_bind_official(ep, turns, feed)]
    if anchor == "official_titled":
        return [_bind_official_titled(ep, words, turns, feed, roster)]
    if anchor == "self_introduction":
        return [_bind_self_introduced(ep, words, turns, feed, roster)]
    if anchor == "voiceprint":
        return [Binding(refusal="voiceprint is reserved: no enrolment exists yet")]
    return [Binding(refusal=f"feed anchor {anchor!r} is not one this desk can prove a speaker from")]


def _bind_official_titled(ep: Episode, words: Sequence[TWord], turns: Sequence[Turn], feed: dict, roster: Sequence[dict]) -> Binding:
    """An official channel's press conference whose title names the one speaker.

    The feed's title_must_match carries a (?P<name>...) group. The name must be a
    verified roster person (never a host), and the dominant voice must hold the
    video by the official margins, so a panel or a two-person video binds nobody.
    """
    pattern = feed.get("title_must_match") or ""
    try:
        found = re.search(pattern, ep.title or "") if "(?P<name>" in pattern else None
    except re.error:
        found = None
    if not found or not (found.group("name") or "").strip():
        return Binding(refusal=f"feed {feed.get('id', '?')}: the title names nobody this feed's pattern can read")
    titled = " ".join(found.group("name").split())
    # A channel that titles its pressers with a surname alone ("ALONSO") names the full name per feed, so the
    # surname never becomes a roster alias that could flag someone else on another card.
    by_title = {_name_key(k): v for k, v in (feed.get("title_names") or {}).items()}
    titled = by_title.get(_name_key(titled), titled)
    key = _name_key(titled)
    person = next(
        (p for p in roster or [] if any(known and _name_key(known) == key for known in [p.get("name", ""), *(p.get("aliases") or [])])),
        None,
    )
    if person is None or not person.get("verified"):
        return Binding(refusal=f"titled speaker {titled!r} is not a verified roster person")
    if person.get("byline") is False:
        return Binding(refusal=f"titled speaker {titled!r} is a host and never bylined")
    shares = _shares(turns)
    if not shares:
        return Binding(refusal="no speaker turns, so no dominant voice to bind")
    ranked = sorted(shares.items(), key=lambda kv: (-kv[1], kv[0]))
    top, top_share = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    if top_share < OFFICIAL_MIN_SHARE or (runner_up and top_share / runner_up < OFFICIAL_MIN_RATIO):
        return Binding(refusal=(
            f"titled speaker {titled!r}: the main voice holds {top_share:.0%} against {runner_up:.0%}, "
            f"short of the official margins"
        ))
    return Binding(
        name=person["name"],
        cluster=top,
        anchor="official_titled",
        share=round(top_share, 4),
        evidence=(
            f"official channel {ep.show}: the title names {titled} ({person['name']}, verified); "
            f"{top} holds {top_share:.0%} of speech across {len(ranked)} voice(s), next {runner_up:.0%}"
        ),
    )


_FIRST_NAME_GREETING = re.compile(
    r"^(?P<name>[A-Z][a-z]{2,})\s*,\s*(?:thank you for (?:joining|being|coming|doing)|thanks for (?:joining|being|coming)"
    r"|welcome(?: to| back)?\b|great to have you|good to have you|it's great to have you)"
)
FIRST_NAME_SECONDS = 120.0


def _bind_first_name_greeting(ep: Episode, words: Sequence[TWord], turns: Sequence[Turn], roster: Sequence[dict]) -> Binding:
    """A one-on-one interview whose host greets the guest by first name only.

    "Strauss, thank you for joining me today" names Strauss Zelnick only when the
    title or description names exactly one VERIFIED roster person called Strauss,
    the greeting opens a sentence in the first two minutes, the greeter is not the
    answering voice, and the answering voice holds the episode by the official
    margins. Any doubt refuses, and the segment binder's own refusal stands.
    """
    described = _fold(f"{ep.title} {ep.description}")
    people = [
        p for p in roster or []
        if p.get("verified") and p.get("byline") is not False and p.get("name")
        and len(p["name"].split()) >= 2 and _fold(p["name"]) in described
    ]
    if not people:
        return Binding(refusal="first-name greeting: no verified person is named in the title or description")
    sentences = []
    current: list[TWord] = []
    for w in words:
        if w.start > FIRST_NAME_SECONDS:
            break
        current.append(w)
        if w.text.rstrip().endswith((".", "?", "!")):
            sentences.append(current)
            current = []
    if current:
        sentences.append(current)
    for sentence in sentences:
        text = " ".join(w.text.strip() for w in sentence)
        match = _FIRST_NAME_GREETING.match(text)
        if not match:
            continue
        given = match.group("name").lower()
        named = [p for p in people if _fold(p["name"]).split()[0] == given]
        if len(named) != 1:
            return Binding(refusal=f"first-name greeting {match.group('name')!r}: {len(named)} verified people in the description have that first name")
        held = turn_containing(turns, (sentence[0].start + sentence[-1].end) / 2)
        greeter = held.speaker if held else None
        if greeter is None:
            return Binding(refusal="first-name greeting: no voice holds the greeting")
        shares = _shares(turns)
        ranked = sorted(shares.items(), key=lambda kv: (-kv[1], kv[0]))
        if not ranked:
            return Binding(refusal="first-name greeting: no speaker turns")
        top, top_share = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
        if top == greeter:
            return Binding(refusal="first-name greeting: the voice that greets is the main voice")
        after = [t for t in sorted(turns, key=lambda t: t.start) if t.start >= sentence[-1].end - 0.5 and t.speaker != greeter]
        if not after or after[0].speaker != top:
            return Binding(refusal="first-name greeting: the main voice is not the one that answers the greeting")
        if top_share < OFFICIAL_MIN_SHARE or (runner_up and top_share / runner_up < OFFICIAL_MIN_RATIO):
            return Binding(refusal=f"first-name greeting: the answering voice holds {top_share:.0%}, short of the official margins")
        name = named[0]["name"]
        return Binding(
            name=name,
            cluster=top,
            anchor="host_introduction",
            share=round(top_share, 4),
            evidence=(
                f"{greeter} at {sentence[0].start:.1f}s: \"{text[:80]}\"; {name} is the only verified person "
                f"called {match.group('name')} named in the title or description; {top} answers and holds "
                f"{top_share:.0%} of speech, next {runner_up:.0%}"
            ),
        )
    return Binding(refusal="first-name greeting: none in the first two minutes")


def bind(
    ep: Episode,
    words: list[TWord],
    turns: list[Turn],
    feed: dict,
    roster: list[dict],
) -> Binding:
    """The first person `bind_all` can name, or every reason it could not, in one refusal."""
    found = bind_all(ep, words, turns, feed, roster)
    bound = next((b for b in found if b.name and not b.refusal), None)
    if bound is not None:
        return bound
    return Binding(refusal="; ".join(dict.fromkeys(b.refusal for b in found if b.refusal)) or "nobody is bound")
