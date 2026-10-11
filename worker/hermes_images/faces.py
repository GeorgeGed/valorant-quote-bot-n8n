"""How many people are actually in the frame.

Riot's caption names whoever the photo is about and stops there. The person
sitting next to them is often not credited at all, so a caption that reads like
a portrait can belong to a two-shot. On 24 September the deck shipped twelve
curry cards showing the host beside him: the caption said
"Co-streamer "Curry" speaks during Week 1 of VCT Americas Stage 1", the frame
held Smix on the left and curry on the right, and crop.py — which reads edge
detail, not faces — took the left half.

So the caption is no longer the last word on a portrait. Every frame is looked
at before it becomes a card. A second face as big and as sharp as the first
means the picture cannot be pinned on one person, and it is skipped. Faces at
the next station, in the crowd, or an interviewer's head in the foreground are
out of focus, and a photographer focuses on whoever the caption names — so they
cost nothing, and the sharp face is the one the crop sits on, rather than the
busiest columns, which also fixes cards framed on a monitor or a jersey.

The detector is YuNet, the small face model that ships with OpenCV
(opencv_zoo, MIT licence, face_detection_yunet_2023mar.onnx, 227 KB, kept in
assets/). It runs in milliseconds on a 640px frame and needs no network.

A frame can also hold no face at all. On 30 September a caption naming Asuna
belonged to a photo of Jamppi with his back to the camera; the only thing in
focus that YuNet would call a face was a camera rig on the desk, and the crop
sat on it. So a sharp detection is only the subject when the widest one is in
focus too — see faceless().

If OpenCV or the model is missing, detection returns None — "not looked at" —
and callers keep the old behaviour rather than dropping every photo. That case
is reported in the card warnings so a silent regression cannot hide in it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MODEL = Path(__file__).parent / "assets" / "face_detection_yunet_2023mar.onnx"

# A detection this weak is noise, not a person.
MIN_SCORE = 0.6
# How big another face has to be, measured against the widest one, before it is
# in the running for the crop at all. The two curry frames sat at 0.94; a face in
# the crowd behind a player runs well under 0.3.
SECOND_FACE_RATIO = 0.45
# A face only counts as the subject if it is nearly the widest. Below this it is
# someone further back, however sharp they are.
MAIN_SIZE = 0.6
# And how sharp another face has to be, against the subject's own sharpness,
# before the photo stops being about one person. The photographer focuses on
# whoever the caption names: teammates at the next station measure under a tenth
# of the subject. Both Currys were in focus, at 0.87.
RIVAL_SHARPNESS = 0.5
# The detector is cheap but not free: shrink before looking. A face is still
# tens of pixels wide at this size.
MAX_SIDE = 960
# How much detail the widest detection has to carry before the frame counts as
# holding a face at all. Sharpness is measured on every face at one size, so
# this is a plain "is there anything here" floor, not a size test. Across the
# 520 library photos that have a subject the widest face never scored below
# 30.9; on the Jamppi frame below it scored 13.9. The floor sits between them.
BLUR_FLOOR = 20.0


@dataclass(frozen=True)
class Face:
    x: float
    y: float
    w: float
    h: float
    score: float
    eyes_y: float           # midpoint of the two eyes, in source pixels
    sharpness: float = 0.0  # edge variance over the face; depth of field, in a number

    @property
    def centre_x(self) -> float:
        return self.x + self.w / 2


_detector = None


def _load():
    """The YuNet detector, or None when OpenCV or the model is not there."""
    global _detector
    if _detector is not None:
        return _detector
    if not MODEL.exists():
        return None
    try:
        import cv2  # noqa: PLC0415 - optional, and importing costs ~0.3s
    except ImportError:
        return None
    try:
        _detector = cv2.FaceDetectorYN.create(str(MODEL), "", (320, 320), MIN_SCORE, 0.3, 5000)
    except Exception:  # noqa: BLE001 - a broken model must not break the deck
        return None
    return _detector


def available() -> bool:
    """Whether frames are being looked at at all."""
    return _load() is not None


def detect(path: Path | str) -> list[Face] | None:
    """Every face in the photo, biggest first. None means nothing looked."""
    detector = _load()
    if detector is None:
        return None
    try:
        import cv2  # noqa: PLC0415

        image = cv2.imread(str(path))
        if image is None:
            return None
        h, w = image.shape[:2]
        scale = min(1.0, MAX_SIDE / max(h, w))
        if scale < 1.0:
            image = cv2.resize(image, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
        sh, sw = image.shape[:2]
        detector.setInputSize((sw, sh))
        _, found = detector.detect(image)
        if found is None:
            return []
        back = 1.0 / scale if scale else 1.0
        faces = []
        for row in found:
            # YuNet: x, y, w, h, then five landmarks (right eye, left eye, nose,
            # right mouth, left mouth) as x/y pairs, then the score.
            x, y, fw, fh = (float(v) * back for v in row[:4])
            eyes_y = (float(row[5]) + float(row[7])) / 2 * back
            faces.append(Face(x=x, y=y, w=fw, h=fh, score=float(row[-1]), eyes_y=eyes_y,
                              sharpness=_sharpness(cv2, image, row[:4])))
    except Exception:  # noqa: BLE001 - a broken frame is "not looked at", not a crash
        return None
    faces.sort(key=lambda f: -f.w * f.h)
    return faces


def _sharpness(cv2, image, box) -> float:
    """How in focus one face is. Depth of field says who the photo is about."""
    x, y, w, h = (int(round(float(v))) for v in box)
    x, y = max(0, x), max(0, y)
    patch = image[y:y + h, x:x + w]
    if patch.size == 0:
        return 0.0
    grey = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    # One size for every face, so a big blurred head cannot out-score a small
    # sharp one on pixel count alone.
    grey = cv2.resize(grey, (64, 64), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var())


def _contenders(faces: list[Face]) -> list[Face]:
    """The faces big enough to be mistaken for the subject."""
    widest = faces[0].w if faces else 0
    if widest <= 0:
        return []
    return [f for f in faces if f.w / widest >= SECOND_FACE_RATIO]


def subject(faces: list[Face] | None) -> Face | None:
    """Whoever the photo is about: the sharpest of the faces that fill the frame.

    Not simply the biggest. An interviewer's head in the foreground is wider
    than the player answering, and blurred; Riot's photographer focused on the
    player, which is the only honest signal about who the caption means.
    """
    if not faces:
        return None
    running = [f for f in _contenders(faces) if f.w / faces[0].w >= MAIN_SIZE]
    if not running:
        return faces[0]
    return max(running, key=lambda f: f.sharpness)


def crowded(faces: list[Face] | None) -> bool:
    """True when the frame holds more than one person worth cropping onto.

    A portrait has one face in focus. A second face as sharp as the first is a
    two-shot, and no caption in Riot's library says which side the named person
    is on. Faces at the next station, in the crowd or in the foreground are out
    of focus and take nothing away.
    """
    if not faces or len(faces) < 2:
        return False
    main = subject(faces)
    if main is None:
        return False
    floor = main.sharpness * RIVAL_SHARPNESS
    return any(f is not main and f.sharpness >= floor for f in _contenders(faces))


def faceless(faces: list[Face] | None) -> bool:
    """True when nothing the detector called a face is in focus.

    subject() picks the sharpest of the big detections, because the photographer
    focuses on whoever the caption names. That reasoning holds only while the
    frame actually contains a face in focus. On 30 September a card captioned
    "Asuna of 100 Thieves arrives to compete" — Riot's own caption, and their own
    `asuna` and `100thieves` tags — showed Jamppi of Vitality with his back to
    the camera, arms up to the crowd. Asuna was not in the frame. YuNet found six
    boxes: five blurred heads in the stands, at 3.8 to 13.9 sharp, and a camera
    on the desk behind him at 746. The camera was the sharpest thing that looked
    remotely like a face, so it won, crowded() measured everyone else against it
    and found them out of focus, and the crop sat on a lens.

    So the sharpest detection is only the subject when the frame holds a face
    worth focusing on. When even the widest one is a smear, the picture is a
    crowd and whatever is in focus in it is furniture.

    None is "not looked at" and [] is "nothing found" — both keep the old
    behaviour, where the crop falls back to edge energy, rather than dropping
    every photo the detector has no opinion about.
    """
    if not faces:
        return False
    return faces[0].sharpness < BLUR_FLOOR


def primary(faces: list[Face] | None) -> Face | None:
    """The face to frame the card on, or None when the frame is not one person's."""
    if not faces or crowded(faces) or faceless(faces):
        return None
    return subject(faces)
