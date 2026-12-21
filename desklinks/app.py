"""Quote Desk Links: a tiny MCP server the Quote Desk page calls to put a fresh
Polymarket short link under a quote card.

Why it exists. The desk is a claude.ai Artifact, and an Artifact page cannot
fetch any other host (its CSP blocks it) and must never hold an API key. A page
CAN call the viewer's claude.ai connectors through the `mcp` capability, so this
service is added once as a custom connector and the page calls its two tools:

  suggest_market(text)   which open VALORANT market the quote is about, with the
                         line to put under it (or the roster / general fallback)
  mint_link(destination) a brand-new polymarket.com/r/... link through PolyLinks

George, 13 Nov 2026: a new link every time, never a reused one, generated only
when he clicks a card and says yes. Fallback line when no market fits:
"Trade on everything CS2 and VALORANT:".

Since 21 Dec 2026 the page also pulls the newest cloud build of the desk through
three read-only tools, desk_build, desk_part and desk_photo (docs/cloud-desk.md),
so the desk no longer waits for George's Mac.

Secrets come from Secret Manager as env vars (never in code or logs):
  POLYLINKS_KEY  (polymarket-link-key)   OPENAI_API_KEY (openai-api-key)
  PATH_TOKEN     (desk-links-path): the MCP endpoint is /mcp/<PATH_TOKEN>, so the
                 connector URL itself is the credential.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

import requests
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import WithJsonSchema
from starlette.requests import Request
from starlette.responses import PlainTextResponse

log = logging.getLogger("desklinks")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

POLYLINKS = "https://dub-links-nine.vercel.app/api/v1"
GAMMA = "https://gamma-api.polymarket.com/events"
ACCOUNT_HANDLE = os.environ.get("POLYLINKS_ACCOUNT", "@PolymarketVAL")
MODEL = os.environ.get("OPENAI_MARKET_MODEL", "gpt-5.4")
DAILY_MINT_CAP = int(os.environ.get("DAILY_MINT_CAP", "300"))

# The two fallbacks George already posts with (13 Nov examples). Their
# destinations are the ones his own links resolve to.
FALLBACKS = {
    # "Predict roster moves:" is the wording George used most (5 of 8 roster lines, 2-13 Nov).
    "roster": {"kind": "roster", "cta": "Predict roster moves:",
               "destination": "https://polymarket.com/esports/valorant/props",
               "label": "Roster moves (VALORANT props page)"},
    # George, 13 Nov: @PolymarketVAL is a VALORANT account, never CS2.
    "general": {"kind": "general", "cta": "Trade on everything VALORANT:",
                "destination": "https://polymarket.com/esports/valorant",
                "label": "Everything VALORANT (VALORANT page)"},
}

# ── markets ────────────────────────────────────────────────────────────────
_markets: dict = {"at": 0.0, "rows": []}
_mlock = threading.Lock()


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


MATCH_TITLE = re.compile(r"^valorant:\s*(.+?)\s+vs\.?\s+(.+?)\s*\(bo\d+\)", re.I)


def match_teams(event: dict) -> tuple[list[str], bool]:
    """The two teams of a match event ("Valorant: FlyQuest vs Masterclass (BO3) - ...")
    and whether its Match Winner market has closed (the game is over)."""
    for m in event.get("markets") or []:
        if m.get("sportsMarketType") == "moneyline" or (m.get("groupItemTitle") or "").lower() == "match winner":
            try:
                outs = json.loads(m.get("outcomes") or "[]")
            except (TypeError, ValueError):
                outs = []
            if len(outs) == 2 and all(isinstance(o, str) and o.strip() for o in outs):
                return [o.strip() for o in outs], bool(m.get("closed"))
    hit = MATCH_TITLE.match(event.get("title") or "")
    return ([hit[1].strip(), hit[2].strip()], False) if hit else ([], False)


def open_markets() -> list[dict]:
    """Open VALORANT events, most traded first; cached 10 minutes."""
    with _mlock:
        if time.time() - _markets["at"] < 600 and _markets["rows"]:
            return _markets["rows"]
    # Pages above 50 are served gzip-only; requests sends Accept-Encoding: gzip.
    r = requests.get(GAMMA, params={"tag_slug": "valorant", "closed": "false",
                                    "active": "true", "limit": 200}, timeout=20)
    r.raise_for_status()
    now = datetime.now(timezone.utc)
    rows = []
    for e in r.json():
        if e.get("closed") or e.get("archived"):
            continue
        end = e.get("endDate")
        try:
            if end and datetime.fromisoformat(end.replace("Z", "+00:00")) < now:
                continue  # a finished match nobody can trade any more
        except ValueError:
            pass
        teams, over = match_teams(e)
        if over:
            continue  # the match has been played: its Match Winner market is closed
        outs = []
        for m in e.get("markets") or []:
            if m.get("closed"):
                continue
            try:
                yes = _f(json.loads(m.get("outcomePrices") or "[]")[0])
            except (ValueError, IndexError, TypeError):
                yes = 0.0
            outs.append((yes, m.get("groupItemTitle") or m.get("question") or ""))
        outs.sort(reverse=True)
        rows.append({
            "id": f"m{len(rows) + 1}",
            "title": e.get("title") or e.get("slug"),
            "slug": e["slug"],
            "url": f"https://polymarket.com/event/{e['slug']}",
            "volume": round(_f(e.get("volume"))),
            "ends": (end or "")[:10],
            "top": [f"{t} {round(p * 100)}%" for p, t in outs[:4] if t],
            # Every outcome's price: a "N% chance ..." line is checked against these.
            "priced": [f"{t} {round(p * 100)}%" for p, t in outs[:25] if t],
            "pcts": sorted({round(p * 100) for p, _ in outs}),
            "outcome_pcts": {t.lower(): round(p * 100) for p, t in outs if t},
            # Every outcome of a multi-outcome event, so the model can see that
            # FNS's stream team is not in "Team to Win an International".
            "outcomes": sorted(t for _, t in outs if t) if len(outs) > 1 else [],
            # A match ("A vs B"): its line is "Trade on A vs B:" and never a price.
            "teams": teams,
            "starts": (e.get("startTime") or "")[:16],
        })
    rows.sort(key=lambda x: -x["volume"])
    with _mlock:
        _markets.update(at=time.time(), rows=rows)
    return rows


# Who a speaker is tied to. From George's own posts, 2-13 Nov 2026: he links the
# speaker's team market even when the quote is about something else ("32% chance
# Masterclass qualifies for Kickoff" under FNS on a $1 million China offer, under
# Subroza's boot-camp plan and Marved on his team's seriousness; Sentinels under
# tarik and JohnQT; 100 Thieves under Timotino). Masterclass is FNS' stream team.
AFFILIATIONS = {
    "fns": ["fns' stream team", "masterclass"],
    "s0m": ["fns' stream team", "masterclass"],
    "subroza": ["fns' stream team", "masterclass"],
    "florescent": ["fns' stream team", "masterclass"],
    "marved": ["fns' stream team", "masterclass"],
    "yay": ["fns' stream team", "masterclass"],
    "tarik": ["sentinels"],
    "johnqt": ["sentinels"],
    "zellsis": ["sentinels"],
    "brawk": ["sentinels"],
    "timotino": ["100 thieves"],
    "cryocells": ["100 thieves"],
    "tenz": ["t1", "tenz"],
    "something": ["paper rex"],  # PRX; added with his Twitch channel, 7 Dec 2026
    # Streamers watched since 28 Nov, team read off vlr.gg on 7 Dec 2026
    # (roster.json still had OXY on C9, keiko on NRG and zekken on MIBR).
    "canezerra": ["sentinels"],
    "oxy": ["sentinels"],
    "keiko": ["sentinels"],
    "bang": ["100 thieves"],
    "asuna": ["100 thieves"],
    "n4rrate": ["karmine corp"],
    "zekken": ["nrg"],
    "sentinels": ["sentinels"],  # the team's own channel: its cards are bylined "sentinels"
}
# How a card writes a team, and how the market writes it.
ALIASES = {
    "masterclass": "fns' stream team", "stream team": "fns' stream team",
    "100t": "100 thieves", "sen": "sentinels", "prx": "paper rex", "lev": "leviatán",
    "leviatan": "leviatán", "m8": "gentle mates", "gentlemates": "gentle mates",
    "fnc": "fnatic", "c9": "cloud9", "liquid": "team liquid", "tl": "team liquid",
    "geng": "gen.g", "gen g": "gen.g", "kru": "krü", "flor": "florescent", "cryo": "cryocells",
    "edg": "edward gaming", "xlg": "xi lai gaming", "th": "team heretics", "heretics": "team heretics",
}


def _norm(text: str) -> str:
    return (text or "").lower().replace("\u2019", "'")


def speaker_of(text: str) -> str:
    hit = SPEAKER.search(text or "")
    return ((hit.group(1) or hit.group(2) or "").strip().lower()) if hit else ""


def expanded(text: str) -> str:
    """The card, plus the market's spelling of every team it names by a short form."""
    t = _norm(text)
    extra = [full for short, full in ALIASES.items() if re.search(rf"(?<![\w']){re.escape(short)}(?![\w])", t)]
    return t + " " + " ".join(extra)


