"""Polymarket context for a politics card. Read-only: nothing here trades or posts.

Three jobs: list the open politics markets, say how much real money a market
moved in the last day, and decide whether a market is about a given quote.

Two gamma fields lie and neither is used for money:

* `volume24hr` is SHARES, not dollars. On 9 November 2026 it read 1.58M on
  Democratic Presidential Nominee 2028, where the money that actually changed
  hands was $113k. A 1c longshot trades a hundred shares per dollar, so the
  gap is widest on exactly the boards full of longshots.
* An open event still carries children that cannot be traded: 8,512 of the
  23,947 politics children on that day were unlaunched placeholders with a
  price of zero. A market is only offered here when it is taking orders.

Cash is SUM(size * price) from Data API v2. The API filters silently when a
parameter is misnamed and answers with the unfiltered firehose, so every row
is checked against the event that was asked for and a stray row raises.

match_market returns nothing rather than a loose tie. Almost every quote the
lane finds mentions Trump, a president or an election, and so do a thousand
markets, so words like those can support a match but never make one.
"""

from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from functools import lru_cache

import requests

log = logging.getLogger("politics.markets")

GAMMA = "https://gamma-api.polymarket.com"
DATA_API = "https://data-api.polymarket.com"
SITE = "https://polymarket.com/event"
HEADERS = {"User-Agent": "politics-desk/0.1 (research client)"}
TIMEOUT = 40
PAUSE = 0.1
DAY = 86_400
# A walk this long means the feed stopped ending, and a sum cut off part way
# would be a confident wrong number.
MAX_PAGES = 400
# Past this the book's midpoint is noise, so use the price gamma reports.
WIDE_SPREAD = 0.10


class MarketDataError(RuntimeError):
    """The API answered with something a dollar figure cannot be built from."""


_markets: list[dict] | None = None


def _get(url: str, params: dict) -> dict | list:
    for attempt in range(4):
        resp = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
        if resp.status_code not in (429, 500, 502, 503, 504):
            break
        time.sleep(float(resp.headers.get("Retry-After") or 2 ** attempt))
    resp.raise_for_status()
    return resp.json()


def _floats(raw) -> list[float]:
    """Gamma serves outcome lists as a JSON string inside the JSON."""
    try:
        values = json.loads(raw) if isinstance(raw, str) else (raw or [])
        return [float(v) for v in values]
    except (TypeError, ValueError):
        return []


def _strings(raw) -> list[str]:
    try:
        values = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except ValueError:
        return []
    return [str(v) for v in values]


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_open(market: dict) -> bool:
    return bool(market.get("active")) and bool(market.get("acceptingOrders")) \
        and not market.get("closed") and not market.get("archived")


def _price(market: dict, outcome_prices: list[float], outcomes: list[str]) -> float | None:
    """The YES price: the book's midpoint, unless the book is too thin to mean it."""
    bid, ask = _number(market.get("bestBid")), _number(market.get("bestAsk"))
    if bid is not None and ask is not None and 0 <= ask - bid <= WIDE_SPREAD and ask > 0:
        return round((bid + ask) / 2, 4)
    if not outcome_prices:
        return None
    index = next((i for i, o in enumerate(outcomes) if o.lower() == "yes"), 0)
    return outcome_prices[index] if index < len(outcome_prices) else None


def _rows(event: dict) -> list[dict]:
    if event.get("closed") or event.get("archived"):
        return []
    children = event.get("markets") or []
    deep = len(children) > 1
    rows = []
    for market in children:
        if not _is_open(market):
            continue
        outcomes = _strings(market.get("outcomes"))
        prices = _floats(market.get("outcomePrices"))
        price = _price(market, prices, outcomes)
        if price is None:
            continue
        slug = market.get("slug") or ""
        rows.append({
            "title": market.get("question") or event.get("title") or "",
            "slug": slug,
            "url": f"{SITE}/{event.get('slug')}/{slug}" if deep else f"{SITE}/{event.get('slug')}",
            "price": price,
            "outcome_prices": prices,
            "outcomes": outcomes,
            "item": market.get("groupItemTitle") or "",
            "event_title": event.get("title") or "",
            "event_slug": event.get("slug") or "",
            "event_url": f"{SITE}/{event.get('slug')}",
            "event_id": str(event.get("id") or ""),
            "condition_id": market.get("conditionId") or "",
            "neg_risk": bool(market.get("negRisk") or event.get("negRisk")),
            "volume24hr": _number(market.get("volume24hr")) or 0.0,
        })
    return rows


