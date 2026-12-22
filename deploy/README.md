# Deploy: what runs where

This folder holds a snapshot of the live setup, taken on 22 Dec 2026: the cloud settings, Mac agents and morning task that run the Quote Desk. With it, the repo has every part of the desk. It contains no secret values: the cloud specs name Secret Manager entries (`secretKeyRef`) but never contain their values.

## Google Cloud (project valbot-desk, region europe-west2)

| File | What it is |
|---|---|
| `gcp/job-quote-deck-nightly.yaml` | The deck job, `worker/nightly.py`. Image `quote-core`, built by `cloudbuild.yaml`. |
| `gcp/job-quote-desk-build.yaml` | The cloud desk build, `board/cloud_desk.py`. Image `quote-desk`, built by `cloudbuild-desk.yaml`. See `docs/cloud-desk.md`. |
| `gcp/job-quote-x-inbox.yaml` | The X video poller, `worker/x_inbox.py` (image `quote-core`). |
| `gcp/service-desk-links.yaml` | The Quote Desk Links connector, `desklinks/`. |
| `gcp/scheduler-quote-deck-0530.yaml` | The morning deck at 05:30 London. |
| `gcp/scheduler-quote-cycle-daytime.yaml` | Cycles at 02:00, 14:00, 17:00, 20:00 and 23:00 London. |
| `gcp/scheduler-quote-desk-build-20m.yaml` | The desk build every 20 minutes from 06:00 to 23:40 London. |
| `gcp/scheduler-quote-x-inbox-10m.yaml` | The X poller every 10 minutes. |

After changing a job, export its file again:

```bash
gcloud run jobs describe quote-deck-nightly --project valbot-desk --region europe-west2 --format=export > deploy/gcp/job-quote-deck-nightly.yaml
```

For services use `gcloud run services describe`. For schedulers use `gcloud scheduler jobs describe <name> --project valbot-desk --location europe-west2 --format=yaml`.

State and data are kept in Cloud Storage, not in git:

- `gs://polymarketval-quote-state` holds desk.db and the work/, youtube/ and desk/ folders.
- `gs://polymarketval-decks` holds the published decks.

## Mac

These launchd agents are installed in `~/Library/LaunchAgents/`:

| File | What it does |
|---|---|
| `mac/com.george.youtube-quote-inbox.plist` | Runs `worker/youtube_inbox.py` every 2 hours. It downloads YouTube audio, which Cloud Run cannot, into `gs://polymarketval-quote-state/youtube/`. |
| `mac/com.georgegeddes.vqd.deskopener.plist` | Runs `board/desk_opener.py` every 5 minutes. It opens the refreshed Quote Desk once each morning. |
| `mac/com.georgegeddes.vqd.morningawake.plist` | Keeps the Mac awake for about four hours from 06:50 (`caffeinate`) for the morning run. |

The two plists at the top of `deploy/` (livewatch and cloudopener) are retired. They point at the old `~/valorant-quote-desk` checkout and are not loaded.

Two pieces belong to Claude Code:

- `mac/scheduled-task-quote-desk-morning-refresh.md` is the scheduled task `quote-desk-morning-refresh`, kept at `~/.claude/scheduled-tasks/quote-desk-morning-refresh/SKILL.md`. It runs at 5 and 35 minutes past each hour from 07:05 to 10:35 London, and it publishes the morning deck to the Quote Desk page.
- `mac/claude-hooks/` is the unattended-run guard from `~/.claude/hooks/`, wired in `~/.claude/settings.json`. While that task runs, the guard lets it use only the morning script and the Quote Desk's publish tools, so the task never waits on a permission prompt.

## Not in this repo

- Secrets are kept in Secret Manager (project valbot-desk).
- The n8n workflow "VQB 09 Quote deck link" is kept in n8n Cloud.
