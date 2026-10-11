# Handoff — Valorant Quote Desk

Written at the end of the build. It separates, precisely, what **exists**, what
was **tested**, what was **deployed**, what was **configured**, and what was
**observed running** — because those are four different claims and the build
guide is explicit that they must not be blurred.

Repository: `~/valorant-quote-desk` (git, 3 commits)

---

## 1. Code that exists

| Area | Files | State |
|---|---|---|
| Dashboard UI | `app/page.tsx`, `quote-desk.tsx`, `login-form.tsx` | Complete |
| Dashboard API | 13 routes under `app/api/` | Complete |
| Database | `db/schema.ts`, `queries.ts`, `drizzle/0000_init.sql` | 7 tables, migrations auto-apply |
| Validation / auth | `lib/validation.ts`, `lib/auth.ts` | Zod on every body; constant-time secrets |
| Worker pipeline | `worker/pipeline.py` + 9 modules | Complete |
| Scheduler | `worker/nightly.py` | Timezone-aware, lease-guarded |
| Verifier | `worker/audit.py` | Independent word-for-word checker |
| Container | `worker/Dockerfile` | Written, **not built** (no Docker on this machine) |

## 2. Code that was tested

**39 Python unit + integration tests** — `python -m pytest worker/ -q` → all pass.
Includes the two properties the whole product rests on:

- `test_final_timestamp_comes_from_word_data_not_from_candidate_json` — the model
  is handed a deliberately wrong timestamp; the matcher overrules it.
- `test_hallucinated_candidate_is_dropped_entirely` — a never-spoken quote is
  destroyed rather than published.

**36 live HTTP contract tests** — `python worker/test_api.py` → all pass against a
running dashboard. Covers 401s, 400s, idempotent replay, the run lease 409,
draft-length enforcement, and that a draft edit never mutates the verbatim quote.

**TypeScript**: `npx tsc --noEmit` clean. `npm run build` succeeds, 13 routes.

### Two real bugs were found and fixed during this build

1. **Verbatim quote corruption.** `merge_overlapping_words` deduplicated words
   *within* a single chunk, not just across chunk boundaries. Real consequence,
   caught on a real VOD: FNS said *"I did say 6 .6 half"* and the dashboard
   displayed *"I did say 6 half"*. Repeated speech collapsed too — *"no no no"*
   became *"no no"*. For a product whose only promise is verbatim accuracy this
   was the most serious possible defect. Fixed to drop only words already
   covered by the previous chunk; 5 regression tests added.

2. **Credential leak into logs.** `twitch.py` passed `client_id`/`client_secret`
   as URL query parameters, and `urllib3`'s DEBUG logger printed the full URL —
   the live client secret appeared in plaintext in the run log. Credentials now
   go in the POST body, and third-party loggers are pinned to WARNING so
   `--verbose` cannot leak. 2 regression tests added.

Both were caught by auditing real output, not by reading code.

## 3. Infrastructure deployed

**None.** Everything ran locally:

- Dashboard on `localhost:3000` (Next.js dev + production build verified).
- Worker executed directly from the venv.
- No cloud dashboard, no worker host, no container registry.
- The prototype at `valorant-quote-desk.georgegzzz.chatgpt.site` was **not**
  touched or migrated.

## 4. Credentials configured

| Secret | Status |
|---|---|
| `TWITCH_CLIENT_ID` / `SECRET` | Live, working — reused from your `~/valorant-quotes/.env` |
| `ANTHROPIC_API_KEY` | Live, working — same source |
| `DASHBOARD_PASSWORD` | Generated locally (43 chars) |
| `WORKER_INGEST_SECRET` | Generated locally (64 hex chars) |
| `OPENAI_API_KEY` | **Not available** — transcription runs on local faster-whisper instead |

All in `.env` / `.env.local`, both gitignored. Nothing secret is committed.
These are **local development secrets** — generate fresh ones for production.

## 5. Automation actually observed running

