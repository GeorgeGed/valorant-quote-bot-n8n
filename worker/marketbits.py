"""Layer art for the Polymarket market card — the pieces Figma can't draw.

The card itself lives in Figma (group 587:332, George's signed-off layout). Only
four things change per card: the photo plate, the price chart, the four logo
chips, and the text. This module draws the first three so the Figma side is
pure set_image / set_text, which is what keeps the layout his.

Everything is drawn at 2x and handed to Figma at 2x — Figma's image fills
downsample cleanly, and the card exports at 2160x3240.
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

S = 2  # everything is drawn at 2x
ART = Path(__file__).resolve().parent / "cardart"
FONT = ART / "CompactaBT.ttf"

# the chart panel, read off the Demon1 card
PANEL_BG = (52, 55, 70)
GRID = (90, 95, 114)
TICK_TEXT = (154, 160, 180)


def _f(px: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT), px)


def _tracked(d: ImageDraw.ImageDraw, xy, text, font, fill, tracking=-0.02):
    """PIL has no letter-spacing; step the pen per glyph."""
    x, y = xy
    extra = font.size * tracking
    for ch in text:
        d.text((x, y), ch, font=font, fill=fill)
        x += d.textlength(ch, font=font) + extra
    return x - xy[0]


def _tracked_w(d: ImageDraw.ImageDraw, text, font, tracking=-0.02):
    extra = font.size * tracking
    return sum(d.textlength(c, font=font) + extra for c in text)


def _smooth(ys, k=3):
    """Polymarket's chart is visibly eased; a short box blur matches it."""
    if k < 2 or len(ys) < k:
        return list(ys)
    out = []
    for i in range(len(ys)):
        lo, hi = max(0, i - k // 2), min(len(ys), i + k // 2 + 1)
        out.append(sum(ys[lo:hi]) / (hi - lo))
    return out


def _smoothstep(t):
    """0..1 with zero slope at both ends — a power curve creases where it starts."""
    import numpy as np
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3 - 2 * t)


def _scrim(W, H, edge, strength, low_boost, low_from):
    """The house scrim as one smooth ramp, dithered so the flat part cannot band.

    The original built it as `1.0 up to edge, then (1-x)**falloff` — which has a
    kink exactly at `edge`, and on a dark plate that kink reads as a vertical
    crease down the card. A smoothstep across the same band lands in the same
    place with no visible edge.
    """
    import numpy as np
    xs = np.linspace(0, 1, W)[None, :]
    ys = np.linspace(0, 1, H)[:, None]
    a = strength * (1 - _smoothstep((xs - edge) / max(1e-6, 1 - edge)))
    a = a + np.where(ys > low_from, (ys - low_from) / (1 - low_from) * low_boost, 0)
    rng = np.random.default_rng(7)
    a = a + (rng.random((H, W)) - 0.5) * (1.5 / 255.0)    # kills 8-bit banding
    return np.clip(a, 0, 1), xs, ys


def _glow(xs, ys, W, H, cx=0.18, cy=0.78, radius=0.46, amount=22):
    import numpy as np
    rr = np.sqrt((xs - cx) ** 2 + ((ys - cy) * (H / W) * (W / H)) ** 2)
    return _smoothstep(1 - np.clip(rr / radius, 0, 1)) * (amount / 255.0)


def _clean(img, denoise=3, sharpen=(1.4, 150, 2)):
    """Take the sensor noise out, then put the edges back.

    The one usable Commons frame of Chourio is a high-ISO shot: scrimming it
    crushes the shadows and the grain comes up with them, which reads as "blurry"
    long before anything is actually out of focus. Denoise first, because
    sharpening noise just makes crunchier noise.
    """
    if denoise:
        try:
            import cv2
            import numpy as np
            arr = cv2.cvtColor(np.asarray(img.convert("RGB")), cv2.COLOR_RGB2BGR)
            arr = cv2.fastNlMeansDenoisingColored(arr, None, denoise, denoise, 7, 21)
            img = Image.fromarray(cv2.cvtColor(arr, cv2.COLOR_BGR2RGB))
        except Exception:                      # no OpenCV: a soft plate beats no plate
            pass
    if sharpen:
        r, pct, th = sharpen
        img = img.filter(ImageFilter.UnsharpMask(radius=r, percent=pct, threshold=th))
    return img


