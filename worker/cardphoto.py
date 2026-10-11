#!/usr/bin/env python3
"""Find 5:7 card photos of one player, with the caption proving who is in them.

cardcrop.py fixed the crop. This fixes the step before it: picking the photo.
A Liquipedia file merely NAMED after a player is not evidence it shows them —
that is how an Asuna frame shipped as bang. Riot caption and tag their own
library, so a frame their caption gives to one person, at the event the card
is about, is the one claim about identity the desk can actually check.

    ./cardphoto.py bang --out shots/ --want 2
    ./cardphoto.py Derke --out shots/ --event "Champions Shanghai" --want 3

Every candidate still goes through the crop rails, so a two-shot or a frame
with no face in focus is rejected rather than cropped onto a stranger.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hermes_images import faces, identity
from hermes_images.crop import crop_to_card
from hermes_images.flickr import ACCOUNTS, Flickr

# Riot name everyone in frame, with their position, before the event clause:
# "leaf (L) and trent of G2 Esports arrive to compete during VALORANT
# Champions", "bang of 100 Thieves, right, celebrates during...". Tags do not
# always carry the second person, so the tag rail passes those frames, and the
# face rail passes them too whenever one of the two is slightly out of focus.
# A caption that bothers to say WHERE someone is standing is a caption about
# more than one person, and a face card wants one.
_EVENT = re.compile(r"\s+(?:during|at)\s+VALORANT\b", re.I)
_MULTI = re.compile(
    r"\(\s*[LR]\s*\)|,\s*(?:left|right|center|centre)\b|\band\b|&", re.I)


def caption_names_two(desc: str) -> bool:
    """True when the caption names or positions more than one person."""
    text = (desc or "").strip()
    if not text:
        return False
    cut = _EVENT.search(text)
    return bool(_MULTI.search(text[:cut.start()] if cut else text))


# Flickr's datetaken is when Riot processed the frame, not when they shot it:
# two Cryocells portraits from the SAME "Features Day on September 20" carry
# datetaken 2026-09-22 and 2026-09-23, so a date-based rotation treats one
# shoot as two and ships the same look twice. The caption names the shoot.
_SHOOT = re.compile(r"\b(?:during|at)\s+(.+)$", re.I | re.S)
_WHERE = re.compile(r"(?:\s+at the venue)?(?:\s+in\s+[A-Z][\w']*(?:[ ,]+[A-Z][\w']*)*)?\.?\s*$")


def shoot_key(desc: str) -> str:
    """The session a frame comes from, as Riot's own caption names it."""
    m = _SHOOT.search((desc or "").strip())
    text = _WHERE.sub("", (m.group(1) if m else (desc or "")).strip())
    return re.sub(r"\s+", " ", text).strip().lower()


def api_key() -> str:
    key = os.environ.get("FLICKR_API_KEY", "").strip()
    if key:
        return key
    out = subprocess.run(
        ["gcloud", "secrets", "versions", "access", "latest", "--secret=flickr-api-key"],
        capture_output=True, text=True, check=False)
    if out.returncode != 0:
        raise SystemExit(f"no FLICKR_API_KEY and Secret Manager said: {out.stderr.strip()}")
    return out.stdout.strip()


def candidates(fl: Flickr, handle: str, others: list[str], event: str,
               accounts: list[str]) -> list[dict]:
    """Frames the library gives to this player alone, biggest first."""
    pool, seen = [], set()
    for account in accounts:
        for photo in fl.search(account, handle, per_page=60):
            pid = str(photo.get("id") or "")
            if pid in seen:
                continue
            seen.add(pid)
            # The one checkable identity claim: Riot's own tags name this
            # player and no other player the caller named.
            if not identity.names_only_one_of(photo, [handle], others):
                continue
            size = identity.best_size(photo)
            if not size:
                continue
            desc = (photo.get("description") or {}).get("_content", "") or ""
            # Keeps a card off an old-team, old-era frame: bang's library
            # still holds his Sentinels photos from Champions Paris 2025.
            if event and event.lower() not in desc.lower():
                continue
            if caption_names_two(desc):
                continue
            pool.append({**photo, **size, "account": account, "desc": desc})
    return identity.rank_by_size_then_date(pool)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("handle")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--want", type=int, default=2)
    ap.add_argument("--event", default="Champions Shanghai",
                    help="substring the caption must carry; keeps a card off an "
                         "old-team, old-era frame. Pass '' to search everything.")
    ap.add_argument("--not", dest="others", default="",
                    help="comma-separated handles that must NOT be tagged")
    ap.add_argument("--accounts", default="global,americas,emea,pacific")
    a = ap.parse_args()

    a.out.mkdir(parents=True, exist_ok=True)
    raw = a.out / "_raw"
    raw.mkdir(exist_ok=True)
    fl = Flickr(api_key(), raw)
    others = [h.strip() for h in a.others.split(",") if h.strip()]
    accounts = [x for x in a.accounts.split(",") if x in ACCOUNTS]

    pool = candidates(fl, a.handle, others, a.event, accounts)
    print(f"{a.handle}: {len(pool)} caption-verified candidate(s)")
    kept, shoots = 0, set()
    for photo in pool:
        if kept >= a.want:
            break
        src = raw / f"{a.handle}-{photo['id']}.jpg"
        if not src.exists() and not fl.download(photo, src):
            continue
        # Never two frames from the same shoot: George's rotation rule.
        shoot = shoot_key(photo["desc"])
        if shoot and shoot in shoots:
            continue
        seen = faces.detect(src)
        if faces.crowded(seen):
            print(f"  skip {photo['id']}: more than one face in focus")
            continue
        if faces.faceless(seen):
            print(f"  skip {photo['id']}: no face in focus")
            continue
        dest = a.out / f"{a.handle}-{photo['id']}.card.jpg"
        try:
            crop_to_card(src, dest, group=False, face=faces.primary(seen))
        except Exception as exc:  # noqa: BLE001
            print(f"  skip {photo['id']}: {exc}")
            continue
        shoots.add(shoot)
        kept += 1
        print(f"  ok {dest.name}  [{shoot[:52]}]")
    if kept < a.want:
        print(f"  only {kept}/{a.want} usable")
    return 0 if kept else 1


if __name__ == "__main__":
    raise SystemExit(main())
