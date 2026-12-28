"""Check a plan with code, and repair what does not need another model call."""
from __future__ import annotations

from pathlib import Path
import re

from flock.common import config as cfg, io, paths, schema
from flock.control import mail
from flock.verify import commands, scope


# What a model may leave out without changing what would be done. The rest decides the work, so it is asked for again.
SPARE = {"difficulty": "normal", "role": None, "packs": [], "preview": None}
_CODE = re.compile(r"(?![/-])[\w./-]+\.(?:py|jsx?|tsx?|[mc]js|sh|ps1|rb|php|go|rs|java|kt|cs|sql|html|css)")


def safe_key(text: str) -> str:
    key = io.slugify(text)
    return f"{key}-task" if key in mail.RESERVED else key


def _cycle(tasks: list[dict]) -> bool:
    left = {t["key"]: set(t["depends_on"]) for t in tasks}
    while left:
        free = [k for k, deps in left.items() if not deps & left.keys()]
        if not free:
            return True
        for key in free:
            del left[key]
    return False


def ancestors(tasks: list[dict], key: str) -> set[str]:
    by_key, seen, stack = {t["key"]: t for t in tasks}, set(), [key]
    while stack:
        for dep in by_key[stack.pop()]["depends_on"]:
            if dep in by_key and dep not in seen:
                seen.add(dep)
                stack.append(dep)
    return seen


def form(config: dict, root: Path, most: int = 0) -> str:
    """The schema of a plan in this project, with room for `most` tasks if they are more than usual."""
    return schema.adapted("plan", paths.state_dir(root) / "schemas", list(cfg.kinds(config)), max(most, config["limits"]["max_tasks"]))


def _own_keys(plan: dict, form: str) -> dict:
    """Without what the schema does not know, and with what can be left out: neither is worth another model call."""
    spec = schema.load(form)["properties"]
    known = spec["tasks"]["items"]["properties"]
    tasks = plan.get("tasks")
    if isinstance(tasks, list):
        tasks = [{**SPARE, **{k: v for k, v in t.items() if k in known}} if isinstance(t, dict) else t for t in tasks]
    return {"interfaces": [], "questions": [], **{k: v for k, v in plan.items() if k in spec}, "tasks": tasks}


def _keys(plan: dict) -> dict[str, str]:
    """{key of the plan: key it will have}. Two that only look the same once shortened stay apart."""
    out: dict[str, str] = {}
    for raw in (t["key"] for t in plan["tasks"]):
        name = safe_key(raw)
        out[raw] = next(k for n in range(1, 1000) if (k := name if n == 1 else f"{name[:28].rstrip('-')}-{n}") not in out.values())
    return out


def _new_files(verify: list[list[str]], tree: Path) -> list[str]:
    """The files that the commands name and that are not there yet."""
    out = []
    for argv in verify:
        words = [w for before, w in zip(["", *argv], argv) if before != "-m"]
        if "unittest" in argv:
            words += [w.replace(".", "/") + ".py" for w in words if re.fullmatch(r"\w+(\.\w+)+", w) and not _CODE.fullmatch(w)]
        out += [name for w in words if _CODE.fullmatch(name := scope.normalize(w.split("::")[0])) and ".." not in name and not (tree / name).exists()]
    return list(dict.fromkeys(out))


def _preview(preview: dict | None) -> tuple[dict | None, str]:
    """(one that can be started, what is wrong with it)."""
    if not preview or not any(a.strip() for a in preview["command"]):
        return None, ""
    port = "49151"  # Braces look like a shell.
    try:
        argv = [a.replace(port, "{port}") for a in commands.normalize([a.replace("{port}", port) for a in preview["command"]])]
    except ValueError as exc:
        return None, str(exc)
    url = preview["url"].strip()
    if (fixed := re.match(r"(https?://(?:localhost|127\.0\.0\.1|\[::1\]):)(\d+)", url)) and (
            "{port}" in " ".join(argv) or any(re.fullmatch(rf"(?:.*\D)?{fixed[2]}", a) for a in argv)):
        argv = [re.sub(rf"(?<!\d){fixed[2]}$", "{port}", a) for a in argv]
        url = fixed[1] + "{port}" + url[fixed.end():]
    return {**preview, "command": argv, "url": url}, ""


