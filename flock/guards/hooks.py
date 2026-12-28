"""Local git setup: ignore rules that never reach the user's files, and an optional pre-commit hook."""
from __future__ import annotations

import os
from pathlib import Path
import shlex

from flock.common import git, io, proc
from flock.guards import secrets

CONTRACT = "docs/contract.md"
_AGENT_MARKS = ("AGENT_ALIAS", "AI_AGENT", "CLAUDECODE", "CODEX_THREAD_ID", "ANTIGRAVITY_AGENT", "GROK_AGENT",
                "CURSOR_AGENT")
_MARK = "# flock: pre-commit"
_BEGIN, _END = "# >>> flock", "# <<< flock"
_IGNORED = [".flock/", ".flock-*", "node_modules/", "__pycache__/", "*.pyc", ".venv/", ".pytest_cache/",
            ".mypy_cache/", ".ruff_cache/", ".next/", ".DS_Store", ".env", ".env.local"]


def contract_files(top: Path) -> set[str]:
    """The contract and, if it is a link to another file of the project, that file. Compare them with io.fold()."""
    path = top / "docs" / "CONTRACT.md"
    return {CONTRACT, *([io.fold(path.resolve().relative_to(top.resolve()).as_posix())] if io.inside(top, path) else [])}


def exclude_runtime_files(root: Path) -> None:
    """Agents install dependencies in repos that may have no .gitignore yet. .git/info/exclude covers
    every worktree without changing a tracked file."""
    path = Path(git.out(root, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "info" / "exclude"
    text = path.read_text(encoding="utf-8", errors="surrogateescape") if path.is_file() else ""
    if _BEGIN in text:
        return
    path.parent.mkdir(exist_ok=True)
    block = "\n".join([_BEGIN, *_IGNORED, _END])
    path.write_text(text.rstrip("\n") + ("\n" if text.strip() else "") + block + "\n", encoding="utf-8", errors="surrogateescape", newline="\n")


def install(root: Path) -> str:
    folder = Path(git.out(root, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
    hook = folder / "pre-commit"
    own = [Path(git.out(root, "rev-parse", "--path-format=absolute", what)).resolve() for what in ("--show-toplevel", "--git-common-dir")]
    if not any(folder.resolve().is_relative_to(place) for place in own):  # core.hooksPath, for all the projects of the person.
        return f"Tus hooks de Git son comunes a todos tus proyectos ({folder}). Añade allí esta línea a pre-commit: flk guard"
    if hook.exists() and _MARK not in hook.read_text(encoding="utf-8", errors="replace"):
        return f"Ya hay un hook pre-commit propio en {hook}. Añade esta línea: flk guard"
    folder.mkdir(parents=True, exist_ok=True)
    command = shlex.join(word.replace("\\", "/") if os.name == "nt" else word for word in proc.own_command("guard"))
    io.atomic_write_text(hook, f"#!/bin/sh\n{_MARK}\nexec {command}\n")  # The folder may be of the project: it replaces a link.
    if os.name != "nt":
        hook.chmod(0o755)
    return "Hook pre-commit instalado: bloquea credenciales y protege docs/CONTRACT.md de los agentes."


def check_staged(cwd: Path) -> tuple[list[str], list[str]]:
    """(blocking problems, warnings) for the staged change."""
    diff = git.run(cwd, "diff", "--cached", "-U0", *git.PATCH).stdout
    names = git.run(cwd, "diff", "--cached", "--no-renames", "--name-only", "-z").stdout.split("\0")
    errors, warnings = [], []
    for hit in [*secrets.scan_diff(diff), *secrets.scan_binary(cwd, "--cached"), *secrets.scan_names(names)]:
        where = f"{hit['file']}:{hit['line']}" if hit["line"] else hit["file"]
        (errors if hit["severity"] == "P0" else warnings).append(f"{where}: posible {hit['label']}")
    if any(os.environ.get(m) for m in _AGENT_MARKS):
        contract = contract_files(Path(git.out(cwd, "rev-parse", "--show-toplevel")))
        errors += [f"{n}: solo un humano puede cambiar el contrato" for n in names if io.fold(n) in contract]
    return errors, warnings
