"""unattended_guard.py: guarded scheduled tasks never wait on a prompt; nothing else changes.

Run: ~/valorant-quote-bot-n8n/.venv/bin/python -m pytest ~/.claude/hooks/test_unattended_guard.py -q
"""
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("guard", Path(__file__).with_name("unattended_guard.py"))
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

M = "/Users/georgegeddes/valorant-quote-bot-n8n/board/morning"
DESK = "https://claude.ai/artifact/PDyRgGceFaN67H4ZWXagNV"


def transcript(tmp_path, first_user, later=()):
    p = tmp_path / "t.jsonl"
    lines = [{"type": "queue-operation", "operation": "enqueue"},
             {"type": "user", "isMeta": True, "message": {"content": "<local-command-caveat>"}},
             {"type": "user", "origin": {"kind": "task-notification", "subkind": "scheduled-trigger"},
              "message": {"content": first_user}},
             {"type": "user", "message": {"content": '<scheduled-task name="quote-desk-morning-refresh">'}},
             *later]
    p.write_text("\n".join(json.dumps(x) for x in lines))
    return str(p)


@pytest.fixture
def guarded(tmp_path):
    return transcript(tmp_path, '<scheduled-task name="quote-desk-morning-refresh" file="x">\nRefresh')


@pytest.fixture
def mine(tmp_path):
    # George's own session that merely TALKS about the task later on must stay unguarded.
    return transcript(tmp_path, "make sure the morning refresh never gets stuck again")


def run(event, path, tool, inp, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
        {"hook_event_name": event, "transcript_path": path, "tool_name": tool, "tool_input": inp})))
    guard.main()
    out = capsys.readouterr().out.strip()
    if not out:
        return None
    o = json.loads(out)["hookSpecificOutput"]
    return o.get("permissionDecision") or o["decision"]["behavior"]


@pytest.mark.parametrize("cmd,want", [
    (f"{M} check", "allow"),
    (f"{M} prep", "allow"),
    (f"{M} prep 2>&1", "allow"),
    (f"{M} candidates", "allow"),
    ("~/valorant-quote-bot-n8n/board/morning wait", "allow"),
    (f"{M} names '[{{\"n\":24,\"was\":\"Terka\",\"now\":\"Derke\",\"flag\":\"🇫🇮\"}}]'", "allow"),
    (f"{M} lookup Derke Chronicle", "allow"),
    (f'{M} lookup "Paper Rex" Derke', "allow"),
    (f"{M} names 'not json'", "deny"),
    ("cd ~/valorant-quote-bot-n8n && board/morning prep 2>&1", "deny"),
    (f"{M} prep | tail -40", "deny"),
    # three zsh forms that slipped through the first version (review, 14 Nov)
    (f"{M} lookup \"a'b\" ; touch X ; echo \"c'd\"", "deny"),
    (f"{M} lookup =(touch X)", "deny"),
    (f"{M} lookup *(e:'touch X':)", "deny"),
    ("cd ~/quote-board && python3 -c \"import json\"", "deny"),   # the 12-14 Nov stall
    ("cat ~/quote-board/published-date.txt", "deny"),
    (f"{M} prep; rm -rf ~/x", "deny"),
    (f"{M} prep && cat /etc/hosts", "deny"),
    (f"{M} prep | tail -5", "deny"),
    (f"{M} lookup $(whoami)", "deny"),
    (f"{M} lookup `id`", "deny"),
    (f"{M} prep > /tmp/x", "deny"),
    (f"{M}x prep", "deny"),
    (f"{M} prep\nrm x", "deny"),
])
def test_bash_in_the_guarded_task(cmd, want, guarded, monkeypatch, capsys):
    assert run("PreToolUse", guarded, "Bash", {"command": cmd}, monkeypatch, capsys) == want


PAGE = "/Users/georgegeddes/quote-board/pub/quote-desk.html"
PUB = "/Users/georgegeddes/quote-board/pub"


