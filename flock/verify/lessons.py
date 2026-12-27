"""The learned rules that a program can check. Free, and it only looks at the lines that the task adds."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import time

from flock.common import gate, git, proc
from flock.guards import secrets

NAME = "lessons"
SECONDS = 20


def key(rule: dict) -> str:
    return f"lesson.{rule['id']}"


def search(checks: list[dict], lines: list[tuple[str, int, str]]) -> list[tuple[int, str, int]]:
    """(number of the check, file, line) of every match. Raises ValueError if a pattern is not valid or never ends."""
    with tempfile.TemporaryDirectory(prefix="flock-lessons-", ignore_cleanup_errors=True) as tmp:
        file = Path(tmp) / "work.json"
        file.write_text(json.dumps({"checks": checks, "lines": lines}), encoding="utf-8")
        done = proc.run([sys.executable, "-I", str(Path(__file__).with_name("match.py")), str(file)], cwd=Path(tmp), timeout=SECONDS)
    if done.code:
        raise ValueError(done.output.strip()[-300:] or f"código {done.code}")
    return [tuple(hit) for hit in json.loads(done.output)]


def check(rules: list[dict], worktree: Path, base: str) -> dict:
    start = time.monotonic()
    rules = [r for r in rules if r["check"]]
    try:
        hits = search([r["check"] for r in rules], list(secrets.added_lines(git.snapshot_diff(worktree, base, context=0))))
    except ValueError as exc:  # The check itself is broken: nobody has to correct their work for that.
        return gate.result(NAME, "ESCALATE", f"No se han podido comprobar las reglas aprendidas: {exc}", duration_s=time.monotonic() - start)
    issues = []
    for n, rule in enumerate(rules):
        if places := [(name, line) for found, name, line in hits if found == n]:
            more = f" Also in: {', '.join(f'{name}:{line}' for name, line in places[1:6])}." if places[1:] else ""
            issues.append(gate.issue(key(rule), f"{rule['rule']} ({rule['why']})", file=places[0][0], line=places[0][1], fix_hint=(
                f"The person has corrected this before.{more} If the task itself asks for it, leave it and say so in summary.")))
    return gate.result(NAME, "FAIL" if issues else "PASS", f"{len(rules)} regla(s) aprendidas", issues=issues, duration_s=time.monotonic() - start)
