"""Stills of the speaker from the episode's own video, for when Commons runs out.

The rule for a quote card is a sharp, closed-mouth frame. A still is taken only
from a stretch the diarizer gave to the bound speaker, and only from a shot of
one face whose mouth is moving across the shot: a cutaway to a listener holds a
single face too, but its mouth stays still. The closed-mouth moment is then the
pause between that person's own phrases.

There is no face recognition here. A still earns its place from the voice
binding, one face on screen and that face talking, so every still carries a note
asking the human to confirm who it is.

A podcast's programme is often on YouTube too. It is only used when the title
holds the surname and the date and length agree, and even then the two files are
never assumed to line up, because inserted ads move everything after them. Each
window is placed by matching the loudness pattern of the podcast audio around it
against the video's own audio, and a window with no clear match is dropped.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Sequence

import numpy as np
from PIL import Image

_REPO = Path(__file__).resolve().parent.parent
for _path in (str(_REPO), str(_REPO / "worker")):
    if _path not in sys.path:
        sys.path.append(_path)

from hermes_images import faces  # noqa: E402
from hermes_images.crop import EYE_LINE, TARGET_H, TARGET_W, crop_to_card  # noqa: E402

from politics import photos  # noqa: E402
from politics.models import DATA  # noqa: E402

log = logging.getLogger("politics.frames")

CARD_W, CARD_H = 1000, 1400
SAMPLE_FPS = 5                   # at 2 the moment the lips meet was usually missed
MIN_CROP_H = 860                 # of a 1080p frame: 1.6x upscale to the card, no worse
TIGHT_FACE_SHARE = 0.30          # as in photos.py
WINDOW_SECONDS = 30              # of each long turn to look at
MAX_WINDOWS = 24                 # turns to look at, longest first: a card needs two stills,
                                 # and only about one talking shot in four has a closed moment
MIN_TURN_SECONDS = 12
MIN_SHOT_FRAMES = 3 * SAMPLE_FPS  # three seconds
MAX_FACE_JUMP = 0.25             # of the face's width, between neighbouring frames
MAX_FACE_RESIZE = 1.25           # a face this much bigger or smaller than the last is a camera cut
MIN_FACE_WIDTH = 90              # pixels in a 1080p frame; smaller upscales to mush
TALKING_SPREAD = 2.0             # how far a mouth's contrast has to swing to be speech
CLOSED_RATIO = 0.85              # of this person's own mid-speech mouth contrast, to count as closed
MIN_APART_SECONDS = 20
SAME_PHOTO_BITS = 8
VIDEO_HEIGHT = 1080
STILL_NOTE = (
    "Photo is a still from the episode's own video, taken while this speaker's voice "
    "was talking and one face was on screen. No face matching ran: confirm it is them."
)
STILL_POOL = 8                   # how many to find and keep per window set
RAILS = 3                        # bump when a rail changes, so saved stills are chosen again
_YOUTUBE = re.compile(r"(?:v=|youtu\.be/)([\w-]{11})")

YTDLP = ("uvx", "--quiet", "--from", "yt-dlp[default]", "yt-dlp", "--js-runtimes", "deno")
SEARCH_RESULTS = 5
SEARCH_TIMEOUT = 180
AUDIO_TIMEOUT = 900
MAX_UPLOAD_DAYS = 3              # between the feed's date and the upload's
MAX_LENGTH_GAP = 0.10            # share of the audio's length the upload may differ by
LOOKUP_DAYS = 14                 # a found upload stays found
MISS_DAYS = 1                    # an upload not found yet may be posted tomorrow
DAY_SECONDS = 86_400

PCM_RATE = 8_000
ENVELOPE_RATE = 20               # loudness readings per second
PIECE_SECONDS = 90               # of podcast audio around each window
MIN_PIECE_SECONDS = 60
MIN_PEAK = 0.45                  # normalised correlation the match must reach
MIN_LEAD = 0.15                  # and how far clear of every other position
PEAK_GUARD_SECONDS = 2.0         # around the peak, where a high value is the same match


def youtube_id(url: str) -> str:
    found = _YOUTUBE.search(url or "")
    return found.group(1) if found else ""


def _env() -> dict[str, str]:
    """The environment for a child process, with no key in it."""
    return {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}


# ---- finding the programme on YouTube ----------------------------------------

def _search(query: str) -> list[dict]:
    """YouTube's first results for a query. An empty list is "found nothing" or "could not ask"."""
    argv = [*YTDLP, "--skip-download", "--dump-json", "--no-warnings", "--", f"ytsearch{SEARCH_RESULTS}:{query}"]
    try:
        # A single unavailable result makes yt-dlp exit non-zero; the others are still on stdout.
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=SEARCH_TIMEOUT, env=_env(), check=False)
    except (subprocess.SubprocessError, OSError) as exc:
        log.warning("youtube search failed (%s)", type(exc).__name__)
        return []
    rows = []
    for line in done.stdout.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        rows.append({key: row.get(key) for key in ("id", "title", "upload_date", "duration")})
    return rows


