"""Hosted speech-to-text spend belongs in the same hard daily cap."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

from budget import BudgetExceeded, Ledger  # noqa: E402
from matching import Word  # noqa: E402
import pipeline  # noqa: E402
import transcribe  # noqa: E402
from transcribe import transcription_cost_usd  # noqa: E402


def test_direct_cost_entries_count_toward_the_daily_cap(tmp_path):
    ledger = Ledger(tmp_path / "spend.json", daily_cap_usd=15, run_cap_usd=15)

    assert ledger.record_cost("whisper-1", 1.234, kind="transcription") == 1.234

    summary = ledger.summary()
    assert summary["todayUsd"] == 1.234
    data = json.loads((tmp_path / "spend.json").read_text())
    assert data["entries"][0]["kind"] == "transcription"


def test_independent_ledgers_do_not_lose_concurrent_entries(tmp_path):
    path = tmp_path / "spend.json"
    start = threading.Barrier(32)

    def write(index: int) -> None:
        ledger = Ledger(path=path, daily_cap_usd=100)
        start.wait()
        ledger.record_cost("whisper-1", 0.001, kind=f"chunk-{index}")

    threads = [threading.Thread(target=write, args=(i,)) for i in range(32)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    entries = json.loads(path.read_text())["entries"]
    assert len(entries) == 32
    assert {entry["kind"] for entry in entries} == {
        f"chunk-{i}" for i in range(32)}


def test_known_next_cost_is_rejected_before_crossing_daily_cap(tmp_path):
    ledger = Ledger(path=tmp_path / "spend.json", daily_cap_usd=1.0)
    ledger.record_cost("whisper-1", 0.95, kind="transcription")

    with pytest.raises(BudgetExceeded):
        ledger.check(additional_cost_usd=0.06)


def test_whisper_cost_uses_provider_minutes(monkeypatch):
    monkeypatch.setenv("TRANSCRIBE_USD_PER_MINUTE", "0.006")
    assert transcription_cost_usd(600) == 0.06


def test_successful_hosted_chunk_is_recorded_in_shared_ledger(monkeypatch):
    calls = []

    class FakeLedger:
        def record_cost(self, model, cost, kind):
            calls.append((model, cost, kind))

    monkeypatch.setattr(transcribe, "default_ledger", lambda: FakeLedger(),
                        raising=False)
    words = [Word("hello", 1800.0, 1800.5), Word("world", 2399.5, 2400.0)]

    transcribe.record_hosted_transcription_cost("whisper-1", words)

    assert calls == [("whisper-1", 0.06, "transcription")]


def test_hosted_cost_uses_full_uploaded_audio_duration(monkeypatch):
    calls = []

    class FakeLedger:
        def record_cost(self, model, cost, kind="model", run_id=""):
            calls.append((model, cost, kind))

    monkeypatch.setattr(transcribe, "default_ledger", lambda: FakeLedger())
    monkeypatch.setenv("TRANSCRIBE_USD_PER_MINUTE", "0.006")
    words = [Word("hello", 100.0, 101.0), Word("bye", 159.0, 160.0)]
    transcribe.record_hosted_transcription_cost(
        "whisper-1", words, billed_duration_seconds=600)

    assert calls == [("whisper-1", 0.06, "transcription")]


def test_successful_empty_word_response_still_records_audio_cost(monkeypatch):
    calls = []

    class FakeLedger:
        def record_cost(self, model, cost, kind="model", run_id=""):
            calls.append((model, cost, kind))

    monkeypatch.setattr(transcribe, "default_ledger", lambda: FakeLedger())
    monkeypatch.setenv("TRANSCRIBE_USD_PER_MINUTE", "0.006")
    transcribe.record_hosted_transcription_cost(
        "whisper-1", [], billed_duration_seconds=600)

    assert calls == [("whisper-1", 0.06, "transcription")]


def test_pipeline_passes_measured_chunk_duration_to_billing():
    import inspect
    source = inspect.getsource(pipeline.transcribe_chunks)
    assert "duration_seconds=chunk.duration_seconds" in source


def test_pipeline_assigns_quote_selection_run_id_before_work():
    import inspect
    source = inspect.getsource(pipeline.main)
    assert "set_run_id(selection_run_id)" in source
    assert source.index("set_run_id(selection_run_id)") < source.index("process_vod(")


def test_openai_transcribe_records_cost_before_returning():
    import inspect
    source = inspect.getsource(transcribe.transcribe_chunk_openai)
    assert "additional_cost_usd=transcription_cost_usd(" in source
    assert source.index("additional_cost_usd") < source.index("path.open")
    assert "record_hosted_transcription_cost(" in source
    assert "billed_duration_seconds=billed_duration_seconds" in source
    assert source.index("record_hosted_transcription_cost") < source.index(
        "return text, words")
