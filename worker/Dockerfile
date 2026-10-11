FROM python:3.11-slim

# ffmpeg/ffprobe: Twitch section copy and 16 kHz chunks.
# tzdata: the 09:00-10:00 delivery window follows Europe/London across DST.
# tini: forwards Railway shutdown signals through run_batch -> yt-dlp -> ffmpeg.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       ffmpeg ca-certificates tzdata tini gosu nodejs \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --home-dir /data --no-create-home \
    --shell /usr/sbin/nologin worker

WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN chmod 755 /app/railway_entrypoint.sh

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/data \
    TZ=Europe/London \
    VQD_CLOUD=1 \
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

EXPOSE 8080

# Docker health is useful locally; Railway also probes /healthz over $PORT.
HEALTHCHECK --interval=5m --timeout=30s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:' + __import__('os').environ.get('PORT','8080') + '/healthz', timeout=10)" || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/app/railway_entrypoint.sh"]
CMD ["python", "railway_service.py", "--interval", "300"]
