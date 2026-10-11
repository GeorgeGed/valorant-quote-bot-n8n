#!/usr/bin/env python3
"""Build a player-nationality table from Liquipedia's own category pages.

Liquipedia files every player under a nationality category ("Category:American
Players"), so one request per country returns every player from that country.
That is ~60 requests for the whole scene rather than one per player, and the
nationality comes from Liquipedia's own classification rather than our guess.

    python worker/import_nationalities.py            # write the table
    python worker/import_nationalities.py --dry-run  # count only

Output: worker/player_flags.json, merged UNDER config/roster.json by
load_roster(), so the hand-verified asset always wins.

Rate limiting is deliberate and non-negotiable: Liquipedia asks for a real
User-Agent and no parallel requests. A scraper that gets the project banned is
worse than no scraper.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

API = "https://liquipedia.net/valorant/api.php"
HEADERS = {
    "User-Agent": "ValorantQuoteDesk/1.0 (personal quote-verification tool)",
    "Accept-Encoding": "gzip",
}

# Liquipedia's demonym -> flag. Only nationalities that actually appear in the
# VALORANT scene; anything absent simply is not imported.
COUNTRIES = {
    "American": "🇺🇸", "Canadian": "🇨🇦", "Brazilian": "🇧🇷", "Argentine": "🇦🇷",
    "Chilean": "🇨🇱", "Mexican": "🇲🇽", "Uruguayan": "🇺🇾", "Colombian": "🇨🇴",
    "Peruvian": "🇵🇪", "Venezuelan": "🇻🇪",
    "British": "🇬🇧", "French": "🇫🇷", "German": "🇩🇪", "Spanish": "🇪🇸",
    "Italian": "🇮🇹", "Portuguese": "🇵🇹", "Dutch": "🇳🇱", "Belgian": "🇧🇪",
    "Swedish": "🇸🇪", "Danish": "🇩🇰", "Norwegian": "🇳🇴", "Finnish": "🇫🇮",
    "Polish": "🇵🇱", "Czech": "🇨🇿", "Slovak": "🇸🇰", "Ukrainian": "🇺🇦",
    "Russian": "🇷🇺", "Turkish": "🇹🇷", "Latvian": "🇱🇻", "Lithuanian": "🇱🇹",
    "Estonian": "🇪🇪", "Serbian": "🇷🇸", "Croatian": "🇭🇷", "Slovenian": "🇸🇮",
    "Romanian": "🇷🇴", "Bulgarian": "🇧🇬", "Greek": "🇬🇷", "Hungarian": "🇭🇺",
    "Austrian": "🇦🇹", "Swiss": "🇨🇭", "Irish": "🇮🇪", "Icelandic": "🇮🇸",
    "Israeli": "🇮🇱", "Moroccan": "🇲🇦", "Egyptian": "🇪🇬", "Tunisian": "🇹🇳",
    "Algerian": "🇩🇿", "Saudi Arabian": "🇸🇦", "Emirati": "🇦🇪", "Kuwaiti": "🇰🇼",
    "Jordanian": "🇯🇴", "Lebanese": "🇱🇧", "Bosnian": "🇧🇦", "Armenian": "🇦🇲",
    "Kazakh": "🇰🇿", "Azerbaijani": "🇦🇿", "Georgian": "🇬🇪", "Belarusian": "🇧🇾",
    "Korean": "🇰🇷", "Japanese": "🇯🇵", "Chinese": "🇨🇳", "Taiwanese": "🇹🇼",
    "Singaporean": "🇸🇬", "Malaysian": "🇲🇾", "Indonesian": "🇮🇩",
    "Filipino": "🇵🇭", "Thai": "🇹🇭", "Vietnamese": "🇻🇳", "Indian": "🇮🇳",
    "Australian": "🇦🇺", "New Zealand": "🇳🇿", "Hong Kong": "🇭🇰",
    "South African": "🇿🇦", "Nigerian": "🇳🇬", "Pakistani": "🇵🇰",
    "Mongolian": "🇲🇳", "Nepalese": "🇳🇵", "Bangladeshi": "🇧🇩",
}

# Category pages carry maintenance entries that are not people.
NOT_A_PLAYER = ("Category:", "Template:", "File:", "Portal:", "Liquipedia:")


def members(category: str, session: requests.Session) -> list[str]:
    """Every page in one category, following continuation."""
    out: list[str] = []
    params = {
        "action": "query",
        "list": "categorymembers",
        "cmtitle": f"Category:{category}",
        "cmlimit": "500",
        "format": "json",
    }
    while True:
        resp = session.get(API, params=params, headers=HEADERS, timeout=30)
        if resp.status_code != 200:
            print(f"  {category}: HTTP {resp.status_code}", file=sys.stderr)
            return out
        data = resp.json()
        for item in data.get("query", {}).get("categorymembers", []):
            title = item.get("title", "")
            if title and not title.startswith(NOT_A_PLAYER):
                out.append(title)
        cont = data.get("continue", {}).get("cmcontinue")
        if not cont:
            return out
        params["cmcontinue"] = cont
        # Liquipedia asks for serial requests with a gap. Respect it.
        time.sleep(2.0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", default=str(Path(__file__).with_name("player_flags.json")))
    args = parser.parse_args()

    session = requests.Session()
    table: dict[str, dict] = {}
    collisions: list[str] = []

    for country, flag in COUNTRIES.items():
        names = members(f"{country} Players", session)
        for name in names:
            key = name.lower()
            if key in table and table[key]["flag"] != flag:
                # Dual nationality, or two players sharing a handle. Either way
                # the flag is no longer certain, so it is dropped rather than
                # guessed — a wrong flag on a card is worse than none.
                collisions.append(f"{name}: {table[key]['country']} vs {country}")
                table[key]["ambiguous"] = True
                continue
            table[key] = {
                "handle": name,
                "flag": flag,
                "country": country,
                "source": f"liquipedia Category:{country} Players",
            }
        print(f"  {country:16} {len(names):4}")
        time.sleep(2.0)

    clean = {k: v for k, v in table.items() if not v.get("ambiguous")}
    print(f"\n{len(clean)} players with an unambiguous nationality")
    print(f"{len(collisions)} dropped as ambiguous (dual nationality or shared handle)")

    if args.dry_run:
        for c in collisions[:10]:
            print(f"  ambiguous: {c}")
        return 0

    Path(args.out).write_text(
        json.dumps(
            {
                "_meta": {
                    "source": "liquipedia.net/valorant nationality categories",
                    "why": "Cards need a flag for every player named, not just the speaker. Liquipedia classifies its own players by nationality, so this is their data rather than our inference.",
                    "ambiguous_dropped": len(collisions),
                    "layering": "Merged UNDER config/roster.json — the hand-verified asset always wins.",
                },
                "players": clean,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
