#!/usr/bin/env python3
"""Remaining quota of every installed CLI. Costs no tokens.

Runs outside the repo, so our own Claude hooks stay out of it.
"""
import concurrent.futures
import glob
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import state

LOW = 90  # percent used
FRESH = 10 * 60  # seconds; the router refreshes every 5 minutes


def call(*cmd, home=None, combined=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_", "CLAUDE"))}
    env["HOME"] = base_home()
    if home == second_home():
        cmd = (os.path.join(os.path.dirname(__file__), "agy2.sh"), *cmd[1:])
    if env.pop("TEAM_AGY_BASE_HOME", None):
        env["DBUS_SESSION_BUS_ADDRESS"] = env.pop("TEAM_AGY_BASE_BUS", "")
        for key in ("GNOME_KEYRING_CONTROL", "XDG_DATA_HOME", "XDG_RUNTIME_DIR"):
            env.pop(key, None)
    # Not /tmp: any user of this computer can leave a .claude/settings.json there, and Claude runs its hooks.
    cwd = os.path.join(base_home(), ".cache", "teamwork")
    os.makedirs(cwd, mode=0o700, exist_ok=True)
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if combined else subprocess.PIPE,
                          text=True, stdin=subprocess.DEVNULL, timeout=40,
                          cwd=cwd, env=env, check=True).stdout


def claude():
    text = json.loads(call("claude", "-p", "/usage", "--strict-mcp-config", "--output-format", "json"))["result"]
    return [(m[1], int(m[2]), m[3]) for m in re.finditer(r"^Current (.+?): (\d+)% used.*?resets (.+)$", text, re.M)]


def agy(home=None):
    command = json.loads(call("agy", "usage", "--json", home=home)).get("command") or {}
    groups = (command.get("data") or {}).get("groups") or []
    rows = []
    for g in groups:
        for b in g.get("buckets") or []:
            remaining = b.get("remaining_fraction")
            if not isinstance(remaining, (int, float)):  # Zero is a valid, exhausted bucket.
                continue
            window = f"{g.get('name') or 'unknown'} {b.get('window') or 'unknown'}"
            rows.append((window, round(100 - 100 * remaining), b.get("reset_time") or "unknown"))
    return rows


def grok():
    r = json.loads(call("grok", "usage", "--json"))
    used = r.get("usedPercent")
    if not isinstance(used, (int, float)):
        return []
    return [(r.get("period") or "unknown", round(used), r.get("resetsAt") or "unknown")]


