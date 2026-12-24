#!/usr/bin/env bash
# smoke_test.sh 1..8   Zero LLM tokens: fake CLIs, throwaway repo, private tmux server.
set -eu
src="$(cd "$(dirname "$0")/.." && pwd)"
box="$(cd "$(mktemp -d /tmp/tw.XXXXXX)" && pwd -P)"
unset CODEX_THREAD_ID ANTIGRAVITY_AGENT GROK_AGENT AGENT_ALIAS AGENT_ROLE AGENT_PARENT AGENT_DEPTH CLAUDECODE AI_AGENT TMUX TEAM_PERMISSIONS TEAM_TUI 2>/dev/null || true
export CODEX_HOME="$box/codex" CLAUDE_CONFIG_DIR="$box/claude" TEAM_SKIP_TRUST=1 TMUX_TMPDIR="$box" TEAM_TMUX_SOCKET="$box/team" TEAM_DEVICE=alice PATH="$box/bin:$PATH"
trap 'bash "$src/scripts/tmux.sh" kill-server 2>/dev/null || true; tmux kill-server 2>/dev/null || true; rm -rf "$box"' EXIT
mkdir -p "$box/bin" "$box/repo" "$box/claude"
for t in claude agy grok; do printf '#!/bin/sh\nexec sleep 600\n' > "$box/bin/$t"; chmod +x "$box/bin/$t"; done
for t in notify-send osascript; do printf '#!/bin/sh\necho "$@" >> "%s/notified"\n' "$box" > "$box/bin/$t"; chmod +x "$box/bin/$t"; done
cp -R "$src/scripts" "$box/repo/"
cd "$box/repo"
git init -q
cp "$src/.gitignore" .
git config user.name t; git config user.email t@t; git config commit.gpgsign false
git add . && git commit -qm init
ctl="bash scripts/agentctl.sh"
ttmux="bash scripts/tmux.sh"

ok() { echo "  ok: $1"; }
fail() { echo "  FAIL: $1"; exit 1; }
refused() { local want="$1" out; shift; if out="$("$@" 2>&1)"; then fail "not refused: $*"; fi
  case "$out" in *"$want"*) ok "$out" ;; *) fail "$out" ;; esac; }
mail() { if grep -q "$2" ".inbox/$1.pending" 2>/dev/null; then ok "$1 got '$2'"; else fail "$1 missed '$2'"; fi; }
human() { python3 -c 'import os, pty, sys; sys.exit(os.waitstatus_to_exitcode(pty.spawn(sys.argv[1:])))' "$@" </dev/null; } # with a terminal
nomail() { if grep -q "$2" ".inbox/$1.pending" 2>/dev/null; then fail "$1 got '$2'"; else ok "$1 did not get '$2'"; fi; }

case "${1:-}" in
1) echo "1. spawn guardrails and registry"
  echo KEY=1 > .env; mkdir data; echo rows > data/set.csv
  env CLAUDECODE=1 AI_AGENT=1 CODEX_THREAD_ID=tid GROK_AGENT=1 ANTIGRAVITY_AGENT=1 CLAUDE_CODE_SESSION_ID=s1 \
    $ctl spawn main --role orchestrator --tool claude --model opus --prompt "--help"
  mail main "what: --help"
  ! $ttmux show-environment -g | grep -qE '^(CLAUDECODE|AI_AGENT|CODEX_THREAD_ID|GROK_AGENT|ANTIGRAVITY_AGENT|AGENT_ALIAS|AGENT_INSTANCE|CLAUDE_CODE_)=' \
    && ok "tmux global env does not inherit agent marks" || fail "leaked agent marks into tmux global env"
  $ttmux set-environment -g CODEX_THREAD_ID leaked
  env CLAUDECODE=1 CODEX_THREAD_ID=tid TEAM_DASHBOARD_PORT=18765 bash scripts/teamwork.sh up --detach >/dev/null
  ! $ttmux show-environment -g | grep -qE '^(CLAUDECODE|AI_AGENT|CODEX_THREAD_ID|GROK_AGENT|ANTIGRAVITY_AGENT|AGENT_ALIAS|AGENT_INSTANCE|CLAUDE_CODE_)=' \
    && ok "teamwork up cleans leaked agent marks from tmux global env" || fail "teamwork up leaked agent marks"
  $ttmux kill-session -t =team-router 2>/dev/null || true; $ttmux kill-session -t =team-dashboard 2>/dev/null || true
  refused "account must be 1 or 2" $ctl spawn bad --role worker --tool agy --account 3
  refused "only for --tool agy" $ctl spawn bad --role worker --tool codex --account 2
  refused "cannot be used with --external" $ctl spawn bad --role worker --tool agy --account 2 --external
  refused "depth 3 exceeds" env AGENT_DEPTH=2 $ctl spawn deep --role worker --tool agy
  $ctl spawn api --role worker --tool agy --model gemini-x --parent main
  if $ctl peek ap >/dev/null 2>&1; then fail "peek silently succeeded on a missing prefix"; fi
  $ctl peek main >/dev/null  # a blank pane is still a successful capture
  ok "peek distinguishes a missing session from an empty pane"
  $ctl spawn web --role worker --tool grok --parent main
  $ctl spawn four --role worker --tool agy --parent main
  refused "limit is 4" $ctl spawn five --role worker --tool agy
  $ctl list
  python3 - <<'PY'
import json
a = {x["alias"]: x for x in json.load(open(".inbox/agents.json"))}
assert set(a) == {"main", "api", "web", "four"} and a["api"]["model"] == "gemini-x" and a["web"]["tool"] == "grok"
assert a["api"]["branch"] == "agent/api" and a["api"]["depth"] == 1 and a["api"]["external"] is False
PY
  [ -d ../worktree-api ] && ok "registry and worktrees are right" || fail "registry and worktrees are right"
  [ -f ../worktree-api/.env ] && [ -f ../worktree-api/data/set.csv ] && [ -z "$(git -C ../worktree-api status --short)" ] \
    && ok "worktrees see .env and data, git does not" || fail "worktrees see .env and data, git does not"
  $ttmux kill-session -t =agent-web; sleep 2
  grep -q "session of web ended" "$box/notified" && ok "the human is told when a session dies" || fail "no notice"
  mail main "session of web ended"; $ctl spawn five --role worker --tool agy --parent main
  AGENT_INSTANCE=previous python3 scripts/state.py exited five
  nomail main "session of five ended"
  $ctl list | awk '{print $1}' | grep -qx five || fail "stale EXIT removed a newer worker"
  refused "not reachable" env AGENT_ALIAS=main TEAM_TMUX_SOCKET="$box/none" $ctl spawn six --role worker --tool agy
  python3 -c 'import json; p=".inbox/agents.json"; a=json.load(open(p)); [x.update(created=0) for x in a]; json.dump(a, open(p, "w"))'
  refused "not reachable" env AGENT_ALIAS=main TEAM_TMUX_SOCKET="$box/none" $ctl spawn six --role worker --tool agy
  mkdir "$box/denied"
  printf '#!/bin/sh\necho "Operation not permitted" >&2; exit 1\n' > "$box/denied/tmux"
  chmod +x "$box/denied/tmux"
  refused "not reachable" env PATH="$box/denied:$PATH" $ctl kill four
  refused "not reachable" env PATH="$box/denied:$PATH" python3 scripts/state.py clear
  printf '#!/bin/sh\ncase " $* " in *" list-sessions "*) echo agent-main; echo agent-four ;; *) exit 1 ;; esac\n' > "$box/denied/tmux"
  refused "could not stop" env PATH="$box/denied:$PATH" $ctl kill four
  refused "could not stop main" env PATH="$box/denied:$PATH" python3 scripts/state.py clear --stop
  $ctl list | awk '{print $1}' | grep -qx four || fail "failed kill lost a live registration"
  $ctl kill four; nomail main "session of four"
  $ctl spawn a-long-alias-of-27-letters --role worker --tool agy --parent api
  $ctl list | awk '{ print $1 }' | grep -qx a-long-alias-of-27-letters && ok "long aliases stay readable" || fail "list"
  refused "depth 3 exceeds" env -u AGENT_DEPTH -u AGENT_ALIAS bash ../worktree-a-long-alias-of-27-letters/scripts/agentctl.sh spawn x --role worker --tool agy --parent main
  $ctl kill five; mkdir ../worktree-taken; refused "not a worktree of this repo" $ctl spawn taken --role worker --tool agy
  git worktree add -q -b unrelated ../worktree-reuse
  refused "not on agent/reuse" $ctl spawn reuse --role worker --tool agy
  [ "$(git -C ../worktree-reuse branch --show-current)" = unrelated ] || fail "changed existing checkout"
  git -C ../worktree-reuse checkout -qb agent/reuse
  $ctl spawn reuse --role worker --tool agy
  python3 scripts/state.py unregister reuse  # model an interrupted kill with a live session
  refused "already running" $ctl spawn reuse --role worker --tool agy --external
  python3 scripts/state.py clear --stop
  if $ctl peek main >/dev/null 2>&1; then fail "registered session survived shutdown"; fi
  $ctl peek reuse >/dev/null || fail "registry shutdown stopped an unregistered session"
  python3 -c 'import json, os; p=".inbox/agents.json"; json.dump([{"alias":"cxorch","role":"orchestrator","tool":"codex","model":None,"parent":None,"worktree":os.getcwd(),"branch":"main","depth":0,"external":False,"created":0}], open(p, "w"))'
  human python3 scripts/state.py prune && ! $ctl list | awk 'NR>1{print $1}' | grep -qx cxorch \
    && ok "human can prune a dead codex orchestrator" || fail "dead codex orchestrator blocked human prune"
  bash scripts/teamwork.sh down >/dev/null
  python3 -c '
import os, pty, subprocess, sys
m, s = pty.openpty()
p = subprocess.Popen(["bash", "scripts/teamwork.sh", "up", "--orch", "claude"],
                     stdin=subprocess.DEVNULL, stdout=s, stderr=s, env=dict(os.environ, TEAM_DASHBOARD_PORT="18765"))
os.close(s)
while True:
    try:
        if not os.read(m, 4096): break
    except OSError: break
os.close(m); sys.exit(p.wait())
' && ok "teamwork up skips attach when stdin is not a tty" || fail "teamwork up failed without stdin tty"
  bash scripts/teamwork.sh down >/dev/null
  printf '#!/bin/sh\nprintf "%%s\\n" "$@" > "%s/grok-orch.args"\nexec sleep 600\n' "$box" > "$box/bin/grok"
  $ctl spawn gmain --role orchestrator --tool grok --model grok-test >/dev/null
  sleep 2
  grep -qx -- '--rules' "$box/grok-orch.args" && grep -q 'scripts/agentctl.sh watch' "$box/grok-orch.args" && ! grep -qx -- '--single' "$box/grok-orch.args" \
    && ok "grok orchestrator opens interactive window with watch prompt" || fail "grok orchestrator args: $(cat "$box/grok-orch.args" 2>/dev/null)"
  printf '#!/bin/sh\nprintf "%%s\\n" "$@" > "%s/attach.args"\n' "$box" > "$box/bin/tmux"; chmod +x "$box/bin/tmux"
  TMUX="$TEAM_TMUX_SOCKET,123,0" $ctl attach gmain
  grep -qx 'switch-client' "$box/attach.args" && grep -qx '=agent-gmain' "$box/attach.args" \
    && ok "agentctl attach switches client when already inside team tmux" || fail "attach args: $(cat "$box/attach.args")"
  $ctl spawn corch --role orchestrator --tool claude >/dev/null
  cat > "$box/bin/tmux" <<SH
#!/bin/sh
printf '%s\n' "\$*" >> "$box/tmux-steer.log"
case " \$* " in
  *" list-sessions "*) printf 'agent-gmain\nagent-corch\n' ;;
  *" capture-pane "*) printf '%s\n' "\${FAKE_GROK_PANE:-}" ;;
