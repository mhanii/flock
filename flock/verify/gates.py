"""The free part of the pyramid: guards, verify commands and pack gates, cheapest first."""
from __future__ import annotations

from pathlib import Path
import time

from flock.common import config as cfg, gate, git, io
from flock.guards import hooks, secrets
from flock.verify import commands, lessons, scope
from flock.verify.packs import Pack


def guard(worktree: Path, base: str, task: dict, changed: list[str],
          max_file_mb: float = cfg.DEFAULTS["limits"]["max_file_mb"]) -> dict:
    """Credentials, damaged accents, the shared contract, oversized files and scope. Takes well under a second."""
    start, issues, verdict = time.monotonic(), [], "PASS"
    diff = git.snapshot_diff(worktree, base, context=0)
    for name, line in secrets.broken_text(diff)[:5]:
        verdict = "FAIL"
        issues.append(gate.issue("guard.encoding", "Accents were saved with the wrong encoding", file=name, line=line, fix_hint=(
            "Rewrite the damaged text as UTF-8. In PowerShell pass -Encoding utf8 when reading and writing.")))
    for hit in [*secrets.scan_diff(diff), *secrets.scan_binary(worktree, base, most=max_file_mb * 1e6)]:
        if hit["severity"] == "P0":
            verdict = "ABORT"
        issues.append(gate.issue("guard.secret", f"posible {hit['label']}", severity=hit["severity"],
                                 file=hit["file"], line=hit["line"], fix_hint="Usa una variable de entorno."))
    for name in changed:
        if name.lower() == hooks.CONTRACT:
            verdict = "ABORT"
            issues.append(gate.issue("guard.contract", "Solo un humano puede cambiar el contrato", file=name))
        path = worktree / name
        if path.is_file() and path.stat().st_size > max_file_mb * 1e6:
            verdict = verdict if verdict == "ABORT" else "FAIL"
            issues.append(gate.issue("guard.large_file", f"{path.stat().st_size / 1e6:.3g} MB: no pertenece al repo",
                                     file=name, fix_hint="Delete it or add it to .gitignore."))
        if (path / ".git").exists() and not _submodule(worktree, base, name.rstrip("/")):
            verdict = verdict if verdict == "ABORT" else "FAIL"
            issues.append(gate.issue("guard.nested_repo", "Es otro repositorio de Git: sus archivos no se guardarían", file=name.rstrip("/"),
                                     fix_hint="Delete the .git folder inside it and keep its files."))
    for name in git.buried(worktree, base):
        verdict = verdict if verdict == "ABORT" else "FAIL"
        issues.append(gate.issue("guard.submodule", "Es un submódulo, otro repositorio: lo que se cambia dentro no se guardaría", file=name, fix_hint=(
            "Undo your changes inside it. If they are essential, say in a question that this work belongs in the project of the submodule.")))
    outside = [f for f in changed if not scope.allowed(f, task.get("scope") or [])]
    if outside:
        verdict = verdict if verdict == "ABORT" else "FAIL"
        issues += [gate.issue("guard.scope", "Fuera del scope de la tarea", file=f,
                              fix_hint="Undo this change. If it is essential, ask the owner of the file with a "
                                       "request message, or explain it in a question.") for f in outside]
    return gate.result("guard", verdict, f"{len(changed)} archivo(s) cambiados", issues=issues,
                       duration_s=time.monotonic() - start)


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
    last = guard(worktree, base, task, git.changed_files(worktree, base))
    if last["verdict"] == "ABORT":
        return [*results, last]
    # Nobody has searched the files of a repository inside this one. The rest is not the author's fault: the commands left it there.
    unseen = [i for i in last["issues"] if i["rule"] == "guard.nested_repo"]
    return [*results, {**last, "issues": unseen}] if unseen else results


def pack_values(task: dict, changed: list[str], logs: Path) -> dict:
    io.write_json(logs / "task.json", {k: task.get(k) for k in (
        "key", "title", "what", "acceptance", "scope", "role", "packs", "preview")})
    io.write_json(logs / "changed.json", changed)
    artifacts = logs / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    return {"task_file": logs / "task.json", "changed_file": logs / "changed.json", "artifacts": artifacts}
