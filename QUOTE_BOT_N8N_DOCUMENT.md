# VALORANT Quote Bot in n8n

**One-document implementation and operations handoff**  
**Scope:** the standalone VALORANT quote bot only  
**Repository:** `/Users/georgegeddes/valorant-quote-bot-n8n`  
**Timezone:** `Europe/London`

---

## 1. What this system produces

The product is a verified HTML quote-card deck built from recent VALORANT streams and curated clip sources. A completed deck contains transcript-backed quotes, attributed speakers, source timing, editorial framing, and approved player/team imagery. The public service exposes only the currently authorized deck at `/latest`.

This system does **not** use n8n to decide whether a quote is true, who said it, whether it crosses speaker turns, whether the wording is transcript-exact, or whether a card may be published. Those decisions remain in the deterministic Python core.

### Success states

These states must not be conflated:

1. **Job submitted:** n8n received a bridge response and recorded a job ID.
2. **Job succeeded:** the Python command exited with code `0`.
3. **Batch accepted:** quote candidates passed transcript, attribution, editorial, audit, and dedupe gates.
4. **Candidate deck built:** a temporary deck exists but is not authoritative.
5. **Deck verified:** schema and expected/rendered card counts match.
6. **Deck authorized:** the verified deck path and fingerprint were persisted and `/latest` can serve that exact deck.
7. **Operator notified/opened:** Telegram notification or local Chrome opening succeeded. This is separate from deck authorization.

A bridge `202` proves only state 1. It does not prove quote selection, rendering, delivery, or notification.

---

## 2. Authority boundaries

```text
n8n schedules and authenticated webhooks
               |
               | typed HTTP jobs, no shell text
               v
quote-core bridge on port 8090
               |
               | fixed argv only
               v
worker/live_watch.py --cycle-once / --deliver-now / --coverage
               |
               +--> Twitch and curated clip discovery
               +--> audio download and chunking
               +--> transcription and word timestamps
               +--> model quote proposals
               +--> deterministic transcript reconstruction
               +--> attribution and editorial gates
               +--> audit, dedupe, ranking, image selection
               +--> immutable deck build and verification
               +--> authorized publication to shared storage
               |
               v
quote-public on port 8080 --> /status.json, /healthz, /latest
```

### n8n may

- schedule a cycle every five minutes;
- submit a manual startup reconciliation cycle;
- expose authenticated operator webhooks;
- list and summarize bridge jobs;
- poll and validate public quote-service health;
- retain bounded operational summaries and sanitized errors.

### n8n may not

- execute arbitrary commands, paths, URLs, callbacks, or Python functions;
- edit transcript words or manufacture a quote;
- infer a speaker from a channel owner;
- bypass audit, attribution, dedupe, safety, image, or render gates;
- mark a job complete before the core exits;
- serve arbitrary historical files from shared storage.

### Python core owns

- discovery and persistent work state;
- queue ordering, leases, locks, retries, and cleanup;
- audio acquisition and transcription;
- model proposal handling;
- transcript-word reconstruction;
- speaker attribution and editorial policy;
- audited batch eligibility and dedupe;
- image selection and rotation;
- render verification and deck authorization;
- local opening, Telegram notification state, and storage cleanup.

---

## 3. Repository map

| Path | Purpose |
|---|---|
| `docker-compose.yml` | PostgreSQL, n8n, bootstrap, bridge, and public-service topology |
| `docker/core.Dockerfile` | Quote-core/public runtime image |
| `docker/core-entrypoint.sh` | `/data` preparation, ownership, privilege drop, and process launch |
| `n8n/generate_workflows.py` | Source of truth for all n8n workflow JSON |
| `n8n/workflows/*.json` | Eight importable, inactive workflow exports |
| `n8n/bootstrap.mjs` | Secret-to-n8n-credential import and workflow import |
| `n8n/.env.example` | Complete environment template |
| `n8n/test_workflows.py` | Workflow structure and credential-reference tests |
| `n8n/test_bootstrap.py` | Bootstrap cleanup/error-path tests |
| `orchestrator/bridge.py` | Private authenticated asynchronous job bridge |
| `orchestrator/test_bridge.py` | API, idempotency, recovery, and process tests |
| `worker/live_watch.py` | One-cycle orchestration, queue, deck, delivery, and CLI entry point |
| `worker/audio.py` | Download, cache, locks, chunking, timeout, process-group cleanup |
| `worker/transcribe.py` | Hosted/local transcription and word normalization |
| `worker/pipeline.py` | Transcript processing and model-proposal pipeline |
| `worker/attribution.py` | Speaker/source attribution |
| `worker/editorial.py` | Names, casing, vocabulary, safety, speaker-turn, lead-in, and closer gates |
| `worker/collect_batches.py` | Audit admission, dedupe, ranking, posted exclusion, caps |
| `worker/enrich_cards.py` | Roster/name verification and image enrichment |
| `worker/hermes_images/` | Flickr discovery, crop, captions, and image rotation |
| `worker/verified_render.py` | Final artifact schema and rendered-count verification |
| `worker/railway_service.py` | Public status/health/deck server and storage janitor |
| `drizzle/0000_init.sql` | Durable quote-domain database schema |

---

## 4. Container topology

`docker-compose.yml` declares five services.

| Service | Image/build | Role | Host exposure | Persistent volume |
|---|---|---|---|---|
| `postgres` | `postgres:16.4-alpine` | n8n database | none | `postgres-data` |
| `quote-core` | `docker/core.Dockerfile` | private bridge and Python worker commands | container-only `8090` | `quote-data` |
| `quote-public` | same core image | status, health, current deck, storage janitor | loopback `127.0.0.1:${VQD_PUBLIC_PORT}:8080` | `quote-data` |
| `n8n` | `n8nio/n8n:2.38.7` | schedules, webhooks, monitoring | loopback `127.0.0.1:${N8N_PORT}:5678` | `n8n-data` |
| `n8n-bootstrap` | `n8nio/n8n:2.38.7` | one-shot credential/workflow import | none | `n8n-data` |

