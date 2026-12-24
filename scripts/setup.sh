#!/usr/bin/env bash
# Starter preflight & repository setup for teamwork (Linux / macOS / WSL2, Bash 3.2-safe, idempotent).
set -eu

here="$(cd "$(dirname "$0")" && pwd -P)"
verify=""

usage() {
  cat <<'USAGE'
Usage: scripts/setup.sh [--verify] [-h|--help]

Preflight checks (git >= 2.31, python3 >= 3.9, tmux >= 3.0, bash >= 3.2, gh auth,
agent CLI report) and idempotent repo setup (core.hooksPath, teamwork.device,
.inbox/, dashboard/, .env/data/ reminders).

Options:
  --verify   Run 'bash scripts/smoke_test.sh 1' (zero tokens) after setup succeeds.
  -h, --help Show this help text.
USAGE
}

while [ $# -gt 0 ]; do
  case "$1" in
    --verify) verify=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "setup: unknown option '$1'" >&2; usage >&2; exit 1 ;;
  esac
done

# --- OS & package manager detection (Linux / macOS / WSL2) ---
uname_s="$(uname -s 2>/dev/null || printf 'unknown')"
os_label="$uname_s"
pkg_mgr="other"

case "$uname_s" in
  Darwin)
    os_label="macOS"
    pkg_mgr="brew"
    ;;
  Linux)
    if [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qi microsoft /proc/version 2>/dev/null; then
      os_label="WSL2 (Linux)"
    else
      os_label="Linux"
    fi
    if command -v apt-get >/dev/null 2>&1; then
      pkg_mgr="apt"
    elif command -v dnf >/dev/null 2>&1; then
      pkg_mgr="dnf"
    elif command -v brew >/dev/null 2>&1; then
      pkg_mgr="brew"
    fi
    ;;
esac

install_hint() { # <tool>
  local tool="$1" brew_pkg="$1" apt_pkg="$1" dnf_pkg="$1"
  case "$tool" in
    python3) brew_pkg="python" ;;
  esac
  case "$pkg_mgr" in
    brew)
      if command -v brew >/dev/null 2>&1; then
        printf 'brew install %s' "$brew_pkg"
      else
        printf 'brew install %s  (install Homebrew first: https://brew.sh)' "$brew_pkg"
      fi
      ;;
    apt)
      if [ "$tool" = gh ]; then
        printf 'sudo apt-get update && sudo apt-get install -y %s  (or https://cli.github.com/)' "$apt_pkg"
      else
        printf 'sudo apt-get update && sudo apt-get install -y %s' "$apt_pkg"
      fi
      ;;
    dnf)
      printf 'sudo dnf install -y %s' "$dnf_pkg"
      ;;
    *)
      printf 'brew install %s  |  sudo apt-get install -y %s  |  sudo dnf install -y %s' \
        "$brew_pkg" "$apt_pkg" "$dnf_pkg"
      ;;
  esac
}

# --- Portable version helpers (no python3 required, Bash 3.2-safe) ---
extract_ver() { # <version-output>
  printf '%s\n' "$1" | awk 'match($0, /[0-9]+\.[0-9]+(\.[0-9]+)?/) { print substr($0, RSTART, RLENGTH); exit }'
}

ver_ge() { # <have> <need>
  local have="$1" need="$2" h1 h2 h3 n1 n2 n3
  IFS=. read -r h1 h2 h3 <<EOF
$have
EOF
  IFS=. read -r n1 n2 n3 <<EOF
$need
EOF
  h1="${h1:-0}"; h1="${h1%%[!0-9]*}"; h1="${h1:-0}"
  h2="${h2:-0}"; h2="${h2%%[!0-9]*}"; h2="${h2:-0}"
  h3="${h3:-0}"; h3="${h3%%[!0-9]*}"; h3="${h3:-0}"
  n1="${n1:-0}"; n1="${n1%%[!0-9]*}"; n1="${n1:-0}"
  n2="${n2:-0}"; n2="${n2%%[!0-9]*}"; n2="${n2:-0}"
  n3="${n3:-0}"; n3="${n3%%[!0-9]*}"; n3="${n3:-0}"
  if [ "$h1" -ne "$n1" ]; then [ "$h1" -gt "$n1" ]; return; fi
  if [ "$h2" -ne "$n2" ]; then [ "$h2" -gt "$n2" ]; return; fi
  [ "$h3" -ge "$n3" ]
}

