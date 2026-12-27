#!/bin/sh
# Instala Flock para tu usuario y abre la configuracion. Con --no-setup, solo instala.
# Copia el programa a ~/.flock/app y crea la orden flk en ~/.local/bin. No necesita sudo ni pip.
set -eu
source_dir="$(cd "$(dirname "$0")" && pwd)"
command -v git >/dev/null 2>&1 || { echo "Falta Git. En Ubuntu: sudo apt install git" >&2; exit 1; }

python=""
for candidate in python3 python3.14 python3.13 python3.12 python3.11 python; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    python="$(command -v "$candidate")"
    break
  fi
done
[ -n "$python" ] || { echo "Falta Python 3.11 o posterior." >&2; exit 1; }

app="$HOME/.flock/app"
bin="$HOME/.local/bin"
mkdir -p "$app.new" "$bin"
for item in flk.py flock packs profiles roles schemas dashboard skills LICENSE NOTICE.md; do
  cp -R "$source_dir/$item" "$app.new/"
done
rm -f "$app.new/dashboard/dashboard.html"  # The board of teamwork, which Flock does not use.
rm -rf "$app"
mv "$app.new" "$app"
printf '#!/bin/sh\nexec "%s" "%s/flk.py" "$@"\n' "$python" "$app" > "$bin/flk"
chmod +x "$bin/flk"
case "$(uname -s)" in
  MINGW*|MSYS*)  # Git Bash: PowerShell and cmd need their own command.
    printf '@"%s" "%s\\flk.py" %%*\r\n' "$(cygpath -w "$python")" "$(cygpath -w "$app")" > "$bin/flk.cmd" ;;
esac

case ":$PATH:" in
  *":$bin:"*) ;;
  *)
    case "${SHELL:-}" in */zsh) rc="$HOME/.zshrc" ;; *) rc="$HOME/.bashrc" ;; esac
    line='export PATH="$HOME/.local/bin:$PATH"'
    grep -qsF "$line" "$rc" || printf '\n%s\n' "$line" >> "$rc"
    echo "He anadido ~/.local/bin a tu PATH en $rc. Abre otra terminal para usar flk."
    ;;
esac
"$bin/flk" --version
[ "${1:-}" = "--no-setup" ] || "$bin/flk" config