esac
SH
  chmod +x "$box/bin/tmux"
  : > "$box/tmux-steer.log"
  FAKE_GROK_PANE="$(printf '  ▾ Queued 1\n    #1 URGENT message arrived\n  ╭───╮\n  │ ❯ │\n  ╰───╯\n  Enter:send now  │  Shift+Tab:mode\n')" \
    $ctl send @gmain "urgent-busy" --urgent >/dev/null
  [ "$(grep -c 'send-keys .* Enter$' "$box/tmux-steer.log")" = 2 ] && grep -q 'capture-pane' "$box/tmux-steer.log" \
    && ok "urgent steer sends follow-up Enter when Grok TUI shows Enter:send now" || fail "busy steer log: $(cat "$box/tmux-steer.log")"
  : > "$box/tmux-steer.log"
  FAKE_GROK_PANE="$(printf '  ▾ Queued 1\n  ╭───╮\n  │ ❯ │\n  ╰───╯\n  Shift+Tab:mode\n')" \
    $ctl send @gmain "urgent-queued-only" --urgent >/dev/null
  [ "$(grep -c 'send-keys .* Enter$' "$box/tmux-steer.log")" = 2 ] \
    && ok "urgent steer sends follow-up Enter when Grok TUI shows Queued widget" || fail "queued-only steer log: $(cat "$box/tmux-steer.log")"
  : > "$box/tmux-steer.log"
  FAKE_GROK_PANE="$(printf 'discussed Enter:send now and Queued 1 earlier\n  ╭───╮\n  │ ❯ │\n  ╰───╯\n  Shift+Tab:mode  │  Ctrl+c:cancel\n')" \
    $ctl send @gmain "urgent-idle" --urgent >/dev/null
  [ "$(grep -c 'send-keys .* Enter$' "$box/tmux-steer.log")" = 1 ] && grep -q 'capture-pane' "$box/tmux-steer.log" \
    && ok "urgent steer sends single Enter when Grok TUI is idle (even with prose above input box)" || fail "idle steer log: $(cat "$box/tmux-steer.log")"
  : > "$box/tmux-steer.log"
  rm -f .inbox/corch.waiter
  $ctl send @corch "urgent-corch-busy" --urgent >/dev/null
  [ "$(grep -c 'send-keys .* Enter$' "$box/tmux-steer.log")" = 1 ] && ! grep -q 'capture-pane' "$box/tmux-steer.log" \
    && ok "urgent steer injects into busy claude orchestrator when no waiter is alive" || fail "corch busy log: $(cat "$box/tmux-steer.log")"
  : > "$box/tmux-steer.log"
  printf '%s' "$$" > .inbox/corch.waiter
  $ctl send @corch "urgent-corch-idle" --urgent >/dev/null
  [ "$(grep -c 'send-keys' "$box/tmux-steer.log")" = 0 ] \
    && ok "urgent steer skips tmux typing for idle claude orchestrator with live waiter" || fail "corch idle log: $(cat "$box/tmux-steer.log")"
  rm "$box/bin/tmux"
  $ctl kill corch >/dev/null
  $ctl kill gmain >/dev/null
  refused "TEAM_PERMISSIONS" env TEAM_PERMISSIONS=bogus $ctl spawn badp --role worker --tool grok
  $ctl spawn gdef --role orchestrator --tool grok >/dev/null
  sleep 2
  grep -qx -- '--always-approve' "$box/grok-orch.args" && grep -qx -- '--trust' "$box/grok-orch.args" && ! grep -qx -- '--permission-mode' "$box/grok-orch.args" \
    && ok "spawn defaults to bypass (--always-approve --trust) for grok" || fail "default grok args: $(cat "$box/grok-orch.args" 2>/dev/null)"
  $ctl kill gdef >/dev/null
  $ctl spawn gauto --role orchestrator --tool grok --auto-permissions >/dev/null
  sleep 2
  grep -qx -- '--permission-mode' "$box/grok-orch.args" && grep -qx -- '--trust' "$box/grok-orch.args" && ! grep -qx -- '--always-approve' "$box/grok-orch.args" \
    && ok "spawn --auto-permissions passes --permission-mode auto --trust to grok" || fail "auto grok args: $(cat "$box/grok-orch.args" 2>/dev/null)"
  $ctl kill gauto >/dev/null
  printf '#!/bin/sh\nprintf "%%s\\n" "$@" > "%s/agy-tui.args"\nexec sleep 600\n' "$box" > "$box/bin/agy"
  chmod +x "$box/bin/agy"
  $ctl spawn amain --role orchestrator --tool agy >/dev/null
  sleep 2
  grep -qx -- '--prompt-interactive' "$box/agy-tui.args" && grep -qx -- '--dangerously-skip-permissions' "$box/agy-tui.args" \
    && grep -qx -- '--settings' "$box/agy-tui.args" && grep -q 'trustedWorkspaces' "$box/agy-tui.args" && grep -q 'watch --once' "$box/agy-tui.args" \
    && ok "agy orchestrator opens interactive TUI with trustedWorkspaces and watch --once" || fail "agy orch args: $(cat "$box/agy-tui.args" 2>/dev/null)"
  $ctl spawn atui --role worker --tool agy --tui --parent amain >/dev/null
  sleep 2
  grep -qx -- '--prompt-interactive' "$box/agy-tui.args" && grep -q 'worktree-atui' "$box/agy-tui.args" \
    && ok "agy --tui worker opens interactive TUI with trusted worktree" || fail "agy worker tui args: $(cat "$box/agy-tui.args" 2>/dev/null)"
  $ctl kill atui >/dev/null
  $ctl kill amain >/dev/null
  # Pre-trust helper: claude JSON & codex TOML (including Python 3.9 fallback, symlinks, modes, corrupt/RO safety).
  python3 - "$box" <<'PY'
import json, os, stat, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, "scripts")
import state

box = Path(sys.argv[1])
cdir = box / "trust-claude"
xdir = box / "trust-codex"
target = box / "trust-target"
cdir.mkdir(); xdir.mkdir(); target.mkdir()
cjson = cdir / ".claude.json"
cjson.write_text(json.dumps({"theme": "dark", "projects": None}) + "\n", encoding="utf-8")
os.chmod(cjson, 0o640)
xtoml = xdir / "config.toml"
xtoml.write_text('# keep comment\nmodel = "gpt-5"\n', encoding="utf-8")
os.chmod(xtoml, 0o644)

with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(cdir), "CODEX_HOME": str(xdir)}):
    state.trust_dir("claude", str(target))
    state.trust_dir("codex", str(target))
    # Idempotent second call must not duplicate entries.
    state.trust_dir("codex", str(target))

cdata = json.loads(cjson.read_text(encoding="utf-8"))
assert cdata["theme"] == "dark" and cdata["projects"][str(target)]["hasTrustDialogAccepted"] is True, cdata
assert stat.S_IMODE(cjson.stat().st_mode) == 0o640
xtext = xtoml.read_text(encoding="utf-8")
assert "# keep comment" in xtext and xtext.count(f'[projects.{json.dumps(str(target))}]') == 1, xtext
assert stat.S_IMODE(xtoml.stat().st_mode) == 0o644

# Python 3.9 fallback parser handles [projects."..."], [projects] inline table, and \U escapes.
sample = '''
[projects]
"/inline/path" = { trust_level = "trusted" }
'/single/path' = { trust_level = "untrusted" }

[projects."/header/\\U00000061"]
trust_level = "trusted"
'''
parsed = state._parse_codex_projects_fallback(sample)
assert {"/inline/path", "/single/path", "/header/a"} <= parsed, parsed

# Symlinks and corrupt files are skipped cleanly without raising or overwriting.
sym = box / "trust-sym"
sym.mkdir()
real_f = box / "real-claude.json"
real_f.write_text('{"keep": 1}\n', encoding="utf-8")
(sym / ".claude.json").symlink_to(real_f)
bad_dir = box / "trust-bad"
bad_dir.mkdir()
(bad_dir / ".claude.json").write_text("{broken json", encoding="utf-8")
(bad_dir / "config.toml").write_text("= invalid toml [", encoding="utf-8")
with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(sym)}):
    state.trust_dir("claude", str(target))
assert json.loads(real_f.read_text()) == {"keep": 1}
with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(bad_dir), "CODEX_HOME": str(bad_dir)}):
    state.trust_dir("claude", str(target))
    state.trust_dir("codex", str(target))
assert (bad_dir / ".claude.json").read_text() == "{broken json"
assert (bad_dir / "config.toml").read_text() == "= invalid toml ["
assert state._parse_codex_projects_fallback("= invalid toml [") is None
assert state._parse_codex_projects_fallback('projects = { "/a" = { trust_level = "trusted" } }\n') is None
inline_dir = box / "trust-inline"
inline_dir.mkdir()
inline_raw = 'projects = { "/a" = { trust_level = "trusted" } }\n'
(inline_dir / "config.toml").write_text(inline_raw, encoding="utf-8")
with patch.dict(os.environ, {"CODEX_HOME": str(inline_dir)}):
    state.trust_dir("codex", str(target))
assert (inline_dir / "config.toml").read_text() == inline_raw
print("  ok: trust_dir pre-trusts claude/codex safely (modes, idempotency, py3.9 TOML, inline/corrupt/symlink guards)")
PY
  ;;
2) echo "2. scoped routing"
  for o in one two; do $ctl spawn $o --role orchestrator --tool claude --external; done
  for w in a1:one a2:one b1:two; do $ctl spawn "${w%%:*}" --role worker --tool codex --parent "${w#*:}" --external; done
  $ctl send @children "to-children" --from one
  mail a1 to-children; mail a2 to-children; nomail b1 to-children; nomail two to-children
  AGENT_ALIAS=b1 $ctl report "b1-report" --artifact agent/b1/x.py --verify "make test"
  mail two "artifact: agent/b1:x.py"
  mail two b1-report; nomail one b1-report; nomail a1 b1-report
  $ctl send @one "--dash-send" >/dev/null
  grep -q -- "--dash-send" .inbox/one.pending && ok "send handles leading-dash message" || fail "send dash message"
  AGENT_ALIAS=b1 $ctl report "--dash-report" --artifact agent/b1:x.py --verify "-v" >/dev/null
  grep -q -- "--dash-report" .inbox/two.pending && ok "report handles leading-dash message and verify" || fail "report dash message"
  $ctl send @a1 "regular-queued" >/dev/null
  $ctl send @a1 "urgent-first" --urgent >/dev/null
  [ -e .inbox/a1.urgent ] || fail "urgent mark not created"
  python3 -c 'import re, sys; sys.path.insert(0, "scripts"); import state
m = state.take("a1")
assert re.search(r"URGENT.*urgent-first.*regular-queued", m, re.S), m
assert not (state.INBOX / "a1.urgent").exists()' && ok "urgent mail jumps ahead of regular queue and clears mark on take" || fail "urgent ordering"
  $ctl spawn wt --role worker --tool agy --parent two
  (cd ../worktree-wt && env -u AGENT_ALIAS bash scripts/agentctl.sh report "no-env" --artifact x --verify y); mail two no-env
  refused "only a human" bash ../worktree-wt/scripts/agentctl.sh ack
  mkdir -p docs && echo x > ../worktree-wt/CONTRACT && (cd ../worktree-wt && mkdir -p docs && mv CONTRACT docs/CONTRACT.md && git add docs)
  refused "Not yours to commit" git -C ../worktree-wt -c core.hooksPath="$PWD/scripts/git-hooks" commit -m x
  git -C ../worktree-wt reset -q --hard; mkdir -p docs; echo v2 > docs/CONTRACT.md; git add docs; git commit -qm "contract by a human"
  (cd ../worktree-wt; echo w > w.txt; git add w.txt; git -c core.hooksPath="$box/repo/scripts/git-hooks" commit -qm w
   AI_AGENT=1 git -c core.hooksPath="$box/repo/scripts/git-hooks" merge -q -m merge "$(git -C "$box/repo" branch --show-current)") && ok "an agent can merge a contract change" || fail "an agent can merge a contract change"
  echo v3 > docs/CONTRACT.md; git add docs
  refused "Not yours to commit" env AI_AGENT=1 git -c core.hooksPath="$PWD/scripts/git-hooks" commit -m x
  git checkout -q -- docs 2>/dev/null; git reset -q --hard; git mv docs/CONTRACT.md moved.md
  refused "docs/CONTRACT.md" env CODEX_THREAD_ID=1 git -c core.hooksPath="$PWD/scripts/git-hooks" commit -m x
  git reset -q --hard; $ctl send @orchestrators "to-orchs"; mail one to-orchs; mail two to-orchs; nomail a1 to-orchs
  # Secret & PII pre-commit check runs for humans too; normal commits including "task-one" pass.
  printf 'task-one normal text\n' > clean.txt; git add clean.txt
  git -c core.hooksPath="$PWD/scripts/git-hooks" commit -qm clean && ok "pre-commit allows normal commits (including task-one)" || fail "false positive on clean commit"
  python3 -c 'open("leak.txt","w").write("key=" + "sk-" + "a"*24 + "\n")'; git add leak.txt
  refused "possible secret or personal data" git -c core.hooksPath="$PWD/scripts/git-hooks" commit -m leak
  python3 -c 'open("leak.txt","w").write("contact: " + "alice" + "@example.com\n")'; git add leak.txt
  refused "Raw email" git -c core.hooksPath="$PWD/scripts/git-hooks" commit -m leak-email
  python3 -c 'open("leak.txt","w").write("acct: " + "FR76" + " 3000 6000 0112 3456 7890 189\n")'; git add leak.txt
  refused "IBAN" git -c core.hooksPath="$PWD/scripts/git-hooks" commit -m leak-iban
  git reset -q --hard; rm -f leak.txt
  # setup.sh preflight, idempotent repo setup, non-clobbering hooksPath, hints, and --verify.
  [ -x scripts/setup.sh ] && ok "setup.sh is executable" || fail "setup.sh is not executable"
  mkdir -p "$box/setup-bin" "$box/setup-repo" "$box/old-bin"
  cat > "$box/setup-bin/gh" <<'SH'
