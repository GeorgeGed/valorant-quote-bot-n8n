#!/usr/bin/env python3
"""Never let an unattended scheduled task wait on a permission prompt.

Wired in ~/.claude/settings.json (through unattended_guard.sh, which fails closed
if Python itself cannot run) as a PreToolUse hook on every tool and a
PermissionRequest hook. It acts ONLY inside the scheduled tasks named in GUARDED,
recognised by the first user message of the session transcript, which the app
writes as <scheduled-task name="...">, and only until George types into that
session himself. In every other session it prints nothing, so George's own
sessions prompt exactly as before.

Why: every quote-desk morning run from 12 to 14 Nov 2026 stalled for hours on
one prompt (a `python3 -c` the run improvised to look inside desk-data.json).
Nobody is at the Mac at 07:05, the run waits forever, and a running task also
blocks the later retries. Some tools (browser, computer use) even raise their
approval card inside the tool where no hook sees it. So inside a guarded task
this is an allowlist:
  * Bash: only the morning script, in a strict grammar;
  * Artifact: only read/list/publish of the Quote Desk from ~/quote-board/pub;
  * claude-artifacts (the Artifact tool's replacement from 3 Dec 2026): only
    get_artifact/list_files/guide, and publish_files of the Quote Desk with every
    file from ~/quote-board/pub (the page as index.html, photos as img/*.jpg);
  * Read, Glob, Grep, ToolSearch, TodoWrite and the turn tools: no opinion;
  * everything else is denied at once with a reason, so the run carries on
    (or stops and reports) instead of waiting.
PermissionRequest: anything that would still raise a prompt is answered now.
"""
import json
import re
import sys

GUARDED = {"quote-desk-morning-refresh"}
DESK = "https://claude.ai/artifact/PDyRgGceFaN67H4ZWXagNV"
SLUG = "b3f8bfca-d9a3-498f-a8a1-fdf560915f02"
CA = "mcp__claude-artifacts__"
CA_READ = {CA + "get_artifact", CA + "list_files"}
CA_PUBLISH_KEYS = {"slug", "base_version", "files", "remove", "label"}
PUB = "/Users/georgegeddes/quote-board/pub"
PAGE = PUB + "/quote-desk.html"
CMD = "/Users/georgegeddes/valorant-quote-bot-n8n/board/morning"
_WORD = r"[A-Za-z0-9._-]{1,32}"
_PHRASE = r"\"[A-Za-z0-9 ._'-]{1,40}\""
MORNING = re.compile(
    r"^(?:/Users/georgegeddes|~)/valorant-quote-bot-n8n/board/morning "
    rf"(?:check|prep|wait|stamp|candidates|help|lookup(?: (?:{_WORD}|{_PHRASE})){{1,12}}|names '(?P<json>[^']*)')"
    r"(?: 2>&1)?$")
PASS = {"Read", "Glob", "Grep", "ToolSearch", "TodoWrite"}
PUBLISH_KEYS = {"action", "url", "file_path", "root", "files", "label", "title", "description"}
IMG = re.compile(r"^img/[A-Za-z0-9_-]+\.jpg$")
HINT = ("This is the unattended morning refresh: nobody can approve anything, so this was denied. "
        f"Only `{CMD} <check|prep|wait|stamp|candidates|lookup|names>` and get_artifact, list_files and "
        "publish_files of the Quote Desk may run. If you needed this, you did not: carry on with the steps, or stop "
        "and report what you could not do. (George: to work in this run yourself, just type a message.)")
RETRY = (f"Run it again exactly as `{CMD} <subcommand> [args]`: absolute path, nothing before or after "
         "it, no pipe, redirect, timeout or cd. lookup takes plain names (quote a name with spaces in "
         "double quotes); names takes one single-quoted JSON list.")


def guarded_task(transcript_path):
    """The guarded task's name, or None. None once George has typed into the session."""
    name = None
    try:
        with open(transcript_path, encoding="utf-8") as f:
            for i, line in enumerate(f):
                if name is None and i > 60:
                    return None
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("type") != "user" or e.get("isMeta"):
                    continue
                if name is None:
                    c = (e.get("message") or {}).get("content")
                    if isinstance(c, list):
                        c = " ".join(b.get("text", "") for b in c if isinstance(b, dict))
                    m = re.match(r'\s*<scheduled-task name="([^"]+)"', c or "")
                    if not m or m.group(1) not in GUARDED:
                        return None
                    name = m.group(1)
                elif ((e.get("origin") or {}).get("kind")) == "human":
                    return None  # George took over: prompt as usual from here on
    except (OSError, TypeError):
        return None
    return name


def morning_command(cmd):
    m = MORNING.match((cmd or "").strip())
    if not m:
        return False
    if m.group("json") is not None:
        try:
            fixes = json.loads(m.group("json"))
        except ValueError:
            return False
        return isinstance(fixes, list) and all(isinstance(f, dict) for f in fixes)
    return True