PROMPT = """You pick the Polymarket markets to link under a VALORANT quote card. The card is posted on X by @PolymarketVAL, a VALORANT account, with one link line under the quote. That link is how the account is measured, so a fan who reads the quote should want to open the market.

THE CARD
{card}

OPEN VALORANT MARKETS (id | title | outcomes with live prices | traded $ | ends)
{markets}

SPEAKER'S TEAMS: {affiliations}

Return up to THREE different markets from the list, best first, and only markets a reader of THIS card would see the point of. George, 13 Nov: "ensure that the links are always relevant to the quote", and on his own posts he links:
1. the market the quote argues about: "NRG have to get zekken" -> zekken Next Team ("85% chance zekken goes to NRG:"); "Timotino on Sato and SpikeziN" -> Sato's next team ("97% chance Sato joins G2:"); "Timotino jokes about Asuna leaving 100T" -> "70% chance Asuna stays on 100T:".
2. a market about a player, team or region the quote names and judges: "T1 would get owned by the top five in Americas" -> "Will Pacific win a trophy next year?"; "FNS on Sentinels' 2027 roster" -> "30% chance Sentinels win an invitational next year:".
3. the SPEAKER's own team market, listed under SPEAKER'S TEAMS, on any of the speaker's cards: Masterclass is FNS' stream team, so FNS, s0m, Subroza, florescent, Marved and Yay cards link "32% chance Masterclass qualifies for Kickoff:"; tarik and JohnQT cards link a Sentinels market; Timotino cards a 100 Thieves one; TenZ cards "86% chance TenZ returns to pro play:".
4. an upcoming match ("Valorant: A vs B (BO3) - ...") when the speaker's team or a team the quote talks about plays in it. Its line is written by the desk as "Trade on A vs B:", never with a price, so its cta can be just "match".
Never a speaker's side market (a boxing match, a presidential run, Riot CEO) unless the quote is about it. A market with listed outcomes fits a team or player only when they are one of its outcomes. Never invent a market that is not in the list. An empty list is right when nothing above applies; the desk then offers its general lines.
For each market give tie: the exact words from the card that make it relevant, or "speaker's team" for rule 3.

For each market write cta, the words before the link. George's own form comes first:
- the live price of the outcome that matters, "N% chance <who> <does what>:", using a price listed in that market's outcomes (for "stays" use 100 minus the "leaves" price): "32% chance Masterclass qualifies for Kickoff:", "86% chance TenZ returns to pro play:", "84% chance Cryo stays on 100T:", "30% chance G2 wins an invitational next year:". Never make a price up. When a market leans hard one way, say the likely side: "98% chance Paper Rex break up the duo:", not "2% chance Paper Rex keep both". Skip long shots under 10% unless the quote is about exactly that.
- or a short question when no single price says it: "Will Pacific win a trophy next year?" (at most 60 characters).
Name the player, team or region. Plain words. No "odds", no "bet", no hype words, no dashes, never CS2.
why: one short sentence on why the first market fits this quote, or why none does."""

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["subject", "markets", "why"],
    "properties": {
        "subject": {"type": "string"},
        "why": {"type": "string"},
        "markets": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["market_id", "cta", "tie"],
            "properties": {"market_id": {"type": "string"}, "cta": {"type": "string"},
                           "tie": {"type": "string"}}}},
    },
}

