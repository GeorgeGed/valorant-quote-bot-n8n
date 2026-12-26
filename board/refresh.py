#!/usr/bin/env python3
"""Turn the latest published deck into the Quote Desk page.

    python board/refresh.py              # fetch the latest deck and build
    python board/refresh.py --no-fetch   # rebuild from what is already on disk

Reads gs://polymarketval-decks/latest.json, pulls the card data and full-size
5:7 photos out of that deck, adds the verified politics cards, and writes
~/quote-board/pub ready to publish, with publish-plan.json saying which files
to send. Reads the cloud; never writes to it.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import vodcheck  # board/vodcheck.py: each Twitch card's time checked against the stream audio
except Exception as exc:  # noqa: BLE001 - the desk is built without the check rather than not at all
    vodcheck = None
    print("VOD time check unavailable:", exc, file=sys.stderr)

try:
    # The worker's own name rules (worker/editorial.py), for repair_names(). Last on the path, so
    # nothing in board/ is ever shadowed by a worker module of the same name.
    sys.path.append(str(Path(__file__).resolve().parent.parent / "worker"))
    import editorial
except Exception as exc:  # noqa: BLE001 - a desk with a misheard name beats no desk
    editorial = None
    print("name repair unavailable:", exc, file=sys.stderr)

HOME = Path(os.environ.get("QUOTE_BOARD_HOME", str(Path.home() / "quote-board")))
PUB = HOME / "pub"
IMG = PUB / "img"
POLITICS = Path(os.environ.get("POLITICS_DATA", str(Path.home() / "politics-data"))) / "out"
LATEST = "https://storage.googleapis.com/polymarketval-decks/latest.json"
# Per publish, page included. The tool's cap is 64MiB, but the client refuses less, probably because
# it encodes the files, which adds about a third. On 11 Dec a 51.5MB call (39.2MB of photos plus the
# 12.3MB page of a 295-card deck) was refused with "The files could not be attached", while three
# 42.3-42.6MB calls went through. So stay at what is proven.
MAX_FILES, MAX_BYTES = 230, 42 * 1000 * 1000
MAX_VERSION_FILES, MAX_PAGE_BYTES = 505, 15_500_000  # Artifact caps: 511 files a version, 16MB page
# A version also holds at most 256MB. 22 Nov 2026: a 288-card Kickoff deck had 576 photos
# (158MB) and 16.2MB of thumbnails, so every morning try stopped at OVER CAP. Photos now
# travel in pack files (pack_photos) and thumbnails shrink to fit (shrink_thumbs): bytes,
# not file counts, are what a big day runs into.
MAX_VERSION_BYTES = 250_000_000
PACK_BYTES = 4_000_000   # target size of one photo pack


def get(url: str, tries: int = 3) -> bytes:
    """One GET with a 60s socket timeout and two retries. A socket that a Mac dark
    wake dropped fails in a minute and is tried again, instead of riding out the
    morning script's 9-minute limit (13 Nov: refresh.py ran past 10 minutes)."""
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": "quote-board/1.0", "Cache-Control": "no-cache"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except (OSError, TimeoutError):
            if attempt == tries - 1:
                raise


