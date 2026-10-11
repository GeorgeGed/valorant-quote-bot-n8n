# Railway quote-desk deployment

The production quote desk runs continuously on Railway Hobby. The Mac does not
transcribe VODs; it only opens a new hosted deck when the cloud fingerprint
changes.

## Production targets

- Project: `valorant-quote-desk` (`317c961c-6b86-4300-8cf3-447639ccbfc7`)
- Service: `quote-desk-worker` (`bd899e02-ea33-4aa2-bbce-19ef3bf2cd0c`)
- Volume: `quote-desk-worker-volume` (`e8e9a98c-351e-48dc-b77b-ea1213021ead`), 5 GB at `/data`
- Public deck: <https://quote-desk-worker-production.up.railway.app/latest>
- Health: <https://quote-desk-worker-production.up.railway.app/healthz>
- Status: <https://quote-desk-worker-production.up.railway.app/status.json>

## Runtime contract

- One replica, never sleeps, `restartPolicyType=ALWAYS`.
- The network-facing worker runs as unprivileged UID 10001 after the entrypoint
  prepares the root-owned Railway volume.
- Railway gates deployments on `/healthz` for up to 300 seconds; stale or
  missing heartbeats return 503.
- `TZ=Europe/London`; one deck is assembled during the 09:00–10:00 local
  delivery window. The overnight cutoff is anchored to that morning and bounded
  by the previous deck watermark, so a late recovery neither loses early-evening
  batches nor re-offers cards already reviewed.
- OpenAI `whisper-1` replaces Apple MLX in Linux. Transcription and selection
  both count against `DAILY_BUDGET_USD=15`.
- `/data` persists SQLite, state, audio cache, transcripts, candidate batches,
  and decks. Same-volume audio uses hard links rather than duplicate copies;
  successful jobs release their cache key immediately. The remaining cache is
  capped at 2.5 GB. A volume-wide admission lock serializes cross-volume copies
  and refuses any copy that would breach the 1 GB reserve; refused VODs stay
  durably queued on a visible five-minute storage hold while pressure cleanup
  runs every minute. The 48-hour age policy remains a backstop. Work files are
  pruned after 72 hours, old decks after 14 days, image API results after 8 days,
  raw photos after 14 days, and embedded card crops after 3 days; `used.json`
  rotation history remains.
- `/healthz` and `/status.json` expose `storageOk`, `storageFreeBytes`,
  `storageCapacityBytes`, and any active `storageHold`; low storage is unhealthy
  even with a fresh heartbeat.
- Budget exhaustion leaves the current VOD in the durable queue until the next
  UTC day instead of classifying it as skipped.
- Telegram receives the finished `/latest` link. Responses carry
  `X-Robots-Tag: noindex, nofollow, noarchive`. On this Mac,
  `com.georgegeddes.vqd.cloudopener` checks every five minutes, validates the
  HTML response, and opens each changed SHA-256 fingerprint once in Google
  Chrome.
- The old local `com.georgegeddes.vqd.livewatch` and VQD watchdogs are unloaded
  or paused to prevent duplicate transcription.

## Required Railway variables

Set these in Railway; never commit their values:

- `OPENAI_API_KEY`
- `TWITCH_CLIENT_ID`
- `TWITCH_CLIENT_SECRET`
- `FLICKR_API_KEY`
- `TELEGRAM_BOT_TOKEN`
- `VQD_TELEGRAM_CHAT_ID`
- `TWITCH_STREAMERS`

The Dockerfile pins non-secret backend, timezone, persistence, and model
defaults. Railway additionally sets the roster, 40-candidate cap, and $15 daily
cap explicitly.

## Read-only checks

Run from `worker/`, which is linked to the production service:

```bash
railway deployment list --json
railway logs --lines 100
railway volume list --json
curl -fsS https://quote-desk-worker-production.up.railway.app/status.json
```

`status.json` distinguishes live, queued, processed, and deck state. During a
long VOD, `heartbeat` must keep advancing even if `lastPoll` does not.

## Deploy

Run the full worker suite first. Upload `worker/` as the build root:

```bash
cd ~/valorant-quote-desk
source .venv/bin/activate
python -m pytest worker/ -q -p no:randomly
cd worker
railway up . --path-as-root --service bd899e02-ea33-4aa2-bbce-19ef3bf2cd0c --detach --json
```

Do not redeploy while a paid transcription is running unless the change fixes a
production blocker; the transcript is persisted only after all chunks finish.