def chart(series, out, w=578, h=412, caption="LAST 7 DAYS", ymax=None, step=10,
          panel_alpha=255, panel="solid", smooth=0, line=3.5, tick_px=40,
          grid=(90, 95, 114), tick_text=(168, 174, 192)):
    """Two price lines over the photo.

    panel="solid" is the original rounded card, with panel_alpha to let the photo
    through. panel="gradient" drops the box entirely for a black vignette that
    fades out on every side, so the data sits on the photograph instead of in a
    widget.

    smooth=0 by default. A box blur over the series rounds off the steps, and a
    price series that moves in smooth arcs is the single thing that makes a
    chart look generated rather than recorded — Polymarket's own chart is steppy
    because the book is.
    """
    import numpy as np

    W, H = w * S, h * S
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    hi = max(max(s[0]) for s in series)
    if ymax is None:
        ymax = min(100, int(math.ceil(hi * 100 / step)) * step + step)

    # right padding has to clear the widest tick label, which is 4 glyphs at 100%
    pad_l, pad_t, pad_b = 34 * S, 44 * S, 108 * S
    pad_r = int((tick_px * 0.1 + (176 if ymax >= 100 else 128)) * S)
    plot_w, plot_h = W - pad_l - pad_r, H - pad_t - pad_b

    if panel == "gradient":
        xs = np.linspace(0, 1, W)[None, :]
        ys = np.linspace(0, 1, H)[:, None]
        fade = 0.22                                   # how much of each side dissolves
        ax = _smoothstep(np.minimum(xs, 1 - xs) / fade)
        ay = _smoothstep(np.minimum(ys, 1 - ys) / fade)
        a = (ax * ay * panel_alpha).astype("uint8")
        panel_img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        panel_img.putalpha(Image.fromarray(np.repeat(a, 1, axis=0)))
        img = Image.merge("RGBA", (*[Image.new("L", (W, H), 0)] * 3,
                                   Image.fromarray(np.broadcast_to(a, (H, W)).copy())))
    else:
        ImageDraw.Draw(img).rounded_rectangle((0, 0, W - 1, H - 1), radius=32 * S,
                                              fill=PANEL_BG + (panel_alpha,))

    d = ImageDraw.Draw(img)
    ticks = list(range(0, int(ymax) + 1, step))
    while len(ticks) > 7:
        step *= 2
        ticks = list(range(0, int(ymax) + 1, step))
    fnt = _f(int(tick_px * S))

    def ypix(v):
        return pad_t + plot_h * (1 - (v * 100) / ymax)

    for tk in ticks:
        y = ypix(tk / 100)
        x = pad_l
        while x < W - pad_r + 6 * S:
            d.line([(x, y), (min(x + 7 * S, W - pad_r + 6 * S), y)], fill=grid + (120,), width=max(2, S))
            x += 20 * S
        d.text((W - pad_r + 22 * S, y - fnt.size * 0.62), f"{tk}%", font=fnt, fill=tick_text)

    spans = [s[2] for s in series if len(s) > 2 and s[2]]
    t0 = min(x[0] for x in spans) if spans else None
    t1 = max(x[-1] for x in spans) if spans else None

    for s in series:
        vals, rgb = s[0], s[1]
        times = s[2] if len(s) > 2 else None
        vals = _smooth(vals, smooth) if smooth else list(vals)
        n = len(vals)
        if times and t1 and t1 > t0:
            pts = [(pad_l + plot_w * (tt - t0) / (t1 - t0), ypix(v))
                   for tt, v in zip(times, vals)]
        else:
            pts = [(pad_l + plot_w * i / (n - 1), ypix(v)) for i, v in enumerate(vals)]
        d.line(pts, fill=rgb + (255,), width=max(1, int(line * S)), joint="curve")
        ex, ey = pts[-1]
        r = 5 * S
        d.ellipse((ex - r, ey - r, ex + r, ey + r), fill=rgb + (255,))

    cap = _f(int(20 * S))
    _tracked(d, (34 * S, H - 70 * S), caption, cap, tick_text)
    img.save(out)
    return out


