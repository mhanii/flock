#!/usr/bin/env bash
# One command per laptop: up, status, down.
set -eu
if [ -n "${TEAM_AGY_BASE_HOME:-}" ]; then
  export HOME="$TEAM_AGY_BASE_HOME" DBUS_SESSION_BUS_ADDRESS="${TEAM_AGY_BASE_BUS:-}"
  unset TEAM_AGY_BASE_HOME TEAM_AGY_BASE_BUS GNOME_KEYRING_CONTROL XDG_DATA_HOME XDG_RUNTIME_DIR
fi
here="$(cd "$(dirname "$0")" && pwd)"
team_tmux() { bash "$here/tmux.sh" "$@"; }
root="$(python3 "$here/state.py" root)"
port="${TEAM_DASHBOARD_PORT:-8765}"
die() { echo "teamwork: $*" >&2; exit 1; }
has() { team_tmux has-session -t "=$1" 2>/dev/null; }
usage() {
  cat <<'USAGE'
teamwork.sh up [--orch <tool>[:<model>] | --orch-external[=<tool>]] [--orch-alias <name>]
                [--worker <alias>:<tool>[:<model>]]... [--detach] [--auto-permissions|--bypass-permissions]
teamwork.sh status | down
teamwork.sh reset              down, and archive all messages and alerts (use it after a rehearsal)
USAGE
  exit 1
}

up() {
  local orch="" external="" name=main workers="" detach="" spec alias rest
  export TEAM_PERMISSIONS="${TEAM_PERMISSIONS:-bypass}"
  while [ $# -gt 0 ]; do
    case "$1" in
      --orch-external) external=claude; shift; continue ;;
      --orch-external=*) external="${1#*=}"; shift; continue ;;
      --detach) detach=1; shift; continue ;;
      --auto-permissions) export TEAM_PERMISSIONS=auto; shift; continue ;;
      --bypass-permissions) export TEAM_PERMISSIONS=bypass; shift; continue ;;
    esac
    [ $# -ge 2 ] || usage
    case "$1" in
      --orch) orch="$2" ;;
      --orch-alias) name="$2" ;;
      --worker) workers="$workers $2" ;;
      *) usage ;;
    esac
    shift 2
  done
  [ -z "$orch" ] || [ -z "$external" ] || die "use --orch or --orch-external, not both"
  [ "$TEAM_PERMISSIONS" = auto ] || [ "$TEAM_PERMISSIONS" = bypass ] || die "TEAM_PERMISSIONS must be 'auto' or 'bypass'"
  command -v tmux >/dev/null 2>&1 || die "tmux is not installed (macOS: brew install tmux)"
  cd "$root"
  mkdir -p .inbox dashboard
  python3 "$here/state.py" prune
  git check-ignore -q .inbox/x || echo '.inbox/' >> .gitignore
  git config core.hooksPath >/dev/null || git config core.hooksPath "$root/scripts/git-hooks"
  [ "$(git config core.hooksPath)" = "$root/scripts/git-hooks" ] \
    || echo "WARNING: core.hooksPath is $(git config core.hooksPath), so agents CAN commit docs/CONTRACT.md" >&2

  local device="${TEAM_DEVICE:-$(git config teamwork.device || true)}"
  [ -n "$device" ] || device="$(gh api user --jq .login)" || die "run 'gh auth login' first"
  git config teamwork.device "$device"

  clean_tmux_env() { # If an agent ran `up`, do not mark service sessions or human terminals as agents.
    local v name
    while IFS= read -r v; do
      case "$v" in *=*) ;; *) continue ;; esac
      name="${v%%=*}"
      case "$name" in
        CLAUDECODE|CLAUDE_PID|CLAUDE_EFFORT|AI_AGENT|CODEX_THREAD_ID|ANTIGRAVITY_AGENT|GROK_AGENT|\
        AGENT_ALIAS|AGENT_ROLE|AGENT_PARENT|AGENT_DEPTH|AGENT_INSTANCE|TEAM_AGY_BASE_HOME|TEAM_AGY_BASE_BUS|CLAUDE_CODE_*)
          team_tmux set-environment -g -u "$name" 2>/dev/null || true ;;
      esac
    done < <(team_tmux show-environment -g 2>/dev/null)
  }
  (
    unset CLAUDECODE CLAUDE_PID CLAUDE_EFFORT AI_AGENT CODEX_THREAD_ID ANTIGRAVITY_AGENT GROK_AGENT \
          AGENT_ALIAS AGENT_ROLE AGENT_PARENT AGENT_DEPTH AGENT_INSTANCE
    while IFS= read -r _v; do unset "$_v"; done < <(compgen -v CLAUDE_CODE_)
    clean_tmux_env
    has team-router || team_tmux new-session -d -s team-router -c "$root" \
      env PATH="$PATH" HOME="$HOME" TEAM_DEVICE="$device" TEAM_TMUX_SOCKET="${TEAM_TMUX_SOCKET:-}" python3 -u scripts/router.py
    if ! has team-dashboard; then
      if python3 -c "import socket,sys; sys.exit(socket.socket().connect_ex(('127.0.0.1', $port)))"; then
        echo "teamwork: port $port is already in use, dashboard not started" >&2
      else # local only: other machines on the network must not see it
        team_tmux new-session -d -s team-dashboard -c "$root/dashboard" \
          env PATH="$PATH" python3 -m http.server "$port" --bind 127.0.0.1
      fi
    fi
  )

  local reg_list=""
  if [ -n "$orch$external$workers" ]; then
    reg_list="$(python3 "$here/state.py" list | awk 'NR > 1 { print $1 }')"
  fi
  is_reg() { printf '%s\n' "$reg_list" | grep -qx "$1"; }

  if [ -n "$orch$external" ] && ! is_reg "$name"; then
    if [ -n "$external" ]; then
      bash "$here/agentctl.sh" spawn "$name" --role orchestrator --tool "$external" --external
    else
      rest=""; case "$orch" in *:*) rest="${orch#*:}" ;; esac
      bash "$here/agentctl.sh" spawn "$name" --role orchestrator --tool "${orch%%:*}" ${rest:+--model "$rest"}
    fi
    reg_list="$reg_list
