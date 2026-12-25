"""Component libraries worth knowing, and the few that fit one task. A long list makes agents choose worse, so they never see it whole."""
from __future__ import annotations

import json
from pathlib import Path

import skills

FILE = Path(__file__).with_name("catalog.json")
MOST = 3


def choose(design: str, recipes: list[str], workspace: Path) -> list[dict]:
    """At most one library per role, by what the design is. React ones only if the project already is React."""
    shelf = json.loads(FILE.read_text(encoding="utf-8"))
    technique, tool = skills.header(design, "Technique"), skills.header(design, "Format") == "dashboard"
    roles = [r for r, wanted in (
        ("agents", "agentic-ui" in recipes), ("charts", "charts-data-viz" in recipes), ("dashboard", tool), ("shaders", "webgl" in technique),
        ("ai-effects", "agentic-ui" in recipes and not tool), ("interactions", True), ("transitions", True)) if wanted]
    react = skills.uses_react(workspace)
    return [shelf[r] for r in roles if react or not shelf[r]["react"]][:MOST]


def block(design: str, recipes: list[str], workspace: Path) -> str:
    chosen = choose(design, recipes, workspace)
    if not chosen or skills.header(design, "Ambition") == "utility":
        return ""
    lines = [f"- {c['name']}, for {c['for']}. Look first: `{c['find']}`. Take one: `{c['add']}`. License: {c['license']}." for c in chosen]
    return ("\n\n## Finished pieces you may use\nThey save you the behaviour, not the design. Before you hand-make one of these, look for it; take only the piece you need, "
            "one library for each job, and restyle it whole with your tokens, type and radius. Never add a complete page or section.\n" + "\n".join(lines))