canon_dir() { # <dir>
  [ -d "$1" ] || return 1
  (cd "$1" && pwd -P)
}

failures=0

check_tool_ver() { # <tool> <min-ver> <ver-flag>
  local tool="$1" min="$2" flag="$3" raw="" ver=""
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "  FAIL: $tool not found (need >= $min)"
    echo "        hint ($os_label): $(install_hint "$tool")"
    failures=$((failures + 1))
    return 0
  fi
  raw="$("$tool" "$flag" 2>&1 | head -n 1 || true)"
  ver="$(extract_ver "$raw")"
  if [ -z "$ver" ]; then
    echo "  FAIL: $tool version could not be determined from '$raw' (need >= $min)"
    echo "        hint ($os_label): $(install_hint "$tool")"
    failures=$((failures + 1))
    return 0
  fi
  if ver_ge "$ver" "$min"; then
    echo "  ok:   $tool $ver (>= $min)"
  else
    echo "  FAIL: $tool $ver is too old (need >= $min)"
    echo "        hint ($os_label): $(install_hint "$tool")"
    failures=$((failures + 1))
  fi
}

echo "==> Preflight checks ($os_label)"
check_tool_ver bash 3.2 --version
check_tool_ver git 2.31 --version
check_tool_ver python3 3.9 --version
check_tool_ver tmux 3.0 -V

if ! command -v gh >/dev/null 2>&1; then
  echo "  FAIL: gh not found (required for GitHub bus)"
  echo "        hint ($os_label): $(install_hint gh)"
  echo "        then authenticate: gh auth login"
  failures=$((failures + 1))
else
  gh_raw="$(gh --version 2>&1 | head -n 1 || true)"
  gh_ver="$(extract_ver "$gh_raw")"
  if gh auth status >/dev/null 2>&1; then
    echo "  ok:   gh ${gh_ver:-installed} (authenticated)"
  else
    echo "  FAIL: gh ${gh_ver:-installed} is not authenticated"
    echo "        hint: gh auth login"
    failures=$((failures + 1))
  fi
fi

echo "==> Installed agent CLIs"
found_clis=0
for cli in claude agy grok codex opencode copilot; do
  cli_path="$(command -v "$cli" 2>/dev/null || true)"
  if [ -n "$cli_path" ]; then
    echo "  ok:   $cli ($cli_path)"
    found_clis=$((found_clis + 1))
  else
    echo "  --    $cli (not installed)"
  fi
done
if [ "$found_clis" -eq 0 ]; then
  echo "  NOTE: no agent CLIs found on PATH yet; install at least one before running scripts/teamwork.sh up."
fi

if [ "$failures" -gt 0 ]; then
  echo "" >&2
  echo "setup: $failures preflight check(s) failed. Fix the items above and re-run scripts/setup.sh." >&2
  exit 1
fi

# --- Repository setup (idempotent) ---
echo "==> Repository setup"
common_git="$(git -C "$here" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
if [ -n "$common_git" ]; then
  root="$(dirname "$common_git")"
else
  root="$(git -C "$here" rev-parse --show-toplevel 2>/dev/null || true)"
fi
if [ -z "$root" ] || ! git -C "$root" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "setup: could not locate git repository root from $here" >&2
  exit 1
fi

# 1) Configure git core.hooksPath -> scripts/git-hooks without clobbering unexpected custom hooks.
hooks_dir="$root/scripts/git-hooks"
target_hooks_canon="$(canon_dir "$hooks_dir" 2>/dev/null || printf '%s' "$hooks_dir")"
current_hooks="$(git -C "$root" config --get core.hooksPath 2>/dev/null || true)"

