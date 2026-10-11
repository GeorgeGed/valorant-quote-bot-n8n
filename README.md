# Valorant Quote Desk

A private nightly editorial system. It watches a list of Twitch streamers,
finds their new **public** archive VODs, transcribes them with word-level
timestamps, proposes strong Valorant quotes, **verifies every quote against the
real transcript**, drafts an X post in your house style, and puts the result in
a private review queue.

Nothing is ever posted to X automatically. A human approves every post.

---

## The one idea that matters

A language model proposes candidates. It has **no authority** over the final
wording or the timestamp.

```
model proposal ──► deterministic matcher ──► accepted or destroyed
                   (difflib over real transcript word tokens)
```

- `startSeconds` / `endSeconds` come from the **first and last matched word**.
- `verbatimQuote` is rebuilt from **the transcript's own words**, not the model's copy.
- A proposal that cannot be located at ≥ `MIN_TRANSCRIPT_MATCH` (default 0.86)
  is dropped entirely.

This is enforced by tests: `test_final_timestamp_comes_from_word_data_not_from_candidate_json`
feeds the model a deliberately wrong timestamp and asserts the matcher overrules it.

---

## Layout

```
valorant-quote-desk/
  app/
    api/
      auth/login/route.ts             reviewer session
      ingest/route.ts                 worker → dashboard batch (bearer)
      quotes/list/route.ts            review queue JSON
      quotes/[id]/route.ts            approve / reject / restore
      quotes/[id]/draft/route.ts      edit the post, keep the quote immutable
      streamers/route.ts              add / pause / reprioritise
      runs/route.ts                   run lease + measured statistics
      settings/route.ts               versioned house style
      worker/streamers/route.ts       worker's source of truth
      worker/vods/route.ts            durable VOD state (replaces state.json)
      worker/vods/[id]/claim/route.ts atomic lease
      worker/transcripts/route.ts     persisted words for audit
    page.tsx  quote-desk.tsx  login-form.tsx
  db/         schema.ts  queries.ts  index.ts
  drizzle/    generated migrations
  lib/        format.ts  types.ts  auth.ts  validation.ts
  worker/
    matching.py      deterministic matcher (the hinge)
    pipeline.py      one VOD, end to end
    nightly.py       scheduler + batch orchestration
    twitch.py  audio.py  transcribe.py  quotes.py  safety.py
    markets.py  dashboard.py  notify.py  config.py
    test_pipeline.py  test_integration.py  test_api.py
    Dockerfile  requirements.txt
```

---

## Setup

### 1. Dashboard

```bash
npm install
cp .env.example .env.local        # then fill in the two secrets below
npm run dev                       # http://localhost:3000
```

Required in `.env.local`:

```dotenv
DASHBOARD_PASSWORD=<openssl rand -base64 32>
WORKER_INGEST_SECRET=<openssl rand -hex 32>
DATABASE_PATH=./data/desk.db
```

Migrations apply automatically on first DB connection. The dashboard refuses to
serve any data until `DASHBOARD_PASSWORD` is set — it fails closed, not open.

### 2. Worker

```bash
uv venv --python 3.11 .venv && source .venv/bin/activate
uv pip install -r worker/requirements.txt
```

`ffmpeg`, `ffprobe`, and `yt-dlp` must be on PATH.

```dotenv
TWITCH_CLIENT_ID=…
TWITCH_CLIENT_SECRET=…
DASHBOARD_BASE_URL=http://localhost:3000
DASHBOARD_INGEST_SECRET=<same as WORKER_INGEST_SECRET>

# transcription: openai (hosted) or local (faster-whisper, no API cost)
TRANSCRIBE_BACKEND=local
# quote selection: openai or anthropic
QUOTE_BACKEND=anthropic
ANTHROPIC_API_KEY=…
```

---

## Use