def match_video(rows: Sequence[dict], surname: str, published: str, seconds: float) -> str:
    """The result that is this programme, or "". The closest in length wins."""
    try:
        day = datetime.fromisoformat(published).date()
    except (TypeError, ValueError):
        return ""
    if not surname or not seconds or seconds <= 0:
        return ""
    best: tuple[float, str] | None = None
    for row in rows:
        if not photos._contains(row.get("title") or "", surname):
            continue
        try:
            uploaded = datetime.strptime(str(row.get("upload_date")), "%Y%m%d").date()
            length = float(row.get("duration"))
        except (TypeError, ValueError):
            continue
        gap = abs(length - seconds) / seconds
        if abs((uploaded - day).days) > MAX_UPLOAD_DAYS or gap > MAX_LENGTH_GAP:
            continue
        if best is None or gap < best[0]:
            best = (gap, str(row.get("id")))
    return best[1] if best else ""


def _lookup_path(episode_id: str) -> Path:
    return DATA / "photos" / "_stills" / "_lookup" / f"{episode_id}.json"


def video_for(ep, name: str) -> str:
    """The YouTube upload of an RSS episode, or "" when no upload clears the checks. Cached."""
    path = _lookup_path(ep.id)
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        days = LOOKUP_DAYS if cached.get("video") else MISS_DAYS
        if time.time() - float(cached.get("at", 0)) < days * DAY_SECONDS:
            return str(cached.get("video") or "")
    except (OSError, ValueError):
        pass
    surname = photos.surname_of(name)
    show = re.sub(r"\s*\([^)]*\)", "", ep.show or "").strip()
    video = ""
    for query in (ep.title, f"{show} {name}"):
        video = match_video(_search(query), surname, ep.published, ep.seconds)
        if video:
            break
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"video": video, "at": time.time(), "episode": ep.id}), encoding="utf-8")
    log.info("%s: youtube upload %s", ep.id, video or "not found")
    return video


def _video_audio(video: str) -> Path | None:
    """The upload's own audio, fetched once and kept."""
    home = DATA / "photos" / "_stills" / video
    home.mkdir(parents=True, exist_ok=True)
    def kept():
        return [f for f in sorted(home.glob("audio.*")) if f.suffix not in {".part", ".ytdl", ".temp"}]
    if not kept():
        argv = [*YTDLP, "-f", "bestaudio/best", "--no-playlist", "--no-progress",
                "-o", str(home / "audio.%(ext)s"), "--", f"https://www.youtube.com/watch?v={video}"]
        try:
            subprocess.run(argv, check=True, capture_output=True, timeout=AUDIO_TIMEOUT, env=_env())
        except (subprocess.SubprocessError, OSError) as exc:
            log.warning("%s: audio would not download (%s)", video, type(exc).__name__)
            return None
    found = kept()
    return found[0] if found else None


# ---- lining up a podcast with its video --------------------------------------

def _pcm(path: Path | str) -> np.ndarray:
    """The whole file as mono samples. Decoded from the start, as the transcript's times were."""
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", str(PCM_RATE),
         "-f", "s16le", "-"],
        check=True, capture_output=True, timeout=AUDIO_TIMEOUT,
    )
    return np.frombuffer(done.stdout, dtype=np.int16).astype(np.float32)


def envelope(samples: np.ndarray) -> np.ndarray:
    """Loudness over time, at ENVELOPE_RATE. A log scale keeps one shout from setting the match."""
    hop = PCM_RATE // ENVELOPE_RATE
    frames = len(samples) // hop
    if frames == 0:
        return np.zeros(0, dtype=np.float32)
    blocks = samples[: frames * hop].reshape(frames, hop)
    return np.log1p(np.sqrt(np.mean(blocks * blocks, axis=1)))


