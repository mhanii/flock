"""Settings: defaults, then ~/.flock/config.toml, then the project's flock.toml. Later ones win."""
from __future__ import annotations

import copy
from datetime import date, time as dt_time
import json
from pathlib import Path, PureWindowsPath
import re
import tomllib

from flock.common import git, io, paths

HEADER = "Configuración de Flock. Cámbiala con: flk config"
LEVELS = ("L0", "L1", "L2", "L3")
PERMISSIONS = ("sandbox", "auto", "bypass")

OWN_WORK = {"plan": "Planificar", "review": "Revisar"}  # What Flock itself asks for. No task is of these kinds.
PROFILE_MAY = ("kinds", "instructions", "roles", "packs", "autonomy", "limits", "critic", "verify", "context")
DIFFICULTY = ("normal", "advanced")
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")

DEFAULTS: dict = {
    "profile": "software",  # A folder of profiles/ with settings for one kind of team.
    # What a piece of work is about. The person decides who does each one; the planner only says which is which. false removes one.
    "kinds": {"general": "General", "frontend": "Frontend", "backend": "Backend", "data": "Datos", "tests": "Pruebas", "docs": "Documentación"},
    "instructions": {"worker": "", "planner": "", "reviewer": ""},  # Files with the way of working. Empty: Flock's own.
    "autonomy": {"level": "L1", "size": "auto"},  # size: "auto" measures each request; "full" always gives it the whole process.
    "permissions": "auto",
    "accounts": {},
    "work": {},
    "roles": ["architect", "backend", "frontend", "qa", "research", "security"],
    "packs": {},
    "quota": {"reserve_pct": 10, "warn_pct": 90, "refresh_s": 300, "strategy": "priority"},
    "limits": {"max_parallel": 3, "max_attempts": 4, "max_identical_errors": 3, "task_timeout_m": 30,
               "max_budget_usd": 10.0, "max_run_m": 0, "max_echo": 2, "max_replans": 3,
               "max_tasks": 8, "max_file_mb": 5, "max_diff_chars": 60_000},  # Of a plan, of a file in Git and of what a reviewer reads.
    "critic": {"mode": "final", "rounds": 2},
    "verify": {"runner": "host", "image": "", "timeout_s": 300, "commands": [], "setup": []},
    "context": {"repo_map_chars": 6000, "log_lines": 60, "log_chars": 4000,
                "fresh_above": 0,  # Tokens. A correction starts a new conversation when the old one is longer. 0: never.
                "learn": True,  # Whether to propose rules from what the person corrected, when a job closes.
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


def kinds(config: dict) -> dict[str, str]:
    """The kinds of task there are, with the name that a person reads."""
    return {name: title for name, title in config["kinds"].items() if title}


def work(config: dict) -> dict[str, str]:
    """Everything that can have its own order of models."""
    return {**kinds(config), **OWN_WORK}


def kind_title(config: dict, kind: str) -> str:
    """Also of a kind that an old task has and the settings no longer do."""
    return work(config).get(kind) or DEFAULTS["kinds"].get(kind) or kind.capitalize()


def profiles() -> dict[str, tuple[Path, dict]]:
    """The ones that come with Flock and the person's own. A project can name one, but not bring it: it has its flock.toml."""
    found = {"software": (paths.DATA, {"title": "Software", "description": "Construir programas. Es lo que Flock hace si no eliges nada."})}
    for name, file in _profile_files().items():
        try:
            found[name] = (file.parent, read(file))
        except ValueError as exc:  # A broken one that nobody uses must not stop the rest.
            found[name] = (file.parent, {"description": str(exc)})
    return found


def _profile_files() -> dict[str, Path]:
    return {f.parent.name: f for d in paths.profiles_dirs() for f in sorted(d.glob("*/profile.toml"))}


def profile_kinds() -> set[str]:
    """The kinds of every profile, also of those not in use: a preference for one of them is kept for when it is."""
    return {k for _, data in profiles().values() if isinstance(data.get("kinds"), dict) for k in data["kinds"]}


def _profile(name) -> dict:
    files = _profile_files()
    if not isinstance(name, str) or name not in {"software", *files}:
        raise ValueError(f"El perfil '{name}' no existe. Hay: {', '.join(dict.fromkeys(['software', *files]))}")
    folder, data = (files[name].parent, read(files[name])) if name in files else (paths.DATA, {})
    data = {k: v for k, v in data.items() if k not in ("title", "description")}
    if extra := sorted(set(data) - set(PROFILE_MAY)):
        raise ValueError(f"El perfil '{name}' no puede cambiar: {', '.join(extra)}")
    return _anchored(data, folder)


def _anchored(data: dict, base: Path, *, inside: bool = False) -> dict:
    """Paths of instructions count from the file that names them. `inside`: they cannot leave that folder,
    because a cloned repo must not be able to put a private file of yours in a prompt."""
    files = data.get("instructions")
    if not isinstance(files, dict):
        return data
    out, base = {}, Path(base).resolve()
    for name, value in files.items():
        if value and isinstance(value, str):
            # Refused by its text: on Windows, only looking at \\server\file already sends your credentials there.
            if inside and (value.startswith("~") or Path(value).is_absolute() or PureWindowsPath(value).anchor):
                raise ValueError(f"instructions.{name}: {value} está fuera del proyecto")
            try:
                file = (base / Path(value).expanduser()).resolve()
            except RuntimeError as exc:  # The folder of a user that does not exist, or a link to itself.
                raise ValueError(f"instructions.{name}: no existe {value}") from exc
            if inside and not file.is_relative_to(base):
                raise ValueError(f"instructions.{name}: {value} está fuera del proyecto")
            if not file.is_file():
                raise ValueError(f"instructions.{name}: no existe {file}")
            if inside and _private(base, file):
                raise ValueError(f"instructions.{name}: {value} es privado de este equipo: está en .git o Git lo ignora")
            try:
                file.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError(f"instructions.{name}: {file} no es texto UTF-8") from exc
            value = str(file)
        out[name] = value
    return {**data, "instructions": out}


def _private(root: Path, file: Path) -> bool:
    """In the project's folder, but not part of what is shared: .git/config or an ignored .env can have credentials."""
    inner = file.relative_to(root)
    return inner.parts[0].lower() == ".git" or git.ok(root, "check-ignore", "-q", "--", inner.as_posix())


def compose(user: dict, project: dict | None = None, root: Path | None = None) -> dict:
    """Defaults, profile, user and project. A profile counts from where it is named: that of a project is above what the user has for everything."""
    user = _anchored(user, paths.user_home())
    project = _anchored(project or {}, root, inside=True) if root is not None else {}
    if project.get("profile"):
        layers = [user, _profile(project["profile"]), project]
    else:
        layers = [_profile(user.get("profile") or DEFAULTS["profile"]), user, project]
    config = DEFAULTS
    for layer in layers:
        config = merge(config, layer)
    return config


def load(root: Path | None = None) -> dict:
    project = {}
    if root is not None:
        project = read(paths.project_config(root))
        # A cloned repo must not be able to run a program of its choice as one of your accounts.
        project.pop("accounts", None)
        if project.get("permissions") == "bypass":
            project.pop("permissions")
    config = compose(read(paths.user_config()), project, root)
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
        files = [paths.user_config(), *([paths.project_config(self.root)] if self.root else []),
                 *sorted((paths.user_home() / "profiles").glob("*/profile.toml"))]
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
        self.config.update(fresh)  # Never empty: the agents that are working read it meanwhile.
        for gone in set(self.config) - set(fresh):
            del self.config[gone]
        return True


def is_rounds(value) -> bool:
    return type(value) is int and 1 <= value <= 10


def _validate_kinds(found) -> list[str]:
    if not isinstance(found, dict):
        return ['kinds es una tabla, p. ej. traducir = "Traducir"']
    out = []
    for name, title in found.items():
        if name in OWN_WORK or not re.fullmatch(r"[a-z][a-z0-9_-]{0,30}", name):
            out.append(f"kinds.{name} no vale: usa minúsculas sin acentos, números y guiones, y ni plan ni review")
        elif title is not False and not (isinstance(title, str) and title.strip() and title.isprintable() and len(title) <= 40):
            out.append(f"kinds.{name} debe ser un nombre corto, o false para quitarlo")
    if not found.get("general"):
        out.append("kinds.general no se puede quitar: es el de todo lo que no encaja en otro")
    return out


def _is_number(value, least: float, most: float = float("inf")) -> bool:
    return type(value) in (int, float) and least <= value <= most


def _account_problems(account: dict) -> list[str]:
    out = []
    if not _is_number(account.get("use_up_to", 100), 1, 100):
        out.append("use_up_to debe ser un número entre 1 y 100")
    if not _is_number(account.get("max_parallel", 2), 1, 1000):
        out.append("max_parallel debe ser un número, 1 o más")
    if not isinstance(account.get("enabled", True), bool):
        out.append("enabled debe ser true o false")
    windows = account.get("windows", [])
    if not isinstance(windows, list) or not all(isinstance(w, dict) for w in windows):
        return [*out, "windows es una lista de límites. Escríbelos con: flk quota set"]
    for w in windows:
        out += [f"windows: {key} debe ser un número, 0 o más" for key in ("used_pct", "hours", "limit_tokens") if not _is_number(w.get(key) or 0, 0)]
        out += [f"windows: {key} debe ser una fecha, p. ej. 2026-12-31T09:00:00" for key in ("resets_at", "set_at") if w.get(key) and not io.parse_iso(w[key])]
    return out


def validate(config: dict) -> list[str]:
    out = _validate_kinds(config["kinds"])
    out += [f"{name} es una tabla: escribe [{name}]" for name, default in DEFAULTS.items()
            if name != "kinds" and isinstance(default, dict) and not isinstance(config[name], dict)]
    if out:
        return out  # The rest speaks of them.
    out = [f"{name}.{key} debe ser un número" for name in ("quota", "limits") for key, default in DEFAULTS[name].items()
           if type(default) in (int, float) and type(config[name][key]) not in (int, float)]
    if out:
        return out
    if not isinstance(config["instructions"], dict) or set(config["instructions"]) != set(DEFAULTS["instructions"]) or not all(
            isinstance(v, str) for v in config["instructions"].values()):
        out.append("instructions solo tiene worker, planner y reviewer, cada una con la ruta de un archivo")
    for name, least, most in (("max_tasks", 1, 50), ("max_replans", 0, 50), ("max_diff_chars", 1000, 2_000_000)):
        if type(value := config["limits"].get(name)) is not int or not least <= value <= most:
            out.append(f"limits.{name} debe ser un número entero de {least} a {most}")
    if type(value := config["limits"].get("max_file_mb")) not in (int, float) or not 0 < value <= 100:
        out.append("limits.max_file_mb debe ser un número mayor que 0 y hasta 100")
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
    if not isinstance(config["context"].get("learn"), bool):
        out.append("context.learn debe ser true o false")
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
        else:
            out += [f"accounts.{name}.{problem}" for problem in _account_problems(account)]
    for name, rate in config["pricing"].items():
        if not isinstance(rate, dict):
            out.append(f'pricing.{name} debe ser una sección: [pricing."{name}"]')
            continue
        out += [f"pricing.{name}.{key} debe ser un número, en dólares por millón de tokens"
                for key in ("input_per_1m", "cached_per_1m", "output_per_1m") if key in rate and not _is_number(rate[key], 0)]
    if not isinstance(config["roles"], list):
        out.append('roles es una lista de nombres, p. ej. ["qa", "security"]. El modelo se elige en [work]')
    for kind, prefs in config["work"].items():
        if kind not in config["kinds"] and kind not in OWN_WORK and kind not in profile_kinds():
            out.append(f"work.{kind} no existe. Usa: {', '.join(work(config))}. Si es de un solo proyecto, añade {kind} = false a [kinds]")
            continue
        if not isinstance(prefs, dict):
            out.append(f"work.{kind} debe ser una sección: [work.{kind}]")
            continue
        for key, value in prefs.items():
            if key == "only":
                if not isinstance(value, bool):
                    out.append(f"work.{kind}.only debe ser true o false")
                continue
            if key not in DIFFICULTY or not isinstance(value, list):
                out.append(f"work.{kind}.{key} no es válido: usa normal, advanced (listas) u only")
                continue
            for route in value:
                account, _, effort = str(route).partition("/")[0].partition("@")
                if account not in config["accounts"]:
                    out.append(f"work.{kind}.{key} usa la cuenta '{account}', que no existe")
                elif effort and effort not in EFFORTS:
                    out.append(f"work.{kind}.{key}: no entiendo '{route}'. El esfuerzo es uno de {', '.join(EFFORTS)}")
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
    if isinstance(v, (date, dt_time)):  # Written by hand, without quotes.
        return v.isoformat()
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
    if json.dumps(tomllib.loads(text), default=str, sort_keys=True) != json.dumps(data, default=str, sort_keys=True):
        raise ValueError("La configuración no se puede guardar sin pérdidas")
    io.atomic_write_text(Path(path).resolve(), (f"# {header}\n" if header else "") + text.lstrip("\n"))


def update(path: Path, changes: dict, header: str = "") -> dict:
    data = merge(read(path), changes)
    save(path, data, header)
    return data
