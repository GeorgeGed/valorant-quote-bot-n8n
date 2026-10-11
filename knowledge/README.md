# VALORANT knowledge base

Everything the quote desk learned about VALORANT esports, extracted so a second
bot can be built on it without relearning it the expensive way.

**Nothing here is imported by `worker/`.** The desk does not depend on this
directory, which is what makes it safe to rewrite freely. Enforced by
`test_knowledge.py`.

```
knowledge/
├── ARCHITECTURE.md              how to add the news bot without breaking the desk
├── data/
│   ├── teams.json               48 orgs: flags, regions, aliases, provenance
│   └── name_pitfalls.json       every naming trap that cost a correction
├── reference/
│   ├── SOURCES.md               what each source can and cannot tell you
│   ├── EDITORIAL_RULES.md       the rules, and the failures that produced them
│   └── ECOSYSTEM.md             structural primer (leagues, tiers, roles)
└── test_knowledge.py            18 tests keeping the docs honest
```

## Read in this order

1. **`reference/EDITORIAL_RULES.md`** — the highest-value file. Ten rules, each
   with the incident that produced it. This is what was actually paid for.
2. **`reference/SOURCES.md`** — provenance. A news bot lives or dies here.
3. **`ARCHITECTURE.md`** — where the news bot goes and what it should reuse.
4. **`reference/ECOSYSTEM.md`** — background, if you need the structure.
5. **`data/*.json`** — load at runtime; don't retype it.

## What is verified vs what is background

**Verified** — generated from the desk's own corrected roster, and tested
against it:
- 48 teams with flags, regions and aliases
- 7 teams explicitly marked as carrying the 🇪🇺 **region placeholder**, which is
  not a nationality
- 31 team-name transcription repairs, 3 requiring corroboration
- The agent/player name collisions (Neon, skye)

**Background, believe with care** — `ECOSYSTEM.md` describes structure, not
current facts. Rosters, standings and favourites change weekly and are
deliberately absent. Fetch those at runtime.

## Regenerating the data

`data/*.json` is derived from `worker/`'s roster. When the roster changes:

```bash
python -m pytest knowledge/ -q      # test_teams_data_matches_the_live_roster fails
```

That test exists so stale data announces itself rather than quietly being wrong.

## The one-line version

> Be slow and right. A correction never reaches everyone who saw the original.

Every rule in `EDITORIAL_RULES.md` is a specific case of that.