def locate(piece: np.ndarray, whole: np.ndarray) -> tuple[float, float, float] | None:
    """Where the piece fits in the whole: (seconds, its correlation, the next best elsewhere)."""
    size = len(piece)
    if size == 0 or len(whole) <= size:
        return None
    centred = piece - piece.mean()
    strength = float(np.sqrt(np.sum(centred * centred)))
    if strength <= 0:
        return None
    length = len(whole) + size
    product = np.fft.rfft(whole, length) * np.fft.rfft(centred[::-1], length)
    overlap = np.fft.irfft(product, length)[size - 1 : len(whole)]
    # Each position's own spread, so a loud stretch of video does not win by volume.
    first = np.concatenate(([0.0], np.cumsum(whole)))
    second = np.concatenate(([0.0], np.cumsum(whole * whole)))
    summed = first[size:] - first[:-size]
    squared = second[size:] - second[:-size]
    spread = np.sqrt(np.maximum(squared - summed * summed / size, 1e-9))
    scores = overlap / (strength * spread)
    best = int(np.argmax(scores))
    guard = int(PEAK_GUARD_SECONDS * ENVELOPE_RATE)
    elsewhere = np.concatenate((scores[: max(0, best - guard)], scores[best + guard + 1 :]))
    return best / ENVELOPE_RATE, float(scores[best]), float(elsewhere.max()) if elsewhere.size else -1.0


def window_offset(audio: np.ndarray, video: np.ndarray, start: float, end: float) -> float | None:
    """Seconds to add to this window's audio time to reach the video's, or None without a clear match."""
    first = int(max(0.0, (start + end) / 2 - PIECE_SECONDS / 2) * ENVELOPE_RATE)
    piece = audio[first : first + PIECE_SECONDS * ENVELOPE_RATE]
    if len(piece) < MIN_PIECE_SECONDS * ENVELOPE_RATE:
        return None
    found = locate(piece, video)
    if found is None:
        return None
    at, score, runner = found
    if score < MIN_PEAK or score - runner < MIN_LEAD:
        log.info("window at %.0fs: no clear match (peak %.2f, next %.2f)", start, score, runner)
        return None
    return at - first / ENVELOPE_RATE


def _placed_spans(
    video: str, spans: Sequence[tuple[float, float]], offset: float, audio: str | Path | None
) -> list[tuple[float, float]]:
    """The windows in the video's own time. Given podcast audio, each one is measured."""
    if not audio:
        return [(max(0.0, a + offset), b + offset) for a, b in spans]
    if not spans:
        return []
    source = _video_audio(video)
    if source is None:
        return []
    try:
        podcast, upload = envelope(_pcm(audio)), envelope(_pcm(source))
    except (subprocess.SubprocessError, OSError) as exc:
        log.warning("%s: could not decode audio to align it (%s)", video, type(exc).__name__)
        return []
    placed = []
    for start, end in spans:
        shift = window_offset(podcast, upload, start, end)
        if shift is None:
            continue
        placed.append((max(0.0, start + shift), end + shift))
    log.info("%s: %d of %d windows lined up with the audio", video, len(placed), len(spans))
    return placed


# ---- choosing frames ---------------------------------------------------------

def spans_for(turns: Sequence, cluster: str) -> list[tuple[float, float]]:
    """The speaker's longest turns, as windows, longest first."""
    own = [t for t in turns if t.speaker == cluster and t.end - t.start >= MIN_TURN_SECONDS]
    own.sort(key=lambda t: t.end - t.start, reverse=True)
    spans = []
    for turn in own[:MAX_WINDOWS]:
        middle = (turn.start + turn.end) / 2
        half = min(WINDOW_SECONDS, turn.end - turn.start) / 2
        spans.append((max(turn.start, middle - half), min(turn.end, middle + half)))
    return sorted(spans)