# @PolymarketVAL is a VALORANT account: a line that mentions CS is replaced.
BANNED = re.compile(r"\b(bet|bets|betting|odds|gamble|lock|guaranteed|insane|massive|huge|cs2?|counter-strike)\b|[—–]", re.I)
# The byline is "🎙️ <name> <flag> on|says|jokes about ...": the name is what sits
# before the flag; without a flag, before the verb.
SPEAKER = re.compile(r"🎙️?\s*([^\n]+?)\s+(?:[\U0001F1E6-\U0001F1FF]{2}|\U0001F3F4\S*)"
                     r"|🎙️?\s*([^\n]+?)\s+(?:on|says|jokes|reacts|explains|talks|thinks|admits|reveals)\b")


# Words a line may use that need not appear in the market or the card.
CTA_WORDS = {"will", "can", "where", "who", "which", "what", "does", "traders", "give", "shot",
             "chance", "trophy", "international", "next", "year", "land", "make", "keep", "win",
             "pro", "valorant", "kickoff", "riot", "ceo", "pacific", "americas", "emea", "china"}


def misspelt(cta: str, market: dict, text: str) -> bool:
    """A capitalised name in the line that appears nowhere in the market or the
    card is a model slip ("VALANT" on 13 Nov), and the line is replaced."""
    hay = (market["title"] + " " + " ".join(market["outcomes"]) + " " + " ".join(market.get("priced") or market["top"])
           + " " + (text or "") + " " + " ".join(ALIASES) + " " + " ".join(ALIASES.values())
           + " " + " ".join(n for names in AFFILIATIONS.values() for n in names)).lower()
    for w in re.findall(r"[A-Za-z][A-Za-z0-9']+", cta)[1:]:
        if len(w) >= 3 and w[0].isupper() and w.lower() not in CTA_WORDS \
                and w.lower().rstrip("'s") not in hay and w.lower() not in hay:
            return True
    return False


_STOP = {"the", "and", "for", "that", "this", "with", "they", "them", "their", "will", "would",
         "what", "have", "just", "like", "think", "about", "from", "your", "you", "are", "was",
         "but", "not", "his", "her", "him", "its", "it's", "i'm", "don't", "can't", "who", "how",
         "which", "where", "when", "why", "does", "did", "has", "had", "been", "into", "than"}


# Words in market titles that name nothing: matching on them would tie every
# card that says "stream" or "team" to a market.
_GENERIC = {"valorant", "win", "wins", "international", "next", "team", "teams", "offseason",
            "professional", "players", "player", "leave", "keep", "starting", "five", "both",
            "qualify", "vct", "kickoff", "region", "stream", "fight", "boxing", "return",
            "retire", "elected", "new", "riot", "games", "game", "ceo", "announce", "presidential",
            "run", "end", "year", "yes", "match", "winner", "map", "total", "series", "bo3", "bo5",
            "play", "esports", "gaming", "league", "predator", "spike",
            "convergence", "group", "playoffs", "masters", "champions"}


_SIDE_MARKET = re.compile(r"boxing|fight|president|ceo|elected|retire", re.I)


def _tokens(text: str) -> set[str]:
    out = {w.strip("'").removesuffix("'s") for w in re.findall(r"[a-z0-9][a-z0-9'ü.]+", _norm(text))}
    return {w for w in out if len(w) >= 3 and not w.isdigit() and w not in _STOP and w not in _GENERIC}


