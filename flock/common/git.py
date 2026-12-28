"""Thin wrapper over the git CLI. No shell, no interactive prompts, stable output."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import threading

from flock.common import proc

TIMEOUT_S = 600  # Far more than a large checkout takes. Past it, Git waits for something that will not come.
SIGNING_S = 120  # A key that asks for its password in a window, with nobody there.
PREFIXES = ("--src-prefix=a/", "--dst-prefix=b/")  # The person may have chosen others.


class GitError(RuntimeError):
    pass


def short(text: str) -> str:
    """What Git said, without its middle if it is long: the reason is often the last line."""
    text = text.strip()
    return text if len(text) <= 400 else f"{text[:200]} … {text[-200:]}"


def run(cwd: Path, *args: str, check: bool = True, input: str | None = None, timeout: float | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_EDITOR": "true"}
    argv = ["git", "-c", "core.quotepath=off", "-c", "core.longpaths=true", *args]
    late = []

    def stop() -> None:
        if child.returncode is None:
            late.append(f"stopped after {timer.interval:g}s without ending: a hook, a filter or a password may be waiting\n")
            proc.kill_tree(child)

    # Files instead of pipes: what a hook of the person leaves in the background keeps a pipe open, and we would wait for it.
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        given.write((input or "").encode())
        given.seek(0)
        child = subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=given, stdout=out, stderr=err,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        timer = threading.Timer(timeout or TIMEOUT_S, stop)  # wait(timeout) looks only now and then, and there are hundreds of these.
        timer.daemon = True
        timer.start()
        try:
            child.wait()
        except BaseException:
            proc.kill_tree(child)
            raise
        finally:
            timer.cancel()
        if late:
            timer.join()
        out.seek(0)
        err.seek(0)
        done = subprocess.CompletedProcess(argv, child.returncode, out.read().decode("utf-8", errors="replace"),
                                           "".join(late) + err.read().decode("utf-8", errors="replace"))
    if check and done.returncode:
        raise GitError(f"git {' '.join(args[:3])}: {short(done.stderr or done.stdout)}")
    return done


def out(cwd: Path, *args: str) -> str:
    return run(cwd, *args).stdout.strip()


def ok(cwd: Path, *args: str) -> bool:
    return run(cwd, *args, check=False).returncode == 0


def toplevel(cwd: Path) -> Path | None:
    """Main checkout of the repo, even when called from a linked worktree."""
    done = run(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
    if done.returncode:
        return None
    common = Path(done.stdout.strip())
    if module := run(common, "config", "--file", "config", "core.worktree", check=False).stdout.strip():  # A submodule.
        return (common / module).resolve()
    return common.parent if common.name == ".git" else common


def head(cwd: Path) -> str | None:
    done = run(cwd, "rev-parse", "--verify", "-q", "HEAD", check=False)
    return done.stdout.strip() or None


def changed_files(cwd: Path, base: str) -> list[str]:
    """Every path that differs from base, committed or not, including untracked files."""
    tracked = run(cwd, "diff", "--name-only", "--no-renames", "-z", base).stdout.split("\0")
    untracked = run(cwd, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0")
    return sorted({p for p in (*tracked, *untracked) if p})


def snapshot_diff(cwd: Path, base: str, *paths: str, context: int = 3) -> str:
    """Diff against base with untracked files included. Only marks them as intent-to-add."""
    # A repository inside this one is listed as a folder. One without commits makes Git refuse, now or at the diff, and all the rest is not seen.
    others = run(cwd, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0")
    inner = [f":(exclude,literal){name}" for name in others if name.endswith("/")]
    run(cwd, "add", "--intent-to-add", "--all", "--", ".", *inner, check=False)
    return run(cwd, "diff", f"-U{context}", "--no-color", "--no-ext-diff", *PREFIXES, base, "--", *(paths or (".",)), *inner).stdout


def conflicts(cwd: Path) -> list[str]:
    return [p for p in run(cwd, "diff", "--name-only", "--diff-filter=U", "-z").stdout.split("\0") if p]


def identity(cwd: Path) -> list[str]:
    """What Git needs to sign a commit when the person has not said who they are. Half an answer is not enough for it."""
    missing = [(key, value) for key, value in (("user.name", "Flock"), ("user.email", "flock@localhost")) if not run(cwd, "config", key, check=False).stdout.strip()]
    return [word for key, value in missing for word in ("-c", f"{key}={value}")]


def signing(cwd: Path, *args: str, input: str | None = None) -> subprocess.CompletedProcess:
    """An order that makes a commit. If the person signs theirs and it cannot be done now, it is made without a signature."""
    signs = out(cwd, "config", "--type=bool", "--default=false", "--get", "commit.gpgsign") == "true"
    done = run(cwd, *identity(cwd), *args, check=False, input=input, timeout=SIGNING_S if signs else None)
    if done.returncode and signs and not conflicts(cwd):
        if args[0] == "merge":
            run(cwd, "merge", "--abort", check=False)
        done = run(cwd, "-c", "commit.gpgsign=false", *identity(cwd), *args, check=False, input=input)
    return done


def commit_all(cwd: Path, message: str) -> str | None:
    """Commit everything in the worktree. Returns the new sha, or None if there was nothing to commit."""
    run(cwd, "add", "--all")
    merging = ok(cwd, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    if not merging and ok(cwd, "diff", "--cached", "--quiet"):
        return None
    # Flock has already run the guards; user hooks may need tools the worktree does not have.
    done = signing(cwd, "commit", "--no-verify", "-q", "-F", "-", input=message)
    if done.returncode:
        raise GitError(f"git commit: {short(done.stderr or done.stdout)}")
    return head(cwd)