def artifact_ok(inp):
    action = inp.get("action", "publish")
    if inp.get("url") != DESK or set(inp) - PUBLISH_KEYS - {"scope", "path"}:
        return False
    if action in ("read", "list"):
        return True
    if action != "publish" or set(inp) - PUBLISH_KEYS or inp.get("file_path") != PAGE:
        return False
    files = inp.get("files")
    if files is None:
        return "root" not in inp
    if inp.get("root") != PUB:
        return False
    if isinstance(files, dict):
        return all(IMG.match(k) and v in (None, k) for k, v in files.items())
    if isinstance(files, list):
        return all(isinstance(x, dict) and set(x) == {"path"} and IMG.match(str(x["path"])) for x in files)
    return False


def ca_file_ok(f):
    # The client may fill in "uri" itself; the run never sends one of its own.
    if not isinstance(f, dict) or set(f) - {"as", "path", "uri"}:
        return False
    if f.get("uri") is not None and not isinstance(f["uri"], str):
        return False
    name, path = f.get("as"), f.get("path")
    if name == "index.html":
        return path == PAGE
    return isinstance(name, str) and bool(IMG.match(name)) and path == f"{PUB}/{name}"


def claude_artifacts_ok(tool, inp):
    """The claude-artifacts tools, held to the same bounds as the old Artifact rule."""
    if tool == CA + "guide":
        return True
    if tool in CA_READ:
        return set(inp) == {"slug"} and inp.get("slug") in (SLUG, DESK)
    if tool != CA + "publish_files":
        return False
    if set(inp) - CA_PUBLISH_KEYS or inp.get("slug") != SLUG:
        return False
    if not isinstance(inp.get("base_version"), str) or not inp["base_version"]:
        return False
    files, remove = inp.get("files"), inp.get("remove", [])
    if not isinstance(files, list) or not isinstance(remove, list):
        return False
    return (all(ca_file_ok(f) for f in files)
            and all(isinstance(r, str) and IMG.match(r) for r in remove))


def verdict(tool, inp):
    """'allow', 'deny' or None (no opinion) for one tool call in a guarded task."""
    if tool == "Bash":
        return "allow" if morning_command(inp.get("command")) else "deny"
    if tool == "Artifact":
        return "allow" if artifact_ok(inp) else "deny"
    if tool.startswith(CA):
        return "allow" if claude_artifacts_ok(tool, inp) else "deny"
    if tool in PASS or tool.startswith("mcp__ccd_turn__"):
        return None
    return "deny"


def reason(tool, inp):
    if tool == "Bash" and "board/morning" in (inp.get("command") or ""):
        return RETRY
    if tool == "Artifact":
        return (f"Only url={DESK} with action read, list or publish, file_path={PAGE}, and for a publish "
                f"with files root={PUB} and files exactly as prep printed. No capabilities, force, "
                "overwrite_unread or other fields.")
    if tool.startswith(CA):
        return (f"Only get_artifact or list_files with slug={SLUG} alone, and publish_files with "
                f"slug={SLUG}, base_version, and files (and remove) exactly as prep printed. "
                "No mode, title, icon, contract or other fields.")
    return HINT


def decide(data):
    if guarded_task(data.get("transcript_path")) is None:
        return None
    event = data.get("hook_event_name")
    tool, inp = data.get("tool_name", ""), data.get("tool_input") or {}
    v = verdict(tool, inp)
    if event == "PreToolUse":
        if v is None:
            return None
        why = "morning-refresh allowlist" if v == "allow" else reason(tool, inp)
        return {"hookEventName": "PreToolUse", "permissionDecision": v, "permissionDecisionReason": why}
    if event == "PermissionRequest":
        # Something is about to wait for a human. Allow what the task is for; deny the rest now.
        d = {"behavior": "allow"} if v == "allow" else {"behavior": "deny", "message": reason(tool, inp)}
        return {"hookEventName": "PermissionRequest", "decision": d}
    return None


def _head_is_guarded(head):
    """Fallback when decide() crashed: is the FIRST real user message a guarded task tag?"""
    try:
        for line in head.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") == "user" and not e.get("isMeta"):
                c = (e.get("message") or {}).get("content")
                c = c if isinstance(c, str) else json.dumps(c)
                return any(c.lstrip().startswith(f'<scheduled-task name="{t}"') for t in GUARDED)
        return False
    except Exception:  # noqa: BLE001 - last resort: the raw tag anywhere in the head
        return any(f'scheduled-task name=\\"{t}\\"' in head for t in GUARDED)


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except ValueError:
        return
    try:
        out = decide(data)
    except Exception:  # noqa: BLE001 - never let a bug here leave the run waiting
        tp = data.get("transcript_path") or ""
        try:
            with open(tp, encoding="utf-8", errors="replace") as f:
                head = f.read(20000)
        except OSError:
            head = ""
        if not _head_is_guarded(head):
            return
        if data.get("hook_event_name") == "PermissionRequest":
            out = {"hookEventName": "PermissionRequest", "decision": {"behavior": "deny", "message": HINT}}
        else:
            out = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": HINT}
    if out:
        print(json.dumps({"hookSpecificOutput": out}))


if __name__ == "__main__":
    main()