def _named(name: str, hay: str) -> bool:
    return bool(re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", hay))


def tied(tie: str, text: str, market: dict) -> bool:
    """The model must name what makes a market relevant, and it is checked here.

    1. The SPEAKER's own team market (AFFILIATIONS: FNS -> his stream team
       Masterclass, tarik -> Sentinels...) ties to any of the speaker's cards:
       George links these that way, 2-13 Nov 2026. Never a side market
       (boxing, a presidential run, Riot CEO) unless the card is about it.
    2. Otherwise the tie must quote card words (the speaker's name does not
       count: the byline carries it on every card), and the market's SUBJECT
       must be in the card or the tie: "Demon1 Next Team" needs Demon1 named,
       not just Sentinels, one of its 18 outcomes (13 Nov: JohnQT on SEN's
       roster was offered "4% chance Demon1 joins Sentinels"). A market whose
       title names nobody (Region to Win an International) ties through its
       outcomes. The speaker's own markets ("Will yay return to pro play?") tie
       when the quote is about that."""
    who = speaker_of(text)
    title = market["title"]
    about = _norm(title + " " + " ".join(market["outcomes"]))
    side = _SIDE_MARKET.search(title)
    card = expanded(text)
    outcome_names = {w for o in market["outcomes"] for w in _tokens(o)}
    subject = _tokens(title) - outcome_names
    # The team must be what the market is ABOUT: in its title, or an outcome
    # of a market whose title names nobody (Team to Win an International).
    # "Demon1 Next Team" lists Sentinels as one of 18 outcomes and is about Demon1.
    where = _norm(title) if subject else about
    if who and not side and any(team in where for team in AFFILIATIONS.get(who, [])):
        return True
    t = _norm(tie)
    words = [w.strip("'") for w in re.findall(r"[a-z0-9][a-z0-9'ü]+", t)]
    words = [w for w in words if len(w) >= 3 and w not in _STOP and w != who]
    if not words or not any(re.search(rf"\b{re.escape(w)}", card) for w in words):
        return False
    if side and not re.search(r"boxing|fight|president|ceo|retire", card):
        return False
    if who and who in subject:
        return True                      # the speaker's own market, and the tie is in the card
    if subject:
        return any(_named(n, t) or _named(n, card) for n in subject)
    return any(_named(n, t) or _named(n, card) for n in outcome_names)


def wrong_price(cta: str, market: dict) -> bool:
    """A "N% chance" line must carry a live price of this market (or 100 minus
    one, for "stays" against a "leaves" market). A made-up price is the worst
    thing a market line can say."""
    nums = [int(n) for n in re.findall(r"(\d{1,3})\s*%", cta)]
    if not nums:
        return False
    low = _norm(cta)
    named = [p for name, p in (market.get("outcome_pcts") or {}).items() if name and _named(name, low)]
    # The price of the outcome the line names, when it names one ("81% chance
    # zekken joins NRG" must be NRG's price, not another team's).
    live = set(named) if named and len(market.get("outcome_pcts") or {}) > 1 else set(market.get("pcts") or [])
    ok = live | {100 - p for p in live}
    return not all(any(abs(n - p) <= 1 for p in ok) for n in nums)


def _ours(team: str, mine: set[str]) -> bool:
    k = _norm(team)
    return k in mine or ALIASES.get(k, k) in mine


def speaker_teams(text: str) -> set[str]:
    """The speaker's teams in both spellings (masterclass and fns' stream team)."""
    teams = AFFILIATIONS.get(speaker_of(text), [])
    return set(teams) | {ALIASES.get(t, t) for t in teams}


def match_cta(market: dict, text: str = "") -> str:
    """George, 19 Nov 2026, on Masterclass's games: "it needs to be like this Trade on
    Masterclass vs FlyQuest: - not giving any numbers as they change". The card's own
    team goes first (the speaker's team, else the team the quote names), then the
    opponent, whatever order the market lists them in."""
    a, b = market["teams"]
    mine = speaker_teams(text)
    card = expanded(text)
    if _ours(b, mine) and not _ours(a, mine):
        a, b = b, a
    elif not (_ours(a, mine) or _ours(b, mine)) and _named(_norm(b), card) and not _named(_norm(a), card):
        a, b = b, a
    return f"Trade on {a} vs {b}:"


def clean_cta(cta: str, market: dict, text: str = "") -> str:
    if market.get("teams"):
        return match_cta(market, text)
    cta = re.sub(r"\s+", " ", (cta or "").strip()).rstrip(" :")
    if not cta or len(cta) > 70 or BANNED.search(cta) or misspelt(cta, market, text) \
            or wrong_price(cta, market):
        # A market whose title is already a question reads fine as its own line.
        t = market["title"].strip()
        return t if t.endswith("?") and len(t) <= 90 else f"Trade on {t}:"
    return cta if cta.endswith("?") else cta + ":"


NEWS_PROMPT = """You pick the Polymarket markets to link under a VALORANT news post. The post is published on X by @PolymarketVAL, a VALORANT account, with one link line under the news. That link is how the account is measured, so a fan who reads the news should want to open the market.

THE NEWS POST
{card}

OPEN VALORANT MARKETS (id | title | outcomes with live prices | traded $ | ends)
{markets}

Return up to THREE different markets from the list, best first, and only markets a reader of THIS news would see the point of:
1. the market the news moves: a player joins, leaves, is benched or is linked to a team -> that player's next-team or stays/leaves market ("85% chance zekken goes to NRG:", "70% chance Asuna stays on 100T:"); a team signs, drops or builds a roster -> that team's roster, qualify or win markets.
2. a market about a team, player or region the news names: a team news story -> "32% chance Masterclass qualifies for Kickoff:"; a region or format story -> "Will Pacific win a trophy next year?".
3. an upcoming match ("Valorant: A vs B (BO3) - ...") of a team the news names. Its line is written by the desk as "Trade on A vs B:", never with a price, so its cta can be just "match".
A market with listed outcomes fits a team or player only when they are one of its outcomes. Never invent a market that is not in the list. An empty list is right when nothing above applies; the desk then offers its general lines.
For each market give tie: the exact words from the news post that make it relevant.

For each market write cta, the words before the link. George's own form comes first:
- the live price of the outcome that matters, "N% chance <who> <does what>:", using a price listed in that market's outcomes (for "stays" use 100 minus the "leaves" price): "32% chance Masterclass qualifies for Kickoff:", "84% chance Cryo stays on 100T:". Never make a price up. When a market leans hard one way, say the likely side. Skip long shots under 10% unless the news is about exactly that.
- or a short question when no single price says it: "Will Pacific win a trophy next year?" (at most 60 characters).
Name the player, team or region. Plain words. No "odds", no "bet", no hype words, no dashes, never CS2.
why: one short sentence on why the first market fits this news, or why none does."""


def ask_model(card: str, markets: list[dict], kind: str = "quote") -> dict:
    table = "\n".join(f"{m['id']} | {m['title']} | {', '.join(m['priced']) or '-'} | {m['volume']} | {m['ends']}"
                      for m in markets[:60])
    who = speaker_of(card)
    teams = AFFILIATIONS.get(who) or []
    affiliations = (f"{who} -> " + ", ".join(teams)) if teams else "none known"
    if kind == "news":
        content = NEWS_PROMPT.format(card=card[:3000], markets=table)
    else:
        content = PROMPT.format(card=card[:3000], markets=table, affiliations=affiliations)
    r = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
        json={"model": MODEL,
              "messages": [{"role": "user", "content": content}],
              "response_format": {"type": "json_schema",
                                  "json_schema": {"name": "pick", "strict": True, "schema": SCHEMA}}},
        timeout=60)
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"] or "{}")


# ── PolyLinks ──────────────────────────────────────────────────────────────
_account: dict = {}
_mints = {"day": "", "n": 0}
_klock = threading.Lock()


def _pl_headers(extra: dict | None = None) -> dict:
    h = {"Authorization": f"Bearer {os.environ['POLYLINKS_KEY']}", "Content-Type": "application/json"}
    h.update(extra or {})
    return h


def account_id() -> str:
    if not _account.get("id"):
        r = requests.get(f"{POLYLINKS}/accounts", headers=_pl_headers(), timeout=20)
        r.raise_for_status()
        rows = r.json().get("data") or []
        hit = next((a for a in rows if (a.get("username") or "").lower() == ACCOUNT_HANDLE.lower()), None)
        if not hit:
            raise RuntimeError(f"the PolyLinks key has no {ACCOUNT_HANDLE} account")
        _account["id"] = hit["id"]
    return _account["id"]


def polymarket_destination(url: str) -> str:
    """Only polymarket.com pages. PolyLinks itself accepts any HTTPS address
    (it minted an example.com link during testing), and a link minter that
    points anywhere under polymarket.com/r/ is a phishing tool."""
    parts = urlsplit((url or "").strip())
    if parts.scheme != "https" or parts.hostname not in ("polymarket.com", "www.polymarket.com") \
            or parts.username or parts.password or parts.port or parts.fragment:
        raise ValueError("destination must be an https://polymarket.com page")
    if not re.match(r"^/(event|esports|market|sports)(/|$)", parts.path or ""):
        raise ValueError("destination must be a Polymarket event, market or esports page")
    return f"https://polymarket.com{parts.path}" + (f"?{parts.query}" if parts.query else "")


