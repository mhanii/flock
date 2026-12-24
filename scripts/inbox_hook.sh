#!/usr/bin/env bash
# Claude Code hooks (stop, wait, failed, prompt, urgent). See hook() in state.py.
# Other CLIs may also load Claude hooks. Skip them before starting Python.
if [ -z "${CLAUDECODE:+x}" ] && [ -n "${GROK_AGENT:+x}${ANTIGRAVITY_AGENT:+x}${CODEX_THREAD_ID:+x}" ]; then
  exit 0
fi
# PostToolUse runs after every tool call: bail in pure bash (<1ms, 0 forks) when no urgent mail exists.
if [ "${1:-}" = urgent ]; then
  case "$0" in */*) _tw_dir="${0%/*}/.." ;; *) _tw_dir=".." ;; esac
  _tw_root=""
  if [ -d "$_tw_dir/.inbox" ] || [ -d "$_tw_dir/.git" ]; then
    _tw_root="$_tw_dir"
  elif [ -f "$_tw_dir/.git" ]; then
    IFS= read -r _tw_git < "$_tw_dir/.git" || _tw_git=""
    _tw_git="${_tw_git#gitdir: }"
    case "$_tw_git" in
      /*/.git/worktrees/*) _tw_root="${_tw_git%/.git/worktrees/*}" ;;
    esac
  fi
  if [ -n "$_tw_root" ]; then
    set -- "$_tw_root/.inbox/"*.urgent
    [ -e "$1" ] || exit 0
    set -- urgent
  fi
fi
exec python3 "$(dirname "$0")/state.py" hook "$@"
