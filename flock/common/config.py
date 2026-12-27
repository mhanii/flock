"""Settings: defaults, then ~/.flock/config.toml, then the project's flock.toml. Later ones win."""
from __future__ import annotations

import copy
<<<<<<< HEAD
import itertools
=======
import difflib
import json
import math
>>>>>>> d8215db (wip: ajustes, sin revisar)
from pathlib import Path, PureWindowsPath
import re
import shutil
import sys
import tomllib

from flock.common import git, io, paths
from flock.common.toml_edit import dumps, edit, same

HEADER = "Configuración de Flock. Cámbiala con: flk config"
LEVELS = ("L0", "L1", "L2", "L3")
PERMISSIONS = ("sandbox", "auto", "bypass")

OWN_WORK = {"plan": "Planificar", "review": "Revisar"}  # What Flock itself asks for. No task is of these kinds.
PROFILE_MAY = ("kinds", "instructions", "roles", "packs", "autonomy", "limits", "critic", "verify", "context")
DIFFICULTY = ("normal", "advanced")
ACCOUNT = ("tool", "enabled", "command", "env", "use_up_to", "max_parallel", "quota", "billing", "windows")
PRICES = ("input_per_1m", "cached_per_1m", "output_per_1m")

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

# From, to, and whether it has to be a whole number.
_NUMBERS = {
    "quota.reserve_pct": (0, 99, False), "quota.warn_pct": (0, 1000, False), "quota.refresh_s": (1, 1_000_000, False),
    "limits.max_parallel": (1, 1000, True), "limits.max_attempts": (1, 1000, True), "limits.max_identical_errors": (1, 1000, True),
    "limits.task_timeout_m": (0.01, 100_000, False), "limits.max_budget_usd": (0, 1_000_000, False), "limits.max_run_m": (0, 1_000_000, False),
    "limits.max_echo": (0, 1000, True), "verify.timeout_s": (0.1, 1_000_000, False),
    "context.repo_map_chars": (0, 10_000_000, True), "context.log_lines": (1, 1_000_000, True), "context.log_chars": (1, 10_000_000, True),
    "context.fresh_above": (0, 1_000_000_000, True), "github.poll_s": (0, 1_000_000, False),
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
    path = Path(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        why = "es una carpeta, y debe ser un archivo de texto" if path.is_dir() else exc.strerror or type(exc).__name__
        raise ValueError(f"No puedo leer {path}: {why}") from exc
    try:
        return tomllib.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path} no es texto UTF-8 (línea {raw.count(b'\n', 0, exc.start) + 1}). Ábrelo en tu editor y guárdalo con la codificación UTF-8") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path} no es un TOML válido{_explain(str(exc))}") from exc


def _explain(error: str) -> str:
    """The parser speaks English. It never quotes the line, which could have a key in it."""
    text, _, place = error.partition(" (at ")
    at = re.match(r"line (\d+), column (\d+)", place)
    if "twice" in text or "overwrite" in text or "mutate" in text:
        advice = "Eso ya está escrito antes: cada [sección] y cada nombre van una sola vez, así que júntalos"
    elif "'\\'" in text or "hex value" in text:
        advice = 'En una ruta de Windows usa / en vez de \\, o comillas simples: \'C:\\Users\\ana\''
    else:
        advice = 'Se escribe nombre = valor: los textos entre comillas rectas ("auto"), y los números, true y false sin ellas'
    return f", {f'línea {at[1]}, columna {at[2]}' if at else 'al final del archivo: falta cerrar algo'}. {advice} ({text})"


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
        raise ValueError(f"profile: '{name}' no existe. Hay: {', '.join(dict.fromkeys(['software', *files]))}")
    folder, data = (files[name].parent, read(files[name])) if name in files else (paths.DATA, {})
    data = {k: v for k, v in data.items() if k not in ("title", "description")}
    if extra := sorted(set(data) - set(PROFILE_MAY)):
        raise ValueError(f"El perfil '{name}' no puede cambiar: {', '.join(extra)}. Quítalo de {files[name]}")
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
            except OSError as exc:
                raise ValueError(f"instructions.{name}: no puedo leer {file}: {exc.strerror}") from exc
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
    user, project = read(paths.user_config()), {}
    if root is not None:
        project = read(paths.project_config(root))
        # A cloned repo must not be able to run a program of its choice as one of your accounts.
        project.pop("accounts", None)
        if project.get("permissions") == "bypass":
            project.pop("permissions")
    try:
        config = compose(user, project, root)
    except ValueError as exc:
        file = _source(str(exc), _layers(root, user, project)[:2])
        raise ValueError(f"{exc}" + (f". Lo pide {file}" if file else "")) from exc
    if problems := validate(config):
        layers, found = _layers(root, user, project), {}
        for problem in problems:
            found.setdefault(_source(problem, layers), []).append(problem)
        raise ValueError("\n".join(f"Configuración no válida{f' en {file}' if file else ''}:\n- " + "\n- ".join(some) for file, some in found.items()))
    return config