def create_link(destination: str) -> dict:
    today = datetime.now(timezone.utc).date().isoformat()
    with _klock:
        if _mints["day"] != today:
            _mints.update(day=today, n=0)
        if _mints["n"] >= DAILY_MINT_CAP:
            raise RuntimeError(f"daily cap of {DAILY_MINT_CAP} desk links reached")
        _mints["n"] += 1
    body = {"account_id": account_id(), "destination": destination}
    for attempt in range(2):
        r = requests.post(f"{POLYLINKS}/links", json=body, timeout=30,
                          headers=_pl_headers({"Idempotency-Key": f"desk-{uuid.uuid4()}"}))
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.ok and (data.get("data") or {}).get("short_link"):
            return data["data"]
        err = (data.get("error") or {})
        msg = f"{err.get('code', r.status_code)}: {err.get('message', r.text[:200])}"
        # The PolyLinks UI asks "No verified US app route... create a DeFi-only
        # link?" for markets with no US route; George confirms those.
        if attempt == 0 and re.search(r"defi|route", msg, re.I):
            body["allow_defi_only"] = True
            continue
        raise RuntimeError(msg)
    raise RuntimeError("PolyLinks did not return a link")


# ── MCP ───────────────────────────────────────────────────────────────────
server = MCPServer(
    name="Quote Desk Links",
    instructions="Tools for the Quote Desk page: suggest_market picks the Polymarket market a "
                 "quote card is about; mint_link makes a brand-new polymarket.com/r/ short link; "
                 "desk_build, desk_part and desk_photo hand the page the newest cloud build of the "
                 "desk (read only, with large answers meant for the page).",
)


@server.tool(annotations=ToolAnnotations(title="Suggest a market", read_only_hint=True,
                                          open_world_hint=True), structured_output=True)
def suggest_market(text: str) -> dict[str, Any]:
    """Pick three open VALORANT Polymarket markets for a quote card, best first.

    text: the card's full text. Returns {choices: [{kind, cta, destination,
    label, volume?, leading?, tie?}], pick: index into choices, why}.

    George, 13 Nov: "we need 3 options always", then "ensure that the links are
    always relevant to the quote". Both hold: up to three markets, each one tied
    to words in the card (the tie is checked here, not trusted), then the roster
    and VALORANT-page lines, which are always offered. A quote about ranked or
    skins gets no market at all rather than an unrelated one."""
    return suggest(text, "quote")


def suggest(text: str, kind: str = "quote") -> dict[str, Any]:
    """The picker behind suggest_market (quote cards) and the news offers."""
    markets = open_markets()
    by_id = {m["id"]: m for m in markets}
    choices, seen = [], set()

    def add_market(m: dict | None, cta: str, tie: str):
        if m and m["url"] not in seen and len(choices) < 3 and tied(tie, text, m):
            seen.add(m["url"])
            choices.append({"kind": "market", "cta": clean_cta(cta, m, text), "destination": m["url"],
                            "label": m["title"], "volume": m["volume"], "leading": m["top"][:3],
                            "tie": tie.strip()[:120]})

    # George, 19 Nov: when the speaker's team has a game coming up (Masterclass for
    # FNS, s0m, Subroza...), that game is the first link, as "Trade on Masterclass vs FlyQuest:".
    mine = speaker_teams(text)
    games = [m for m in markets if m.get("teams") and any(_ours(t, mine) for t in m["teams"])]
    for m in sorted(games, key=lambda m: m.get("starts") or "9999")[:1]:
        add_market(m, "", "speaker's team")

    why = ""
    try:
        a = ask_model(text, markets) if kind == "quote" else ask_model(text, markets, kind)
        why = a.get("why", "")
        for row in a.get("markets") or []:
            add_market(by_id.get(row.get("market_id", "")), row.get("cta", ""), row.get("tie", ""))
    except Exception as exc:  # the fallbacks still work without the model
        log.warning("market pick failed: %s", type(exc).__name__)
        why = "Market matching is unavailable right now; the general lines still work."
    if not choices and not why:
        why = "Nothing in this quote ties to an open market, so only the general lines are offered."
    # The roster line is offered first only when the quote is roster talk.
    # News adds its own roster words (24 Nov 2026: an LFT story offered the general line first).
    roster_talk = re.search(r"\b(roster|sign|signs|signed|signing|contract|bench|benched|leav|join|"
                            r"pickup|pick up|trade|free agent|offseason|org|lft|look for|part ways|parted|"
                            r"depart|releas|appoint|named to|reunit|transfer|inactive|extension|re-sign)\w*",
                            text or "", re.I)
    tail = [FALLBACKS["roster"], FALLBACKS["general"]] if roster_talk else [FALLBACKS["general"], FALLBACKS["roster"]]
    choices += [dict(x) for x in tail]
    return {"choices": choices, "pick": 0, "why": why}


@server.tool(annotations=ToolAnnotations(title="Make a new link", read_only_hint=False,
                                          destructive_hint=False, idempotent_hint=False,
                                          open_world_hint=True), structured_output=True)
def mint_link(destination: str) -> dict[str, Any]:
    """Create a brand-new polymarket.com/r/ short link for @PolymarketVAL.

    destination: an https://polymarket.com event, market or esports page. Every
    call makes a new link; nothing is reused. Returns {short_link, destination,
    warnings}."""
    dest = polymarket_destination(destination)
    out = create_link(dest)
    log.info("minted %s -> %s", out.get("short_link"), dest)
    return {"short_link": out["short_link"], "destination": dest, "warnings": out.get("warnings") or []}


