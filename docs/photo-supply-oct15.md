# The deck is running out of faces — 15 October 2026

Three notes on one deck of 12 cards (Subroza 4, johnqt 5, Zellsis 3):

- "no photo of Subroza found on any account" / "1 photo(s) of Subroza from Liquipedia, taken from
  their own page" / "second image is a VCT stage photo, not Subroza"
- "johnqt: 0 unused speaker shoot(s) left"
- "Zellsis: 0 unused speaker shoot(s) left"

Every number below was measured on 15 October 2026 against the live Flickr API, the live Liquipedia
API, the production rotation ledger in GCS, and the three batch files the deck was built from. No
code was changed. `./.venv/bin/python -m pytest worker/ -x -q` passes: 1988 passed, 10 skipped.

**Headline: johnqt and Zellsis have not run out of photographs. The search window has.** Riot's
library holds 632 photos of johnqt and 1,023 of Zellsis. The finder looks at 76 and 109 of them,
because `POOL_PER_SEARCH = 40` asks for one page of 40 per account and never turns the page.
Subroza is the only real shortage: his supply is one photograph, full stop.

---

## 1. How the rotation works today, and where the ledger lives

### The code path

`worker/hermes_images/finder.py` `for_quote()` does the following for a speaker:

1. `_candidates_for_person()` searches Flickr. `accounts_for()` picks the accounts — the player's
   region then global, so **two accounts**, not four. `queries_for()` gives the handle and the real
   name, so **two queries**. Each search asks for `POOL_PER_SEARCH = 40` photos, **page 1 only**.
   Every hit must pass `caption_names()` (Riot's own caption or tags name this person), then
   `caption_role_conflicts()` and `caption_team_conflicts()`. `is_solo()` splits the survivors into
   solo and group.
2. `modern_first()` orders them: newest 30-day bucket first, solo before group inside a bucket.
3. `self.rotation.reserve(pool, handle, want)` chooses and stamps in one `flock`.
4. If the pool is short, `_liquipedia_images()` tries the person's own Liquipedia page.
5. If still short, `_stage_image()` fills the last slot with an arena photo.
6. The warning fires when `rotation.unused_group_count(pool, handle) <= IMAGES_PER_CARD` (2), once
   per speaker per run.

### The ledger

`worker/hermes_images/rotation.py`. A JSON file, read-modify-written under `flock`, path from
`$VQD_PHOTO_ROTATION`, falling back to `<workdir>/used.json`.

- **Production:** `gs://polymarketval-quote-state/vqd-data/photo-rotation.json` — 163 KB,
  **108 subjects** (84 people, 24 `team:` keys).
- **This laptop:** `/Users/georgegeddes/vqd-images/used.json`, last written 17 September. Stale;
  the cloud file is the live one.
- Rebuildable from the saved decks by `seed_from_decks()` reading `images[].subject` and
  `images[].photoId`.

Shape is `{subject: {token: iso-stamp}}` with three kinds of token: a bare Flickr photo id, a
`liquipedia:<file>` id, and a `shoot:day:YYYY-MM-DD` group token.

`photo_shoot_key()` in finder.py defines a shoot as **the UTC calendar day the photo was taken**
(`datetaken`, falling back to `dateupload`). Worth knowing: `cardphoto.py` defines a shoot
differently, as the caption's "during ..." clause, because Flickr's `datetaken` splits one Features
Day across two dates. Hand-made cards and the pipeline therefore do not agree on what a shoot is.

Ordering inside `_order_with_used()`: never-used shoots first, keeping `modern_first` order, so the
newest unused shoot leads. Then used shoots outside a 12-hour cooldown, newest-first. Then used
shoots inside the cooldown, least-recently-used first.

Two paths bypass the ledger entirely: `_liquipedia_images()` never calls `reserve` or `remember`,
and neither does `_stage_image()`.

### The counts, for the three speakers

What the finder actually sees today, reproduced by calling `_candidates_for_person()` with the real
roster and the real key:

| subject | frames in the pool | solo / group | distinct shoots | unused shoots |
| --- | --- | --- | --- | --- |
| Subroza | 0 | 0 / 0 | 0 | 0 |
| johnqt | 76 | 48 / 28 | 12 | **0** |
| Zellsis | 109 | 51 / 58 | 20 | **0** |

The two zeroes reproduce the deck's warnings exactly.

What the ledger holds for them:

| subject | photo ids | shoot tokens | all stamped within |
| --- | --- | --- | --- |
| Subroza | 1 (`liquipedia:TSM_Subroza.jpg`, 24 Sep) | 0 | — |
| johnqt | 66 | 12 | **0.3 days — all twelve were stamped by this morning's 05:23 run** |
| Zellsis | 110 | 20 | 6 today, 14 within 7 days |

johnqt's entire shoot pool turned over in a single deck. That is the shape of the problem: 12
shoots against 5 cards needing 10 image slots.

And what Riot's library actually holds, paginated to the end of the same two searches:

| subject | Flickr's own total | caption-verified | solo | distinct shoots | never reserved |
| --- | --- | --- | --- | --- | --- |
| johnqt | 265 global + 367 americas = **632** | 618 | 331 | **90** | **78** |
| Zellsis | 421 global + 602 americas = **1,023** | 610 | 275 | **103** | **83** |
| Subroza | 0 + 0 + 0 + 0 | 0 | 0 | 0 | — |

The finder sees 12 of johnqt's 90 shoots and 20 of Zellsis's 103.

---

## 2. Why Subroza has none

He is a streamer, not a current player. The question is whether Riot photograph him at all. They do
not, and it is not because he is a creator.

**Flickr, all four Riot accounts, full-text search** (text matches title, description and tags):

| query | global | americas | emea | pacific |
| --- | --- | --- | --- | --- |
| `Subroza` | 0 | 0 | 0 | 0 |
| `SUBROZA` | 0 | 0 | 0 | 0 |
| `Yassine Taoufik` | 0 | 0 | 0 | 0 |
| `Yassine` | 0 | 0 | 0 | 0 |
| `subroza TSM` | 0 | 0 | 0 | 0 |

Tag-only search `tags=subroza`: 0 on all four. `search_failures` was 0 for the whole run, so this is
absence, not the 17 September refusal burst that made johnqt look photoless.

**It is not a category exclusion.** Riot photograph co-streamers and creators heavily:

| query | global | americas |
| --- | --- | --- |
| `co-streamer` | 95 | 100 |
| `costreamer` | 336 | 87 |
| `creator` | 36 | 3 |
| `Features Day` | 7,965 | 0 |

So the library has room for a Subroza; it just has not got one. He has not been shot at a VCT event
Riot credited him in. The note already sitting in `worker/hermes_images/assets/roster.json` says the
same thing after a check on 17 September; this re-check on 15 October agrees.

**Liquipedia is also exhausted, not merely thin.** His VALORANT page infobox, read live:

```
page=Subroza  ids=[Subroza]  name=Yassine Taoufik  countries=[Canada, Morocco]
files=[TSM_Subroza.jpg]  twitch=Subroza
```

One file, no `imagedark`. Downloaded and run through the real rails: 1732 x 2597, exactly one face,
386 x 534 px, sharp, not crowded, not faceless. A good photograph — of his TSM era, years old.

A `File:` namespace search on Liquipedia Commons for "Subroza" returns exactly three results:

- `File:TSM Subroza.jpg` — the one in use
- `File:Subroza at DreamHack Atlanta 2018.jpg` — CS:GO, pre-VALORANT
- `File:Subroza at BLAST Pro Series Copenhagen 2019.jpg` — CS:GO, pre-VALORANT

The last two are the exact frames George caught on 20 September ("why are you taking them from when
he played cs?") and that `photo_is_valorant_era()` now bans by filename. There is no hidden supply
behind the infobox: the wiki holds three files and two of them are correctly banned.

**So Subroza's verified supply is one photograph, against four cards needing eight image slots.**

**And the second slot repeats too.** `_stage_image()` walks `arena crowd`, `main stage`, `arena`
across the accounts and returns the **first** frame that qualifies. It does not take a rotation key,
does not reserve and does not remember. Measured: 129 raw hits, **66 frames qualify as "the room"**,
and the code uses one of them — `54450025021`, "2025 VCT Americas Stage 1 Week 4 - Day 3". So all
four Subroza cards on this deck carry the same arena photo, and so has every Subroza card since the
fallback shipped. Most of the other 65 are NA Game Changers frames, a different competition from the
ranked-ladder quotes on the cards.

---

## 3. The options, with costs and what each breaks

### (a) Turn the page — `POOL_PER_SEARCH = 40` to `100`

The finder already makes four HTTP calls per speaker (2 accounts x 2 queries). Asking each of those
four calls for 100 photos instead of 40 costs **no extra calls**:

| per_page | HTTP calls | johnqt shoots / unused | Zellsis shoots / unused | JSON, johnqt / Zellsis |
| --- | --- | --- | --- | --- |
| **40 (today)** | 4 | 12 / **0** | 20 / **0** | 0.11 / 0.22 MB |
| **100** | 4 | 35 / **23** | 43 / **23** | 0.27 / 0.56 MB |
| 250 | 4 | 70 / 58 | 78 / 58 | 0.70 / 1.22 MB |
| 500 | 4 | 90 / 78 | 102 / 82 | 0.88 / 1.81 MB |

**Never-reserved 2026 shoots: johnqt 7, Zellsis 8 — and every one of them is already in reach at
per_page=100.** Going past 100 only adds 2024 and 2025 material. 100 is the whole modern supply.

Those 15 shoots are not theoretical. I downloaded one solo frame from each and put it through
`faces.detect`, `crowded`, `faceless` and `crop_to_card`: **6 of 6 usable for johnqt, 8 of 8 for
Zellsis.** Nothing was rejected.

The worry with a bigger pool is that never-used 2024 frames would push 2026 frames off the card.
They do not, because `fresh_groups` keeps `modern_first` order. Here is what the rotation would
actually hand this deck, both ways:

**Zellsis, 6 image slots:**

| | frames already used | pre-2026 shoots | GROUP frames | captions that do not say Cloud9 |
| --- | --- | --- | --- | --- |
| per_page=40 | **6 of 6** | 4 of 6 | **5 of 6** | **4 of 6** |
| per_page=100 | 0 of 6 | 0 of 6 | 0 of 6 | 0 of 6 |

Read that line again. At the current setting, four of the six Zellsis images on this deck show him
in a **Sentinels** jersey — "Zellsis (L) and bang of Sentinels react onstage at VALORANT Champions
Paris", "Jordan Zellsis Montemurro (L) and johnqt of Sentinels hug" from Seoul 2024 — while the
card calls him Cloud9. Five of six are group frames. At per_page=100 all six are solo Cloud9 2026
portraits, none previously used.

**johnqt, 10 image slots:**

| | frames already used | pre-2026 shoots | GROUP frames |
| --- | --- | --- | --- |
| per_page=40 | **8 of 10** | 6 of 10 | 2 of 10 |
| per_page=100 | 0 of 10 | 3 of 10 (all 2025-08, still Sentinels) | 1 of 10 |

The bigger page makes the deck newer, more solo and correctly kitted. It is not a trade.

It generalises beyond these three:

| speaker | shoots at 40 / unused | shoots at 100 / unused |
| --- | --- | --- |
| Sideshow | 68 / 1 | 143 / 73 |
| s0m | 22 / 0 | 45 / 23 |
| FNS | 27 / 0 | 49 / 22 |

**What it costs:** response size roughly triples, from 0.11 MB to 0.27 MB for johnqt and 0.22 MB to
0.56 MB for Zellsis. The same nightly job downloads VOD audio measured in gigabytes, so this is
noise.

**What it could break, and must be checked before shipping:**

1. `flickr.py` already documents that Flickr's `per_page` is quirky: "Asking the pacific account for
   T1 with per_page=40 returns zero photos every time, while the identical search at 20, 30 or 60
   returns a full page" — which cost 20 T1 cards on the 28 September deck, and is why `SMALL_PAGE`
   exists. Changing the page size changes which searches fall into that hole. This needs a sweep
   across the whole roster comparing per-speaker result counts at 40 and at 100, not a guess.
2. A deeper pool surfaces more **tag-only** matches, which is where wrong-person risk lives. One of
   johnqt's ten picks at per_page=100 (`55292020810`) is captioned "Sentinels JonahP and cortezia
   with Riv" and matched on a tag, not the caption. `is_solo` and `faces.crowded` still stand between
   that and a card, but the tag-match rate in the deeper pool should be measured.
3. It does nothing at all for Subroza.

**Cards fixed on this deck: 8 of 12** (johnqt 5, Zellsis 3).

### (b) A frame from the streamer's own VOD

The attraction is real: the quote came from that VOD, so a frame of the person saying those words is
the most honest image the desk could possibly ship. George's rule bans a plain graphic and another
game's era; a stream screenshot breaks neither. It is a photograph of the right person, at the right
moment, in the right game.

It still fails, on resolution and on the rails.

**The download is not the problem.** `audio.py` fetches `-f bestaudio/best`, so the desk downloads
the audio track only; a frame needs a separate video fetch. Measured on Subroza's VOD 2900689388:
`yt-dlp -f 1080p60 --download-sections "*14666-14670"` returned **8.5 MB in 6.6 seconds** for four
seconds of video. Twelve cards is about 100 MB and 80 seconds. Affordable.

**The resolution is the problem.** The facecam box is about **492 x 278 px** inside the 1920 x 1080
frame. YuNet measures Subroza's face at **72 to 77 px wide** across eight sampled frames, and
johnqt's at 78 px in his own VOD. The card is 1714 x 2400, so the facecam needs an **8.6x upscale**;
even X's tapped render at ~1200 px needs 4.3x.

**The rails are worse than the resolution.** VALORANT draws agent portraits in the kill banner and
the combat report, and YuNet calls them faces. Across the eight frames it found **7 to 8 "faces" per
frame**. `faces.subject()` chose a 44-45 px agent portrait of **Fade** — sharpness ~970, because UI
art is perfectly sharp — over Subroza at 73 px and sharpness ~295, on **6 of the 8 frames**:
`MAIN_SIZE = 0.6` lets 44/73 = 0.60 through, and the tie breaks on sharpness. The other 2 of 8 were
rejected as `crowded`. **Zero of eight frames put the card on the speaker.** A card built this way
ships a picture of an agent labelled "Subroza".

On top of that the frame carries burned-in overlay — "DAILY SUBS: 17" and a sponsor bar reading
"KEYBOARD: EV63 / 10% Code: Subroza" — and the webcam box border; and it is mid-speech, mouth open
and eyes closed, which is exactly what the closed-mouth rule bans.

To make this work you need a facecam locator, a crop that refuses everything outside it, an overlay
detector, a neutral-face scorer over every second of the span, and an upscaler. That is a new
subsystem, and at the end of it the source is still 278 px on a 2400 px card.

**Verdict: do not build it.** Revisit only if the card ever gets a small-portrait layout where a
278 px source is honest at native size.

### (c) Liquipedia

Already in the pipeline, already exhausted for Subroza: three files on the wiki, one usable, two
correctly banned as CS:GO era (see section 2). For johnqt and Zellsis it is irrelevant — Flickr has
hundreds each. **Cards fixed: 0.**

### (d) Relax "never repeat a shoot" to "never within N days"

This is already what the code does, and the rule is not the constraint.

`REUSE_COOLDOWN_SECONDS = 12 * 3600`. Once every shoot has been used the pool wraps: outside the
cooldown the newest shoot leads, inside it the least-recently-used leads. So the effective rule
today is "not within half a day", and the deck does repeat.

Raising N makes it strictly worse. Measured on the ledger: **all 12** of johnqt's shoots carry
today's 05:23 stamp, and **all 20** of Zellsis's were used within 7 days. At N = 30 days, zero
johnqt shoots and zero Zellsis shoots would be eligible and the cards would have no photo at all.

Lowering N is just licensing the repeat George is complaining about.

**Cards fixed: 0.** Worth saying plainly so it is not proposed again: the pool is the constraint,
not the cooldown.

### (e) A card that does not need a face

The repo already has one — `_stage_image`, whose docstring puts it well: "no face, no name, nothing
to get wrong". It is honest by construction and it is what shipped in Subroza's second slot.

For Subroza it is the only option left, so it should stop being a degraded fallback and start being
a design. Two concrete defects, both in `_stage_image`:

1. **It never rotates.** 66 frames qualify; it returns the first one every time. Four identical
   arena photos on one deck.
2. **It ignores the event.** The first qualifying frame is a 2025 VCT Americas crowd shot and most
   of the rest are NA Game Changers. A Subroza quote about his ranked ladder is not about either.

Fixing both means giving it a rotation key (`VCT stage` already exists as `STAGE_SUBJECT`) and
preferring a recent frame. That is a change inside one method, not a new subsystem.

**Cards fixed on this deck: 4** — Subroza's — in the sense that the four would stop carrying the
same picture. It does not give him a face, because nothing can.

---

## 4. Recommendation

### The one number that decides it: `POOL_PER_SEARCH = 40`

That constant, in `worker/hermes_images/finder.py`, is the whole johnqt and Zellsis story. It turns
a library of 632 photos into a pool of 12 shoots, and a library of 1,023 into a pool of 20. Raise it
to 100 and the same four HTTP calls return 35 and 43 shoots, of which **23 and 23 have never been
used**, including **every** never-used 2026 shoot — 7 for johnqt, 8 for Zellsis. All 15 of those
were downloaded and passed the face rails and the crop.

**Raise `POOL_PER_SEARCH` to 100. It fixes 8 of the 12 cards on this deck, costs zero extra HTTP
calls and about 0.3 MB of JSON per speaker, and makes the deck newer rather than older.**

It does not fix Subroza, and nothing will: his supply is one photograph and the only honest second
image is the room. **Rotate `_stage_image` through the ledger** so his four cards stop carrying the
same arena frame — 66 qualify, the code uses one.

**Do not build the VOD frame grab.** It is cheap to download and impossible to crop: the facecam
face is 73 px wide where the card needs 2400, and the existing rails centred on a VALORANT agent
portrait instead of the speaker on 6 of 8 sampled frames.

### Order of work, each with the check it needs

1. **`POOL_PER_SEARCH` 40 to 100.** Before shipping, sweep the whole roster comparing per-speaker
   result counts at 40 and 100, because `flickr.py` already documents that Flickr returns zero for
   some account/query pairs at one page size and a full page at another. Add a test that a speaker
   whose library holds 90 shoots does not report 0 unused.
2. **Rotate the stage fallback** under the `VCT stage` key, newest first. Add a test that two cards
   for the same speaker in one run never get the same stage photo id.
3. **Measure the tag-only match rate** in the deeper pool before trusting it. The caption path names
   the person; the tag path does not, and that is where the wrong-person risk lives.

### What is left unsolved, honestly

Subroza will not have a face until Riot photograph him or someone licenses a portrait from
elsewhere. Every option above is a way of making four faceless cards look deliberate instead of
broken. If George wants Subroza cards with Subroza on them, that is a sourcing decision outside this
pipeline, not a code change.

---

## Appendix: how to reproduce

The working scripts are in the scratchpad at
`/private/tmp/claude-501/-Users-georgegeddes/b5c35249-eb18-4865-ac1d-80b1171b1756/scratchpad/photosupply/`
(`measure.py` through `measure9.py`). They import the repo's own modules, take the Flickr key from
Secret Manager through `cardphoto.api_key()`, and point `VQD_PHOTO_ROTATION` at a **downloaded
copy** of the production ledger. Only `Rotation.order` and `Rotation.unused_group_count` are called,
both read-only, so nothing in production was reserved or stamped.

Sources used:

- `gs://polymarketval-quote-state/vqd-data/photo-rotation.json` — the live ledger
- `gs://polymarketval-quote-state/vqd-data/liquipedia/lp-subroza.json` — the cached Liquipedia answer
- `gs://polymarketval-quote-state/work/c-{subroza-2900689388,johnqtcs-2900291990,zellsis-2901016504}.json`
  — the batches behind this deck, confirming 4 / 5 / 4 quotes (one Zellsis quote, "Riot mishandling
  franchising", did not reach the pasted deck)
