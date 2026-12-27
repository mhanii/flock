#!/usr/bin/env bash
# live_test.sh <orchestrator> <worker> <worker>   each as <tool>[:<model>]. Uses a little real quota.
# Real agents in a throwaway repo, no GitHub. Two dependent rounds: the second task needs the
# answer of the first. Claude and Codex ask once to trust the folder: attach and accept.
set -eu
[ $# -eq 3 ] || { sed -n 2,5p "$0"; exit 1; }
src="$(cd "$(dirname "$0")/.." && pwd)"
box="$(cd "$(mktemp -d /tmp/teamwork-live.XXXXXX)" && pwd -P)" # an unpredictable name: /tmp is shared
if bash "$src/scripts/tmux.sh" list-sessions -F '#{session_name}' 2>/dev/null | grep -qE '^(agent-|team-)'; then
  echo "agents are already running: scripts/teamwork.sh down first" >&2; exit 1
fi
unset AGENT_ALIAS AGENT_ROLE AGENT_PARENT AGENT_DEPTH CLAUDECODE 2>/dev/null || true
export TEAM_DEVICE=live TEAM_DASHBOARD_PORT=8799
mkdir "$box/repo"; cd "$box/repo"; echo "folder: $box/repo"
cp -R "$src/scripts" "$src/.claude" "$src/AGENTS.md" "$src/.gitignore" .
ln -s AGENTS.md CLAUDE.md
git init -q; git add -A; git -c commit.gpgsign=false commit -qm init
trap 'bash scripts/teamwork.sh down' EXIT
bash scripts/teamwork.sh up --orch "$1" --worker "w1:$2" --worker "w2:$3" --detach
bash scripts/agentctl.sh send @main --from human "Ask w1 to commit a.txt with the word one, and w2 to commit b.txt with the word two. When both have reported, ask w1 to append to a.txt, on a new line, the word that w2 wrote. When w1 has reported again, check a.txt on its branch and write the last line of a.txt into the new file done.txt in your folder."
start=$(date +%s)
while [ ! -s done.txt ]; do
  [ $(($(date +%s) - start)) -lt "${LIVE_TIMEOUT:-600}" ] || break
  sleep 3
done
took=$(($(date +%s) - start))
echo "--- what main received"; cat .inbox/main.log || true
bad=""
[ "$(git show agent/w1:a.txt 2>&1)" = "one
two" ] || bad="$bad a.txt"
[ "$(git show agent/w2:b.txt 2>&1)" = two ] || bad="$bad b.txt"
[ "$(grep -c '^\[from w' .inbox/main.log 2>/dev/null)" -ge 3 ] 2>/dev/null || bad="$bad reports"
[ "$(cat done.txt 2>/dev/null)" = two ] || bad="$bad done.txt"
for f in .inbox/*.owes; do [ ! -e "$f" ] || bad="$bad $f"; done
[ -z "$bad" ] || { bash scripts/agentctl.sh list; for a in main w1 w2; do echo "--- $a"; bash scripts/agentctl.sh peek $a 25; done; echo "FAIL:$bad"; exit 1; }
echo "PASS $1 + $2 + $3 in $took s"