# ── News stories: pick a market from Telegram ──────────────────────────────
# George, 24 Nov 2026: "allow me to select markets too via telegram like you did
# for the quote bot so i can pick which one for each news story as it comes in".
# VAL 20 (n8n) posts {story_id} to /news/offer right after a story reaches his
# Telegram and shows the buttons this returns; VAL 24 posts the tapped button
# to /news/pick, which mints the link and returns the post with its link line.
#
# No secret lives in n8n. An offer is only made for a real story the desk sent
# in the last three days (read from the desk database), at most once per story,
# and a pick needs that offer's random nonce, which only exists in George's
# Telegram buttons. A second tap on the same button returns the same link
# instead of minting another one.
OFFER_BUCKET = os.environ.get("OFFER_BUCKET", "valbot-desk-link-offers")
OFFER_MAX_AGE_DAYS = 3
_olock = threading.Lock()


def _gcs_token() -> str:
    r = requests.get("http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
                     headers={"Metadata-Flavor": "Google"}, timeout=5)
    r.raise_for_status()
    return r.json()["access_token"]


def load_offer(story_id: int) -> dict | None:
    r = requests.get(f"https://storage.googleapis.com/storage/v1/b/{OFFER_BUCKET}/o/offers%2F{story_id}.json",
                     params={"alt": "media"}, headers={"Authorization": f"Bearer {_gcs_token()}"}, timeout=20)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def save_offer(offer: dict) -> None:
    r = requests.post(f"https://storage.googleapis.com/upload/storage/v1/b/{OFFER_BUCKET}/o",
                      params={"uploadType": "media", "name": f"offers/{offer['story_id']}.json"},
                      headers={"Authorization": f"Bearer {_gcs_token()}", "Content-Type": "application/json"},
                      data=json.dumps(offer, ensure_ascii=False).encode(), timeout=20)
    r.raise_for_status()


def sent_story(story_id: int) -> dict | None:
    """The story as the desk sent it, through Neon's HTTP SQL endpoint (read only)."""
    url = os.environ["DATABASE_URL"]
    host = urlsplit(url).hostname
    r = requests.post(f"https://{host}/sql", timeout=20,
                      headers={"Neon-Connection-String": url, "Neon-Raw-Text-Output": "true"},
                      json={"query": "select id, kind, tweet from stories where id = $1 and status = 'sent' "
                                     f"and sent_at > now() - interval '{OFFER_MAX_AGE_DAYS} days'",
                            "params": [str(story_id)]})
    r.raise_for_status()
    rows = r.json().get("rows") or []
    return rows[0] if rows else None


def button_text(choice: dict) -> str:
    cta = (choice.get("cta") or "").rstrip(" :")
    return cta if len(cta) <= 48 else (choice.get("label") or cta)[:48]


def with_link(post: str, cta: str, short: str) -> str:
    """The link line goes under the news, above the closing [@source] credit,
    the same place the Quote Desk puts it above a quote's [Source, date]."""
    line = f"{cta} {short}"
    parts = (post or "").rstrip().split("\n\n")
    if len(parts) > 1 and re.fullmatch(r"\[[^\n]*\]", parts[-1].strip()):
        return "\n\n".join(parts[:-1] + [line, parts[-1]])
    return "\n\n".join(parts + [line])


def bare(link: str) -> str:
    """George, 13 Nov: link lines drop the scheme."""
    return re.sub(r"^https?://", "", link or "")


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def offer_view(offer: dict) -> dict:
    buttons = [{"text": button_text(c), "data": f"pk:{offer['story_id']}:{i}:{offer['nonce']}"}
               for i, c in enumerate(offer["choices"])]
    lines = [f"{i + 1}. {_esc(c.get('cta', ''))} <i>{_esc(c.get('label', ''))}</i>" for i, c in enumerate(offer["choices"])]
    return {"story_id": offer["story_id"], "count": len(buttons), "buttons": buttons,
            "message": "🔗 <b>Pick a market for this story</b>\n" + "\n".join(lines),
            "why": offer.get("why", "")}


