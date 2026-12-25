"""Create DESIGN.md for a project that does not have one, away from this user's recent designs."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from flock.common.io import atomic_write_text, read_json, write_json

import design_selector


def prepare(workspace: Path, goal: str, history_file: Path, preset: str = "") -> str | None:
    """Return the chosen preset, or None when the project already has a design."""
    target = workspace / "DESIGN.md"
    if target.exists():
        return None
    saved = read_json(history_file, [])
    history = [str(p) for p in saved] if isinstance(saved, list) else []
    chosen, text = design_selector.select(goal, history, preset)
    atomic_write_text(target, text)
    write_json(history_file, ((saved if isinstance(saved, list) else []) + [chosen])[-50:])
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--goal-file", type=Path, required=True)
    parser.add_argument("--history-file", type=Path, required=True)
    parser.add_argument("--preset", default="", help="Use this preset instead of choosing one")
    args = parser.parse_args()
    goal = args.goal_file.read_text(encoding="utf-8", errors="replace") if args.goal_file.is_file() else ""
    chosen = prepare(args.workspace, goal, args.history_file, args.preset)
    print(f"Diseño elegido: {chosen}" if chosen else "El proyecto ya tiene DESIGN.md; se respeta.")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
