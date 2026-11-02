"""Is the face on this card the person the caption named?

Riot's caption is what puts a photo on a card, and a caption names whoever the photo is ABOUT. It does
not promise that the person is the only one in frame, or even that they are the one the crop landed
on. Everything else in hermes_images asks a different question: `captions` asks whether the words name
this person, `faces` asks whether one face is clearly the main one. Neither has ever asked whether that
main face is the right man.

28 October 2026. George, on a deck of twenty-two cards: "sliggy images being replaced by leo faria".
Two of the sixteen photographs filed under Sliggy were not him — an interview two-shot, and a smiling
man who had gone out on four separate cards. Measured against his three Liquipedia portraits the two
wrong ones score 0.262 and 0.296, while all fourteen real ones score 0.457 to 0.816. There is a clear
gap to put a line through, and nothing in the pipeline was looking.

The recogniser is SFace (opencv_zoo, MIT, face_recognition_sface_2021dec.onnx), the model that pairs
with the YuNet detector the desk already runs. OpenCV's own same-person threshold for it is 0.363;
this holds a little above that, because publishing the wrong person's face under a quote is worse than
publishing one fewer card.

THE REFERENCE IS THE WHOLE GAME.
A reference set that is itself unverified proves nothing, and checking a Liquipedia photo against
Liquipedia photos is circular. So references come from the person's own wiki portraits, which are
posed studio or stage shots of one named person, and a handle with none gets no opinion rather than a
guess: `verdict()` returns None and the caller keeps whatever it would have done before.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Above OpenCV's 0.363 same-person line. The Sliggy measurement leaves a gap of 0.16 either side of
# this, so it is not a knife edge: raise it and real photos start to fall out.
ACCEPT = 0.40
MODEL_ENV = "VQD_FACE_MODEL"
DEFAULT_MODEL = Path.home() / "vqd-data" / "models" / "sface.onnx"
YUNET = Path(__file__).parent / "assets" / "face_detection_yunet_2023mar.onnx"

_cv2 = None
_recogniser = None
_missing_reported = False


def _load():
    """OpenCV and the model, or None. A missing model must never drop a card."""
    global _cv2, _recogniser, _missing_reported
    if _recogniser is not None:
        return _cv2, _recogniser
    try:
        import cv2  # noqa: PLC0415 - optional, like faces.py
    except ImportError:
        return None, None
    model = Path(os.environ.get(MODEL_ENV) or DEFAULT_MODEL)
    if not model.is_file() or not YUNET.is_file():
        if not _missing_reported:
            _missing_reported = True
        return None, None
    try:
        _recogniser = cv2.FaceRecognizerSF.create(str(model), "")
    except cv2.error:
        return None, None
    _cv2 = cv2
    return _cv2, _recogniser


def available() -> bool:
    return _load()[1] is not None


@dataclass
class Verdict:
    same: bool
    score: float
    faces: int

    def __repr__(self) -> str:
        return f"<Verdict {'same' if self.same else 'DIFFERENT'} {self.score:+.3f} faces={self.faces}>"


def _faces(cv2, path: Path):
    image = cv2.imread(str(path))
    if image is None:
        return None, []
    height, width = image.shape[:2]
    # The same 1024px working frame faces.py uses, so a detection here means a detection there.
    scale = 1024 / max(height, width) if max(height, width) > 1024 else 1.0
    small = cv2.resize(image, (int(width * scale), int(height * scale))) if scale != 1.0 else image
    detector = cv2.FaceDetectorYN.create(
        str(YUNET), "", (small.shape[1], small.shape[0]), 0.7, 0.3, 5000)
    detector.setInputSize((small.shape[1], small.shape[0]))
    _, found = detector.detect(small)
    return small, list(found if found is not None else [])


def _features(cv2, rec, path: Path) -> list:
    image, found = _faces(cv2, path)
    if image is None or not found:
        return []
    out = []
    for face in found:
        try:
            out.append(rec.feature(rec.alignCrop(image, face)))
        except cv2.error:
            continue
    return out


def reference(paths: list[Path] | list[str]) -> list:
    """Feature vectors for the portraits that define who this person is.

    One face per reference: the biggest, because a portrait's subject is the big face in it. More
    references cover more angles, and a candidate is judged against the best of them.
    """
    cv2, rec = _load()
    if rec is None:
        return []
    out = []
    for path in paths:
        image, found = _faces(cv2, Path(path))
        if image is None or not found:
            continue
        biggest = max(found, key=lambda f: f[2] * f[3])
        try:
            out.append(rec.feature(rec.alignCrop(image, biggest)))
        except cv2.error:
            continue
    return out


def verdict(path: Path | str, references: list) -> Verdict | None:
    """Whether any face in this frame is the referenced person.

    None means "not looked at" — no model, no references, or no face found — and callers must treat
    that as the old behaviour rather than as a refusal. ANY face matching is enough on purpose: a
    photo of the right person standing beside someone else is the crop's problem, which `faces.py`
    already rules on, not a question of identity.
    """
    cv2, rec = _load()
    if rec is None or not references:
        return None
    feats = _features(cv2, rec, Path(path))
    if not feats:
        return None
    best = max(
        float(rec.match(ref, feat, cv2.FaceRecognizerSF_FR_COSINE))
        for feat in feats for ref in references
    )
    return Verdict(same=best >= ACCEPT, score=best, faces=len(feats))
