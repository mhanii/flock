"""One branch and one worktree per worker, plus an integration branch per run. Humans merge to main."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import sys

from flock.common import git, io, paths


def _force(func, path, _exc) -> None:
    """Windows refuses to delete read-only files, such as git objects."""
    if os.name == "nt" and not io.is_link(path):
        os.chmod(path, stat.S_IWRITE)
    func(path)


def create(root: Path, name: str, branch: str, start: str) -> Path:
    """Create or reuse the worktree of a branch."""
    path = paths.worktrees_dir(root) / name
    if path.is_dir() and git.ok(path, "rev-parse", "--is-inside-work-tree"):
        git.pin(root, path)
        return path
    io.private_dir(paths.user_home())
    path.parent.mkdir(parents=True, exist_ok=True)
    git.run(root, "worktree", "prune")
    if git.ok(root, "rev-parse", "-q", "--verify", f"refs/heads/{branch}"):
        git.run(root, *git.NO_HOOKS, "worktree", "add", "-q", str(path), branch)
    else:
        git.run(root, *git.NO_HOOKS, "worktree", "add", "-q", "-b", branch, str(path), start)
    git.pin(root, path)
    return path


def remove(root: Path, path: str | None, branch: str | None = None) -> None:
    if path and Path(path).exists():
        git.run(root, "worktree", "remove", "--force", path, check=False)
        if Path(path).exists():
            if os.name != "nt":  # Go, for one, leaves folders where nothing can be deleted. Never chmod a file: it may be a link to one of the person.
                for folder, _, _ in os.walk(path, onerror=lambda exc: os.chmod(exc.filename, stat.S_IRWXU)):
                    os.chmod(folder, stat.S_IRWXU)
            shutil.rmtree(path, **{"onexc" if sys.version_info >= (3, 12) else "onerror": _force})
    if path:
        git.pin_file(Path(path)).unlink(missing_ok=True)
    git.run(root, "worktree", "prune", check=False)
    if branch:
        git.run(root, "branch", "-D", branch, check=False)


def sync(worktree: Path, target: str) -> list[str]:
    """Merge `target` into a worker's branch. Returns the files in conflict, left for the worker to resolve."""
    if git.ok(worktree, "merge-base", "--is-ancestor", target, "HEAD"):
        return []
    merged = git.signing(worktree, "merge", "--no-edit", "-q", target)
    if merged.returncode == 0:
        return []
    files = git.conflicts(worktree)
    if not files:
        raise git.GitError(merged.stderr.strip()[:400] or merged.stdout.strip()[:400])
    return files


def merge(into: Path, branch: str, message: str) -> list[str]:
    """Merge a finished branch. On conflict nothing changes, and the conflicting files are returned."""
    merged = git.signing(into, "merge", "--no-ff", "-q", "-m", message, branch)
    if merged.returncode == 0:
        return []
    files = git.conflicts(into)
    git.run(into, "merge", "--abort", check=False)
    if not files:
        raise git.GitError((merged.stderr or merged.stdout).strip()[:400])
    return files


def unresolved(worktree: Path) -> list[str]:
    """Files that still have conflict markers, for a merge that the worker says is finished."""
    out = []
    for name in git.conflicts(worktree):
        file = worktree / name
        if file.is_file() and any(line.startswith(("<<<<<<< ", ">>>>>>> ")) for line in
                                  file.read_text(encoding="utf-8", errors="replace").splitlines()):
            out.append(name)
    return out