| Claim | Evidence |
|---|---|
| Twitch discovery works | Resolved 9 logins; listed real VODs with real titles/durations |
| One VOD processed end-to-end | VOD `2859523138` (FNS, PRX vs VARREL), 12-min section, 1355 word tokens |
| Quotes verified | 3 candidates, all `match=1.0`, all word-for-word confirmed by `audit.py` |
| Timestamps correct | Absolute VOD time (5401→6119s), deep links verified |
| Ingest idempotent | Same batch twice → `inserted: 3`, then `inserted: 0` |
| Dashboard→worker config | Streamer added in UI appeared in `/api/worker/streamers` next call |
| Full batch orchestration | `nightly.py --once` took the lease, discovered, recorded a clean run |
| **Scheduled nightly run** | **NOT observed.** `SCHEDULE_ENABLED=false`. Never fired on a timer. |

The daemon **refuses to start** unless `SCHEDULE_ENABLED=true` — an unaudited
deploy cannot silently go live.

---

## What remains before this is "automated and live"

1. **Your house style.** The biggest gap. The drafts above are the model's
   generic voice, not yours. Send 3–10 real example posts → `worker/seed_settings.py`.
2. **Decide transcription.** Local whisper (free, ~1 min per 12 min audio, CPU)
   vs OpenAI `gpt-4o-transcribe` (paid, faster, needs a key).
3. **Pick a worker host** with Docker + ffmpeg + scratch disk.
4. **Deploy the dashboard** somewhere private with fresh production secrets.
5. **Audit a full VOD** (not a 12-minute section) with `worker/audit.py`.
6. **Then** set `SCHEDULE_ENABLED=true` and watch the first real nightly run.

Steps 7–10 of the guide's definition of done (real-VOD audit at production scale,
active schedule, observed nightly run) are **not** complete.

---

## Prototype gaps from guide §20

| # | Gap | Status |
|---|---|---|
| 1 | Worker not deployed/scheduled | Code complete; deployment still pending |
| 2 | Ingest secret unset | Generated + working locally |
| 3 | Demo data in dashboard | No seed data exists; test rows are removable |
| 4 | House style missing | Schema + injection built; **your examples still needed** |
| 5 | Env streamer list | Fixed — dashboard is the source of truth |
| 6 | Ephemeral `state.json` | Fixed — `vods` table with leases |
| 7 | Hard-coded `hoursProcessed` | Fixed — measured via ffprobe |
| 8 | Hard-coded schedule text | Fixed — reads real config/job state |
| 9 | Generic stream title | Fixed — real Twitch title (verified live) |
| 10 | Fake speaker confidence | Honest 0.72 + basis string shown in UI |
| 11 | No transcript persistence | Fixed — `transcript_segments` + audit endpoint |
| 12 | No chunk overlap | Fixed — 15s overlap + lossless merge |
| 13 | No draft editor | Fixed — editor + revision history |
| 14 | `x_handle` not populated | Fixed — flows through discovery and ingest |
| 15 | No market observation time | Fixed — `market_as_of` stored and displayed |
| 16 | Incomplete run stats | Fixed — `runs` table, all measured |
| 17 | No digest integration | Slack/Discord implemented; email stubbed |
| 18 | No X API | Correct — intentionally absent |

---

## Honest limitations

- **Speaker identity is not established.** 0.72 is a placeholder for "someone
  said this in this VOD". Watchparty streams contain casters and co-streamers.
  Every quote needs a human ear before it goes out under a name.
- **Local whisper is imperfect.** It produced "paper x" for "Paper Rex" and
  "Jason" for what is likely a callout. The matcher faithfully preserves the
  transcript, including its errors — which is why the audit links matter.
- **Only a 12-minute section was processed.** A full 3-hour VOD will cost more
  time and surface more edge cases.
- **Docker image was never built.** No Docker on this machine.
- **`WORKER_CONCURRENCY=1`** and untested above 1.
