#!/usr/bin/env bash
# The only place that knows CLI flags. Sourced by agentctl.sh and worker_loop.sh.
# Flags checked on: claude, agy 1.5.32, grok 2.0.21, codex 0.178.0, opencode 2.4.5.
# Permissions default to bypass. TEAM_PERMISSIONS=auto enables review of risky actions
# in claude, agy, grok and codex. opencode and copilot have no such review.

adapter_check() { # <tool>
  case "$1" in
    claude|agy|grok|codex|opencode|copilot) ;;
    *) echo "unsupported tool '$1' (claude, agy, grok, codex, opencode, copilot)" >&2; return 1 ;;
  esac
  command -v "$1" >/dev/null 2>&1 || { echo "'$1' is not installed on this machine" >&2; return 1; }
  [ "$1" != copilot ] || adapter_has_flags copilot --prompt --model --allow-tool
}

adapter_has_flags() { # <tool> <flag>...  for tools whose flags were never checked here
  local tool="$1" help flag; shift
  help="$("$tool" --help 2>&1)"
  for flag in "$@"; do
    case "$help" in *"$flag"*) ;; *) echo "$tool has no $flag, update scripts/tool_adapters.sh" >&2; return 1 ;; esac
  done
}

# Parse streaming JSONL events from CLIs: print only final assistant text to stdout (for settle),
# stream concise live tool/step lines to stderr (visible in tmux peek), and update optional progress file.
adapter_stream() { # <mode:events|agy|grok> <session-file>
  python3 -u -c '
import json, os, sys, tempfile, time

mode, session_file = sys.argv[1], sys.argv[2]
prog_file = os.environ.get("TEAM_PROGRESS_FILE") or ""
BRIEF_KEYS = ("command", "CommandLine", "cmd", "path", "file_path", "filePath",
              "AbsolutePath", "TargetFile", "pattern", "Pattern", "query", "Query",
              "url", "Url", "target", "description")

def brief(args):
    if isinstance(args, str):
        return " ".join(args.split())[:80]
    if not isinstance(args, dict):
        return ""
    for k in BRIEF_KEYS:
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            return " ".join(v.split())[:80]
    return ""

def emit_step(label, detail=""):
    label = " ".join(str(label).split())
    detail = " ".join(str(detail).split())[:80]
    text = (f"{label}: {detail}" if detail else label)[:100]
    if not text:
        return
    stamp = time.strftime("%H:%M:%S")
    print(f"[{stamp}] {text}", file=sys.stderr, flush=True)
    if prog_file:
        try:
            d = os.path.dirname(prog_file) or "."
            fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(f"{int(time.time())}\t{text}\n")
            os.replace(tmp, prog_file)
        except OSError:
            pass

session = None
saved_session = None
saw_json = False
saw_result = False
printed_text = False
status = None
is_error = False

def save_session(val):
    global saved_session
    if not val or val == saved_session:
        return
    try:
        d = os.path.dirname(session_file) or "."
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(val)
        os.replace(tmp, session_file)
        saved_session = val
    except OSError:
        pass

for line in sys.stdin:
    try:
        e = json.loads(line)
        if not isinstance(e, dict):
            raise ValueError
    except (ValueError, TypeError):
        print(line, end="", flush=True)
        continue

    if mode == "events":
        if "type" not in e:
            print(line, end="", flush=True)
            continue
        if e.get("type") in ("error", "turn.failed"):
            sys.exit("error: " + json.dumps(e.get("error") or e.get("message")))
        sid = e.get("thread_id") or e.get("sessionID")
        if sid and not session:
            session = sid
            save_session(session)
        part = e.get("item") or e.get("part") or {}
        if isinstance(part, dict):
            ptype = part.get("type")
            if ptype in ("agent_message", "text"):
                print(part.get("text", ""), flush=True)
            elif e.get("type") == "item.started" and ptype in ("command_execution", "mcp_tool_call", "file_change", "web_search"):
                detail = part.get("command") or part.get("tool") or part.get("query") or brief(part.get("arguments"))
                emit_step(ptype.replace("_", " "), detail)
            elif ptype == "tool":
                st = part.get("state") if isinstance(part.get("state"), dict) else {}
                if st.get("status") in (None, "pending", "running"):
                    emit_step(part.get("tool") or "tool", brief(st.get("input")))

    elif mode == "agy":
        ev = e.get("event")
        if ev:
            sid = e.get("conversation_id")
            if sid and not session:
                session = sid
                if ev == "init":
                    save_session(session)
            if ev == "step_update" and isinstance(e.get("step_update"), dict):
                su = e["step_update"]
                session = session or su.get("conversation_id")
                if su.get("step_type") == "tool" and su.get("state") == "ACTIVE":
                    ti = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                    tname = su.get("tool_name") or ti.get("name") or "tool"
                    emit_step(tname, brief(ti.get("parameters")))
            elif ev == "result" and isinstance(e.get("result"), dict):
                r = e["result"]
                saw_result = True
                status = r.get("status")
                session = r.get("conversation_id") or session
                print((r.get("response") or "").strip() or r, flush=True)
        elif "status" in e or ("conversation_id" in e and "response" in e):
            saw_result = True
            status = e.get("status")
            session = e.get("conversation_id") or session
            print((e.get("response") or "").strip() or e, flush=True)
        else:
            print(line, end="", flush=True)

    elif mode == "grok":
        etype = e.get("type")
        if not etype:
            print(line, end="", flush=True)
            continue
        saw_json = True
        sub = e.get("subtype")
        if etype == "system" and sub == "init" and e.get("session_id"):
            session = e["session_id"]
            save_session(session)
        elif etype == "tool_call" and sub == "started":
            tc = e.get("tool_call") if isinstance(e.get("tool_call"), dict) else {}
            for k, v in tc.items():
                if isinstance(v, dict):
                    tname = k[:-8] if k.endswith("ToolCall") else k
                    emit_step(tname, brief(v.get("args")))
                    break
        elif etype == "retry":
            emit_step("retry", e.get("reason") or e.get("message") or "")
        elif etype == "assistant":
            msg = e.get("message") if isinstance(e.get("message"), dict) else {}
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and block.get("text"):
                        print(block["text"], flush=True)
                        printed_text = True
                    elif block.get("type") == "tool_use":
                        emit_step(block.get("name") or "tool", brief(block.get("input")))
        elif etype == "result":
            saw_result = True
            is_error = bool(e.get("is_error"))
            if not printed_text and e.get("result"):
                print(e["result"], flush=True)
                printed_text = True
            if is_error:
                err = e.get("errors") or e.get("result") or "grok turn failed"
                print(f"error: {err}", file=sys.stderr, flush=True)

if mode == "events":
    if not session:
        sys.exit("error: no session id")
    save_session(session)
elif mode == "agy":
    if not saw_result or status != "SUCCESS":
        sys.exit(1)
    if not session:
        sys.exit("error: no conversation_id")
    save_session(session)
elif mode == "grok":
    if saw_json and (is_error or not saw_result):
        sys.exit(1)
' "$1" "$2"
}