def chip(logo_path, disc_rgb, dia, out, pad=0.68, logo_rgb=None):
    """A team mark on a coloured disc, drawn 4x then downsampled."""
    r = dia * S // 2
    big = r * 2 * 4
    disc = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    ImageDraw.Draw(disc).ellipse((0, 0, big - 1, big - 1), fill=disc_rgb + (255,))
    disc = disc.resize((r * 2, r * 2), Image.LANCZOS)

    lg = Image.open(logo_path).convert("RGBA")
    lg = lg.crop(lg.getbbox())
    if logo_rgb:                                # the mark's own alpha as a stencil
        alpha = lg.split()[-1]
        lg = Image.new("RGBA", lg.size, tuple(logo_rgb) + (0,))
        lg.putalpha(alpha)
    box = int(dia * S * pad)
    lg.thumbnail((box, box), Image.LANCZOS)
    disc.alpha_composite(lg, ((r * 2 - lg.width) // 2, (r * 2 - lg.height) // 2))
    disc.save(out)
    return out


def plate(src, out, w=1080, h=1620, subject_x=0.72, eyes_y=0.36, face_frac=0.315,
          navy=(10, 14, 30), edge=0.30, strength=0.66,
          low_boost=0.06, low_from=0.42, accent=(34, 68, 180), glow=20,
          sharpen=(1.3, 90, 3)):
    """Crop a wide frame onto the subject, then lay the house scrim and glow.

    This is the easy case and the one to reach for whenever the sport has real
    photo coverage: a 6000-8000px tournament frame holds a 900-1100px face, so a
    2:3 window around it downscales into the plate instead of being stretched,
    and there is room to pan the subject right and leave the type a column.
    """
    import numpy as np

    from hermes_images import faces

    img = Image.open(src).convert("RGB")
    det = faces.detect(str(src)) or []
    if det:
        f = max(det, key=lambda x: x.sharpness)   # sharpest, never biggest
        fx, fy, fw = f.centre_x, f.eyes_y, f.w
    else:
        fx, fy, fw = img.width * 0.5, img.height * 0.4, img.width * 0.2

    win_w = fw / face_frac
    win_h = win_w * h / w
    squeeze = min(1.0, img.width / win_w, img.height / win_h)
    win_w, win_h = win_w * squeeze, win_h * squeeze
    left = max(0, min(img.width - win_w, fx - win_w * subject_x))
    top = max(0, min(img.height - win_h, fy - win_h * eyes_y))
    crop = img.crop((int(left), int(top), int(left + win_w), int(top + win_h)))
    crop = _clean(crop.resize((w * S, h * S), Image.LANCZOS), denoise=0, sharpen=sharpen)

    W, H = crop.size
    a, xs, ys = _scrim(W, H, edge, strength, low_boost, low_from)
    arr = np.asarray(crop).astype(np.float32)
    arr = arr * (1 - a[..., None]) + np.array(navy, np.float32)[None, None, :] * a[..., None]
    g = _glow(xs, ys, W, H, amount=glow)[..., None]
    arr = arr * (1 - g) + np.array(accent, np.float32)[None, None, :] * g
    Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).save(out, quality=96, subsampling=0)
    return out


def plate_composite(bg_src, cut_src, out, w=1080, h=1620,
                    bg_blur=9, bg_dim=0.74, bg_zoom=1.0,
                    subject_x=0.72, eyes_y=0.30, face_frac=0.34,
                    navy=(10, 14, 30), accent=(34, 68, 180), glow=26, shadow=0.62,
                    edge=0.38, strength=0.40, low_boost=0.06, low_from=0.42,
                    sharpen=(1.2, 70, 3)):
    """A sharp league cut-out over a real ballpark, dimmed until it is atmosphere.

    Two failed versions sit behind this one. A stadium close-up alone is soft at
    the size the card needs — there is no detail in it to sharpen. A cut-out alone
    on a graded ground is tack sharp and reads as a head floating in an empty
    field. So: the cut-out carries all the detail, and the scene behind it is
    pulled down to roughly a quarter brightness, where it reads as depth and
    nobody judges it for focus.
    """
    import numpy as np

    from hermes_images import faces

    W, H = w * S, h * S
    xs = np.linspace(0, 1, W)[None, :]
    ys = np.linspace(0, 1, H)[:, None]

    bg = Image.open(bg_src).convert("RGB")
    bw = min(bg.width, bg.height * w / h) / bg_zoom
    bh = bw * h / w
    left, top = (bg.width - bw) / 2, (bg.height - bh) * 0.35
    bg = bg.crop((int(left), int(top), int(left + bw), int(top + bh)))
    bg = bg.resize((W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(bg_blur * S))

    arr = np.asarray(bg).astype(np.float32) * (1 - bg_dim)
    arr = arr + np.array(navy, np.float32)[None, None, :] * bg_dim
    g = _glow(xs, ys, W, H, amount=glow)[..., None]
    arr = arr * (1 - g) + np.array(accent, np.float32)[None, None, :] * g
    plate_img = Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).convert("RGBA")

    cut = Image.open(cut_src).convert("RGBA")
    cut = cut.crop(cut.getbbox())
    probe = Image.new("RGB", cut.size, (255, 255, 255))
    probe.paste(cut, (0, 0), cut)
    probe_path = Path(out).with_suffix(".probe.png")
    probe.save(probe_path)
    det = faces.detect(str(probe_path)) or []
    probe_path.unlink(missing_ok=True)
    if not det:
        raise RuntimeError(f"no face found in the cut-out: {cut_src}")
    f = max(det, key=lambda x: x.sharpness)

    scale = (face_frac * W) / f.w
    cut = cut.resize((max(1, int(cut.width * scale)), max(1, int(cut.height * scale))), Image.LANCZOS)
    px = int(subject_x * W - f.centre_x * scale)
    py = int(eyes_y * H - f.eyes_y * scale)

    if shadow:
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sh.paste(cut, (px, py), cut)
        sh = sh.filter(ImageFilter.GaussianBlur(34 * S))
        black = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        black.putalpha(sh.split()[-1].point(lambda v: int(v * shadow)))
        plate_img.alpha_composite(black)

    plate_img.alpha_composite(cut, (px, py))
    plate_img = _clean(plate_img.convert("RGB"), denoise=0, sharpen=sharpen)

    a, _, _ = _scrim(W, H, edge, strength, low_boost, low_from)
    arr = np.asarray(plate_img).astype(np.float32)
    arr = arr * (1 - a[..., None]) + np.array(navy, np.float32)[None, None, :] * a[..., None]
    Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).save(out, quality=96, subsampling=0)
    return out


