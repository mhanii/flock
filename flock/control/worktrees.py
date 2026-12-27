"""One branch and one worktree per worker, plus an integration branch per run. Humans merge to main."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile

from flock.common import git, paths


def _force(func, path, _exc) -> None:
    """Windows refuses to delete read-only files, such as git objects."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def create(root: Path, name: str, branch: str, start: str) -> Path:
    """Create or reuse the worktree of a branch."""
    path = paths.worktrees_dir(root) / name
    if path.is_dir() and git.ok(path, "rev-parse", "--is-inside-work-tree"):
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    git.run(root, "worktree", "prune")
    if git.ok(root, "rev-parse", "-q", "--verify", f"refs/heads/{branch}"):
        git.run(root, "worktree", "add", "-q", str(path), branch)
    else:
        git.run(root, "worktree", "add", "-q", "-b", branch, str(path), start)
    return path


def remove(root: Path, path: str | None, branch: str | None = None) -> None:
    if path and Path(path).exists():
        git.run(root, "worktree", "remove", "--force", path, check=False)
        if Path(path).exists():
            shutil.rmtree(path, **{"onexc" if sys.version_info >= (3, 12) else "onerror": _force})
    git.run(root, "worktree", "prune", check=False)
    if branch:
        git.run(root, "branch", "-D", branch, check=False)


def _merge(tree: Path, *args: str, hooks: bool = False):
    """Git refuses to write over a file that it calls modified, even if nobody has touched it. Out of the way, it does not count."""
    merged = git.signing(tree, "merge", *args, hooks=hooks)
    if merged.returncode and not git.ok(tree, "rev-parse", "-q", "--verify", "MERGE_HEAD"):
        incoming = git.run(tree, "diff", "--name-only", "--no-renames", "-z", f"HEAD...{args[-1]}", check=False).stdout.split("\0")
        if aside := sorted(git.untouched(tree, "HEAD") & set(incoming)):
            with tempfile.TemporaryDirectory(prefix="flock-", ignore_cleanup_errors=True) as tmp:
                for n, name in enumerate(aside):
                    shutil.copy2(tree / name, Path(tmp) / str(n))
                    (tree / name).unlink()
                merged = git.signing(tree, "merge", *args, hooks=hooks)
                if merged.returncode and not git.ok(tree, "rev-parse", "-q", "--verify", "MERGE_HEAD"):  # It did not begin: all as it was.
                    for n, name in enumerate(aside):
                        (tree / name).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(Path(tmp) / str(n), tree / name)
    return merged


def sync(worktree: Path, target: str) -> list[str]:
    """Merge `target` into a worker's branch. Returns the files in conflict, left for the worker to resolve."""
    if git.ok(worktree, "merge-base", "--is-ancestor", target, "HEAD"):
        return []
    merged = _merge(worktree, "--no-edit", "-q", target)
    if merged.returncode == 0:
        return []
    files = git.conflicts(worktree)
    if not files:
        raise git.GitError(merged.stderr.strip()[:400] or merged.stdout.strip()[:400])
    return files


def merge(into: Path, branch: str, message: str, *, hooks: bool = False) -> list[str]:
    """Merge a finished branch. On conflict nothing changes, and the conflicting files are returned."""
    merged = _merge(into, "--no-ff", "-q", "-m", message, branch, hooks=hooks)
    if merged.returncode == 0:
        return []
    files = git.conflicts(into)
    git.run(into, "merge", "--abort", check=False)
    if not files:
        raise git.GitError((merged.stderr or merged.stdout).strip()[:400])
    return files


def at_risk(root: Path, base: str, branch: str) -> list[str]:
    """What a merge into the person's folder would destroy without a word: files that Git ignores, and changes that it was told not to look at."""
    change = ("diff", "--name-only", "--no-renames", "-z", f"{base}...{branch}", "--")
    # Names that are not UTF-8 keep their bytes here, or they would not be found on the disk.
    touched, written = ({n for n in git.run(root, *c, errors="surrogateescape").stdout.split("\0") if n} for c in (change, (*change[:1], "--diff-filter=d", *change[1:])))
    places, found = set(), []
    for name in written:
        parts = name.split("/")
        # A file or a link of theirs may be where the merge needs a folder.
        steps = ("/".join(parts[:i]) for i in range(1, len(parts) + 1))
        place = next(s for s in steps if s == name or (root / s).is_symlink() or not (root / s).is_dir())
        places |= {place} if os.path.lexists(root / place) else set()
    places = sorted(places)
    for i in range(0, len(places), 100):  # Windows limits the length of a command.
        found += git.run(root, "ls-files", "--others", "-z", "--", *(f":(literal){p}" for p in places[i:i + 100]), errors="surrogateescape").stdout.split("\0")
    for row in git.run(root, "ls-files", "-v", "-z", errors="surrogateescape").stdout.split("\0"):
        name = row[2:]  # A small letter before it is --assume-unchanged, and an S is --skip-worktree.
        if (row[:1].islower() or row[:1] == "S") and name in touched and (root / name).is_file() \
                and git.out(root, "hash-object", "--", name) != git.run(root, "rev-parse", "-q", "--verify", f"HEAD:{name}", check=False).stdout.strip():
            found.append(name)
    return sorted({n.encode("utf-8", "surrogateescape").decode("utf-8", "replace") for n in found if n})


def unresolved(worktree: Path) -> list[str]:
    """Files that still have conflict markers, for a merge that the worker says is finished."""
    out = []
    for name in git.conflicts(worktree):
        file = worktree / name
        if file.is_file() and any(line.startswith(("<<<<<<< ", ">>>>>>> ")) for line in
                                  file.read_text(encoding="utf-8", errors="replace").splitlines()):
            out.append(name)
    return out