The Compose project name is `valorant-quote-bot`. Services share the Compose default network. `quote-core:8090` is intentionally not host-published.

### Health checks

- `postgres`: `pg_isready`, every 5 seconds, 20 retries.
- `quote-core`: `GET http://127.0.0.1:8090/healthz`, every 30 seconds, 5 retries.
- `n8n`: no Compose health check.
- `quote-public`: no Compose health check; n8n validates `/status.json` instead.

### Runtime user

The core image uses Tini as PID 1, prepares `/data`, recursively assigns it to UID `10001`, and drops privileges through `gosu`. This allows child process-group cleanup while keeping the worker non-root.

---

## 5. Environment and credentials

Start from `n8n/.env.example`. Never commit the resulting `.env`.

### n8n and database

| Variable | Purpose |
|---|---|
| `POSTGRES_DB` | n8n database name; default `n8n` |
| `POSTGRES_USER` | n8n database user; default `n8n` |
| `POSTGRES_PASSWORD` | PostgreSQL password |
| `N8N_ENCRYPTION_KEY` | Stable key that encrypts n8n credentials; required for restore |
| `QUOTE_CORE_TOKEN` | Bearer secret for n8n-to-bridge requests; minimum 32 characters |
| `N8N_OPERATOR_TOKEN` | Header secret for operator webhooks; minimum 32 characters |
| `N8N_HOST` | Public n8n host; default `localhost` |
| `N8N_PROTOCOL` | `http` locally, normally `https` behind a proxy |
| `N8N_EDITOR_BASE_URL` | Browser-facing n8n editor URL |
| `WEBHOOK_URL` | Browser/client-facing webhook base URL, ending in `/` |
| `N8N_PORT` | Loopback host port for n8n; default `5678` |
| `VQD_PUBLIC_PORT` | Loopback host port for quote-public; default `8080` |

Inside the Compose network, n8n receives fixed service URLs:

```text
VQD_BRIDGE_URL=http://quote-core:8090
VQD_PUBLIC_URL=http://quote-public:8080
```

### Quote providers and delivery

| Variable | Required when |
|---|---|
| `OPENAI_API_KEY` | transcription or quote extraction uses OpenAI |
| `ANTHROPIC_API_KEY` | quote extraction uses Anthropic |
| `TWITCH_CLIENT_ID` | Twitch discovery is enabled |
| `TWITCH_CLIENT_SECRET` | Twitch discovery is enabled |
| `FLICKR_API_KEY` | Flickr image discovery is enabled |
| `TELEGRAM_BOT_TOKEN` | cloud notification is enabled |
| `VQD_TELEGRAM_CHAT_ID` | cloud notification is enabled |
| `TWITCH_STREAMERS` | always; comma-separated Twitch logins |

### Model and policy variables

| Variable | Default |
|---|---|
| `TRANSCRIBE_BACKEND` | `openai` |
| `OPENAI_TRANSCRIBE_MODEL` | `whisper-1` |
| `QUOTE_BACKEND` | `openai` |
| `OPENAI_QUOTE_MODEL` | `gpt-4o-2024-08-06` |
| `ANTHROPIC_QUOTE_MODEL` | `claude-sonnet-4-5` |
| `VQD_DAILY_BUDGET_USD` | `15` |
| `VQD_VOLUME_MIN_SUITABLE_CARDS` | `30` |
| `VQD_VOLUME_GOAL_SUITABLE_CARDS` | `40` |
| `VQD_VOLUME_LATE_CUTOFF` | `09:45` |

Do not assume an automatic OpenAI-to-Anthropic fallback merely because both keys exist. `QUOTE_BACKEND` determines the configured path unless the Python core explicitly implements a fallback policy.

### n8n credential objects

Bootstrap imports two `httpHeaderAuth` credentials. Secret values never appear in workflow JSON.

| Name | Deterministic ID | Header |
|---|---|---|
| `VQD Bridge Internal` | `08b93fde-72a4-5fab-8a06-539aed887e40` | `Authorization: Bearer [REDACTED]` |
| `VQD Operator Header` | `1f096f4e-d08d-5c16-b79a-24330b340aa6` | `X-VQD-Operator-Token: [REDACTED]` |

`n8n/bootstrap.mjs`:

1. reads `QUOTE_CORE_TOKEN` and `N8N_OPERATOR_TOKEN`;
2. rejects either value shorter than 32 characters;
3. creates a temporary credential import file;
4. changes its mode to `0600`;
5. runs `n8n import:credentials`;
6. runs `n8n import:workflow --separate --input=/workflows`;
7. removes the temporary directory in the cleanup path;
8. leaves every imported workflow inactive.

`N8N_ENCRYPTION_KEY` must remain stable. Restoring PostgreSQL without the matching key makes imported credentials unreadable.

---

## 6. Deterministic workflow generation

Run:

```bash
python3 -m n8n.generate_workflows
```

The generator uses UUIDv5 with namespace:

```text
81ffb876-88c0-4e6b-9d06-0f1bc20c2a45
```

It derives stable IDs for workflows, versions, nodes, webhooks, error-workflow references, and credential references. It deletes existing `n8n/workflows/*.json` before writing the eight canonical files with stable formatting.

### Shared workflow settings

All workflows use:

```json
{
  "executionOrder": "v1",
  "timezone": "Europe/London",
  "saveDataErrorExecution": "all",
  "saveExecutionProgress": true,
  "saveManualExecutions": true,
  "callerPolicy": "workflowsFromSameOwner"
}
```

- Every workflow except `VQD | 99 Workflow Error` references the error workflow.
- Scheduled cycle and operator workflows use `saveDataSuccessExecution: none`.
- Job Monitor, Public Health, and Workflow Error use `saveDataSuccessExecution: all` because their bounded output is the operational record.
- All exports set `active: false`.

---

# 7. Every n8n workflow, node by node

## Workflow 00: Startup Reconciliation

**File:** `n8n/workflows/00-startup-reconciliation.json`  
**Name:** `VQD | 00 Startup Reconciliation`  
**Activation behavior:** manual only; it does not automatically run when n8n starts.