# Which Polymarket tags each feed vertical reads. "games" is left out: it is
# sports fixtures, not video games.
VERTICAL_TAGS = {
    "politics": ("politics", "world", "geopolitics", "elections", "middle-east", "economy"),
    "gaming": ("gaming", "video-games", "pop-culture"),
    "tech-ai": ("tech", "ai", "business"),
    "sports": ("sports",),
    "nba": ("nba",),
    "nfl": ("nfl",),
    "soccer": ("epl", "premier-league", "champions-league", "la-liga", "soccer"),
    "tennis": ("tennis", "atp", "wta"),
    "culture-crypto": ("pop-culture", "crypto", "finance", "economy"),
}
_by_vertical: dict[str, list[dict]] = {}


def vertical_markets(vertical: str) -> list[dict]:
    """Open markets for a feed's vertical, deduplicated across its tags; politics by default."""
    vertical = vertical if vertical in VERTICAL_TAGS else "politics"
    if vertical == "politics":
        return politics_markets()
    if vertical in _by_vertical:
        return _by_vertical[vertical]
    seen, rows = set(), []
    for tag in VERTICAL_TAGS[vertical]:
        for row in _tag_rows(tag):
            key = (row.get("url"), row.get("title"))
            if key not in seen:
                seen.add(key)
                rows.append(row)
    if rows:
        _by_vertical[vertical] = rows
    return rows


def _tag_rows(tag: str) -> list[dict]:
    rows: list[dict] = []
    cursor = None
    try:
        for _ in range(MAX_PAGES):
            params = {"tag_slug": tag, "closed": "false", "limit": 100}
            if cursor:
                params["after_cursor"] = cursor
            page = _get(f"{GAMMA}/events/keyset", params)
            for event in page.get("events") or []:
                rows.extend(_rows(event))
            cursor = page.get("next_cursor")
            if not cursor or not page.get("events"):
                break
            time.sleep(PAUSE)
    except (requests.RequestException, ValueError, MarketDataError) as exc:
        log.warning("could not list %s markets (%s); continuing without them", tag, exc)
    return rows


def politics_markets(refresh: bool = False) -> list[dict]:
    """Every open politics market, one row per tradable outcome. Cached for the run.

    A market is context on a card, never the reason for one, so gamma being down
    returns an empty list and the desk carries on with no ties. That empty list
    is not cached, so the next call in the run asks again.
    """
    global _markets
    if _markets is not None and not refresh:
        return _markets
    rows: list[dict] = []
    cursor = None
    try:
        for _ in range(MAX_PAGES):
            params = {"tag_slug": "politics", "closed": "false", "limit": 100}
            if cursor:
                params["after_cursor"] = cursor
            page = _get(f"{GAMMA}/events/keyset", params)
            for event in page.get("events") or []:
                rows.extend(_rows(event))
            cursor = page.get("next_cursor")
            if not cursor or not page.get("events"):
                break
            time.sleep(PAUSE)
        else:
            raise MarketDataError("politics event walk never ended")
    except (requests.RequestException, ValueError, MarketDataError) as exc:
        log.warning("could not list politics markets (%s); continuing with none", exc)
        return []
    _markets = rows
    return rows


def _event(slug: str) -> dict | None:
    found = _get(f"{GAMMA}/events", {"slug": slug})
    return found[0] if found else None


def _market(slug: str) -> dict | None:
    found = _get(f"{GAMMA}/markets", {"slug": slug})
    return found[0] if found else None


def gamma_volume_24h(slug: str) -> float:
    """Gamma's own 24-hour figure. In shares. For comparison only, never for money."""
    record = _event(slug) or _market(slug)
    if record is None:
        raise MarketDataError(f"no event or market with slug {slug!r}")
    return float(record.get("volume24hr") or 0.0)


