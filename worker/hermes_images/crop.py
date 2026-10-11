"""Crop a photo to the 5:7 card ratio without cutting the subject out of it.

Riot's photos are landscape (~1.5); the cards are 5:7 portrait (~0.714), so more
than half the width has to go. Cropping from the centre is wrong often enough to
matter — the player is frequently off to one side with a monitor, a teammate or a
crowd filling the rest.

Where faces.py finds one face, the crop sits on it and puts the eyes a third of
the way down. Everywhere else the crop is placed by edge energy: the subject is
in focus and the background is not, so the columns holding the player carry far
more high-frequency detail. Rows are weighted toward the upper half, because a
head and torso sit there and a desk should not pull the crop sideways.

Two modes. A single person is centred on their own centre of mass. A group is
centred on the middle of the group — and only after fits_group() confirms they
stand close enough together to survive the crop. There is no honest way to fit a
stage-wide line-up into a portrait frame, so those photos are skipped rather than
padded: a letterboxed card looks like a mistake.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageFilter

TARGET_W, TARGET_H = 5, 7
HEADROOM = 0.20             # share of the frame left empty above the subject
EYE_LINE = 0.36             # where the eyes sit down a face-framed card
MAX_LONG_SIDE = 2400        # plenty for Twitter, keeps the library small
_ANALYSIS_WIDTH = 240       # downscale before measuring; detail, not pixels


def _energy(image: Image.Image) -> tuple[list[float], list[float]]:
    scale = _ANALYSIS_WIDTH / image.width
    small = image.convert("L").resize(
        (_ANALYSIS_WIDTH, max(1, round(image.height * scale))), Image.BILINEAR
    ).filter(ImageFilter.FIND_EDGES)
    w, h = small.size
    px = small.load()
    row_weight = [1.0 if y < h * 0.55 else 0.45 for y in range(h)]
    cols, rows = [0.0] * w, [0.0] * h
    for y in range(h):
        wy = row_weight[y]
        for x in range(w):
            v = px[x, y]
            cols[x] += v * wy
            rows[y] += v
    return cols, rows


def _best_window(values: list[float], width: int) -> int:
    if width >= len(values):
        return 0
    running = sum(values[:width])
    best, best_at = running, 0
    for i in range(1, len(values) - width + 1):
        running += values[i + width - 1] - values[i - 1]
        if running > best:
            best, best_at = running, i
    return best_at


def _subject_top(rows: list[float]) -> int:
    peak = max(rows) if rows else 0.0
    if peak <= 0:
        return 0
    threshold = peak * 0.35
    for y, value in enumerate(rows):
        if value >= threshold:
            return y
    return 0


def _subject_span(cols: list[float]) -> tuple[int, int]:
    peak = max(cols) if cols else 0.0
    if peak <= 0:
        return (0, len(cols))
    threshold = peak * 0.30
    live = [i for i, v in enumerate(cols) if v >= threshold]
    return (live[0], live[-1] + 1) if live else (0, len(cols))


def fits_group(src: Path) -> bool:
    """Can this group photo become a 5:7 card without losing anyone?"""
    with Image.open(src) as image:
        image = image.convert("RGB")
        w, h = image.size
        cols, _ = _energy(image)
        lo, hi = _subject_span(cols)
        span = (hi - lo) * (w / len(cols))
        return span <= min(w, round(h * TARGET_W / TARGET_H))


def crop_to_card(src: Path, dest: Path, group: bool = False, face=None) -> tuple[int, int]:
    """Crop to 5:7 and save. Returns the output size.

    `group=True` centres on the middle of the group instead of the busiest
    subject. Call fits_group first: this still crops, and a group spread across
    the frame will still lose someone.

    `face` is a faces.Face for the one person in frame. Edge energy finds the
    busiest columns, which is usually the subject but is sometimes a monitor or
    a jersey logo; a face is the subject. When one is passed the crop sits on it
    and puts the eyes at EYE_LINE.
    """
    with Image.open(src) as image:
        image = image.convert("RGB")
        w, h = image.size
        cols, rows = _energy(image)
        sx, sy = w / len(cols), h / len(rows)

        crop_w = min(w, round(h * TARGET_W / TARGET_H))
        crop_h = round(crop_w * TARGET_H / TARGET_W)
        if crop_h > h:
            crop_h = h
            crop_w = round(crop_h * TARGET_W / TARGET_H)

        if face is not None and not group:
            left = round(face.centre_x - crop_w / 2)
            left = max(0, min(left, w - crop_w))
            top = max(0, min(round(face.eyes_y - crop_h * EYE_LINE), h - crop_h))
            return _save(image, dest, left, top, crop_w, crop_h)

        if group:
            lo, hi = _subject_span(cols)
            left = round((lo * sx + hi * sx) / 2 - crop_w / 2)
        else:
            # Centre on the subject's centre of mass, not on the left edge of the
            # window containing them: a window can contain a player without
            # framing them, which is what produced off-centre cards.
            band = max(1, round(crop_w / sx))
            start = _best_window(cols, band)
            window = cols[start:start + band]
            total = sum(window) or 1.0
            centroid = start + sum(i * v for i, v in enumerate(window)) / total
            left = round(centroid * sx - crop_w / 2)
        left = max(0, min(left, w - crop_w))

        top = round(_subject_top(rows) * sy - crop_h * HEADROOM)
        top = max(0, min(top, h - crop_h))

        return _save(image, dest, left, top, crop_w, crop_h)


def _save(image: Image.Image, dest: Path, left: int, top: int,
          crop_w: int, crop_h: int) -> tuple[int, int]:
    out = image.crop((left, top, left + crop_w, top + crop_h))
    if out.height > MAX_LONG_SIDE:
        out = out.resize((round(out.width * MAX_LONG_SIDE / out.height),
                          MAX_LONG_SIDE), Image.LANCZOS)
    dest.parent.mkdir(parents=True, exist_ok=True)
    out.save(dest, "JPEG", quality=92, optimize=True)
    return out.size
