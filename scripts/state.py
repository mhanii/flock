#!/usr/bin/env python3
"""Local state shared by every script: registry, mailboxes, dashboard status.

All writes happen under one fcntl lock, so behaviour is identical on macOS and Linux.
State lives in the main checkout (.inbox/), also when called from a worker's worktree.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

MAX_SESSIONS = 4
MAX_DEPTH = 2
UNREAD = 5 * 60  # seconds mail may wait for an agent that is not on a task
OVERDUE = 15 * 60  # seconds a worker may hold a task before its parent is told to look
BOOT_GRACE = 60  # seconds a new agent may exist before its tmux session does
# Set by the CLIs in the shells they open. None of them is set in a human's terminal.
AGENT_MARKS = ("AGENT_ALIAS", "AI_AGENT", "CLAUDECODE", "CODEX_THREAD_ID", "ANTIGRAVITY_AGENT", "GROK_AGENT")
# Claude errors that trying again cannot solve.
FATAL = {"authentication_failed", "oauth_org_not_allowed", "billing_error", "invalid_request", "model_not_found"}
RESERVED = {"children", "parent", "orchestrators", "all", "human"}


def run(*cmd, env=None):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=10, env=env)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


HERE = str(Path(__file__).resolve().parent)
TMUX = ("bash", HERE + "/tmux.sh")
_git = run("git", "-C", HERE, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir").splitlines()
TOPLEVEL = Path(_git[0]) if _git else Path(HERE).parent
ROOT = Path(_git[1]).parent if len(_git) > 1 else TOPLEVEL
INBOX = ROOT / ".inbox"
REGISTRY = INBOX / "agents.json"
TIMERS = INBOX / "timers.json"
STATUS = ROOT / "dashboard" / "status.json"


class Refused(Exception):
    pass


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextlib.contextmanager
def locked(create=True):
    if create:
        INBOX.mkdir(exist_ok=True)
    with open(INBOX / ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def atomic_write(path, text, mode=0o600):
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(exist_ok=True)
    atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False), 0o644)


_TOML_ESC = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}


def _unescape_toml_basic(quoted):
    def repl(m):
        seq = m.group(1)
        return chr(int(seq[1:], 16)) if seq[0] in ("u", "U") else _TOML_ESC[seq]
    return re.sub(r'\\([btnfr"\\]|u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8})', repl, quoted[1:-1])


def _parse_codex_projects_fallback(text):
    """Conservative TOML projects reader without tomllib (Python 3.9/3.10). Returns None if unsafe/invalid."""
    keys = set()
    in_projects = False
    in_top = True
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            if not re.search(r"\]\s*(?:#.*)?$", line):
                return None
            in_top = False
            if re.match(r'''^\[\s*projects\s*\](?:\s*(?:#.*)?)$''', line):
                in_projects = True
                continue
            in_projects = False
            m = re.match(r'''^\[\s*projects\s*\.\s*("(?:[^"\\\n]|\\.)*"|'[^'\n]*')\s*\](?:\s*(?:#.*)?)$''', line)
            if m:
                h = m.group(1)
                try:
                    keys.add(_unescape_toml_basic(h) if h.startswith('"') else h[1:-1])
                except (KeyError, ValueError):
                    return None
            elif re.match(r'''^\[\s*projects\s*\.''', line):
                return None
            continue
        if "=" not in line or line.startswith("="):
            return None
        if in_top and re.match(r'''^projects(?:\s*\.\s*[^\s=]+)?\s*=''', line):
            return None  # inline projects = {...} or dotted projects."..." cannot be safely extended
        if in_projects:
            m = re.match(r'''^("(?:[^"\\\n]|\\.)*"|'[^'\n]*'|[A-Za-z0-9_-]+)\s*=''', line)
            if not m:
                return None
            h = m.group(1)
            try:
                keys.add(_unescape_toml_basic(h) if h.startswith('"') else (h[1:-1] if h.startswith("'") else h))
            except (KeyError, ValueError):
                return None
    return keys


def codex_projects(text):
    """Read project keys without rewriting the user's TOML. Returns None on parse error."""
    try:
        import tomllib
    except ImportError:
        return _parse_codex_projects_fallback(text)
    try:
        data = tomllib.loads(text)
    except ValueError:
        return None
    projects = data.get("projects", {})
    return projects if isinstance(projects, dict) else None


def _valid_toml(text):
    try:
        import tomllib
    except ImportError:
        return True
    try:
        tomllib.loads(text)
        return True
    except ValueError:
        return False