#!/bin/sh
case "${1:-}" in
  --version) echo "gh version 2.65.0 (2026-01-01)" ;;
  auth) [ -z "${FAKE_GH_UNAUTH:-}" ] || exit 1; echo "Logged in to github.com account ghlogin" ;;
  api) echo "ghlogin" ;;
  *) exit 0 ;;
esac
SH
  chmod +x "$box/setup-bin/gh"
  cp -R "$src/scripts" "$box/setup-repo/"
  cp "$src/.gitignore" "$box/setup-repo/"
  git -C "$box/setup-repo" init -q
  git -C "$box/setup-repo" config user.name t; git -C "$box/setup-repo" config user.email t@t; git -C "$box/setup-repo" config commit.gpgsign false
  git -C "$box/setup-repo" add . && git -C "$box/setup-repo" commit -qm init
  out="$(cd "$box/setup-repo" && env -u TEAM_DEVICE GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PATH="$box/setup-bin:$PATH" ./scripts/setup.sh)"
  [ "$(git -C "$box/setup-repo" config --local core.hooksPath)" = "$box/setup-repo/scripts/git-hooks" ] \
    && [ "$(git -C "$box/setup-repo" config --local teamwork.device)" = "ghlogin" ] \
    && [ -d "$box/setup-repo/.inbox" ] && [ -d "$box/setup-repo/dashboard" ] \
    && [ ! -e "$box/setup-repo/.env" ] && [ ! -e "$box/setup-repo/data" ] \
    && [ -z "$(git -C "$box/setup-repo" status --short)" ] \
    || fail "setup.sh first run state wrong: $out"
  case "$out" in *".env is missing"*"data/ is missing"*) ;; *) fail "setup.sh missed .env/data reminders: $out" ;; esac
  case "$out" in *"claude ("*) ;; *) fail "setup.sh missed installed CLI report: $out" ;; esac
  (cd "$box/setup-repo" && env -u TEAM_DEVICE GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PATH="$box/setup-bin:$PATH" ./scripts/setup.sh >/dev/null) \
    && [ "$(git -C "$box/setup-repo" config --local core.hooksPath)" = "$box/setup-repo/scripts/git-hooks" ] \
    && [ "$(git -C "$box/setup-repo" config --local teamwork.device)" = "ghlogin" ] \
    && ok "setup.sh works cleanly and idempotently" || fail "setup.sh not idempotent"
  (cd "$box/setup-repo" && env TEAM_DEVICE=custom-dev GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PATH="$box/setup-bin:$PATH" ./scripts/setup.sh >/dev/null)
  [ "$(git -C "$box/setup-repo" config --local teamwork.device)" = "custom-dev" ] || fail "setup.sh ignored TEAM_DEVICE"
  (cd "$box/setup-repo" && env -u TEAM_DEVICE GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PATH="$box/setup-bin:$PATH" ./scripts/setup.sh >/dev/null)
  [ "$(git -C "$box/setup-repo" config --local teamwork.device)" = "custom-dev" ] \
    && ok "setup.sh respects TEAM_DEVICE and preserves existing teamwork.device" || fail "setup.sh clobbered existing teamwork.device"
  git -C "$box/setup-repo" config --local core.hooksPath /tmp/my-custom-hooks
  warn_out="$(cd "$box/setup-repo" && env -u TEAM_DEVICE GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PATH="$box/setup-bin:$PATH" ./scripts/setup.sh 2>&1)"
  [ "$(git -C "$box/setup-repo" config --local core.hooksPath)" = "/tmp/my-custom-hooks" ] \
    && case "$warn_out" in *"left unchanged"*) true ;; *) false ;; esac \
    && ok "setup.sh preserves unexpected custom core.hooksPath" || fail "setup.sh clobbered custom hooksPath: $warn_out"
  git -C "$box/setup-repo" config --local core.hooksPath scripts/git-hooks
  (cd "$box/setup-repo" && env -u TEAM_DEVICE GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PATH="$box/setup-bin:$PATH" ./scripts/setup.sh >/dev/null)
  [ "$(git -C "$box/setup-repo" config --local core.hooksPath)" = "$box/setup-repo/scripts/git-hooks" ] \
    && ok "setup.sh normalizes matching relative core.hooksPath" || fail "setup.sh failed on relative hooksPath"
  printf '#!/bin/sh\necho "tmux 2.9a"\n' > "$box/old-bin/tmux"; chmod +x "$box/old-bin/tmux"
  if old_out="$(cd "$box/setup-repo" && env -u TEAM_DEVICE GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PATH="$box/old-bin:$box/setup-bin:$PATH" ./scripts/setup.sh 2>&1)"; then
    fail "setup.sh accepted tmux 2.9a"
  fi
  case "$old_out" in *"too old"*"install"*"tmux"*) ok "setup.sh rejects outdated tools with OS install hints" ;; *) fail "bad outdated output: $old_out" ;; esac
  if unauth_out="$(cd "$box/setup-repo" && env -u TEAM_DEVICE FAKE_GH_UNAUTH=1 GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PATH="$box/setup-bin:$PATH" ./scripts/setup.sh 2>&1)"; then
    fail "setup.sh accepted unauthenticated gh"
  fi
  case "$unauth_out" in *"gh auth login"*) ok "setup.sh rejects unauthenticated gh with login hint" ;; *) fail "bad unauth output: $unauth_out" ;; esac
  printf '#!/usr/bin/env bash\n[ "${1:-}" = 1 ] && echo "VERIFIED_SMOKE_1" || exit 1\n' > "$box/setup-repo/scripts/smoke_test.sh"
  ver_out="$(cd "$box/setup-repo" && env -u TEAM_DEVICE GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PATH="$box/setup-bin:$PATH" ./scripts/setup.sh --verify)"
  case "$ver_out" in *"VERIFIED_SMOKE_1"*) ok "setup.sh --verify runs smoke_test.sh 1" ;; *) fail "setup.sh --verify failed: $ver_out" ;; esac ;;
3) echo "3. Stop hook"
  export AGENT_ALIAS=test
  out="$(echo '{}' | bash scripts/inbox_hook.sh stop)" && [ -z "$out" ] && ok "empty mailbox: exit 0, no output" || fail "empty mailbox: exit 0, no output"
  printf 'hello "quoted"\nsecond line\n' > .inbox/test.pending 2>/dev/null || { mkdir -p .inbox; printf 'hello "quoted"\nsecond line\n' > .inbox/test.pending; }
  out="$(echo '{}' | bash scripts/inbox_hook.sh stop)"; echo "  $out"
  printf '%s' "$out" | python3 -c '
import json, sys
r = json.load(sys.stdin)
assert r == {"decision": "block", "reason": "INCOMING MESSAGE FOR test:\nhello \"quoted\"\nsecond line"}'
  [ ! -e .inbox/test.pending ] && ok "block JSON is valid, mailbox cleared" || fail "block JSON is valid, mailbox cleared"
  python3 - <<'PY'
import io, os, sys
from unittest.mock import patch
sys.path.insert(0, "scripts")
import state
# Delay the recovery child's startup until after a user prompt, without touching real tmux.
for cancel, error, delay in [(True, "rate_limit", 600), (False, "unknown", 120)]:
    with patch.object(state, "owns_mailbox", return_value=True), patch.object(state.subprocess, "Popen") as start:
        start.return_value.pid = os.getpid()
        with patch.object(sys, "stdin", io.StringIO('{"error":"%s"}' % error)):
            state.hook("failed")
        argv = start.call_args.args[0][1:]
        assert argv == [state.__file__, "nudge", "test", str(delay), "--registered"]
        if cancel:
            state.hook("prompt")
    with patch.object(state, "live_sessions", return_value={"test"}), patch.object(state.time, "sleep"), \
         patch.object(state, "run") as tmux:
        with patch.object(sys, "argv", argv):
            assert state.main() == 0
        assert tmux.call_count == (0 if cancel else 2), tmux.call_args_list
print("  ok: a prompt cancels even a late-starting nudge, uncancelled recovery still runs")

# Direct recovery via the existing CLI has no StopFailure parent to register its PID.
with patch.object(sys, "argv", ["state.py", "nudge", "test", "120"]), \
     patch.object(state, "live_sessions", return_value={"test"}), patch.object(state.time, "sleep"), \
     patch.object(state, "run") as tmux:
    assert state.main() == 0
    assert tmux.call_count == 2, tmux.call_args_list
print("  ok: a directly requested nudge still registers and runs")

# Pause after the waiter's idle check. Either a newer waiter registers or Stop opens a task.
take = state.take
for mark in ("waiter", "owes"):
    state.deliver(["test"], "from main", "next-task")
    def raced(*args, **kwargs):
        (state.INBOX / f"test.{mark}").write_text("other")
        return take(*args, **kwargs)
    with patch.object(state, "owns_mailbox", return_value=True), patch.object(state, "take", raced), \
         patch.object(state, "run", return_value="1"), patch.object(state.time, "sleep", side_effect=[None, None]), \
         patch.object(state, "alive", side_effect=[True, False]):
        assert state.hook("wait") == 0, mark
    assert "next-task" in take("test")