@pytest.mark.parametrize("inp,want", [
    ({"url": DESK, "file_path": PAGE, "root": PUB, "files": {"img/c001-0.jpg": "img/c001-0.jpg", "img/yt-a-0.jpg": None}}, "allow"),
    ({"url": DESK, "file_path": PAGE, "root": PUB, "files": [{"path": "img/c001-0.jpg"}]}, "allow"),
    ({"url": DESK, "file_path": PAGE}, "allow"),
    ({"url": DESK, "file_path": PAGE, "label": "14 Nov"}, "allow"),
    ({"url": DESK, "action": "list", "scope": "files"}, "allow"),
    ({"url": DESK, "action": "read"}, "allow"),
    ({"url": DESK, "file_path": "/x"}, "deny"),
    ({"url": DESK, "file_path": PAGE, "root": PUB}, "deny"),
    ({"url": DESK, "file_path": PAGE, "root": "/tmp", "files": {"img/c001-0.jpg": "img/c001-0.jpg"}}, "deny"),
    ({"url": DESK, "file_path": PAGE, "root": PUB, "files": {"img/c001-0.jpg": "../../.ssh/id_rsa"}}, "deny"),
    ({"url": DESK, "file_path": PAGE, "root": PUB, "files": {"index.html": "x.html"}}, "deny"),
    ({"url": DESK, "file_path": PAGE, "overwrite_unread": ["img/a.jpg"]}, "deny"),
    ({"url": DESK, "action": "open"}, "deny"),
    ({"url": DESK, "action": "pin"}, "deny"),
    ({"url": DESK + "x", "file_path": PAGE}, "deny"),
    ({"url": DESK, "capabilities": {}}, "deny"),
    ({"url": DESK, "force": True}, "deny"),
    ({"url": DESK, "action": "delete"}, "deny"),
    ({"url": "https://claude.ai/artifact/other"}, "deny"),
    ({"file_path": "/x"}, "deny"),
])
def test_artifact_in_the_guarded_task(inp, want, guarded, monkeypatch, capsys):
    assert run("PreToolUse", guarded, "Artifact", inp, monkeypatch, capsys) == want


SLUG = "b3f8bfca-d9a3-498f-a8a1-fdf560915f02"
CA = "mcp__claude-artifacts__"
IMG1 = {"as": "img/p1203-00.jpg", "path": PUB + "/img/p1203-00.jpg"}
PAGEF = {"as": "index.html", "path": PAGE}


@pytest.mark.parametrize("tool,inp,want", [
    # 3 Dec 2026: the app swapped the Artifact tool for these, and the run could not publish.
    (CA + "get_artifact", {"slug": SLUG}, "allow"),
    (CA + "get_artifact", {"slug": DESK}, "allow"),
    (CA + "list_files", {"slug": SLUG}, "allow"),
    (CA + "guide", {"topic": "pages"}, "allow"),
    (CA + "publish_files", {"slug": SLUG, "base_version": "v1", "files": [IMG1],
                            "remove": ["img/p1202-00.jpg"]}, "allow"),
    (CA + "publish_files", {"slug": SLUG, "base_version": "v1", "files": [IMG1, PAGEF], "label": "3 Dec"}, "allow"),
    (CA + "publish_files", {"slug": SLUG, "base_version": "v1", "files": [{**PAGEF, "uri": None}]}, "allow"),
    (CA + "publish_files", {"slug": SLUG, "base_version": "v1", "files": [], "remove": ["img/a.jpg"]}, "allow"),
    (CA + "publish_files", {"slug": SLUG, "files": [PAGEF]}, "deny"),
    (CA + "publish_files", {"slug": "other", "base_version": "v1", "files": [PAGEF]}, "deny"),
    (CA + "publish_files", {"base_version": "v1", "files": [PAGEF]}, "deny"),
    (CA + "publish_files", {"slug": SLUG, "base_version": "v1", "files": [{"as": "index.html", "path": "/etc/hosts"}]}, "deny"),
    (CA + "publish_files", {"slug": SLUG, "base_version": "v1",
                            "files": [{"as": "img/a.jpg", "path": PUB + "/../../.ssh/id_rsa"}]}, "deny"),
    (CA + "publish_files", {"slug": SLUG, "base_version": "v1", "files": [{"as": "evil.js", "path": PUB + "/evil.js"}]}, "deny"),
    (CA + "publish_files", {"slug": SLUG, "base_version": "v1", "files": [PAGEF], "mode": "replace"}, "deny"),
    (CA + "publish_files", {"slug": SLUG, "base_version": "v1", "files": [PAGEF], "title": "x"}, "deny"),
    (CA + "publish_files", {"slug": SLUG, "base_version": "v1", "files": [PAGEF], "remove": ["index.html"]}, "deny"),
    (CA + "publish_version", {"slug": SLUG, "base_version": "v1", "content": "<!DOCTYPE html>"}, "deny"),
    (CA + "edit_version", {"slug": SLUG}, "deny"),
    (CA + "delete_artifact", {"slug": SLUG}, "deny"),
    (CA + "pin_artifact", {"slug": SLUG}, "deny"),
    (CA + "declare_capabilities", {"slug": SLUG}, "deny"),
    (CA + "list_files", {"slug": "other"}, "deny"),
])
def test_claude_artifacts_in_the_guarded_task(tool, inp, want, guarded, monkeypatch, capsys):
    assert run("PreToolUse", guarded, tool, inp, monkeypatch, capsys) == want


