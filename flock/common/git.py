"""Thin wrapper over the git CLI. No shell, no interactive prompts, stable output."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

from flock.common import io, paths

# The person may have chosen other prefixes. A textconv shows something else than what is in the file.
PATCH = ("--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/")
# Without this Git runs `git status` inside each submodule, with the settings that it finds there.
OUTSIDE = "--ignore-submodules=dirty"
# Husky and others keep the hooks in the project, so in an agent's folder it is the agent who writes them.
NO_HOOKS = ("-c", "core.hooksPath=/dev/null")


class GitError(RuntimeError):
    pass


def pin_file(tree: Path) -> Path:
    """Where Flock writes down the Git folder of a worktree. Next to it, because the agent can change all that is inside."""
    return tree.with_name(tree.name + ".gitdir")


def _trusted(cwd: Path) -> tuple[list[str], dict]:
    """(options, variables) for an agent's folder. Its .git is a file that the agent can point to a repository of its own, whose settings
    name programs that Git would run here, outside its sandbox. So Git is told where the real one is."""
    base, here = (paths.user_home() / "worktrees").resolve(), Path(cwd).resolve()
    if not here.is_relative_to(base) or len(parts := here.relative_to(base).parts) < 2:
        return [], {}
    tree = base / parts[0] / parts[1]
    options, pin = [*NO_HOOKS, "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false"], pin_file(tree)
    if not pin.is_file():  # Made by an older Flock.
        return options, {}
    own, common = pin.read_text(encoding="utf-8").splitlines()
    return options, {"GIT_DIR": own, "GIT_COMMON_DIR": common, "GIT_WORK_TREE": str(tree)}


def pin(root: Path, tree: Path) -> None:
    """Write down the Git folder of a worktree, as the main repository knows it: what the worktree says is not to be trusted."""
    common = Path(out(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    for link in common.glob("worktrees/*/gitdir"):
        if (link.parent / link.read_text(encoding="utf-8").strip()).parent.resolve() == tree.resolve():
            io.atomic_write_text(pin_file(tree), f"{link.parent.as_posix()}\n{common.as_posix()}\n")
            return
    raise GitError(f"git worktree: {tree} no es una carpeta de trabajo de {root}")


def show(cwd: Path, *args: str) -> int:
    """Run Git on the terminal of the person."""
    options, env = _trusted(cwd)
    return subprocess.run(["git", *options, *args], cwd=str(cwd), env={**os.environ, **env}).returncode


def run(cwd: Path, *args: str, check: bool = True, input: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    options, trusted = _trusted(cwd)
    # Replace refs and grafts show a commit as another one, and with that a change could be hidden from every check and still be merged.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_EDITOR": "true", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_GRAFT_FILE": "/dev/null/none", **trusted, **(env or {})}
    env = {key: value for key, value in env.items() if value is not None}
    proc = subprocess.run(["git", "-c", "core.quotepath=off", "-c", "core.longpaths=true", *options, *args],
                          cwd=str(cwd), env=env, capture_output=True, input=(input or "").encode(),
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    proc.stdout = proc.stdout.decode("utf-8", errors="replace")
    proc.stderr = proc.stderr.decode("utf-8", errors="replace")
    if check and proc.returncode:
        raise GitError(f"git {' '.join(args[:3])}: {(proc.stderr or proc.stdout).strip()[:400]}")
    return proc


def out(cwd: Path, *args: str) -> str:
    return run(cwd, *args).stdout.strip()


def ok(cwd: Path, *args: str) -> bool:
    return run(cwd, *args, check=False).returncode == 0


def toplevel(cwd: Path) -> Path | None:
    """Main checkout of the repo, even when called from a linked worktree."""
    proc = run(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
    if proc.returncode:
        return None
    common = Path(proc.stdout.strip())
    if module := run(common, "config", "--file", "config", "core.worktree", check=False).stdout.strip():  # A submodule.
        return (common / module).resolve()
    return common.parent if common.name == ".git" else common


def head(cwd: Path) -> str | None:
    proc = run(cwd, "rev-parse", "--verify", "-q", "HEAD", check=False)
    return proc.stdout.strip() or None


def changed_files(cwd: Path, base: str) -> list[str]:
    """Every path that differs from base, committed or not, including untracked files."""
    tracked = run(cwd, "diff", OUTSIDE, "--name-only", "--no-renames", "-z", base).stdout.split("\0")
    untracked = run(cwd, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0")
    return sorted({p for p in (*tracked, *untracked) if p})


def add_all(cwd: Path, *options: str) -> list[str]:
    """`git add --all`, without running Git's checks inside the submodules: for them it only writes down the commit that they are at.
    With --intent-to-add it leaves out the repositories inside this one, and returns how to leave them out of the diff too."""
    listed = [line.rpartition("\t")[2] for line in run(cwd, "ls-files", "-s", "-z").stdout.split("\0") if line.startswith("160000 ")]
    links = [name for name in dict.fromkeys(listed) if (Path(cwd) / name / ".git").exists()]
    # A repository inside this one is listed as a folder. One without commits makes Git refuse, now or at the diff, and all the rest is not seen.
    others = run(cwd, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0") if options else []
    inner = [f":(exclude,literal){name}" for name in others if name.endswith("/")]
    run(cwd, "add", "--all", *options, "--", ".", *inner, *(f":(exclude,literal){name}" for name in links), check=not options)
    if links and not options:
        own = {"GIT_COMMON_DIR": None, "GIT_WORK_TREE": None}
        at = {name: run(cwd, "rev-parse", "--verify", "-q", "HEAD", check=False, env={**own, "GIT_DIR": str(Path(cwd) / name / ".git")}).stdout.strip() for name in links}
        run(cwd, "update-index", "-z", "--index-info", input="".join(f"160000 {sha}\t{name}\0" for name, sha in at.items() if sha))
    return inner


def reveal(cwd: Path) -> None:
    """Undo the marks that make Git look away from a file that has changed. In a partial checkout they are on files that are not here."""
    rows = [(line[0], line[2:]) for line in run(cwd, "ls-files", "-v", "-z").stdout.split("\0") if line]
    marked = [name for mark, name in rows if (mark.islower() or mark == "S") and os.path.lexists(Path(cwd) / name)]
    for option in ("--no-assume-unchanged", "--no-skip-worktree") if marked else ():
        run(cwd, "update-index", option, "-z", "--stdin", input="\0".join(marked) + "\0")


def snapshot_diff(cwd: Path, base: str, *paths: str, context: int = 3) -> str:
    """Diff against base with untracked files included. Only marks them as intent-to-add."""
    inner = add_all(cwd, "--intent-to-add")
    # The attributes are those of the base: with its own, an agent could have a file shown as binary, or as the short note of Git LFS.
    return run(cwd, "diff", OUTSIDE, f"-U{context}", *PATCH, base, "--", *(paths or (".",)), *inner, env={"GIT_ATTR_SOURCE": base}).stdout


def conflicts(cwd: Path) -> list[str]:
    return [p for p in run(cwd, "diff", OUTSIDE, "--name-only", "--diff-filter=U", "-z").stdout.split("\0") if p]


def identity(cwd: Path) -> list[str]:
    """What Git needs to sign a commit when the person has not said who they are. Half an answer is not enough for it."""
    missing = [(key, value) for key, value in (("user.name", "Flock"), ("user.email", "flock@localhost")) if not run(cwd, "config", key, check=False).stdout.strip()]
    return [word for key, value in missing for word in ("-c", f"{key}={value}")]


def signing(cwd: Path, *args: str, input: str | None = None) -> subprocess.CompletedProcess:
    """An order that makes a commit. If the person signs theirs and it cannot be done now, it is made without a signature."""
    done = run(cwd, *identity(cwd), *args, check=False, input=input)
    if done.returncode and not conflicts(cwd) and out(cwd, "config", "--type=bool", "--default=false", "--get", "commit.gpgsign") == "true":
        if args[0] == "merge":
            run(cwd, "merge", "--abort", check=False)
        done = run(cwd, "-c", "commit.gpgsign=false", *identity(cwd), *args, check=False, input=input)
    return done


def commit_all(cwd: Path, message: str) -> str | None:
    """Commit everything in the worktree. Returns the new sha, or None if there was nothing to commit."""
    add_all(cwd)
    merging = ok(cwd, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    if not merging and ok(cwd, "diff", "--cached", "--quiet"):
        return None
    # Flock has already run the guards; user hooks may need tools the worktree does not have.
    done = signing(cwd, "commit", "--no-verify", "-q", "-F", "-", input=message)
    if done.returncode:
        raise GitError(f"git commit: {(done.stderr or done.stdout).strip()[:400]}")
    return head(cwd)