def trust_dir(tool, directory):
    """Best-effort pre-trust of launch path and its physical spelling (e.g. macOS /private/tmp)."""
    paths = dict.fromkeys((os.path.abspath(directory), os.path.realpath(directory)))
    if tool == "claude":
        path = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json"
        if not path.parent.is_dir():
            return
        if path.is_symlink():
            print(f"teamwork: warning: skipping symlink {path} while pre-trusting {directory}", file=sys.stderr)
            return
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw) if raw.strip() else {}
        except FileNotFoundError:
            mode, data = 0o600, {}
        except (OSError, ValueError) as e:
            print(f"teamwork: warning: could not read {path} to pre-trust {directory}: {e}", file=sys.stderr)
            return
        if not isinstance(data, dict):
            print(f"teamwork: warning: unexpected format in {path}, skipping pre-trust", file=sys.stderr)
            return
        projects = data.get("projects")
        if projects is None:
            projects = data["projects"] = {}
        elif not isinstance(projects, dict):
            print(f"teamwork: warning: unexpected 'projects' in {path}, skipping pre-trust", file=sys.stderr)
            return
        changed = False
        for key in paths:
            project = projects.get(key)
            if project is None:
                project = projects[key] = {}
            elif not isinstance(project, dict):
                continue
            if project.get("hasTrustDialogAccepted") is not True:
                project["hasTrustDialogAccepted"] = True
                changed = True
        if changed:
            try:
                atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", mode=mode)
            except OSError as e:
                print(f"teamwork: warning: could not write {path} to pre-trust {directory}: {e}", file=sys.stderr)
    elif tool == "codex":
        path = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
        if path.is_symlink():
            print(f"teamwork: warning: skipping symlink {path} while pre-trusting {directory}", file=sys.stderr)
            return
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                mode = stat.S_IMODE(path.stat().st_mode)
                text = path.read_bytes().decode("utf-8")
            except FileNotFoundError:
                mode, text = 0o600, ""
        except (OSError, UnicodeDecodeError) as e:
            print(f"teamwork: warning: could not read {path} to pre-trust {directory}: {e}", file=sys.stderr)
            return
        # Keep comments, unrelated settings and explicit trust decisions intact.
        projects = codex_projects(text)
        if projects is None:
            print(f"teamwork: warning: could not parse {path}, skipping pre-trust", file=sys.stderr)
            return
        entries = []
        for key in paths:
            if key not in projects:
                quoted = json.dumps(key, ensure_ascii=False).replace("\x7f", r"\u007f")
                entries.append(f'[projects.{quoted}]\ntrust_level = "trusted"\n')
        if entries:
            sep = "" if not text else ("\n" if text.endswith("\n") else "\n\n")
            candidate = text + sep + "\n".join(entries)
            if not _valid_toml(candidate):
                print(f"teamwork: warning: cannot safely extend {path}, skipping pre-trust", file=sys.stderr)
                return
            try:
                atomic_write(path, candidate, mode=mode)
            except OSError as e:
                print(f"teamwork: warning: could not write {path} to pre-trust {directory}: {e}", file=sys.stderr)


# ------------------------------------------------------------------ registry
def agents():
    return read_json(REGISTRY, [])


def live_sessions():
    """Aliases with a tmux session, or None if tmux cannot be seen (inside an agent's sandbox)."""
    try:
        p = subprocess.run([*TMUX, "list-sessions", "-F", "#{session_name}"],
                           capture_output=True, text=True, timeout=10, env=dict(os.environ, LC_ALL="C"))
    except FileNotFoundError:
        return set()
    except subprocess.TimeoutExpired:
        return None
    if p.returncode == 127 and "not found" in p.stderr.lower():
        return set()
    if p.returncode and not re.search("no server running|No such file|Connection refused", p.stderr):
        return None
    return {n[len("agent-"):] for n in p.stdout.splitlines() if n.startswith("agent-")}


def notify(text):
    """Tell the human at this laptop. tmux gets a fixed text: it would execute #(...) inside a message."""
    commands = [["notify-send", "-u", "critical", "--", "teamwork", text],
                ["osascript", "-e", "on run argv", "-e", 'display notification (item 1 of argv) with title "teamwork" '
                 'sound name "Sosumi"', "-e", "end run", text]]
    commands += [[*TMUX, "display-message", "-c", c, "teamwork needs a human: scripts/teamwork.sh status"]
                 for c in run(*TMUX, "list-clients", "-F", "#{client_name}").splitlines()]
    for c in commands:
        with contextlib.suppress(OSError):
            subprocess.Popen(c, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def is_dead(agent, live):
    return not agent["external"] and agent["alias"] not in live and time.time() - agent["created"] > BOOT_GRACE


def prune():
    """Forget agents whose session died without saying so (reboot, kill -9)."""
    live = live_sessions()
    is_agent = any(os.environ.get(v) for v in AGENT_MARKS) or TOPLEVEL != ROOT or not sys.stdin.isatty()
    me = next((a for a in agents() if a["alias"] == whoami()), None) if is_agent else None
    if live is None or me and not me["external"] and me["alias"] not in live:  # not seeing yourself means looking in the wrong place
        raise Refused("tmux is not reachable from this sandbox: request escalated permissions")
    for a in agents():
        if is_dead(a, live):
            exited(a["alias"])
    update_status()
    return live


def whoami(tool=None):
    """Who is calling: AGENT_ALIAS, else the agent that owns this checkout.

    Codex runs commands in a shared background server, so environment variables do not reach them.
    In the main checkout a human may be typing too: only external and Codex agents are recognised there.
    """
    if os.environ.get("AGENT_ALIAS"):
        return os.environ["AGENT_ALIAS"]
    if tool is None and os.environ.get("CODEX_THREAD_ID"):
        tool = "codex"
    mine = [a["alias"] for a in agents() if a["worktree"] == str(TOPLEVEL) and tool in (None, a["tool"])
            and (TOPLEVEL != ROOT or a["external"] or a["tool"] == "codex")]
    return mine[0] if len(mine) == 1 else None


def register(a):
    if a.account and (a.tool != "agy" or a.external):
        raise Refused("--account requires a managed agy session")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,30}", a.alias) or a.alias in RESERVED:
        raise Refused(f"invalid alias '{a.alias}' (a-z 0-9 _ -, not a reserved target name)")
    live = prune()
    known = agents()
    by_alias = {x["alias"]: x for x in known}
    if a.alias in by_alias or a.alias in live:
        raise Refused(f"'{a.alias}' is already running")
    alert = read_json(STATUS, {}).get("RED_ALERT")
    if alert and not alert["acknowledged"]:
        raise Refused(f"RED_ALERT pending ({alert['what']}): a human must run 'agentctl.sh ack'")
    # Workers belong to whoever spawns them. An orchestrator only does if an agent spawned it.
    parent = a.parent or (whoami() if a.role == "worker" else os.environ.get("AGENT_ALIAS"))
    if parent and parent not in by_alias:
        raise Refused(f"parent '{parent}' is not a registered agent")
    caller = int(os.environ.get("AGENT_DEPTH") or -1)
    if TOPLEVEL != ROOT:  # a Codex worker has no AGENT_DEPTH, but its worktree tells who it is
        caller = max(caller, by_alias.get(whoami(), {}).get("depth", -1))
    depth = max(caller, by_alias[parent]["depth"] if parent else -1) + 1
    if depth > MAX_DEPTH:
        raise Refused(f"depth {depth} exceeds the limit of {MAX_DEPTH}")
    sessions = {x["alias"] for x in known if not x["external"]} | live
    if not a.external and len(sessions) >= MAX_SESSIONS:
        raise Refused(f"already {len(sessions)} agent sessions, the limit is {MAX_SESSIONS}")
    in_worktree = a.role == "worker" and not a.external
    agent = {
        "alias": a.alias, "role": a.role, "tool": a.tool, "model": a.model or None, "parent": parent,
        "tui": bool(a.tui or a.tool in ("claude", "codex") or
                    (a.tool in ("grok", "agy") and a.role == "orchestrator")),
        "worktree": str(ROOT.parent / f"worktree-{a.alias}") if in_worktree else str(ROOT),
        "branch": f"agent/{a.alias}" if in_worktree else run("git", "-C", str(ROOT), "branch", "--show-current"),
        "depth": depth, "external": a.external, "created": int(time.time()), "instance": str(time.time_ns()),
    }
    if a.account == "2":
        agent["account"] = 2
    write_json(REGISTRY, known + [agent])
    if has_mail(a.alias):
        (INBOX / f"{a.alias}.since").write_text("")
    else:
        (INBOX / f"{a.alias}.since").unlink(missing_ok=True)
    update_status()
    return agent