print("  ok: waiter rechecks ownership and open tasks when claiming mail")
PY
  . scripts/tool_adapters.sh
  text="$(printf '%s\n' '{"type":"thread.started","thread_id":"resume-me"}' \
      '{"type":"progress","part":"waiting"}' \
      '{"type":"item.completed","item":{"type":"agent_message","text":"finished"}}' | adapter_events "$box/session")"
  [ "$text" = finished ] && [ "$(cat "$box/session")" = resume-me ] || fail "lost the final text or session"
  if printf '%s\n' '{"type":"turn.failed","thread_id":"bad","item":"invalid"}' | adapter_events "$box/session" 2>/dev/null; then
    fail "adapter accepted a failed turn"
  fi
  [ "$(cat "$box/session")" = resume-me ] || fail "failed event replaced resumable session"
  ok "non-object progress parts do not discard valid output or hide a failed turn"
  # Streaming visibility: tool steps go to stderr and TEAM_PROGRESS_FILE, only final text to stdout.
  text="$(printf '%s\n' \
    '{"type":"system","subtype":"init","session_id":"g1"}' \
    '{"type":"tool_call","subtype":"started","tool_call":{"shellToolCall":{"args":{"command":"pytest -q"}}}}' \
    '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"all green"}]}}' \
    '{"type":"result","subtype":"success","is_error":false,"result":"all green","session_id":"g1"}' \
    | TEAM_PROGRESS_FILE="$box/grok.prog" adapter_stream grok "$box/g.sess" 2>"$box/grok.err")"
  [ "$text" = "all green" ] && grep -q 'shell: pytest -q' "$box/grok.err" && grep -q 'shell: pytest -q' "$box/grok.prog" \
    || fail "grok stream visibility broken: out=$text err=$(cat "$box/grok.err")"
  if printf '%s\n' '{"type":"system","subtype":"init","session_id":"g2"}' '{"type":"result","subtype":"error","is_error":true,"result":"boom"}' \
    | adapter_stream grok "$box/g.sess" >/dev/null 2>&1; then
    fail "grok stream accepted is_error=true"
  fi
  if printf '%s\n' '{"type":"system","subtype":"init","session_id":"g3"}' \
    | adapter_stream grok "$box/g.sess" >/dev/null 2>&1; then
    fail "grok stream accepted truncated run without result"
  fi
  text="$(printf '%s\n' \
    '{"event":"init","conversation_id":"a1"}' \
    '{"event":"step_update","step_update":{"state":"ACTIVE","step_type":"tool","tool_name":"run_command","tool_info":{"parameters":{"CommandLine":"git status"}}}}' \
    '{"event":"result","result":{"conversation_id":"a1","status":"SUCCESS","response":"done\n"}}' \
    | TEAM_PROGRESS_FILE="$box/agy.prog" adapter_stream agy "$box/a.sess" 2>"$box/agy.err")"
  [ "$text" = done ] && [ "$(cat "$box/a.sess")" = a1 ] && grep -q 'run_command: git status' "$box/agy.err" && grep -q 'run_command: git status' "$box/agy.prog" \
    || fail "agy stream visibility broken: out=$text err=$(cat "$box/agy.err")"
  text="$(printf '%s\n' \
    '{"type":"thread.started","thread_id":"t9"}' \
    '{"type":"item.started","item":{"type":"command_execution","command":"make check"}}' \
    '{"type":"item.completed","item":{"type":"agent_message","text":"built"}}' \
    | TEAM_PROGRESS_FILE="$box/cx.prog" adapter_events "$box/cx.sess" 2>"$box/cx.err")"
  [ "$text" = built ] && grep -q 'command execution: make check' "$box/cx.err" && grep -q 'command execution: make check' "$box/cx.prog" \
    || fail "events stream visibility broken: out=$text err=$(cat "$box/cx.err")"
  ( printf '%s\n' '{"type":"step_start","sessionID":"op-early-1"}'; sleep 5 ) | adapter_events "$box/op.sess" >/dev/null 2>&1 &
  op_pid=$!
  for _t in 1 2 3 4 5; do [ -s "$box/op.sess" ] && break; sleep 1; done
  [ "$(cat "$box/op.sess" 2>/dev/null)" = "op-early-1" ] || fail "opencode sessionID not saved early on step_start"
  kill "$op_pid" 2>/dev/null || true; wait "$op_pid" 2>/dev/null || true
  ok "streaming adapters surface live tool steps to stderr/progress without polluting stdout"
  # Permission switch: bypass is default, TEAM_PERMISSIONS=auto opts into auto review across CLIs.
  for _t in claude agy grok codex; do
    printf '#!/bin/sh\nprintf "%%s\\n" "$@" > "%s/%s.args"\n' "$box" "$_t" > "$box/bin/$_t"; chmod +x "$box/bin/$_t"
  done
  printf '{"conversation_id":"a","status":"SUCCESS","response":"ok"}\n' > "$box/agy.out"
  printf '#!/bin/sh\nprintf "%%s\\n" "$@" > "%s/agy.args"\ncat "%s/agy.out"\n' "$box" "$box" > "$box/bin/agy"
  printf '#!/bin/sh\nprintf "%%s\\n" "$@" > "%s/codex.args"\necho "{\\"type\\":\\"thread.started\\",\\"thread_id\\":\\"t1\\"}"\n' "$box" > "$box/bin/codex"
  adapter_claude "" "r"; grep -qx -- '--dangerously-skip-permissions' "$box/claude.args" && grep -qx -- '{"skipDangerousModePermissionPrompt":true}' "$box/claude.args" || fail "claude default not bypass+skip-prompt"
  TEAM_PERMISSIONS=auto adapter_claude "" "r"; grep -qx -- '--permission-mode' "$box/claude.args" || fail "claude auto missing"
  adapter_oneshot agy "" "$box/p-agy.s" "hi" >/dev/null; grep -qx -- '--dangerously-skip-permissions' "$box/agy.args" && grep -qx -- '--settings' "$box/agy.args" || fail "agy default not bypass+settings"
  TEAM_PERMISSIONS=auto adapter_oneshot agy "" "$box/p-agy.s" "hi" >/dev/null; grep -qx -- '--mode' "$box/agy.args" || fail "agy auto missing"
  adapter_oneshot grok "" "$box/p-grok.s" "hi" >/dev/null; grep -qx -- '--always-approve' "$box/grok.args" && grep -qx -- '--trust' "$box/grok.args" || fail "grok default not bypass+trust"
  TEAM_PERMISSIONS=auto adapter_oneshot grok "" "$box/p-grok.s" "hi" >/dev/null; grep -qx -- '--permission-mode' "$box/grok.args" && grep -qx -- '--trust' "$box/grok.args" || fail "grok auto+trust missing"
  adapter_oneshot codex "" "$box/p-cx.s" "hi" >/dev/null; grep -qx -- '--dangerously-bypass-approvals-and-sandbox' "$box/codex.args" || fail "codex default not bypass"
  TEAM_PERMISSIONS=auto adapter_oneshot codex "" "$box/p-cx2.s" "hi" >/dev/null; grep -qx -- '--approve-for-me' "$box/codex.args" || fail "codex auto missing"
  adapter_codex_window "" "$box/p-cx2.s"; grep -qx -- '--dangerously-bypass-approvals-and-sandbox' "$box/codex.args" || fail "codex window default not bypass"
  TEAM_PERMISSIONS=auto adapter_codex_window "" "$box/p-cx2.s"; grep -qx -- '--approve-for-me' "$box/codex.args" || fail "codex window auto missing"
  ln -s "$PWD" "$box/sym-repo"
  agy_cfg="$(cd -L "$box/sym-repo" && adapter_agy_settings)"
  case "$agy_cfg" in *"$box/sym-repo"*) ok "adapter_agy_settings includes logical symlink PWD" ;; *) fail "missing logical PWD: $agy_cfg" ;; esac
  ok "permission switch defaults to bypass and maps auto/trust flags across claude/agy/grok/codex"
  printf 'empty-stdin-mail\n' > .inbox/test.pending
  out="$(bash scripts/inbox_hook.sh stop </dev/null)" && case "$out" in *empty-stdin-mail*) ok "stop hook handles empty stdin" ;; *) fail "stop empty stdin: $out" ;; esac
  bash scripts/inbox_hook.sh failed </dev/null && ok "failed hook handles empty stdin" || fail "failed empty stdin"
  printf 'fast-path-mail\n' > .inbox/test.pending
  out="$(GROK_AGENT=1 bash scripts/inbox_hook.sh stop </dev/null)" && [ -z "$out" ] && [ -e .inbox/test.pending ] \
    && ok "inbox_hook.sh skips non-Claude CLIs before Python" || fail "inbox_hook fast-path failed: $out"
  out="$(GROK_AGENT="" bash scripts/inbox_hook.sh stop </dev/null)" && case "$out" in *fast-path-mail*) ok "inbox_hook.sh treats empty GROK_AGENT as unset" ;; *) fail "empty GROK_AGENT broke hook: $out" ;; esac ;;
4) echo "4. router triage on mock issues"
  $ctl spawn main --role orchestrator --tool claude --external
  $ctl spawn w1 --role worker --tool agy --parent main --external
  python3 - > mock.json <<'PY'
import json
def issue(n, kind, to, text, **extra):
    head = "".join("%s: %s\n" % kv for kv in [("to", to), ("from", "main@bob"), ("type", kind)] + list(extra.items()))
    return {"node_id": "i%d" % n, "number": n, "title": text, "body": head + "\n" + text, "state": "open",
            "labels": [{"name": kind}], "user": {"login": "bob"}, "author_association": "COLLABORATOR",
            "html_url": "https://x/%d" % n, "created_at": "2026-12-19T09:00:0%dZ" % n}
print(json.dumps({"comments": [], "issues": [
    issue(1, "fyi", "all", "just-info"),
    issue(2, "handoff", "orchestrators", "form-ready", artifact="agent/form", verify="npm test"),
    issue(3, "blocker", "all", "contract-change", artifact="docs/CONTRACT.md"),
    dict(issue(4, "request", "main", "broken"), user=None),
    None, {}, {"state": "closed"}, {"updated_at": "broken"}]}))
PY
  python3 scripts/router.py --once --mock mock.json
  python3 scripts/router.py --once --mock mock.json
  python3 - <<'PY'
import json
m = json.load(open("mock.json"))
m["issues"][1]["labels"].append({"name": "blocker"})                    # label added after it was read
m["issues"].append(dict(m["issues"][2], node_id="s", number=9, author_association="NONE"))  # a stranger's blocker
json.dump(m, open("mock2.json", "w"))
PY
  for a in main w1; do nomail $a just-info; nomail $a contract-change; done
  mail main form-ready; nomail w1 form-ready
  sed 's/^/  | /' .inbox/main.pending
  [ "$(grep -c form-ready .inbox/main.pending)" = 1 ] && ok "second pass delivered nothing twice" || fail "second pass delivered nothing twice"
  python3 - <<'PY'
import json
s = json.load(open("dashboard/status.json"))
assert s["RED_ALERT"]["acknowledged"] is False and s["RED_ALERT"]["what"] == "contract-change"
assert [e["type"] for e in s["events"]] == ["fyi", "handoff", "blocker"]
PY
  for i in 1 2; do python3 scripts/router.py --once --mock mock2.json 2>/dev/null; done
  [ "$(python3 -c 'import json; print([a["what"] for a in json.load(open("dashboard/status.json"))["alerts"]])')" = "['contract-change', 'form-ready']" ] \
    && ok "a late blocker label alerts once, a stranger cannot alert" || fail "late label"
  python3 - > mock3.json <<'PY'
import json
base = {"state": "open", "labels": [{"name": "request"}], "user": {"login": "bob"}, "author_association": "COLLABORATOR"}
dup = dict(base, node_id="dup1", number=20, title="dup-once", body="to: main\nfrom: main@bob\ntype: request\n\ndup-once",
           html_url="https://github.com/o/r/issues/20", created_at="2026-12-19T09:01:01Z")
print(json.dumps({
    "issues": [dup, dup, dict(base, node_id="selfc", number=21, title="self-case",
                              body="to: main\nfrom: main@Alice\ntype: request\n\nself-case",
                              user={"login": "Alice"}, html_url="https://github.com/o/r/issues/21", created_at="2026-12-19T09:01:02Z")],
    "comments": [dict(base, node_id="prc1", body="to: main\nfrom: main@bob\ntype: request\n\npr-comment-skip",
                      issue_url="https://api.github.com/repos/o/r/issues/99",
                      html_url="https://github.com/o/r/pull/99#issuecomment-1", created_at="2026-12-19T09:01:03Z")]}))
PY
  python3 scripts/router.py --once --mock mock3.json
  nomail main pr-comment-skip; nomail main self-case
  [ "$(grep -c dup-once .inbox/main.pending)" = 1 ] && ok "router skips PR comments, case-mismatched self, and same-poll duplicates" || fail "router filtering"
  ok "RED_ALERT raised, fyi only on the dashboard"
  refused "RED_ALERT pending" $ctl spawn late --role worker --tool agy --external
  refused "only a human" env AGENT_ALIAS=main $ctl ack
  refused "only a human" $ctl ack </dev/null
  grep -q "RED ALERT from main@bob: contract-change" "$box/notified" && ok "the human got a desktop notification" || fail "the human got a desktop notification"
  human bash scripts/agentctl.sh ack; mail w1 "CONTRACT.md may have changed"
  $ctl spawn late --role worker --tool agy --external
  python3 - <<'PY'
import json, sys
from unittest.mock import patch
sys.path.insert(0, "scripts")
import router, state
item = dict(json.load(open("mock.json"))["issues"][1], node_id="queued", number=10,
            body="to: late\nfrom: main@bob\ntype: request\n\nheld-work")
mock = {"issues": [item], "comments": []}
with patch.object(state, "recipients", return_value=[]):
    router.poll("alice", "alice", mock)
assert state.read_json(state.STATUS, {})["router"]["undelivered"][0]["id"] == "queued"
item["labels"].append({"name": "blocker"})
router.poll("alice", "alice", mock)
status = state.read_json(state.STATUS, {})
assert status["RED_ALERT"]["id"] == "queued!" and not status["router"]["undelivered"]
assert not state.has_mail("late"), "queued request delivered after becoming a blocker"
print("  ok: a queued request promoted to blocker only alerts the human")

# A manual --once can finish while the normal router is still parsing the same batch.
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
barrier = Barrier(2, timeout=5)
parse = router.to_message
def together(*args):
    barrier.wait()
    return parse(*args)
item.update(node_id="overlap", number=11, labels=[])
with patch.object(router, "to_message", together), ThreadPoolExecutor(2) as pool:
    list(pool.map(lambda _: router.poll("alice", "alice", mock), range(2)))
deliveries = state.take("late").count("held-work")
assert deliveries == 1, deliveries
print("  ok: overlapping router passes deliver once")

