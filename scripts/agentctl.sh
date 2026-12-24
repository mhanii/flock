#!/usr/bin/env bash
# Top-level agents on this laptop.
set -eu
# Nested launches and quota checks always start from the original profile.
if [ -n "${TEAM_AGY_BASE_HOME:-}" ]; then
  export HOME="$TEAM_AGY_BASE_HOME" DBUS_SESSION_BUS_ADDRESS="${TEAM_AGY_BASE_BUS:-}"
  unset TEAM_AGY_BASE_HOME TEAM_AGY_BASE_BUS GNOME_KEYRING_CONTROL XDG_DATA_HOME XDG_RUNTIME_DIR
fi
here="$(cd "$(dirname "$0")" && pwd)"
team_tmux() { bash "$here/tmux.sh" "$@"; }
. "$here/tool_adapters.sh"
state() { python3 "$here/state.py" "$@"; }
die() { echo "agentctl: $*" >&2; exit 1; }
usage() {
  cat <<'USAGE'
agentctl.sh spawn <alias> --role <orchestrator|worker> --tool <claude|agy|grok|codex|opencode|copilot> [--model M]
                  [--parent <alias>] [--prompt "..."] [--external] [--tui] [--auto-permissions|--bypass-permissions]
                  [--account 1|2]   (agy only; 2 uses $HOME/.agy-account2)
agentctl.sh send <@target> "<message>" [--urgent] [--from <alias>] [--artifact "<branch>[:<path>]"] [--verify "<cmd>"]
agentctl.sh timer <delay> "<message>" [--urgent] [--to <@alias>]   e.g. 30s, 10m, 1h30m (default: self)
agentctl.sh timer list | timer cancel <id|all>
agentctl.sh report "<summary>" --artifact "<branch>[:<path>]" --verify "<cmd>"
agentctl.sh progress "<step>"   non-waking local activity update (shown in list/dashboard, wakes nobody)
agentctl.sh inbox [--wait]      read your own mail (IDE agents). --wait: block up to 9 min until some arrives
agentctl.sh watch [--once]      notify without taking mail; --once exits at the first notification
agentctl.sh attach <alias>      open its window (leave with Ctrl+B, then D)
agentctl.sh peek <alias> [lines] | kill <alias> | list
agentctl.sh usage               remaining quota of every installed CLI (no tokens)
agentctl.sh ack                 human only: acknowledge RED_ALERT
USAGE
  exit 1
}