def _layers(root: Path | None, user: dict, project: dict) -> list[tuple[Path, dict]]:
    """The files in use. The one of the profile goes last."""
    files = [(paths.project_config(root), project)] if root is not None else []
    files.append((paths.user_config(), user))
    name, known = project.get("profile") or user.get("profile"), _profile_files()
    if isinstance(name, str) and name in known:
        try:
            files.append((known[name], read(known[name])))
        except ValueError:
            pass  # Whoever loads it says so.
    if project.get("profile"):
        files[1:] = reversed(files[1:])  # It is above what the user has.
    return files


def _source(problem: str, layers: list[tuple[Path, dict]]) -> Path | None:
    """The file with the setting that a problem starts with."""
    words = re.match(r"[\w-]*(\.[\w-]+)*", problem)[0].split(".")
    for size in range(len(words), 0, -1):
        for file, node in layers:
            for word in words[:size]:
                node = node.get(word) if isinstance(node, dict) else None
            if node is not None:
                return file
    return None


def notices(root: Path | None = None) -> list[str]:
    """What is written in the files in use and does nothing. Not an error: it can be of another version of Flock."""
    user, project = read(paths.user_config()), read(paths.project_config(root)) if root is not None else {}
    out = []
    for file, data in _layers(root, user, project):
        found = _unknown(data) if not file.name == "profile.toml" else _unknown({k: v for k, v in data.items() if k not in ("title", "description")})
        if root is not None and file == paths.project_config(root):
            if "accounts" in data:
                found.append("accounts solo cuenta en tu config.toml: un proyecto no puede traer cuentas")
            if data.get("permissions") == "bypass":
                found.append('permissions = "bypass" solo cuenta en tu config.toml')
        out += [f"{file}: {text}" for text in found]
    return out


def _unknown(data: dict) -> list[str]:
    out = []
    for name, value in data.items():
        if name not in DEFAULTS:
            out.append(f"{f'[{name}]' if isinstance(value, dict) else name} no existe{_meant(name, '')}")
        elif name in ("accounts", "pricing") and isinstance(value, dict):
            known = ACCOUNT if name == "accounts" else PRICES
            out += [f"{name}.{one}.{key} no existe{_near(key, known)}" for one, table in value.items() if isinstance(table, dict)
                    for key in table if key not in known]
        elif name not in ("kinds", "instructions", "work", "packs") and isinstance(value, dict) and isinstance(DEFAULTS[name], dict):
            out += [f"{name}.{key} no existe{_meant(key, name)}" for key in value if key not in DEFAULTS[name]]
    return out


def _near(key: str, known) -> str:
    near = difflib.get_close_matches(key.lower(), known, 1)
    return f". ¿Querías decir {near[0]}?" if near else ""


def _meant(key: str, section: str) -> str:
    """Where it goes, if it is in the wrong place, or the name that looks most like it."""
    if section and key in DEFAULTS:
        return f" dentro de [{section}]: " + (f"es una sección propia, [{key}]" if isinstance(DEFAULTS[key], dict) else "va al principio del archivo, antes de la primera [sección]")
    if homes := [f"[{name}]" for name, table in DEFAULTS.items() if isinstance(table, dict) and name not in ("kinds", "instructions") and key in table]:
        return f" aquí: va en {' o '.join(homes)}"
    return _near(key, DEFAULTS[section] if section else DEFAULTS)