# A page boundary can repeat an issue, even with a new blocker label.
item.update(node_id="repeated", number=12)
other = dict(item, node_id="promoted", number=13, title="promoted")
mock["issues"] = [item, other, item, dict(other, labels=[{"name": "blocker"}])]
router.poll("alice", "alice", mock)
assert state.take("late").count("held-work") == 1
events = state.read_json(state.STATUS, {})["events"]
assert [e["id"] for e in events if e["issue"] in (12, 13)] == ["repeated", "promoted!"]
print("  ok: one delivery per issue across pages, blocker takes precedence")

mock["issues"] = [dict(item, node_id="dated", number=14),
                  dict(item, node_id="undated", number=15, created_at=None, labels=[{"name": "blocker"}])]
router.poll("alice", "alice", mock)
assert state.take("late").count("held-work") == 1
assert state.read_json(state.STATUS, {})["alerts"][-1]["id"] == "undated!"
print("  ok: a missing timestamp cannot stall triage or hide a blocker")

# A burst of alerts must not evict an unacknowledged contract change.
with state.locked():
    for n in range(21):
        state.update_status(alert=dict(what=f"burst-{n}", url="https://x", acknowledged=False,
                                       artifact="docs/CONTRACT.md" if n == 0 else ""))
assert any(a["what"] == "burst-0" for a in state.read_json(state.STATUS, {})["alerts"])
assert not state.has_mail("late")
PY
  human bash scripts/agentctl.sh ack >/dev/null; mail late "CONTRACT.md may have changed"
  python3 -c 'import json; s=json.load(open("dashboard/status.json")); assert len(s["alerts"]) == 20 and s["RED_ALERT"]["acknowledged"]'
  python3 - <<'PY'
import json, sys
sys.path.insert(0, "scripts")
import router, state
item = dict(json.load(open("mock.json"))["issues"][1], node_id="lowercase", number=16,
            body="to: late\nfrom: main@bob\ntype: request\nartifact: docs/contract.md\n\ncheck contract")
router.poll("alice", "alice", {"issues": [item], "comments": []})
assert state.read_json(state.STATUS, {})["RED_ALERT"]["id"] == "lowercase!"
PY
  human bash scripts/agentctl.sh ack >/dev/null
  [ "$(grep -c 'CONTRACT.md may have changed' .inbox/late.pending)" = 2 ] && ok "mixed-case contract reminders" || fail "missed lowercase contract"
  python3 scripts/state.py notice ghost "unregistered notice" && ok "notice handles unregistered alias" || fail "notice crashed"
  $ctl spawn live-rst --role worker --tool agy --parent main; sleep 1
  $ttmux new-session -d -s 'agent-space bystander' 'sleep 60'
  $ttmux new-session -d -s bystander 'sleep 60'
  bash scripts/teamwork.sh reset; sleep 2; [ ! -e .inbox ] && [ -z "$(git status --short | grep inbox)" ] && ok "reset archives everything" || fail "reset archives everything"
  $ttmux has-session -t '=bystander' || fail "down split a name and killed the bystander"
  if $ttmux has-session -t '=agent-space bystander' 2>/dev/null; then fail "down missed a spaced name"; fi
  ok "down handles whole session names without word splitting" ;;
5) echo "5. concurrency and crashes"
  $ctl spawn w1 --role worker --tool agy --external
  mkdir "$box/python bin"
  ln -s "$(command -v python3)" "$box/python bin/python3"
  PATH="$box/python bin:$PATH" python3 - <<'PY'
import os, re, shlex, signal, subprocess, sys, time
S = [sys.executable, "scripts/state.py"]
start = time.time()
# A process killed while holding the lock must not block anybody.
holder = subprocess.Popen([sys.executable, "-c", "import sys, time; sys.path.insert(0, 'scripts'); import state\n"
                           "with state.locked():\n print('held', flush=True); time.sleep(600)"], stdout=subprocess.PIPE)
holder.stdout.readline()
# 8 senders x 15 messages against 2 readers.
senders = [subprocess.Popen(["bash", "-c", f"for i in $(seq 1 15); do {shlex.join(S)} send @w1 m{n}-$i. >/dev/null || exit 1; done"])
           for n in range(8)]
time.sleep(1)
holder.send_signal(signal.SIGKILL)
got = ""
def take():
    readers = [subprocess.Popen(S + ["take", "w1"], stdout=subprocess.PIPE, text=True) for _ in range(2)]
    return "".join(r.communicate(timeout=30)[0] for r in readers)
while any(s.poll() is None for s in senders):
    got += take()
got += take()
assert all(s.returncode == 0 for s in senders)
ids = re.findall(r"m\d+-\d+\.", got)
assert len(ids) == len(set(ids)) == 120, (len(ids), len(set(ids)))
print("  ok: 120 messages, 8 writers, 2 readers: none lost, none doubled, %.1f s" % (time.time() - start))
open(".inbox/w1.taken", "w").write("- what: interrupted\n")
subprocess.run(S + ["send", "@w1", "later"], check=True, stdout=subprocess.DEVNULL)
a, b = (subprocess.run(S + ["take", "w1"], capture_output=True, text=True).stdout for _ in range(2))
assert "interrupted" in a and "later" in b
subprocess.run(S + ["send", "@w1", "newer"], check=True, stdout=subprocess.DEVNULL)
subprocess.run(S + ["putback", "w1"], input="older", text=True, check=True)
assert re.search("older.*newer", subprocess.run(S + ["take", "w1"], capture_output=True, text=True).stdout, re.S)
print("  ok: mail survives a killed reader and a failed hand-over, in order")

# Simulate a stale positive exists() just after the task marker was removed.
from unittest.mock import patch
sys.path.insert(0, "scripts")
import state
marker = state.INBOX / "w1.owes"
exists = state.Path.exists
assert not exists(marker)
with patch.object(state.Path, "exists", lambda path: path == marker or exists(path)), \
     patch.object(sys, "argv", ["state.py", "list"]):
    assert state.main() == 0
print("  ok: list survives concurrent settlement")
PY
  ( sleep 3; $ctl send @w1 wake >/dev/null ) &
  out="$(AGENT_ALIAS=w1 $ctl inbox --wait)"; case "$out" in *wake*) ok "inbox --wait returns when mail arrives" ;; *) fail "$out" ;; esac
  printf '#!/bin/sh\necho "error connecting to /tmp/x (Operation not permitted)" >&2; exit 1\n' > "$box/bin/tmux"; chmod +x "$box/bin/tmux"
  AGENT_ALIAS=w1 $ctl send @w1 x >/dev/null 2>&1 || true
  $ctl send @w1 "from-sandbox"; mail w1 from-sandbox
  refused "escalated permissions" $ctl spawn z --role worker --tool agy
  rm "$box/bin/tmux"
  AGENT_ALIAS=w1 $ctl inbox >/dev/null; AGENT_ALIAS=w1 $ctl watch > "$box/watch" & watcher=$!
  sleep 3; [ ! -s "$box/watch" ] && ok "watch is silent without mail" || fail "noisy watch"
  $ctl send @w1 "look" >/dev/null; sleep 5; [ "$(grep -c 'You have mail' "$box/watch")" = 1 ] && mail w1 look
  $ctl send @w1 "now" --urgent >/dev/null; sleep 4
  grep -q 'URGENT — You have mail' "$box/watch" && ok "watch wakes immediately on urgent mail during regular backoff" || fail "watch missed urgent: $(cat "$box/watch")"
  kill "$watcher" 2>/dev/null || true; wait "$watcher" 2>/dev/null || true
  [ ! -e .inbox/w1.watcher ] && ok "watch cleans up .watcher on SIGTERM" || fail "stale .watcher after SIGTERM"
  # watch --once exits after first notification and stamps .watcher-notified; agy_pump respects cooldown.
  AGENT_ALIAS=w1 $ctl watch --once > "$box/watch-once"
  [ "$(grep -c 'You have mail' "$box/watch-once")" = 1 ] && [ ! -e .inbox/w1.watcher ] && [ -e .inbox/w1.watcher-notified ] \
    && ok "watch --once exits after notification and stamps .watcher-notified" || fail "watch --once failed: $(cat "$box/watch-once")"
  python3 - <<'PY'
import os, sys, time
from unittest.mock import patch
sys.path.insert(0, "scripts")
import state
# agy_pump must NOT double-wake immediately after watch --once notified for urgent mail.
with patch.object(state, "steer_tmux") as steer:
    state.nudge_agy("w1", from_pump=True)
    assert steer.call_count == 0, "agy_pump double-woke right after watch --once"
# Once cooldown expires, agy_pump falls back and stamps (mtime_ns, size, urgent); repeated call deduplicates.
old = time.time() - 20
os.utime(state.INBOX / "w1.watcher-notified", (old, old))
with patch.object(state, "steer_tmux") as steer:
    state.nudge_agy("w1", from_pump=True)
    state.nudge_agy("w1", from_pump=True)
    assert steer.call_count == 1, steer.call_args_list
assert (state.INBOX / "w1.agy-nudge").exists()
# Same-tick append (same mtime_ns, larger size) still triggers a new nudge.
p = state.INBOX / "w1.pending"
st = p.stat()
with p.open("a", encoding="utf-8") as f:
    f.write("[from main]\n- what: extra\n")
os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
with patch.object(state, "steer_tmux") as steer:
    state.nudge_agy("w1", from_pump=True)
    assert steer.call_count == 1, "same-mtime size change did not re-nudge"
# take() clears .agy-nudge and .watcher-notified.
state.take("w1")
assert not (state.INBOX / "w1.agy-nudge").exists() and not (state.INBOX / "w1.watcher-notified").exists()
print("  ok: agy_pump respects watch --once cooldown, detects size changes, and clears markers on take")
PY
  # Timers: self-target, flag order, --urgent, list, cancel, cap, unregister cleanup, no reset resurrection.
  AGENT_ALIAS=w1 $ctl timer 1s "self-timer-ping" >/dev/null
  for _t in 1 2 3 4 5; do grep -q 'self-timer-ping' .inbox/w1.pending 2>/dev/null && break; sleep 1; done
  mail w1 "self-timer-ping"
  AGENT_ALIAS=w1 $ctl inbox >/dev/null
  $ctl timer --to @w1 --urgent 1s "urgent-timer-ping" >/dev/null
  for _t in 1 2 3 4 5; do grep -q 'urgent-timer-ping' .inbox/w1.pending 2>/dev/null && break; sleep 1; done
  mail w1 "urgent-timer-ping"
  [ -e .inbox/w1.urgent ] && ok "urgent timer fires with urgent flag and accepts flags before positionals" || fail "urgent timer missing flag"
  AGENT_ALIAS=w1 $ctl inbox >/dev/null
  tid="$(AGENT_ALIAS=w1 $ctl timer 1h "cancel-me" | awk '{print $2}')"
  $ctl timer list | grep -q "$tid" && ok "timer list shows pending timer" || fail "timer list missed $tid"
  if $ctl timer cancel >/dev/null 2>&1; then fail "timer cancel without id succeeded"; fi
  $ctl timer cancel "$tid" | grep -q 'cancelled 1' && ok "timer cancel removes pending timer" || fail "timer cancel failed"
  $ctl timer list | grep -q 'no pending timers' || fail "timer remained after cancel"
  $ctl spawn w2 --role worker --tool agy --external >/dev/null
  $ctl timer 1h "for-w2" --to w2 >/dev/null
  $ctl kill w2 >/dev/null
  $ctl timer list | grep -q 'no pending timers' && ok "killing an agent cancels its pending timers" || fail "killed agent timer lingered"
  for _i in $(seq 1 20); do $ctl timer 1h "cap-$_i" --to @w1 >/dev/null; done
  refused "limit is 20" $ctl timer 1h "cap-21" --to @w1
  $ctl timer cancel all | grep -q 'cancelled 20' && ok "timer cap of 20 enforced and cancel all clears them" || fail "timer cancel all failed"
  python3 - <<'PY'
import shutil, sys
sys.path.insert(0, "scripts")
import state
# Late fire_due_timers after reset must not recreate .inbox/.
shutil.rmtree(state.INBOX)
state.fire_due_timers()
assert not state.INBOX.exists(), "fire_due_timers resurrected .inbox after reset"
print("  ok: fire_due_timers never resurrects .inbox after reset")
PY
  ;;
6) echo "6. every task gets an answer"
  # A worker that finishes but never reports, one that does, and one that always fails.
  cat > "$box/bin/agy" <<'SH'
