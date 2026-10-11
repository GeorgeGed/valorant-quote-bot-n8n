"""Cloud workers do not depend on the optional review dashboard."""

from __future__ import annotations

import sys
from pathlib import Path

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

from config import Config  # noqa: E402


def test_file_output_processing_does_not_require_dashboard_secret(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("TRANSCRIBE_BACKEND", "openai")
    monkeypatch.setenv("QUOTE_BACKEND", "openai")
    monkeypatch.delenv("DASHBOARD_INGEST_SECRET", raising=False)

    assert Config().missing_for_processing() == []