def prep_cutout(src, out, fade=0.38, dim=0.30):
    """Trim the white plinth off a league cut-out, then let the body fall away.

    MLB's headshot/silo is keyed cleanly around the head and shoulders and then
    sits on a solid white band across the bottom of the square. Keying that band
    by colour would take the player's home whites with it, so find the row where
    the opaque region suddenly spans the frame and cut above it.

    What is left still ends in a straight line, and on a dark plate a white
    home jersey reads as a bright rectangle. So the lower third both fades out
    and darkens, which is what a studio light actually does and what every
    sports cut-out does to sit a subject on a dark ground.
    """
    import numpy as np

    im = Image.open(src).convert("RGBA")
    a = np.asarray(im)
    width = (a[..., 3] > 128).sum(axis=1)
    body = width[: int(len(width) * 0.85)]
    typical = np.median(body[body > 0]) if (body > 0).any() else im.width
    plinth = np.where(width > max(typical * 1.6, im.width * 0.8))[0]
    cut_at = int(plinth.min()) if len(plinth) else im.height
    im = im.crop((0, 0, im.width, cut_at))

    a = np.asarray(im).astype(np.float32).copy()
    n = max(1, int(im.height * fade))
    t = np.linspace(0.0, 1.0, n)[:, None]
    ease = t * t * (3 - 2 * t)                       # smoothstep: no banding at the seam
    a[-n:, :, 3] *= (1 - ease)
    a[-n:, :, :3] *= (1 - ease * (1 - dim))[..., None]
    im = Image.fromarray(np.clip(a, 0, 255).astype("uint8"), "RGBA")
    im = im.crop(im.getbbox())
    im.save(out)
    return out


