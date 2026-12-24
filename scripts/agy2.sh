#!/usr/bin/env bash
# Linux only. Keep the second AGY login off the desktop's Secret Service.
set -eu
umask 077
export HOME="${TEAM_AGY_BASE_HOME:-$HOME}/.agy-account2"
mkdir -p "$HOME"
export XDG_RUNTIME_DIR="$HOME/run" XDG_DATA_HOME="$HOME/.local/share"
export GNOME_KEYRING_CONTROL="$XDG_RUNTIME_DIR/keyring"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
mkdir -p "$GNOME_KEYRING_CONTROL"
unlocked() {
  busctl --address="$DBUS_SESSION_BUS_ADDRESS" get-property org.freedesktop.secrets \
    /org/freedesktop/secrets/collection/login org.freedesktop.Secret.Collection Locked 2>/dev/null | grep -qx 'b false'
}
if [ "${1:-}" = unlock ]; then
  if ! busctl --address="$DBUS_SESSION_BUS_ADDRESS" list >/dev/null 2>&1; then
    dbus-daemon --session --address="$DBUS_SESSION_BUS_ADDRESS" --fork
  elif unlocked; then
    echo 'Private keyring already unlocked.'
    exit 0
  fi
  read -rs -p 'Private keyring password (choose one on first use): ' password
  echo
  [ -n "$password" ] || exit 1
  printf '%s' "$password" | gnome-keyring-daemon --replace --unlock --components=secrets \
    --control-directory="$GNOME_KEYRING_CONTROL" >/dev/null
  unset password
fi
if ! unlocked; then
  echo 'Run scripts/agy2.sh unlock with the private keyring password first.' >&2
  exit 1
fi
[ "${1:-}" != unlock ] || exit 0
exec agy "$@"