def unregister(alias):
    cancel_timers("all", target=alias)
    for mark in ("owes", "owner", "nudge", "waiter", "watcher", "watcher-notified", "progress", "urgent", "agy-nudge", "codex-steered"):
        (INBOX / f"{alias}.{mark}").unlink(missing_ok=True)
    write_json(REGISTRY, [a for a in agents() if a["alias"] != alias])
    update_status()


def kill(alias, live=None):
    """Hold the registry lock until the intentional stop is confirmed, ahead of the EXIT hook."""
    if any(a["alias"] == alias and a["external"] for a in agents()):
        return unregister(alias)  # external agents have no managed session
    if live is None:
        live = live_sessions()
    if live is None:
        raise Refused("tmux is not reachable: registration kept")
    if alias in live:
        try:
            subprocess.run([*TMUX, "kill-session", "-t", f"=agent-{alias}"], check=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as e:
            raise Refused(f"could not stop {alias}: registration kept ({e})") from e
    unregister(alias)  # also supports external registrations and already-ended sessions


def quota_tool(agent):
    return "agy-2" if agent["tool"] == "agy" and agent.get("account") == 2 else agent["tool"]


def exited(alias, instance=None):
    """The agent's session ended by itself: tell its parent, so nobody waits for it forever."""
    agent = next((a for a in agents() if a["alias"] == alias), None)
    if agent and (not instance or agent.get("instance") == instance):
        deliver(recipients("@parent", alias), f"from {alias}",
                f"session of {alias} ended by itself. Unread mail is kept for a new agent with that name",
                agent["branch"], f"scripts/agentctl.sh spawn {alias} --role {agent['role']} --tool {agent['tool']} --parent {agent['parent']}"
                + (" --account 2" if agent.get("account") == 2 else "")
                + (f" --model {agent['model']}" if agent["model"] else ""))
        unregister(alias)
        notify(f"session of {alias} ended by itself")


# ------------------------------------------------------------------ mailboxes
def recipients(targets, sender=None):
    known = agents()
    parent = next((a["parent"] for a in known if a["alias"] == sender), None)
    names = {t.lstrip("@").partition("@")[0].lower() for t in re.split(r"[,\s]+", targets) if t.strip("@")}
    return [a["alias"] for a in known if a["alias"] in names or (a["alias"] != sender and (
        "all" in names
        or ("orchestrators" in names and a["role"] == "orchestrator")
        or ("children" in names and sender and a["parent"] == sender)
        or ("parent" in names and a["alias"] == parent)))]


def deliver(aliases, heading, what, artifact=None, verify=None, urgent=False):
    tag = f"URGENT, {heading}" if urgent else heading
    text = f"[{tag}]\n- what: {what}\n"
    # "agent/x/file" reads as a folder and agents create it as one: use git's <branch>:<path>.
    text += "- artifact: " + re.sub(r"^(agent/[a-z0-9_-]+)/", r"\1:", artifact) + "\n" if artifact else ""
    text += f"- verify: {verify}\n" if verify else ""
    for alias in aliases:
        if not has_mail(alias):
            (INBOX / f"{alias}.since").write_text("")
        pending = INBOX / f"{alias}.pending"
        if urgent:
            existing = pending.read_text(encoding="utf-8") if pending.exists() else ""
            tmp = INBOX / f"{alias}.tmp"
            tmp.write_text(text + existing, encoding="utf-8")
            os.replace(tmp, pending)
            (INBOX / f"{alias}.urgent").write_text(str(int(time.time())))
        else:
            with open(pending, "a", encoding="utf-8") as f:
                f.write(text)


# Every agent with a parent owes an answer for the mail it took: <alias>.owes exists until it sends
# something. If its turn ends first, settle() forwards its last words, so nobody waits forever.
def _settle(alias, last_words, more=False):
    """Caller must hold locked()."""
    owes = INBOX / f"{alias}.owes"
    to = recipients("@parent", alias)
    if owes.exists() and to:
        text = " ".join(last_words.split())
        deliver(to, f"from {alias}, forwarded automatically", "finished without reporting (no reply needed). Last words: "
                + (text if len(text) <= 600 else "…" + text[-600:]))
    if more and to:  # A report may have cleared the shared mark after the next task was queued.
        owes.write_text("")
    elif not more:
        owes.unlink(missing_ok=True)
        (INBOX / f"{alias}.progress").unlink(missing_ok=True)


def settle(alias, last_words, more=False):
    """With more, another task is already handed over: it still owes its own answer."""
    with locked():
        _settle(alias, last_words, more)


def notice(alias, text):
    """Something is wrong with an agent: tell its parent and the human."""
    agent = next((a for a in agents() if a["alias"] == alias), None)
    deliver(recipients("@parent", alias), "from teamwork", f"{alias} {text}",
            agent["branch"] if agent else None, f"scripts/agentctl.sh peek {alias}")
    notify(f"{alias} {text}")


def warn_stalled():
    """Report, once each, long tasks and mail that nobody picks up. Called by the router."""
    def due(name, limit):
        path = INBOX / name
        if path.exists() and not path.read_text():
            st = path.stat()
            if time.time() - st.st_mtime > limit:
                path.write_text("warned")
                os.utime(path, (st.st_atime, st.st_mtime))
                return True
        return False

    for a in agents():
        alias = a["alias"]
        if due(f"{alias}.owes", OVERDUE):
            notice(alias, f"has been on its task for {OVERDUE // 60} minutes. It may be fine, stuck or waiting for a human")
        # A worker on a task reads its mail later. An orchestrator has no such mark, so it gets more time.
        if not (INBOX / f"{alias}.owes").exists() and due(f"{alias}.since", UNREAD if a["parent"] else 2 * UNREAD):
            notice(alias, "is not picking up its mail. A human should look: it may be at a trust, login or approval prompt")


def has_mail(alias):
    """A killed take leaves <alias>.taken behind: that is unread mail too."""
    return any((INBOX / f"{alias}.{x}").exists() for x in ("pending", "taken"))


def current_waiter(alias):
    try:
        return (INBOX / f"{alias}.waiter").read_text() == str(os.getpid())
    except FileNotFoundError:
        return False


def _claim(alias, *, waiter=False, queue=False):
    """Caller must hold locked()."""
    pending, taken = INBOX / f"{alias}.pending", INBOX / f"{alias}.taken"
    outstanding = (INBOX / f"{alias}.owes").exists()
    urgent = (INBOX / f"{alias}.urgent").exists()
    # A newer waiter or a Stop hook may have won the race since the idle check.
    # Urgent mail may wake an active waiter even while .owes exists.
    if waiter and (not current_waiter(alias) or (outstanding and not urgent)):
        return "", outstanding
    if not taken.exists():  # it exists only if an earlier take was killed: finish that one first
        if not pending.exists():
            return "", outstanding
        os.replace(pending, taken)
    text = taken.read_text(encoding="utf-8")
    with open(INBOX / f"{alias}.log", "a", encoding="utf-8") as f:
        f.write(text)
    if not (queue and outstanding) and any(a["alias"] == alias and a["parent"] for a in agents()):
        (INBOX / f"{alias}.owes").write_text("")
    if not pending.exists():
        (INBOX / f"{alias}.since").unlink(missing_ok=True)
        (INBOX / f"{alias}.urgent").unlink(missing_ok=True)
        (INBOX / f"{alias}.agy-nudge").unlink(missing_ok=True)
        (INBOX / f"{alias}.watcher-notified").unlink(missing_ok=True)
        (INBOX / f"{alias}.codex-steered").unlink(missing_ok=True)
    taken.unlink()
    return text.strip(), outstanding


def _take(alias):
    """Caller must hold locked()."""
    return _claim(alias)[0]


def claim(alias, *, waiter=False, queue=False):
    """Also return whether an earlier answer was outstanding, for a failed hand-over."""
    with locked():
        return _claim(alias, waiter=waiter, queue=queue)


def take(alias, *, waiter=False):
    """Atomically empty a mailbox. A copy stays in <alias>.log for humans."""
    return claim(alias, waiter=waiter)[0]


def put_back(alias, text, *, outstanding=False, urgent=False):
    """Return mail that could not be handed over, ahead of anything newer."""
    pending = INBOX / f"{alias}.pending"
    newer = pending.read_text(encoding="utf-8") if pending.exists() else ""
    tmp = INBOX / f"{alias}.tmp"
    tmp.write_text(text.rstrip("\n") + "\n" + newer, encoding="utf-8")
    os.replace(tmp, pending)
    if not outstanding:  # Never clear another turn's obligation or recreate one already answered.
        (INBOX / f"{alias}.owes").unlink(missing_ok=True)
    if urgent:
        (INBOX / f"{alias}.urgent").write_text(str(int(time.time())))
    (INBOX / f"{alias}.since").write_text("")


# ------------------------------------------------------------------ timers
def parse_delay(value):
    # Bare numbers are seconds. Require units in descending order, at most once each.
    if re.fullmatch(r"[0-9]+", value):
        value += "s"
    match = re.fullmatch(r"(?:([0-9]{1,5})h)?(?:([0-9]{1,5})m)?(?:([0-9]{1,5})s)?", value)
    h, m, s = (int(n or 0) for n in match.groups()) if match else (0, 0, 0)
    seconds = 3600 * h + 60 * m + s
    if not 1 <= seconds <= 86400:
        raise Refused("delay must be 1..86400 seconds (e.g. 30s, 10m, 1h30m)")
    return seconds


def _pid_cmdline(pid):
    """Inspect a process command line portably: /proc on Linux (works on BusyBox), ps on macOS/BSD."""
    if os.path.isdir("/proc"):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                return " ".join(p.decode("utf-8", "replace") for p in f.read().split(b"\x00") if p)
        except OSError:
            return ""
    return run("ps", "-ww", "-o", "command=", "-p", str(pid))


def add_timer(a):
    """Called under locked(); the child takes the same lock before reading its record."""
    delay = parse_delay(a.delay)
    target = a.to.lstrip("@") if a.to is not None else (whoami() or "")
    if not target or not any(x["alias"] == target for x in agents()):
        raise Refused("timer needs one registered target: --to @alias")
    timers = read_json(TIMERS, {})
    if len(timers) >= 20:
        raise Refused("limit is 20 pending timers")
    timer_id = secrets.token_hex(6)
    due = time.time() + delay
    child = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "state.py"), "_timer_fire", timer_id],
                             cwd=str(ROOT), start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    timers[timer_id] = {"due": due, "target": target, "message": a.message,
                        "urgent": a.urgent, "pid": child.pid}
    write_json(TIMERS, timers)
    print(f"timer {timer_id} for @{target} in {delay}s")