```bash
# configuration check — prints what is missing, never a secret
python worker/nightly.py --status

# one VOD, nothing written to the dashboard
python worker/pipeline.py https://www.twitch.tv/videos/123 --streamer tarik --dry-run

# audit one stretch of a VOD (fast; timestamps stay VOD-absolute)
python worker/pipeline.py https://www.twitch.tv/videos/123 --streamer tarik \
  --section-start 5400 --section-duration 720 --dry-run

# a full manual batch across every active streamer
python worker/nightly.py --once

# the nightly daemon (refuses to start unless SCHEDULE_ENABLED=true)
python worker/nightly.py
```

---

## Tests

```bash
python -m pytest worker/ -v          # 35 unit + integration tests
python worker/test_api.py            # 36 live HTTP contract tests
```

The API tests need a running dashboard plus `WORKER_INGEST_SECRET` and
`DASHBOARD_PASSWORD` in the environment.

---

## Safety boundaries

These are structural, not advisory:

| Boundary | How it is enforced |
|---|---|
| Public VODs only | `viewable != "public"` is skipped at discovery; no bypass is attempted anywhere |
| URL allowlist | `^https://(?:www\.)?twitch\.tv/videos/\d+` checked **before** any subprocess |
| No shell injection | `subprocess.run` always receives an argument array; `shell=True` is never used |
| No invented quotes | Deterministic match required; below-threshold proposals are dropped |
| No invented timestamps | Derived from matched word tokens only |
| ≤ 280 characters | Enforced in the worker **and** re-validated server-side |
| Human approval | There is no X integration in the codebase at all |
| Idempotency | Unique index on `(vod_id, start_seconds, end_seconds)` |
| One run at a time | Database lease; a second scheduler gets 409 and exits cleanly |
| Secrets | Env only; POST body never query string; third-party debug logs pinned to WARNING |

### Speaker confidence is deliberately not impressive

`speakerConfidence` defaults to **0.72** with the basis recorded as
`heuristic: no diarization`. A VOD's audio contains co-streamers, casters, and
embedded broadcast. Presence of a voice is not proof of identity, so the number
stays honest and every card shows it. Add diarization before raising it.

---

## Operational runbook

**Re-run a failed VOD** — failures keep `attempt_count`; the claim query refuses
a VOD after 5 attempts. To retry sooner:

```sql
UPDATE vods SET status='discovered', attempt_count=0, lease_expires_at=NULL WHERE id='<vod_id>';
```

**A run is stuck "running"** — the lease expires on its own. To clear it now:

```sql
UPDATE runs SET status='failed', finished_at=datetime('now'), lease_expires_at=NULL WHERE status='running';
```

**Add or pause a streamer** — use the dashboard's streamer monitor. The worker
reads `GET /api/worker/streamers` at the start of every run, so changes take
effect on the next run with no redeploy.

**Rotate the worker secret**

1. Generate: `openssl rand -hex 32`
2. Set `WORKER_INGEST_SECRET` on the dashboard, redeploy.
3. Set the same value as `DASHBOARD_INGEST_SECRET` on the worker, restart.
4. Verify: `python worker/nightly.py --status`, then a `--once` run.

Old secrets stop working immediately; there is no grace window by design.

**Pause everything** — set `SCHEDULE_ENABLED=false` and restart the worker. The
dashboard keeps serving the existing queue.

**Transcript retention** — `TRANSCRIPT_RETENTION_DAYS` (default 30) governs the
audit window. Prune with `pruneTranscripts()`.

---

## Deployment

Dashboard: any Node 22+ host (Vercel, Fly, a container). For Cloudflare, swap
the Drizzle driver to D1 — the schema is plain SQLite DDL and needs no changes.

Worker: needs Docker, `ffmpeg`, scratch disk (~1 GB per 6 stream-hours), and a
long job timeout.

```bash
docker build -t vqd-worker worker/
docker run --rm --env-file .env -v /data/work:/data/work vqd-worker python nightly.py --once
```

Keep `WORKER_CONCURRENCY=1` until you have watched real resource usage.
