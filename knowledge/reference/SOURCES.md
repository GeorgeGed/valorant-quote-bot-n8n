# Sources: what each one can and cannot tell you

A news bot is only as good as its provenance. Every claim it posts should trace
to a source that could actually know the answer. This file is what the quote
desk learned about each one — including the ways they mislead.

The ordering principle throughout: **primary beats aggregated, and a
self-statement beats a database.** Subroza's flag follows his own X display
name (🇲🇦), not a database's primary-nationality field.

---

## Tier 1 — authoritative, cite freely

### Riot / VALORANT Esports official
- `valorantesports.com` — schedule, standings, official brackets.
- Riot's own X accounts (`@valesports_na`, `@valesports_emea`, etc.) for
  format changes, rule changes, roster-lock dates.
- **Best for:** anything about competition structure, official results, formats.
- **Cannot tell you:** anything before it is announced. Riot confirms late.

### Team / org accounts
- The org's own X account and site for **signings, departures, coaching
  changes**. An org announcing its own roster is primary.
- **Trap:** orgs announce *after* the fact and sometimes after leaks. "First to
  report" is almost never the org.

### The player themselves
- A player's own X/stream statement about their own situation is primary.
- **This is the single most reliable source for nationality**, above any
  database. See `data/name_pitfalls.json`.
- **Trap:** players announce retirement/breaks emotionally and sometimes
  reverse them. A stated intention is not an event.

### Riot Flickr (photography)
Four accounts only: `valorantesports` (global), `vctamericas`, `vctemea`,
`vctpacific`.
- **There is no Game Changers account.** A GC card cannot be illustrated from
  this source; do not promise photos you cannot get.
- Photos are captioned with player handles and team names, which is why the
  caption-matching roster exists.
- Sort **newest-first** or you will publish a player in a two-year-old jersey.
  This shipped: Zellsis in old kit after a team change.

---

## Tier 2 — reliable with verification

### Liquipedia (`liquipedia.net/valorant`)
- **Best for:** rosters, historical results, player real names, transfer
  history, tournament archives.
- Community-edited but heavily curated for esports. The quote desk's flag
  research used it as a primary reference, always alongside a second source.
- **Trap:** in-progress transfers may be edited speculatively before official
  announcement.

### VLR.gg
- **Best for:** match results, schedules, stats, player pages, transfer news.
  The de-facto community hub; fastest reliable match data.
- **Trap:** the forum is not the site. VLR *articles* and *match pages* are
  reliable; VLR *threads* are rumour.
- **Historic trap:** a CSS bug on vlr.gg once made an entire roster's flags
  render as American. This is the origin of the desk's "never infer a flag,
  always cite" rule. **Scraped visual data can lie.**

### Esports Earnings, Wikipedia
- Cross-reference only. Good for birth dates, nationality, career totals.
- Wikipedia is reliable for notable players and useless for tier-two.

---

## Tier 3 — leads, never citations

### Insider / journalist accounts
Report transfers ahead of orgs. Treat as a **lead that needs confirmation**,
and if you must post it, attribute explicitly: "per <name>", never as fact.
Track individual reporters' hit rates rather than trusting the category.

### Streams and watch parties
This is where the quote desk operates, and it is the most dangerous source in
the list. See `reference/EDITORIAL_RULES.md` — the attribution section is not
optional reading. A stream contains:
- the streamer's own voice (what you want),
- the **official broadcast audio** playing through their stream,
- **guests** on the call,
- the streamer **reading chat aloud**.

All four arrive on one audio track and sound identical to a transcriber.
**Five cards shipped misattributed** before this was caught: a caster's
analysis published under Sliggy's name, johnqt's words under Zellsis's, and
FNS credited with a chat message he was reading out.

### Reddit / community forums
Sentiment only. Never a fact source.

---

## Rate limits and access, as encountered

| Source | Reality |
|---|---|
| Twitch Helix API | Requires client ID + secret; token auto-refreshes. `/streams` for live state, `/videos` for VODs. 100 logins per call. |
| Twitch VODs | **Not all streamers archive.** Boaster has zero archived VODs — he cannot be processed at all. Check before investing. |
| Subscriber-only VODs | Return `You must be logged into an account that has access`. This is permanent, not transient — do not retry. |
| YouTube (yt-dlp) | `--flat-playlist` returns **no upload timestamps**. Listing order is not proof of recency; resolve each date explicitly or you will publish three-week-old clips as news. |
| Flickr API | Works; needs a key. Size `k` (~1366px) is the practical ceiling for useful images. |

---

## Timezone: the error that is easy to miss

VOD and upload timestamps are **UTC**. VALORANT esports discourse is
**PT-anchored** (Riot's Americas broadcasts, most NA streamers).

A clip uploaded `Aug 31 02:31 UTC` is **Aug 30, 7:31pm PT** — an evening
stream, not the next day. Crediting it "Aug 31" is wrong and looks careless to
anyone who watched it live.

Convert to PT before writing any date.

---

## The rule that generalises

> A source that *could not possibly know* the fact is not a source.

An aggregator reporting a signing is reporting someone else's report. Find who
actually knew — the org, the player, or the journalist who broke it — and cite
that. When you cannot, say the claim is unconfirmed rather than laundering it
through a citation that does not support it.
