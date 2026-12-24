#!/usr/bin/env bash
# The team's own tmux server, apart from the human's and from the private one each agent gets in
# worker_loop.sh. So no plain tmux command, not even `tmux kill-server`, can reach the team by accident.
# Short fixed path: macOS allows 104 bytes in sun_path, and its $TMPDIR is long.
set -eu
dir="/tmp/teamwork-$(id -u)"
socket="${TEAM_TMUX_SOCKET:-$dir/team}"
sock_dir="$(dirname "$socket")"
[ -d "$sock_dir" ] || mkdir -p -m 700 "$sock_dir" 2>/dev/null || true
case "${1:-}:${TMUX:-}" in
  attach:"$socket",*|attach:"/private$socket",*)
    shift; exec tmux -S "$socket" switch-client "$@" ;; # already inside: switch, do not nest
esac
exec env -u TMUX -u TMUX_PANE tmux -S "$socket" "$@"
