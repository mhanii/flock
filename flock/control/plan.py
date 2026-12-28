"""Check a plan with code, and repair what does not need another model call."""
from __future__ import annotations

from pathlib import Path

from flock.common import config as cfg, io, paths, schema
from flock.control import mail
from flock.verify import commands, scope

# Folders that Flock already uses for something else: "main" is where the work of all the tasks is joined. And names that Windows does not allow.
TAKEN = {*mail.RESERVED, "main", "plan", "size", "packs", "integration", "final", "con", "prn", "aux", "nul", *(f"{p}{n}" for p in ("com", "lpt") for n in range(10))}


def safe_key(text: str) -> str:
    key = io.slugify(text)
    return f"{key}-task" if key in TAKEN else key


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


def check(plan: dict | None, *, roles: set[str], packs: set[str], form: str = "plan", most: int = cfg.DEFAULTS["limits"]["max_tasks"],
          done: set[str] = frozenset(), taken: set[str] = frozenset()) -> tuple[dict | None, list[str], list[str]]:
    """Returns (plan, errors for the planner, notes for the human).
    When the plan is made again halfway, `done` are the finished tasks and `taken` the keys that cannot be used either."""
    if not plan:
        return None, ["The answer was not a JSON object."], []
    problems = schema.check(plan, form)
    if problems:
        return None, problems[:5], []
    errors, notes, tasks = [], [], []
    if len(plan["tasks"]) > most:
        errors.append(f"Too many tasks: at most {most}.")
    renamed = {t["key"]: safe_key(t["key"]) for t in plan["tasks"]}
    if len(set(renamed.values())) < len(plan["tasks"]):
        errors.append("Task keys must be unique.")
    if used := sorted(set(renamed.values()) & (done | taken)):
        errors.append(f"These tasks are closed. Leave them out, or use a new key for new work: {', '.join(used)}")
    for raw in plan["tasks"]:
        task = {**raw, "key": renamed[raw["key"]], "depends_on": [renamed.get(d, d) for d in raw["depends_on"]]}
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
        task["role"] = task["role"] if task["role"] in roles else None
        task["packs"] = [p for p in task["packs"] if p in packs]
        if task["preview"] and not task["preview"]["command"]:
            task["preview"] = None
        tasks.append(task)
    if not errors and _cycle(tasks):
        errors.append("depends_on has a cycle.")
    if errors:
        return None, errors, notes
    # Two parallel tasks that may write the same file would end in a merge conflict: run them in order.
    for i, later in enumerate(tasks):
        for earlier in tasks[:i]:
            related = earlier["key"] in ancestors(tasks, later["key"]) or later["key"] in ancestors(tasks, earlier["key"])
            if not related and scope.overlap(earlier["scope"], later["scope"]):
                later["depends_on"].append(earlier["key"])
                notes.append(f"{later['key']} irá después de {earlier['key']}: tocan los mismos archivos")
    return {**plan, "tasks": tasks}, [], notes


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
