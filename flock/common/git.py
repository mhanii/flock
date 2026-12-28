"""Thin wrapper over the git CLI. No shell, no interactive prompts, stable output."""
from __future__ import annotations

import filecmp
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile

from flock.common import paths

PREFIXES = ("--src-prefix=a/", "--dst-prefix=b/")  # The person may have chosen others.
# What Git tells the programs it starts (an alias, a hook, `rebase --exec`) about its own repository. Flock works in other folders.
_PLACE = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
          "GIT_IMPLICIT_WORK_TREE", "GIT_SHALLOW_FILE", "GIT_GRAFT_FILE", "GIT_QUARANTINE_PATH", "GIT_NAMESPACE", "GIT_CONFIG",
          "GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE", "GIT_REFLOG_ACTION"}
# How the person wants to see things. Flock reads the answers and needs them as they always are.
_STYLE = ("GIT_EXTERNAL_DIFF", "GIT_DIFF_OPTS", "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS", "GIT_TRACE")
in_hook = False  # Only `flk guard`: there Git names the index of the commit being made, which is not always the usual one.
# Nobody can create a file here, not even an agent: on Unix /dev/null is not a folder, and on Windows no name may have a "|".
NO_HOOKS = ("-c", "core.hooksPath=/dev/null/|")


class GitError(RuntimeError):
    pass


def clean_env() -> dict:
    """For what works in a folder of its own: Git looks for the repository there, and never above the folders of Flock."""
    env = {k: v for k, v in os.environ.items() if k.upper() not in _PLACE}
    ceilings = (str(paths.user_home() / "worktrees"), os.environ.get("GIT_CEILING_DIRECTORIES"))
    return {**env, "GIT_CEILING_DIRECTORIES": os.pathsep.join(filter(None, ceilings))}


