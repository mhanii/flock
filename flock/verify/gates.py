"""The free part of the pyramid: guards, verify commands and pack gates, cheapest first."""
from __future__ import annotations

import os
from pathlib import Path
import posixpath
import re
import time

from flock.common import config as cfg, gate, git, io, paths
from flock.guards import hooks, secrets
from flock.verify import commands, lessons, scope
from flock.verify.packs import Pack

_NEVER = {"guard.link", "guard.state", "guard.nested_repo"}  # With the contract and credentials, what may not reach Git whoever wrote it.


def guard(worktree: Path, base: str, task: dict, changed: list[str],
          max_file_mb: float = cfg.DEFAULTS["limits"]["max_file_mb"]) -> dict:
    """Credentials, damaged accents, the shared contract, oversized files and scope. Takes well under a second."""
    start, issues, verdict = time.monotonic(), [], "PASS"
    diff = git.snapshot_diff(worktree, base, context=0)
    for name, line in secrets.broken_text(diff)[:5]:
        verdict = "FAIL"
        issues.append(gate.issue("guard.encoding", "Accents were saved with the wrong encoding", file=name, line=line, fix_hint=(
            "Rewrite the damaged text as UTF-8. In PowerShell pass -Encoding utf8 when reading and writing.")))
    found = [*secrets.scan_diff(diff), *secrets.scan_binary(worktree, base, most=max_file_mb * 1e6), *secrets.scan_names(changed)]
    for hit in {(h["file"], h["line"]): h for h in found}.values():  # A file that the project now marks as binary is seen in both ways.
        if hit["severity"] == "P0":
            verdict = "ABORT"
        issues.append(gate.issue("guard.secret", f"posible {hit['label']}", severity=hit["severity"],
                                 file=hit["file"], line=hit["line"], fix_hint="Usa una variable de entorno."))
    contract = hooks.contract_files(worktree)
    for name in changed:
        if io.fold(name) in contract:
            verdict = "ABORT"
            issues.append(gate.issue("guard.contract", "Solo un humano puede cambiar el contrato", file=name))
        if io.fold(name.split("/")[0]) == paths.STATE_DIR:  # The database and the logs of the person's project would be replaced by these.
            verdict = verdict if verdict == "ABORT" else "FAIL"
            issues.append(gate.issue("guard.state", "Esa carpeta es de Flock: no puede ir en Git", file=name, fix_hint=f"Delete {paths.STATE_DIR} from this folder and from the index of Git."))
        path = worktree / name
        if path.is_file() and path.stat().st_size > max_file_mb * 1e6:
            verdict = verdict if verdict == "ABORT" else "FAIL"
            issues.append(gate.issue("guard.large_file", f"{path.stat().st_size / 1e6:.3g} MB: no pertenece al repo",
                                     file=name, fix_hint="Delete it or add it to .gitignore."))
        if (path / ".git").exists() and not _submodule(worktree, base, name.rstrip("/")):
            verdict = verdict if verdict == "ABORT" else "FAIL"
            issues.append(gate.issue("guard.nested_repo", "Es otro repositorio de Git: sus archivos no se guardarían", file=name.rstrip("/"),
                                     fix_hint="Delete the .git folder inside it and keep its files."))
    for name in _leading_out(worktree, base):
        verdict = verdict if verdict == "ABORT" else "FAIL"
        issues.append(gate.issue("guard.link", "Es un enlace a algo de fuera del proyecto", file=name, fix_hint=(
            "Make it a relative link to a file of this project, copy what you need, or add it to .gitignore.")))
    outside = [f for f in changed if not scope.allowed(f, task.get("scope") or [])]
    if outside:
        verdict = verdict if verdict == "ABORT" else "FAIL"
        issues += [gate.issue("guard.scope", "Fuera del scope de la tarea", file=f,
                              fix_hint="Undo this change. If it is essential, ask the owner of the file with a "
                                       "request message, or explain it in a question.") for f in outside]
    return gate.result("guard", verdict, f"{len(changed)} archivo(s) cambiados", issues=issues,
                       duration_s=time.monotonic() - start)


def _leading_out(worktree: Path, base: str) -> list[str]:
    """New or changed symbolic links that lead out of the project, or into the folders of Git and Flock. In the person's checkout they would open,
    and let others write, files that have nothing to do with it. An absolute one also counts: this folder is temporary."""
    rows = git.run(worktree, "diff", git.OUTSIDE, "--raw", "--no-renames", "--no-abbrev", "-z", base).stdout.split("\0")
    return [name for row, name in zip(rows[::2], rows[1::2]) if row.split(" ")[1] == "120000" and _leads_out(worktree, name)]


