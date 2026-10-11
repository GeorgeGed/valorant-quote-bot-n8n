#!/usr/bin/env bash
# Transcribe last night's VODs, then select quotes from each.
#
# Each VOD is a separate pipeline invocation so one failure cannot take the
# others down — the johnqt MLX repetition loop taught that. Sections are used
# on the long watchparties: a 5-hour VOD is mostly match audio, and the takes
# cluster after the games when people talk.
set -u
cd /Users/georgegeddes/valorant-quote-desk
source .venv/bin/activate
set -a; . ./.env; set +a

# Haiku: $0.06/VOD against Sonnet's $0.73. substance.py does the editorial
# rejecting in code, so the model only has to find candidates.
export QUOTE_BACKEND=anthropic
export ANTHROPIC_QUOTE_MODEL=claude-haiku-4-5

run() {                      # login  vod_id  section_start  section_duration
  local who="$1" vod="$2" start="$3" dur="$4"
  local url="https://www.twitch.tv/videos/${vod}"
  local tpath="/tmp/n-${who}-${vod}.json"
  local cpath="/tmp/c-${who}-${vod}.json"

  if [ -s "$tpath" ]; then
    echo "=== ${who} ${vod}: transcript exists, skipping ==="
  else
    echo "=== ${who} ${vod}: transcribing (${start}s +${dur}s) ==="
    python worker/pipeline.py "$url" --streamer "$who" \
      --save-transcript "$tpath" \
      --section-start "$start" --section-duration "$dur" \
      || { echo "!!! ${who} ${vod} TRANSCRIBE FAILED"; return 1; }
  fi

  echo "=== ${who} ${vod}: selecting quotes ==="
  python worker/pipeline.py "$url" --streamer "$who" --dry-run \
    --from-transcript "$tpath" --output "$cpath" \
    || { echo "!!! ${who} ${vod} SELECT FAILED"; return 1; }

  echo "=== ${who} ${vod}: done ==="
}

# login             vod          start  duration
run gofns            2861009750   1800   7200   # LEV vs G2, the elimination
run sinatraa         2860999192   1800   7200   # same match, first time on the desk
run johnqtcs         2861016850   1200   6000
run sliggytv         2861006562   1800   7200
run zellsis          2861017729   1800   7200
run ardiis           2860465554   3600   7200   # 12h VOD, take the middle

echo "ALL DONE"
ls -la /tmp/c-*.json 2>/dev/null
