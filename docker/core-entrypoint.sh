#!/bin/sh
set -eu

mkdir -p \
  /data/work \
  /data/vqd-data/batches \
  /data/vqd-data/orchestrator/logs \
  /data/vqd-clips \
  /data/.cache/vqd-audio
chown -R worker:worker /data
exec gosu worker "$@"
