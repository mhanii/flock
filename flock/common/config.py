"""Settings: defaults, then ~/.flock/config.toml, then the project's flock.toml. Later ones win."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import tomllib

from flock.common import io, paths

HEADER = "Configuración de Flock. Cámbiala con: flk config"
LEVELS = ("L0", "L1", "L2", "L3")
PERMISSIONS = ("sandbox", "auto", "bypass")

# What a piece of work is about. The person decides who does each one; the planner only says which is which.
WORK = {
    "general": "General", "frontend": "Frontend", "backend": "Backend", "data": "Datos", "tests": "Pruebas",
    "docs": "Documentación", "plan": "Planificar", "review": "Revisar"}
TASK_KINDS = [k for k in WORK if k not in ("plan", "review")]
DIFFICULTY = ("normal", "advanced")

DEFAULTS: dict = {
    "autonomy": {"level": "L1", "size": "auto"},  # size: "auto" measures each request; "full" always gives it the whole process.
    "permissions": "auto",
    "accounts": {},
    "work": {},
    "roles": ["architect", "backend", "frontend", "qa", "research", "security"],
    "packs": {},
    "quota": {"reserve_pct": 10, "warn_pct": 90, "refresh_s": 300, "strategy": "priority"},
    "limits": {"max_parallel": 3, "max_attempts": 4, "max_identical_errors": 3, "task_timeout_m": 30,
               "max_budget_usd": 10.0, "max_run_m": 0, "max_echo": 2},
    "critic": {"mode": "final", "rounds": 2},
    "verify": {"runner": "host", "image": "", "timeout_s": 300, "commands": [], "setup": []},
    "context": {"repo_map_chars": 6000, "log_lines": 60, "log_chars": 4000,
                "fresh_above": 0,  # Tokens. A correction starts a new conversation when the old one is longer. 0: never.
                "skills": False},  # Whether Claude may use the skills installed on the computer and in the project.
    "view": {"window": True},  # One window per job, with a pane for each agent.
    "github": {"enabled": False, "poll_s": 45, "device": ""},
    "pricing": {},
}


def merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def read(path: Path) -> dict:
    try:
        return tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path} no es un TOML válido: {exc}") from exc


def load(root: Path | None = None) -> dict:
    config = merge(DEFAULTS, read(paths.user_config()))
    if root is not None:
        project = read(paths.project_config(root))
        # A cloned repo must not be able to run a program of its choice as one of your accounts.
        project.pop("accounts", None)
        if project.get("permissions") == "bypass":
            project.pop("permissions")
        config = merge(config, project)
    problems = validate(config)
    if problems:
        raise ValueError("Configuración no válida:\n- " + "\n- ".join(problems))
    return config


class Watch:
    """Keeps a loaded configuration up to date in place, so that whoever holds it sees what `flk config` changes."""

    def __init__(self, config: dict, root: Path | None):
        self.config, self.root = config, root
        self.stamp = self._now()

    def _now(self) -> tuple:
        files = [paths.user_config(), *([paths.project_config(self.root)] if self.root else [])]
        return tuple(f.stat().st_mtime_ns if f.is_file() else 0 for f in files)

    def refresh(self) -> bool:
        """True if something changed. A file that is half written or wrong is left for the next time."""
        if (now := self._now()) == self.stamp:
            return False
        try:
            fresh = load(self.root)
        except (ValueError, OSError):
            return False
        self.stamp = now
        self.config.clear()
        self.config.update(fresh)
        return True


def is_rounds(value) -> bool:
    return type(value) is int and 1 <= value <= 10


def validate(config: dict) -> list[str]:
    out = [f"{name} debe ser una sección: [{name}]" for name, default in DEFAULTS.items()
           if isinstance(default, dict) and not isinstance(config[name], dict)]
    if out:
        return out
    for name in ("quota", "limits"):
        out += [f"{name}.{key} debe ser un número" for key, default in DEFAULTS[name].items()
                if type(default) in (int, float) and type(config[name][key]) not in (int, float)]
    if config["autonomy"].get("size") not in ("auto", "full"):
        out.append("autonomy.size debe ser auto o full")
    if config["autonomy"].get("level") not in LEVELS:
        out.append(f"autonomy.level debe ser uno de {', '.join(LEVELS)}")
    if config["permissions"] not in PERMISSIONS:
        out.append(f"permissions debe ser uno de {', '.join(PERMISSIONS)}")
    if config["critic"].get("mode") not in ("off", "final", "task"):
        out.append("critic.mode debe ser off, final o task")
    if not is_rounds(config["critic"].get("rounds")):
        out.append("critic.rounds debe ser un número entero del 1 al 10")
    if not isinstance(config["view"].get("window"), bool):
        out.append("view.window debe ser true o false")
    if not isinstance(config["context"].get("skills"), bool):
        out.append("context.skills debe ser true o false")
    if config["quota"].get("strategy") not in ("priority", "balance"):
        out.append("quota.strategy debe ser priority o balance")
    if config["verify"].get("runner") not in ("host", "docker"):
        out.append("verify.runner debe ser host o docker")
    for name in ("commands", "setup"):
        value = config["verify"].get(name)
        if not isinstance(value, list) or not all(
                isinstance(c, list) and c and all(isinstance(a, str) for a in c) for c in value):
            out.append(f'verify.{name} debe ser una lista de comandos, p. ej. [["npm", "test"]]')
    for name, account in config["accounts"].items():
        if not isinstance(account, dict) or not account.get("tool"):
            out.append(f"accounts.{name} necesita 'tool'")
        elif account.get("quota", "auto") not in ("auto", "manual", "hybrid"):
            out.append(f"accounts.{name}.quota debe ser auto, manual o hybrid")
        elif not 1 <= account.get("use_up_to", 100) <= 100:
            out.append(f"accounts.{name}.use_up_to debe estar entre 1 y 100")
    if not isinstance(config["roles"], list):
        out.append('roles es una lista de nombres, p. ej. ["qa", "security"]. El modelo se elige en [work]')
    for kind, prefs in config["work"].items():
        if kind not in WORK:
            out.append(f"work.{kind} no existe. Usa: {', '.join(WORK)}")
            continue
        if not isinstance(prefs, dict):
            out.append(f"work.{kind} debe ser una sección: [work.{kind}]")
            continue
        for key, value in prefs.items():
            if key == "only":
                continue
            if key not in DIFFICULTY or not isinstance(value, list):
                out.append(f"work.{kind}.{key} no es válido: usa normal, advanced (listas) u only")
                continue
            for route in value:
                account = str(route).partition("/")[0].partition("@")[0]
                if account not in config["accounts"]:
                    out.append(f"work.{kind}.{key} usa la cuenta '{account}', que no existe")
    return out


# ------------------------------------------------------------------ writing
_BARE = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(name: str) -> str:
    return name if _BARE.match(name) else json.dumps(name, ensure_ascii=False)


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_value(i) for i in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_value(i)}" for k, i in v.items()) + " }"
    raise TypeError(f"No se puede escribir {type(v).__name__} en TOML")


def dumps(data: dict, prefix: str = "") -> str:
    lines, tables = [], []
    for key, value in data.items():
        if value is None:
            continue
        name = f"{prefix}.{_key(key)}" if prefix else _key(key)
        if isinstance(value, dict) and key != "env":
            tables.append(f"\n[{name}]\n{dumps(value, name)}" if any(
                not isinstance(v, dict) for v in value.values()) or not value else dumps(value, name))
        elif isinstance(value, list) and value and all(isinstance(i, dict) for i in value):
            tables += [f"\n[[{name}]]\n{dumps(i, name)}" for i in value]
        else:
            lines.append(f"{_key(key)} = {_value(value)}")
    return "\n".join([*lines, *(t.rstrip("\n") for t in tables)]) + "\n"


def save(path: Path, data: dict, header: str = "") -> None:
    text = dumps(data)
    if tomllib.loads(text) != json.loads(json.dumps(data)):
        raise ValueError("La configuración no se puede guardar sin pérdidas")
    io.atomic_write_text(Path(path).resolve(), (f"# {header}\n" if header else "") + text.lstrip("\n"))


def update(path: Path, changes: dict, header: str = "") -> dict:
    data = merge(read(path), changes)
    save(path, data, header)
    return data