spawn() {
  [ $# -ge 1 ] || usage
  local alias="$1" role="" tool="" model="" parent="" prompt="" external="" tui=0 perms="${TEAM_PERMISSIONS:-bypass}" account=""; shift
  while [ $# -gt 0 ]; do
    case "$1" in --external|--tui|--auto-permissions|--bypass-permissions) ;; *) [ $# -ge 2 ] || die "$1 needs a value" ;; esac
    case "$1" in
      --role) role="$2"; shift 2 ;;
      --tool) tool="$2"; shift 2 ;;
      --model) model="$2"; shift 2 ;;
      --account) [ -n "$2" ] || die "--account must be 1 or 2"; account="$2"; shift 2 ;;
      --parent) parent="$2"; shift 2 ;;
      --prompt) prompt="$2"; shift 2 ;;
      --external) external=1; shift ;;
      --tui) tui=1; shift ;;
      --auto-permissions) perms=auto; shift ;;
      --bypass-permissions) perms=bypass; shift ;;
      *) die "unknown option $1" ;;
    esac
  done
  [ "$perms" = auto ] || [ "$perms" = bypass ] || die "TEAM_PERMISSIONS must be 'auto' or 'bypass'"
  [ -n "$role" ] && [ -n "$tool" ] || die "spawn needs --role and --tool"
  # Checked before registration: a rejected spawn leaves no agent behind.
  local agy_env=() git_config
  if [ -n "$account" ]; then
    [ "$tool" = agy ] || die "--account is only for --tool agy"
    [ -z "$external" ] || die "--account cannot be used with --external"
    case "$account" in
      1) ;;
      2) case "${HOME:-}" in /*) ;; *) die "HOME must be an absolute path" ;; esac
         [ -d "$HOME/.agy-account2" ] || die "account 2 needs $HOME/.agy-account2 (run scripts/agy2.sh unlock)"
         python3 "$here/usage.py" --check-profiles || exit 1
         agy_env=("HOME=$HOME/.agy-account2" "TEAM_AGY_BASE_HOME=$HOME" "GH_CONFIG_DIR=${GH_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/gh}")
         agy_env+=("TEAM_AGY_BASE_BUS=${DBUS_SESSION_BUS_ADDRESS:-}"
                   "DBUS_SESSION_BUS_ADDRESS=unix:path=$HOME/.agy-account2/run/bus"
                   "GNOME_KEYRING_CONTROL=$HOME/.agy-account2/run/keyring"
                   "XDG_DATA_HOME=$HOME/.agy-account2/.local/share" "XDG_RUNTIME_DIR=$HOME/.agy-account2/run")
         git_config="${GIT_CONFIG_GLOBAL:-$HOME/.gitconfig}"
         [ -f "$git_config" ] || git_config="${XDG_CONFIG_HOME:-$HOME/.config}/git/config"
         [ ! -f "$git_config" ] || agy_env+=("GIT_CONFIG_GLOBAL=$git_config") ;;
      *) die "--account must be 1 or 2" ;;
    esac
  fi
  local root info dir branch depth instance
  root="$(state root)"
  if [ -z "$external" ]; then
    adapter_check "$tool"
    command -v tmux >/dev/null 2>&1 || die "tmux is not installed (macOS: brew install tmux)"
    [ "$role" != worker ] || git -C "$root" cat-file -e HEAD:scripts/agentctl.sh 2>/dev/null \
      || die "commit scripts/ first: a worktree only contains committed files"
  fi
  set -- "$alias" --role "$role" --tool "$tool"
  [ -z "$model" ] || set -- "$@" --model "$model"
  [ -z "$parent" ] || set -- "$@" --parent "$parent"
  [ -z "$external" ] || set -- "$@" --external
  [ "$tui" = 0 ] || set -- "$@" --tui
  [ "$account" != 2 ] || set -- "$@" --account 2
  info="$(state register "$@")"
  [ -z "$external" ] || { echo "registered $alias ($role, $tool, external)"; return; }
  { IFS= read -r dir; IFS= read -r branch; IFS= read -r depth; IFS= read -r parent; IFS= read -r instance; } <<EOF
$info
EOF

  if [ "$role" = worker ] && [ ! -e "$dir" ]; then
    if git -C "$root" show-ref --verify --quiet "refs/heads/$branch"; then set -- "$dir" "$branch"
    else set -- "$dir" -b "$branch"; fi
    git -C "$root" worktree add -q "$@" || { state unregister "$alias"; die "could not create worktree $dir"; }
    for shared in .env data; do # ignored by git, so a worktree would not have them
      if [ -e "$root/$shared" ] && [ ! -e "$dir/$shared" ]; then ln -s "$root/$shared" "$dir/$shared"; fi
    done
  fi
  if [ "$role" = worker ] && [ "$(git -C "$dir" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" != "$(git -C "$root" rev-parse --absolute-git-dir)" ]; then
    state unregister "$alias"; die "$dir exists but is not a worktree of this repo: use another alias"
  fi
  if [ "$role" = worker ] && [ "$(git -C "$dir" branch --show-current)" != "$branch" ]; then
    state unregister "$alias"; die "$dir is not on $branch: check the worktree or use another alias"
  fi
  # Even in an argv list, tmux interprets a trailing semicolon as a command separator.
  local model_arg="$model"
  case "$model" in *';') model_arg="${model%?}\\;" ;; esac
  if [ "${TEAM_SKIP_TRUST:-}" != 1 ]; then
    state trust-dir "$tool" "$dir" || true
  fi
  (
    unset CLAUDECODE CLAUDE_PID CLAUDE_EFFORT AI_AGENT CODEX_THREAD_ID ANTIGRAVITY_AGENT GROK_AGENT \
          AGENT_ALIAS AGENT_ROLE AGENT_PARENT AGENT_DEPTH AGENT_INSTANCE
    while IFS= read -r _v; do unset "$_v"; done < <(compgen -v CLAUDE_CODE_)
    exec bash "$here/tmux.sh" new-session -d -s "agent-$alias" -c "$dir" env PATH="$PATH" HOME="$HOME" TEAM_AGY_BASE_HOME= ${agy_env[@]+"${agy_env[@]}"} \
      TEAM_DEVICE="${TEAM_DEVICE:-}" TEAM_TMUX_SOCKET="${TEAM_TMUX_SOCKET:-}" TEAM_PERMISSIONS="$perms" TEAM_TUI="$tui" \
      AGENT_ALIAS="$alias" AGENT_ROLE="$role" AGENT_PARENT="$parent" AGENT_DEPTH="$depth" \
      AGENT_INSTANCE="$instance" bash "$dir/scripts/worker_loop.sh" "$tool" "$model_arg"
  ) || { state unregister "$alias"; die "could not start tmux session agent-$alias"; }
  # The first task travels like any other message.
  [ -z "$prompt" ] || state send --from "${parent:-human}" -- "@$alias" "$prompt" >/dev/null
  echo "spawned $alias ($role, $tool${model:+:$model}) in $dir. Watch: scripts/agentctl.sh attach $alias"
}

send_cmd() {
  local opts=() pos=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --) shift; while [ $# -gt 0 ]; do pos+=("$1"); shift; done; break ;;
      --urgent) opts+=("--urgent"); shift ;;
      --from|--artifact|--verify) [ $# -ge 2 ] || die "$1 needs a value"; opts+=("$1=$2"); shift 2 ;;
      --from=*|--artifact=*|--verify=*) opts+=("$1"); shift ;;
      *) pos+=("$1"); shift ;;
    esac
  done
  [ "${#pos[@]}" -eq 2 ] || usage
  state send ${opts[@]+"${opts[@]}"} -- "${pos[0]}" "${pos[1]}"
}

timer_cmd() {
  case "${1:-}" in
    list) shift; [ $# -eq 0 ] || usage; state timer-list; return ;;
    cancel) shift; [ $# -eq 1 ] || usage; state timer-cancel "$1"; return ;;
  esac
  local opts=() pos=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --) shift; while [ $# -gt 0 ]; do pos+=("$1"); shift; done; break ;;
      --urgent) opts+=("--urgent"); shift ;;
      --to) [ $# -ge 2 ] || die "$1 needs a value"; opts+=("--to=$2"); shift 2 ;;
      --to=*) opts+=("$1"); shift ;;
      -*) die "unknown option $1" ;;
      *) pos+=("$1"); shift ;;
    esac
  done
  [ "${#pos[@]}" -eq 2 ] || usage
  state timer-add ${opts[@]+"${opts[@]}"} -- "${pos[0]}" "${pos[1]}"
}

[ $# -ge 1 ] || usage
cmd="$1"; shift
case "$cmd" in
  spawn) spawn "$@" ;;
  send) send_cmd "$@" ;;
  timer) timer_cmd "$@" ;;
  report)
    has_art="" has_ver=""
    for _a in "$@"; do
      case "$_a" in --artifact|--artifact=*) has_art=1 ;; --verify|--verify=*) has_ver=1 ;; esac
    done
    [ -n "$has_art" ] && [ -n "$has_ver" ] || usage
    send_cmd @parent "$@" ;;
  progress)
    opts=(); pos=()
    while [ $# -gt 0 ]; do
      case "$1" in
        --) shift; while [ $# -gt 0 ]; do pos+=("$1"); shift; done; break ;;
        --from) [ $# -ge 2 ] || die "$1 needs a value"; opts+=("--from=$2"); shift 2 ;;
        --from=*) opts+=("$1"); shift ;;
        *) pos+=("$1"); shift ;;
      esac
    done
    [ "${#pos[@]}" -eq 1 ] || usage
    state progress ${opts[@]+"${opts[@]}"} -- "${pos[0]}" ;;
  inbox)
    me="${AGENT_ALIAS:-$(state whoami)}"; [ -n "$me" ] || die "set AGENT_ALIAS"
    tries=0
    if [ "${1:-}" = --wait ]; then
      inbox="$(state root)/.inbox"
      while [ ! -e "$inbox/$me.pending" ] && [ ! -e "$inbox/$me.taken" ] && [ "$tries" -lt 270 ]; do sleep 2; tries=$((tries + 1)); done
    fi
    mail="$(state take "$me")"; echo "${mail:-no mail}" ;;
  watch)
    [ "$#" -eq 0 ] || { [ "$#" -eq 1 ] && [ "$1" = --once ]; } || usage
    me="${AGENT_ALIAS:-$(state whoami)}"; [ -n "$me" ] || die "set AGENT_ALIAS"
    notified=""
    watch_cleanup() {
      trap - EXIT TERM INT HUP
      state watcher "$me" "$$" --clear ${notified:+--notified}
    }
    trap watch_cleanup EXIT
    trap 'exit 143' TERM
    trap 'exit 130' INT
    trap 'exit 129' HUP
    box="$(state watcher "$me" "$$")"
    while true; do # never takes the mail, so nothing is lost if the watcher dies
      if [ ! -e "$box/$me.pending" ] && [ ! -e "$box/$me.taken" ]; then
        sleep 1
      elif [ -e "$box/$me.urgent" ]; then
        echo "URGENT — You have mail: run scripts/agentctl.sh inbox"
        if [ "${1:-}" = --once ]; then notified=1; exit 0; fi
        tries=0
        while [ "$tries" -lt 30 ] && [ -e "$box/$me.urgent" ]; do sleep 1; tries=$((tries + 1)); done
      else
        echo "You have mail: run scripts/agentctl.sh inbox"
        if [ "${1:-}" = --once ]; then notified=1; exit 0; fi
        tries=0
        while [ "$tries" -lt 60 ] && [ ! -e "$box/$me.urgent" ] && { [ -e "$box/$me.pending" ] || [ -e "$box/$me.taken" ]; }; do sleep 2; tries=$((tries + 1)); done
      fi
    done ;;
  attach) [ $# -ge 1 ] || usage; team_tmux attach -t "=agent-$1" ;;
  peek) [ $# -ge 1 ] || usage
    set -o pipefail
    team_tmux capture-pane -p -t "=agent-$1:" -S -1000 | awk '!/^[[:space:]]*$/' | tail -n "${2:-40}" ;;
  kill) [ $# -ge 1 ] || usage
    state kill "$1"
    echo "killed $1 (branch and worktree kept)" ;;
  list|ack) state "$cmd" ;;
  usage) python3 "$here/usage.py" ;;
  *) usage ;;
esac
