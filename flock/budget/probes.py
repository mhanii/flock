"""Ask each CLI for its remaining quota and its models. None of these calls spend tokens."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import queue
import re
import subprocess
import tempfile
import threading
import time
from zoneinfo import ZoneInfo

from flock import __version__
from flock.adapters import registry
from flock.budget.quota import Quota
from flock.common import io, proc


class ProbeError(RuntimeError):
    pass


def _run(argv: list[str], env: dict, timeout: float = 45) -> str:
    # Outside any repo, so project hooks and settings stay out of it.
    done = proc.run(argv, cwd=tempfile.gettempdir(), timeout=timeout, env=env)
    if done.code:
        said = (io.find_json_object(done.output) or {}).get("error")  # Some explain it inside a JSON.
        raise ProbeError(io.clip(said if isinstance(said, str) and said else done.output, 200) or f"exit {done.code}")
    return done.output


def _window_name(minutes: float) -> str:
    hours = minutes / 60
    return f"{hours / 24:.0f}d" if hours >= 24 else f"{hours:.0f}h"


def _json(text: str) -> dict:
    data = io.find_json_object(text)
    if data is None:
        raise ProbeError("respuesta sin JSON")
    return data


def codex_app_server(command: str, env: dict) -> tuple[list[dict], list[str]]:
    child = proc.Child([command, "app-server"], cwd=tempfile.gettempdir(), env=env,
                       stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    lines: queue.Queue = queue.Queue()

    def pump() -> None:
        for raw in child.popen.stdout:
            lines.put(raw)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()

    def send(**message) -> None:
        child.popen.stdin.write((json.dumps(message) + "\n").encode())
        child.popen.stdin.flush()

    def call(number: int, method: str, params: dict | None = None) -> dict:
        send(id=number, method=method, **({} if params is None else {"params": params}))
        deadline = time.monotonic() + 25
        while True:
            raw = lines.get(timeout=max(0.1, deadline - time.monotonic()))
            if raw is None:
                raise ProbeError("app-server se cerró")
            message = json.loads(raw)
            if message.get("id") == number:
                if "error" in message:
                    raise ProbeError(io.clip(message["error"].get("message"), 160))
                return message.get("result") or {}

    try:
        call(0, "initialize", {"clientInfo": {"name": "flock", "title": "Flock", "version": __version__}})
        send(method="initialized")
        try:
            limits = call(1, "account/rateLimits/read").get("rateLimits") or {}
        except ProbeError:  # An API key has no limits to read, but it works. Without a session, it does not.
            who = call(3, "account/read", {})
            if who.get("requiresOpenaiAuth") and not who.get("account"):
                raise ProbeError("sin sesión: ejecuta codex login") from None
            if (who.get("account") or {}).get("type") == "chatgpt":
                raise
            limits = {}
        models = [m["id"] for m in call(2, "model/list", {}).get("data", []) if m.get("id")]
    except (queue.Empty, OSError, ValueError) as exc:
        raise ProbeError(f"app-server no responde: {type(exc).__name__}") from exc
    finally:
        child.kill()
        child.close()
    rows = [{"pool": "default", "window": _window_name(w["windowDurationMins"] or 0),
             "used_pct": float(w["usedPercent"]), "resets_at": w.get("resetsAt")}
            for w in (limits.get("primary"), limits.get("secondary")) if w]
    return rows, models


def agy_usage(command: str, env: dict) -> tuple[list[dict], list[str]]:
    data = (_json(_run([command, "usage", "--json"], env)).get("command") or {}).get("data") or {}
    rows = []
    for group in data.get("groups") or []:
        for bucket in group.get("buckets") or []:
            left = bucket.get("remaining_fraction")
            if isinstance(left, (int, float)):  # 0 is a valid, exhausted bucket.
                window = {"weekly": "7d"}.get(bucket.get("window"), bucket.get("window") or "?")
                rows.append({"pool": group.get("name") or "default", "window": window,
                             "used_pct": round(100 - 100 * left, 1),
                             "resets_at": io.parse_iso(bucket.get("reset_time"))})
    try:
        listed = _run([command, "models"], env)
    except (ProbeError, subprocess.SubprocessError):
        if not rows:
            raise
        listed = ""  # The quota is what matters. The models of the last time are still known.
    return rows, re.findall(r"^([a-z0-9][\w.-]+)\t", listed, re.M)


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_CLAUDE_RESET = re.compile(r"\bresets ([A-Z][a-z]{2}) (\d{1,2})(?:, (\d{4}))?,? (?:at )?(\d{1,2})(?::(\d{2}))?([ap]m)(?: \(([^)]+)\))?")


def _claude_reset(text: str, now: float) -> float | None:
    """'resets Dec 25, 3:50am (Europe/Madrid)' -> timestamp. It only says the year if it is another one: without it, take the closest to now."""
    match = _CLAUDE_RESET.search(text)
    if not match or match[1].lower() not in _MONTHS:
        return None
    try:
        zone = ZoneInfo(match[7]) if match[7] else None
    except (ValueError, OSError, KeyError):  # Windows has no zone database, and the CLI prints the local zone.
        zone = None
    found = []
    this = datetime.fromtimestamp(now).year
    for year in [int(match[3])] if match[3] else range(this - 1, this + 2):
        try:
            found.append(datetime(year, _MONTHS.index(match[1].lower()) + 1, int(match[2]),
                                  int(match[4]) % 12 + 12 * (match[6] == "pm"), int(match[5] or 0), tzinfo=zone).timestamp())
        except ValueError:  # 29 February, or a format we do not know.
            continue
    return min(found, key=lambda at: abs(at - now), default=None)


def _claude_windows(text: str, now: float) -> list[dict]:
    return [{"pool": "default", "window": m[1], "used_pct": float(m[2]), "resets_at": _claude_reset(m[3], now)}
            for m in re.finditer(r"^Current (.+?): (\d+)% used(.*)$", text, re.M)]


def claude_usage(command: str, env: dict) -> tuple[list[dict], list[str]]:
    text = str(_json(_run([command, "-p", "/usage", "--strict-mcp-config", "--output-format", "json"], env)).get("result"))
    return _claude_windows(text, time.time()), []


def _listed(text: str) -> list[str]:
    """Model ids from a printed list: one per line, maybe with a bullet, a mark or a description."""
    return list(dict.fromkeys(re.findall(r"^[\s*•>-]*([a-z0-9][\w./:-]*[\d./-][\w./:-]*)(?:\s|$)", text, re.M)))


def opencode_models(command: str, env: dict) -> tuple[list[dict], list[str]]:
    return [], [m for m in _listed(_run([command, "models"], env)) if "/" in m]


def grok_usage(command: str, env: dict) -> tuple[list[dict], list[str]]:
    listed = _run([command, "models"], env)
    if "not authenticated" in listed:  # It lists the models and ends well all the same.
        raise ProbeError("sin sesión: ejecuta grok login")
    # Those of the person's own config.toml can have any name.
    models = list(dict.fromkeys(re.findall(r"^\s+[*-] (\S+)", listed, re.M))) or [m for m in _listed(listed) if m.startswith("grok")]
    try:
        data = io.find_json_object(_run([command, "usage", "--json"], env)) or {}
    except (ProbeError, subprocess.SubprocessError):  # Most plans have no such command yet. The account works.
        data = {}
    if not isinstance(data.get("usedPercent"), (int, float)):
        return [], models
    return [{"pool": "default", "window": data.get("period") or "?", "used_pct": float(data["usedPercent"]),
             "resets_at": io.parse_iso(data.get("resetsAt"))}], models


PROBES = {"codex_app_server": codex_app_server, "agy_usage": agy_usage, "claude_usage": claude_usage,
          "grok_usage": grok_usage, "opencode_models": opencode_models}


def signed_in(account: dict) -> bool | None:
    """What the CLI says about its session. None if it has no way to tell, or did not manage to answer."""
    manifest = registry.get(account["tool"])
    status, command = manifest.get("login_status_args"), registry.find_command(account["tool"], account.get("command"))
    if not status or not command:
        return None
    done = proc.run([command, *status], cwd=tempfile.gettempdir(), timeout=30,
                    env=proc.clean_env(account.get("env"), drop_store_aliases=manifest.get("drop_store_aliases", False)))
    return None if done.code in (124, 127) else done.code == 0


def probe(account: dict) -> tuple[list[dict], list[str]]:
    manifest = registry.get(account["tool"])
    command = registry.find_command(account["tool"], account.get("command"))
    if not command:
        raise ProbeError("CLI no instalada")
    env = proc.clean_env(account.get("env"), drop_store_aliases=manifest.get("drop_store_aliases", False))
    if need := manifest.get("min_version"):
        found = re.search(r"\d+(?:\.\d+)+", _run([command, "--version"], env))
        if found and tuple(map(int, found[0].split(".")[:2])) < tuple(map(int, need.split("."))):
            raise ProbeError(f"versión {found[0]}, hace falta la {need} o posterior: {manifest.get('install', 'actualízala')}")
    kind = manifest.get("usage_probe")
    if not kind:
        return [], list(manifest.get("suggested_models") or [])
    return PROBES[kind](command, env)


def refresh(quota: Quota, *, max_age_s: float = 0, only: list[str] | None = None) -> dict[str, str]:
    """Update every enabled account in parallel. Returns {account: error}, with '' for success."""
    accounts = {name: a for name, a in quota.config["accounts"].items()
                if a.get("enabled", True) and (not only or name in only) and quota.probe_age(name) >= max_age_s}

    def one(item: tuple[str, dict]) -> tuple[str, str]:
        name, account = item
        try:
            rows, models = probe(account)
        except Exception as exc:  # Whatever one CLI prints after an update, the others are still read.
            quota.record_probe(name, io.clip(str(exc) or type(exc).__name__, 200))
            return name, str(exc) or type(exc).__name__
        if rows and account.get("quota", "auto") != "manual":
            quota.record_windows(name, rows)
        quota.record_probe(name, "", models)
        return name, ""

    if not accounts:
        return {}
    with ThreadPoolExecutor(max_workers=min(6, len(accounts))) as pool:
        return dict(pool.map(one, accounts.items()))
