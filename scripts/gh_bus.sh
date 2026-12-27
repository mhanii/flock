#!/usr/bin/env bash
# Post to the other laptop through GitHub Issues. Receiving is router.py's job.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
credentials='(^|[^A-Za-z0-9_-])(sk-(proj|ant|live|test|svcacct|admin)-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{20,}|xai-[A-Za-z0-9_-]{20,})|(^|[^A-Za-z0-9_])(gh[opusr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{35}|A(KIA|SIA)[0-9A-Z]{16})|-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----' # as flock/guards/secrets.py
usage() {
  cat <<'USAGE'
gh_bus.sh post <@target> "<message>" --label <fyi|request|answer|decision|handoff|blocker>
          [--urgent] [--issue N] [--title "..."] [--from <alias>] [--artifact "<branch>[:<path>]"] [--verify "<cmd>"]
USAGE
  exit 1
}
[ $# -ge 1 ] && [ "$1" = post ] || usage
shift
label="" issue="" title="" from="" artifact="" verify="" urgent=""
pos=()
while [ $# -gt 0 ]; do
  case "$1" in
    --) shift; while [ $# -gt 0 ]; do pos+=("$1"); shift; done; break ;;
    --urgent) urgent=1; shift ;;
    --label|--issue|--title|--from|--artifact|--verify)
      [ $# -ge 2 ] || usage
      case "$1" in
        --label) label="$2" ;; --issue) issue="$2" ;; --title) title="$2" ;;
        --from) from="$2" ;; --artifact) artifact="$2" ;; --verify) verify="$2" ;;
      esac
      shift 2 ;;
    --label=*) label="${1#*=}"; shift ;;
    --issue=*) issue="${1#*=}"; shift ;;
    --title=*) title="${1#*=}"; shift ;;
    --from=*) from="${1#*=}"; shift ;;
    --artifact=*) artifact="${1#*=}"; shift ;;
    --verify=*) verify="${1#*=}"; shift ;;
    *) pos+=("$1"); shift ;;
  esac
done
[ "${#pos[@]}" -eq 2 ] || usage
target="${pos[0]}"; text="${pos[1]}"
issue="${issue#\#}"
case "$label" in
  fyi) color=c5def5 ;; request) color=0e8a16 ;; answer) color=bfd4f2 ;;
  decision) color=fbca04 ;; handoff) color=5319e7 ;; blocker) color=d93f0b ;; *) usage ;;
esac
[ -n "$from" ] || from="$(python3 "$here/state.py" whoami)"
[ -n "$from" ] || from=human

# Parents and children always live on this laptop, so GitHub is never needed for them.
case "$label:$target" in
  blocker:*|fyi:*) ;;
  *:@children|*:children|*:@parent|*:parent)
    set -- --from "$from"
    [ -z "$urgent" ] || set -- "$@" --urgent
    [ -z "$artifact" ] || set -- "$@" --artifact "$artifact"
    [ -z "$verify" ] || set -- "$@" --verify "$verify"
    exec bash "$here/agentctl.sh" send "$@" -- "$target" "$text" ;;
esac

device="${TEAM_DEVICE:-$(git config teamwork.device || gh api user --jq .login)}"
# Checked before anything leaves this computer. It never prints the match.
if printf '%s\n' "$title" "$text" "$verify" "$artifact" | LC_ALL=C grep -Eq -- "$credentials"; then
  echo "gh_bus: the message seems to carry a credential, nothing posted" >&2; exit 1
fi
# The other laptop only sees what is pushed: publish the worker's branch under our own name.
artifact="$(printf '%s' "$artifact" | sed -E 's#^(agent/[a-z0-9_-]+)/#\1:#')"
branch="${artifact%%:*}"
case "$branch" in
  agent/*)
    if git show-ref --verify --quiet "refs/heads/$branch"; then
      remote_ref="refs/remotes/origin/$device/${branch#agent/}"
      git show-ref --verify --quiet "$remote_ref" \
        || git fetch -q origin "refs/heads/$device/${branch#agent/}:$remote_ref" 2>/dev/null || true
      git push -q --force-with-lease origin "$branch:refs/heads/$device/${branch#agent/}" || { echo "gh_bus: could not push $branch, nothing posted" >&2; exit 1; }
      artifact="origin/$device/${branch#agent/}${artifact#"$branch"}"
    else
      echo "gh_bus: there is no local branch $branch, nothing posted" >&2; exit 1
    fi ;;
esac

# No "@" before aliases in the header: GitHub would notify strangers with those names.
# Also strip any "@device" suffix (e.g. @main@bob -> main) so routing resolves cleanly.
clean_target="$(python3 -c 'import re, sys; print(", ".join(t.lstrip("@").partition("@")[0] for t in re.split(r"[,\s]+", sys.argv[1]) if t.strip("@")))' "$target")"
body="to: $clean_target
from: $from@$device
type: $label"
[ -z "$urgent" ] || [ "$label" = fyi ] || body="$body
urgent: true"
[ -z "$artifact" ] || body="$body
artifact: $artifact"
[ -z "$verify" ] || body="$body
verify: $verify"
body="$body

$text"
if [ -n "$issue" ]; then
  gh issue comment "$issue" --body "$body"
else
  gh label create "$label" --color "$color" --force >/dev/null
  [ -n "$title" ] || title="$(python3 -X utf8 -c 'import sys; print(next((l.strip() for l in sys.argv[1].splitlines() if l.strip()), sys.argv[2])[:70])' "$text" "$label")"
  gh issue create --title "$title" --label "$label" --body "$body"
fi
