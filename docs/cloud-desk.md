# Cloud desk (21 Dec 2026)

George, 21 Dec 2026: the Quote Desk "must run regardless" of his Mac. On 20 Dec the Mac ran flat
(Low Power Sleep at 1%, 22:50) and the 21 Dec desk waited until 13:16, when it woke.

## Shape

1. A Cloud Run job, `quote-desk-build`, builds the desk in the cloud from the public latest deck
   (https://storage.googleapis.com/polymarketval-decks/latest.json), with the board's state kept in
   GCS. It runs the same code the Mac runs (board/refresh.py, board/build_desk.py).
2. desk-links (the "Quote Desk Links" claude.ai connector) serves the newest build through three
   read-only MCP tools.
3. The Quote Desk page asks desk-links for the newest build when George opens it and swaps it in when
   it is newer than the cards the page was published with. A swapped-in build's photos come through
   the connector.

The Mac's morning task keeps publishing the page when the Mac happens to be awake (it adds the name
repairs and the VOD time check). Nothing depends on it any more.

## GCS contract

Bucket `polymarketval-quote-state`, prefix `desk/`:

- `desk/state/`: the board home between runs. It holds everything refresh.py and morning.py keep
  in ~/quote-board except deck.html, pub/ and transcripts/, which are big and rebuilt every run.
  It is seeded once from the Mac.
- `desk/builds/<build_id>/`: one finished build.
  - `build.json`: the same object as live.json.
  - `cards-<i>.json` for i in 0..parts-1: a JSON array of the desk-data.json rows, in order, sliced
    so that each file is at most 3,000,000 bytes. The job slices at 1,500,000 (QUOTE_DESK_PART_BYTES),
    because claude.ai refuses connector answers over an unpublished size.
  - `img/<name>`: this build's photo packs, the files desk-data rows point at as `images[].path`
    (`img/<name>`).
  - `quote-desk.html`: the page build_desk.py made for this build, kept for a manual publish.
- `desk/live.json`: the current build. It is written LAST, only after every file of its build is
  in place.

build.json and live.json:

```json
{
  "build_id": "20261222-071503",
  "date": "2026-12-22",
  "deck_date": "Monday 22 December 2026",
  "fingerprint": "<latest.json fingerprint>",
  "built_at": "<latest.json built_at>",
  "made_at": "2026-12-22T07:15:03Z",
  "kind": "morning",
  "since": null,
  "new": [],
  "cards": 251,
  "youtube": 10,
  "parts": 5,
  "packs": [{"name": "p1222-00.jpg", "bytes": 4012345}]
}
```

- `build_id` matches `^\d{8}-\d{6}$`: the deck date (YYYYMMDD), a dash, then made_at's UTC time
  (HHMMSS).
- `kind` is "morning" or "topup". A top-up also sets `since` ("HH:MM") and `new` (the new cards' n).
- The job deletes builds older than 3 days. It never deletes the build live.json names.

## Connector tools

desk-links, all with read_only_hint=True:

- `desk_build()` returns the live.json object, or `{"build_id": null}` when there is none.
- `desk_part(build_id: str, part: int)` returns `{"build_id", "part", "cards": [...]}`. It is a tool
  error when the build or the part does not exist.
- `desk_photo(build_id: str, name: str, offset: int, bytes: int)` returns
  `{"build_id", "name", "offset", "bytes", "data": "<standard base64>"}`. `name` is a pack file
  name as pack_photos writes it. `bytes` is 1 to 2,000,000, and offset+bytes stays within the pack.

Inputs are validated strictly. A path is never taken from the caller.

## The page

- build_desk.py embeds the build it was made from as `const BUILD = {build_id, date, fingerprint,
  built_at, made_at}`. A Mac build has no build.json, so it takes date, fingerprint and built_at from
  latest.json and leaves build_id and made_at null.
- On load, and when the tab comes back after 5 or more minutes away, the page calls `desk_build()`.
  It swaps in the cloud build in either case:
  - when cloud.date > BUILD.date;
  - when the dates match, cloud.fingerprint != BUILD.fingerprint, and cloud.built_at (the deck's own
    build time, which a top-up renews) is after BUILD.built_at. That is a top-up.

  The same deck rebuilt in the cloud never replaces the Mac's page, which can carry name repairs. A
  Mac-published top-up is never swapped back to an older cloud build. made_at is only shown.
- Parts are fetched with callTool, at most 3 at a time. Any failure keeps the embedded cards.
- A swapped-in build's photos come from desk_photo slices (`images[].path` gives the name, plus
  offset and bytes). The embedded build keeps fetching its own files.
- Used marks are keyed by card key (db `used/<key>`), so they survive the swap.
- What the page says (one quiet line under the tallies):
  - "Updated from the cloud · HH:MM" after a swap.
  - A reconnect line on needs_reauth / server_not_connected.
  - On not_in_manifest / approval_required: "Allow Quote Desk Links for this page to load the newest
    cards", with a "Load newest cards" button that makes one desk_build call per click.
  - When a newer build was found but did not load: "The newest cards (<date> · <HH:MM>) could not
    load: <code>. Showing <BUILD.date>." Here <code> is the error code, "incomplete" or "bad_cards".

## The Mac adopts its page

When the Mac publishes (morning stamp, morning names), `cloud_desk.py adopt` makes the Mac's page
the live cloud build. It also copies the Mac's state into desk/state/. The next cloud top-up then
starts from the Mac's repaired rows, instead of rebuilding the deck without George's name repairs.

The Mac fetches before it builds. `morning prep` first runs `cloud_desk.py pull`: the kept cards in
desk/state/carry/ that the Mac lacks come down with their photos (best effort, 90 seconds at most).
Evening top-ups are built only in the cloud, so without this the Mac's morning page dropped them, and
its adopt then dropped them from the cloud too (23 Dec: 21 cards to 9; 25 Dec: 7 to 6; 26 Dec: 10 to 8).
Adopt itself keeps a live card the Mac does not have (`state.kept` in its line).

A week of photos is about 12 packs of 4MB, which took too long for one try over the home uplink on
26 Dec. Each file now has 300 seconds, a round that fails sends only the missing packs again (three
rounds), and an adopt that was cut short leaves its packs for the next one to copy.

## Quotes George has not used yet

George, 26 Dec 2026: "what happened to the rest of the quotes being added like they usually are as an
option?" A deck never deals a card twice, and the desk used to carry only YouTube and X cards, so an
unused Twitch quote was gone the next morning. A quiet night then left 8 cards.

- refresh.py keeps the best cards of each deck in carry/ (`keep_best`: KEEP_PER_DECK 25, at most
  KEEP_PER_SPEAKER 10 for one streamer, never a voice-held or voice-doubt card), every YouTube and X
  card (`keep_youtube`) and the evening's top-up cards (`keep_topup`).
- `with_carry` shows them for KEEP_DAYS (7, env QUOTE_BOARD_KEEP_DAYS) from the deck they were in, the
  newest deck first and the best first, up to KEEP_SHOWN (80). A quote that only holds for "hours" or
  "days" goes after 1 or 2 mornings (SHELF_MORNINGS). A card whose stream was deleted goes at once.
- The page puts them under "Earlier days" and hides the ones marked used, on every deck. When a deck
  brings fewer than QUIET (25) new cards the group stands open; one George shuts stays shut that day.
- Names the transcriber got wrong ("L0ud", "Teho") are repaired on every card, kept ones included
  (refresh.repair_names, worker/editorial.py).
