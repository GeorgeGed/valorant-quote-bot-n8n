"""Worker configuration.

Every value is environment-driven so models, thresholds, and limits change
without a code release. Secrets are read from the environment only — never
logged, never written to disk, never echoed in errors.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

try:  # python-dotenv is convenient locally and absent in some images.
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover - optional dependency
    pass


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def _str(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _bool(name: str, default: bool = False) -> bool:
    raw = _str(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass
class Config:
    # --- credentials -------------------------------------------------------
    openai_api_key: str = field(default_factory=lambda: _str("OPENAI_API_KEY"))
    anthropic_api_key: str = field(default_factory=lambda: _str("ANTHROPIC_API_KEY"))
    twitch_client_id: str = field(default_factory=lambda: _str("TWITCH_CLIENT_ID"))
    twitch_client_secret: str = field(default_factory=lambda: _str("TWITCH_CLIENT_SECRET"))

    # --- models ------------------------------------------------------------
    transcribe_backend: str = field(
        default_factory=lambda: _str("TRANSCRIBE_BACKEND", "openai")
    )
    # whisper-1, not gpt-4o-transcribe. The desk needs WORD TIMESTAMPS: every quote is verified
    # verbatim against the transcript and every card carries a Twitch link to the second it was said.
    # gpt-4o-transcribe refuses `response_format: verbose_json`, so it returns text with no word times
    # and the run ends with zero words and no error worth reading — which is exactly what a local run
    # did while the Cloud Run job worked, because the job sets this variable and the default was wrong.
    transcribe_model: str = field(
        default_factory=lambda: _str("OPENAI_TRANSCRIBE_MODEL", "whisper-1")
    )
    local_whisper_model: str = field(
        default_factory=lambda: _str("LOCAL_WHISPER_MODEL", "small")
    )
    quote_backend: str = field(default_factory=lambda: _str("QUOTE_BACKEND", "openai"))
    quote_model: str = field(
        default_factory=lambda: _str("OPENAI_QUOTE_MODEL", "gpt-4o-2024-08-06")
    )
    anthropic_quote_model: str = field(
        default_factory=lambda: _str("ANTHROPIC_QUOTE_MODEL", "claude-sonnet-4-5")
    )

    # --- dashboard ---------------------------------------------------------
    dashboard_base_url: str = field(
        default_factory=lambda: _str("DASHBOARD_BASE_URL", "http://localhost:3000").rstrip("/")
    )
    ingest_secret: str = field(default_factory=lambda: _str("DASHBOARD_INGEST_SECRET"))

    # --- discovery / limits ------------------------------------------------
    streamers_fallback: str = field(default_factory=lambda: _str("TWITCH_STREAMERS"))
    lookback_hours: int = field(default_factory=lambda: _int("LOOKBACK_HOURS", 30))
    max_quotes_per_vod: int = field(default_factory=lambda: _int("MAX_QUOTES_PER_VOD", 12))
    # Editorial policy. Streamers swear constantly, and refusing those quotes
    # threw away more candidates than every other filter combined, so this
    # defaults on. Slurs and harassment are blocked separately and always.
    profanity_allowed: bool = field(default_factory=lambda: _bool("PROFANITY_ALLOWED", True))
    max_proposals_per_chunk: int = field(
        default_factory=lambda: _int("MAX_PROPOSALS_PER_CHUNK", 8)
    )
    # WHOSE VOICE IS WORTH MORE ROOM.
    #
    # George, 27 September 2026: "i want you to weigh fns' voice higher than anybody elses - his quotes
    # perform the best and i believe we are missing key quotes from him ... everybody else is good to keep,
    # so we just end up with more quotes". So this is not a share of a fixed pot: a weighted speaker gets a
    # bigger per-VOD cap and more proposals per window, and their rank is lifted so they sort first. Nobody
    # else loses a card. Format: "gofns:1.5,sideshow:1.2".
    speaker_weights: str = field(
        default_factory=lambda: _str("VQD_SPEAKER_WEIGHTS") or "gofns:1.5"
    )
    min_transcript_match: float = field(
        default_factory=lambda: _float("MIN_TRANSCRIPT_MATCH", 0.86)
    )
    max_vod_duration_hours: float = field(
        default_factory=lambda: _float("MAX_VOD_DURATION_HOURS", 12)
    )
    max_vods_per_run: int = field(default_factory=lambda: _int("MAX_VODS_PER_RUN", 20))
    worker_concurrency: int = field(default_factory=lambda: _int("WORKER_CONCURRENCY", 1))
    transcript_retention_days: int = field(
        default_factory=lambda: _int("TRANSCRIPT_RETENTION_DAYS", 30)
    )
    download_timeout_seconds: int = field(
        default_factory=lambda: _int("DOWNLOAD_TIMEOUT_SECONDS", 7200)
    )

    # --- audio -------------------------------------------------------------
    chunk_seconds: int = field(default_factory=lambda: _int("CHUNK_SECONDS", 1170))
    chunk_overlap_seconds: int = field(
        default_factory=lambda: _int("CHUNK_OVERLAP_SECONDS", 15)
    )

    # --- schedule ----------------------------------------------------------
    schedule_time: str = field(default_factory=lambda: _str("SCHEDULE_TIME", "23:00"))
    schedule_timezone: str = field(
        default_factory=lambda: _str("SCHEDULE_TIMEZONE", "Europe/London")
    )
    schedule_enabled: bool = field(default_factory=lambda: _bool("SCHEDULE_ENABLED", False))

    # --- delivery ----------------------------------------------------------
    delivery_destination: str = field(
        default_factory=lambda: _str("DELIVERY_DESTINATION", "dashboard")
    )
    slack_webhook_url: str = field(default_factory=lambda: _str("SLACK_WEBHOOK_URL"))
    discord_webhook_url: str = field(default_factory=lambda: _str("DISCORD_WEBHOOK_URL"))

    # --- safety ------------------------------------------------------------
    speaker_confidence_default: float = field(
        default_factory=lambda: _float("SPEAKER_CONFIDENCE_DEFAULT", 0.72)
    )
    work_dir: str = field(default_factory=lambda: _str("WORK_DIR", "/tmp/vqd"))

    @property
    def ingest_url(self) -> str:
        return f"{self.dashboard_base_url}/api/ingest"

    def fallback_streamers(self) -> list[str]:
        return [s.strip().lower() for s in self.streamers_fallback.split(",") if s.strip()]

    def missing_for_discovery(self) -> list[str]:
        missing = []
        if not self.twitch_client_id:
            missing.append("TWITCH_CLIENT_ID")
        if not self.twitch_client_secret:
            missing.append("TWITCH_CLIENT_SECRET")
        return missing

    def missing_for_processing(self) -> list[str]:
        missing = []
        if self.transcribe_backend == "openai" and not self.openai_api_key:
            missing.append("OPENAI_API_KEY")
        if self.quote_backend == "openai" and not self.openai_api_key:
            missing.append("OPENAI_API_KEY")
        if self.quote_backend == "anthropic" and not self.anthropic_api_key:
            missing.append("ANTHROPIC_API_KEY")
        # Dashboard ingest is optional. The continuous worker's durable output
        # is its batch/deck files; when no secret is configured pipeline.py
        # deliberately skips DashboardClient and still completes processing.
        return sorted(set(missing))


def parse_speaker_weights(raw: str) -> dict[str, float]:
    """"gofns:1.5,sideshow:1.2" -> {"gofns": 1.5, "sideshow": 1.2}. A bad entry is skipped
    rather than raising: a typo in an env var must not stop the night's deck."""
    out: dict[str, float] = {}
    for part in str(raw or "").split(","):
        if ":" not in part:
            continue
        name, _, value = part.partition(":")
        try:
            weight = float(value)
        except ValueError:
            continue
        if name.strip() and 0.1 <= weight <= 5:
            out[name.strip().lower()] = weight
    return out


def load_config() -> Config:
    return Config()
