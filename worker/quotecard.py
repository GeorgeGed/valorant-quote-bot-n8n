#!/usr/bin/env python3
"""Render a finished quote card without opening Figma.

The card George signed off is four things: a photo plate, the quote, an optional
circle holding whoever the quote is ABOUT, and the gold frame. Only the frame has
to come from Figma, and it never changes between quotes — so it lives here as a
transparent PNG and everything else is drawn.

That is the whole reason this file exists. The Figma bridge needs the desktop app
open with the plugin running, so nothing that depends on it can run on a schedule.
Lift the frame out once and the card becomes a pure function of (photo, words).

    ./quotecard.py --photo sliggy.jpg --quote-file quote.txt --out card.png
    ./quotecard.py --photo sliggy.jpg --quote "SHORT ONE." --circle boaster.jpg \
        --out card.png --ratio 4x5

Re-export `data/cardart/quote_frame_4x5.png` whenever the template changes in
Figma, or generated cards quietly drift from the design.
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hermes_images import faces

# Deliberately NOT under worker/data/ — .gitignore excludes data/, so art kept
# there never reaches a fresh clone or the container image.
ART = Path(__file__).resolve().parent / "cardart"
FRAME = ART / "quote_frame_4x5.png"
FONT = ART / "CompactaBT.ttf"

CARD_W = 1080
CARD_H = 1350          # the Figma group's own size; 2:3 is grown from it
TALL_H = 1620          # 2:3, what the X composer takes without cropping
S = 2                  # render at 2x then downsample

# --- the plate, 26 Oct values George signed off --------------------------------
NAVY = (10, 14, 30)
BLUE = (34, 68, 180)
EDGE = 0.54            # scrim solid to here, then falls away
STRENGTH = 0.72
FALLOFF = 1.9
LOW_BOOST = 0.07       # a little more weight low down, where stage light pools
LOW_FROM = 0.45
GLOW = 40              # the blue accent: always present, never on the face
SUBJECT_X = 0.78       # where the speaker's face sits across the card
EYES_Y = 0.385
FACE_FRAC = 0.315      # face width as a share of the card

# --- type ----------------------------------------------------------------------
TRACKING = -0.02       # Compacta BT at -2%, as the template sets it
LINE_H = 1.17
TEXT_X = 80
TEXT_W = 500
TEXT_TOP = 150
TEXT_BOTTOM = 1180     # keep clear of the frame's bottom bracket
MARKS_SIZE = 110
GOLD = (217, 189, 140)


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT), size)


def text_width(text: str, size: int) -> float:
    """Compacta's advance at this size, with the template's -2% tracking."""
    f = _font(size)
    return f.getlength(text) - abs(TRACKING) * size * max(0, len(text) - 1)


def wrap(text: str, size: int, box: int) -> list[str]:
    """Greedy wrap. A blank line in the source stays a blank line on the card."""
    lines: list[str] = []
    for para in text.split("\n\n"):
        cur = ""
        for word in para.split():
            trial = (cur + " " + word).strip()
            if text_width(trial, size) <= box or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
        lines.append("")           # paragraph gap
    while lines and lines[-1] == "":
        lines.pop()
    return lines


def fit(text: str, box: int, height: int, lo: int = 34, hi: int = 150) -> tuple[int, list[str]]:
    """Biggest size whose wrapped block still fits.

    This is the rule George set by hand over a dozen passes: a short declarative
    quote wants big type, a long one wants small. Solving for the box rather than
    picking a number means neither has to be decided per card.
    """
    best = (lo, wrap(text, lo, box))
    for size in range(lo, hi + 1, 2):
        lines = wrap(text, size, box)
        if max((text_width(l, size) for l in lines), default=0) > box:
            continue
        if len(lines) * size * LINE_H > height:
            break
        best = (size, lines)
    return best


def draw_tracked(d: ImageDraw.ImageDraw, xy: tuple[int, int], text: str,
                 font: ImageFont.FreeTypeFont, size: int, fill) -> None:
    """PIL has no letter-spacing, so step the pen per glyph."""
    x, y = xy
    for ch in text:
        d.text((x, y), ch, font=font, fill=fill)
        x += font.getlength(ch) - abs(TRACKING) * size


def plate(src: Path, card_w: int, card_h: int, face=None) -> Image.Image:
    """Crop to the card, put the speaker right, lay the navy scrim down the left."""
    img = Image.open(src).convert("RGB")
    if face is None:
        seen = faces.detect(src) or []
        if not seen:
            raise SystemExit(f"no face found in {src}")
        # the sharpest, not the biggest: a blurred bystander is often larger
        face = max(seen, key=lambda f: f.sharpness)

    tw, th = card_w * S, card_h * S
    win_w = int(face.w / FACE_FRAC)
    win_h = int(win_w * card_h / card_w)
    # The deck hands over photos cardcrop has already cut to 5:7, where the head
    # fills far more of the frame than it does in a Flickr original. The window
    # we want is then bigger than the picture, and cropping past the edge pads
    # with black instead of failing. Shrink to the largest window that fits.
    squeeze = min(1.0, img.width / win_w, img.height / win_h)
    win_w, win_h = int(win_w * squeeze), int(win_h * squeeze)
    left = max(0, min(int(face.centre_x - SUBJECT_X * win_w), img.width - win_w))
    top = max(0, min(int(face.eyes_y - EYES_Y * win_h), img.height - win_h))
    cut = img.crop((left, top, left + win_w, top + win_h)).resize((tw, th), Image.LANCZOS)
    cut = ImageEnhance.Contrast(cut).enhance(1.08)

    mask = Image.new("L", (tw, th))
    px = mask.load()
    edge = int(tw * EDGE)
    for y in range(th):
        v = y / th
        boost = 0.0 if v < LOW_FROM else min(LOW_BOOST, (v - LOW_FROM) / 0.30 * LOW_BOOST)
        s = min(0.92, STRENGTH + boost)
        for x in range(0, tw, 2):
            a = int(255 * s) if x <= edge else int(
                255 * s * (1 - (x - edge) / max(1, tw - edge)) ** FALLOFF)
            px[x, y] = a
            if x + 1 < tw:
                px[x + 1, y] = a
    out = cut.copy()
    out.paste(Image.new("RGB", (tw, th), NAVY), (0, 0), mask)

    glow = Image.new("L", (tw // 8, th // 8), 0)
    gp = glow.load()
    gw, gh = glow.size
    cx, cy, r = gw * 0.08, gh * 0.80, gw * 0.42
    for y in range(gh):
        for x in range(gw):
            d = math.hypot(x - cx, (y - cy) * 0.80) / r
            gp[x, y] = int(GLOW * max(0.0, 1.0 - d) ** 2.3)
    glow = glow.resize((tw, th), Image.BILINEAR).filter(ImageFilter.GaussianBlur(40))
    out.paste(Image.new("RGB", (tw, th), BLUE), (0, 0), glow)
    return out


def frame_for(card_h: int) -> Image.Image:
    """The gold frame at the asked-for height.

    It is built as a left half and a right half, each running the full height with
    its corner brackets attached, so it cannot be scaled or nudged into a taller
    card without bending the chevrons. Instead: find rows carrying nothing but the
    plain vertical lines and repeat them. The straight part gets longer; every
    corner stays exactly as drawn.
    """
    art = Image.open(FRAME).convert("RGBA")
    if card_h == CARD_H:
        return art
    add = (card_h - CARD_H) * S
    alpha = art.split()[-1]
    w, h = art.size
    cols = alpha.load()

    def clean(y: int, margin: int, tol: int) -> bool:
        hits = 0
        for x in range(margin, w - margin, 4):
            if cols[x, y] > 8:
                hits += 1
                if hits > tol:
                    return False
        return True

    band = None
    for margin, tol in ((90, 0), (140, 0), (140, 10), (200, 15)):
        run: list[int] = []
        best: tuple[int, int] | None = None
        for y in range(h):
            if clean(y, margin, tol):
                run.append(y)
            else:
                if len(run) >= 80 and (best is None or run[-1] - run[0] > best[1] - best[0]):
                    best = (run[0], run[-1])
                run = []
        if len(run) >= 80 and (best is None or run[-1] - run[0] > best[1] - best[0]):
            best = (run[0], run[-1])
        if best:
            band = best
            break
    if band is None:
        raise SystemExit("no plain-line band in the frame; re-export it from Figma")

    cut = band[1]
    strip = art.crop((0, band[0], w, band[1]))
    out = Image.new("RGBA", (w, h + add), (0, 0, 0, 0))
    out.paste(art.crop((0, 0, w, cut)), (0, 0))
    y = cut
    while y < cut + add:
        take = min(band[1] - band[0], cut + add - y)
        out.paste(strip.crop((0, 0, w, take)), (0, y))
        y += take
    out.paste(art.crop((0, cut, w, h)), (0, cut + add))
    return out


def paste_circle(card: Image.Image, src: Path, centre: tuple[int, int], diameter: int) -> None:
    """Whoever the quote is about, in a gold ring."""
    seen = faces.detect(src) or []
    img = Image.open(src).convert("RGB")
    if seen:
        f = max(seen, key=lambda x: x.sharpness)
        side = int(f.w * 3.4)
        cx, cy = f.centre_x, f.eyes_y + f.w * 0.42
    else:
        side = min(img.size)
        cx, cy = img.width / 2, img.height / 2
    l = int(max(0, min(cx - side / 2, img.width - side)))
    t = int(max(0, min(cy - side / 2, img.height - side)))
    d = diameter * S
    face_img = img.crop((l, t, l + side, t + side)).resize((d, d), Image.LANCZOS)

    mask = Image.new("L", (d * 4, d * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, d * 4 - 1, d * 4 - 1), fill=255)
    mask = mask.resize((d, d), Image.LANCZOS)

    x = centre[0] * S - d // 2
    y = centre[1] * S - d // 2
    card.paste(face_img, (x, y), mask)

    ring = Image.new("RGBA", (d * 4, d * 4), (0, 0, 0, 0))
    ImageDraw.Draw(ring).ellipse((8, 8, d * 4 - 9, d * 4 - 9), outline=GOLD + (255,), width=20)
    card.paste(ring.resize((d, d), Image.LANCZOS), (x, y), ring.resize((d, d), Image.LANCZOS))


def render(photo: Path, quote: str, out: Path, circle: Path | None = None,
           ratio: str = "2x3", marks: bool = True, width: int = CARD_W * S) -> dict:
    card_h = TALL_H if ratio == "2x3" else CARD_H
    base = plate(photo, CARD_W, card_h)
    frame = frame_for(card_h)
    if frame.size != base.size:
        frame = frame.resize(base.size, Image.LANCZOS)

    text_top = TEXT_TOP + (card_h - CARD_H) // 2
    avail = (TEXT_BOTTOM + (card_h - CARD_H)) - text_top - (MARKS_SIZE if marks else 0)
    size, lines = fit(quote, TEXT_W, avail)

    # Measure the ground BEFORE the white type goes on it; probing afterwards
    # just reads the text back and always looks bright.
    probe = base.crop((TEXT_X * S, text_top * S,
                       (TEXT_X + TEXT_W) * S, min(card_h * S, (text_top + 600) * S)))
    ground = round(sum(ImageStat.Stat(probe).mean) / 3)

    draw = ImageDraw.Draw(base)
    y = text_top * S
    if marks:
        mf = _font(MARKS_SIZE * S)
        draw_tracked(draw, (TEXT_X * S, y), "“”", mf, MARKS_SIZE * S, (255, 255, 255))
        y += int(MARKS_SIZE * S * 0.95)

    qf = _font(size * S)
    for line in lines:
        if line:
            draw_tracked(draw, (TEXT_X * S, y), line, qf, size * S, (255, 255, 255))
        y += int(size * S * LINE_H)

    if circle:
        paste_circle(base, circle, (CARD_W - 300, card_h - 430), 220)

    card = Image.alpha_composite(base.convert("RGBA"), frame).convert("RGB")
    # Ship at the same pixel size Figma exports, 2x the layout — 2160x2700 for 4:5,
    # 2160x3240 for 2:3. Downsampling here threw away half the resolution the plate
    # was built at, and the crops come off 5000px+ originals, so there is detail to
    # keep. `width` only exists for a caller that explicitly wants smaller.
    if width and width != CARD_W * S:
        card = card.resize((width, round(width * card_h / CARD_W)), Image.LANCZOS)
    card.save(out)

    return {"out": str(out), "size": card.size, "font": size, "lines": len(lines),
            "ground_luminance": ground, "legible": ground <= 70}


def from_deck(result, quote: str, out: Path, subject: str | None = None, **kw) -> dict:
    """Render from an ImageFinder Result, the shape the deck already passes around.

    Duck-typed on purpose — it only wants `.images` of things carrying `.path`,
    `.subject` and `.solo`, so importing this module costs the deck nothing.

    The speaker is the first solo frame the finder verified. If the quote is
    ABOUT someone, their verified frame goes in the circle; if the finder never
    got one, the card renders without it rather than guessing a face.
    """
    images = list(getattr(result, "images", []) or [])
    speaker = next((i for i in images if getattr(i, "solo", False)), None) or (
        images[0] if images else None)
    if speaker is None:
        raise SystemExit("no verified photo on this result; nothing to build a card from")
    circle = None
    if subject:
        circle = next((i for i in images
                       if getattr(i, "subject", None) == subject and getattr(i, "solo", False)),
                      None)
    return render(Path(speaker.path), quote.strip().upper(), out,
                  Path(circle.path) if circle else None, **kw)


def extra_image(result, quote: str, out_dir: Path, subject: str | None = None,
                **kw) -> Path:
    """Render the card as an EXTRA image for a deck card, and hand back its path.

    George's call: the generated graphic never replaces the two verified 5:7
    photos, it posts alongside them. So this deliberately does not touch
    `result.images` — it writes a file and returns it, and the caller appends.
    Mutating the list here is how a drawn card would one day quietly displace a
    photo whose identity the finder actually proved.
    """
    images = list(getattr(result, "images", []) or [])
    speaker = next((i for i in images if getattr(i, "solo", False)), None) or (
        images[0] if images else None)
    who = (getattr(speaker, "subject", None) or "card") if speaker else "card"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{str(who).lower().replace(' ', '-')}-quotecard.png"
    from_deck(result, quote, out, subject, **kw)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--photo", type=Path, required=True, help="the speaker")
    ap.add_argument("--circle", type=Path, help="whoever the quote is about")
    ap.add_argument("--quote")
    ap.add_argument("--quote-file", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--ratio", choices=["2x3", "4x5"], default="2x3")
    ap.add_argument("--no-marks", action="store_true")
    ap.add_argument("--width", type=int, default=CARD_W * S,
                    help="output width; defaults to 2160, what Figma exports")
    a = ap.parse_args()
    text = a.quote if a.quote else a.quote_file.read_text()
    text = text.strip().upper()
    print(render(a.photo, text, a.out, a.circle, a.ratio, not a.no_marks, a.width))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
