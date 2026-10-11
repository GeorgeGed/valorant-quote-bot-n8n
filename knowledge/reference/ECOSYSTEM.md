# The VALORANT esports ecosystem — structural primer

**Scope warning, read this first.**

This file describes **structure**, not current facts. Structure changes
slowly (a franchise league, a region, a tournament tier); facts change weekly
(who is on which roster, who won last night, who is favourite).

**Nothing in this file is a substitute for looking it up.** A news bot that
answers "who plays for LEV" from a static file will be wrong within a month.
Use this to understand *what kind of thing* you are reading, then fetch the
current answer from `SOURCES.md`.

Anything genuinely volatile is marked ⚠️.

---

## Competitive structure

VALORANT's top tier is **franchised** — partner teams hold long-term league
slots rather than qualifying each season. This is why "relegation" is not a
concept, and why roster moves matter more than results for a struggling org.

### The four international leagues

| League | Region | Notes |
|---|---|---|
| **VCT Americas** | North + South America | NA and BR/LATAM merged into one league |
| **VCT EMEA** | Europe, Middle East, Africa | |
| **VCT Pacific** | Asia-Pacific incl. Korea, Japan, SEA, Oceania, South Asia | |
| **VCT China** | China | Newest league; separate ecosystem, less crossover coverage |

These map exactly onto Riot's photo accounts (see `SOURCES.md`) and onto the
`region` field in `data/teams.json`.

### Tournament tiers, highest first

1. **Champions** — the world championship, end of season. The title everyone
   is playing for.
2. **Masters** — mid-season international events. Multiple per year.
3. **League play (Stage 1 / Stage 2)** — regional regular season, feeding
   international slots.
4. **Kickoff** — season-opening regional tournament.
5. **Challengers** — tier two, the promotion pathway (via Ascension).
6. **Game Changers** — the competitive circuit for women and marginalised
   genders. ⚠️ **No Riot Flickr account exists for GC** — you cannot source
   official photography for it.

### Vocabulary that signals tier

"Champs", "Masters", "Kickoff", "Stage", "Split", "Playoffs", "Groups",
"Bracket", "Seed", "Ascension". The desk's on-topic filter keys off these —
see `ON_TOPIC` in `worker/substance.py` for the full working list.

---

## Roles, because they shape what a quote means

| Role | What they do |
|---|---|
| **Duelist** | Entry fragger, creates space. Jett, Raze, Neon, Yoru, Phoenix, Iso, Reyna, Waylay |
| **Controller** | Smokes, map control. Omen, Brimstone, Viper, Astra, Harbor, Clove |
| **Initiator** | Information, setup. Sova, Breach, Skye, KAY/O, Fade, Gekko, Tejo |
| **Sentinel** | Anchors, holds sites. Killjoy, Cypher, Sage, Chamber, Deadlock, Vyse |
| **IGL** | In-game leader — calls strategy. Not an agent role; a job. |
| **Coach** | Prep, drafting, mid-series adjustments. |

**Why this matters for a news bot:** "IGL leaves team" is a much bigger story
than "player leaves team", because the IGL carries the system. Ex-IGLs are also
the best analysts — which is why the quote desk's highest-value streamers
(FNS, ShahZaM, mixwell) are all former IGLs.

⚠️ **Agent names collide with player handles.** Neon and skye are both agents
and real players. See `data/name_pitfalls.json` — getting this wrong attaches
the wrong photo and inverts the meaning of a sentence.

---

## Where news actually comes from

Ranked by how often it produces a real story:

1. **Roster moves** — signings, benchings, departures, coach changes. The
   densest source. Off-season is the busy period.
2. **Match results** — high volume, low shelf life. Stale within hours.
3. **Player statements** — retirement, breaks, criticism of teammates or orgs.
4. **Riot announcements** — format changes, agent releases, balance patches,
   franchise decisions.
5. **Analyst takes** — what the quote desk harvests. Highest shelf life, lowest
   verifiability, needs the most care with attribution.

### Seasonal rhythm ⚠️

Broadly: Kickoff early in the year → Stage 1 → Masters → Stage 2 → Masters →
Champions late in the year → **off-season roster churn**. Exact dates change
every season; check `valorantesports.com`.

The off-season is when a news bot earns its keep. It is also when unverified
transfer rumours peak — the period requiring the most discipline.

---

## Practical scheduling knowledge

**Streamers go live on PT evenings.** For a UK-based operator this means
material lands overnight and is ready in the morning. Build for unattended
overnight operation.

**Watch parties** are the richest source of analyst commentary — and the most
dangerous for attribution, because the official broadcast is playing through
the same microphone. See `EDITORIAL_RULES.md` §2.

**Not everything is in English.** Brazilian (Portuguese) and Spanish-language
streams are a large, under-covered part of the ecosystem. If you transcribe,
an English-only model will not fail loudly on them — it half-translates and
degenerates into repeated tokens, producing a *silent* zero-output failure.
Use multilingual weights per streamer.

---

## What this file deliberately does not contain

- Current rosters, standings, or results
- Who is favourite for anything
- Prize pools, viewership figures, contract values
- Anything that was true when this was written and will not be true later

If you want those in the bot, fetch them at runtime from a Tier-1 or Tier-2
source and cite the fetch. Do not bake them into a knowledge file — a
confidently-stated stale fact is worse than no fact, because nothing in the
system will ever contradict it.