# Codex and opencode print one JSON event per line. Show the text, save the conversation id.
adapter_events() { # <session-file>
  adapter_stream events "$1"
}

# Claude runs interactively: its hooks deliver the mail. Only the repo's own MCP servers are
# loaded: the personal ones cost hundreds of MB per agent.
adapter_claude() { # <model> <rules>
  local model="$1" rules="$2"
  if [ "${TEAM_PERMISSIONS:-bypass}" = bypass ]; then
    set -- --dangerously-skip-permissions --settings '{"skipDangerousModePermissionPrompt":true}' --append-system-prompt "$rules" --strict-mcp-config
  else
    set -- --permission-mode auto --append-system-prompt "$rules" --strict-mcp-config
  fi
  [ ! -f .mcp.json ] || set -- "$@" --mcp-config .mcp.json
  [ -z "$model" ] || set -- "$@" --model "$model"
  claude "$@"
}

# Codex keeps one live window open on a conversation; codex_pump.py queues mail into it.
adapter_codex_window() { # <model> <session-file>
  local model="$1" file="$2"
  if [ "${TEAM_PERMISSIONS:-bypass}" = bypass ]; then
    set -- --dangerously-bypass-approvals-and-sandbox --no-alt-screen
  else
    set -- --approve-for-me --no-alt-screen # writable folders were fixed when the conversation began
  fi
  [ -z "$model" ] || set -- "$@" --model "$model"
  codex resume "$@" "$(cat "$file")"
}

# Grok's background Shell watcher (notify_on_output) wakes it when mail arrives.
adapter_grok_window() { # <model> <rules>
  local model="$1" rules="$2"
  if [ "${TEAM_PERMISSIONS:-bypass}" = bypass ]; then
    set -- --always-approve --rules "$rules"
  else
    set -- --permission-mode auto --rules "$rules"
  fi
  [ -z "$model" ] || set -- "$@" --model "$model"
  grok "$@" --trust "Start a background Shell command (block_until_ms: 0) running exactly 'scripts/agentctl.sh watch' with notify_on_output (pattern: 'You have mail', reason: 'watch team inbox').
Whenever that watcher notifies you, read your mail with 'scripts/agentctl.sh inbox' and act on it. If the watcher ever exits, start it again. Do nothing else now: reply only ready."
}