```text
Manual test trigger
  -> Compose immutable job request
  -> Submit quote-core job
  -> Submission recorded
```

### Node 1: Manual test trigger

- Type: `n8n-nodes-base.manualTrigger`
- Version: `1`
- Parameters: none

### Node 2: Compose immutable job request

- Type: `n8n-nodes-base.code`
- Version: `2`
- Output:

```javascript
const stamp = new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
return [{json:{
  operation:'cycle',
  args:{settleMinutes:0},
  idempotencyKey:`startup:${stamp}`
}}];
```

`settleMinutes: 0` tells the core to reconcile immediately rather than wait the normal settlement period. The idempotency key is unique to the UTC second; executing twice in the same second returns the same bridge job.

### Node 3: Submit quote-core job

- Type: `n8n-nodes-base.httpRequest`
- Version: `4.2`
- Method: `POST`
- URL: `={{ $env.VQD_BRIDGE_URL + '/v1/jobs' }}`
- Auth: `VQD Bridge Internal`
- Raw body: `={{ JSON.stringify($json) }}`
- Content type: `application/json`
- Timeout: 30 seconds
- Retry: 3 attempts, 2 seconds between attempts

### Node 4: Submission recorded

- Type: `n8n-nodes-base.noOp`
- Version: `1`
- Purpose: gives the successful submission path an explicit terminal node.

This workflow does not poll for completion. Use Workflow 12 or the Job Monitor.

---

## Workflow 01: Five Minute Quote Cycle

**File:** `n8n/workflows/01-cycle-scheduler.json`  
**Name:** `VQD | 01 Five Minute Quote Cycle`

```text
Every five minutes --+
                      +-> Compose immutable job request
Manual test trigger --+      -> Submit quote-core job
                              -> Submission recorded
```

### Node 1: Every five minutes

- Type: `n8n-nodes-base.scheduleTrigger`
- Version: `1.2`
- Rule: every 5 minutes
- Timezone: inherited `Europe/London`

### Node 2: Manual test trigger

- Type: `n8n-nodes-base.manualTrigger`
- Version: `1`

### Node 3: Compose immutable job request

- Type: `n8n-nodes-base.code`
- Version: `2`
- Output:

```javascript
const bucket = Math.floor(Date.now() / 300000);
return [{json:{
  operation:'cycle',
  args:{settleMinutes:20},
  idempotencyKey:`cycle:${bucket}`
}}];
```

The five-minute epoch bucket makes a scheduled execution and a manual retry in the same bucket idempotent.

### Node 4: Submit quote-core job

Same authenticated bridge POST configuration as Workflow 00.

### Node 5: Submission recorded

Same No Operation terminal node as Workflow 00.

If another quote-core operation is running, the bridge returns HTTP `409 busy`. The n8n HTTP node fails and the configured error workflow records the failure; it does not create a concurrent Python worker.

---

## Workflow 02: Job Monitor

**File:** `n8n/workflows/02-job-monitor.json`  
**Name:** `VQD | 02 Job Monitor`

```text
Every minute --------+
                      +-> Read private job ledger
Manual test trigger --+      -> Summarize jobs without payloads
```

### Node 1: Every minute

- Schedule Trigger `1.2`
- Interval: 1 minute

### Node 2: Manual test trigger

- Manual Trigger `1`

### Node 3: Read private job ledger

- HTTP Request `4.2`
- Method: `GET`
- URL: `={{ $env.VQD_BRIDGE_URL + '/v1/jobs?limit=20' }}`
- Auth: `VQD Bridge Internal`
- Timeout: 30 seconds
- Retry: 3 attempts, 2 seconds apart

### Node 4: Summarize jobs without payloads

- Code `2`
- Treats a non-array `jobs` value as an empty array.
- Saves:
  - `checkedAt`
  - `queued`
  - `running`
  - `succeeded`
  - `failed`
  - `interrupted`
  - the first five jobs reduced to `id`, `operation`, `status`, `createdAt`, `finishedAt`, and `exitCode`

It deliberately drops job arguments, process IDs, log paths, idempotency keys, and raw output.

This workflow records monitoring executions but does not send an alert or repair a failed job.

---

## Workflow 03: Public Health

**File:** `n8n/workflows/03-public-health.json`  
**Name:** `VQD | 03 Public Health`

```text
Every five minutes --+
                      +-> Read Public quote status
Manual test trigger --+      -> Validate public health
```

### Node 1: Every five minutes

- Schedule Trigger `1.2`
- Interval: 5 minutes

### Node 2: Manual test trigger

- Manual Trigger `1`

### Node 3: Read Public quote status

- HTTP Request `4.2`
- Method: `GET`
- URL: `={{ $env.VQD_PUBLIC_URL + '/status.json' }}`
- No credential; the request stays on the Compose network
- Timeout: 15 seconds
- Retry: 3 attempts, 2 seconds apart

### Node 4: Validate public health

- Code `2`
- Fails the workflow unless `$json.ok === true`.
- The failure message is bounded to 500 characters and may include:
  - missing configuration names;
  - `storageOk`;
  - `volumeStatus`.
- On success it stores a bounded summary:
  - `checkedAt`
  - `ok`
  - `heartbeat`
  - `lastPoll`
  - queue count
  - live-stream count
  - storage state
  - volume-count validity/status
  - suitable-card count
  - held-card count
  - latest deck metadata

`/status.json` itself returns HTTP `200` even when its body says `ok: false`; this Code node converts domain-unhealthy state into a failed n8n execution.

---

## Workflow 10: Operator Force Delivery

**File:** `n8n/workflows/10-operator-force-delivery.json`  
**Name:** `VQD | 10 Operator Force Delivery`

```text
Authenticated operator request
  -> Validate operator request
  -> Submit quote-core job
  -> Return response
```

### Node 1: Authenticated operator request

- Webhook `2.1`
- Method: `POST`
- Path: `vqd/operator/force-delivery`
- Authentication: Header Auth using `VQD Operator Header`
- Response mode: Respond to Webhook node
- Production URL: `${WEBHOOK_URL}webhook/vqd/operator/force-delivery`

### Node 2: Validate operator request