def list_timers():
    timers = read_json(TIMERS, {})
    if not timers:
        print("no pending timers")
    for timer_id, t in sorted(timers.items(), key=lambda pair: pair[1]["due"]):
        due = datetime.fromtimestamp(t["due"]).strftime("%Y-%m-%d %H:%M:%S")
        print(f"{timer_id} {due} @{t['target']}{' --urgent' if t['urgent'] else ''} {t['message']}")


def cancel_timers(timer_id, target=None):
    """Remove matching timers under locked(), then stop only their own sleepers."""
    timers = read_json(TIMERS, {})
    if timer_id != "all" and timer_id not in timers:
        raise Refused(f"no pending timer {timer_id}")
    removed = {key: t["pid"] for key, t in timers.items() if timer_id in ("all", key)
               and (target is None or target == t["target"])}
    if not removed:
        return 0
    write_json(TIMERS, {key: t for key, t in timers.items() if key not in removed})
    for key, pid in removed.items():
        # A sleeper may have crashed and its PID been reused before cancellation.
        if pid > 1 and _pid_cmdline(pid).endswith(f" _timer_fire {key}"):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGTERM)
    return len(removed)


def fire_due_timers(timer_id=None):
    """Detached sleepers and the router race here. Pop durably before delivery, never settle .owes."""
    urgent = []
    with contextlib.suppress(FileNotFoundError):
        with locked(create=False):
            timers = read_json(TIMERS, {})
            if not isinstance(timers, dict):
                return
            known = {a["alias"] for a in agents()}
            for key, t in list(timers.items()):
                if (timer_id is not None and key != timer_id) or t["due"] > time.time():
                    continue
                timers.pop(key)
                write_json(TIMERS, timers)
                if t["target"] not in known:
                    continue
                to = [t["target"]]
                deliver(to, f"from timer ({key})", t["message"], urgent=t["urgent"])
                if t["urgent"]:
                    urgent.append((steer_targets(to), f"timer ({key})", t["message"]))
    for args in urgent:
        steer_urgent(*args)