def plate_extended(src, out, w=1080, h=1620, subject_x=0.74, eyes_y=0.36, face_frac=0.315,
                   feather=0.09, bg_blur=13, bg_zoom=1.10,
                   navy=(10, 14, 30), edge=0.40, strength=0.76,
                   low_boost=0.08, low_from=0.40, accent=(34, 68, 180), glow=22,
                   denoise=3, sharpen=(1.4, 150, 2)):
    """Fit a near-square photo to a 2:3 plate without the head eating the card.

    A 2:3 crop of a 3:2.7 frame is only as wide as 2/3 of its height, so the
    subject comes out half the card across and there is nowhere left for the
    type. Rather than crop harder, the frame is extended with a blown-up, blurred
    copy of itself and the sharp photo laid back over it at the size the layout
    wants, its edges feathered. Nothing is invented: every pixel is from this
    photograph.

    The source is denoised ONCE, up front, before anything is scaled — so the
    background extension carries clean pixels too, and the final unsharp pass has
    edges to find instead of grain.
    """
    import numpy as np

    from hermes_images import faces

    W, H = w * S, h * S
    det = faces.detect(str(src)) or []
    if not det:
        raise RuntimeError(f"no face in {src}")
    f = max(det, key=lambda x: x.sharpness)

    img = _clean(Image.open(src).convert("RGB"), denoise=denoise, sharpen=None)

    # background: the same frame, pushed past the plate and blurred to scenery
    bw = min(img.width, img.height * w / h) / bg_zoom
    bh = bw * h / w
    cx = min(max(f.centre_x, bw / 2), img.width - bw / 2)
    cy = min(max(f.eyes_y, bh / 2), img.height - bh / 2)
    bg = img.crop((int(cx - bw / 2), int(cy - bh / 2), int(cx + bw / 2), int(cy + bh / 2)))
    bg = bg.resize((W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(bg_blur * S))

    # foreground: the sharp frame at the size the face wants, feathered in
    scale = (face_frac * W) / f.w
    fg = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.LANCZOS)
    pad = int(min(fg.size) * feather)
    mask = Image.new("L", fg.size, 0)
    mask.paste(Image.new("L", (fg.width - 2 * pad, fg.height - 2 * pad), 255), (pad, pad))
    mask = mask.filter(ImageFilter.GaussianBlur(pad * 0.5))

    px = int(subject_x * W - f.centre_x * scale)
    py = int(eyes_y * H - f.eyes_y * scale)
    plate_img = bg.copy()
    plate_img.paste(fg, (px, py), mask)
    plate_img = _clean(plate_img, denoise=0, sharpen=sharpen)

    a, xs, ys = _scrim(W, H, edge, strength, low_boost, low_from)
    arr = np.asarray(plate_img).astype(np.float32)
    arr = arr * (1 - a[..., None]) + np.array(navy, np.float32)[None, None, :] * a[..., None]

    g = _glow(xs, ys, W, H, amount=glow)
    arr = arr * (1 - g[..., None]) + np.array(accent, np.float32)[None, None, :] * g[..., None]

    Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).save(out, quality=96, subsampling=0)
    return out


