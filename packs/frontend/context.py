"""Print the part of the design a UI task needs, and nothing for other tasks."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

from flock.common.io import read_json

import design_recipes

LIMIT = 6000
PACK = Path(__file__).resolve().parent
UI_SCOPE = re.compile(r"\.(html?|css|scss|sass|less|tsx|jsx|vue|svelte|astro)\b|(^|/)(components|pages|views|styles|public|ui|frontend)(/|$)", re.I)
UI_WORDS = re.compile(
    r"\b(ui|ux|css|html|frontend|landing|page|screen|layout|component|button|form|modal|dialog|navbar|dashboard|chart|styles?"
    r"|theme|responsive|interfaz|pantallas?|p[aá]ginas?|portada|botones|bot[oó]n|formularios?|men[uú]|estilos?|gr[aá]ficos?|dise[nñ]o visual|vistas?)\b", re.I)


def is_visual(task: dict) -> bool:
    if task.get("preview") or re.search(r"front|\bui\b|design|visual", task.get("role") or "", re.I):
        return True
    scope = [str(s).replace("\\", "/") for s in task.get("scope") or []]
    if scope and not any(UI_SCOPE.search(s) or s.endswith(("/**", "*", "/")) for s in scope):
        return False
    return any(UI_SCOPE.search(s) for s in scope) or bool(UI_WORDS.search(f"{task.get('title', '')} {task.get('what', '')}"))


def _section(design: str, number: int) -> str:
    match = re.search(rf"(?ms)^## {number}\. .*?(?=^## |^### |\Z)", design)
    return match.group(0).strip() if match else ""


def design_extract(design: str) -> str:
    """Typography, palette, space and first viewport. Another kind of DESIGN.md is quoted from its start."""
    parts = [_section(design, n) for n in range(1, 5)]
    if not all(parts):
        return design[:3200].strip()
    dials = re.search(r"(?m)^Dials: .*$", design)
    text = "\n".join(([dials.group(0)] if dials else []) + parts)
    # The font URL is long and the foundation command already uses it.
    text = re.sub(r"(?m)^- (Source|Banned defaults): .*\n", "", text)
    return text.replace("```css\n", "").replace("```\n", "").replace("```", "")


def build(workspace: Path, task: dict) -> str:
    design_file = workspace / "DESIGN.md"
    if not is_visual(task) or not design_file.is_file():
        return ""
    design = design_file.read_text(encoding="utf-8", errors="replace")
    about = " ".join([str(task.get("title", "")), str(task.get("what", "")), *map(str, task.get("acceptance") or [])])
    head = "# Design for this task (from DESIGN.md, read-only)\n\n" + design_extract(design)
    command = (f'Tokens and reset as CSS, run once if the project has none: "{sys.executable}" '
               f'"{PACK / "foundation" / "foundation.py"}" --design DESIGN.md --out <css file>')
    text = head[: LIMIT - len(command) - 2].rstrip() + "\n\n" + command
    for recipe in design_recipes.recommend(about, design):
        block = f"\n\n## Recipe: {recipe}\n{design_recipes.essentials(recipe)}"
        if len(text) + len(block) < LIMIT:
            text += block
    return text + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--task-file", type=Path, required=True)
    args = parser.parse_args()
    sys.stdout.write(build(args.workspace, read_json(args.task_file, {}) or {}))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