def make_offer(story_id: int) -> dict:
    with _olock:
        offer = load_offer(story_id)
        if offer:
            return offer_view(offer)
    story = sent_story(story_id)
    if not story:
        raise LookupError(f"story {story_id} is not a story the desk sent in the last {OFFER_MAX_AGE_DAYS} days")
    picked = suggest(story["tweet"], "news")
    offer = {"story_id": story_id, "nonce": uuid.uuid4().hex[:12], "kind": story.get("kind"),
             "post": story["tweet"], "choices": picked["choices"], "why": picked.get("why", ""),
             "made_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "picks": {}}
    with _olock:
        earlier = load_offer(story_id)  # two calls for one story keep the first offer
        if earlier:
            return offer_view(earlier)
        save_offer(offer)
    log.info("news offer %s: %d choices", story_id, len(offer["choices"]))
    return offer_view(offer)


def make_pick(story_id: int, index: int, nonce: str) -> dict:
    with _olock:
        offer = load_offer(story_id)
    if not offer or not nonce or nonce != offer.get("nonce"):
        raise PermissionError("unknown offer")
    if not 0 <= index < len(offer["choices"]):
        raise ValueError("no such choice")
    choice = offer["choices"][index]
    done = offer["picks"].get(str(index))
    if not done:
        dest = polymarket_destination(choice["destination"])
        short = bare(create_link(dest)["short_link"])
        done = {"short_link": short, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        with _olock:
            latest = load_offer(story_id) or offer
            latest["picks"][str(index)] = done
            save_offer(latest)
        log.info("news pick %s/%d minted %s -> %s", story_id, index, short, dest)
    cta = (choice.get("cta") or "").strip()
    return {"story_id": story_id, "short_link": done["short_link"], "cta": cta,
            "label": choice.get("label", ""), "post": with_link(offer["post"], cta, done["short_link"]),
            "toast": f"Link ready: {done['short_link']}"}


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except ValueError:
        return {}


@server.custom_route("/news/offer", methods=["POST"])
async def news_offer(request: Request):
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse
    body = await _json_body(request)
    try:
        story_id = int(body.get("story_id"))
    except (TypeError, ValueError):
        return JSONResponse({"error": "story_id is required"}, status_code=400)
    try:
        return JSONResponse(await run_in_threadpool(make_offer, story_id))
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except Exception as exc:  # never echo upstream bodies; they can carry keys
        log.warning("news offer %s failed: %s", story_id, type(exc).__name__)
        return JSONResponse({"error": "offer failed"}, status_code=502)


@server.custom_route("/news/pick", methods=["POST"])
async def news_pick(request: Request):
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse
    body = await _json_body(request)
    # Telegram's callback data is "pk:<story>:<choice>:<nonce>"; VAL 24 passes it through.
    hit = re.fullmatch(r"pk:(\d+):(\d+):([0-9a-f]{12})", str(body.get("data") or ""))
    if not hit:
        return JSONResponse({"error": "not a market button"}, status_code=400)
    try:
        return JSONResponse(await run_in_threadpool(make_pick, int(hit[1]), int(hit[2]), hit[3]))
    except (PermissionError, ValueError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except Exception as exc:
        log.warning("news pick %s failed: %s", hit[1], type(exc).__name__)
        return JSONResponse({"error": "link failed", "toast": "Could not make the link, tap again"}, status_code=502)


# ── The cloud desk: the newest build for the page (21 Dec 2026) ─────────────
# George, 21 Dec 2026: the desk "must run regardless" of his Mac (that day it waited
# until 13:16, when the Mac woke from a flat battery). The Cloud Run job
# quote-desk-build writes every finished build to GCS and the Quote Desk page asks
# these three read-only tools for the newest one when it is opened. The contract is
# docs/cloud-desk.md:
#
#   gs://polymarketval-quote-state/desk/live.json         the current build, written last
#   .../desk/builds/<build_id>/build.json                  the same object as live.json
#   .../desk/builds/<build_id>/cards-<i>.json  (i < parts)  the desk-data rows, in order
#   .../desk/builds/<build_id>/img/<name>     (packs)       the photo packs, read in slices
#
# Nothing else is read and no path comes from the caller: build_id must look like
# 20261222-071503, part must be below its build.json's parts and name must be one of
# its packs. Every failure is a ToolError with a short plain sentence, which the page
# may show; the store's own replies never reach the caller.
DESK_BUCKET = "polymarketval-quote-state"
BUILD_ID = re.compile(r"[0-9]{8}-[0-9]{6}")                # fullmatch: ASCII digits, no newline
PACK_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")  # a bare file name, e.g. p1222-00.jpg
PHOTO_MAX = 2_000_000    # bytes in one desk_photo slice
BUILD_TTL = 300.0        # seconds a build's build.json is kept; a finished build never changes
_builds: dict[str, tuple[float, dict]] = {}
_blk = threading.Lock()
_tls = threading.local()


def _desk_session() -> requests.Session:
    """One HTTP session per worker thread: a swapped-in build costs the page one
    desk_photo call per photo, and those calls reuse their connections to GCS."""
    s = getattr(_tls, "session", None)
    if s is None:
        s = _tls.session = requests.Session()
    return s


def _desk_read(path: str, headers: dict | None = None) -> requests.Response | None:
    """One object of the bucket (a JSON API media download), or None when it does not exist."""
    url = f"https://storage.googleapis.com/storage/v1/b/{DESK_BUCKET}/o/{quote(path, safe='')}"
    try:
        r = _desk_session().get(url, params={"alt": "media"}, timeout=30,
                                headers={"Authorization": f"Bearer {_gcs_token()}", **(headers or {})})
    except (requests.RequestException, KeyError, ValueError) as exc:
        log.warning("desk read %s failed: %s", path, type(exc).__name__)
        raise ToolError("the desk store did not answer, try again") from None
    if r.status_code == 404:
        return None
    if r.status_code == 416:  # a range past the end: the pack is shorter than build.json says
        raise ToolError("that photo pack is shorter than its build says")
    if r.status_code not in (200, 206):
        log.warning("desk read %s: HTTP %s", path, r.status_code)
        raise ToolError("the desk store did not answer, try again")
    return r


def _desk_json(r: requests.Response, what: str) -> Any:
    try:
        return json.loads(r.content)
    except ValueError:
        raise ToolError(f"{what} is unreadable") from None


def _whole(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _build_id(v: Any) -> str:
    if not isinstance(v, str) or not BUILD_ID.fullmatch(v):
        raise ToolError("build_id must look like 20261222-071503")
    return v


def _build_index(build_id: str) -> dict:
    """{"parts": n, "packs": {name: size}} from the build's build.json, kept BUILD_TTL seconds."""
    now = time.monotonic()
    with _blk:
        hit = _builds.get(build_id)
        if hit and now - hit[0] < BUILD_TTL:
            return hit[1]
    r = _desk_read(f"desk/builds/{build_id}/build.json")
    if r is None:
        raise ToolError(f"there is no desk build {build_id}")
    b = _desk_json(r, f"build {build_id}")
    ok = isinstance(b, dict) and b.get("build_id") == build_id and _whole(b.get("parts")) \
        and b["parts"] >= 0 and isinstance(b.get("packs"), list)
    sizes: dict[str, int] = {}
    for p in b["packs"] if ok else []:
        if not (isinstance(p, dict) and isinstance(p.get("name"), str) and PACK_FILE.fullmatch(p["name"])
                and _whole(p.get("bytes")) and p["bytes"] >= 0):
            ok = False
            break
        sizes[p["name"]] = p["bytes"]
    if not ok:
        log.warning("desk build %s: build.json does not match docs/cloud-desk.md", build_id)
        raise ToolError(f"build {build_id} is unreadable")
    index = {"parts": b["parts"], "packs": sizes}
    with _blk:
        for k in [k for k, (t, _) in _builds.items() if now - t >= BUILD_TTL]:
            del _builds[k]
        _builds[build_id] = (now, index)
    return index


def live_build() -> dict:
    """desk/live.json as the build job wrote it, or {"build_id": None} before the first build."""
    r = _desk_read("desk/live.json")
    if r is None:
        return {"build_id": None}
    live = _desk_json(r, "the live build")
    if not isinstance(live, dict) or not isinstance(live.get("build_id"), str) \
            or not BUILD_ID.fullmatch(live["build_id"]):
        log.warning("desk/live.json does not match docs/cloud-desk.md")
        raise ToolError("the live build is unreadable")
    return live


def build_part(build_id: Any, part: Any) -> dict:
    build_id = _build_id(build_id)
    if not _whole(part) or part < 0:
        raise ToolError("part must be a whole number, 0 or more")
    n = _build_index(build_id)["parts"]
    if part >= n:
        raise ToolError(f"build {build_id} has parts 0 to {n - 1}" if n else f"build {build_id} has no parts")
    r = _desk_read(f"desk/builds/{build_id}/cards-{part}.json")
    if r is None:
        raise ToolError(f"part {part} of build {build_id} is missing")
    cards = _desk_json(r, f"part {part} of build {build_id}")
    if not isinstance(cards, list):
        raise ToolError(f"part {part} of build {build_id} is unreadable")
    return {"build_id": build_id, "part": part, "cards": cards}


CONTENT_RANGE = re.compile(r"bytes ([0-9]+)-([0-9]+)/([0-9]+|\*)")


def photo_slice(build_id: Any, name: Any, offset: Any, nbytes: Any) -> dict:
    """Bytes [offset, offset + nbytes) of one photo pack, through a ranged GCS read."""
    build_id = _build_id(build_id)
    if not isinstance(name, str) or not PACK_FILE.fullmatch(name):
        raise ToolError("name must be a photo pack's file name, like p1222-00.jpg")
    if not _whole(offset) or offset < 0:
        raise ToolError("offset must be a whole number, 0 or more")
    if not _whole(nbytes) or not 1 <= nbytes <= PHOTO_MAX:
        raise ToolError(f"bytes must be a whole number from 1 to {PHOTO_MAX:,}")
    size = _build_index(build_id)["packs"].get(name)
    if size is None:
        raise ToolError(f"build {build_id} has no photo pack by that name")
    if offset + nbytes > size:
        raise ToolError(f"that slice runs past the end of the pack ({size:,} bytes)")
    r = _desk_read(f"desk/builds/{build_id}/img/{name}",
                   {"Range": f"bytes={offset}-{offset + nbytes - 1}", "Accept-Encoding": "identity"})
    if r is None:
        raise ToolError(f"that photo pack is missing from build {build_id}")
    data = r.content
    if r.status_code == 206:
        # The slice must start where asked, in a pack of the size build.json gives.
        hit = CONTENT_RANGE.fullmatch((r.headers.get("Content-Range") or "").strip())
        if not hit or int(hit[1]) != offset or (hit[3] != "*" and int(hit[3]) != size):
            data = b""
    elif len(data) == size:  # the store ignored the range and sent the whole pack
        data = data[offset:offset + nbytes]
    else:
        data = b""
    if len(data) != nbytes:
        log.warning("desk photo %s/%s: got %d bytes for %d at %d", build_id, name, len(data), nbytes, offset)
        raise ToolError("that photo pack does not match its build")
    return {"build_id": build_id, "name": name, "offset": offset, "bytes": nbytes,
            "data": base64.b64encode(data).decode("ascii")}


def _reply(obj: dict) -> CallToolResult:
    """The answer as one compact JSON text block and no structuredContent. The page
    reads a call's payload, which is that block parsed (structuredContent would win if
    it were there), so a 3 MB part or a 2 MB photo slice crosses the connector once
    instead of twice; claude.ai refuses answers past its size limit (response_too_large)."""
    try:
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except ValueError:
        raise ToolError("that part of the build is unreadable") from None
    return CallToolResult(content=[TextContent(type="text", text=text)])


# The page sends plain JSON. Arguments are typed for the schema only and checked in
# the tools themselves, so "3", 3.0 and true are refused with a short sentence
# instead of being coerced by pydantic.
DeskBuildId = Annotated[Any, WithJsonSchema({"type": "string", "pattern": "^[0-9]{8}-[0-9]{6}$",
                                             "description": "a build_id from desk_build, e.g. 20261222-071503"})]
DeskPart = Annotated[Any, WithJsonSchema({"type": "integer", "minimum": 0,
                                          "description": "0 to the build's parts - 1"})]
DeskPack = Annotated[Any, WithJsonSchema({"type": "string",
                                          "description": "a photo pack's file name, e.g. p1222-00.jpg: "
                                                         "a card image's path without img/"})]
DeskOffset = Annotated[Any, WithJsonSchema({"type": "integer", "minimum": 0,
                                            "description": "where the slice starts in the pack"})]
DeskBytes = Annotated[Any, WithJsonSchema({"type": "integer", "minimum": 1, "maximum": PHOTO_MAX,
                                           "description": "how many bytes, 1 to 2,000,000"})]
_DESK_HINTS = dict(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


@server.tool(annotations=ToolAnnotations(title="Newest desk build", **_DESK_HINTS))
def desk_build() -> CallToolResult:
    """The newest finished cloud build of the Quote Desk: desk/live.json as the build job
    wrote it ({build_id, date, deck_date, fingerprint, built_at, made_at, kind, since, new,
    cards, youtube, parts, packs}), or {"build_id": null} when there is none yet."""
    return _reply(live_build())


@server.tool(annotations=ToolAnnotations(title="One part of a desk build", **_DESK_HINTS))
def desk_part(build_id: DeskBuildId, part: DeskPart) -> CallToolResult:
    """One slice of a build's cards (desk-data rows, in order): {build_id, part, cards}.
    part runs from 0 to the build's parts - 1."""
    return _reply(build_part(build_id, part))


@server.tool(annotations=ToolAnnotations(title="Photo bytes from a desk build", **_DESK_HINTS))
def desk_photo(build_id: DeskBuildId, name: DeskPack, offset: DeskOffset, bytes: DeskBytes) -> CallToolResult:
    """Bytes [offset, offset + bytes) of one of a build's photo packs, as standard base64:
    {build_id, name, offset, bytes, data}. A card image gives name (its path without
    img/), offset and bytes; a slice is at most 2,000,000 bytes and stays inside the pack."""
    return _reply(photo_slice(build_id, name, offset, bytes))


@server.custom_route("/healthz", methods=["GET"])
async def healthz(_: Request):
    return PlainTextResponse("ok")


TOKEN = os.environ.get("PATH_TOKEN", "")
if len(TOKEN) < 24:
    raise SystemExit("PATH_TOKEN missing or too short")

app = server.streamable_http_app(
    streamable_http_path=f"/mcp/{TOKEN}",
    stateless_http=True,
    json_response=True,
    # Cloud Run's Host header is the run.app name; claude.ai calls server to
    # server, so there is no browser to rebind. The path token is the guard.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    host="0.0.0.0",
)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