if [ -z "$current_hooks" ]; then
  git -C "$root" config core.hooksPath "$hooks_dir"
  echo "  ok:   git core.hooksPath -> $hooks_dir"
else
  trimmed_hooks="${current_hooks%/}"
  current_hooks_canon=""
  case "$trimmed_hooks" in
    /*) current_hooks_canon="$(canon_dir "$trimmed_hooks" 2>/dev/null || true)" ;;
    *)  current_hooks_canon="$(canon_dir "$root/$trimmed_hooks" 2>/dev/null || true)" ;;
  esac
  if [ "$trimmed_hooks" = "$hooks_dir" ] \
    || [ "$trimmed_hooks" = "scripts/git-hooks" ] \
    || [ "$trimmed_hooks" = "./scripts/git-hooks" ] \
    || { [ -n "$current_hooks_canon" ] && [ "$current_hooks_canon" = "$target_hooks_canon" ]; }; then
    if [ "$current_hooks" != "$hooks_dir" ]; then
      git -C "$root" config core.hooksPath "$hooks_dir"
      echo "  ok:   git core.hooksPath -> $hooks_dir (normalized from $current_hooks)"
    else
      echo "  ok:   git core.hooksPath -> $hooks_dir (already configured)"
    fi
  else
    echo "  WARN: git core.hooksPath is set to '$current_hooks' (left unchanged to avoid clobbering custom hooks)." >&2
    echo "        To enable teamwork pre-commit guards: git -C \"$root\" config core.hooksPath \"$hooks_dir\"" >&2
  fi
fi

if [ -f "$hooks_dir/pre-commit" ] && [ ! -x "$hooks_dir/pre-commit" ]; then
  echo "  WARN: $hooks_dir/pre-commit is not executable; run: chmod +x \"$hooks_dir/pre-commit\"" >&2
fi

# 2) Configure teamwork.device from TEAM_DEVICE / existing git config / gh api user --jq .login.
existing_device="$(git -C "$root" config --get teamwork.device 2>/dev/null || true)"
device=""
device_source=""
if [ -n "${TEAM_DEVICE:-}" ]; then
  device="$TEAM_DEVICE"
  device_source="TEAM_DEVICE"
elif [ -n "$existing_device" ]; then
  device="$existing_device"
  device_source="git config"
else
  device="$(gh api user --jq .login 2>/dev/null | head -n 1 | tr -d '\r\n' || true)"
  device_source="gh api user"
fi

if [ -z "$device" ]; then
  echo "setup: could not determine teamwork.device (set TEAM_DEVICE or run 'gh auth login')" >&2
  exit 1
fi

if [ "$existing_device" != "$device" ]; then
  git -C "$root" config teamwork.device "$device"
  echo "  ok:   git teamwork.device -> $device (from $device_source)"
else
  echo "  ok:   git teamwork.device -> $device (already configured)"
fi

# 3) Ensure local runtime directories exist.
mkdir -p "$root/.inbox" "$root/dashboard"
echo "  ok:   directories ready ($root/.inbox, $root/dashboard)"
if ! git -C "$root" check-ignore -q .inbox/x 2>/dev/null; then
  echo "  WARN: .inbox/ is not git-ignored; add '.inbox*' to .gitignore before committing." >&2
fi

# 4) Remind about .env and data/ without ever creating or reading secrets.
if [ -e "$root/.env" ]; then
  echo "  ok:   .env present (contents not read)"
else
  echo "  NOTE: .env is missing at $root/.env — create it locally for API keys (git-ignored; never commit secrets)."
fi

if [ -e "$root/data" ]; then
  echo "  ok:   data/ present"
else
  echo "  NOTE: data/ is missing at $root/data — put local datasets there if you have any (git-ignored, linked into worker worktrees)."
fi

if [ -n "$verify" ]; then
  echo "==> Verification (bash scripts/smoke_test.sh 1 — zero tokens)"
  bash "$here/smoke_test.sh" 1
fi

echo "Setup complete."