# Trust this worktree for this invocation only. --settings replaces the list.
adapter_agy_settings() {
  python3 -c '
import json, os
try:
    with open(os.path.expanduser("~/.gemini/antigravity-cli/settings.json"), encoding="utf-8") as f:
        settings = json.load(f)
except (OSError, ValueError):
    settings = {}
trusted = settings.get("trustedWorkspaces") if isinstance(settings, dict) else None
if not isinstance(trusted, list):
    trusted = []
cwd = os.getcwd()
real = os.path.realpath(cwd)
candidates = [cwd, real]
logical = os.environ.get("PWD")
if logical and os.path.isabs(logical) and os.path.realpath(logical) == real:
    candidates.append(logical)
for path in candidates:
    if path not in trusted:
        trusted.append(path)
print(json.dumps({"trustedWorkspaces": trusted}))
'
}

adapter_agy_window() { # <model> <rules>
  local model="$1" rules="$2" settings
  settings="$(adapter_agy_settings)" || return 1
  set -- --settings "$settings"
  if [ "${TEAM_PERMISSIONS:-bypass}" = bypass ]; then
    set -- "$@" --dangerously-skip-permissions
  else
    set -- "$@" --mode auto
  fi
  [ -z "$model" ] || set -- "$@" --model "$model"
  agy "$@" --prompt-interactive "$rules

Start a background run_command (WaitMsBeforeAsync: 500) running exactly 'scripts/agentctl.sh watch --once'.
Whenever the task finishes or you are woken for mail, run 'scripts/agentctl.sh inbox', act on the mail, then start 'scripts/agentctl.sh watch --once' in the background again before ending your turn. Reply only ready now."
}

# One prompt, then exit. The session file keeps the conversation id between runs.
adapter_oneshot() { # <tool> <model> <session-file> <prompt>
  local tool="$1" model="$2" file="$3" prompt="$4" id="" perms="${TEAM_PERMISSIONS:-bypass}"
  [ ! -s "$file" ] || id="$(cat "$file")"
  case "$tool" in
    agy)
      local settings
      if [ "$perms" = bypass ]; then
        set -- --dangerously-skip-permissions --output-format stream-json
      else
        set -- --mode auto --output-format stream-json
      fi
      if settings="$(adapter_agy_settings)"; then set -- "$@" --settings "$settings"; fi
      [ -z "$model" ] || set -- "$@" --model "$model"
      [ -z "$id" ] || set -- "$@" --conversation "$id"
      ( set -o pipefail; agy "$@" --print "$prompt" </dev/null | adapter_stream agy "$file" ) ;;
    grok)
      if [ "$perms" = bypass ]; then
        set -- --always-approve --trust --output-format stream-json
      else
        set -- --permission-mode auto --trust --output-format stream-json
      fi
      [ -z "$model" ] || set -- "$@" --model "$model"
      if [ -n "$id" ]; then
        ( set -o pipefail; grok "$@" --resume "$id" --single "$prompt" </dev/null | adapter_stream grok "$file" )
      else
        id="$(python3 -c 'import uuid; print(uuid.uuid4())')"
        ( set -o pipefail; grok "$@" --session-id "$id" --single "$prompt" </dev/null | adapter_stream grok "$file" ) && { [ -s "$file" ] || printf '%s' "$id" > "$file"; }
      fi ;;
    codex)
      if [ "$perms" = bypass ]; then
        set -- --dangerously-bypass-approvals-and-sandbox --json
      else
        # The sandbox keeps git metadata read-only; its reviewer approves git commands on request.
        local state_dir; state_dir="$(dirname "$file")"
        [ -n "$id" ] || prompt="In this sandbox 'git add', 'git commit', 'gh', 'scripts/gh_bus.sh' and 'scripts/agentctl.sh spawn|kill|peek' need escalated permissions: request them right away for those commands.
$prompt"
        set -- --approve-for-me --json --add-dir "$state_dir" --add-dir "$(dirname "$state_dir")/dashboard"
      fi
      [ -z "$model" ] || set -- "$@" --model "$model"
      [ -z "$id" ] || set -- "$@" resume "$id"
      ( set -o pipefail; codex exec "$@" "$prompt" </dev/null | adapter_events "$file" ) ;;
    opencode)
      # --standalone: the shared background server would not see this agent's AGENT_ALIAS.
      set -- --standalone --auto --format json
      [ -z "$model" ] || set -- "$@" --model "$model"
      [ -z "$id" ] || set -- "$@" --session "$id"
      ( set -o pipefail; opencode run "$@" "$prompt" </dev/null | adapter_events "$file" ) ;;
    copilot) # never run here: adapter_check confirms the flags exist. Does not resume yet.
      set -- --allow-tool shell --allow-tool write
      [ -z "$model" ] || set -- "$@" --model "$model"
      copilot "$@" --prompt "$prompt" </dev/null ;;
  esac
}
