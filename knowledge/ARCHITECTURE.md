# How to add a news bot without touching the quote desk

You asked to keep this in the same project. That is the right call — the two
share a roster, a set of editorial rules, and a definition of "on topic."
Maintaining two copies of the flag rules is how they drift apart, and the one
you touch less becomes the wrong one.

But the desk is a **working production system**: 710 tests, an unattended
watcher under launchd, and a lot of hard-won correctness. The news bot must not
be able to break it.

## Recommended shape

```
valorant-quote-desk/
├── worker/           # the quote desk. UNCHANGED.
├── knowledge/        # this directory — data + reference, no code
│   ├── data/         # generated from worker's roster; regenerable
│   └── reference/    # the prose that was paid for in mistakes
└── news/             # the new bot. imports FROM worker, never INTO it.
```

**One rule makes this safe:**

> `news/` may import from `worker/`. `worker/` must never import from `news/`.

That single direction means no change in the news bot can affect a nightly
run. It is worth enforcing with a test (see below).

## Why not a shared package

The obvious move is to extract `worker/editorial.py`, `substance.py`,
`image_roster.py` into a `common/` package both import. **Don't do this yet.**

The desk's modules are coupled to its own assumptions in ways that only show up
under refactor, and you would be rewriting the imports of a system that is
currently working unattended. The cost is real and the benefit is theoretical
until the news bot actually exists.

Start by importing `worker.*` directly from `news/`. If, after the bot works,
you find yourself wanting to *change* a shared module for the bot's sake — that
is the signal to extract. Not before.

## What the news bot should reuse as-is

| From the desk | Why |
|---|---|
| `editorial.find_person(handle)` → `Person` | Flag rules, accent folding, verified-only gate. Use `.flag_for_card()`. Never reimplement. |
| `editorial.team_flag(name)` → `str` | Org flag, `""` when unverified |
| `editorial.TEAM_MANGLINGS` + `repair_team_names(text, transcript)` | 31 repairs for **quote bodies**, with ambiguity handling |
| `substance.MANGLED_NAMES` + `repair_names(text)` | 8 repairs for **your own prose** — a different table on purpose |
| `card_polish.fix_team_casing(text)` → `(text, changes)` | LEV not Lev, PRX not Paper Rex |
| `substance.ON_TOPIC` | A working definition of "about VALORANT" |
| `substance.SUPERLATIVE_CLAIM` | The verify-this-claim detector |
| `safety.py` blocklists | Slurs, accusations, private info, minors |
| `image_roster.load_merged()` → **`(roster, stars)` tuple** | Riot Flickr photography. Note it returns two dicts, not one. |
| `budget.py` | Per-day spend cap |

Verified working — see `knowledge/test_knowledge.py`, which pins these exact
call shapes so a desk refactor cannot silently break the bot.

That is most of an editorial layer already built and corrected.

## What the news bot needs that does not exist

- **Source ingestion** — the desk reads audio; a news bot reads feeds, APIs
  and timelines. Entirely new.
- **Deduplication across sources** — the same signing reported by five
  accounts is one story. The desk's `fingerprint()` in `collect_batches.py` is
  a starting point but is built for quotes.
- **Claim verification** — "is this actually confirmed?" The desk holds
  superlatives for review; a news bot needs a stronger notion of confirmed vs
  reported vs rumoured.
- **Story-level state** — a developing story updates. Quotes never do.

## Suggested build order

1. **Read-only reporting first.** Ingest sources, produce a ranked digest of
   candidate stories to a review deck. Post nothing. This is how the quote
   desk was built and it is why its failures were caught cheaply.
2. **Add the editorial layer** — reuse the modules above so names, flags and
   casing are right from day one rather than retrofitted.
3. **Add verification tiers** — mark each candidate confirmed / reported /
   rumoured, with the source. Refuse to compose anything not at least
   *reported*, and attribute *reported* explicitly.
4. **Human approval last.** Same as the desk: compose the draft, a person
   presses post. Automate the approach to the button, never the button.

## The trap specific to news

The quote desk publishes **what someone said**, which is verifiable from audio.
A news bot publishes **what is true**, which is a much stronger claim.

Being fast and wrong is worse than being slow and right, because a correction
never reaches everyone who saw the original. The desk's habit of *holding for
review rather than dropping* matters even more here: a held story can still be
published in ten minutes; a wrong one cannot be unpublished.

## Enforcing the boundary

```python
# news/test_boundary.py
def test_the_desk_never_imports_the_news_bot():
    """One direction only: news -> worker. A cycle would let a change in
    the bot break the unattended nightly run."""
    for path in Path("worker").glob("*.py"):
        assert "import news" not in path.read_text()
        assert "from news" not in path.read_text()
```

Cheap, and it is the only structural guarantee that matters here.