def timer_fire(timer_id):
    record = None
    with contextlib.suppress(FileNotFoundError):
        with locked(create=False):
            record = read_json(TIMERS, {}).get(timer_id)
    if not record:
        return
    while True:
        rem = record["due"] - time.time()
        if rem <= 0:
            break
        time.sleep(min(rem, 60))
    fire_due_timers(timer_id)


# ------------------------------------------------------------------ dashboard
def read_progress(alias):
    path = INBOX / f"{alias}.progress"
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    if not raw:
        return None
    ts_s, sep, text = raw.partition("\t")
    try:
        ts = int(ts_s) if sep else int(path.stat().st_mtime)
    except (ValueError, FileNotFoundError):
        ts = int(time.time())
    return {"at": ts, "text": text if sep else raw}


def write_progress(alias, text):
    """Record a local non-waking progress line for list/dashboard. Never wakes parent or touches .owes."""
    clean = " ".join((text or "").split())[:120]
    if not clean:
        return
    INBOX.mkdir(exist_ok=True)
    path = INBOX / f"{alias}.progress"
    fd, tmp = tempfile.mkstemp(dir=str(INBOX), prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"{int(time.time())}\t{clean}\n")
    os.replace(tmp, str(path))


def update_status(event=None, alert=None, router=None, usage=None):
    s = read_json(STATUS, {})
    s["updated_at"] = now()
    enriched = []
    for a in agents():
        item = dict(a)
        prog = read_progress(a["alias"])
        if prog:
            item["progress"] = prog["text"]
            item["progress_at"] = datetime.fromtimestamp(prog["at"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        enriched.append(item)
    s["agents"] = enriched
    s["events"] = (s.get("events", []) + ([event] if event else []))[-50:]
    alerts = s.get("alerts", []) + ([alert] if alert else [])
    # Cap history, never pending human decisions (ack also sends contract reminders).
    s["alerts"] = [a for a in alerts[:-20] if not a["acknowledged"]] + alerts[-20:]
    if router:
        s["router"] = router
    if usage:
        s["usage"] = usage
    waiting = [a for a in s["alerts"] if not a["acknowledged"]]
    s["RED_ALERT"] = (waiting or s["alerts"][-1:] or [None])[0]
    write_json(STATUS, s)


def ack():
    if any(os.environ.get(v) for v in AGENT_MARKS) or TOPLEVEL != ROOT \
            or not sys.stdin.isatty():
        raise Refused("only a human may acknowledge a RED_ALERT, from their own terminal")
    s = read_json(STATUS, {})
    waiting = [a for a in s.get("alerts", []) if not a["acknowledged"]]
    for a in waiting:
        a["acknowledged"] = True
        print(f"acknowledged: {a['what']} {a['url']}")
    write_json(STATUS, s)
    update_status()
    if any("contract.md" in (a.get("artifact") or "").lower() for a in waiting):
        deliver(recipients("@all"), "from human", "docs/CONTRACT.md may have changed. Commit your work, run "
                "`git fetch && git merge origin/main`, then read the contract again before you continue",
                "origin/main:docs/CONTRACT.md")
    if not waiting:
        print("no pending alert")


# ------------------------------------------------------------------ Claude hook
def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def caller():
    """The program that runs this hook, skipping shells: (pid, name, start time)."""
    pid = os.getppid()
    c_env = dict(os.environ, LC_ALL="C")
    for _ in range(4):
        fields = run("ps", "-o", "ppid=,lstart=,comm=", "-p", str(pid), env=c_env).split(None, 6)
        if len(fields) < 7:
            return None
        name = os.path.basename(fields[6]).lstrip("-")
        if name not in ("sh", "bash", "zsh", "dash"):
            return pid, name, " ".join(fields[1:6])
        pid = int(fields[0])
    return None


def owns_mailbox(alias):
    """One Claude process per alias: the first one, while it lives. A second session in the same folder,
    or a `claude -p` started by the agent, must not take its mail."""
    if any(os.environ.get(v) for v in ("CODEX_THREAD_ID", "ANTIGRAVITY_AGENT", "GROK_AGENT")) and not os.environ.get("CLAUDECODE"):
        return False
    me = caller()
    if not me:
        return True
    if re.search("grok|agy|codex|cursor|opencode", me[1], re.I):  # grok also runs the hooks of .claude/settings.json
        return False
    path = INBOX / f"{alias}.owner"
    c_env = dict(os.environ, LC_ALL="C")
    with locked():
        pid, _, started = (path.read_text() if path.exists() else "").partition(" ")
        if pid and pid != str(me[0]) and run("ps", "-o", "lstart=", "-p", pid, env=c_env).split() == started.split():
            return False
        path.write_text(f"{me[0]} {me[2]}")
    return True


def nudge(alias, delay):
    """After an API error Claude stops and no Stop hook runs, so nothing would wake it. At that moment it
    sits at an empty prompt: after the delay type one line, unless a new turn began meanwhile."""
    path = INBOX / f"{alias}.nudge"
    time.sleep(delay)
    if not path.exists() or alias not in (live_sessions() or ()):
        return
    with locked():
        try:
            if path.read_text() != str(os.getpid()):
                return
        except FileNotFoundError:
            return
        path.unlink(missing_ok=True)
    target = f"=agent-{alias}:"
    run(*TMUX, "send-keys", "-t", target, "-l", "A technical error interrupted you. Continue where you were.")
    time.sleep(1)
    run(*TMUX, "send-keys", "-t", target, "Enter")


def _read_hook_json():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def hook(mode):
    """Claude hooks. stop: hand over mail, or settle the task. wait (asyncRewake): sleep at zero token cost
    until mail arrives, then exit 2. failed: the turn died of an API error. prompt: a new turn begins."""
    alias = whoami(tool="claude")
    registered = next((a for a in agents() if a["alias"] == alias), None)
    if not alias or registered and registered["tool"] != "claude" or not owns_mailbox(alias):
        return 0
    if mode == "prompt":
        with locked():
            (INBOX / f"{alias}.nudge").unlink(missing_ok=True)
        return 0
    if mode == "failed":
        error = _read_hook_json().get("error") or "unknown"
        if registered and (registered["external"] or error in FATAL):
            with locked():
                notice(alias, f"stopped because of an API error ({error}). A human must look at its window")
        else:
            delay = "600" if error == "rate_limit" else "120"
            # Register before returning: a slow child must not undo a newer prompt's cancellation.
            with locked():
                child = subprocess.Popen([sys.executable, __file__, "nudge", alias, delay, "--registered"],
                                         start_new_session=True,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                (INBOX / f"{alias}.nudge").write_text(str(child.pid))
        return 0
    intro = f"INCOMING MESSAGE FOR {alias}:\n"
    if mode == "urgent":
        if registered and not registered["external"]:
            return 0  # managed tmux Claude already receives immediate steer_tmux
        text = ""
        with locked():
            if (INBOX / f"{alias}.urgent").exists():
                text = _take(alias)
        if text:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": intro + text,
            }}))
        return 0
    if mode == "stop":
        turn = _read_hook_json()
        with locked():
            if not turn.get("background_tasks"):  # otherwise it is only waiting for its own subagents
                _settle(alias, turn.get("last_assistant_message") or "(none)")  # before new mail replaces the old task
            text = _take(alias)
        if text:
            print(json.dumps({"decision": "block", "reason": intro + text}))
        return 0
    ancestors, pid, c_env = [], os.getppid(), dict(os.environ, LC_ALL="C")
    while pid > 1 and len(ancestors) < 3:
        ancestors.append(pid)
        pid = int(run("ps", "-o", "ppid=", "-p", str(pid), env=c_env) or 0)
    with locked():
        (INBOX / f"{alias}.waiter").write_text(str(os.getpid()))
    while True:
        time.sleep(2)
        # A newer waiter replaced this one, or Claude is gone: leave the mail untouched.
        if not current_waiter(alias) or not all(map(alive, ancestors)):
            return 0
        # While a task is open, its Stop hook settles it and hands over regular mail; urgent mail wakes now.
        if has_mail(alias) and (not (INBOX / f"{alias}.owes").exists() or (INBOX / f"{alias}.urgent").exists()):
            text = take(alias, waiter=True)
            if text:
                print(intro + text, file=sys.stderr)
                return 2


