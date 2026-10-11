# VALORANT Quote Desk: n8n build handoff

This repository is the standalone n8n control-plane port of the VALORANT Quote Desk. n8n schedules, authenticates, submits, and observes work. The existing Python core remains authoritative for Twitch discovery, audio acquisition, transcription, exact-word quote verification, editorial filtering, attribution holds, image selection, deck rendering, publication authorization, Telegram delivery, and cleanup.

This split is intentional. Reimplementing those gates in n8n Code nodes would weaken the tested quote and publication contract.

## Repository map

| Path | Purpose |
|---|---|
| `docker-compose.yml` | Local/self-hosted Postgres, n8n, quote-core, quote-public, and credential/workflow bootstrap |
| `docker/core.Dockerfile` | Unprivileged Python runtime with ffmpeg, yt-dlp dependencies, Chromium rendering support, and `tini` |
| `orchestrator/bridge.py` | Authenticated asynchronous job API used by n8n |
| `n8n/generate_workflows.py` | Deterministic generator for secret-free workflow exports |
| `n8n/workflows/*.json` | Eight importable n8n workflows |
| `n8n/bootstrap.mjs` | Imports the two header credentials and all workflows without writing secrets into exports |
| `worker/live_watch.py` | Production watcher, queue, delivery, immutable preview, notification, and retry authority |
| `worker/pipeline.py` | Quote pipeline and deterministic transcript matching |
| `worker/transcribe.py` | Timestamped transcription backends |
| `worker/editorial.py` | Editorial model contract and deterministic post-model gates |
| `worker/audio.py` | URL validation, download, storage admission, hard-linking, subprocess cleanup |
| `worker/collect_batches.py` | Batch assembly and delivery inputs |
| `worker/enrich_cards.py` | Card enrichment and identity metadata |
| `worker/verified_render.py` | Verified rendering path |
| `worker/clip_channels.py` | Curated clip sources and speaker rules |
| `worker/railway_service.py` | `/latest`, `/healthz`, `/status.json`, and authorized deck serving |
| `worker/hermes_images/assets/roster.json` | Player/team identity source used by image selection |
| `worker/test_*.py` | Existing parity and regression suite |

## n8n workflows

All exports are inactive after bootstrap. Activate only after preflight and after disabling every competing scheduler.

1. `VQD | 00 Startup Reconciliation`: manual startup cycle. It exercises poll-gap recovery and durable queue reconciliation before scheduled operation begins.
2. `VQD | 01 Five Minute Cycle`: every five minutes. Submits `cycle:<UTC five-minute bucket>`.
3. `VQD | 02 Job Monitor`: every minute. Reads the bounded durable bridge ledger and summarizes queued, running, failed, interrupted, and successful jobs.
4. `VQD | 03 Public Health`: every five minutes. Reads the quote-public `/status.json` contract.
5. `VQD | 10 Operator Force Delivery`: authenticated webhook. Submits only the fixed `force-deliver` operation and requires a UUID request ID.
6. `VQD | 11 Operator Coverage`: authenticated webhook. Submits only the fixed `coverage` operation and requires a UUID request ID.
7. `VQD | 12 Operator Job Status`: authenticated `GET /webhook/vqd/operator/jobs/:jobId` proxy returning sanitized job state.
8. `VQD | 99 Workflow Error`: receives n8n failures and stores a bounded, sanitized record in n8n execution history.

The scheduled cycle calls `worker/live_watch.py --cycle-once`. One cycle performs, in order:

1. heartbeat write;
2. pending cloud-notification retry;
3. first-start or poll-gap catch-up;
4. wake assertion and pending local-deck open where applicable;
5. Twitch poll and durable enqueue;
6. curated clip pre-pass when due;
7. serial durable queue drain;
8. delivery evaluation;
9. failed-work retry;
10. final state save.

The bridge returns immediately with `202`. Heavy work runs outside n8n in a new process session. n8n never keeps an execution open for transcription or rendering.

## Bridge API

The bridge binds only to the Compose network on port `8090`.