def real_dollars_24h(slug: str, now: float | None = None) -> float:
    """Cash traded in the last 24 hours on an event or a single market.

    SUM(size * price) from /v2/trades, taker side only so each fill counts once.
    Raises MarketDataError when the slug is unknown or the feed answers with
    rows for some other market: a dropped filter must not book Bitcoin's volume
    against an election.
    """
    event = _event(slug)
    if event is not None:
        query = {"event_id": event["id"]}
        allowed = {m.get("conditionId") for m in event.get("markets") or []}
        allowed_slug = event.get("slug")
    else:
        market = _market(slug)
        if market is None:
            raise MarketDataError(f"no event or market with slug {slug!r}")
        query = {"condition": market["conditionId"]}
        allowed = {market["conditionId"]}
        allowed_slug = None

    now = time.time() if now is None else now
    cutoff = now - DAY
    total = 0.0
    cursor = None
    for _ in range(MAX_PAGES):
        params = dict(query)
        if cursor:
            params["cursor"] = cursor    # the cursor carries the page size
        else:
            params["limit"] = 1000
        page = _get(f"{DATA_API}/v2/trades", params)
        rows = page.get("data") or []
        past_window = False
        for row in rows:
            if row.get("condition_id") not in allowed and row.get("event_slug") != allowed_slug:
                raise MarketDataError(
                    f"trade feed for {slug!r} returned a row for {row.get('condition_id')!r}")
            if row["timestamp"] < cutoff:
                past_window = True
                continue
            total += float(row["size"]) * float(row["price"])
        cursor = (page.get("pagination") or {}).get("next_cursor")
        if past_window or not cursor:
            return round(total, 2)
        time.sleep(PAUSE)
    raise MarketDataError(f"trade feed for {slug!r} never reached the 24-hour mark")


# ---- does this market belong on this quote ----------------------------------

# Function words and market boilerplate. They carry no topic in either language.
_STOP = frozenset("""
a about after again against all also am an and any are as at be because been before being but by can
could did do does doing during each end ever few for from further get got had has have having he her
here hers him his how i if in into is it its just like made make many may me more most much must my
new next no nor not now of off on once one only or other our ours out over own per really s same say
says she should so some still such than that the their them then there these they this those through
to too under until up very was we were what when where which while who whom why will with within
would yes you your
al au aux avec ce ces cet cette comme dans de des donc du elle elles en est et etre eux il ils je la
le les leur leurs lui ma mais me mes moi mon ne nos notre nous on ou par pas plus pour qu que quel
quelle qui sa sans se ses si son sont suis sur ta te tes toi ton tout tous toute toutes tu un une
va vers vos votre vous y ete fait faire ont avons avez sera seront
january february march april may june july august september october november december
monday tuesday wednesday thursday friday saturday sunday week weeks month months year years day days
today tomorrow win wins won winner winners
""".split())

# Words that describe politics in general. Thousands of markets share them, so
# two of them agreeing says nothing about which market a quote belongs to.
_GENERIC = frozenset("""
accept act action administration admitted affair age agree agreement airport announce announced another
anyone ask assembly attempt attorney back ballot bank begin behind bill board break briefing call called
campaign candidate capital capture case center chair chancellor charge charged chief city closed closer
closest coalition college combo commissioner concede confidence confirm confirmed congress conservative
constitutional continue council country county court create custody cut data debt decision declare
defense delayed deal default disclosure dissolve dissolved district divorce down early effect effective
effectively elect elected election emergency endorse enact enter expel export fall federal federally
fighting file finance find fire first force foreign form fraudulent full gain gas general give governor
grant ground guarantee guilty happen high hit house hung ice import incident independence interior
international issue jail join justice law lead leader leadership leave legislative liberal lift limit
local loser lower major majority margin market mayor mayoral media meet meeting member midterm military
minister minority move murder nation national nominate nomination nominee normal normalize
north nothing nuclear odd official officially oil open out pardoned parliament parliamentary part party
pass peace people pipeline place police policy politic political popular power praise premier presidency
president presidential press primary prime prison project proposition public publicly race rate
reconciliation recognize reform regime regional relation release released relief removed reopen reopened rep
representative republic reserve resign retirement return revoked right round rule run scheduled seat
second secretary security seen senate senator senior sentenced side sign signed site snap social
space special speaker stake state stock strike suspend sweep take talk tax term territory
test time together traffic treasury troop trump try united use usa veto victory visit vote voter voting
war wealth wear west white wife woman
""".split())