def run(cwd: Path, *args: str, check: bool = True, input: str | None = None, errors: str = "replace", hooks: bool = False) -> subprocess.CompletedProcess:
    """The hooks of the person are for what they do. They do not run in the bookkeeping of Flock: one may refuse its messages, need tools
    that a new folder does not have, or be a file that an agent has just written."""
    env = {k: v for k, v in (os.environ if in_hook else clean_env()).items() if not k.upper().startswith(_STYLE)}
    env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C", GIT_EDITOR="true")
    proc = subprocess.run(["git", "-c", "core.quotepath=off", "-c", "core.longpaths=true", *(() if hooks else NO_HOOKS), *args],
                          cwd=str(cwd), env=env, capture_output=True, input=(input or "").encode(),
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    proc.stdout = proc.stdout.decode("utf-8", errors=errors)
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


def untouched(cwd: Path, base: str | None = None) -> set[str]:
    """Files that Git calls modified and nobody has touched: they were saved with line endings that .gitattributes would not
    save today. They are just as they were saved, or as Git writes them. With a base, only if what is staged is what was there."""
    raw = run(cwd, "diff", "--raw", "--no-abbrev", "--no-renames", "-z").stdout.split("\0")  # ":100644 100644 <sha> <sha> M", name, ...
    rows = [(info.split(), name) for info, name in zip(raw[::2], raw[1::2])]
    saved = {name: row[2] for row, name in rows if row[4] == "M" and row[0] == f":{row[1]}" and row[1].startswith("100") and (cwd / name).is_file()}
    if not saved:
        return set()
    same = {name for name, sha in saved.items() if _blob((cwd / name).read_bytes(), sha) == sha}
    if rest := [name for name in saved if name not in same]:
        with tempfile.TemporaryDirectory(prefix="flock-", ignore_cleanup_errors=True) as tmp:
            run(cwd, "checkout-index", "-q", "-z", "--stdin", f"--prefix={Path(tmp).as_posix()}/", check=False, input="\0".join([*rest, ""]))
            same |= {n for n in rest if (Path(tmp) / n).is_file() and filecmp.cmp(Path(tmp) / n, cwd / n, shallow=False)}
    return same - set(run(cwd, "diff", "--cached", "--name-only", "--no-renames", "-z", base).stdout.split("\0")) if same and base else same


def _blob(data: bytes, like: str) -> str:
    """The name that Git gives to these bytes, without filters, in a repository that uses names like this one."""
    return hashlib.new("sha1" if len(like) == 40 else "sha256", b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def changed_files(cwd: Path, base: str) -> list[str]:
    """Every path that differs from base, committed or not, including untracked files."""
    tracked = run(cwd, "diff", "--name-only", "--no-renames", "-z", base).stdout.split("\0")
    untracked = run(cwd, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0")
    return sorted({p for p in (*tracked, *untracked) if p} - untouched(cwd, base))


def buried(cwd: Path, base: str) -> list[str]:
    """Submodules with work that would go away with this folder: a commit here only keeps the number of a commit of theirs.
    In one that was not brought, which is how they are in a new worktree, Git does not even see the files."""
    found, rules = [], ["--exclude-standard", "-X", str(Path(out(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "info" / "exclude")]
    for row in run(cwd, "ls-files", "--stage", "-z").stdout.split("\0"):
        folder = cwd / (name := row.partition("\t")[2])
        if not row.startswith("160000 ") or not folder.is_dir():
            continue
        if not (folder / ".git").exists():
            lost = any(folder.iterdir())
        elif not (lost := not ok(folder, "diff", "--quiet", "HEAD") or bool(out(folder, "ls-files", "--others", *rules))):
            now = head(folder)
            lost = now != run(cwd, "rev-parse", "-q", "--verify", f"{base}:{name}", check=False).stdout.strip() and bool(out(folder, "rev-list", "-1", now, "--not", "--remotes"))
        found += [name] if lost else []
    return found


def snapshot_diff(cwd: Path, base: str, *paths: str, context: int = 3) -> str:
    """Diff against base with untracked files included. Only marks them as intent-to-add."""
    # A repository inside this one is listed as a folder. One without commits makes Git refuse, now or at the diff, and all the rest is not seen.
    others = run(cwd, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0")
    inner = [f":(exclude,literal){name}" for name in others if name.endswith("/")]
    run(cwd, "add", "--intent-to-add", "--all", "--", ".", *inner, check=False)
    text = run(cwd, "diff", f"-U{context}", "--no-color", "--no-ext-diff", *PREFIXES, base, "--", *(paths or (".",)), *inner).stdout
    if skip := {f"diff --git a/{name} b/{name}" for name in untouched(cwd, base)}:  # They may be too many to name them in an order.
        text = "".join(part for part in re.split(r"(?m)^(?=diff --git )", text) if part.partition("\n")[0] not in skip)
    return text


def conflicts(cwd: Path) -> list[str]:
    return [p for p in run(cwd, "diff", "--name-only", "--diff-filter=U", "-z").stdout.split("\0") if p]


def identity(cwd: Path) -> list[str]:
    """What Git needs to sign a commit when the person has not said who they are. Half an answer is not enough for it."""
    missing = [(key, value) for key, value in (("user.name", "Flock"), ("user.email", "flock@localhost")) if not run(cwd, "config", key, check=False).stdout.strip()]
    return [word for key, value in missing for word in ("-c", f"{key}={value}")]


def signing(cwd: Path, *args: str, input: str | None = None, hooks: bool = False) -> subprocess.CompletedProcess:
    """An order that makes a commit. If the person signs theirs and it cannot be done now, it is made without a signature."""
    done = run(cwd, *identity(cwd), *args, check=False, input=input, hooks=hooks)
    if done.returncode and not conflicts(cwd) and out(cwd, "config", "--type=bool", "--default=false", "--get", "commit.gpgsign") == "true":
        if args[0] == "merge":
            run(cwd, "merge", "--abort", check=False)
        done = run(cwd, "-c", "commit.gpgsign=false", *identity(cwd), *args, check=False, input=input, hooks=hooks)
    return done


def stage(cwd: Path) -> None:
    """Everything that somebody has changed in the worktree."""
    names = "\0".join([".", *(f":(exclude,literal){name}" for name in untouched(cwd))])
    # core.safecrlf warns a person who can still think it over. Here it would only stop the work.
    run(cwd, "-c", "core.safecrlf=false", "add", "--all", "--pathspec-from-file=-", "--pathspec-file-nul", input=names)


def commit_all(cwd: Path, message: str) -> str | None:
    """Commit everything in the worktree. Returns the new sha, or None if there was nothing to commit."""
    stage(cwd)
    merging = ok(cwd, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    if not merging and ok(cwd, "diff", "--cached", "--quiet"):
        return None
    done = signing(cwd, "commit", "--no-verify", "-q", "-F", "-", input=message)
    if done.returncode:
        raise GitError(f"git commit: {(done.stderr or done.stdout).strip()[:400]}")
    return head(cwd)
