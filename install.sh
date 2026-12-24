#!/bin/sh
# Instala Flock para tu usuario y abre el asistente. Con --no-setup, solo instala.
set -eu
source_dir="$(cd "$(dirname "$0")" && pwd)"
command -v git >/dev/null 2>&1 || { echo "Falta Git." >&2; exit 1; }

bin="$HOME/.local/bin"
if command -v uv >/dev/null 2>&1; then
  uv tool install --force --reinstall --quiet "$source_dir"
  bin="$(uv tool dir --bin)"
else
  python=""
  for candidate in python3 python3.14 python3.13 python3.12 python3.11 python; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
      python="$candidate"
      break
    fi
  done
  [ -n "$python" ] || { echo "Falta Python 3.11 o posterior." >&2; exit 1; }
  venv="$HOME/.flock/venv"
  "$python" -m venv --clear "$venv"
  "$venv/bin/python" -m pip install --quiet --disable-pip-version-check "$source_dir"
  mkdir -p "$bin"
  ln -sf "$venv/bin/flk" "$bin/flk"
fi

case ":$PATH:" in
  *":$bin:"*) ;;
  *) echo "Anade esta linea a tu ~/.profile o ~/.zshrc:  export PATH=\"$bin:\$PATH\"" ;;
esac
"$bin/flk" --version
[ "${1:-}" = "--no-setup" ] || "$bin/flk" config