_ALIASES = {
    "pm": ("prime", "minister"), "premier": ("prime",), "ministre": ("minister",),
    "parties": ("party",), "partie": ("party",), "countries": ("country",), "passes": ("pass",),
    "presidentielle": ("presidential", "election", "french"), "presidentielles": ("presidential", "election", "french"),
    "presidentiel": ("presidential",), "president": ("president",), "elections": ("election",),
    "election": ("election",), "gouvernement": ("government",), "candidat": ("candidate",),
    "candidate": ("candidate",), "candidats": ("candidate",), "candidature": ("candidate",),
    "france": ("french",), "francais": ("french",), "francaise": ("french",), "french": ("french",),
    "israel": ("israel",), "israeli": ("israel",), "israelien": ("israel",), "israelienne": ("israel",),
    "iranian": ("iran",), "iranien": ("iran",), "iranienne": ("iran",),
    "russian": ("russia",), "russie": ("russia",), "russe": ("russia",),
    "ukrainian": ("ukraine",), "ukrainien": ("ukraine",), "ukrainienne": ("ukraine",),
    "chinese": ("china",), "chine": ("china",), "chinois": ("china",), "chinoise": ("china",),
    "taiwanese": ("taiwan",), "spanish": ("spain",), "espagne": ("spain",), "espagnol": ("spain",),
    "britain": ("uk",), "british": ("uk",), "german": ("germany",), "allemagne": ("germany",),
    "allemand": ("germany",), "italian": ("italy",), "italie": ("italy",),
    "democratic": ("democrat",), "democrats": ("democrat",), "dem": ("democrat",), "dems": ("democrat",),
    "democrate": ("democrat",), "democrates": ("democrat",),
    "republicans": ("republican",), "gop": ("republican",), "republicain": ("republican",),
    "republicains": ("republican",), "tariffs": ("tariff",), "douane": ("tariff",),
    "poutine": ("putin", "russia"), "putin": ("putin", "russia"),
    "zelensky": ("zelenskyy", "ukraine"), "zelenskyy": ("zelenskyy", "ukraine"), "zelenski": ("zelenskyy", "ukraine"),
    "netanyahu": ("netanyahu", "israel"), "netanyahou": ("netanyahu", "israel"), "bibi": ("netanyahu", "israel"),
    "khamenei": ("khamenei", "iran"), "macron": ("macron", "french"),
}

# "US" the country, never "us" the pronoun, so this one is case-sensitive.
_HONORIFICS = frozenset("""
president presidente vice senator sen rep representative congressman congresswoman governor gov mayor maire
secretary minister ministre prime premier chancellor ambassador former ancien ancienne mr mrs ms mme madame monsieur
dr prof professor general gen lord sir dame deputy depute deputee leader candidate candidat candidate
""".split())

# He is in most quotes this lane finds and hundreds of markets. Agreeing on him
# proves nothing about which of them a quote belongs to.
_NO_WITNESS = frozenset({"trump", "usa"})

# Naming a leader implies the country, which bridges "Poutine" to a Russia market.
# It is one word, though, so the country must not also count as a second witness.
_IMPLIED_BY = {"putin": "russia", "zelenskyy": "ukraine", "netanyahu": "israel",
               "khamenei": "iran", "macron": "french"}

_US_INITIALS = re.compile(r"\bUSA?\b|(?<![A-Za-z])U\.\s?S\.(?:\s?A\.)?")
_US_NAMES = re.compile(r"\bUnited States\b|\bAmeric(?:a|an|ans)\b|\b[EÉ]tats[- ]Unis\b|\bam[eé]ricaine?s?\b",
                       re.IGNORECASE)
_CEASEFIRE = re.compile(r"cessez[- ]le[- ]feu|cease[- ]fire", re.IGNORECASE)
# Bets on what somebody will say or post are about the word, not the subject.
_ABOUT_SPEECH = re.compile(r"#\s*(of\s*)?tweets|\b(say|says|mention|mentions|post|posts|tweet|tweets)\b", re.IGNORECASE)
_PLACEHOLDER = re.compile(r"^(person|candidate|party|option|other|player|team)\b", re.IGNORECASE)
# A board priced in brackets ("44 seats") is about a number no quote has stated.
_BRACKET = re.compile(r"^\W*\d")
_LADDER_ITEM = re.compile(r"^(by |before |after |in )?[\d\s,/.\-]*$|\b(january|february|march|april|may|june|july|"
                          r"august|september|october|november|december)\b", re.IGNORECASE)