#!/bin/sh
[ "$AGENT_ALIAS" = quiet ] && [ -n "$AGENT_INSTANCE" ] || exit 1
for arg do [ "$arg" != 'model with spaces;' ] || touch "$0.model"; done
echo '{"conversation_id":"c","status":"SUCCESS","response":"otter"}'
SH
  printf '#!/bin/sh\n[ -z "$TMUX" ] && [ -z "${CLAUDE_CODE_SESSION_ID:-}" ] && [ -z "${CLAUDE_CODE_SESSION_2:-}" ] && [ -z "${CLAUDE_CODE_ENTRYPOINT:-}" ] && [ -z "${CODEX_THREAD_ID:-}" ] && [ -z "${GROK_AGENT:-}" ] && [ -z "${ANTIGRAVITY_AGENT:-}" ] || exit 1\ntmux new-session -d -s own sleep 60 && tmux kill-server\n( sub="$(mktemp -d "${TMUX_TMPDIR}/sub.XXXXXX")"; TMUX_TMPDIR="$sub" tmux new-session -d -s sub sleep 60 && TMUX_TMPDIR="$sub" tmux kill-server; rm -rf "$sub" )\nprintf "%%s" "$TEAM_DEVICE" > "$0.device"\nbash scripts/agentctl.sh report "real-report" --artifact a --verify b\necho chatter\n' > "$box/bin/grok"
  $ctl spawn main --role orchestrator --tool claude --external
  $ctl spawn quiet --role worker --tool agy --parent main --model 'model with spaces;' --prompt "pick an animal"
  $ttmux set-environment -g CLAUDE_CODE_SESSION_ID "a b"
  $ttmux set-environment -g CLAUDE_CODE_SESSION_2 "digit"
  $ttmux set-environment -g CLAUDE_CODE_ENTRYPOINT "$(printf 'line1\nline2')"
  $ttmux set-environment -g CODEX_THREAD_ID "t1"
  $ttmux set-environment -g GROK_AGENT "1"
  $ttmux set-environment -g ANTIGRAVITY_AGENT "1"
  $ttmux set-environment -g OTHER_MULTI "$(printf 'val\nCLAUDE_CODE_SESSION_FAKE=1')"
  TEAM_DEVICE=bob $ctl spawn good --role worker --tool grok --parent main --prompt "pick an animal"
  sleep 8; sed 's/^/  | /' .inbox/main.pending
  $ttmux has-session -t '=agent-good' && $ttmux has-session -t '=agent-quiet' \
    && ok "worker and sub-agent tmux kill-server stay isolated from team server" || fail "worker tmux kill-server harmed team server"
  mail main "Last words: otter"; mail main real-report; nomail main chatter
  [ -e "$box/bin/agy.model" ] || fail "model changed in transit through tmux"
  [ "$(cat "$box/bin/grok.device")" = bob ] || fail "worker used the server's stale device"
  ls .inbox/*.owes >/dev/null 2>&1 && fail "a task is still open" || ok "no open tasks"
  # Urgent mid-turn interrupt on a blocking oneshot worker: keeps init session_id and answers immediately.
  cat > "$box/bin/grok" <<'SH'
#!/bin/sh
case " $* " in
  *" --resume sess-urg-1 "*)
    echo '{"type":"system","subtype":"init","session_id":"sess-urg-1"}'
    echo '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"urgent-answer"}]}}'
    echo '{"type":"result","subtype":"success","is_error":false,"result":"urgent-answer","session_id":"sess-urg-1"}'
    exit 0 ;;
  *)
    echo '{"type":"system","subtype":"init","session_id":"sess-urg-1"}'
    sleep 60
    echo '{"type":"result","subtype":"success","is_error":false,"result":"too-late","session_id":"sess-urg-1"}' ;;
esac
SH
  chmod +x "$box/bin/grok"
  $ctl spawn urg --role worker --tool grok --parent main --prompt "long 15-minute job" >/dev/null
  for _t in 1 2 3 4 5 6 7 8; do [ -s .inbox/urg.session ] && break; sleep 1; done
  [ "$(cat .inbox/urg.session 2>/dev/null)" = "sess-urg-1" ] || fail "init session_id not saved early: $(cat .inbox/urg.session 2>/dev/null)"
  $ctl send @urg "Quick status check?" --urgent --from main >/dev/null
  for _t in 1 2 3 4 5 6 7 8 9 10; do grep -q 'urgent-answer' .inbox/main.pending 2>/dev/null && break; sleep 1; done
  mail main "urgent-answer"; nomail main "too-late"; nomail main "3 failures"
  $ctl kill urg >/dev/null
  ok "urgent mid-turn push interrupts blocking oneshot worker, resumes session, and answers immediately"
  # Pre-init turn-1 urgent interrupt (before session is saved) preserves original task context.
  cat > "$box/bin/grok" <<SH
#!/bin/sh
if [ ! -e "$box/urg0.first" ]; then
  touch "$box/urg0.first"
  sleep 60
  exit 0
fi
printf '%s\n' "\$@" > "$box/urg0.prompt"
echo '{"type":"system","subtype":"init","session_id":"sess-urg0"}'
echo '{"type":"result","subtype":"success","is_error":false,"result":"preinit-handled","session_id":"sess-urg0"}'
SH
  chmod +x "$box/bin/grok"
  $ctl spawn urg0 --role worker --tool grok --parent main --prompt "original-secret-mission" >/dev/null
  for _t in 1 2 3 4 5 6; do [ -e "$box/urg0.first" ] && break; sleep 1; done
  [ -e "$box/urg0.first" ] && [ ! -s .inbox/urg0.session ] || fail "urg0 did not block before init"
  $ctl send @urg0 "urgent-pivot-now" --urgent --from main >/dev/null
  for _t in 1 2 3 4 5 6 7 8 9 10; do grep -q 'preinit-handled' .inbox/main.pending 2>/dev/null && break; sleep 1; done
  mail main "preinit-handled"
  grep -q 'original-secret-mission' "$box/urg0.prompt" && grep -q 'urgent-pivot-now' "$box/urg0.prompt" \
    && ok "pre-init urgent interrupt preserves original task context when session is not yet saved" \
    || fail "pre-init context lost: $(cat "$box/urg0.prompt" 2>/dev/null)"
  $ctl kill urg0 >/dev/null
  export AGENT_ALIAS=cl; $ctl spawn cl --role worker --tool claude --parent main --external; $ctl send @cl go >/dev/null
  echo '{}' | bash scripts/inbox_hook.sh stop >/dev/null
  AGENT_ALIAS=cl $ctl progress "auditing router.py"
  [ -e .inbox/cl.owes ] && nomail main "auditing router.py"
  $ctl list | grep -q "auditing router.py" || fail "list did not show worker progress"
  python3 -c 'import json; s=json.load(open("dashboard/status.json")); a=[x for x in s["agents"] if x["alias"]=="cl"][0]; assert a.get("progress")=="auditing router.py" and a.get("progress_at"), a' \
    && ok "progress updates list and dashboard without waking parent or clearing owes" || fail "status.json missing progress"
  echo '{"last_assistant_message":"claude-forgot"}' | bash scripts/inbox_hook.sh stop; mail main claude-forgot
  [ ! -e .inbox/cl.progress ] && ok "settle clears finished worker progress" || fail "stale progress remained after settle"
  $ctl send @cl slow >/dev/null; rm -f .inbox/cl.owes; echo '{}' | bash scripts/inbox_hook.sh stop >/dev/null
  AGENT_ALIAS=cl $ctl progress "mid-step"
  AGENT_ALIAS=cl $ctl report "done-explicit" --artifact agent/cl:x --verify "true" >/dev/null
  [ ! -e .inbox/cl.progress ] && [ ! -e .inbox/cl.owes ] && ok "explicit report clears .progress alongside .owes" || fail "explicit report left .progress"
  $ctl send @cl slow >/dev/null; echo '{}' | bash scripts/inbox_hook.sh stop >/dev/null
  touch -t 202601010000 .inbox/cl.owes
  python3 -c 'import sys; sys.path.insert(0, "scripts"); import state
with state.locked(): state.warn_stalled(); state.warn_stalled()'
  [ "$(grep -c 'cl has been on its task' .inbox/main.pending)" = 1 ] && ok "a slow worker is reported once" || fail "a slow worker is reported once"
  ! $ctl list | awk '$1 == "cl" { print $9 }' | grep -qx 0 \
    && ok "warn_stalled preserves elapsed task time in list" || fail "warn_stalled reset task mtime to 0 min"
  $ctl send @cl unread-keep >/dev/null; rm -f .inbox/cl.owes; echo warned > .inbox/cl.since
  $ctl kill cl; $ctl spawn cl --role worker --tool claude --parent main --external
  [ ! -s .inbox/cl.since ] && ok "respawning an agent resets stale warned .since mark" || fail "stale warned .since survived respawn"
  python3 - <<'PY'
import sys; sys.path.insert(0, "scripts")
import state, usage
def row(tool, p): return {"tool": tool, "window": "week", "used_percent": p, "resets": "Friday", "low": p >= usage.LOW}
for agy in (95, 96, 10, 91):  # low twice (one message), reset, low again (second message)
    with state.locked(): usage.warn_low([row("agy", agy), row("codex", 99), row("grok", 5)])

from unittest.mock import patch
with patch.object(usage.shutil, "which", lambda tool: tool == "agy"), \
     patch.object(usage, "call", return_value='{"command":{"data":{"groups":[]}}}'):
    empty = usage.collect()
with state.locked():
    usage.warn_low([row("agy", 92)])
assert (state.INBOX / "main.pending").read_text().count("agy is at") == 2, "no sample is not a reset"
assert empty == usage.recent() and empty[0]["tool"] == "agy" and "error" in empty[0]
print("  ok: empty quota results are cached as unavailable without repeated alerts")
with patch.object(usage, "call", return_value="same@local"):
    try:
        usage.check_profiles()
    except ValueError as exc:
        assert "same login" in str(exc)
    else:
        raise AssertionError("duplicate login accepted")
with patch.object(usage, "call", side_effect=["one@local", "two@local"]):
    usage.check_profiles()
assert state.quota_tool({"tool": "agy", "account": 2}) == "agy-2"
assert state.quota_tool({"tool": "agy"}) == "agy"
print("  ok: AGY requires distinct profiles and separates quota labels")

import json, os, tracemalloc
from pathlib import Path
log = Path(os.environ["CODEX_HOME"]) / "sessions" / "test.jsonl"
log.parent.mkdir(parents=True)
line = json.dumps({"payload": {"rate_limits": {"primary": {"window_minutes": 300, "used_percent": 93,
                   "resets_at": 2000000000}}}, "pad": "x" * 1024}, separators=(",", ":")) + "\n"
with log.open("w") as f:
    for _ in range(9999):
        f.write(line)
    f.write(line.replace(":93,", ":94,"))
tracemalloc.start()
assert usage.codex()[0][1] == 94
peak = tracemalloc.get_traced_memory()[1]
tracemalloc.stop()
assert peak < log.stat().st_size // 4, peak
print(f"  ok: latest Codex limit, {log.stat().st_size} bytes of history, peak {peak} bytes")
next_line = line.replace(":93,", ":95,").encode()
for partial in (next_line[:40], b'{"text":"\xe2\x80'):
    log.write_bytes(line.encode() + partial)
    assert usage.codex()[0][1] == 93
log.write_bytes(line.encode() + next_line.rstrip())
assert usage.codex()[0][1] == 95
print("  ok: partial JSON and UTF-8 preserve the last limit, complete final records count")
fresh = log.with_name("new-session.jsonl")
fresh.write_bytes(next_line[:40])
os.utime(log, (1, 1))
assert usage.codex()[0][1] == 95
log.write_bytes(b"")
try:
    usage.codex()
except ValueError:
    pass
else:
    raise AssertionError("an incomplete sample alone must still signal unavailable quota")
fresh.write_bytes(line.encode())
assert usage.codex()[0][1] == 93
print("  ok: a new session's first partial event does not hide the preceding session")
PY
  [ "$(grep -c 'agy is at' .inbox/main.pending)" = 2 ] && ok "low quota is reported once per reset" || fail "low quota is reported once per reset"
  nomail main "codex is at"; nomail quiet "agy is at"; sed -n 's/^/  | /;/agy is at 95/p' .inbox/main.pending
  python3 - <<'PY'
import json, os, pathlib, sys, time
sys.path.insert(0, "scripts"); import usage
d = pathlib.Path(os.environ["CODEX_HOME"]) / "sessions" / "2026"
d.mkdir(parents=True, exist_ok=True)
future = int(time.time()) + 3600
dumps = lambda o: json.dumps(o, separators=(",", ":"))
(d / "rollout-u.jsonl").write_text("\n".join([
    dumps({"payload": {"type": "token_count", "rate_limits": {
        "primary": {"window_minutes": 300, "used_percent": 42, "resets_at": future}, "secondary": None}}}),
    dumps({"payload": {"type": "token_count", "rate_limits": {"primary": None, "secondary": None}}}),
    dumps({"payload": {"type": "token_count", "rate_limits": {"primary": {"window_minutes": 300, "used_percent": 9, "resets_at": None}}}}),
    dumps({"payload": {"type": "other", "nested": {"rate_limits": {"x": 1}}}}),
    '{"payload":{"rate_limits":{"truncated',
]))
rows = usage.codex()
assert len(rows) == 1 and rows[0][0] == "5h window" and rows[0][1] == 42, rows
print("  ok: usage.codex skips non-limit, null, and truncated session lines")
from unittest.mock import patch
with patch.object(usage, "call", return_value=json.dumps({"command": {"data": {"groups": [
    {"name": "Gemini", "buckets": [{"window": "5h", "remaining_fraction": 0}, {"window": "bad", "remaining_fraction": None}]}
]}}})):
    arows = usage.agy()
assert arows == [("Gemini 5h", 100, "unknown")], arows
with patch.object(usage, "call", return_value=json.dumps({"period": "5h", "usedPercent": 12.4})):
    grows = usage.grok()
assert grows == [("5h", 12, "unknown")], grows
with patch.object(usage, "call", return_value=json.dumps({"period": "5h", "usedPercent": None})):
    assert usage.grok() == []
print("  ok: usage.agy and usage.grok handle exhausted/missing reset_time and non-numeric fields")
PY
  ;;
7) echo "7. two laptops over a fake GitHub"
  # The fake stores issues in one file and honours `since`, like the real API.
  cat > "$box/bin/gh" <<'PY'
#!/usr/bin/env python3
import datetime, fcntl, json, os, re, sys
a, db = sys.argv[1:], os.environ["FAKE_GH"]
if os.path.exists(db + ".down"):
    sys.exit("error connecting to api.github.com")
def opt(name): return a[a.index(name) + 1]
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
with open(db + ".lock", "w") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    d = json.load(open(db)) if os.path.exists(db) else {"issues": [], "comments": []}
    user = os.environ["TEAM_DEVICE"]
    if a[:2] == ["api", "user"]:
        print(user)
    elif a[0] == "api":
        m = re.search("since=(.*)", a[2])
        since = m[1] if m else ""
        if since == "1970-01-01T00:00:00Z":
            sys.exit(0)  # match real GitHub API quirk: epoch-zero since returns []
        for i in d["comments" if "comments" in a[2] else "issues"]:
            if not since or i["updated_at"] >= since: print(json.dumps(i, ensure_ascii=False))
    elif a[0] == "issue":
        new = {"node_id": "n%d" % (len(d["issues"]) + len(d["comments"])), "body": opt("--body"), "created_at": now,
               "updated_at": now, "user": {"login": user}, "author_association": os.environ.get("ASSOC", "COLLABORATOR")}
        if a[1] == "comment":
            new.update(issue_url="x/issues/" + a[2]); n = a[2]; d["comments"].append(new)
        else:
            n = len(d["issues"]) + 1; d["issues"].append(dict(new, number=n, title=opt("--title"), state="open",
                                                             labels=[{"name": opt("--label")}]))
        new["html_url"] = (d["issues"][-1] if a[1] != "comment" else new)["html_url"] = "https://x/%s" % n
        json.dump(d, open(db, "w")); print(new["html_url"])
PY
  chmod +x "$box/bin/gh"; export FAKE_GH="$box/gh.json"
  git clone -q --bare . "$box/origin.git"; git remote add origin "$box/origin.git"; git clone -q "$box/origin.git" "$box/bob"
  git branch agent/api; git checkout -q agent/api; echo score > score.py; git add score.py; git commit -qm score; git checkout -q -
  on() { local d="$1"; shift; if [ "$d" = bob ]; then (cd "$box/bob"; TEAM_DEVICE=bob "$@"); else TEAM_DEVICE=alice "$@"; fi; }
  for d in alice bob; do on $d $ctl spawn main --role orchestrator --tool claude --external; done
  on alice $ctl spawn api --role worker --tool agy --parent main --external
  for d in alice bob; do on $d bash scripts/tmux.sh new-session -d -s "r-$d" env PATH="$PATH" FAKE_GH="$FAKE_GH" TEAM_DEVICE=$d TEAM_TMUX_SOCKET="$TEAM_TMUX_SOCKET" python3 scripts/router.py --interval 1; done
  bus="bash scripts/gh_bus.sh post"
  on bob $bus @api "Need GET /score" --label request --artifact ui/score --verify "npm test"
  on bob $bus @all "I am on the form" --label fyi
  on alice $bus @late "For an agent that is not up yet" --label handoff --artifact src/x --verify "make"
  sleep 4; mail api "GET /score"; nomail main "GET /score"; nomail main "on the form"
  on alice $bus @main "Endpoint$(printf '\342\200\250')ready" --label answer --issue 1 --artifact agent/api/score.py --verify "curl :8000/score"
  touch "$FAKE_GH.down"; sleep 3; ok "offline: $(bash scripts/teamwork.sh status | grep 'last poll' | grep -o 'ERROR.*')"
  rm "$FAKE_GH.down"
  on bob $ctl spawn late --role worker --tool agy --parent main --external; sleep 4
  ASSOC=NONE on bob $bus @main "stranger" --label request
  on bob $bus @nobody "for a typo" --label request >/dev/null 2>&1 || true
  on bob $bus @all "Rename field total" --label blocker --artifact docs/CONTRACT.md; sleep 4
  nomail main stranger; nomail main "Rename field"; nomail api "Rename field"
  refused "RED_ALERT pending" $ctl spawn z --role worker --tool agy --external
  cd "$box/bob"; mail main "artifact: origin/alice/api:score.py"
  [ "$(git show origin/alice/api:score.py)" = score ] && ok "the pushed file is readable on the other laptop" || fail "the pushed file is readable on the other laptop"
  mail main "Endpoint ready"; mail late "not up yet"; nomail main "GET /score"
  refused "RED_ALERT pending" $ctl spawn z --role worker --tool agy --external
  [ "$(grep -c 'Endpoint ready' .inbox/main.pending)" = 1 ] && ok "nothing delivered twice" || fail "nothing delivered twice"
  cd "$box/repo"
  git checkout -q agent/api; echo score-v2 > score.py; git add score.py; git commit --amend -qm score-v2; git checkout -q -
  on alice $bus @main "Amended score" --label handoff --artifact agent/api:score.py --verify "true" >/dev/null
  git -C "$box/bob" fetch -q origin
  [ "$(git -C "$box/bob" show origin/alice/api:score.py)" = score-v2 ] \
    && ok "gh_bus force-with-lease push succeeds after commit amend" || fail "gh_bus amend push failed"
  AGENT_ALIAS=api on alice $bus @parent "--dash-bus" --label answer --artifact a --verify "-v" >/dev/null
  grep -q -- "--dash-bus" .inbox/main.pending && ok "gh_bus local @parent redirect handles leading-dash text" || fail "gh_bus dash redirect"
  on alice $bus @all "$(printf '\nLeading blank line')" --label fyi >/dev/null
  LC_ALL=C on alice $bus @all "$(python3 -X utf8 -c 'print("a"*69 + "\u00e9rest")')" --label fyi >/dev/null
  python3 - "$FAKE_GH" <<'PY'
import json, sys
titles = [i["title"] for i in json.load(open(sys.argv[1], encoding="utf-8"))["issues"][-2:]]
assert titles[0] == "Leading blank line", titles
assert titles[1] == "a" * 69 + "\u00e9" and len(titles[1]) == 70, titles
print("  ok: gh_bus builds non-empty valid UTF-8 titles even with leading newlines or LC_ALL=C")
PY
  # Model-independent gh_bus syntax: flags before positionals, --flag=val, --issue #1, @alias@device, --urgent.
  on bob $bus --label=request --urgent --issue=#1 @main@alice "cross-laptop-urgent" >/dev/null
  on bob $bus --label fyi --urgent @main "fyi-stays-quiet" >/dev/null
  sleep 3
  mail main "cross-laptop-urgent" && [ -e .inbox/main.urgent ] && nomail main "fyi-stays-quiet" \
    && ok "gh_bus supports flexible flag order, --issue=#N, @alias@device, and cross-laptop --urgent (fyi stays quiet)" \
    || fail "gh_bus flexible syntax / cross-laptop urgent failed"
  ;;
8) echo "8. hooks, Codex pump and failures"
  $ctl spawn main --role orchestrator --tool claude --external
  $ctl spawn cl --role worker --tool claude --parent main --external
  $ctl spawn gk --role worker --tool grok --parent main --external
  $ctl spawn cx --role worker --tool codex --parent main --external
  python3 - <<'PY'
import sys
sys.path.insert(0, "scripts")
import state
# The stale-turn fallback queued B before A explicitly reported.
for task in ("first", "second"):
    with state.locked():
        state.deliver(["cx"], "from main", task)
    assert task in state.take("cx")
import subprocess
subprocess.run([sys.executable, "scripts/state.py", "send", "@parent", "explicit", "--from", "cx"], check=True)
state.settle("cx", "already answered", more=True)
state.settle("cx", "second answer")
mail = state.take("main")
assert "second answer" in mail and "explicit" in mail and "already answered" not in mail, mail
print("  ok: queued Codex work still gets an answer after an explicit report")

# Queue A successfully. With its log stale, try B, which the CLI rejects.
from unittest.mock import patch
import codex_pump as pump
def attempt(thread, text):
    if "task-one" in text:
        with state.locked():
            (state.INBOX / "cx.owes").write_text("warned")
            state.deliver(["cx"], "from main", "task-two")
        return True
    assert "task-two" in text
    return False
with state.locked():
    state.deliver(["cx"], "from main", "task-one")
with patch.object(pump, "queue", attempt), patch.object(pump, "STALE", 0), \
     patch.object(pump.os, "getppid", side_effect=[1, 1, 1, 2]), patch.object(pump.time, "sleep"):
    pump.main("cx", "delayed")
assert (state.INBOX / "cx.owes").read_text() == "warned", "stale retries reset the overdue warning"
state.settle("cx", "first answer")
assert "first answer" in state.take("main"), "failed queue erased the first obligation"
assert "task-two" in state.take("cx")
state.settle("cx", "retry answer")
assert "retry answer" in state.take("main")
print("  ok: a failed stale-turn queue preserves both the earlier answer and retry")
PY
  cat > "$box/claude.py" <<'PY'
# Plays a Claude process: runs hooks as its children.
import os, subprocess, sys, time
def hook(mode, alias="cl", text="{}", **kw):
    return subprocess.Popen(["bash", "scripts/inbox_hook.sh", mode], env=dict(os.environ, AGENT_ALIAS=alias), text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
def stop(alias="cl", text="{}"): return hook("stop", alias).communicate(text)[0]
def send(to, text): subprocess.run([sys.executable, "scripts/state.py", "send", to, text], check=True, stdout=subprocess.DEVNULL)
if sys.argv[1:] == ["intruder"]:
    print(stop(), end=""); sys.exit()
first = hook("wait"); time.sleep(1); second = hook("wait"); time.sleep(3)
assert first.poll() == 0 and second.poll() is None
send("@cl", "wake-up")
err = second.communicate(timeout=15)[1]
assert second.returncode == 2 and "wake-up" in err, err
print("  ok: the newest waiter wakes Claude (exit 2), the older one leaves")
stop(text='{"background_tasks": [{"id": 1}], "last_assistant_message": "waiting"}')
assert os.path.exists(".inbox/cl.owes")
stop(text='{"background_tasks": [], "last_assistant_message": "all-done"}')
assert not os.path.exists(".inbox/cl.owes") and "all-done" in open(".inbox/main.pending").read()
send("@cl", "task-1"); stop(); send("@cl", "task-2")
assert "task-2" in stop(text='{"last_assistant_message": "answer-1"}') and "answer-1" in open(".inbox/main.pending").read()
w = hook("wait"); send("@cl", "task-3"); time.sleep(5)
assert w.poll() is None and "task-3" in stop(text='{"last_assistant_message": "answer-2"}')
w.kill(); stop()
print("  ok: the next task never swallows the answer to the previous one")
print("  ok: waiting for a subagent does not count as finished")
# Urgent mail wakes Claude wait hook immediately even while .owes exists.
send("@cl", "open-task"); stop()
assert os.path.exists(".inbox/cl.owes")
wu = hook("wait"); time.sleep(1)
subprocess.run([sys.executable, "scripts/state.py", "send", "@cl", "urgent-pivot", "--urgent"], check=True, stdout=subprocess.DEVNULL)
uerr = wu.communicate(timeout=10)[1]
assert wu.returncode == 2 and "urgent-pivot" in uerr, (wu.returncode, uerr)
stop()
print("  ok: urgent mail wakes Claude wait hook immediately even while a task is open")
# PostToolUse urgent hook: no-op on regular mail, injects additionalContext for external Claude on --urgent.
send("@cl", "regular-only")
assert hook("urgent").communicate("{}")[0] == ""
assert "regular-only" in stop()
subprocess.run([sys.executable, "scripts/state.py", "send", "@cl", "urgent-posttool", "--urgent"], check=True, stdout=subprocess.DEVNULL)
uout = hook("urgent").communicate("{}")[0]
import json as _json
udata = _json.loads(uout)
assert udata["hookSpecificOutput"]["hookEventName"] == "PostToolUse" and "urgent-posttool" in udata["hookSpecificOutput"]["additionalContext"], udata
assert not os.path.exists(".inbox/cl.urgent")
assert hook("urgent").communicate("{}")[0] == ""
# Managed (non-external) Claude skips PostToolUse urgent hook (gets steer_tmux instead).
import sys as _sys
_sys.path.insert(0, "scripts"); import state as _st0
with _st0.locked():
    regs = _st0.agents()
    for _r in regs:
        if _r["alias"] == "cl": _r["external"] = False
    _st0.write_json(_st0.REGISTRY, regs)
    _st0.deliver(["cl"], "from main", "managed-urgent", urgent=True)
assert hook("urgent").communicate("{}")[0] == ""
with _st0.locked():
    regs = _st0.agents()
    for _r in regs:
        if _r["alias"] == "cl": _r["external"] = True
    _st0.write_json(_st0.REGISTRY, regs)
assert "managed-urgent" in stop()
print("  ok: PostToolUse urgent hook delivers urgent mail to external Claude and skips managed/regular")
send("@cl", "private")
out = subprocess.run([sys.executable, __file__, "intruder"], capture_output=True, text=True,
                     env=dict(os.environ, LC_ALL="C"))
assert out.returncode == 0 and out.stdout == "", out
assert "private" in stop()
print("  ok: a second Claude session cannot take the mail")
sys.path.insert(0, "scripts"); import state as _st
_orig = _st.caller; _st.caller = lambda: (999999, "Cursor", "Thu Jan  1 00:00:00 2026")
assert not _st.owns_mailbox("cl"); _st.caller = _orig
os.environ["GROK_AGENT"] = "1"
assert not _st.owns_mailbox("cl")
os.environ.pop("GROK_AGENT")
print("  ok: capitalized macOS tool names (Cursor) and non-Claude env marks cannot take the mail")
# Verify stop settles and takes atomically under locked() so wait cannot steal mail between them.
(_st.INBOX / "cl.owes").write_text("")
(_st.INBOX / "cl.pending").write_text("[from main]\n- what: atomic-next\n")
seen_unlocked = []
_orig_take, _orig_own = _st._take, _st.owns_mailbox
def _slow_take(a):
    time.sleep(0.15)
    return _orig_take(a)
_st._take, _st.owns_mailbox = _slow_take, (lambda _: True)
import io, threading
def _racer():
    time.sleep(0.03)
    with _st.locked():
        if _st.has_mail("cl") and not (_st.INBOX / "cl.owes").exists():
            seen_unlocked.append(_orig_take("cl"))
t = threading.Thread(target=_racer); t.start()
_orig_stdin, _orig_stdout = sys.stdin, sys.stdout
sys.stdin, sys.stdout = io.StringIO('{"last_assistant_message":"atomic-prev"}'), io.StringIO()
try:
    os.environ["AGENT_ALIAS"] = "cl"
    _st.hook("stop")
    stop_out = sys.stdout.getvalue()
finally:
    sys.stdin, sys.stdout, _st._take, _st.owns_mailbox = _orig_stdin, _orig_stdout, _orig_take, _orig_own
    os.environ.pop("AGENT_ALIAS", None)
t.join()
assert "atomic-next" in stop_out and not seen_unlocked, (stop_out, seen_unlocked)
(_st.INBOX / "cl.owes").unlink(missing_ok=True)
print("  ok: stop settles and takes atomically so wait cannot steal the next task")
send("@gk", "for-grok"); assert stop("gk") == "" and hook("wait", "gk").wait(5) == 0
print("  ok: hooks do nothing when Grok runs them")
send("@cl", "after-exit")
PY
  LC_ALL=es_ES.UTF-8 python3 "$box/claude.py"
  case "$(python3 "$box/claude.py" intruder)" in *after-exit*) ok "once the owner is gone, a new session takes over" ;; *) fail "no takeover" ;; esac

  export CODEX_HOME="$box/codex"; log="$CODEX_HOME/sessions/2026/rollout-T1.jsonl"; mkdir -p "${log%/*}"; : > "$log"
  event() { printf '{"payload":{"type":"%s","last_agent_message":"%s"}}\n' "$1" "${2:-}" >> "$log"; }
  printf '#!/bin/sh\n[ ! -e "%s/codex-down" ] || exit 1\necho "$5" >> "%s/queued"\n' "$box" "$box" > "$box/bin/codex"; chmod +x "$box/bin/codex"
  python3 scripts/codex_pump.py cx T1 & pump=$!
  sleep 1; event task_started; printf 'not json\n[1]\n{"payload":"text"}\n' >> "$log"; sleep 3
  $ctl send @cx "task-A" >/dev/null; sleep 4; [ ! -e "$box/queued" ] && ok "mail waits while Codex is busy" || fail "mail waits while Codex is busy"
  # Codex may continue a thread in a new log page while mail is pending.
  log="${log%.jsonl}_page2.jsonl"
  event task_complete old-words; sleep 13; grep -q task-A "$box/queued" && ok "delivered when the turn ends" || fail "delivered when the turn ends"
  nomail main old-words; event task_started; event task_complete new-words; sleep 3; mail main new-words
  $ctl send @cx "task-Q1" >/dev/null; sleep 3; $ctl send @cx "task-Q2" >/dev/null; event task_complete stray-end; sleep 3
  grep -q task-Q1 "$box/queued" && ! grep -q task-Q2 "$box/queued" \
    && ok "codex_pump waits while a queued turn has not started yet" || fail "codex_pump double-queued"
  event task_started; event task_complete q1-done; sleep 3; grep -q task-Q2 "$box/queued" \
    && ok "codex_pump delivers next batch after queued turn finishes" || fail "codex_pump stalled after queued turn"
  event task_started; event task_complete q2-done; sleep 3
  event task_started; sleep 1
  $ctl send @cx "urgent-codex-steer" --urgent >/dev/null; sleep 4
  grep -q "urgent-codex-steer" "$box/queued" && ok "codex_pump pushes urgent mail mid-turn while busy" || fail "codex_pump blocked urgent mail"
  event task_started; sleep 1; event task_complete urgent-done; sleep 3
  # Managed Codex --urgent pre-stamps .codex-steered under lock, uses steer_tmux, and respects URGENT_GRACE atomically.
  python3 - <<'PY'
import os, sys, time
from unittest.mock import patch
sys.path.insert(0, "scripts")
import state, codex_pump as pump
with state.locked():
    regs = state.agents()
    for r in regs:
        if r["alias"] == "cx":
            r["external"], r["tui"] = False, True
    state.write_json(state.REGISTRY, regs)
    state.deliver(["cx"], "from main", "grace-held", urgent=True)
    targets = state.steer_targets(["cx"])
assert (state.INBOX / "cx.codex-steered").exists(), "steer_targets did not pre-stamp codex-steered under lock"
with patch.object(state, "live_sessions", return_value={"cx"}), patch.object(state, "steer_tmux") as st:
    state.steer_urgent(targets, "main", "grace-held")
    assert st.call_count == 1 and st.call_args[0][0] == "=agent-cx:" and st.call_args[1].get("is_grok") is False
with state.locked():
    regs = state.agents()
    for r in regs:
        if r["alias"] == "cx":
            r["external"] = True
    state.write_json(state.REGISTRY, regs)
queued = []
with patch.object(pump, "queue", lambda t, m: queued.append(m) or True), \
     patch.object(pump.os, "getppid", side_effect=[1, 1, 2]), patch.object(pump.time, "sleep"):
    pump.main("cx", "no-such-thread")
assert not queued, f"codex_pump raced steer_tmux during URGENT_GRACE: {queued}"
os.utime(state.INBOX / "cx.codex-steered", (1, 1))
with patch.object(pump, "queue", lambda t, m: queued.append(m) or True), \
     patch.object(pump.os, "getppid", side_effect=[1, 1, 2]), patch.object(pump.time, "sleep"):
    pump.main("cx", "no-such-thread")
assert queued and "grace-held" in queued[0], queued
# Direct inbox read clears .codex-steered and sets .owes; queued is 0 on live pump (true on_mail=False path).
with state.locked():
    state.deliver(["cx"], "from main", "direct-urgent", urgent=True)
    (state.INBOX / "cx.codex-steered").write_text(str(time.time()))
assert "direct-urgent" in state.take("cx")
assert not (state.INBOX / "cx.codex-steered").exists() and (state.INBOX / "cx.owes").exists()
print("  ok: managed codex --urgent pre-stamps under lock, steers via tmux, and honors URGENT_GRACE")
PY
  # Same-batch old task_complete followed by new task_started must NOT prematurely settle the new turn's .owes.
  event task_complete stale-old-turn; event task_started; sleep 3
  nomail main "stale-old-turn" && [ -e .inbox/cx.owes ] \
    && ok "codex_pump does not settle newer direct-inbox .owes with an older turn's task_complete" || fail "stale settle bug"
  event task_complete direct-urgent-answer; sleep 3
  mail main "direct-urgent-answer" && [ ! -e .inbox/cx.owes ] \
    && ok "codex_pump settles direct-inbox urgent turn on task_complete (on_mail=False)" || fail "codex_pump missed direct-inbox settle"
  touch "$box/codex-down"; $ctl send @cx "task-B" >/dev/null; sleep 4; mail cx task-B; kill $pump

  printf '#!/bin/sh\nif [ -e "%s/ok" ]; then printf "%%s\\n" "$@" > "%s/retry-prompt"; echo "{\\"conversation_id\\":\\"c\\",\\"status\\":\\"SUCCESS\\",\\"response\\":\\"recovered\\"}"; else touch "%s/ok"; exit 1; fi\n' "$box" "$box" "$box" > "$box/bin/agy"
  $ctl spawn net --role worker --tool agy --parent main --prompt "survive"
  sleep 25; mail main recovered
  [ "$(grep -c "You are agent 'net'" "$box/retry-prompt")" = 1 ] && grep -q "earlier attempt failed" "$box/retry-prompt" \
    && ok "retry sends rules once, not twice" || fail "retry duplicated rules"
  printf '#!/bin/sh\necho "{\\"conversation_id\\":\\"c\\",\\"status\\":\\"ERROR\\",\\"response\\":null}"\n' > "$box/bin/agy"
  out="$(bash -c '. scripts/tool_adapters.sh; adapter_oneshot agy "" "$1" "hi"' _ "$box/null.sess" 2>&1 || true)"
  case "$out" in *AttributeError*) fail "agy null response crashed: $out" ;; *ERROR*) ok "agy null response handled cleanly" ;; *) fail "$out" ;; esac
  $ctl send @gk again >/dev/null; rm -f .inbox/gk.owes; touch -t 202601010000 .inbox/gk.since
  python3 -c 'import sys; sys.path.insert(0, "scripts"); import state
with state.locked(): state.warn_stalled(); state.warn_stalled()'
  [ "$(grep -c 'gk is not picking up' .inbox/main.pending)" = 1 ] && grep -q "gk is not picking" "$box/notified" && ok "unread mail is reported once, to parent and human" || fail "unread mail is reported once, to parent and human" ;;
*) echo "usage: smoke_test.sh 1..8"; exit 1 ;;
esac
echo "PASS $1"