def test_questions_and_writes_are_denied(guarded, monkeypatch, capsys):
    for tool in ("AskUserQuestion", "Write", "Edit", "EnterPlanMode", "ScheduleWakeup"):
        assert run("PreToolUse", guarded, tool, {}, monkeypatch, capsys) == "deny"


def test_harmless_tools_get_no_opinion(guarded, monkeypatch, capsys):
    for tool in ("Read", "Glob", "Grep", "ToolSearch", "mcp__ccd_turn__update_plan", "mcp__ccd_turn__wrap_up"):
        assert run("PreToolUse", guarded, tool, {"file_path": "/x"}, monkeypatch, capsys) is None


def test_everything_else_is_denied_before_it_can_raise_a_card(guarded, monkeypatch, capsys):
    # The browser and computer-use tools raise their approval card inside the tool, where
    # neither hook sees it (roster-sync-check waited a day on one, 10-11 Nov).
    for tool in ("mcp__Claude_Browser__preview_start", "mcp__computer-use__request_access",
                 "mcp__claude-in-chrome__navigate", "WebFetch", "Agent", "Skill",
                 "mcp__ca593783-0897-417c-b278-ab8779323383__mint_link", "SomeToolAddedLater"):
        assert run("PreToolUse", guarded, tool, {}, monkeypatch, capsys) == "deny"


def test_george_typing_into_the_run_lifts_the_guard(tmp_path, monkeypatch, capsys):
    t = transcript(tmp_path, '<scheduled-task name="quote-desk-morning-refresh">\nRefresh',
                   later=[{"type": "user", "origin": {"kind": "task-notification"}, "message": {"content": "<task-notification>"}},
                          {"type": "user", "origin": {"kind": "human"}, "message": {"content": "carry on, I am here"}}])
    assert run("PreToolUse", t, "Bash", {"command": "python3 -c 1"}, monkeypatch, capsys) is None


def test_a_notification_alone_does_not_lift_the_guard(tmp_path, monkeypatch, capsys):
    t = transcript(tmp_path, '<scheduled-task name="quote-desk-morning-refresh">\nRefresh',
                   later=[{"type": "user", "origin": {"kind": "task-notification"}, "message": {"content": "x"}}])
    assert run("PreToolUse", t, "Bash", {"command": "python3 -c 1"}, monkeypatch, capsys) == "deny"


def test_other_scheduled_tasks_are_untouched(tmp_path, monkeypatch, capsys):
    t = transcript(tmp_path, '<scheduled-task name="roster-sync-check">\nCheck')
    assert run("PreToolUse", t, "Bash", {"command": "python3 -c 1"}, monkeypatch, capsys) is None


def test_a_bug_in_the_guard_fails_closed_in_the_task(guarded, monkeypatch, capsys):
    def boom(*a):
        raise RuntimeError("bug")
    monkeypatch.setattr(guard, "verdict", boom)
    assert run("PermissionRequest", guarded, "Bash", {"command": "x"}, monkeypatch, capsys) == "deny"
    assert run("PreToolUse", guarded, "Bash", {"command": "x"}, monkeypatch, capsys) == "deny"


def test_a_bug_in_the_guard_stays_silent_elsewhere(mine, monkeypatch, capsys):
    monkeypatch.setattr(guard, "guarded_task", lambda p: (_ for _ in ()).throw(RuntimeError("bug")))
    assert run("PreToolUse", mine, "Bash", {"command": "x"}, monkeypatch, capsys) is None


def test_any_prompt_in_the_guarded_task_is_answered_at_once(guarded, monkeypatch, capsys):
    assert run("PermissionRequest", guarded, "WebFetch", {"url": "https://x"}, monkeypatch, capsys) == "deny"
    assert run("PermissionRequest", guarded, "Read", {"file_path": "/etc/hosts"}, monkeypatch, capsys) == "deny"
    assert run("PermissionRequest", guarded, "Bash", {"command": f"{M} stamp"}, monkeypatch, capsys) == "allow"


def test_other_sessions_are_untouched(mine, monkeypatch, capsys):
    assert run("PreToolUse", mine, "Bash", {"command": "python3 -c 1"}, monkeypatch, capsys) is None
    assert run("PermissionRequest", mine, "Bash", {"command": "rm x"}, monkeypatch, capsys) is None


def test_unreadable_transcript_is_untouched(monkeypatch, capsys):
    assert run("PreToolUse", "/nonexistent", "Bash", {"command": "python3 -c 1"}, monkeypatch, capsys) is None