- Code `2`
- Reads `$json.body.requestId`.
- Requires canonical 8-4-4-4-12 hexadecimal UUID shape.
- Produces:

```json
{
  "operation": "force-deliver",
  "args": {},
  "idempotencyKey": "operator:<lowercase-request-uuid>"
}
```

The shape check does not enforce a particular UUID version or variant.

### Node 3: Submit quote-core job

Same authenticated POST, timeout, and retry configuration as Workflow 00.

### Node 4: Return response

- Respond to Webhook `1.4`
- JSON body: upstream bridge response
- HTTP status: `202`

**Side effect:** this operation can authorize and expose a deck. It is not a smoke-test endpoint.

---

## Workflow 11: Operator Coverage

**File:** `n8n/workflows/11-operator-coverage.json`  
**Name:** `VQD | 11 Operator Coverage`

The node types, auth, UUID validation, submission, and `202` response are identical to Workflow 10.

Differences:

- webhook path: `vqd/operator/coverage`
- operation: `coverage`

The request produced by the validation node is:

```json
{
  "operation": "coverage",
  "args": {},
  "idempotencyKey": "operator:<lowercase-request-uuid>"
}
```

Coverage is the safest operator smoke test because it reports state without forcing deck delivery.

---

## Workflow 12: Operator Job Status

**File:** `n8n/workflows/12-operator-job-status.json`  
**Name:** `VQD | 12 Operator Job Status`

```text
Authenticated operator request
  -> Validate job ID
  -> Read private job status
  -> Sanitize job status
  -> Return response
```

### Node 1: Authenticated operator request

- Webhook `2.1`
- Method: `GET`
- Path: `vqd/operator/jobs/:jobId`
- Header Auth: `VQD Operator Header`
- Production URL: `${WEBHOOK_URL}webhook/vqd/operator/jobs/{jobId}`

### Node 2: Validate job ID

- Code `2`
- Requires exactly 32 lowercase hexadecimal characters.
- This is a bridge job ID, not a UUID with hyphens.

### Node 3: Read private job status

- HTTP Request `4.2`
- Method: `GET`
- URL: `={{ $env.VQD_BRIDGE_URL + '/v1/jobs/' + $json.jobId }}`
- Auth: `VQD Bridge Internal`
- Timeout: 30 seconds
- No node-level retry is configured for this status read.

### Node 4: Sanitize job status

- Code `2`
- Returns only:
  - `id`
  - `operation`
  - `status`
  - `createdAt`
  - `startedAt`
  - `finishedAt`
  - `exitCode`
  - bounded `error`
- Removes bearer values from the error string.
- Deliberately omits arguments, idempotency key, PID, log path, and output tail.

### Node 5: Return response

- Respond to Webhook `1.4`
- JSON response
- HTTP status: `200`

---

## Workflow 99: Workflow Error

**File:** `n8n/workflows/99-error-handler.json`  
**Name:** `VQD | 99 Workflow Error`

```text
Workflow error -> Sanitize failure
```

### Node 1: Workflow error

- Error Trigger `1`

### Node 2: Sanitize failure

- Code `2`
- Stores:
  - workflow name, limited to 120 characters;
  - execution ID;
  - error message, bearer-redacted and limited to 500 characters;
  - observation timestamp.

The error workflow retains its successful sanitized execution record. It does not notify an external destination. The originating workflow separately retains its failed execution according to `saveDataErrorExecution: all`.

---

## 8. Bridge API and asynchronous execution

The private API lives in `orchestrator/bridge.py` and listens on port `8090` inside Compose.

### Authentication

All `/v1/jobs` routes require:

```http
Authorization: Bearer [REDACTED]
```

The bridge compares the value with `hmac.compare_digest`. `/healthz` is unauthenticated because it is container-local liveness.

### Endpoints

| Endpoint | Auth | Result |
|---|---:|---|
| `GET /healthz` | No | `service`, `status`, and active job count |
| `POST /v1/jobs` | Yes | submit or idempotently recover a typed job |
| `GET /v1/jobs?limit=20` | Yes | newest jobs; limit range 1-100 |
| `GET /v1/jobs/{id}` | Yes | one job plus bounded output tail |

### Submission schema

The body must be JSON, at most 65,536 bytes, with exactly these top-level keys:

```json
{
  "operation": "cycle | force-deliver | coverage",
  "args": {},
  "idempotencyKey": "8-to-160-character-key"
}
```

The idempotency key must start alphanumeric. Remaining characters may be alphanumeric, colon, period, underscore, or hyphen.

### Fixed command mapping

```text
cycle
  -> python worker/live_watch.py --cycle-once --settle <0..120>

force-deliver
  -> python worker/live_watch.py --deliver-now

coverage
  -> python worker/live_watch.py --coverage
```

`cycle.args` may contain only `settleMinutes`, a finite number from 0 through 120. `force-deliver` and `coverage` accept no arguments. No request can supply a shell command, filename, URL, module, callback, or additional CLI flag.

### Job object

```json
{
  "id": "32-lowercase-hex-characters",
  "idempotencyKey": "string",
  "operation": "cycle | force-deliver | coverage",
  "args": {},
  "status": "queued | running | succeeded | failed | interrupted",
  "createdAt": "timestamp",
  "startedAt": "timestamp-or-null",
  "finishedAt": "timestamp-or-null",
  "exitCode": "integer-or-null",
  "pid": "integer-or-null",
  "logPath": "string",
  "error": "string-or-null"
}
```

The direct bridge status response may also contain a bounded `outputTail`. The n8n operator status workflow strips operational fields and the output tail before returning data to an operator.

### State transitions

```text
new -> queued -> running -> succeeded
                         -> failed

queued/running -> interrupted   on bridge startup recovery
running        -> failed        when graceful shutdown terminates the child
```

### Idempotency

- Same key plus identical operation and canonical arguments: return the existing job with `idempotent: true`.
- Same key plus different operation or arguments: HTTP `400 idempotency conflict`.
- Different key while a job is queued/running: HTTP `409 busy`.

The bridge uses a process lock plus SQLite `BEGIN IMMEDIATE` to implement global single-flight in the one-replica topology.