# Boilerplate at the end of a market title, which no quote should have to echo.
_TITLE_TAIL = re.compile(r"\([^)]*\)|\bby\s*\.\.\.|\.\.\.|\bbefore \d{4}\b|\bin \d{4}\b", re.IGNORECASE)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c))


def _words(text: str) -> list[str]:
    text = _CEASEFIRE.sub(" ceasefire ", text)
    text = _US_NAMES.sub(" usa ", _US_INITIALS.sub(" usa ", text))
    text = _fold(text).lower().replace("'", " ").replace("\u2019", " ")
    return re.findall(r"[a-z][a-z-]*[a-z]|[a-z]", text)


@lru_cache(maxsize=100_000)
def _terms(text: str) -> frozenset[str]:
    """The topic words of a text, in one vocabulary across English and French."""
    out: set[str] = set()
    for word in _words(text or ""):
        for part in word.split("-"):
            if part in _STOP or len(part) < 2:
                continue
            if part in _ALIASES:
                out.update(_ALIASES[part])
                continue
            stem = part[:-1] if len(part) > 3 and part.endswith("s") and not part.endswith("ss") else part
            if stem in _ALIASES:
                out.update(_ALIASES[stem])
            elif stem not in _STOP:
                out.add(stem)
    return frozenset(out)


def _is_generic(term: str) -> bool:
    # Two letters is a state code or a stray word: "CA-12", "co", "oh".
    return term in _GENERIC or len(term) <= 2


def _weight(term: str) -> int:
    return 1 if _is_generic(term) else 3


def _mass(terms: set[str]) -> int:
    return sum(_weight(t) for t in terms)


def _distinct(terms: set[str]) -> set[str]:
    return {t for t in terms if not _is_generic(t)}


@lru_cache(maxsize=100_000)
def _surname_terms(item: str) -> frozenset[str]:
    """What identifies an outcome: a surname, or nothing for a dated ladder rung."""
    words = [w for w in _words(item) if w not in _STOP]
    if not words or _LADDER_ITEM.search(item):
        return frozenset()
    return _terms(words[-1])


def _is_named(item: str, have: set[str], raw: str) -> bool:
    """Whether a text names this outcome, and not someone who shares the surname.

    "Nadav Eyal" is not Keren Terner Eyal, and "the royal family" is not Ségolène
    Royal, so a surname has to be capitalised and must not follow a different
    first name.
    """
    surname = _surname_terms(item)
    if not surname or not surname <= have:
        return False
    words = [w for w in _words(item) if w not in _STOP]
    literal = list(re.finditer(rf"([\w'-]+\.?\s+)?\b{re.escape(words[-1])}\b", _fold(raw), re.IGNORECASE))
    if not literal:
        return True          # reached through an alias: Poutine for Putin
    for hit in literal:
        name_at = hit.start() + len(hit.group(1) or "")
        if not _fold(raw)[name_at].isupper():
            continue
        before = (hit.group(1) or "").strip(" .")
        if not before or not before[0].isupper():
            return True
        parts = _words(before)
        if all(p in words or p in _STOP or p in _HONORIFICS for p in parts):
            return True
    return False


def _name_groups(title: str) -> list[set[str]]:
    """The separate things a market title is about. One person's two names are one thing."""
    groups: list[set[str]] = []
    joined = False
    for token in re.findall(r"[^\W\d_][\w'’-]*", _fold(title)):
        if len(token) == 1:
            continue          # a middle initial does not split a name
        terms = _distinct(_terms(token))
        if not terms:
            joined = False
            continue
        if joined and token[0].isupper():
            groups[-1] |= terms
        else:
            groups.append(terms)
        joined = token[0].isupper()
    return groups


def _agreeing(terms: set[str], groups: list[set[str]]) -> tuple[int, int]:
    """(separate specific things found, generic words found) among these terms."""
    return sum(1 for g in groups if g & terms), sum(1 for t in terms if _is_generic(t))


def _usable(row: dict) -> bool:
    title = f"{row.get('event_title', '')} {row.get('title', '')}"
    item = row.get("item") or ""
    return not (_ABOUT_SPEECH.search(title) or _PLACEHOLDER.search(item) or _BRACKET.match(item))


