"""Polymarket Valorant market context (best effort, never load-bearing).

A market link is a nice-to-have; quote accuracy is not. Every failure here is
swallowed and returns an empty context so the pipeline keeps running.
The observation time is recorded with each probability (gap #15).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import requests

log = logging.getLogger("vqd.markets")

SEARCH_URL = "https://gamma-api.polymarket.com/public-search"


def fetch_valorant_markets(limit: int = 20, timeout: int = 20) -> tuple[list[dict], str]:
    """Return (markets, as_of_iso). Empty list when the API is unavailable."""
    as_of = datetime.now(timezone.utc).isoformat()
    try:
        resp = requests.get(
            SEARCH_URL,
            params={"q": "Valorant", "limit_per_type": 50},
            timeout=timeout,
        )
        if resp.status_code != 200:
            log.warning("polymarket search returned HTTP %s", resp.status_code)
            return [], as_of
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning("polymarket search failed (%s); continuing without markets",
                    type(exc).__name__)
        return [], as_of

    events = payload.get("events") or []
    markets: list[dict] = []

    for event in events:
        if event.get("closed") or event.get("archived"):
            continue
        if event.get("active") is False:
            continue
        title = event.get("title") or event.get("slug") or ""
        for market in event.get("markets") or []:
            if market.get("closed") or market.get("archived"):
                continue
            if market.get("active") is False:
                continue
            probability = _extract_probability(market)
            markets.append(
                {
                    "event_title": title,
                    "market_title": market.get("question") or market.get("groupItemTitle") or title,
                    "probability": probability,
                    "volume": _as_float(market.get("volumeNum") or market.get("volume")),
                    "end_date": market.get("endDate"),
                    "as_of": as_of,
                }
            )

    # Most-traded first: those are the markets worth tying a quote to.
    markets.sort(key=lambda m: m["volume"] or 0.0, reverse=True)
    return markets[:limit], as_of


def _as_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _extract_probability(market: dict) -> float | None:
    """Best-effort YES probability, normalized to 0–1."""
    price = _as_float(market.get("lastTradePrice"))
    if price is None:
        outcome_prices = market.get("outcomePrices")
        if isinstance(outcome_prices, str):
            import json

            try:
                outcome_prices = json.loads(outcome_prices)
            except json.JSONDecodeError:
                outcome_prices = None
        if isinstance(outcome_prices, list) and outcome_prices:
            price = _as_float(outcome_prices[0])
    if price is None:
        return None
    if 0.0 <= price <= 1.0:
        return round(price, 4)
    if 1.0 < price <= 100.0:
        return round(price / 100.0, 4)
    return None


def compact_market_json(markets: list[dict], limit: int = 20) -> list[dict]:
    """Trim to what the quote model actually needs."""
    return [
        {
            "market": m["market_title"],
            "event": m["event_title"],
            "probability": m["probability"],
        }
        for m in markets[:limit]
    ]