### Process ownership and cleanup

- Jobs run with an argv array, never through a shell.
- Each job gets a new process session.
- stdout and stderr go to a per-job log.
- Shutdown signals the entire process group with `SIGTERM`.
- After 10 seconds, remaining processes receive `SIGKILL`.
- The bridge waits another 5 seconds and reaps tracked worker threads.
- On bridge restart, old queued/running ledger rows become `interrupted`; they are not blindly resumed.

There is no cancellation endpoint and no bridge-level maximum runtime for an accepted job.

---

## 9. End-to-end Python quote lifecycle

n8n submits only one coarse operation. The stages below execute inside the Python core.

## 9.1 Cycle admission and persistent state merge

**Owner:** `worker/live_watch.py`  
**Entry point:** `run_orchestration_cycle()` through `--cycle-once`

**Input:** settlement minutes from the typed bridge request.  
**Action:** acquire the cycle/job lock, load current watcher state, merge fresh disk state, ensure database structures, reconcile stale observations, retry safe persisted work, and write heartbeat/state patches atomically.  
**Durable evidence:** worker state under `/data/vqd-data`, quote database `/data/desk.db`, and bridge job record.  
**Failure behavior:** the bridge job fails; state transactions prevent one execution from replacing unrelated fresh updates.

The bridge job database, worker state files, and quote database are separate persistence layers.

## 9.2 Twitch discovery and poll-gap catch-up

**Owner:** `worker/live_watch.py`  
**Key symbols:** `poll_live()`, `newest_vod()`, `recent_vods()`, `catch_up()`, `catch_up_if_poll_gap()`, `tick()`

**Input:** allowlisted `TWITCH_STREAMERS` and Twitch credentials.  
**Action:** poll configured logins, record live observations, detect ended streams, apply the settlement period, find recent VODs after a poll gap, and reject already-processed VODs.  
**Output:** durable queue entries for new work.  
**Terminal outcome:** already processed or outside policy.  
**Retryable outcome:** Twitch/API/transient discovery failure.  
**Failure blocks:** only affected discovery/work admission; existing queued work remains persisted.

## 9.3 Curated clip pre-pass

**Owner:** `worker/clip_channels.py` and clip helpers in `worker/live_watch.py`

This is a curated channel/video path using bounded `yt-dlp`, not the Twitch Clips API.

The pre-pass:

- loads persistent seen IDs;
- ranks recent clip candidates by topic and priority;
- rejects unsafe multi-speaker titles;
- extracts speaker evidence from title/description;
- canonicalizes the handle;
- requires roster resolution;
- processes accepted material through the same quote pipeline;
- writes seen-state only through the controlled path.

Uploader/channel identity is not accepted as proof of speaker identity.

## 9.4 Durable queue and resource admission

**Owner:** `worker/live_watch.py`  
**Key symbols:** `enqueue()`, `order_queue()`, `prefetch_plan()`, `start_queue_prefetch()`, `drain_queue()`

Queue entries survive individual n8n executions. Ordering and per-streamer caps are deterministic. Prefetch is bounded. An item is removed only after the completed path acknowledges it. Local heavy work may be gated on AC power; wake assertions are owned and released by the worker.

The bridge’s global single-flight rule prevents two n8n cycles from launching two workers against the same queue.

## 9.5 Audio acquisition, cache, and chunking

**Owner:** `worker/audio.py`

The module:

- validates the source URL contract;
- verifies `yt-dlp` and ffmpeg tooling;
- uses download locks and reserved launch slots;
- downloads into an owned process group;
- terminates the group on timeout;
- stores reusable cached audio;
- probes duration;
- splits into bounded overlapping chunks;
- cleans temporary work directories.

Default chunking is 1,170 seconds with 15 seconds of overlap. Download, cache, and process cleanup failures are job failures, not empty successful transcripts.

## 9.6 Transcription

**Owner:** `worker/transcribe.py`, coordinated by `worker/pipeline.py`

Supported paths include OpenAI, MLX, and local transcription. The default Compose configuration is OpenAI `whisper-1`.

The transcription layer normalizes word timestamps and maps segment punctuation back onto words. Hosted transcription cost is recorded in the budget ledger. A transcription without usable word timing cannot support an exact quote and therefore cannot silently become publishable evidence.

## 9.7 Model proposal

**Owner:** `worker/pipeline.py`

The quote model proposes bounded candidates. The proposal contract is editorially narrow:

```text
exact_quote
lead_in
shelf_life
```

The proposal is not the final quote. It is an untrusted suggestion that must be aligned to transcript timing and rebuilt from transcript words. Candidate count is bounded by configured style/policy.

## 9.8 Transcript-word reconstruction

**Owner:** `worker/pipeline.py`, `worker/matching.py`, and quote helpers

Candidate timing is matched to the transcript. Accepted public quote text is reconstructed from timestamped transcript words, not copied from model prose. The default minimum transcript match is `0.86`.

A model implication, paraphrase, invented name, or unsupported wording fails this boundary. The model cannot repair its own lack of evidence.

## 9.9 Attribution and editorial gates

**Owner:** `worker/attribution.py`, `worker/clip_speaker.py`, `worker/editorial.py`

The deterministic layer handles:

- own-stream versus watch-party attribution;
- guest and multi-speaker evidence;
- player/team vocabulary and canonical casing;
- known homophone and vocabulary repairs;
- scoreline normalization;
- filler stripping;
- hard-block scans;
- speaker-turn crossing;
- invented/mangled/unknown names;
- lead-in and closer validation;
- final card composition.

Fail-closed rules:

- ambiguous speaker identity is never guessed;
- channel ownership is not speaker proof;
- cross-speaker quotes are rejected;
- hard-block content cannot pass via a profanity setting;
- ordinary profanity may be allowed without disabling hard safety gates;
- editorial repair cannot replace transcript evidence;
- unresolved player/team identity blocks the card.

## 9.10 Audit, posted exclusion, dedupe, and ranking

**Owner:** `worker/collect_batches.py`

A batch must have a valid, passing audit result. Missing, malformed, partial, or failing audits do not become eligible.