def _leads_out(worktree: Path, name: str) -> bool:
    path = worktree / name
    try:
        target = os.readlink(path) if io.is_link(path) else path.read_text(encoding="utf-8", errors="replace")  # Windows may keep them as text.
    except OSError:
        return False
    target = target.replace("\\", "/")
    if target.startswith("/") or re.match(r"[A-Za-z]:", target):
        return True
    first = io.fold(posixpath.normpath(posixpath.join(posixpath.dirname(name), target)).split("/")[0])
    return first in ("..", ".git", paths.STATE_DIR) or not io.inside(worktree, path)  # It may also go through another link.


def _submodule(worktree: Path, base: str, name: str) -> bool:
    """The project already had it, or it was added as one."""
    known = git.run(worktree, "config", "-f", ".gitmodules", "--get-regexp", r"\.path$", check=False).stdout.splitlines()
    return any(k.partition(" ")[2] == name for k in known) or git.out(worktree, "ls-tree", base, "--", name).startswith("160000 ")


def restore_protected(worktree: Path, base: str, task: dict, changed: list[str], packs: list[Pack]) -> None:
    """Put back files a pack declares read-only, unless the task is about them. Cheaper than another turn."""
    names = [f for f in changed if any(f in p.protected for p in packs)
             and scope.normalize(f) not in map(scope.normalize, task.get("scope") or [])]
    for name in names:
        if git.ok(worktree, "cat-file", "-e", f"{base}:{name}"):
            git.run(worktree, "checkout", base, "--", name)


def run(worktree: Path, base: str, task: dict, config: dict, packs: list[Pack], logs: Path,
        on_gate=lambda name: None, delegated: frozenset[str] = frozenset(), ignored: frozenset[str] = frozenset(),
        rules: list[dict] = ()) -> list[dict]:
    """Stops at the first gate that blocks. One that could not run (ESCALATE) is recorded and does not."""
    limits, results = config["context"], []
    changed = git.changed_files(worktree, base)
    restore_protected(worktree, base, task, changed, packs)
    changed = git.changed_files(worktree, base)
    on_gate("guard")
    results.append(guard(worktree, base, task, changed, config["limits"]["max_file_mb"]))
    if not gate.passed(results[-1]):
        return results
    if any(r["check"] for r in rules):
        on_gate(lessons.NAME)
        results.append(gate.waive(lessons.check(rules, worktree, base), ignored))
        if gate.blocks(results[-1]):
            return results
    on_gate("setup")
    error = commands.setup(worktree, config["verify"], logs)
    if error:
        return [*results, gate.result("setup", "FAIL", f"No se pudieron instalar las dependencias.\n{error}",
                                      issues=[gate.issue("setup.failed", "La instalación de dependencias falla")])]
    on_gate("verify")
    results.append(commands.verify([*config["verify"]["commands"], *(task.get("verify") or [])], worktree,
                                   config["verify"], logs, limits=limits))
    if not gate.passed(results[-1]):
        return results
    # Dependencies or builds may have added files. Packs look at the final state.
    changed = git.changed_files(worktree, base)
    values = pack_values(task, changed, logs)
    for pack in packs:
        if not pack.applies(task, changed):
            continue
        for spec in pack.gates:
            if spec["stage"] == "llm" or (spec["stage"] == "runtime" and pack.id in delegated):
                continue
            on_gate(spec["id"])
            results.append(gate.waive(pack.run_gate(spec, worktree, values), ignored))
            if gate.blocks(results[-1]):
                return results
    # Those commands are code of the agent, and all that is in the folder now goes to Git.
    git.reveal(worktree)
    last = guard(worktree, base, task, git.changed_files(worktree, base))
    if last["verdict"] == "ABORT":
        return [*results, last]
    # Nobody has searched the files of a repository inside this one. The rest is not the author's fault: the commands left it there.
    unseen = [i for i in last["issues"] if i["rule"] in _NEVER]
    return [*results, {**last, "issues": unseen}] if unseen else results


def pack_values(task: dict, changed: list[str], logs: Path) -> dict:
    io.write_json(logs / "task.json", {k: task.get(k) for k in (
        "key", "title", "what", "acceptance", "scope", "role", "packs", "preview")})
    io.write_json(logs / "changed.json", changed)
    artifacts = logs / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    return {"task_file": logs / "task.json", "changed_file": logs / "changed.json", "artifacts": artifacts}