def check(plan: dict | None, *, roles: set[str], packs: set[str], form: str = "plan",
          most: int = cfg.DEFAULTS["limits"]["max_tasks"], readers: set[str] = frozenset(), tree: Path | None = None,
          here: bool = False, insists: bool = False,
          done: set[str] = frozenset(), taken: set[str] = frozenset()) -> tuple[dict | None, list[str], list[str]]:
    """Returns (plan, errors for the planner, notes for the human).
    `readers`: roles that change no files. `tree`: the project as it is now. `here`: the commands run on this computer, so their
    programs have to be on it, unless the planner `insists`.
    When the plan is made again halfway, `done` are the finished tasks and `taken` the keys that cannot be used either."""
    if not plan:
        return None, ["The answer was not a JSON object."], []
    plan = _own_keys(plan, form)
    problems = schema.check(plan, form)
    if problems:
        return None, problems[:5], []
    errors, notes, tasks = [], [], []
    if len(plan["tasks"]) > most:
        errors.append(f"Too many tasks: at most {most}.")
    renamed = _keys(plan)
    if len(renamed) < len(plan["tasks"]):
        errors.append("Task keys must be unique.")
    if used := sorted(set(renamed.values()) & (done | taken)):
        errors.append(f"These tasks are closed. Leave them out, or use a new key for new work: {', '.join(used)}")
    for raw in plan["tasks"]:
        task = {**raw, "key": renamed[raw["key"]], "depends_on": list(dict.fromkeys(renamed.get(d) or renamed.get(d.strip()) or safe_key(d) for d in raw["depends_on"]))}
        task["what"] = task["what"].strip() or task["title"].strip()
        task["title"] = task["title"].strip() or io.clip(task["what"], 70)
        if not task["what"]:
            errors.append(f"{task['key']}: what is empty.")
        task["acceptance"] = [a for a in task["acceptance"] if a.strip()]
        missing = [d for d in task["depends_on"] if d not in {*renamed.values(), *done} or d == task["key"]]
        if missing:
            errors.append(f"{task['key']}: depends_on has unknown keys: {', '.join(missing)}")
        for pattern in task["scope"]:
            if ".." in pattern.split("/") or ":" in pattern or pattern.startswith(("/", "\\")):
                errors.append(f"{task['key']}: scope must be relative to the repo: {pattern}")
        folders = [scope.normalize(s) for s in task["scope"] if s.strip()]
        task["scope"] = folders if all(folders) else []  # "." is the whole repo, whatever else is on the list.
        fixed = []
        for argv in task["verify"]:
            try:
                fixed.append(commands.normalize(argv))
            except ValueError as exc:
                errors.append(f"{task['key']}: verify: {exc}")
        task["verify"] = fixed
        for name in dict.fromkeys(filter(None, map(commands.missing, fixed if here else []))):
            if insists:
                notes.append(f"{task['key']} se comprueba con {name}, que no está en este ordenador")
            else:
                errors.append(f"{task['key']}: verify: {name} is not installed here. Use what Environment lists.")
        role, wanted = (task["role"] or "").strip().lower(), [p.strip().lower() for p in task["packs"]]
        task["role"] = role if role in roles else None
        task["packs"] = [p for p in dict.fromkeys(wanted) if p in packs]
        if role and role not in {*roles, "null", "none"}:
            notes.append(f"{task['key']} irá sin rol: no existe o no está activado «{role}»")
        if lost := [p for p in dict.fromkeys(wanted) if p and p not in packs]:
            notes.append(f"{task['key']} irá sin estos packs, que no existen o no están activados: {', '.join(lost)}")
        task["preview"], wrong = _preview(task["preview"])
        if wrong:
            notes.append(f"{task['key']} dirá cómo se abre su página al terminar: la orden del plan no sirve ({wrong})")
        if task["role"] in readers and (task["verify"] or task["preview"]):
            # Nobody would run them now, and later their failure would be blamed on another task.
            task["verify"], task["preview"] = [], None
            notes.append(f"{task['key']} solo investiga, no cambia archivos: no se le pasa ninguna comprobación")
        tasks.append(task)
    if not errors and _cycle(tasks):
        errors.append("depends_on has a cycle.")
    if errors:
        return None, errors, notes
    for task in tasks if tree else ():
        # A test that its own commands ask for and that nobody may write would send it back until it gives up.
        if task["scope"] and (new := [f for f in _new_files(task["verify"], tree) if not any(scope.allowed(f, t["scope"]) for t in tasks if t["role"] not in readers)]):
            task["scope"] += new
            notes.append(f"{task['key']} también puede escribir {', '.join(new)}: sus comprobaciones lo usan")
    # Two parallel tasks that may write the same file would end in a merge conflict: run them in order.
    for i, later in enumerate(tasks):
        for earlier in tasks[:i]:
            related = earlier["key"] in ancestors(tasks, later["key"]) or later["key"] in ancestors(tasks, earlier["key"])
            if not related and not {earlier["role"], later["role"]} & readers and scope.overlap(earlier["scope"], later["scope"]):
                later["depends_on"].append(earlier["key"])
                notes.append(f"{later['key']} irá después de {earlier['key']}: tocan los mismos archivos")
    return {**plan, "tasks": tasks, **{k: [x for x in plan[k] if x.strip()] for k in ("interfaces", "questions")}}, [], notes


# What a plan written by hand may leave out.
OPTIONAL = {"kind": "general", "difficulty": "normal", "acceptance": [], "scope": [], "depends_on": [], "verify": [],
            "role": None, "packs": [], "preview": None}


def complete(plan: dict) -> dict:
    tasks = [{**OPTIONAL, "title": t.get("what", "")[:70], **t} for t in plan.get("tasks", []) if isinstance(t, dict)]
    return {"summary": "", "interfaces": [], "questions": [], **plan, "tasks": tasks}


def render(plan: dict, notes: list[str], config: dict, who=lambda task: "") -> str:
    """The plan as a person reads it before approving. `who` tells which model would do each task."""
    lines = [plan["summary"], ""]
    for number, t in enumerate(plan["tasks"], 1):
        after = f" · después de {', '.join(t['depends_on'])}" if t["depends_on"] else ""
        extras = [x for x in (t["role"] and f"rol {t['role']}", t["packs"] and f"pack {', '.join(t['packs'])}") if x]
        lines.append(f"{number}. {t['key']}: {t['title']}{after}" + (f" · {' · '.join(extras)}" if extras else ""))
        level = " avanzado" if t["difficulty"] == "advanced" else ""
        lines.append(f"   {cfg.kind_title(config, t['kind']).lower()}{level}" + (f" → {w}" if (w := who(t)) else ""))
        if t["scope"]:
            lines.append(f"   archivos: {', '.join(t['scope'])}")
        for argv in t["verify"]:
            lines.append(f"   verifica: {' '.join(argv)}")
    if plan["interfaces"]:
        lines += ["", "Lo que acuerdan los agentes:", *(f"- {i}" for i in plan["interfaces"])]
    if notes:
        lines += ["", *(f"Nota: {n}" for n in notes)]
    if plan["questions"]:
        lines += ["", "Preguntas del planificador:", *(f"- {q}" for q in plan["questions"])]
    return "\n".join(lines)