def deck_cards(html: str) -> list[dict]:
    """The CARDS array out of a rendered deck, respecting strings."""
    start = html.index("const CARDS = [") + len("const CARDS = ")
    depth, i, in_str, esc = 0, start, False, False
    while True:
        c = html[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                break
        i += 1
    return json.loads(html[start:i + 1].replace("<\\/", "</"), strict=False)


def twitch_app() -> tuple[str, str]:
    """The Twitch app's client id and secret.

    The cloud desk job (board/cloud_desk.py, 21 Dec 2026) has no gcloud; Cloud Run hands it the
    same two Secret Manager secrets as TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET. On the Mac they
    are unset and gcloud reads the secrets, as before."""
    cid, sec = os.environ.get("TWITCH_CLIENT_ID", "").strip(), os.environ.get("TWITCH_CLIENT_SECRET", "").strip()
    if cid and sec:
        return cid, sec
    secret = lambda n: subprocess.run(
        ["gcloud", "secrets", "versions", "access", "latest", f"--secret={n}"],
        capture_output=True, text=True, check=True, timeout=30).stdout.strip()
    return secret("twitch-client-id"), secret("twitch-client-secret")


def live_twitch(vods: set[str]) -> set[str] | None:
    """Which Twitch VOD ids still exist, or None if the check could not run."""
    try:
        cid, sec = twitch_app()
        body = urllib.parse.urlencode({"client_id": cid, "client_secret": sec, "grant_type": "client_credentials"}).encode()
        tok = json.load(urllib.request.urlopen(urllib.request.Request("https://id.twitch.tv/oauth2/token", data=body), timeout=30))["access_token"]
        alive: set[str] = set()
        ids = sorted(vods)
        for i in range(0, len(ids), 100):
            q = "&".join("id=" + v for v in ids[i:i + 100])
            req = urllib.request.Request("https://api.twitch.tv/helix/videos?" + q,
                                         headers={"Client-ID": cid, "Authorization": "Bearer " + tok})
            alive |= {v["id"] for v in json.load(urllib.request.urlopen(req, timeout=30))["data"]}
        return alive
    except Exception as exc:  # noqa: BLE001 - an unchecked link is shown as unchecked
        print("VOD check unavailable:", exc, file=sys.stderr)
        return None


def card_date(text: str, deck_day: dt.date) -> str:
    m = re.search(r",? ([A-Z][a-z]{2}) (\d{1,2})\]\s*$", text)
    if not m:
        return ""
    day = dt.datetime.strptime(f"{m[1]} {m[2]} {deck_day.year}", "%b %d %Y").date()
    if day > deck_day:
        day = day.replace(year=day.year - 1)
    return day.isoformat()


def upload_day(card: dict, deck_day: dt.date, built: dt.datetime | None = None) -> str:
    """A card's date when it has no closing "[Source, Mon DD]" line: the day its video went up.

    YouTube cards never carry that line (the cloud cannot ask YouTube for a date), so the deck
    sends the upload date as `uploaded` (render_deck.upload_date). `vodAgeDays`, counted from
    when the deck was built, is the fallback. Neither known -> '': the card is dated by
    nothing, and with_carry will not keep it, rather than dating it by when we first saw it.
    """
    raw = str(card.get("uploaded") or "").strip()
    try:
        return dt.date.fromisoformat(raw).isoformat()
    except ValueError:
        pass
    age = card.get("vodAgeDays")
    if isinstance(age, (int, float)) and not isinstance(age, bool) and age >= 0:
        built = built or dt.datetime.combine(deck_day, dt.time(5, 30), dt.timezone.utc)
        return (built - dt.timedelta(days=float(age))).date().isoformat()
    return ""


# George, 14 Nov 2026: "remove mini from the quote desk". Coach Mini (twitch coachmini) is off the
# Twitch list on the cloud job too; this also catches him on YouTube clip channels (Valtalk carries
# him). Matched on the speaker and the byline, spaces and case ignored. Not the Turkish player Mini.
REMOVED_SPEAKERS = {"coachmini"}


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def removed_speaker(card: dict) -> bool:
    byline = re.match(r"\s*🎙️\s*(.+?)\s+(?:[\U0001F1E6-\U0001F1FF]{2}\s+)?on\b", card.get("text") or "")
    names = {_squash(card.get("speaker", ""))} | ({_squash(byline[1])} if byline else set())
    return bool(names & REMOVED_SPEAKERS)


# George, 18 Dec 2026: "why are you giving me these quotes in brazilian too". The cloud job transcribes a
# stream in whatever language it is in, and lukxo (LOUD) streams in Portuguese, so his card reached the desk
# word for word in Portuguese. The desk is English only: a card whose quote is mostly Portuguese or Spanish
# function words is left off. On the 18 Dec deck lukxo's card scored 0.33 and every English card 0.00.
NOT_ENGLISH_WORDS = frozenset("""
    que não nao muito para como pero está estão você voce vocês obrigado obrigada gente então entao
    porque pelo pela isso aqui agora sempre também tambem fazer tudo nós eles elas uma umas uns dos das
    minha meu nossa nosso quando onde quem qual mais menos ainda já gracias porqué qué estoy estamos
    nosotros ustedes eu ele tava tá pra pô mano cara tipo ser foi só esse essa esses essas jogar jogou
    muy pues bueno equipo hermano tenemos jugar
""".split())


def not_english(card: dict) -> bool:
    text = card.get("text") or ""
    quoted = re.search(r'["“](.+)["”]', text, re.S)
    body = quoted.group(1) if quoted else text.split("\n", 1)[-1]
    words = [w.lower() for w in re.findall(r"[^\W\d_]+", body, re.UNICODE)]
    hits = sum(1 for w in words if w in NOT_ENGLISH_WORDS)
    return hits >= 4 and hits / len(words) >= 0.10


# George, 18 Dec 2026: "find this clip too the vod link is wrong". 17 of Sliggy's cards that night opened
# the VOD three minutes before the quote: the cloud job's download of his stream came out short. Each
# Twitch card's time is now checked against the stream audio and moved when it is wrong (board/vodcheck.py).
# morning.py stops this script after 540s and says when, in QUOTE_BOARD_REFRESH_DEADLINE; the check gets
# what is left of that less VODCHECK_RESERVE for the steps after it, at most 10 minutes, and follow_ups
# (which could take 330s on a slow bucket) now fits itself into what is left too.
VODCHECK_RESERVE = 180


def refresh_left() -> float:
    """Seconds until morning.py stops this script; a day when it was started by hand."""
    try:
        return float(os.environ["QUOTE_BOARD_REFRESH_DEADLINE"]) - time.time()
    except (KeyError, ValueError):
        return 86400.0


def check_vod_times(rows: list[dict]) -> None:
    """Never fatal: a card the check cannot settle keeps the deck's time."""
    if vodcheck is None or vodcheck.BUDGET <= 0:
        return
    try:
        vodcheck.check(rows, cache=HOME / "vodcheck.json",
                       budget=min(vodcheck.BUDGET, refresh_left() - VODCHECK_RESERVE))
    except Exception as exc:  # noqa: BLE001
        print(f"VOD time check failed ({type(exc).__name__}: {exc}); the cards keep the deck's times")


FLAG = "[\U0001F1E6-\U0001F1FF]{2}"


def flag_team(body: str, team: str) -> str:
    """The team's flag after its first mention in the quote, as the worker puts it, unless it has one."""
    flag = editorial.team_flag(team)
    name = rf"(?<![\w-]){re.escape(team)}(?![\w-])"
    if not flag or re.search(rf"{name}\s*{FLAG}", body):
        return body
    return re.sub(name, lambda m: f"{m[0]} {flag}", body, count=1)


def repair_names(rows: list[dict]) -> int:
    """Put right a misheard team or agent on a finished card, with the worker's rules.

    George, 26 Dec 2026: "why is LOUD spelt wrong?" Three cards said "L0ud". The worker repairs names
    when it cuts a card, so a new rule reaches only cards cut after it is deployed: this pass brings
    it to the cards already in a deck or in carry/. Teams get their flag in the quote and stay plain
    in the lead-in, the house style. A card's key is taken before this, so a used card stays used."""
    if editorial is None:
        return 0
    count = 0
    for r in rows:
        head, gap, body = (r.get("text") or "").partition("\n\n")
        if not gap:
            continue
        head, teams = editorial.repair_team_names(head)
        fixed, more = editorial.repair_team_names(body)
        for note in editorial.repair_digit_teams(body)[1]:
            fixed = flag_team(fixed, note.split("→")[1].strip())
        fixed, words = editorial.repair_vocabulary(fixed)
        fixed, sounds = editorial.repair_homophones(fixed)
        head, agents = editorial.repair_agent_names(head, fixed)
        fixed = editorial.capital_i(fixed)
        notes = list(dict.fromkeys([*teams, *more, *words, *sounds, *agents]))
        if not notes:
            r["text"] = head + gap + fixed      # at most a capital "I"
            continue
        r["text"] = head + gap + fixed
        wrong = [n.split("→")[0].strip().lower() for n in notes]
        r["notes"] = [n for n in r.get("notes") or []
                      if not any(str(n).lower().startswith(f"'{w}' is not in roster") for w in wrong)]
        r["notes"] += [f"name repaired: {n}" for n in notes]
        count += 1
    if count:
        print(f"repaired misheard names on {count} card(s)")
    return count


def valorant(cards: list[dict], deck_day: dt.date, built: dt.datetime | None = None) -> list[dict]:
    dropped = [c for c in cards if removed_speaker(c)]
    if dropped:
        print(f"left off {len(dropped)} card(s) from removed speakers ({', '.join(sorted(REMOVED_SPEAKERS))})")
    cards = [c for c in cards if not removed_speaker(c)]
    foreign = [c for c in cards if not_english(c)]
    if foreign:
        print(f"left off {len(foreign)} card(s) not in English: "
              + ", ".join(f"#{c.get('n')} {c.get('speaker')}" for c in foreign))
    cards = [c for c in cards if not not_english(c)]
    twitch = {m[1] for c in cards if (m := re.search(r"twitch\.tv/videos/(\d+)", c.get("vod") or ""))}
    alive = live_twitch(twitch)
    rows = []
    for c in cards:
        images = []
        for i, f in enumerate(c.get("files") or []):
            b64 = f.split(",", 1)[1]
            raw = base64.b64decode(b64 + "=" * (-len(b64) % 4))
            name = f"c{c['n']:03d}-{i}.jpg"
            (IMG / name).write_bytes(raw)
            images.append({"path": f"img/{name}", "bytes": len(raw)})
        m = re.search(r"twitch\.tv/videos/(\d+)", c.get("vod") or "")
        secs = c.get("vodSeconds") or 0
        if m:
            ok = (m[1] in alive) if alive is not None else None
        else:
            ok = c.get("at", 0) < secs if secs else None
        rows.append({
            "n": c["n"], "id": c.get("id"), "speaker": c.get("speaker", ""), "text": c.get("text", ""),
            "at": c.get("at", 0), "vod": c.get("vod", ""), "vodSeconds": secs,
            "voiceHold": bool(c.get("voiceHold")), "standalone": c.get("standalone", ""),
            "subjects": c.get("subjects", []),
            "about": c.get("about", ""), "shelf": c.get("shelf", ""), "chars": c.get("chars", 0),
            "notes": [(x.get("full") if isinstance(x, dict) else x) for x in c.get("notes") or []],
            "fit": c.get("fit", 0), "why": c.get("fitWhy", []), "alive": ok, "bare": [],
            "date": card_date(c.get("text", ""), deck_day) or upload_day(c, deck_day, built),
            "uploaded": upload_day(c, deck_day, built),
            "thumbs": c.get("thumbs", []), "images": images,
            # pos is the page's order within a tier (build_desk.py bestOrder): the deck's own order.
            "key": card_key(c), "src": source_id(c.get("vod", "")), "pos": c["n"],
        })
    check_vod_times(rows)
    repair_names(rows)
    return rows


CARRY = HOME / "carry"
# A deck never deals a card twice, so a card not used on its day used to be gone the next morning.
# George, 26 Dec 2026: "what happened to the rest of the quotes being added like they usually are as an
# option? ... why are there only 8 quotes?" Over Christmas a night gives 5 to 10 cards, while some 500
# from the week before had been dropped unused. So every deck's best cards now stay for KEEP_DAYS days,
# the deck's own day included, in the page's closed "Earlier days" group: a quiet night still opens on
# a full desk, and the page hides the ones he has used. Before that only YouTube and X cards stayed (3,
# then 4 days: he wants those most, 9-10 Nov) and, from 21 Dec, a top-up's cards for one more morning.
KEEP_DAYS = int(os.environ.get("QUOTE_BOARD_KEEP_DAYS", "7"))
KEEP_PER_DECK = 25      # the best of each deck besides its YouTube, X and top-up cards: a card is about
                        # 0.5MB of photos, and carry/ travels between the Mac and the cloud every day
KEEP_PER_SPEAKER = 10   # ...at most this many of one streamer (the page's CAP): one can fill a deck
KEEP_SHOWN = 80         # "Earlier days" is filled up to this many, newest deck first
# A quote the deck says lasts hours or days (a match about to be played) is stale long before the week
# is out: how many mornings after its deck it may still be shown.
SHELF_MORNINGS = {"hours": 1, "days": 2}


def is_youtube(row: dict) -> bool:
    return "youtube.com" in (row.get("vod") or "") or "youtu.be" in (row.get("vod") or "")


X_POST = re.compile(r"^https://x\.com/\w{1,15}/status/(\d+)")


def is_x_post(row: dict) -> bool:
    """A card cut from an X video post (worker/x_inbox.py, 21 Dec 2026). Carried like a YouTube card:
    the same clip path, posted far less often than a streamer streams, dated by the post."""
    return bool(X_POST.match(row.get("vod") or ""))


def from_a_video(row: dict) -> bool:
    """A YouTube or X card: dated by its upload, and always kept (keep_youtube)."""
    return is_youtube(row) or is_x_post(row)


# The note a kept card carries on the page. build_desk.py (isCarried), vodcheck.py (desk_order) and
# apply_names.py know a kept card by these prefixes too.
CARRY_NOTE = "YouTube card kept from"
TOPUP_NOTE = "Top-up card kept from"
KEPT_NOTE = "Card kept from"
KEPT_NOTES = (CARRY_NOTE, TOPUP_NOTE, KEPT_NOTE)
PAGE_MARGIN = 400_000   # bytes the page adds around the card data: template, "after" lines


def window_day(row: dict) -> str:
    """The day a YouTube or X card is from: the upload, else the card's own date."""
    return row.get("uploaded") or row.get("date") or ""


def without_carry_note(notes) -> list:
    return [n for n in notes or [] if not (isinstance(n, str) and n.startswith(KEPT_NOTES))]


def kept_from(row: dict) -> str:
    """The day of the deck (or top-up) a kept card came in, '' when its file does not say."""
    return str(row.get("topupDay") or row.get("carriedFrom") or "")


def carry_alive(row: dict, deck_day: dt.date) -> bool:
    """Whether a card in carry/ may still be shown on deck_day's page: KEEP_DAYS days from the deck it
    came in, less for a quote that goes stale sooner (SHELF_MORNINGS)."""
    try:
        first = dt.date.fromisoformat(kept_from(row))
    except ValueError:   # a damaged file is cleared
        return False
    mornings = min(KEEP_DAYS - 1, SHELF_MORNINGS.get(row.get("shelf"), KEEP_DAYS - 1))
    return deck_day <= first + dt.timedelta(days=mornings)


def rank(row: dict) -> tuple:
    """A card's place as the page ranks it (build_desk.py): stands alone, then needs setup, then voice
    doubt; one that goes stale soon after the rest; then the deck's own order."""
    tier = {"stands_alone": 0, "voice_doubt": 2}.get(row.get("standalone"), 1)
    place = next((row[k] for k in ("deckPos", "pos", "n") if row.get(k) is not None), 0)
    return (3 if row.get("voiceHold") else tier, row.get("shelf") in SHELF_MORNINGS, place)


# A card's lasting name (George, 20 Dec 2026: a card he has used moves to a Used section and
# stays there). The deck's card id hashes the start second too, and a rebuilt deck can re-time
# a card by a second, so the key is the source video plus the quoted words, taken from the
# deck's own text before any name repair. The page computes the same quoted words to spot a
# later card that re-cuts a passage he already used (build_desk.py qwords()).
QUOTED = re.compile('["\u201c](.+)["\u201d]', re.S)


def quote_words(text: str) -> list[str]:
    t = (text or "").replace("\u2019", "'")
    m = QUOTED.search(t)
    body = m.group(1) if m else t.split("\n", 1)[-1]
    return re.findall(r"[a-z0-9']+", body.lower())


def source_id(vod: str) -> str:
    m = re.search(r"twitch\.tv/videos/(\d+)", vod or "")
    if m:
        return m[1]
    m = re.search(r"(?:[?&]v=|youtu\.be/|/shorts/|/live/)([\w-]{11})", vod or "")
    if m:
        return "yt-" + m[1]
    m = X_POST.match(vod or "")
    return "x-" + m[1] if m else "none"


def card_key(row: dict) -> str:
    words = " ".join(quote_words(row.get("text", "")))
    return source_id(row.get("vod", "")) + "-" + hashlib.sha1(words.encode()).hexdigest()[:12]


def ensure_key(row: dict) -> dict:
    """key and src for a row made before 20 Dec 2026 (a carried card, an older desk-data.json)."""
    if not row.get("key"):
        row["key"] = card_key(row)
    if not row.get("src"):
        row["src"] = source_id(row.get("vod", ""))
    return row


def trigrams(words: list[str]) -> set:
    return {" ".join(words[i:i + 3]) for i in range(len(words) - 2)}


def same_passage(a: list[str], b: list[str], share: float = 0.6) -> bool:
    """Two cuts of one stretch of speech: most of the shorter one's three-word runs are in the other."""
    ta, tb = trigrams(a), trigrams(b)
    return bool(ta and tb) and len(ta & tb) / min(len(ta), len(tb)) >= share


# Today's photos may use this much of a version; the rest is for carried YouTube cards.
TODAY_PHOTO_SHARE = 0.9


def fit_today(rows: list[dict]) -> list[dict]:
    """Keep today's cards, best first, while their photos fit a version.

    George, 25 Nov 2026: "not enough quotes". The cloud deck's per-stream cap went from 40
    to 120 the same day, and a deck over about 400 cards carries more photos than one
    Artifact version holds (MAX_VERSION_BYTES). plan() refuses a version that big, which
    is what kept the desk on 21 Nov all morning on 22 Nov. So the cards that do not fit
    are left off here, from the end of the deck order (the deck sorts best first and
    holds last), and the count is printed: a cap nobody hears about reads as a thin day.
    """
    budget = int((MAX_VERSION_BYTES - MAX_PAGE_BYTES) * TODAY_PHOTO_SHARE)
    kept, used = [], 0
    for r in rows:
        cost = sum(im.get("bytes", 0) for im in r.get("images") or [])
        if used + cost > budget:
            continue
        kept.append(r)
        used += cost
    left = len(rows) - len(kept)
    if left:
        print(f"left {left} of {len(rows)} cards off: their photos would not fit one Artifact version "
              f"({used / 1e6:.0f}MB of {budget / 1e6:.0f}MB kept)")
        dropped = {r.get("id") for r in rows} - {r.get("id") for r in kept}
        for r in rows:
            if r.get("id") in dropped:
                for im in r.get("images") or []:
                    (PUB / im["path"]).unlink(missing_ok=True)
    return kept


def keep_card(row: dict, deck_day: dt.date, **extra) -> None:
    """Copy one card and its photos into carry/. Runs before pack_photos, while each photo is its own file."""
    (CARRY / "img").mkdir(parents=True, exist_ok=True)
    kept = {k: v for k, v in row.items() if k not in ("added", "carried", "pos")}   # today's page only
    if row.get("pos") is not None:
        kept["deckPos"] = row["pos"]
    kept["notes"] = without_carry_note(row.get("notes"))
    kept["images"] = []
    for i, im in enumerate(row.get("images") or []):
        name = f"{row['id']}-{i}.jpg"
        if (PUB / im["path"]).is_file():   # a missing photo never stops a build
            shutil.copyfile(PUB / im["path"], CARRY / "img" / name)
            kept["images"].append({"path": name, "bytes": im.get("bytes", 0)})
    kept["carriedFrom"] = deck_day.isoformat()
    kept.update(extra)
    (CARRY / f"{row['id']}.json").write_text(json.dumps(kept))


def keep_youtube(rows: list[dict], deck_day: dt.date) -> int:
    """Keep every YouTube and X card of this deck for later mornings.

    One uploaded over KEEP_DAYS days ago is not kept (a September interview is not news, George,
    10 Nov), nor one with no upload date. Returns how many had none."""
    (CARRY / "img").mkdir(parents=True, exist_ok=True)
    oldest = (deck_day - dt.timedelta(days=KEEP_DAYS - 1)).isoformat()
    undated = 0
    for r in rows:
        if not from_a_video(r) or not r.get("id"):
            continue
        if not window_day(r):
            undated += 1
        elif window_day(r) >= oldest:
            keep_card(r, deck_day)
    if undated:
        print(f"{undated} YouTube card(s) have no upload date and will not be kept for later mornings")
    return undated


def keep_best(rows: list[dict], deck_day: dt.date) -> int:
    """Keep the best of this deck's other cards, in the page's own order.

    Not one whose speaker the desk doubts: he has never posted one of those (20 Dec 2026)."""
    count: dict = {}
    done = 0
    for r in sorted(rows, key=rank):
        who = r.get("speaker")
        if (done >= KEEP_PER_DECK or from_a_video(r) or not r.get("id") or rank(r)[0] >= 2
                or count.get(who, 0) >= KEEP_PER_SPEAKER):
            continue
        keep_card(r, deck_day)
        count[who] = count.get(who, 0) + 1
        done += 1
    return done


# George, 21 Dec 2026: a card that a same-day top-up adds in the evening was gone the next
# morning. The 05:30 deck leaves out every card already published (VQD_DECK_KEEP_IDS), so an evening
# card he had not used that night never came back. Every one of a top-up's cards is kept, not only the
# best, and the next morning shows them all.
def keep_topup(rows: list[dict], deck_day: dt.date) -> int:
    """Keep a top-up's new cards. Runs in topup() before pack_photos."""
    done = 0
    for r in rows:
        if r.get("id"):
            keep_card(r, deck_day, topupDay=deck_day.isoformat(), topupSince=r.get("added") or "")
            done += 1
    return done


def recheck_kept(rows: list[dict]) -> None:
    """A kept card's link, looked at again: is the stream still up, and is the time right? A card the
    cloud added in the evening has never been checked against the stream (the image has no
    whisper.cpp). What is found goes back to carry/, so each card is listened to once."""
    twitch = [r for r in rows if re.search(r"twitch\.tv/videos/(\d+)", r.get("vod") or "")]
    if not twitch:
        return
    video = {r["id"]: re.search(r"twitch\.tv/videos/(\d+)", r["vod"])[1] for r in twitch}
    alive = live_twitch(set(video.values()))
    if alive is not None:
        for r in twitch:
            r["alive"] = video[r["id"]] in alive
    fresh = [r for r in twitch if r.get("atCheck") in (None, "", "unchecked")]
    if not fresh:
        return
    check_vod_times(fresh)
    for r in fresh:
        path = CARRY / f"{r['id']}.json"
        if r.get("atCheck") in (None, "", "unchecked") or not path.is_file():
            continue
        kept = json.loads(path.read_text())
        kept.update({k: r[k] for k in ("at", "deckAt", "atCheck") if k in r})
        kept["notes"] = without_carry_note(r.get("notes"))
        path.write_text(json.dumps(kept))


def with_carry(rows: list[dict], deck_day: dt.date) -> list[dict]:
    """Keep this deck's cards for later mornings, and add the ones earlier decks left in carry/."""
    keep_youtube(rows, deck_day)
    keep_best(rows, deck_day)
    have = {r.get("id") for r in rows}
    texts = {r.get("text") for r in rows}
    keys = {r.get("key") for r in rows if r.get("key")}
    spoken = [(r.get("src"), quote_words(r.get("text", ""))) for r in rows]
    candidates, foreign = [], []
    for path in sorted(CARRY.glob("*.json")):
        try:
            row = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not carry_alive(row, deck_day):
            for im in row.get("images") or []:
                (CARRY / "img" / im["path"]).unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            continue
        if row.get("id") in have or row.get("text") in texts or removed_speaker(row):
            continue
        # English only (George, 18 Dec 2026) holds for carried cards too: carry/ can still hold a
        # card kept before valorant() checked the language (lukxo's Portuguese card of 17 Dec).
        if not_english(row):
            foreign.append(row)
            continue
        ensure_key(row)
        # Today's deck cut the same stretch of the same video again: today's card stands for it.
        words = quote_words(row.get("text", ""))
        if row["key"] in keys or any(src == row["src"] and same_passage(words, w) for src, w in spoken):
            continue
        candidates.append((row, words))
    for photo in (CARRY / "img").iterdir():   # left behind by a copy that never finished
        if not (CARRY / (photo.stem.rsplit("-", 1)[0] + ".json")).is_file():
            photo.unlink()
    # Two kept cards can cut the same stretch too (a YouTube card and a top-up's re-cut of it):
    # the one kept most recently stands for both, so no card shows twice.
    candidates.sort(key=lambda rw: rw[0].get("carriedFrom") or "", reverse=True)
    waiting, taken = [], []
    for row, words in candidates:
        if any(o["key"] == row["key"] or (o["src"] == row["src"] and same_passage(words, w)) for o, w in taken):
            continue
        taken.append((row, words))
        waiting.append(row)
    if foreign:
        print(f"left off {len(foreign)} carried card(s) not in English: "
              + ", ".join(f"{r.get('speaker')} (from the {kept_from(r)} deck)" for r in foreign))
    # Newest deck first, each deck's best first. YouTube and X cards, and last evening's top-up, are
    # all shown; the rest fill the group up to KEEP_SHOWN.
    yesterday = (deck_day - dt.timedelta(days=1)).isoformat()

    def always(r: dict) -> bool:
        return from_a_video(r) or (r.get("topupDay") or "") >= yesterday

    def order(r: dict) -> tuple:
        return (-dt.date.fromisoformat(kept_from(r)).toordinal(), rank(r))

    waiting.sort(key=lambda r: (not always(r), order(r)))
    room = max(KEEP_SHOWN, sum(1 for r in waiting if always(r)))
    spare, waiting = max(0, len(waiting) - room), waiting[:room]
    # The Artifact caps (plan()): a version holds 256MB and the page 16MB, and today's cards come
    # first. Carried cards fill what is left; any that do not fit stay in carry/ and are tried again
    # tomorrow. Photos are packed (pack_photos), so their bytes count here, not their number.
    photos_left = MAX_VERSION_BYTES - MAX_PAGE_BYTES - sum(
        im.get("bytes", 0) for r in rows for im in r.get("images") or [])
    bytes_left = MAX_PAGE_BYTES - PAGE_MARGIN - len(json.dumps(rows))
    # An evening top-up can add 100+ cards to a morning deck of 240: their page previews alone
    # would not fit beside today's cards. Kept cards sit in a closed group, so their previews
    # shrink first (the photos he downloads stay full size); only what still does not fit is left off.
    need = sum(len(json.dumps(r)) + 200 for r in waiting)
    if need > bytes_left:
        shrunk = shrink_thumbs(waiting, max(0, _thumb_bytes(waiting) - (need - bytes_left)))
        if shrunk:
            print(f"shrank {shrunk} thumbnails of carried cards so they fit beside today's")
    added, left_off = [], 0
    for row in waiting:
        sources = [CARRY / "img" / im["path"] for im in row.get("images") or []]
        sources = [s for s in sources if s.is_file()]
        when = row.get("carriedFrom") or ""
        # The page keeps carried cards below today's, in their own group (build_desk.py).
        row["carried"] = when or True
        since = row.get("topupSince")
        note = (f"{CARRY_NOTE} the {when} deck (uploaded {window_day(row)})" if from_a_video(row)
                else f"{TOPUP_NOTE} the {row['topupDay']} top-up" + (f" (new since {since} that day)" if since else "")
                if row.get("topupDay") else f"{KEPT_NOTE} the {when} deck")
        row["notes"] = without_carry_note(row.get("notes")) + [
            f"{note}: a card you have not used stays in Earlier days for {KEEP_DAYS} days."]
        cost = len(json.dumps(row)) + 200
        photo_bytes = sum(s.stat().st_size for s in sources)
        if photo_bytes > photos_left or cost > bytes_left:
            left_off += 1
            continue
        images = []
        for i, src in enumerate(sources):
            name = f"yt-{row['id']}-{i}.jpg"
            shutil.copyfile(src, IMG / name)
            images.append({"path": f"img/{name}", "bytes": src.stat().st_size})
        row["images"] = images
        photos_left -= photo_bytes
        bytes_left -= cost
        added.append(row)
    repair_names(added)
    recheck_kept(added)
    nxt = max((r.get("n") or 0 for r in rows), default=0) + 1
    added.sort(key=order)
    for i, row in enumerate(added):
        row["n"] = row["pos"] = nxt + i
        for k in ("carriedFrom", "deckPos"):   # carry/ keeps these; the page has `carried` and pos
            row.pop(k, None)
    if added:
        videos = sum(1 for r in added if from_a_video(r))
        late = sum(1 for r in added if not from_a_video(r) and (r.get("topupDay") or "") >= yesterday)
        print(f"carried {len(added)} unused card(s) from the last {KEEP_DAYS} days' decks: {videos} from YouTube or X, "
              f"{late} from last evening's top-up, {len(added) - videos - late} more"
              + (f" ({spare} more wait in carry/)" if spare else ""))
    if left_off:
        print(f"left {left_off} carried card(s) off today's page: the Artifact size caps are full")
    return rows + added


def _thumb_bytes(rows: list[dict]) -> int:
    return sum(len(t) for r in rows for t in r.get("thumbs") or [] if isinstance(t, str))


def shrink_thumbs(rows: list[dict], budget: int) -> int:
    """Re-encode the page's embedded thumbnails smaller until they fit `budget` bytes.

    The thumbnails are only the small previews on the page; the photos George downloads
    are the full-size files and are never touched. A normal deck's thumbnails fit as
    they are and nothing changes. Returns how many were re-encoded."""
    total = _thumb_bytes(rows)
    if total <= budget:
        return 0
    from PIL import Image

    done = 0
    for attempt in range(4):
        total = _thumb_bytes(rows)
        if total <= budget:
            break
        # Bytes go roughly with area, so scale each side by the square root of the ratio.
        scale = max(0.3, min(0.95, (budget / total) ** 0.5 * 0.95))
        quality = (72, 64, 56, 48)[attempt]
        for r in rows:
            out = []
            for t in r.get("thumbs") or []:
                try:
                    head, b64 = t.split(",", 1)
                    img = Image.open(io.BytesIO(base64.b64decode(b64)))
                    w, h = img.size
                    img = img.convert("RGB").resize((max(1, round(w * scale)), max(1, round(h * scale))),
                                                    Image.LANCZOS)
                    buf = io.BytesIO()
                    img.save(buf, "JPEG", quality=quality, optimize=True)
                    new = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
                    if len(new) < len(t):
                        t = new
                        done += 1
                except Exception:  # noqa: BLE001 - a thumbnail we cannot read stays as it is
                    pass
                out.append(t)
            r["thumbs"] = out
    return done


PACK = re.compile(r"^p\d{4}-\d{2,3}\.jpg$")


def pack_photos(rows: list[dict], deck_day: dt.date, start: int = 0, clear: bool = True) -> int:
    """Move every card photo into a few pack files and point each image at its bytes.

    A pack is the card photos joined end to end (img/p1122-00.jpg ...); the page
    fetches the pack and cuts out [offset, offset + bytes), so George downloads the
    original file byte for byte. Packs keep the page far under the 511-files-a-version
    cap (576 photos became ~40 packs on 22 Nov). Each image keeps "bytes" (its own
    size) and gains "offset" and "pack" (the whole pack's size, the page's check that
    a pack is today's and not yesterday's half-replaced one).

    A same-day top-up (topup()) keeps the packs already on the page (clear=False), numbers
    its own from `start`, and packs only the photos that are still loose files."""
    if clear:
        for p in IMG.iterdir():
            if PACK.match(p.name):
                p.unlink()
    tag = deck_day.strftime("%m%d")
    packs: list[list[dict]] = []
    cur: list[dict] = []
    buf = bytearray()
    used = []

    def flush():
        nonlocal cur, buf
        if not cur:
            return
        name = f"p{tag}-{start + len(packs):02d}.jpg"
        (IMG / name).write_bytes(bytes(buf))
        for im in cur:
            im["path"], im["pack"] = f"img/{name}", len(buf)
        packs.append(cur)
        cur, buf = [], bytearray()

    for r in rows:
        for im in r.get("images") or []:
            src = PUB / im["path"]
            if PACK.match(src.name) or not src.is_file():
                continue
            data = src.read_bytes()
            if cur and len(buf) + len(data) > PACK_BYTES:
                flush()
            im["offset"], im["bytes"] = len(buf), len(data)
            buf += data
            cur.append(im)
            used.append(src)
    flush()
    for src in used:
        src.unlink(missing_ok=True)
    return len(packs)


# Static desks (George, 11 Nov): built once for the presentation, not refreshed
# daily; the morning refresh carries them unchanged beside the VALORANT deck.
SPORTS = Path(os.environ.get("POLITICS_DATA", str(Path.home() / "politics-data"))) / "sports"
STATIC_DESKS = (
    ("politics", "News", POLITICS),
    ("nba", "NBA", SPORTS / "nba"),
    ("nfl", "NFL", SPORTS / "nfl"),
    ("soccer", "Football (soccer)", SPORTS / "soccer"),
    ("tennis", "Tennis", SPORTS / "tennis"),
)


def static_desks() -> list[dict]:
    """Every static desk with cards, numbered apart so no two cards share a number."""
    desks = []
    for number, (key, label, folder) in enumerate(STATIC_DESKS):
        cards = politics(folder, 1001 + number * 1000)
        if cards:
            desks.append({"key": key, "label": label, "cards": cards})
    return desks


def politics(folder: Path = POLITICS, first: int = 1001) -> list[dict]:
    path = folder / "verified-cards.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text())
    # The verified deck is {"vertical", "cards", ...}; older runs wrote a bare list.
    cards = data.get("cards", []) if isinstance(data, dict) else data
    # George, 10 Nov: the top topics lead, then the closest market tie, then the newest.
    cards = sorted(cards, key=lambda c: c.get("date", ""), reverse=True)
    cards = sorted(cards, key=lambda c: (-int(c.get("priority") or 0), -int(c.get("fit") or 0)))
    for i, c in enumerate(cards):
        c["n"] = first + i
        for im in c.get("images", []):
            src = folder / im["path"]
            if src.exists():
                shutil.copy(src, PUB / im["path"])
    return cards


# ── what the speaker said next ──────────────────────────────────────────────
# George, 2-13 Nov: on 13 of the 41 quote cards he posted he went back into the
# VOD and added the speaker's next line, usually the punchline ("When the closed
# comes, everybody is FUCKED", "We HAVE to watch China"), which no deck card
# carried. The transcripts are in the state bucket with word timings, so each
# card shows the next stretch of speech under it, and he can add it in one click.
STATE_WORK = "gs://polymarketval-quote-state/work"
TRANSCRIPTS = HOME / "transcripts"
# The cloud desk job (board/cloud_desk.py) has no gcloud but mounts the state bucket (gcsfuse) here,
# so it reads <dir>/work/n-*.json as plain files. Unset on the Mac: gcloud lists and copies them.
STATE_DIR = os.environ.get("QUOTE_BOARD_STATE_DIR", "").strip()


def _toks(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def _vod_key(vod: str) -> str:
    m = re.search(r"twitch\.tv/videos/(\d+)", vod or "")
    if m:
        return m.group(1)
    m = re.search(r"(?:[?&]v=|youtu\.be/|/shorts/)([\w-]{11})", vod or "")
    return "clip-" + m.group(1) if m else ""


def _transcript_paths() -> dict[str, str]:
    if STATE_DIR:
        urls = [str(p) for p in sorted((Path(STATE_DIR) / "work").glob("n-*.json"))]
    else:
        urls = subprocess.run(["gcloud", "storage", "ls", f"{STATE_WORK}/n-*.json"], capture_output=True, text=True,
                              timeout=max(1.0, min(180, refresh_left() - 60))).stdout.split()
    paths = {}
    for url in urls:
        name = url.rsplit("/", 1)[-1][2:-5]            # n-<login>-<vod>.json, n-clip-<id>.json
        paths[name if name.startswith("clip-") else name.rsplit("-", 1)[-1]] = url
    return paths


def next_words(words: list[dict], text: str, at: float, stop_at: float | None = None) -> str:
    """The speech right after this card's quote ends, cut at a sentence end.

    `stop_at` is where the next card from the same VOD starts. The box stops
    there, so its words are never shown twice (George, 28 November 2026: "a lot
    of random duplicates" — a card's box carried the next card's opening).
    """
    m = re.search(r'["\u201c](.+)["\u201d]', text or "", re.S)
    tail = _toks(m.group(1) if m else "")[-6:]
    if len(tail) < 3:
        return ""
    flat = [(i, t) for i, w in enumerate(words)
            if at - 30 <= float(w.get("start") or 0) <= at + 1500 for t in _toks(w.get("text", ""))]
    toks = [t for _, t in flat]
    for j in range(len(toks) - len(tail) + 1):
        if sum(a == b for a, b in zip(toks[j:j + len(tail)], tail)) >= len(tail) - 1:
            end = flat[j + len(tail) - 1][0] + 1
            break
    else:
        return ""
    if end >= len(words):
        return ""
    t0 = float(words[end].get("start") or 0)
    picked = []
    for w in words[end:end + 45]:
        if float(w.get("start") or 0) - t0 > 30:
            break
        if stop_at is not None and float(w.get("start") or 0) >= stop_at - 0.5:
            break
        picked.append(w.get("text", "").strip())
    out = " ".join(p for p in picked if p)
    stops = [i for i, ch in enumerate(out) if ch in ".?!" and i > 40]
    return out[:stops[-1] + 1] if stops else (out + "…" if out else "")


def _deck_at(row: dict) -> float:
    """The card's time as the cloud transcript has it: vodcheck moves `at` to the stream's own clock
    and keeps the deck's time in deckAt, and the transcripts are timed like the deck."""
    return float(row.get("deckAt") if row.get("deckAt") is not None else row.get("at") or 0)


def names_right(text: str, context: str = "") -> str:
    """repair_names' rules for the speech after a quote: "Add to quote" pastes that text into the post, and
    it comes straight from the transcript, "L0ud" and small "i" included."""
    if editorial is None:
        return text
    for repair in (editorial.repair_team_names, editorial.repair_vocabulary, editorial.repair_homophones):
        text = repair(text)[0]
    return editorial.capital_i(editorial.repair_agent_names(text, context)[0])


def follow_ups(rows: list[dict]) -> int:
    """Attach row["after"]. Never fatal: a desk without it is the desk as it was."""
    try:
        paths = _transcript_paths()
    except Exception:  # noqa: BLE001
        return 0
    TRANSCRIPTS.mkdir(parents=True, exist_ok=True)
    cache: dict[str, list] = {}
    done = 0
    # a slow bucket costs the "next line" hints, never the desk
    deadline = time.monotonic() + min(150, refresh_left() - 45)
    starts: dict[str, list[float]] = {}
    for row in rows:
        starts.setdefault(_vod_key(row.get("vod", "")), []).append(_deck_at(row))
    for row in rows:
        key = _vod_key(row.get("vod", ""))
        if key not in paths:
            continue
        if key not in cache:
            local = TRANSCRIPTS / paths[key].rsplit("/", 1)[-1]
            if not local.exists():
                left = deadline - time.monotonic()
                if left < 5:
                    cache[key] = []
                    continue
                part = local.with_suffix(".part")
                try:
                    if paths[key].startswith("gs://"):
                        subprocess.run(["gcloud", "storage", "cp", paths[key], str(part)],
                                       capture_output=True, timeout=min(120, left))
                    else:   # a file on the state bucket's mount (QUOTE_BOARD_STATE_DIR)
                        shutil.copyfile(paths[key], part)
                    if part.exists():
                        part.replace(local)
                except (subprocess.TimeoutExpired, OSError):
                    part.unlink(missing_ok=True)
            try:
                cache[key] = json.loads(local.read_text()).get("words") or []
            except (OSError, ValueError):
                cache[key] = []
        at = _deck_at(row)
        later = [t for t in starts.get(key, []) if t > at + 1]
        after = next_words(cache[key], row.get("text", ""), at, min(later) if later else None)
        if after:
            row["after"] = names_right(after, row.get("text", ""))
            done += 1
    # Keep a week of transcripts at most; they are 1-3 MB each.
    for old in TRANSCRIPTS.glob("*.json"):
        if (dt.datetime.now().timestamp() - old.stat().st_mtime) > 7 * 86400:
            old.unlink()
    return done


# ── same-day top-ups (George, 20 Dec 2026) ───────────────────────────────────
# The cloud rebuilds the day's deck after the afternoon streams (latest.json keeps the date and
# changes fingerprint, cards and built_at). A top-up adds that deck's new cards to the page that
# is already up: every card on it stays, with its photos where they are, nothing is removed, and
# only the new cards' photo packs are sent. `board/morning check|prep|stamp` drive it.
# HOME/published-desk.json: the rows on the page now, written by `morning stamp`.
# HOME/topup.json: what the last top-up added, for morning.py.


def published_files() -> set[str]:
    path = HOME / "published-manifest.json"
    return set(json.loads(path.read_text())) if path.exists() else set()


def published_rows() -> list[dict]:
    """The cards on the page now. Before the first stamp that wrote published-desk.json
    (20 Dec 2026), the morning's desk-data.json is that page."""
    path = HOME / "published-desk.json"
    if not path.exists():
        path = HOME / "desk-data.json"
    rows = [ensure_key(r) for r in json.loads(path.read_text())]
    for r in rows:
        r.setdefault("pos", r.get("n"))
        if "carried" not in r and any(isinstance(x, str) and x.startswith((CARRY_NOTE, TOPUP_NOTE))
                                      for x in r.get("notes") or []):
            r["carried"] = True
    return rows


def next_pack(published: set[str], deck_day: dt.date) -> int:
    tag = deck_day.strftime("%m%d")
    nums = [int(m[1]) for p in published if (m := re.match(rf"img/p{tag}-(\d+)\.jpg$", p))]
    return max(nums, default=-1) + 1


def topup(cards: list[dict], deck_day: dt.date, built: dt.datetime | None, since: str) -> tuple[list[dict], list[dict]]:
    """The page's rows plus the cards of the rebuilt deck that are not on it yet.

    A card counts as on the page when its key or deck id is there, or when it cuts the same
    stretch of the same video as a card that is. Each new card sits, in the page's order, just
    after the card the rebuilt deck ranks above it (pos), and carries `added` = the time of the
    publish it is new since. Photos already on the page are never sent again."""
    old = published_rows()
    nxt = max((r.get("n") or 0 for r in old), default=0) + 1   # never reuse the number of a card that leaves
    # English only: a card that reached the page before the carried cards were checked leaves it
    # now. Its photos stay in their pack (a top-up removes no file); nothing points at them.
    foreign = [r for r in old if not_english(r)]
    if foreign:
        print(f"took {len(foreign)} card(s) not in English off the page: "
              + ", ".join(f"#{r.get('n')} {r.get('speaker')}" for r in foreign))
        old = [r for r in old if not not_english(r)]
    published = published_files()
    # Loose photos and packs that are not on the page (an unstamped top-up's) start over.
    for p in IMG.iterdir():
        if p.suffix == ".jpg" and "img/" + p.name not in published:
            p.unlink()
    on_page = sum((IMG / q[4:]).stat().st_size for q in published if (IMG / q[4:]).is_file())
    fresh = valorant(cards, deck_day, built)
    by_key = {r["key"]: r for r in old}
    by_id = {r.get("id"): r for r in old if r.get("id")}
    spoken = [(r.get("src"), quote_words(r.get("text", "")), r) for r in old]
    new, prev, step = [], 0.0, 0
    for r in fresh:
        words = quote_words(r.get("text", ""))
        hit = by_key.get(r["key"]) or by_id.get(r.get("id")) or next(
            (o for src, w, o in spoken if src == r["src"] and same_passage(words, w)), None)
        if hit is not None:
            prev, step = float(hit.get("pos") or hit.get("n") or 0), 0
            continue
        if any(x["src"] == r["src"] and same_passage(words, quote_words(x.get("text", ""))) for x in new):
            continue
        step += 1
        r["pos"] = round(prev + step / 1000, 3)
        new.append(r)
    # What the version and the page still hold decides how many new cards fit; best first.
    photo_room = MAX_VERSION_BYTES - MAX_PAGE_BYTES - on_page
    kept, used = [], 0
    for r in sorted(new, key=lambda x: x["n"]):
        cost = sum(im.get("bytes", 0) for im in r.get("images") or [])
        if used + cost <= photo_room:
            kept.append(r)
            used += cost
    room = MAX_PAGE_BYTES - PAGE_MARGIN - len(json.dumps(old))
    shrink_thumbs(kept, max(0, room - (len(json.dumps(kept)) - _thumb_bytes(kept))))
    while kept and len(json.dumps(kept)) > room:
        kept.pop()
    if len(kept) < len(new):
        print(f"left {len(new) - len(kept)} new card(s) off: the page or the version is full")
    keep = {id(r) for r in kept}
    for r in fresh:
        if id(r) not in keep:
            for im in r.get("images") or []:
                (PUB / im["path"]).unlink(missing_ok=True)
    for r in kept:
        r["n"], r["added"] = nxt, since
        nxt += 1
    keep_youtube(kept, deck_day)
    keep_topup(kept, deck_day)   # ...and every one of them for tomorrow morning
    packs = pack_photos(kept, deck_day, start=next_pack(published, deck_day), clear=False)
    rows = old + kept
    follow_ups(rows)
    print(f"top-up: {len(kept)} new card(s) since {since or 'the last publish'}, "
          f"{len(old)} already on the page, {packs} new photo pack(s)")
    return rows, kept


def plan(topup_only: bool = False) -> None:
    """Which files to send, in batches the publish limits allow.

    topup_only: send only the files the page does not have yet, and remove nothing."""
    manifest = HOME / "manifest.json"
    # Removals are worked out against what the LAST STAMPED publish put on the page
    # (published-manifest.json, written by `board/morning stamp`), not against the
    # last plan: a plan whose publish never landed must not swallow its removals.
    published = HOME / "published-manifest.json"
    source = published if published.exists() else manifest
    before = set(json.loads(source.read_text())) if source.exists() else set()
    now = sorted("img/" + p.name for p in IMG.iterdir() if p.suffix == ".jpg")
    remove = [] if topup_only else sorted(before - set(now))
    page = (PUB / "quote-desk.html").stat().st_size if (PUB / "quote-desk.html").exists() else 0
    # Artifact caps: 511 files per version and 16MB for the page. Fail before any
    # publish rather than halfway through one. The removals are published FIRST
    # (morning.publish_steps), so no version ever holds yesterday's files and
    # today's at once: the largest version is today's photos plus the page. With
    # removals last, carried YouTube cards (renamed c* -> yt-* each morning) put
    # that union near 550 files on a normal day.
    total = page + sum((PUB / path).stat().st_size for path in now)
    if len(now) + 1 > MAX_VERSION_FILES or page > MAX_PAGE_BYTES or total > MAX_VERSION_BYTES:
        print(f"OVER CAP: {len(now)} photo files ({total / 1e6:.0f}MB with the page) + page {page / 1e6:.1f}MB "
              f"(limits {MAX_VERSION_FILES} files, {MAX_VERSION_BYTES / 1e6:.0f}MB a version, "
              f"{MAX_PAGE_BYTES / 1e6:.1f}MB page)",
              file=sys.stderr)
        raise SystemExit(3)
    # Every publish re-sends the page itself, and the 64MB cap counts it: on
    # 14 Nov a 57.6MB image batch plus the 9MB page would have been refused.
    budget = MAX_BYTES - page
    batches, cur, size = [], [], 0
    for path in now:
        if topup_only and path in before:
            continue
        n = (PUB / path).stat().st_size
        if cur and (len(cur) >= MAX_FILES or size + n > budget):
            batches.append(cur)
            cur, size = [], 0
        cur.append(path)
        size += n
    if cur:
        batches.append(cur)
    (HOME / "publish-plan.json").write_text(json.dumps({"batches": batches, "remove": remove}))
    manifest.write_text(json.dumps(now))
    sent = sum(len(b) for b in batches)
    print(f"publish plan: {sent} images in {len(batches)} batches, {len(remove)} old files to remove"
          + (f" ({len(now) - sent} already on the page)" if topup_only else ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--topup", metavar="HH:MM", default=None,
                    help="add the rebuilt deck's new cards to the page already up, labelled new since HH:MM")
    args = ap.parse_args()
    IMG.mkdir(parents=True, exist_ok=True)
    deck = HOME / "deck.html"
    if args.topup is not None and not args.no_fetch:
        latest = json.loads(get(LATEST))
        print("latest deck:", latest.get("date"), latest.get("cards"), "cards, built", latest.get("built_at"))
        on_page = json.loads((HOME / "latest.json").read_text()).get("date") if (HOME / "latest.json").exists() else None
        if latest.get("date") != on_page:
            print(f"TOP-UP REFUSED: the latest deck is {latest.get('date')}, the page shows {on_page}. "
                  "A new day's deck needs the full morning build.", file=sys.stderr)
            return 4
        deck.write_bytes(get(latest["url"]))
        day = dt.date.fromisoformat(latest["date"])
        try:
            built = dt.datetime.fromisoformat(latest.get("built_at") or "")
        except ValueError:
            built = None
        dropped = [r.get("n") for r in published_rows() if not_english(r)]
        rows, new = topup(deck_cards(deck.read_text(errors="replace")), day, built, args.topup)
        (HOME / "latest.json").write_text(json.dumps(latest))
        (HOME / "desk-data.json").write_text(json.dumps(rows))
        (HOME / "topup.json").write_text(json.dumps({"date": latest["date"], "since": args.topup, "new": [r["n"] for r in new],
                                     "dropped": dropped, "fingerprint": latest.get("fingerprint", ""), "cards": len(rows)}))
        print(len(rows), "valorant cards,", sum(1 for r in rows if "youtube" in r["vod"]), "from YouTube")
        subprocess.run([sys.executable, str(Path(__file__).with_name("build_desk.py"))], check=True)
        plan(topup_only=True)
        return 0
    if not args.no_fetch:
        latest = json.loads(get(LATEST))
        print("latest deck:", latest.get("date"), latest.get("cards"), "cards, built", latest.get("built_at"))
        deck.write_bytes(get(latest["url"]))
        (HOME / "latest.json").write_text(json.dumps(latest))
        day = dt.date.fromisoformat(latest["date"])
        (HOME / "deck_date.txt").write_text(day.strftime("%A ") + str(day.day) + day.strftime(" %B %Y"))
        for p in IMG.glob("c[0-9]*.jpg"):
            p.unlink()
        for p in IMG.glob("yt*.jpg"):
            p.unlink()
        for p in IMG.iterdir():
            if PACK.match(p.name):
                p.unlink()
        try:
            built = dt.datetime.fromisoformat(latest.get("built_at") or "")
        except ValueError:
            built = None
        rows = fit_today(valorant(deck_cards(deck.read_text(errors="replace")), day, built))
        # Today's thumbnails get at most 85% of the page, so carried YouTube cards still fit.
        room = MAX_PAGE_BYTES - PAGE_MARGIN - (len(json.dumps(rows)) - _thumb_bytes(rows))
        shrunk = shrink_thumbs(rows, int(room * 0.85))
        if shrunk:
            print(f"shrank {shrunk} thumbnails so the page fits (downloads keep full-size photos)")
        rows = with_carry(rows, day)
        print(pack_photos(rows, day), "photo packs written")
        print(follow_ups(rows), "cards carry what the speaker said next")
        (HOME / "desk-data.json").write_text(json.dumps(rows))
        print(len(rows), "valorant cards,", sum(1 for r in rows if "youtube" in r["vod"]), "from YouTube")
    # George, 13 Nov: VALORANT only; the News and sports tabs are no longer updated
    # or shown (build_desk.py). Their images are not copied either, so the morning
    # publish carries VALORANT alone. QUOTE_DESK_ALL_TABS=1 brings both back.
    if os.environ.get("QUOTE_DESK_ALL_TABS") == "1":
        desks = static_desks()
    else:
        desks = []
        for p in IMG.glob("pol-*.jpg"):
            p.unlink()
    (HOME / "static-desks.json").write_text(json.dumps(desks))
    pol = next((d["cards"] for d in desks if d["key"] == "politics"), [])
    (HOME / "politics-data.json").write_text(json.dumps(pol))
    print(", ".join(f"{len(d['cards'])} {d['label']}" for d in desks), "static cards")
    subprocess.run([sys.executable, str(Path(__file__).with_name("build_desk.py"))], check=True)
    plan()
    if not args.no_fetch:
        (HOME / "topup.json").unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