def _download_sections(video: str, spans: Sequence[tuple[float, float]], work: Path) -> list[tuple[Path, float]]:
    """One short video file per window, and where each one starts."""
    clips: list[tuple[Path, float]] = []
    for i, (start, end) in enumerate(spans):
        target = work / f"w{i}.mp4"
        argv = [
            "uvx", "--quiet", "--from", "yt-dlp[default]", "yt-dlp",
            "--js-runtimes", "deno", "--no-playlist", "--no-progress",
            "-f", f"bv*[height<={VIDEO_HEIGHT}][ext=mp4]/bv*[height<={VIDEO_HEIGHT}]",
            "--download-sections", f"*{start:.0f}-{end:.0f}",
            "--force-keyframes-at-cuts",
            "-o", str(target), "--", f"https://www.youtube.com/watch?v={video}",
        ]
        try:
            subprocess.run(argv, check=True, capture_output=True, timeout=240, env=_env())
        except (subprocess.SubprocessError, OSError) as exc:
            log.warning("%s: window %d would not download (%s)", video, i, type(exc).__name__)
            continue
        if target.exists() and target.stat().st_size:
            clips.append((target, start))
    return clips


def _frames_of(clip: Path, work: Path, stem: str) -> list[Path]:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(clip), "-vf", f"fps={SAMPLE_FPS}",
         "-q:v", "2", str(work / f"{stem}-%04d.jpg")],
        check=True, timeout=240,
    )
    return sorted(work.glob(f"{stem}-*.jpg"))


def read_frame(path: Path) -> dict | None:
    """One face in focus, or None. A turned head is kept and marked: it continues a shot but is never the still."""
    seen = faces.detect(path)
    if not seen or len(seen) != 1 or faces.faceless(seen):
        return None
    face = seen[0]
    if face.w < MIN_FACE_WIDTH:
        return None
    look = photos.expression(path)
    if look is None:
        return None
    return {"path": path, "face": face, "mouth": look[0], "sharp": face.sharpness, "frontal": look[1]}


def shots_of(frames: Sequence[dict | None]) -> list[list[dict]]:
    """Runs of neighbouring frames holding the same steady face."""
    shots: list[list[dict]] = []
    current: list[dict] = []
    for frame in frames:
        if frame is None:
            if current:
                shots.append(current)
            current = []
            continue
        if current:
            before, now = current[-1]["face"], frame["face"]
            jump = abs(before.centre_x - now.centre_x) / max(before.w, 1)
            resize = max(before.w, now.w) / max(min(before.w, now.w), 1)
            # A cut can land the next person's face at the same place on screen: position alone
            # merged a silent listener into the speaker's shot and lent her the speaker's mouth.
            if jump > MAX_FACE_JUMP or resize > MAX_FACE_RESIZE:
                shots.append(current)
                current = []
        current.append(frame)
    if current:
        shots.append(current)
    return [shot for shot in shots if len(shot) >= MIN_SHOT_FRAMES]


def is_talking(shot: Sequence[dict]) -> bool:
    mouths = [f["mouth"] for f in shot]
    mean = sum(mouths) / len(mouths)
    spread = (sum((m - mean) ** 2 for m in mouths) / len(mouths)) ** 0.5
    return spread >= TALKING_SPREAD