# ------------------------------------------------------------------ CLI for the shell scripts
def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("root", "whoami", "list", "ack", "prune", "timer-list"):
        sub.add_parser(name)
    sub.add_parser("clear").add_argument("--stop", action="store_true")
    for name in ("unregister", "kill", "take", "exited", "putback", "settle", "has-mail"):
        sub.add_parser(name).add_argument("alias")
    s = sub.add_parser("agy-pump")
    s.add_argument("alias")
    s.add_argument("worker_pid", nargs="?", type=int)
    s = sub.add_parser("trust-dir")
    s.add_argument("tool")
    s.add_argument("directory")
    s = sub.add_parser("watcher")
    s.add_argument("alias")
    s.add_argument("pid", type=int)
    s.add_argument("--clear", action="store_true")
    s.add_argument("--notified", action="store_true")
    s = sub.add_parser("timer-add")
    s.add_argument("delay")
    s.add_argument("message")
    s.add_argument("--to")
    s.add_argument("--urgent", action="store_true")
    for name in ("timer-cancel", "_timer_fire"):
        sub.add_parser(name).add_argument("timer_id")
    s = sub.add_parser("hook")
    s.add_argument("mode", choices=("stop", "wait", "failed", "prompt", "urgent"))
    s = sub.add_parser("nudge")
    s.add_argument("alias")
    s.add_argument("delay", type=int)
    s.add_argument("--registered", action="store_true", help="the failure hook already registered this process")
    s = sub.add_parser("notice")
    s.add_argument("alias")
    s.add_argument("text")
    s = sub.add_parser("register")
    s.add_argument("alias")
    s.add_argument("--role", required=True, choices=("orchestrator", "worker"))
    s.add_argument("--tool", required=True)
    s.add_argument("--model")
    s.add_argument("--account", choices=("1", "2"))
    s.add_argument("--parent")
    s.add_argument("--external", action="store_true")
    s.add_argument("--tui", action="store_true")
    s = sub.add_parser("send")
    s.add_argument("target")
    s.add_argument("message")
    s.add_argument("--from", dest="sender")
    s.add_argument("--artifact")
    s.add_argument("--verify")
    s.add_argument("--urgent", action="store_true")
    s = sub.add_parser("progress")
    s.add_argument("message")
    s.add_argument("--from", dest="sender")
    a = p.parse_args()

    if a.cmd == "root":
        print(ROOT)
    elif a.cmd == "whoami":
        print(whoami() or "")
    elif a.cmd == "trust-dir":
        if a.tool in ("claude", "codex"):
            with locked():
                trust_dir(a.tool, a.directory)
    elif a.cmd == "agy-pump":
        agy_pump(a.alias, a.worker_pid)
    elif a.cmd == "_timer_fire":
        timer_fire(a.timer_id)
    elif a.cmd == "take":
        print(take(a.alias))
    elif a.cmd == "settle":
        settle(a.alias, sys.stdin.read())
    elif a.cmd == "has-mail":
        return 0 if has_mail(a.alias) else 1
    elif a.cmd == "hook":
        return hook(a.mode)
    elif a.cmd == "nudge":
        if not a.registered:  # Direct invocation, not a child of the StopFailure hook.
            with locked():
                (INBOX / f"{a.alias}.nudge").write_text(str(os.getpid()))
        nudge(a.alias, a.delay)
    elif a.cmd == "list":
        live = live_sessions()
        row = "{:<13} {:<13} {:<9} {:<23} {:<11} {:<5} {:<21} {:<9} {:<7} {:<8} {}"
        print(row.format("ALIAS", "ROLE", "TOOL", "MODEL", "PARENT", "DEPTH", "BRANCH", "STATE", "TASK", "MAIL", "ACTIVITY"))
        for x in agents():
            status = ("external" if x["external"] else "unknown" if live is None
                      else "DEAD" if is_dead(x, live) else "running")
            owes = INBOX / f"{x['alias']}.owes"
            try:
                task = f"{int(time.time() - owes.stat().st_mtime) // 60} min"
            except FileNotFoundError:
                task = "-"
            mail = "waiting" if has_mail(x["alias"]) else "-"
            prog = read_progress(x["alias"])
            if prog:
                age = max(0, int(time.time()) - prog["at"])
                ago = f"{age}s" if age < 60 else f"{age // 60}m"
                activity = f"{ago} ago: {prog['text'][:60]}"
            else:
                activity = "-"
            print(row.format(x["alias"], x["role"], quota_tool(x), (x["model"] or "default")[:23], x["parent"] or "-",
                             x["depth"], x["branch"], status, task, mail, activity))
    elif a.cmd == "watcher":
        # Serialize PID replacement and conditional cleanup so an old EXIT cannot remove a new watcher.
        marker = INBOX / f"{a.alias}.watcher"
        with contextlib.suppress(FileNotFoundError):
            with locked(create=not a.clear):
                if not a.clear:
                    marker.write_text(str(a.pid))
                    print(INBOX)
                elif marker.read_text().strip() == str(a.pid):
                    marker.unlink()
                    if a.notified:
                        (INBOX / f"{a.alias}.watcher-notified").write_text(str(time.time()))
    elif a.cmd == "exited":
        with contextlib.suppress(FileNotFoundError):
            with locked(create=False):
                # A delayed EXIT trap can run after the alias has already been reused.
                exited(a.alias, os.environ.get("AGENT_INSTANCE"))
    else:
        with locked():
            if a.cmd == "ack":
                ack()
            elif a.cmd == "timer-add":
                add_timer(a)
            elif a.cmd == "timer-list":
                list_timers()
            elif a.cmd == "timer-cancel":
                print(f"cancelled {cancel_timers(a.timer_id)} timer(s)")
            elif a.cmd == "clear":
                live = live_sessions()
                if live is None:
                    raise Refused("tmux is not reachable: registrations kept")
                if a.stop:
                    cancel_timers("all")
                for agent in agents():
                    if a.stop:
                        kill(agent["alias"], live)
                    else:
                        unregister(agent["alias"])
            elif a.cmd == "prune":
                prune()
            elif a.cmd == "unregister":
                unregister(a.alias)
            elif a.cmd == "kill":
                kill(a.alias)
            elif a.cmd == "notice":
                notice(a.alias, a.text)
            elif a.cmd == "putback":
                put_back(a.alias, sys.stdin.read())
            elif a.cmd == "register":
                agent = register(a)
                print(f"{agent['worktree']}\n{agent['branch']}\n{agent['depth']}\n{agent['parent'] or ''}\n{agent['instance']}")
            elif a.cmd == "progress":
                sender = a.sender or whoami()
                if not sender or not any(x["alias"] == sender for x in agents()):
                    raise Refused(f"'{sender or '(none)'}' is not a registered agent")
                write_progress(sender, a.message)
                update_status()
            elif a.cmd == "send":
                sender = a.sender or whoami()
                to = recipients(a.target, sender)
                if not to:
                    raise Refused(f"no active agent matches {a.target}")
                deliver(to, f"from {sender or 'human'}", a.message, a.artifact, a.verify, urgent=a.urgent)
                # Answering the parent or delegating to a child settles the task. Asking a peer does not.
                if set(to) & set(recipients("@parent @children", sender)):
                    (INBOX / f"{sender}.owes").unlink(missing_ok=True)
                    (INBOX / f"{sender}.progress").unlink(missing_ok=True)
                if a.urgent:
                    steer = steer_targets(to)
                print("delivered to: " + ", ".join(to))
    if a.cmd == "send" and a.urgent:
        steer_urgent(steer, sender or "human", a.message)
    return 0