def codex():
    """Codex has no usage command: read the limits stored with its most recent turn."""
    home = os.environ.get("CODEX_HOME") or os.path.join(base_home(), ".codex")
    files = glob.glob(f"{home}/sessions/**/*.jsonl", recursive=True)
    dated = []
    for path in files:
        try:
            dated.append((os.path.getmtime(path), path))
        except OSError:
            continue
    now = datetime.now().timestamp()  # after a reset the stored number is history
    partial = False
    for _, path in sorted(dated, reverse=True)[:10]:
        latest_rows = None
        try:
            with open(path, "rb") as f:
                for line in f:
                    if b'"rate_limits"' not in line:
                        continue
                    try:
                        limits = json.loads(line)["payload"]["rate_limits"]
                    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
                        if not line.endswith(b"\n"):  # Codex may still be appending this event.
                            partial = True
                        continue
                    if not isinstance(limits, dict):
                        continue
                    rows = []
                    for w in (limits.get("primary"), limits.get("secondary")):
                        if not isinstance(w, dict):
                            continue
                        mins, pct, reset = w.get("window_minutes"), w.get("used_percent"), w.get("resets_at")
                        if mins is None or pct is None or reset is None:
                            continue
                        rows.append((f"{mins // 60}h window", round(pct) if reset > now else 0,
                                     datetime.fromtimestamp(reset, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
                    if rows:
                        latest_rows = rows
        except OSError:
            continue
        if latest_rows:
            return latest_rows
    if partial:  # Let collect() preserve existing warnings when no complete sample is available.
        raise ValueError("incomplete Codex quota event")
    return []


def warn_low(rows):
    """Tell the orchestrators, once per agent and limit, that a running agent's tool is nearly used up."""
    path = state.INBOX / "low.json"
    warned, low = set(state.read_json(path, [])), set()
    orchestrators = state.recipients("@orchestrators")
    if not orchestrators:
        return  # nobody to tell yet: do not mark it as told
    others = {}
    for r in rows:
        if "error" not in r:
            others[r["tool"]] = max(others.get(r["tool"], 0), r["used_percent"])
    room = ", ".join(f"{t} ({p}% used)" for t, p in sorted(others.items(), key=lambda x: x[1]) if p < LOW)
    known = state.agents()
    for r in rows:
        users = [a["alias"] for a in known if state.quota_tool(a) == r["tool"]] if r.get("low") else []
        keys = {f"{r['tool']} {r.get('window')} {u}" for u in users}
        if keys - warned:
            state.deliver(orchestrators, "from router",
                          f"{r['tool']} is at {r['used_percent']}% of its {r['window']} limit, resets {r['resets']}. "
                          f"Used by: {', '.join(users)}. Let them finish and commit, then give new work to an agent on "
                          f"another tool (kill the finished one first if all 4 places are taken). With room: {room or 'none'}", None, "scripts/agentctl.sh usage")
        low |= keys
        if "error" in r:  # unknown now: keep what was already said about this tool
            low |= {k for k in warned if k.startswith(r["tool"] + " ")}
    state.write_json(path, sorted(low))  # a limit that has reset may warn again


def base_home():
    return os.environ.get("TEAM_AGY_BASE_HOME") or os.path.expanduser("~")


def second_home():
    return os.path.join(base_home(), ".agy-account2")


def check_profiles():
    # Different HOME directories can still share a desktop keyring. Never log identities.
    identities = set()
    for home in (base_home(), second_home()):
        status = call("agy", "login", "--status", home=home, combined=True)
        matches = re.findall(r"[^\s<>()[\]]+@[^\s<>()[\]]+", status)
        if len(matches) != 1:
            raise ValueError("could not verify AGY login")
        identities.add(matches[0].casefold())
    if len(identities) != 2:
        raise ValueError("both AGY profiles use the same login")


def agy_second():
    check_profiles()
    return agy(second_home())


def collect():
    tools = {t.__name__: t for t in (claude, agy, grok, codex) if shutil.which(t.__name__)}
    if "agy" in tools and os.path.isdir(second_home()):
        tools["agy-2"] = agy_second
    rows = []
    if tools:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(tools)) as pool:
            for tool, job in [(name, pool.submit(fn)) for name, fn in tools.items()]:
                try:
                    windows = job.result()
                    if not windows:  # Missing data is not evidence that the limit has reset.
                        rows.append({"tool": tool, "error": "no quota sample"})
                        continue
                    rows += [{"tool": tool, "window": w, "used_percent": p, "resets": r, "low": p >= LOW}
                             for w, p, r in windows]
                except Exception as e:  # one broken CLI must not hide the others
                    rows.append({"tool": tool, "error": f"{type(e).__name__}: {e}"[:160]})
    with state.locked():
        state.update_status(usage={"at": state.now(), "tools": rows})
        warn_low(rows)
    return rows


def recent():
    """What the router collected. Agents in a sandbox could not reach the providers themselves."""
    u = state.read_json(state.STATUS, {}).get("usage")
    if isinstance(u, dict) and isinstance(u.get("at"), str):
        try:
            if datetime.now(timezone.utc) - datetime.fromisoformat(u["at"].replace("Z", "+00:00")) < timedelta(seconds=FRESH):
                rows = u.get("tools") or []
                dual = os.path.isdir(second_home()) and bool(shutil.which("agy"))
                if not dual or any(r.get("tool") == "agy-2" for r in rows):
                    return rows
        except ValueError:
            pass
    return None


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-profiles"]:
        try:
            check_profiles()
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            sys.exit(f"Cannot use AGY account 2: {exc}")
        sys.exit(0)
    for r in recent() or collect():
        if "error" in r:
            print(f"{r['tool']:<8}unavailable ({r['error']})")
        else:
            print(f"{r['tool']:<8}{r['window']:<24}{r['used_percent']:>3}% used  resets {r['resets']}"
                  + ("  <- LOW" if r["low"] else ""))
    sys.exit(0)