class Watch:
    """Keeps a loaded configuration up to date in place, so that whoever holds it sees what `flk config` changes."""

    def __init__(self, config: dict, root: Path | None):
        self.config, self.root = config, root
        self.stamp = self._now()
        self.problem, self._failed = "", None  # Why what is written now is not in use. Only once it is no longer being written.

    def _now(self) -> tuple:
        files = [paths.user_config(), *([paths.project_config(self.root)] if self.root else []),
                 *sorted((paths.user_home() / "profiles").glob("*/profile.toml"))]
        return tuple(f.stat().st_mtime_ns if f.is_file() else 0 for f in files)

    def refresh(self) -> bool:
        """True if something changed. A file that is half written or wrong is left for the next time."""
        if (now := self._now()) == self.stamp:
            self.problem = ""
            return False
        try:
            fresh = load(self.root)
        except (ValueError, OSError) as exc:
            if now == self._failed:
                self.problem = str(exc)
            self._failed = now
            return False
        self.stamp, self.problem = now, ""
        self.config.clear()
        self.config.update(fresh)
        return True


def is_rounds(value) -> bool:
    return type(value) is int and 1 <= value <= 10


def _is_number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _validate_accounts(accounts) -> list[str]:
    if not isinstance(accounts, dict):
        return ["accounts es una tabla: escribe [accounts.nombre]"]
    out = []
    for name, account in accounts.items():
        if not isinstance(account, dict) or not isinstance(account.get("tool"), str) or not account["tool"]:
            out.append(f"accounts.{name} necesita 'tool'" + (", el nombre de la herramienta entre comillas" if isinstance(account, dict) and "tool" in account else ""))
            continue
        if not re.fullmatch(r"[^/@\s]+", name):
            out.append(f"accounts.{name}: el nombre no puede tener espacios, / ni @, porque un modelo se escribe cuenta/modelo@esfuerzo")
        if account.get("quota", "auto") not in ("auto", "manual", "hybrid"):
            out.append(f"accounts.{name}.quota debe ser auto, manual o hybrid")
        if account.get("billing", "subscription") not in ("subscription", "api"):
            out.append(f"accounts.{name}.billing debe ser subscription o api")
        if not _is_number(value := account.get("use_up_to", 100)) or not 1 <= value <= 100:
            out.append(f"accounts.{name}.use_up_to debe estar entre 1 y 100")
        if type(value := account.get("max_parallel", 2)) is not int or value < 1:
            out.append(f"accounts.{name}.max_parallel debe ser un número entero, 1 o más. Para no usar la cuenta: enabled = false")
        if not isinstance(account.get("enabled", True), bool):
            out.append(f"accounts.{name}.enabled debe ser true o false, sin comillas")
        if not isinstance(account.get("command", ""), str):
            out.append(f"accounts.{name}.command debe ser un texto: la ruta del programa")
        if not isinstance(env := account.get("env", {}), dict) or any(isinstance(v, (dict, list)) for v in env.values()):
            out.append(f'accounts.{name}.env es una tabla de textos, p. ej. {{ CODEX_HOME = "~/.codex-1" }}')
        if not isinstance(windows := account.get("windows", []), list) or not all(isinstance(w, dict) and all(
                _is_number(w.get(k, 0)) and w.get(k, 0) >= 0 for k in ("used_pct", "hours", "limit_tokens")) for w in windows):
            out.append(f"accounts.{name}.windows no vale. Escríbelo con: flk quota set {name} --window semana --used 40 --resets 3d")
    return out


def check_accounts(data: dict) -> None:
    """For the orders that change the accounts, which must work although something else is wrong."""
    if problems := _validate_accounts(data.get("accounts", {})):
        raise ValueError(f"Configuración no válida en {paths.user_config()}:\n- " + "\n- ".join(problems))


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


def validate(config: dict) -> list[str]:
    out = _validate_kinds(config["kinds"])
    out += [f"{name} es una tabla: escribe [{name}]" for name, default in DEFAULTS.items()
            if name != "kinds" and isinstance(default, dict) and not isinstance(config[name], dict)]
    if out:
        return out  # The rest speaks of them.
<<<<<<< HEAD
    out = [f"{name}.{key} debe ser un número" for name in ("quota", "limits") for key, default in DEFAULTS[name].items()
           if type(default) in (int, float) and type(config[name][key]) not in (int, float)]
    if out:
        return out
