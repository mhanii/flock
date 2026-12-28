"""Print the part of the design a UI task needs, and nothing for other tasks."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

from flock.common.io import read_json

import catalog
import design_recipes
import moves
import references
import skills
import taste

LIMIT = 6500
SHOWCASE = 11500   # A page that must impress carries its story, its characters and their recipes.
CHOSEN = Path("design/prototype/index.html")
BASE = f"""# The prototype that the person chose, `{CHOSEN.as_posix()}`
They tried it in their browser and said yes to that, so it is worth more than any description. Open it, run it and start from its code, with the files that are beside it: port it into the project piece by piece, with the same maths, damping, sizes and rhythm, then extend it to the rest of the site. Do not rewrite it from memory, calm it down or replace it. When you finish, put both side by side: yours must feel the same or better. Leave that folder as it is and do not link to it.

"""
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
    parts = [_section(design, n) for n in range(0, 6)]
    if not all(parts[1:5]):
        return design[:3200].strip()
    dials = re.search(r"(?m)^Dials: .*$", design)
    ambition = re.search(r"(?m)^Ambition: .*$", design)
    technique = re.search(r"(?m)^Technique: .*$", design)
    text = "\n".join([m.group(0) for m in (ambition, technique, dials) if m] + [p for p in parts if p])
    # The font URL is long and the foundation command already uses it.
    text = re.sub(r"(?m)^- (Source|Banned defaults): .*\n", "", text)
    return text.replace("```css\n", "").replace("```\n", "").replace("```", "")


def _shorter(line: str, limit: int) -> str:
    """Cut a long line where a sentence or a clause ends, never in the middle of a thought."""
    if len(line) <= limit:
        return line
    cut = max(line.rfind(mark, limit // 2, limit) for mark in (". ", "; ", ", "))
    return line[:cut if cut > 0 else limit].rstrip(" ,;.") + " …"


def fit(text: str, room: int) -> str:
    """The whole design if there is room. If not, every long line gives up a little, so that no section is lost."""
    for limit in range(900, 119, -40):
        if len(text) <= room:
            return text
        text = "\n".join(_shorter(line, limit) for line in text.split("\n"))
    return text[:room].rstrip()


def build(workspace: Path, task: dict, *, prototype: bool = False, told: bool = False) -> str:
    """`prototype`: a page without a build, where nothing can be installed. `told`: its prompt already has what the person added, whole."""
    design_file = workspace / "DESIGN.md"
    if not is_visual(task) or not design_file.is_file():
        return ""
    design = design_file.read_text(encoding="utf-8", errors="replace")
    about = " ".join([str(task.get("title", "")), str(task.get("what", "")), *map(str, task.get("acceptance") or [])])
    limit = SHOWCASE if re.search(r"(?m)^Ambition: showcase$", design) else LIMIT
    # Their own words go first and are never shortened. A planner's summary of them has already turned "cool" into "subtle".
    said = re.findall(r"(?m)^- The person (?:asked for|added when choosing): (.+)$", design)[:14]
    if told:
        said = re.findall(r"(?m)^- The person asked for: (.+)$", design)
    design = re.sub(r"(?m)^- The person (?:asked for|added when choosing): .*\n?", "", design)
    orders = "# What the person asked for, in their own words. They win over the task and over DESIGN.md\n" + "\n".join(f"- {s}" for s in said) + "\n\n" if said else ""
    chosen = (workspace / CHOSEN).is_file()
    orders += BASE if chosen else ""
    limit += len(orders)
    title = orders + "# Design for this task (from DESIGN.md, read-only; open it for the lines that end in …)\n\n"
    command = (f'Tokens and reset as CSS, run once if the project has none: "{sys.executable}" '
               f'"{PACK / "foundation" / "foundation.py"}" --design DESIGN.md --out <css file>')
    look = (f'Look at your page: "{sys.executable}" "{PACK / "look.py"}" --workspace . '
            'and then open the picture it names. For a page that needs a server add --serve "<command with {port}>".')
    if taste.ready() and re.search(r"(?m)^Ambition: (showcase|product)$", design):
        look += (f'\nMotion catalogue, 800 moves measured on admired sites: "{sys.executable}" "{moves.lend(workspace)}" "what you want, in English", one query each time. '
                 "Search it for each entrance, hover and transition that matters, take the principle and give it the look of this page.")
    named = re.search(r"(?m)^References: (.+)$", design)
    lent = references.lend([r.strip() for r in named.group(1).split(",")][:2], workspace) if named else []
    study = ("Open these pictures before you start. They set the level of finish; take the principle, never their logos, texts or layout: "
             + ", ".join(lent)) if lent else ""
    recipes = design_recipes.recommend(about, design)
    if re.search(r"\b(sonidos?|sounds?|audio)\b", " ".join(said), re.I) and "sound" not in recipes:
        recipes.append("sound")
    # Skills and recipes are files to open; the design itself is what the prompt carries.
    tail = "\n\n".join(filter(None, (study, command, look))) + skills.block(
        design, recipes, workspace, composed=not chosen and taste.start(workspace, design)) + ("" if prototype else catalog.block(design, recipes, workspace))
    return title + fit(design_extract(design), limit - len(title) - len(tail) - 3) + "\n\n" + tail + "\n"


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
