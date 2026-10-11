"""Digest notifications.

Never includes transcripts, quotes, or configuration values — only counts and a
link back to the private dashboard. Nothing is ever posted to X from here.
"""

from __future__ import annotations

import logging

import requests

log = logging.getLogger("vqd.notify")


def build_message(dashboard_url: str, summary: dict) -> str:
    status = summary.get("status", "unknown")
    lines = [
        f"Valorant Quote Desk — nightly run {status}",
        f"VODs processed: {summary.get('processed', 0)} of {summary.get('discovered', 0)} discovered",
        f"Candidates awaiting review: {summary.get('candidates', 0)}",
        f"Hours processed: {summary.get('hours', 0):.1f}",
    ]
    if summary.get("failed"):
        lines.append(f"Failed VODs: {summary['failed']}")
    lines.append(f"Review queue: {dashboard_url}")
    return "\n".join(lines)


def send_digest(cfg, destination: str, summary: dict) -> tuple[bool, str | None]:
    """Send the digest. Returns (ok, sanitized_error)."""
    message = build_message(cfg.dashboard_base_url, summary)

    try:
        if destination == "slack":
            if not cfg.slack_webhook_url:
                return False, "SLACK_WEBHOOK_URL not configured"
            resp = requests.post(cfg.slack_webhook_url, json={"text": message}, timeout=20)
            return (resp.status_code < 300), (
                None if resp.status_code < 300 else f"slack returned HTTP {resp.status_code}"
            )

        if destination == "discord":
            if not cfg.discord_webhook_url:
                return False, "DISCORD_WEBHOOK_URL not configured"
            resp = requests.post(cfg.discord_webhook_url, json={"content": message}, timeout=20)
            return (resp.status_code < 300), (
                None if resp.status_code < 300 else f"discord returned HTTP {resp.status_code}"
            )

        if destination == "email":
            return False, "email delivery is not configured yet"

        return True, None  # dashboard-only: the batch is already delivered
    except requests.RequestException as exc:
        return False, f"notification failed: {type(exc).__name__}"