def plate_studio(cut_src, out, w=1080, h=1620, subject_x=0.70, eyes_y=0.34, face_frac=0.315,
                 navy=(10, 14, 30), lift=(30, 40, 72), accent=(34, 68, 180), glow=26,
                 edge=0.40, strength=0.42, low_boost=0.06, low_from=0.40,
                 shadow=0.45, sharpen=(1.2, 70, 3)):
    """A league cut-out on a graded ground, for when no usable match photo exists.

    Commons and Flickr only hold what somebody chose to upload. For MLB that is
    mostly frames shot from the stands: 500 Flickr photos and 350 Commons files
    across both World Series rosters produced one close-up, and at 1:1 its eye has
    no lashes and its skin has no pores — there is no detail there to sharpen, so
    unsharp just manufactures grain. The leagues do publish a cut-out keyed to the
    player's own id, which is both tack sharp and impossible to misattribute.

    It goes on a graded ground rather than a borrowed stadium: inventing a scene
    behind a studio portrait is the thing that reads as fake, while a lit backdrop
    behind a cut-out is what every broadcast portrait already is.
    """
    import numpy as np

    from hermes_images import faces

    W, H = w * S, h * S
    xs = np.linspace(0, 1, W)[None, :]
    ys = np.linspace(0, 1, H)[:, None]

    cut = Image.open(cut_src).convert("RGBA")
    cut = cut.crop(cut.getbbox())
    probe = Image.new("RGB", cut.size, (255, 255, 255))
    probe.paste(cut, (0, 0), cut)
    probe_path = Path(out).with_suffix(".probe.png")
    probe.save(probe_path)
    det = faces.detect(str(probe_path)) or []
    probe_path.unlink(missing_ok=True)
    if not det:
        raise RuntimeError(f"no face in the cut-out: {cut_src}")
    f = max(det, key=lambda x: x.sharpness)

    scale = (face_frac * W) / f.w
    cut = cut.resize((max(1, int(cut.width * scale)), max(1, int(cut.height * scale))), Image.LANCZOS)
    px = int(subject_x * W - f.centre_x * scale)
    py = int(eyes_y * H - f.eyes_y * scale)

    # the ground: navy, lifted where the subject stands so he is not on a flat wall
    base = np.array(navy, np.float32)[None, None, :]
    rr = np.sqrt(((xs - subject_x) * 1.25) ** 2 + ((ys - eyes_y - 0.08) * 0.85) ** 2)
    key = _smoothstep(1 - np.clip(rr / 0.62, 0, 1))[..., None]
    arr = base + (np.array(lift, np.float32)[None, None, :] - base) * key
    g = _glow(xs, ys, W, H, amount=glow)[..., None]
    arr = arr * (1 - g) + np.array(accent, np.float32)[None, None, :] * g
    rng = np.random.default_rng(11)
    arr = arr + (rng.random((H, W, 1)) - 0.5) * 2.0       # dither: a flat ground bands
    plate_img = Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).convert("RGBA")

    if shadow:
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sh.paste(cut, (px, py), cut)
        sh = sh.filter(ImageFilter.GaussianBlur(30 * S))
        black = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        black.putalpha(sh.split()[-1].point(lambda v: int(v * shadow)))
        plate_img.alpha_composite(black)

    plate_img.alpha_composite(cut, (px, py))
    plate_img = _clean(plate_img.convert("RGB"), denoise=0, sharpen=sharpen)

    a, xs, ys = _scrim(W, H, edge, strength, low_boost, low_from)
    arr = np.asarray(plate_img).astype(np.float32)
    arr = arr * (1 - a[..., None]) + np.array(navy, np.float32)[None, None, :] * a[..., None]
    Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).save(out, quality=96, subsampling=0)
    return out