def steer_targets(to):
    """Snapshot busy state with delivery under locked(); pre-stamp codex-steered before releasing the lock."""
    out = []
    for a in agents():
        if a["alias"] not in to:
            continue
        if not a["external"] and a.get("tui") and a["tool"] == "codex":
            (INBOX / f"{a['alias']}.codex-steered").write_text(str(time.time()))
        out.append((a, (INBOX / f"{a['alias']}.owes").exists()))
    return out


def steer_urgent(targets, sender, message):
    live = None
    for ag, busy in targets:
        t, tool = ag["alias"], ag["tool"]
        if ag["external"]:
            notify(f"URGENT for {t} from {sender}: {message[:80]}")
        elif (tool == "claude" and (busy or not has_live_waiter(t))) or (ag.get("tui") and tool in ("grok", "agy", "codex")):
            if live is None:
                live = live_sessions() or set()
            if t in live:
                if tool == "agy":
                    nudge_agy(t)
                elif has_mail(t):
                    if tool == "codex":
                        (INBOX / f"{t}.codex-steered").write_text(str(time.time()))
                    steer_tmux(f"=agent-{t}:", is_grok=(tool == "grok"))
            elif tool == "codex":
                with contextlib.suppress(FileNotFoundError):
                    with locked(create=False):
                        (INBOX / f"{t}.codex-steered").unlink(missing_ok=True)


