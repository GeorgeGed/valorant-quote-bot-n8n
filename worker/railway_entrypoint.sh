#!/bin/sh
set -eu

# Railway mounts the volume only at runtime. Create every persistent location
# here, not in Docker build steps where /data is still the image filesystem.
mkdir -p \
  /data/work \
  /data/vqd-data/batches \
  /data/vqd-clips \
  /data/.cache/vqd-audio

# Railway volumes are mounted root-owned. Drop privileges after making the
# persistent tree writable, so network-facing HTTP and media tools never run
# as root.
chown -R worker:worker /data
exec gosu worker "$@"
