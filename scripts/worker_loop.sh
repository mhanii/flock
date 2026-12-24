#!/usr/bin/env bash
# Runs inside tmux session agent-<alias> until the agent ends. Zero tokens while idle.
#   claude              interactive, mail comes through its hooks
#   codex               live window, mail is queued into it
#   grok, agy           interactive for orchestrators or TEAM_TUI=1; background mail watcher
#   the other CLIs      one process per message, resuming the same conversation (4 MB while idle)
set -u
# Started from inside an agent session: do not inherit that session's identity.
unset CLAUDECODE CLAUDE_PID CLAUDE_EFFORT AI_AGENT CODEX_THREAD_ID ANTIGRAVITY_AGENT GROK_AGENT
while IFS= read -r _v; do
  case "$_v" in
    CLAUDE_CODE_CHILD*|CLAUDE_CODE_SESSION*|CLAUDE_CODE_MESSAGING*|CLAUDE_CODE_ENTRYPOINT*|CLAUDE_CODE_EXECPATH*|CLAUDE_CODE_STARTER*)
      unset "$_v" ;;
  esac
done < <(compgen -v CLAUDE_CODE_)
unset _v
# Any tmux the agent runs is its own server. The team's is only reached through tmux.sh.
unset TMUX TMUX_PANE
_tw_base="$(dirname "${TEAM_TMUX_SOCKET:-/tmp/teamwork-$(id -u)/team}")"
export TMUX_TMPDIR="$_tw_base/$AGENT_ALIAS"
mkdir -p -m 700 "$TMUX_TMPDIR"
unset _tw_base
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/tool_adapters.sh"
tool="$1"; model="$2"
inbox="$(python3 "$here/state.py" root)/.inbox"
session="$inbox/$AGENT_ALIAS.session"
rules="You are agent '$AGENT_ALIAS' ($AGENT_ROLE, parent: ${AGENT_PARENT:-none}). Follow AGENTS.md and .claude/skills/teamwork/SKILL.md. Never poll or wait for mail: end your turn and it will be delivered. Never open the .inbox folder yourself."
state() { python3 "$here/state.py" "$@"; }
pump=""
child_pid=""

kill_tree() { # <pid>: terminate a process and all descendants (POSIX ps; works on Linux and macOS)
  python3 - "$1" <<'PY' 2>/dev/null || true
import os, signal, subprocess, sys, time
root = int(sys.argv[1])
def descendants(pid):
    out = subprocess.run(["ps", "-eo", "pid=,ppid="], capture_output=True, text=True,
                         env=dict(os.environ, LC_ALL="C")).stdout
    children = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    seen, stack = [], [pid]
    while stack:
        cur = stack.pop()
        seen.append(cur)
        stack.extend(children.get(cur, ()))
    return list(reversed(seen))

def is_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True

seen = []
for sig in (signal.SIGTERM, signal.SIGKILL):
    for p in descendants(root):
        if p not in seen:
            seen.append(p)
    targets = [p for p in seen if is_alive(p)]
    for p in targets:
        try:
            os.kill(p, sig)
        except OSError:
            pass
    if sig == signal.SIGTERM:
        for _ in range(10):
            if not any(is_alive(p) for p in targets):
                sys.exit(0)
            time.sleep(0.1)
PY
}