=======
    if wrong := [name for name, usual in DEFAULTS.items() if isinstance(usual, dict) and not isinstance(config[name], dict)]:
        return [f"{name} es una tabla: escribe [{name}]" for name in wrong]
    if not isinstance(config["profile"], str):
        out.append("profile debe ser el nombre de un perfil, entre comillas")
    for name, (least, most, whole) in _NUMBERS.items():
        section, _, key = name.partition(".")
        if not _is_number(value := config[section].get(key)) or not least <= value <= most or whole and value != int(value):
            out.append(f"{name} debe ser un número{' entero' if whole else ''} de {least} a {most}, sin comillas")
>>>>>>> d8215db (wip: ajustes, sin revisar)
    if not isinstance(config["instructions"], dict) or set(config["instructions"]) != set(DEFAULTS["instructions"]) or not all(
            isinstance(v, str) for v in config["instructions"].values()):
        out.append("instructions solo tiene worker, planner y reviewer, cada una con la ruta de un archivo")
    for name, least, most in (("max_tasks", 1, 50), ("max_replans", 0, 50), ("max_diff_chars", 1000, 2_000_000)):
        if type(value := config["limits"].get(name)) is not int or not least <= value <= most:
            out.append(f"limits.{name} debe ser un número entero de {least} a {most}")
    if not _is_number(value := config["limits"].get("max_file_mb")) or not 0 < value <= 100:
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
<<<<<<< HEAD
    if not isinstance(config["context"].get("learn"), bool):
        out.append("context.learn debe ser true o false")
=======
    if not isinstance(config["github"].get("enabled"), bool):
        out.append("github.enabled debe ser true o false, sin comillas")
    for section, key in (("github", "device"), ("verify", "image")):
        if not isinstance(config[section].get(key), str):
            out.append(f"{section}.{key} debe ser un texto entre comillas")
    out += [f'packs.{name} debe ser el nombre de una variante, p. ej. "full", u "off"' for name, variant in config["packs"].items() if not isinstance(variant, (str, bool))]
    out += [f"pricing.{name} debe ser una tabla con {', '.join(PRICES)}, en USD y de 0 en adelante" for name, rates in config["pricing"].items()
            if not isinstance(rates, dict) or not all(_is_number(rates.get(k, 0)) and rates.get(k, 0) >= 0 for k in PRICES)]
>>>>>>> d8215db (wip: ajustes, sin revisar)
    if config["quota"].get("strategy") not in ("priority", "balance"):
        out.append("quota.strategy debe ser priority o balance")
    if config["verify"].get("runner") not in ("host", "docker"):
        out.append("verify.runner debe ser host o docker")
    for name in ("commands", "setup"):
        value = config["verify"].get(name)
        if not isinstance(value, list) or not all(
                isinstance(c, list) and c and all(isinstance(a, str) for a in c) for c in value):
            out.append(f'verify.{name} debe ser una lista de comandos, p. ej. [["npm", "test"]]')
    out += _validate_accounts(config["accounts"])
    if not isinstance(config["roles"], list) or not all(isinstance(r, str) for r in config["roles"]):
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
                    out.append(f"work.{kind}.only debe ser true o false, sin comillas")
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
def save(path: Path, data: dict, header: str = "") -> None:
    """What a person wrote in the file stays as it is, except for what changes. `header` is only for a new file."""
    path = Path(path).resolve()
    old = path.read_bytes().decode("utf-8") if path.is_file() else ""  # read_text would change the ends of line.
    mark = "\ufeff" if old.startswith("\ufeff") else ""
    if old.removeprefix(mark).strip():
        if (text := edit(old.removeprefix(mark), data)) is not None:
            io.atomic_write_text(path, mark + text)
            return
    text = dumps(data).lstrip("\n")
    if not same(tomllib.loads(text), data):
        raise ValueError("La configuración no se puede guardar sin pérdidas")
    if old.strip():
        copies = (path.with_name(f"{path.name}.bak{n or ''}") for n in itertools.count())
        shutil.copy2(path, backup := next(c for c in copies if not c.exists()))
        print(f"No se han podido conservar los comentarios de {path}. Como estaba antes: {backup}", file=sys.stderr)
    io.atomic_write_text(path, (f"# {header}\n" if header else "") + text)


def update(path: Path, changes: dict, header: str = "") -> dict:
    data = merge(read(path), changes)
    save(path, data, header)
    return data