| Method | Path | Authentication | Result |
|---|---|---|---|
| `GET` | `/healthz` | none, network-private | process liveness and active-job count |
| `POST` | `/v1/jobs` | `Authorization: Bearer …` | validate and enqueue one allowlisted operation |
| `GET` | `/v1/jobs?limit=N` | bearer | newest bounded job records |
| `GET` | `/v1/jobs/{uuid}` | bearer | one job plus bounded output tail |

Allowed operations are exactly:

- `cycle`, mapped to `live_watch.py --cycle-once --settle N` with `N` constrained to 0–120;
- `force-deliver`, mapped to `live_watch.py --deliver-now` with no caller-controlled arguments;
- `coverage`, mapped to `live_watch.py --coverage` with no caller-controlled arguments.

There is no generic command, path, URL, shell, Python-function, callback, or provider endpoint. Commands are argv arrays and never use `shell=True`.

### Job semantics

- Idempotency keys use a closed character grammar and a 160-character limit.
- Same key plus identical operation/arguments returns the original job.
- Same key plus changed operation/arguments is rejected.
- Only one state-mutating job may be queued or running.
- SQLite WAL persists the ledger on the quote volume.
- Jobs run in new process groups.
- Shutdown signals the whole group and reaps the parent.
- Queued/running jobs found after bridge restart become `interrupted`; the next stable schedule bucket safely retries through existing core recovery.
- Output is stored outside n8n and only a bounded tail is returned.

## Quote and editorial invariants

These remain in Python and must not be duplicated or relaxed in n8n:

- A model proposes `exact_quote`, `lead_in`, and `shelf_life`; it does not authorize a card.
- Quote text and start/end timestamps are reconstructed from immutable transcript words.
- Proposals below the configured transcript-match threshold are destroyed.
- Host identity is not speaker identity. Unknown-host, multi-speaker, guest ambiguity, and unverified voice cases remain held.
- `voiceUnverified` and every other held card are excluded from suitable counts.
- Profanity is allowed. Private information and the ban list hard-block. Slurs and accusations remain visibly flagged rather than silently laundered.
- The minimum suitable target is 30 and the goal is 40. These targets never weaken editorial or identity gates.
- Under-target previews stay private before 09:45 Europe/London.
- A post-09:45 shortfall delivery must explicitly carry shortfall metadata.
- Malformed, boolean, fractional, negative, missing, or inconsistent `total/suitable/held` values fail closed.
- Preview inputs are captured immutably so an ABA rewrite of batch, builder, policy, or render files cannot change the artifact after validation.
- Duplicate prevention includes VOD/time identity, prior card history, current candidate history, and delivery fingerprints.
- Existing JohnQT, Sideshow, and TenZ rotation data and prior non-republication history remain authoritative.
- Nothing in this repository automatically publishes to X. Human selection remains mandatory.

## State and durability

The `quote_data` volume is the source for worker state and artifacts. It includes the existing SQLite database, watcher JSON state, queue, batches, transcript cache, audio cache, decks, image cache, posted/approved histories, roster supplements, and image-rotation history. The bridge ledger lives at:

`/data/vqd-data/orchestrator/jobs.sqlite3`

n8n uses Postgres only for its own workflows, encrypted credentials, activation state, and execution history. The quote domain is not migrated into n8n workflow static data.

Retention and pressure rules remain in `worker/audio.py`, `worker/live_watch.py`, and `worker/railway_service.py`: serialized storage admission, minimum free-space reserve, visible storage holds, process cleanup, work/deck/cache retention, and preservation of rotation history.

## Credentials

Copy `n8n/.env.example` to `.env` and populate it locally. Do not put values in workflow JSON or commit `.env`.

Required for the stack:

- `POSTGRES_PASSWORD`
- `N8N_ENCRYPTION_KEY` of at least 32 random characters; back it up separately
- `QUOTE_CORE_TOKEN` of at least 32 random characters
- `N8N_OPERATOR_TOKEN` of at least 32 random characters
- `TWITCH_CLIENT_ID`
- `TWITCH_CLIENT_SECRET`
- `OPENAI_API_KEY`
- `FLICKR_API_KEY`
- `TELEGRAM_BOT_TOKEN`
- `VQD_TELEGRAM_CHAT_ID`
- `TWITCH_STREAMERS`