cleanup() {
  trap - EXIT TERM HUP
  [ -z "$child_pid" ] || kill_tree "$child_pid"
  [ -z "$pump" ] || kill_tree "$pump"
  state exited "$AGENT_ALIAS"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 129' HUP

run_prompt() { # <prompt> [allow_interrupt=1]: repeats until it works, or yields immediately (rc 2) on --urgent
  local body="$1" allow_interrupt="${2:-1}" prompt="$1" tries=0 last="$inbox/$AGENT_ALIAS.last" rc=0 interrupted=0 wait_s=0 slept=0
  [ -s "$session" ] || prompt="$rules

$body"
  while true; do
    interrupted=0
    (
      set -o pipefail
      TEAM_PROGRESS_FILE="$inbox/$AGENT_ALIAS.progress" adapter_oneshot "$tool" "$model" "$session" "$prompt" | tee "$last"
    ) &
    child_pid=$!
    while kill -0 "$child_pid" 2>/dev/null; do
      if [ "$allow_interrupt" -eq 1 ] && [ -e "$inbox/$AGENT_ALIAS.urgent" ]; then
        interrupted=1
        echo "[$AGENT_ALIAS] URGENT mail arrived: interrupting current turn (partial work kept in worktree)" >&2
        kill_tree "$child_pid"
        break
      fi
      sleep 1
    done
    wait "$child_pid" 2>/dev/null && rc=0 || rc=$?
    child_pid=""
    if [ "$interrupted" -eq 1 ]; then
      return 2
    fi
    [ "$rc" -eq 0 ] && break
    tries=$((tries + 1))
    [ "$tries" -ne 3 ] || state notice "$AGENT_ALIAS" "cannot run $tool: 3 failures in a row. It keeps trying every 2 minutes"
    [ "$tries" -ne 5 ] || rm -f "$session" # the conversation itself may be the problem: start a new one
    echo "[$AGENT_ALIAS] $tool failed ($tries)"
    if [ "$tries" -lt 3 ]; then wait_s=$((tries * 15)); elif [ "$tries" -lt 10 ]; then wait_s=120; else wait_s=600; fi
    slept=0
    while [ "$slept" -lt "$wait_s" ]; do
      if [ "$allow_interrupt" -eq 1 ] && [ -e "$inbox/$AGENT_ALIAS.urgent" ]; then return 2; fi
      sleep 1; slept=$((slept + 1))
    done
    prompt="(An earlier attempt failed midway and may have done part of this: check git log and git status first.)
$body"
    [ -s "$session" ] || prompt="$rules

$prompt"
  done
  state settle "$AGENT_ALIAS" < "$last"
}

case "$tool:$AGENT_ROLE:${TEAM_TUI:-}" in
  claude:*) adapter_claude "$model" "$rules"; exit ;;
  codex:*)
    rm -f "$session"
    run_prompt "This message only opens the conversation. Do not read files or run commands yet. Reply only: ready" 0
    while kill -0 $$ 2>/dev/null; do # restart the pump if it ever crashes
      python3 "$here/codex_pump.py" "$AGENT_ALIAS" "$(cat "$session")" "$$" 2>>"$inbox/$AGENT_ALIAS.errors"
      sleep 5
    done & pump=$!
    adapter_codex_window "$model" "$session"; exit ;;
  grok:orchestrator:*|grok:*:1)
    adapter_grok_window "$model" "$rules"; exit ;;
  agy:orchestrator:*|agy:*:1)
    # Fall back to a wake-up if agy's background watch misses a message.
    while kill -0 $$ 2>/dev/null; do
      python3 "$here/state.py" agy-pump "$AGENT_ALIAS" "$$" 2>>"$inbox/$AGENT_ALIAS.errors"
      sleep 5
    done & pump=$!
    adapter_agy_window "$model" "$rules"; exit ;;
esac

rm -f "$session"
echo "[$AGENT_ALIAS] idle. Type a message and press Enter."
interrupted_note=""
raw_mail=""
while true; do
  prompt=""
  if [ -e "$inbox/$AGENT_ALIAS.pending" ] || [ -e "$inbox/$AGENT_ALIAS.taken" ]; then
    mail="$(state take "$AGENT_ALIAS")"
    if [ -n "$mail" ]; then
      raw_mail="$mail"
      prompt="${interrupted_note}INCOMING MESSAGE FOR $AGENT_ALIAS:
$mail"
      interrupted_note=""
    fi
  elif [ -t 0 ]; then
    read -r -t 3 prompt || prompt=""
    [ -z "$prompt" ] || raw_mail="$prompt"
  else sleep 3; fi
  [ -n "$prompt" ] || continue
  printf '\n[%s] running %s\n%s\n---\n' "$AGENT_ALIAS" "$tool" "$prompt"
  if run_prompt "$prompt"; then
    echo "[$AGENT_ALIAS] idle"
  elif [ -s "$session" ]; then
    interrupted_note="(Your previous turn was interrupted by an URGENT message: check git status/diff for any partial edits before answering or pivoting.)
"
  else
    prev_ctx="${raw_mail:0:2000}"
    interrupted_note="(Your previous turn was interrupted by an URGENT message before its session was saved. Check git status/diff for any partial edits. Interrupted task was:
$prev_ctx
---
Handle the URGENT message below:)
"
  fi
done