def plate_action(src, out, w=1080, h=1620, shift=0.20, feather=0.055,
                 edge_cols=0.035, smear=44,
                 navy=(10, 14, 30), edge=0.30, strength=0.66,
                 low_boost=0.06, low_from=0.42, accent=(34, 68, 180), glow=20,
                 sharpen=(1.3, 90, 3)):
    """A full-bleed action frame, pushed right so the type has a column.

    The leagues publish a vertical action cut of each player keyed to their id
    (MLB: /people/<id>/action/vertical/current) — a real in-game photograph, whole
    body, already 2:3. The only thing wrong with it for this card is framing: the
    player is centred and the title block wants the left third. So the frame is
    scaled to full height and slid right.

    What fills the strip it leaves matters more than it sounds. A blurred copy of
    the whole frame put recognisable shapes back there out of focus, and that is
    what reads as "blurry" — a viewer tries to resolve it and cannot. Instead the
    photo's own left edge is averaged down to one colour per row and stretched
    across the gap: a continuous field that matches the picture's tone at every
    height, with no detail in it to look soft. The join is feathered over a narrow
    band.

    The scrim defaults are the ones George signed off (0.66 at edge 0.30, after
    0.80/0.40 came back "too harsh"): it has to ground white type without turning
    the left third into a black slab.
    """
    import numpy as np

    W, H = w * S, h * S
    img = Image.open(src).convert("RGB")

    fg = img.resize((int(H * img.width / img.height), H), Image.LANCZOS)
    dx = int(shift * W)

    # one colour per row, taken from the frame's own left edge, stretched left
    strip = np.asarray(fg.crop((0, 0, max(2, int(fg.width * edge_cols)), H))).astype(np.float32)
    col = strip.mean(axis=1)                                  # H x 3
    ground = np.repeat(col[:, None, :], W, axis=1)
    ground = Image.fromarray(np.clip(ground, 0, 255).astype("uint8"))
    ground = ground.filter(ImageFilter.GaussianBlur(smear * S))   # vertical softening only matters

    pad = max(1, int(W * feather))
    mask_arr = np.full((H, fg.width), 255, dtype="uint8")
    mask_arr[:, :pad] = np.linspace(0, 255, pad).astype("uint8")[None, :]
    plate_img = ground.copy()
    plate_img.paste(fg, (dx, 0), Image.fromarray(mask_arr))
    plate_img = _clean(plate_img, denoise=0, sharpen=sharpen)

    a, xs, ys = _scrim(W, H, edge, strength, low_boost, low_from)
    arr = np.asarray(plate_img).astype(np.float32)
    arr = arr * (1 - a[..., None]) + np.array(navy, np.float32)[None, None, :] * a[..., None]
    g = _glow(xs, ys, W, H, amount=glow)[..., None]
    arr = arr * (1 - g) + np.array(accent, np.float32)[None, None, :] * g
    Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).save(out, quality=96, subsampling=0)
    return out


# --- the whole card, rendered locally -----------------------------------------
# The DesignAgent bridge reports the scale you asked for and writes 1x anyway:
# export_asset on these cards claimed 2160x3240 and put a 1080x1620 file on disk,
# at scale 2 and at scale 3, for the node and for a fresh clone of it. A 1080-wide
# card looks soft on a phone, which is a large part of what "too blurry" was. So
# the layout lives in Figma for editing, and the deliverable is composited here
# from the same 2x art at whatever size is asked for.

CARD_TEXT_INK = {132: 19, 64: 9, 42: 6, 40: 4}   # node top -> painted top, per size


def _ink_text(d, x, node_y, text, size, fill, font_path=None, tracking=-0.02):
    """Draw so the glyphs' ink lands where Figma puts it for this size.

    PIL positions text by the font's ascender box, Figma by the text node's box,
    and the gap between them differs per size. The offsets were read off a 1:1
    Figma export of the card.
    """
    font = ImageFont.truetype(str(font_path or FONT), size)
    want_top = node_y + CARD_TEXT_INK.get(size, round(size * 0.14))
    probe = font.getbbox(text or "X")
    y = want_top - probe[1]
    _tracked(d, (x, y), text, font, fill, tracking)


# The compliance line. Compacta is a display face and shouts at 18px, so the fine
# print gets a quiet text face — the same split the reference block uses.
FINE_FONT = Path("/Users/georgegeddes/Library/Fonts/Proxima Nova Regular.ttf")
DISCLOSURE = ("Trading Is Risky. 100% Loss Can Occur. US Users: Featured Market Not "
              "Available; Informational Use Only. QTs may include commentary from "
              "Polymarket partners.")

CARD_TEXT_SHADOW = (0.03, 0.055, 0.07, 150)   # dx, dy, blur as a fraction of the size; alpha
CARD_BUTTON_SHADOW = (0, 7, 15, 125)          # dx, dy, blur in 1x px; alpha — buttons are a fixed size


def _wrap(d, text, font, max_w):
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if cur and d.textlength(trial, font=font) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def draw_disclosure(img, text=DISCLOSURE, k=1, size=20, bottom=36, margin=46,
                    leading=1.30, alpha=140, font_path=FINE_FONT, top=None):
    """Centre-wrap the compliance line across the card.

    Anchored to an edge rather than a fixed y, so it stays put whatever the line
    count works out to: `bottom` px off the foot, or `top` px down from the head
    when that is given.
    """
    font = ImageFont.truetype(str(font_path), size * k)
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    lines = _wrap(d, text, font, img.width - 2 * margin * k)
    step = round(size * leading) * k
    y = top * k if top is not None else img.height - bottom * k - step * len(lines)
    for line in lines:
        d.text(((img.width - d.textlength(line, font=font)) / 2, y), line,
               font=font, fill=(255, 255, 255, alpha))
        y += step
    img.paste(layer, (0, 0), layer)
    return len(lines)