def best_of_shot(shot: Sequence[dict]) -> dict | None:
    """The calmest mouth among the sharper half of the frames facing the camera, or None."""
    facing = sorted((f for f in shot if f["frontal"]), key=lambda f: f["sharp"], reverse=True)
    if not facing:
        return None
    return min(facing[: max(1, len(facing) // 2)], key=lambda f: f["mouth"])


def make_card(frame: dict, dest: Path) -> bool:
    """A 5:7 crop around the face, up to the card's working size."""
    raw, face = frame["path"], frame["face"]
    scratch = dest.with_suffix(".src.jpg")
    try:
        with Image.open(raw) as image:
            image = image.convert("RGB")
            width, height = image.size
            crop_w = min(width, round(height * TARGET_W / TARGET_H))
            # Chest up when the shot is wide, as far as the pixels allow.
            card_h = max(MIN_CROP_H, round(face.w / TIGHT_FACE_SHARE * TARGET_H / TARGET_W))
            card_w = round(card_h * TARGET_W / TARGET_H)
            if card_w < crop_w:
                left = max(0, min(round(face.centre_x - card_w / 2), width - card_w))
                top = max(0, min(round(face.eyes_y - card_h * EYE_LINE), height - card_h))
                image.crop((left, top, left + card_w, top + card_h)).save(scratch, "JPEG", quality=95)
                face = dataclasses.replace(face, x=face.x - left, y=face.y - top, eyes_y=face.eyes_y - top)
                raw, crop_w = scratch, card_w
        if not photos.MIN_FACE_SHARE <= face.w / crop_w <= photos.MAX_FACE_SHARE:
            return False
        crop_to_card(raw, dest, face=face)
    finally:
        scratch.unlink(missing_ok=True)
    with Image.open(dest) as card:
        card.convert("RGB").resize((CARD_W, CARD_H), Image.LANCZOS).save(dest, "JPEG", quality=92, optimize=True)
    return True


def _find_stills(video: str, spans: Sequence[tuple[float, float]], home: Path, limit: int) -> list[dict]:
    """The best stills across these windows, calmest mouth first."""
    work = Path(tempfile.mkdtemp(prefix="stills."))
    try:
        picked: list[tuple[float, dict]] = []
        speaking: list[float] = []
        for i, (clip, start) in enumerate(_download_sections(video, spans, work)):
            paths = _frames_of(clip, work, f"f{i}")
            frames = [read_frame(p) for p in paths]
            for shot in shots_of(frames):
                if not is_talking(shot):
                    continue
                speaking += [f["mouth"] for f in shot]
                best = best_of_shot(shot)
                if best is None:
                    continue
                at = start + paths.index(best["path"]) / SAMPLE_FPS
                picked.append((at, best))
        # The contrast of a closed mouth varies with the face and the light, so a still is
        # judged against the same person's own mouth in the same video while they talk.
        ceiling = CLOSED_RATIO * statistics.median(speaking) if speaking else 0.0
        picked = sorted((p for p in picked if p[1]["mouth"] <= ceiling), key=lambda item: item[1]["mouth"])
        taken: list[dict] = []
        hashes: list[int] = []
        moments: list[float] = []
        for at, frame in picked:
            if len(taken) >= limit:
                break
            if any(abs(at - m) < MIN_APART_SECONDS for m in moments):
                continue
            dest = home / f"s{int(at):06d}.jpg"
            if not make_card(frame, dest):
                continue
            mark = photos._dhash(dest)
            if any(photos._hamming(mark, h) <= SAME_PHOTO_BITS for h in hashes):
                dest.unlink(missing_ok=True)
                continue
            hashes.append(mark)
            moments.append(at)
            taken.append({
                "path": str(dest), "licence": "video still", "credit": "",
                "source": f"https://www.youtube.com/watch?v={video}&t={int(at)}s", "still": True,
            })
        log.info("%s: %d steady talking shots, %d stills", video, len(picked), len(taken))
        return taken
    finally:
        shutil.rmtree(work, ignore_errors=True)


def stills_for(
    video: str,
    turns: Sequence,
    cluster: str,
    n: int = 2,
    avoid: Sequence[Path] = (),
    offset: float = 0.0,
    audio: str | Path | None = None,
) -> list[dict]:
    """Up to n stills of the bound speaker. Fewer when fewer pass; never padded.

    offset is added to the audio's times to get the video's, for a video known
    to start somewhere else. audio is the podcast file for a video that is only
    the same programme: every window is then measured against it separately, and
    a window with no clear match is left out.
    """
    if not video or not faces.available():
        return []
    spans = _placed_spans(video, spans_for(turns, cluster), offset, audio)
    if not spans:
        return []
    home = DATA / "photos" / "_stills" / video
    home.mkdir(parents=True, exist_ok=True)
    limit = max(n, STILL_POOL)
    wanted = [RAILS, cluster, [[round(a), round(b)] for a, b in spans]]
    key = hashlib.sha256(json.dumps(wanted).encode()).hexdigest()[:16]
    cache = home / f"taken-{key}.json"
    taken: list[dict] | None = None
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if int(saved.get("limit", 0)) >= limit and all(Path(t["path"]).exists() for t in saved["taken"]):
            taken = saved["taken"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if taken is None:
        taken = _find_stills(video, spans, home, limit)
        cache.write_text(json.dumps({"limit": limit, "taken": taken}, ensure_ascii=False), encoding="utf-8")
    hashes = [photos._dhash(Path(p)) for p in avoid]
    kept = [t for t in taken
            if not any(photos._hamming(photos._dhash(Path(t["path"])), h) <= SAME_PHOTO_BITS for h in hashes)]
    return kept[:n]