The collector then applies:

- editor-approval state;
- span/content fingerprints;
- phrase-shingle similarity;
- cross-stream shared-audio detection;
- posted exclusion;
- per-streamer caps;
- evidence multipliers;
- collection score and final priority.

Database uniqueness independently prevents duplicate quote spans for the same VOD.

## 9.11 Card enrichment and image rotation

**Owner:** `worker/enrich_cards.py` and `worker/hermes_images/`

The enrichment layer:

- reloads transcript evidence;
- resolves canonical speaker handles;
- verifies every player name in the card;
- determines whether the card is about a person or team;
- finds a suitable public image;
- crops/captions it;
- avoids repeated or unsuitable photographs;
- uses explicit team fallback semantics when a person image is unavailable;
- revalidates names and header casing after composition.

It never silently uses another player’s face as the quoted speaker.

## 9.12 Immutable deck build and verification

**Owner:** deck helpers in `worker/live_watch.py` and `worker/verified_render.py`

Before rendering, the worker stages exact input bytes. Mutable batch files cannot change underneath the build.

The path is:

```text
eligible audited batches
  -> stage exact builder inputs
  -> build candidate deck
  -> validate final artifact schema
  -> compare expected and rendered card counts
  -> compute deck fingerprint
  -> atomically authorize the verified deck
```

Empty, malformed, partially rendered, stale, or count-mismatched decks fail closed. Only after verification does `publish_delivery_deck()` make a candidate authoritative.

## 9.13 Delivery, notification, and public serving

**Owner:** `worker/live_watch.py` and `worker/railway_service.py`

Delivery checks the configured delivery window and whether the day’s deck was already delivered. It builds and authorizes the deck before updating delivery state.

- **Local mode:** opens the deck in Chrome, deferring while the display sleeps.
- **Cloud mode:** persists a pending notification record and retries Telegram independently of deck generation.
- **Public mode:** `quote-public` serves only the authorized path/fingerprint.

Public routes:

| Route | Behavior |
|---|---|
| `/health` and `/healthz` | `200` when healthy, otherwise `503` |
| `/status.json` | always HTTP `200`; inspect body field `ok` |
| `/latest` | current authorized deck only; otherwise `404` |
| `/decks/{name}` | only the same currently authorized deck, not arbitrary history |

Responses use `no-store`. The server rejects paths outside the deck root, symlinks, missing files, and fingerprint mismatches.

## 9.14 Retry and cleanup

Separate bounded retry paths exist for:

- failed VOD processing;
- bridge HTTP submission/read attempts;
- Telegram notification;
- audio download and cache work;
- persisted queue items.

Storage cleanup protects active audio through locks, prunes under pressure, and does not treat temporary files as durable work. Bridge job rows and bridge logs currently have no documented retention policy.

---

## 10. Durable state model

| Store | Owner | Contains |
|---|---|---|
| PostgreSQL volume | n8n | workflows, credentials, settings, executions |
| n8n volume | n8n | instance files and local n8n state |
| Bridge SQLite under quote-data | `orchestrator/bridge.py` | jobs, status transitions, idempotency, log paths |
| `/data/desk.db` | Python quote core | streamers, VODs, transcripts, quotes, runs, reviews, revisions |
| `/data/vqd-data` | Python quote core | watcher state, queue, heartbeat, VOD dates, spend ledger, notification/deck state |
| `/data/work` | Python quote core | bounded working files |
| deck files under quote-data | renderer/public service | candidate and authorized HTML artifacts |

Important SQL invariants from `drizzle/0000_init.sql` include:

- unique Twitch login;
- transcript uniqueness by `(vod_id, segment_index)`;
- quote uniqueness by `(vod_id, start_seconds, end_seconds)`;
- durable attempts/errors/status fields;
- processing/run lease timestamps;
- delivery status/error fields;
- review and revision history.

---

## 11. Installation and import

These commands build the local stack without activating any workflow.

```bash
cd /Users/georgegeddes/valorant-quote-bot-n8n
umask 077
cp n8n/.env.example .env
chmod 600 .env
```

Edit `.env` and populate every required value. Do not paste secrets into workflow JSON.

Regenerate the workflow exports:

```bash
python3 -m n8n.generate_workflows
```

Validate Compose:

```bash
docker-compose config --quiet
```

Build and start state/core services:

```bash
docker-compose pull postgres n8n n8n-bootstrap
docker-compose build --pull quote-core quote-public
docker-compose up -d postgres quote-core quote-public
```

Import credentials and workflows:

```bash
docker-compose --profile setup run --rm n8n-bootstrap
```

Start n8n:

```bash
docker-compose up -d n8n
docker-compose ps
```

Inspect startup logs without printing `.env`:

```bash
docker-compose logs --tail=100 postgres quote-core quote-public n8n
```

Open `http://localhost:5678` unless `N8N_EDITOR_BASE_URL` specifies another URL.

### Import result

The import should contain exactly eight inactive workflows and two credentials with the names in section 5. Bootstrap does not activate anything.

---

## 12. Activation and cutover order

Never run another scheduler against the same quote state while Workflow 01 is active.

Recommended order:

1. Back up PostgreSQL, n8n data, quote-data, and the external secret record containing `N8N_ENCRYPTION_KEY`.
2. Disable the previous quote scheduler.
3. Confirm the bridge has `activeJobs: 0`.
4. Import all workflows inactive.
5. Verify the two credential names and workflow references in n8n.
6. Activate `VQD | 99 Workflow Error`.
7. Activate `VQD | 02 Job Monitor`.
8. Activate `VQD | 03 Public Health`.
9. Run `VQD | 00 Startup Reconciliation` manually once.
10. Capture its returned bridge job ID and wait for a terminal state through Workflow 12 or the bridge ledger.
11. Run `VQD | 11 Operator Coverage` as the non-publication smoke test.
12. Activate `VQD | 01 Five Minute Quote Cycle` only after reconciliation and coverage succeed.
13. Activate `VQD | 12 Operator Job Status`.
14. Activate `VQD | 11 Operator Coverage`.
15. Activate `VQD | 10 Operator Force Delivery` last.

