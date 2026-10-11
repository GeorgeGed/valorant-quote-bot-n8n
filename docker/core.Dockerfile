FROM python:3.11-slim

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       ffmpeg ca-certificates tzdata tini gosu nodejs wamerican \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --home-dir /data --no-create-home \
       --shell /usr/sbin/nologin worker

WORKDIR /app
COPY worker/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY worker /app/worker
COPY orchestrator /app/orchestrator
COPY config /app/config
COPY docker/core-entrypoint.sh /usr/local/bin/vqd-entrypoint
RUN chmod 755 /usr/local/bin/vqd-entrypoint

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/data \
    EDITORIAL_CONFIG_DIR=/app/config/editorial \
    TZ=Europe/London \
    VQD_CLOUD=1 \
    VQD_REPO_DIR=/app \
    VQD_DATA_DIR=/data/vqd-data \
    VQD_DB_PATH=/data/desk.db \
    DATABASE_PATH=/data/desk.db \
    VQD_WORK_DIR=/data/work \
    VQD_VOD_DATES_PATH=/data/vqd-data/vod_dates.json \
    VQD_AUDIO_CACHE_MAX_BYTES=2500000000 \
    VQD_STORAGE_MIN_FREE_BYTES=1000000000 \
    VQD_REQUIRE_AC=0 \
    BUDGET_LEDGER_PATH=/data/vqd-data/model_spend.json \
    TRANSCRIBE_BACKEND=openai \
    OPENAI_TRANSCRIBE_MODEL=whisper-1 \
    QUOTE_BACKEND=openai

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/vqd-entrypoint"]
CMD ["python", "-m", "orchestrator.bridge"]