def render_card(out, plate, chart, buttons, chips, texts, w=1080, h=1620, scale=2,
                shadow=CARD_TEXT_SHADOW, button_shadow=CARD_BUTTON_SHADOW,
                disclosure=DISCLOSURE, disclosure_top=None):
    """Composite a market card at any scale from the 2x layer art.

    Coordinates are the Figma node coordinates, parent-relative, at 1x — the same
    numbers `clone` reports — so the Figma group stays the source of truth for
    layout and this only changes the pixels it is drawn into.
    """
    k = scale
    img = Image.open(plate).convert("RGB").resize((w * k, h * k), Image.LANCZOS)

    ch = Image.open(chart).convert("RGBA")
    cx, cy, cw, chh = chart_box = chips.pop("_chart_box")
    img.paste(ch.resize((cw * k, chh * k), Image.LANCZOS), (cx * k, cy * k),
              ch.resize((cw * k, chh * k), Image.LANCZOS))

    # Buttons get the same drop shadow as the text, in fixed px rather than a
    # fraction — a button is one size on every card, so it doesn't scale with
    # anything. Drawn under the fill so the colour stays flat.
    if button_shadow:
        bdx, bdy, bblur, balpha = button_shadow
        sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ds = ImageDraw.Draw(sh)
        for (bx, by, bw, bh, radius, colour) in buttons:
            ds.rounded_rectangle(((bx + bdx) * k, (by + bdy) * k,
                                  (bx + bw + bdx) * k - 1, (by + bh + bdy) * k - 1),
                                 radius=radius * k, fill=(0, 0, 0, balpha))
        sh = sh.filter(ImageFilter.GaussianBlur(bblur * k))
        img.paste(sh, (0, 0), sh)

    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for (bx, by, bw, bh, radius, colour) in buttons:
        d.rounded_rectangle((bx * k, by * k, (bx + bw) * k - 1, (by + bh) * k - 1),
                            radius=radius * k, fill=colour)
    img.paste(layer, (0, 0), layer)

    for path, (px, py, pw, ph) in chips.items():
        c = Image.open(path).convert("RGBA").resize((pw * k, ph * k), Image.LANCZOS)
        img.paste(c, (px * k, py * k), c)

    # Shadows go on one layer per text size, so the blur scales with the glyphs
    # — a single radius over the whole card smears the 40px labels or leaves the
    # 132px title with a hard edge. The glyphs themselves are still drawn
    # straight onto the card, exactly as before.
    # A text item may carry its own shadow as a 6th field — the payouts sit on the
    # busiest part of the photo and need more lift than the rest.
    if shadow:
        shades = {}
        for item in texts:
            tx, ty, text, size, colour = item[:5]
            sh_spec = item[5] if len(item) > 5 and item[5] else shadow
            dxf, dyf, blurf, alpha = sh_spec
            px = size * k
            sh = shades.setdefault((px, sh_spec), Image.new("RGBA", img.size, (0, 0, 0, 0)))
            ds = ImageDraw.Draw(sh)
            for i, line in enumerate(text.split("\n")):
                _ink_text(ds, tx * k + round(px * dxf),
                          ty * k + i * round(size * 1.17) * k + round(px * dyf),
                          line.strip(), px, (0, 0, 0, alpha))
        for (px, sh_spec), sh in shades.items():
            sh = sh.filter(ImageFilter.GaussianBlur(px * sh_spec[2]))
            img.paste(sh, (0, 0), sh)

    d = ImageDraw.Draw(img)
    for item in texts:
        tx, ty, text, size, colour = item[:5]
        for i, line in enumerate(text.split("\n")):
            _ink_text(d, tx * k, ty * k + i * round(size * 1.17) * k,
                      line.strip(), size * k, colour)

    if disclosure:
        draw_disclosure(img, disclosure, k=k, top=disclosure_top)

    img.save(out, quality=97, subsampling=0)
    return out