def live_marker(alias, marker):
    try:
        pid = int((INBOX / f"{alias}.{marker}").read_text().strip())
        return pid > 1 and alive(pid)
    except (FileNotFoundError, ValueError, OverflowError):
        return False


def has_live_waiter(alias):
    return live_marker(alias, "waiter")


def has_live_watcher(alias):
    return live_marker(alias, "watcher")


def nudge_agy(alias, *, from_pump=False):
    """The sender and fallback pump share a claim so they never type the same prompt twice."""
    with locked():
        if not has_mail(alias) or has_live_watcher(alias):
            return
        now_ts = time.time()
        urgent_path = INBOX / f"{alias}.urgent"
        urgent = urgent_path.exists()
        # After watch --once wakes agy, give it 15s to read inbox before agy_pump falls back to steer_tmux.
        notified = INBOX / f"{alias}.watcher-notified"
        if from_pump and notified.exists():
            try:
                wn_mtime = notified.stat().st_mtime
                if now_ts - wn_mtime < 15:
                    if not urgent or wn_mtime >= urgent_path.stat().st_mtime - 0.5:
                        return
            except FileNotFoundError:
                pass
        since = INBOX / f"{alias}.since"
        if not urgent and (not since.exists() or now_ts - since.stat().st_mtime < 15):
            return
        stamp = []
        for suffix in ("pending", "taken"):
            p = INBOX / f"{alias}.{suffix}"
            try:
                st = p.stat()
                stamp.append([st.st_mtime_ns, st.st_size])
            except FileNotFoundError:
                stamp.append(None)
        stamp.append(urgent)
        mark = INBOX / f"{alias}.agy-nudge"
        if read_json(mark, None) == stamp:
            return
        write_json(mark, stamp)
    steer_tmux(f"=agent-{alias}:", urgent=urgent)


def agy_pump(alias, worker_pid=None):
    parent = os.getppid()
    while os.getppid() == parent and (worker_pid is None or alive(worker_pid)):
        if has_mail(alias) and not has_live_watcher(alias):
            nudge_agy(alias, from_pump=True)
        time.sleep(3)


def grok_is_queued(pane):
    """Return True when a captured Grok TUI pane shows a queued prompt waiting for Enter:send now."""
    lines = [line for line in pane.splitlines() if line.strip()]
    if not lines:
        return False
    footer = "\n".join(lines[-4:])
    if "Enter:send now" in footer:
        return True
    bottom = "\n".join(lines[-10:])
    return bool(re.search(r"^\s*(?:[▾▸>v]\s*)?Queued\s+[1-9]\d*\s*$", bottom, re.M))


def steer_tmux(target, is_grok=False, urgent=True):
    prompt = "URGENT message arrived: run scripts/agentctl.sh inbox now" if urgent else "You have mail: run scripts/agentctl.sh inbox"
    run(*TMUX, "send-keys", "-t", target, "-l", prompt)
    time.sleep(0.2)
    run(*TMUX, "send-keys", "-t", target, "Enter")
    if not is_grok:
        return
    # While Grok TUI is busy mid-turn, the first Enter only queues the message (Enter:queue)
    # and switches the footer to Enter:send now. Send a second Enter only when queued so idle stays safe.
    for _ in range(6):
        time.sleep(0.25)
        if grok_is_queued(run(*TMUX, "capture-pane", "-p", "-t", target)):
            run(*TMUX, "send-keys", "-t", target, "Enter")
            return


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Refused as e:
        sys.exit(f"REFUSED: {e}")