Workflow 00 has no automatic startup trigger. A container restart does not execute it automatically; run it deliberately after a cutover that requires reconciliation.

---

## 13. Operator calls

Use production webhook URLs only after the workflows are active.

### Coverage

```bash
curl --fail-with-body \
  -X POST "$WEBHOOK_URL/webhook/vqd/operator/coverage" \
  -H "X-VQD-Operator-Token: $N8N_OPERATOR_TOKEN" \
  -H "Content-Type: application/json" \
  --data "{\"requestId\":\"$(uuidgen | tr '[:upper:]' '[:lower:]')\"}"
```

### Force delivery

```bash
curl --fail-with-body \
  -X POST "$WEBHOOK_URL/webhook/vqd/operator/force-delivery" \
  -H "X-VQD-Operator-Token: $N8N_OPERATOR_TOKEN" \
  -H "Content-Type: application/json" \
  --data "{\"requestId\":\"$(uuidgen | tr '[:upper:]' '[:lower:]')\"}"
```

Force delivery is a real side effect and must not be used for routine health testing.

### Job status

```bash
curl --fail-with-body \
  "$WEBHOOK_URL/webhook/vqd/operator/jobs/$JOB_ID" \
  -H "X-VQD-Operator-Token: $N8N_OPERATOR_TOKEN"
```

A submitted job is complete only when `status` is one of:

```text
succeeded
failed
interrupted
```

---

## 14. Monitoring and truthful health

### Bridge liveness

`GET /healthz` proves only that the bridge process is alive and reports its active-job count. It does not prove Twitch access, transcription, quote quality, rendering, delivery, or public service health.

### Job Monitor

Workflow 02 preserves counts and five bounded recent rows. Investigate any non-zero `failed` or `interrupted` count. A `succeeded` job proves command exit, not necessarily that qualifying quote material existed.

### Public domain health

Workflow 03 is the domain-health check. `quote-public` considers heartbeat age, watched-streamer configuration, provider configuration, image data, storage reserve, and volume/card state. Telegram configuration is not the sole determinant of public-service health.

### No built-in alert destination

The n8n workflows record failures and summaries but do not send email, Slack, Telegram, or another alert. Add an ops destination only as a separate credential/workflow; never reuse the publishing/notification destination as a silent fallback.

---

## 15. Failure matrix

| Boundary | Durable state | Automatic retry? | Can publish a deck? | Recovery evidence |
|---|---|---:|---:|---|
| n8n cannot reach bridge | failed n8n execution | node retry, bounded | No | bridge/network restored |
| bridge already busy | existing queued/running job | next schedule/idempotent call | Existing job only | terminal bridge job state |
| bridge restarts mid-job | `interrupted` | next normal cycle may reconcile work | No new authorization from interrupted job | persistent queue/state plus new job |
| Twitch discovery fails | worker error/state | bounded next cycle | Existing authorized deck only | successful source poll |
| audio download fails | retryable work/error | bounded | No affected card | valid cached/new audio |
| transcription lacks words | failed/held candidate | by cause | No affected card | usable timestamped words |
| model proposes paraphrase | terminal candidate rejection | No | No affected card | new evidence/candidate |
| speaker is ambiguous | held/rejected candidate | only with new evidence | No affected card | roster-backed speaker proof |
| audit missing or malformed | batch ineligible | rebuild audit | No affected batch | valid passing audit |
| duplicate/posted quote | terminal exclusion | No | No duplicate card | different transcript evidence |
| image unavailable | hold | bounded | No affected card | suitable verified image |
| render count mismatch | candidate deck rejected | rebuild by cause | No | matching expected/rendered count |
| deck fingerprint mismatch | public service rejects | rebuild/reauthorize | No mismatched bytes | exact stored fingerprint |
| Telegram fails after deck authorization | pending notification | Yes, independently | Deck may already be available | provider response and persisted retry state |
| job succeeded with no qualifying quotes | legitimate empty result only if measured | next source cycle | No new deck required | funnel/coverage evidence |

---

## 16. Backup and restore

Back up all three volumes and the encryption key. A quote-data backup without n8n state loses orchestration history; a PostgreSQL backup without `N8N_ENCRYPTION_KEY` loses usable credentials.

### Pre-backup quiescence

```bash
docker-compose stop n8n
```

Confirm no active core job:

```bash
docker-compose exec -T quote-core python -c \
  "import json,urllib.request; p=json.load(urllib.request.urlopen('http://127.0.0.1:8090/healthz')); assert p['activeJobs']==0,p"
```

Then stop core/public before copying quote-data:

```bash
docker-compose stop quote-core quote-public
```

Dump PostgreSQL while it is running:

```bash
docker-compose exec -T postgres sh -c \
  'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' \
  > n8n.pgcustom
```

Stop PostgreSQL and archive named volumes. Confirm actual volume names first:

```bash
docker volume ls --filter label=com.docker.compose.project=valorant-quote-bot
```

Archive `valorant-quote-bot_n8n-data` and `valorant-quote-bot_quote-data` to storage outside the repository. Store the matching encryption key and other secrets separately in a secret manager. Do not archive `.env` as ordinary project data.

### Restore rules

1. Take a rescue backup before destructive restore.
2. Stop the stack.
3. Restore n8n-data and quote-data from the same backup epoch.
4. Start PostgreSQL and restore `n8n.pgcustom` with `pg_restore --clean --if-exists`.
5. Restore the exact matching `N8N_ENCRYPTION_KEY` before starting n8n.
6. Start core/public/n8n with schedules inactive.
7. Verify credentials, bridge jobs, worker state, latest-deck fingerprint, and `/status.json`.
8. Run manual startup reconciliation and coverage.
9. Reactivate the five-minute schedule last.

---

## 17. Rollback

1. Deactivate `VQD | 01 Five Minute Quote Cycle` first.
2. Deactivate operator mutation webhooks.
3. Let an active core job finish, or explicitly accept an `interrupted` result before stopping core.
4. Take a rescue backup of the new state.
5. Stop the new stack.
6. Restore the previous code/image and its matching database, quote-data, n8n-data, and encryption key if schemas or encrypted credentials changed.
7. Verify the previous service in isolation.
8. Re-enable the previous scheduler only after proving n8n can no longer submit jobs.

