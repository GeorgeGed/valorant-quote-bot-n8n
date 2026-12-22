#!/bin/sh
# Runs unattended_guard.py. If Python itself cannot run (a broken Command Line
# Tools install after an OS update, say), fail CLOSED inside the guarded morning
# task, so its run is denied at once instead of waiting on an approval card, and
# stay silent everywhere else. Exit 2 is not a deny for PermissionRequest, so the
# fallback prints the deny JSON.
in=$(/bin/cat)
out=$(printf '%s' "$in" | /usr/bin/python3 /Users/georgegeddes/.claude/hooks/unattended_guard.py 2>/dev/null)
if [ $? -eq 0 ]; then
  printf '%s' "$out"
  exit 0
fi
tp=$(printf '%s' "$in" | /usr/bin/sed -n 's/.*"transcript_path"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | /usr/bin/head -n 1)
msg='The morning-refresh guard could not run, so this was denied rather than left waiting for approval. Stop and report it.'
if [ -n "$tp" ] && /usr/bin/head -c 20000 "$tp" 2>/dev/null | /usr/bin/grep -qF 'scheduled-task name=\"quote-desk-morning-refresh\"'; then
  case "$in" in
    *'"PermissionRequest"'*) printf '{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"%s"}}}' "$msg" ;;
    *) printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}' "$msg" ;;
  esac
fi
exit 0
