"""The desk's video sources, in one place for both halves of the desk.

George's Mac fetches the audio (YouTube refuses Google Cloud), and the 05:30 and
daytime Cloud Run runs cut the cards. They used to keep two copies of the list,
VQD_CLIP_CHANNELS in the Mac's code default and the same string in the job's
env, and a source added to one and not the other was either fetched and never
read or read and never fetched. config/video_sources.json is now the list:

    {"sources": [
       {"platform": "youtube", "handle": "ValoCook"},
       {"platform": "youtube", "handle": "TenZ", "owner": "TenZ"},
       {"platform": "twitchclips", "handle": "gofns", "owner": "FNS"}
    ]}

platform  youtube | tiktok | twitchclips | kick
handle    as it appears in the source's URL
owner     the ONE roster person who speaks on this source (their own channel).
          Leave it out for clip and interview channels, whose titles and
          credits name the speaker (worker/clip_subject.py).
folder    the bucket folder under youtube/ (derived; YouTube keeps the bare
          handle so the folders already in the bucket still match)
panel     true for a source where several people talk on every upload (a team
          podcast). Its titles are never read for a speaker: the upload is held
          for per-answer attribution (worker/panel_answers.py), like a presser.

VQD_CLIP_CHANNELS, when set, still overrides the folder list on either side.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "config" / "video_sources.json"
PLATFORMS = ("youtube", "tiktok", "twitchclips", "kick")
_FALLBACK = [{"platform": "youtube", "handle": h}
             for h in ("AloneVal", "ValoCook", "newsval", "alotalksesports")]


def folder_for(platform: str, handle: str) -> str:
    handle = handle.lstrip("@")
    if platform == "youtube":
        return handle
    return f"{platform}-{re.sub(r'[^A-Za-z0-9_.-]', '', handle).lower()}"


def _config_path() -> Path:
    """Which copy of the list to read.

    The Mac uploads the repo's config/video_sources.json into the bucket next to the audio it fetches
    (youtube/_sources.json), and the job, which mounts that folder as VQD_YOUTUBE_INBOX, reads it from
    there. So a source added on the Mac is read by the next cloud run without a rebuild, and the image's
    own copy is only the fallback."""
    if os.environ.get("VQD_VIDEO_SOURCES_FILE"):
        return Path(os.environ["VQD_VIDEO_SOURCES_FILE"])
    inbox = os.environ.get("VQD_YOUTUBE_INBOX")
    if inbox and (Path(inbox) / "_sources.json").is_file():
        return Path(inbox) / "_sources.json"
    return CONFIG


def load(path: Path | None = None) -> list[dict]:
    """Every configured source with its folder filled in; the old four if the file is missing."""
    try:
        rows = json.loads((path or _config_path()).read_text()).get("sources") or []
    except (OSError, ValueError, AttributeError):
        rows = _FALLBACK
    out = []
    for row in rows:
        platform = str(row.get("platform") or "youtube").lower()
        handle = str(row.get("handle") or "").strip().lstrip("@")
        if platform not in PLATFORMS or not handle or row.get("disabled"):
            continue
        out.append({**row, "platform": platform, "handle": handle,
                    "folder": folder_for(platform, handle)})
    return out


def folders() -> list[str]:
    """The bucket folders the cloud reads, in priority order."""
    env = os.environ.get("VQD_CLIP_CHANNELS")
    if env:
        return [c.strip() for c in env.split(",") if c.strip()]
    return [s["folder"] for s in load()]


def panels() -> set[str]:
    """Folders whose every upload is several people talking (never attributed from the title)."""
    return {s["folder"] for s in load() if s.get("panel")}


def owners() -> dict[str, str]:
    """folder -> owner handle, for sources that are one person's own channel."""
    return {s["folder"]: s["owner"] for s in load() if s.get("owner")}


def page_url(source: dict) -> str:
    """The listing page yt-dlp reads for recent uploads."""
    h = source["handle"]
    return {
        "youtube": f"https://www.youtube.com/@{h}/videos",
        "tiktok": f"https://www.tiktok.com/@{h}",
        "twitchclips": f"https://www.twitch.tv/{h}/clips?range=7d",
        "kick": f"https://kick.com/{h}/videos",
    }[source["platform"]]