def _groups(markets: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for row in markets:
        if _usable(row) and row.get("price") is not None:
            groups.setdefault(row.get("event_slug") or row.get("slug") or row.get("title", ""), []).append(row)
    return groups


def _title(rows: list[dict]) -> str:
    first = rows[0]
    return _TITLE_TAIL.sub(" ", first.get("event_title") or first.get("title") or "")


def _base_terms(rows: list[dict]) -> frozenset[str]:
    return _terms(_title(rows))


def _judge(rows: list[dict], hint: set[str], quote: set[str], raw: str, bar: float) -> dict | None:
    """Score one event against a quote, or None when the tie is not good enough."""
    have = hint | quote
    named = [r for r in rows if r.get("item") and _is_named(r["item"], have, raw)] if len(rows) > 1 else []
    item = named[0] if len(named) == 1 else None
    base = _base_terms(rows)
    groups = _name_groups(_title(rows))
    wanted = set(base)
    if item is not None:
        surname = _surname_terms(item["item"])
        wanted |= surname
        groups.append(surname)
        # A candidate's name must not pull a quote about him onto whichever
        # race happens to list him: the race itself has to be in the text.
        if len(base & have) < min(2, len(base)):
            return None
    if not wanted:
        return None
    matched = wanted & have
    strong = _distinct(matched)
    things, generic = _agreeing(matched, groups)
    if not things or (things < 2 and generic < 2):
        return None
    coverage = _mass(matched) / _mass(wanted)
    if coverage < bar:
        return None
    # The quote itself has to be about this, and so does the desk's hint when
    # there is one. A hint alone can be wrong; a quote alone can be a passing
    # mention. Both have to point at the same specific thing.
    implied = {country for leader, country in _IMPLIED_BY.items() if leader in quote}
    witnesses = (matched & quote) - implied - _NO_WITNESS
    said, also = _agreeing(witnesses, groups)
    if not said or said + also < 2:
        return None
    if hint and (not (strong & hint) or len(wanted & hint) < min(2, len(wanted))):
        return None
    # With no hint nobody has said what the quote is about, so a list of names
    # that happens to overlap a title is not enough: it takes two specific things.
    if not hint and things < 2:
        return None
    return {"coverage": coverage, "strong": strong, "matched": matched, "item": item, "rows": rows}


def _pick(verdict: dict) -> dict:
    """One row to show: the outcome named, or the event's leading line."""
    rows = verdict["rows"]
    item = verdict["item"]
    if item is not None or len(rows) == 1:
        chosen = dict(item or rows[0])
    else:
        # A mutually exclusive board has a favourite. A dated ladder has a
        # most-traded line, and quoting its top price would just be the longest date.
        lead = max(rows, key=lambda r: r["price"] if r.get("neg_risk") else (r.get("volume24hr") or 0.0))
        chosen = dict(lead)
        if lead.get("neg_risk") and lead.get("item"):
            # The race is the subject, so the title has to say whose price this is.
            chosen["title"] = f"{lead.get('event_title')}: {lead['item']}"
            chosen["url"] = lead.get("event_url") or lead.get("url")
    chosen["match_terms"] = sorted(verdict["matched"])
    chosen["match_coverage"] = round(verdict["coverage"], 2)
    return chosen


def match_market(quote_text: str, market_hint: str, markets: list[dict]) -> dict | None:
    """The market a quote is genuinely about, or None. A weak tie is worse than none."""
    hint = _terms(market_hint or "")
    quote = _terms(quote_text or "")
    if not quote or not markets:
        return None
    # With no hint the quote is the only witness, so it has to carry more.
    bar = 0.75 if hint else 0.85
    verdicts = []
    for rows in _groups(markets).values():
        verdict = _judge(rows, hint, quote, f"{market_hint or ''} . {quote_text or ''}", bar)
        if verdict:
            verdicts.append(verdict)
    if not verdicts:
        return None
    verdicts.sort(key=lambda v: (-v["coverage"], -len(v["strong"]),
                                 -sum(r.get("volume24hr") or 0.0 for r in v["rows"])))
    best = verdicts[0]
    for other in verdicts[1:]:
        if best["coverage"] - other["coverage"] > 0.05:
            break
        # Two boards on the same subject is fine. Two equally good boards on
        # different subjects means the quote does not say which.
        if not (best["strong"] & other["strong"]):
            return None
    return _pick(best)
