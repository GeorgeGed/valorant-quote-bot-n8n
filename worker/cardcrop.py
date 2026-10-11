#!/usr/bin/env python3
"""Crop a photo to a 5:7 card through the same rails the desk uses.

Every card the desk posts goes through faces.detect() before crop_to_card()
sees it, so a two-shot is rejected instead of cropped onto whoever the
detector happens to like, and a frame with no face in focus is rejected
instead of cropped onto a monitor. Hand-made cards skipped that and shipped
the host beside curry, Asuna labelled bang, and lukxo pushed into a brick
wall. This is the same rail with a command line on it.

    ./cardcrop.py out/ photo1.jpg photo2.jpg
    ./cardcrop.py --group out/ team.jpg     # a deliberate team shot

Exit status is 1 if any photo was rejected, so a caller notices.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hermes_images import faces
from hermes_images.crop import crop_to_card


def anchor(seen) -> object | None:
    """The face to frame a TEAM shot on: the biggest one nearest the middle.

    A team frame has several people in it by definition, so faces.primary()
    returns None and crop_to_card falls back to the face-blind energy crop —
    the same placement that put lukxo in a brick wall. For a team image there
    is no identity to prove, only a composition to get right, so pick a face
    and centre on it rather than letting edge detail decide.
    """
    if not seen:
        return None
    widest = max(f.w for f in seen)
    big = [f for f in seen if f.w >= widest * 0.6] or list(seen)
    mid = sum(f.centre_x for f in big) / len(big)
    return min(big, key=lambda f: abs(f.centre_x - mid))


def card(src: Path, dest: Path, group: bool = False) -> str:
    """Write a 5:7 card, or return the reason the photo is not usable."""
    if group:
        # Still look: a team crop centred on nobody drifts off the subject.
        crop_to_card(src, dest, group=False, face=anchor(faces.detect(src)))
        return ""
    if not faces.available():
        return "face detector unavailable, refusing to crop blind"
    seen = faces.detect(src)
    if faces.crowded(seen):
        return "more than one face in focus, cannot tell which is the subject"
    if faces.faceless(seen):
        return "no face in focus, the crop would land on hardware"
    crop_to_card(src, dest, group=False, face=faces.primary(seen))
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("out", type=Path, help="directory to write cards into")
    ap.add_argument("photos", type=Path, nargs="+")
    ap.add_argument("--group", action="store_true",
                    help="a deliberate team shot: skip the one-face rails")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    bad = 0
    for src in a.photos:
        dest = a.out / f"{src.stem}.card.jpg"
        try:
            why = card(src, dest, group=a.group)
        except Exception as exc:  # noqa: BLE001
            why = str(exc)
        if why:
            bad += 1
            print(f"REJECT {src.name}: {why}")
        else:
            print(f"ok     {dest}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
