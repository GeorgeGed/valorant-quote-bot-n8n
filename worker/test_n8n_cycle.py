"""Contract tests for the n8n-owned one-shot watcher cycle."""

from __future__ import annotations

import live_watch as lw


def test_orchestration_cycle_runs_every_required_stage_in_safe_order(monkeypatch):
    events: list[str] = []
    state: dict = {}
    client = object()

    monkeypatch.setenv("VQD_CLOUD", "1")
    monkeypatch.setattr(lw, "write_heartbeat", lambda *_a, **_k: events.append("heartbeat"))
    monkeypatch.setattr(lw, "retry_cloud_notification", lambda *_a: events.append("notification"))
    monkeypatch.setattr(lw, "catch_up", lambda *_a: events.append("startup-catch-up") or ["FNS"])
    monkeypatch.setattr(lw, "catch_up_if_poll_gap", lambda *_a: events.append("gap-catch-up") or [])
    monkeypatch.setattr(lw, "maintain_wake_assertion", lambda *_a: events.append("wake"))
    monkeypatch.setattr(lw, "open_pending_deck", lambda *_a: events.append("pending-deck"))
    monkeypatch.setattr(lw, "tick", lambda *_a: events.append("detect") or ["johnqt"])
    monkeypatch.setattr(lw, "clip_prepass_due", lambda *_a: True)
    monkeypatch.setattr(lw, "run_clip_prepass", lambda *_a: events.append("clips") or [])
    monkeypatch.setattr(lw, "drain_queue", lambda *_a: events.append("drain") or ["TenZ"])
    monkeypatch.setattr(lw, "deliver", lambda *_a: events.append("deliver") or None)
    monkeypatch.setattr(lw, "retry_failed", lambda *_a: events.append("retry") or [])

    result = lw.run_orchestration_cycle(client, state, settle_minutes=0)

    assert events == [
        "heartbeat",
        "notification",
        "startup-catch-up",
        "wake",
        "pending-deck",
        "detect",
        "clips",
        "drain",
        "deliver",
        "retry",
    ]
    assert result["caughtUp"] == ["FNS"]
    assert result["detected"] == ["johnqt"]
    assert result["processed"] == ["TenZ"]
    assert result["retried"] == []
    assert result["errors"] == []
    assert "gap-catch-up" not in events


def test_cycle_once_cli_prints_machine_readable_result(monkeypatch, capsys):
    monkeypatch.setenv("TWITCH_CLIENT_ID", "test-id")
    monkeypatch.setenv("TWITCH_CLIENT_SECRET", "test-secret")
    monkeypatch.setattr(lw, "TwitchClient", lambda *_a: object())
    monkeypatch.setattr(lw, "load_state", lambda: {"queue": []})
    monkeypatch.setattr(
        lw,
        "run_orchestration_cycle",
        lambda *_a, **_k: {
            "caughtUp": [],
            "detected": ["FNS"],
            "processed": [],
            "retried": [],
            "errors": [],
        },
    )
    monkeypatch.setattr("sys.argv", ["live_watch.py", "--cycle-once"])

    assert lw.main() == 0
    assert capsys.readouterr().out.strip() == (
        '{"caughtUp": [], "detected": ["FNS"], "errors": [], '
        '"processed": [], "retried": []}'
    )