$name"
  fi
  for spec in $workers; do
    case "$spec" in *:*) ;; *) die "--worker needs <alias>:<tool>[:<model>]" ;; esac
    alias="${spec%%:*}"; spec="${spec#*:}"
    rest=""; case "$spec" in *:*) rest="${spec#*:}" ;; esac
    is_reg "$alias" && continue
    set -- "$alias" --role worker --tool "${spec%%:*}"
    [ -z "$rest" ] || set -- "$@" --model "$rest"
    [ -z "$orch$external" ] || set -- "$@" --parent "$name"
    bash "$here/agentctl.sh" spawn "$@"
    reg_list="$reg_list
$alias"
  done

  status
  if [ -n "$external" ]; then
    if [ "$external" = claude ]; then
      if [ "$(uname)" = Darwin ]; then open -a Claude || true; fi
      echo "Open $root in Claude Code Desktop (a new session, so the hooks load). It receives mail as '$name'."
    else
      echo "Open $root in $external and tell it: you are '$name', the orchestrator, use the teamwork skill."
      echo "It has no hook: it gets mail with 'scripts/agentctl.sh inbox --wait'."
    fi
  elif [ -n "$orch" ] && [ -z "$detach" ] && [ -t 0 ] && [ -t 1 ]; then
    team_tmux attach -t "=agent-$name"
  fi
}

status() {
  if has team-router; then echo "router:    running"; else echo "router:    stopped"; fi
  if has team-dashboard; then echo "dashboard: http://localhost:$port/dashboard.html"; else echo "dashboard: stopped"; fi
  python3 - "$root/dashboard/status.json" <<'PY'
import json, os, sys
s = json.load(open(sys.argv[1])) if os.path.exists(sys.argv[1]) else {}
r, a = s.get("router") or {}, s.get("RED_ALERT")
print("last poll: %s%s" % (r.get("last_poll"), "  ERROR: " + r["error"] if r.get("error") else ""))
for m in r.get("undelivered", []):
    print("undelivered: #%s to %s: %s" % (m["issue"], m["to"], m["what"]))
for u in (s.get("usage") or {}).get("tools", []):
    if u.get("low"):
        print("LOW QUOTA: %s %s at %s%%, resets %s" % (u["tool"], u["window"], u["used_percent"], u["resets"]))
if a and not a["acknowledged"]:
    print("RED_ALERT: %s %s  -> human: scripts/agentctl.sh ack" % (a["what"], a["url"]))
PY
  bash "$here/agentctl.sh" list
}

down() {
  python3 "$here/state.py" clear --stop
  local s
  while IFS= read -r s; do
    team_tmux kill-session -t "=$s" 2>/dev/null || true
  done < <(printf '%s\n' team-router team-dashboard; team_tmux list-sessions -F '#{session_name}' 2>/dev/null | grep '^agent-')
  echo "stopped. Branches and worktrees kept."
}

[ $# -ge 1 ] || usage
cmd="$1"; shift
reset() {
  down
  local old="$root/.inbox-old-$(date +%Y%m%d-%H%M%S)"
  mv "$root/.inbox" "$old"
  [ ! -e "$root/dashboard/status.json" ] || mv "$root/dashboard/status.json" "$old/"
  echo "archived in $old. Close test issues on GitHub too: a fresh start reads every open one."
}

case "$cmd" in up) up "$@" ;; status) status ;; down) down ;; reset) reset ;; *) usage ;; esac