Optional:

- `ANTHROPIC_API_KEY` for the existing quote-selection fallback path
- `DASHBOARD_*`, Slack, or Discord settings already supported by the Python core

`n8n/bootstrap.mjs` imports two `httpHeaderAuth` credentials with deterministic IDs:

- `VQD Bridge Internal`: `Authorization: Bearer <QUOTE_CORE_TOKEN>`
- `VQD Operator Header`: `X-VQD-Operator-Token: <N8N_OPERATOR_TOKEN>`

The temporary credential import file is mode `0600` and deleted in a `finally` block.

## Installation and activation

Prerequisites: Docker Engine and Docker Compose v2.

```bash
cp n8n/.env.example .env
# Fill .env without pasting credentials into chat.

docker compose build quote-core quote-public
docker compose up -d postgres n8n quote-core quote-public
docker compose run --rm n8n-bootstrap
```

Open n8n at `http://127.0.0.1:5678`. The binding is intentionally loopback-only. Put it behind authenticated TLS before exposing it elsewhere.

Preflight before activation:

```bash
curl -fsS http://127.0.0.1:8080/status.json
# Run VQD | 00 Startup Reconciliation manually in n8n.
# Confirm its bridge job succeeds.
```

Then disable the previous live watcher/Railway scheduler that uses the same state. Never run both schedulers. Activate in this order:

1. Workflow Error
2. Job Monitor
3. Public Health
4. Startup Reconciliation, run once manually
5. Five Minute Cycle
6. Operator Job Status
7. Operator Coverage
8. Operator Force Delivery last

## Operator calls

```bash
curl -sS -X POST http://127.0.0.1:5678/webhook/vqd/operator/coverage \
  -H "X-VQD-Operator-Token: $N8N_OPERATOR_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"requestId":"00000000-0000-4000-8000-000000000001"}'

curl -sS http://127.0.0.1:5678/webhook/vqd/operator/jobs/JOB_UUID \
  -H "X-VQD-Operator-Token: $N8N_OPERATOR_TOKEN"
```

Force delivery bypasses the normal time/volume waiting decision only. It does not bypass quote matching, identity/editorial holds, non-empty deck checks, immutable fingerprint validation, duplicate fingerprint checks, or notification safety.

## Tests and regeneration

```bash
python -m n8n.generate_workflows
python -m pytest -q n8n/test_workflows.py orchestrator/test_bridge.py worker/test_n8n_cycle.py
python -m pytest -q worker/test_railway_service.py worker/test_deck_delivery.py \
  worker/test_daily_delivery.py worker/test_deck_freshness.py
node --check n8n/bootstrap.mjs
```

`n8n/generate_workflows.py` is the source of truth for exports. Regenerate rather than hand-editing JSON.

## Cutover and rollback

1. Snapshot the quote volume and Postgres.
2. Import workflows inactive.
3. Start quote-core and quote-public.
4. Run startup reconciliation and coverage.
5. Stop the old scheduler.
6. Activate n8n schedules.
7. Confirm a five-minute cycle creates exactly one bridge job.
8. Keep outbound publication manual.

Rollback by deactivating n8n workflows first, waiting for or terminating the active bridge job through container shutdown, restoring the volume snapshot if required, then re-enabling exactly one previous scheduler. Never overlap them.

## Current verification status

Focused Python and workflow tests passed during construction, including cycle ordering, CLI output, bridge authentication, allowlisting, idempotency, single-flight behavior, subprocess completion, restart recovery, private job status/listing, configuration validation, credential-ID consistency, public-server `--serve-only`, and existing railway-service behavior.

Container and n8n CLI import acceptance were not completed on the build host because its Docker installation lacks the Compose v2 plugin. Treat first Compose startup and workflow import as a required deployment gate, not as already proven.