Never allow two schedulers to write the same queue/state concurrently.

---

## 18. Security model and known hardening gaps

### Implemented controls

- n8n and quote-public bind to loopback by default.
- PostgreSQL and quote-core are not host-published.
- Bridge mutations accept only three fixed operations.
- Bridge credentials are imported into n8n’s encrypted credential store.
- Provider credentials do not appear in workflow JSON.
- n8n diagnostics, personalization, and community packages are disabled.
- n8n file access to its own files is blocked.
- Bridge request bodies/headers are not written as ordinary access logs.
- Operator job status is sanitized before webhook response.
- Core runs non-root with Tini process reaping.

### Gaps to account for

- `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` is required by the current `$env` expressions, so anyone allowed to edit/run arbitrary Code nodes must be treated as an administrator.
- `quote-public` inherits the shared worker environment, including provider credentials and `QUOTE_CORE_TOKEN`, although serving status/decks does not need every secret. Split its environment before Internet exposure.
- Services share one default network; there is no separate data/control/public network segmentation.
- Internal bridge HTTP is unencrypted and relies on private networking plus bearer auth.
- No container `read_only`, capability drop, `no-new-privileges`, PID, CPU, or memory limits are declared.
- Bridge job rows and logs have no retention policy.
- Image tags are pinned by version but not immutable digest.
- The public and n8n services lack Compose health checks.

Do not expose n8n directly to the Internet without TLS, reverse-proxy controls, strong user authentication, and restricted editor membership.

---

## 19. Troubleshooting

| Symptom | Check |
|---|---|
| `quote-core` will not become healthy | token length, `/data` ownership, SQLite errors, port `8090`, `docker-compose logs quote-core` |
| Bridge returns `401` | `VQD Bridge Internal` header/value versus `QUOTE_CORE_TOKEN` |
| Bridge returns `400` | exact-key schema, operation args, request size, job ID, idempotency conflict |
| Bridge returns `409` | another job is queued/running; query its job ID rather than resubmitting forcefully |
| n8n webhook returns unauthorized | `X-VQD-Operator-Token` credential/reference and workflow activation |
| Schedule never fires | Workflow 01 active state and `Europe/London` timezone |
| Startup reconciliation never runs | expected: Workflow 00 is manual only |
| Job becomes `interrupted` | bridge restarted while the job was queued/running |
| Job `failed` | sanitized Workflow 12 response, then private bridge logs under quote-data |
| `/status.json` says `ok:false` | `missingConfig`, heartbeat, storage, volume status/counts, watched streamers |
| `/healthz` is `503` | same domain-health fields; bridge liveness is a separate route |
| `/latest` is `404` | no authorized deck, missing file, unsafe path/symlink, or fingerprint mismatch |
| Core health is green but quotes fail | expected possibility; bridge liveness does not test Twitch, providers, images, rendering, or delivery |
| n8n imports but credentials fail | stable encryption key, credential IDs, bootstrap result, PostgreSQL continuity |
| Duplicate cycles appear | compare five-minute idempotency bucket and ensure only one scheduler is active |
| No cards but jobs succeed | run coverage and inspect discovery -> transcript -> attribution -> audit -> image -> render funnel; do not infer legitimate silence from exit code alone |

---

## 20. Acceptance gates

A production-ready claim requires all of these, in order:

1. Workflow generator writes exactly eight secret-free exports.
2. Checked-in JSON matches generator output.
3. Bootstrap imports both credentials and all workflows into n8n `2.38.7`.
4. Imports remain inactive.
5. Credential references resolve by deterministic ID.
6. Bridge auth, schema rejection, idempotency conflict, busy response, and status reads pass.
7. Child process-group termination and restart recovery pass.
8. PostgreSQL, quote-core, quote-public, and n8n start in a disposable Compose project.
9. Manual coverage job reaches `succeeded` without external publication.
10. n8n restart preserves workflows, credentials, and execution history.
11. Bridge restart converts an abandoned test job to `interrupted` without duplicate work.
12. Public health fails closed on an `ok:false` payload.
13. Candidate render fails closed on empty/malformed/count-mismatched input.
14. Backup and restore recover credentials with the matching encryption key.
15. Cutover proves only one scheduler can submit against production state.
16. A real qualifying cycle produces a verified deck and `/latest` serves the exact authorized fingerprint.

### Current evidence boundary

Repository-grounded checks completed during preparation of this document:

- workflow generation produced eight exports;
- generated exports matched the generator during the audit;
- workflow/node IDs were unique during the audit;
- `node --check n8n/bootstrap.mjs` passed;
- focused bridge/n8n/public-cycle tests previously passed (`47 passed`);
- subsequent n8n/bootstrap/scope checks passed (`9 passed`);
- `docker-compose config --quiet` passed with Docker Compose available;
- Docker daemon responded.

Not proved:

- a fresh n8n CLI import inside the final Compose stack;
- workflow activation and real webhook routing;
- disposable-stack restart recovery;
- backup/restore execution;
- end-to-end cycle and `/latest` readback;
- any production deployment.

The last full Python regression run before the request was narrowed to this document reported `1747 passed`, `14 failed`, and `2 skipped`; the remaining failures were test-fixture/state admission failures, and no later full-suite pass is claimed here. No external publication was performed.

Therefore this document is an exact implementation handoff, not production-delivery proof.

---

## 21. One-item definition of done

The quote bot is fully working only when one real source item is discovered, persisted, downloaded, transcribed with usable word timestamps, proposed by the model, reconstructed from transcript words, correctly attributed, editorially admitted, audited, deduplicated, enriched with the correct non-repeated image, rendered into a schema-valid count-matching deck, atomically authorized with a fingerprint, served back from `/latest` as the exact authorized artifact, and accompanied by matching durable bridge, quote-state, delivery, and notification records after restart.

If any link is absent, report the exact partial state rather than “published” or “working.”
