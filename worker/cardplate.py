#!/usr/bin/env python3
"""Compose a photo into a template-ready plate: subject right, text side dark.

The VAL IG/TikTok quote template puts the quote down the left and wants the
player on the right, over a ground dark enough to read white type against.
A raw Riot frame does neither on its own — Figma's FILL centre-crops, so the
subject lands under the text, and a bright crowd behind it makes the quote
disappear.

This does both before the image ever reaches Figma, so the plate matches the
frame's aspect exactly and FILL has nothing left to crop:

  1. find the subject with YuNet (the same rail every card uses)
  2. pan the crop so their face sits at SUBJECT_X across the frame
  3. lay a left-to-right scrim over the text column

    ./cardplate.py photo.jpg --out plate.png

Baked in rather than added as a Figma layer on purpose: the scrim is tuned to
the photo underneath it, and a fixed layer cannot be.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from PIL import Image, ImageDraw, ImageStat

from hermes_images import faces

# The template's own proportions: Group 2147229877 is 1012 x 1350.
PLATE_W, PLATE_H = 1012, 1350
SUBJECT_X = 0.70      # where the face should sit across the frame
TEXT_EDGE = 0.66      # the scrim is solid to here, then fades out
SCRIM_MAX = 0.72      # darkest the text column gets
FLOOR_LUM = 46.0      # left-half brightness the scrim aims to reach
MIN_SCRIM = 0.26      # even a dark frame gets some, so type always separates


def _apply(plate: Image.Image, dark: Image.Image, ramp: Image.Image) -> Image.Image:
    out = plate.copy()
    out.paste(dark, (0, 0), ramp)
    return out


def plate(src: Path, dest: Path, subject_x: float = SUBJECT_X,
          plate_w: int = PLATE_W, plate_h: int = PLATE_H, scale: int = 2) -> dict:
    img = Image.open(src).convert("RGB")
    sw, sh = img.size
    tw, th = plate_w * scale, plate_h * scale

    # Cover the plate, then pan rather than centre-crop.
    k = max(tw / sw, th / sh)
    rw, rh = int(round(sw * k)), int(round(sh * k))
    big = img.resize((rw, rh), Image.LANCZOS)

    seen = faces.detect(src)
    who = faces.primary(seen) or (max(seen, key=lambda f: f.sharpness) if seen else None)
    if who is not None:
        face_x = who.centre_x * k
        left = int(round(face_x - subject_x * tw))
    else:
        left = (rw - tw) // 2
    left = max(0, min(left, rw - tw))
    top = max(0, min(int(round(rh * 0.08)), rh - th))
    cut = big.crop((left, top, left + tw, top + th))

    # Only darken as far as the photo needs.
    before = sum(ImageStat.Stat(cut.crop((0, 0, int(tw * TEXT_EDGE), th))).mean) / 3
    # Always lay some down: a dark photo still has bright patches, and the
    # type needs to sit on a ground, not just happen to clear it.
    strength = max(MIN_SCRIM, min(
        SCRIM_MAX, (before - FLOOR_LUM) / max(before, 1.0)))
    out = _apply(cut, Image.new("RGB", cut.size, (6, 7, 10)),
                 _ramp(tw, th, strength))
    after = sum(ImageStat.Stat(out.crop((0, 0, int(tw * TEXT_EDGE), th))).mean) / 3
    out.save(dest, quality=94)
    return {"size": out.size, "face_at": None if who is None else round(who.centre_x),
            "scrim": round(strength, 2), "left_lum": f"{before:.0f} -> {after:.0f}"}


def _ramp(w: int, h: int, strength: float) -> Image.Image:
    mask = Image.new("L", (w, 1))
    px = mask.load()
    edge = int(w * TEXT_EDGE)
    for x in range(w):
        if x <= edge:
            px[x, 0] = int(255 * strength)
        else:
            t = (x - edge) / max(1, w - edge)
            px[x, 0] = int(255 * strength * (1 - t) ** 1.6)
    return mask.resize((w, h))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("src", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--subject-x", type=float, default=SUBJECT_X)
    ap.add_argument("--scale", type=int, default=2)
    a = ap.parse_args()
    print(plate(a.src, a.out, subject_x=a.subject_x, scale=a.scale))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
