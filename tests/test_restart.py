"""A supervisor that is killed at any point, and the one that comes after. Real processes, killed for real."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest

from flock.common import git
from flock.control import mail
from tests.helpers import TeamTest, plan, reply, running, task

ROOT = Path(__file__).resolve().parents[1]
LINUX = sys.platform == "linux"
# A supervisor that dies the nth time that one function begins or ends with `having` in its arguments.
SUPERVISOR = """
import importlib, os, signal, sys
from pathlib import Path
from flock.control.session import Session
_, repo, target, when, nth, having = sys.argv
if target:
    module, _, path = target.partition(":")
    *middle, name = path.split(".")
    owner = importlib.import_module(module)
    for m in middle:
        owner = getattr(owner, m)
    real, seen = getattr(owner, name), []
    def fatal(*args, **options):
        mine = having in repr(args[1:] if middle else args)
        if mine:
            seen.append(1)
        last = mine and len(seen) == int(nth)
        if last and when == "before":
            os.kill(os.getpid(), signal.SIGKILL)
        out = real(*args, **options)
        if last:
            os.kill(os.getpid(), signal.SIGKILL)
        return out
    setattr(owner, name, fatal)
Session(Path(repo)).supervise()
"""
ENGINE = "flock.control.engine:"
LINES = "".join(f"x{n} = {n}\n" for n in range(30))  # Enough for the final review to look at it.


class Restart(TeamTest):
    settings = {"critic": {"mode": "final"}}

    def launch(self, target: str = "", when: str = "after", nth: int = 1, having: str = "") -> subprocess.Popen:
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        child = subprocess.Popen([sys.executable, "-c", SUPERVISOR, str(self.repo), target, when, str(nth), having], env=env,
                                 stdout=subprocess.DEVNULL, stderr=(self.tmp / "stderr").open("wb"))
        self.addCleanup(lambda: child.poll() is None and (child.kill(), child.wait()))
        return child

    def dies(self, target: str, when: str = "after", nth: int = 1, having: str = "") -> None:
        self.assertEqual(self.launch(target, when, nth, having).wait(60), -signal.SIGKILL, (self.tmp / "stderr").read_text())

    def works(self) -> None:
        """Another one starts and does all that it can without the person."""
        self.assertEqual(self.launch().wait(60), 0, (self.tmp / "stderr").read_text())

    def two_jobs(self, *, size: str | None = "full", verify=(("python", "-c", "open('a.py').read()"),)) -> None:
        self.agents(
            {"match": "Goal:\nsegundo", "reply": plan(task("c"))},
            {"match": "Goal:\nprimero", "reply": plan(task("a", verify=verify), task("b", after=["a"], verify=[["python", "-c", "import a, b"]]))},
            {"match": "Task: a", "write": {"a.py": LINES}, "reply": reply(messages=[{"to": "b", "type": "request", "text": "CLAVE"}])},
            {"match": "Task: b.*CLAVE", "write": {"b.py": LINES}, "reply": reply()},
            {"match": "Task: b \\(continued", "write": {"b.py": LINES}, "reply": reply()},
            {"match": "Task: b", "reply": reply("blocked", "me falta la clave")},
            {"match": "Task: c", "write": {"c.py": LINES}, "reply": reply()},
            {"match": "You review", "reply": {"verdict": "PASS", "summary": "bien", "issues": []}})
        (self.repo / ".gitignore").write_text(".flock\n__pycache__\n")
        git.commit_all(self.repo, "ignorar")
        self.first = self.session.start("primero", level="L2", size=size)
        self.second = self.session.start("segundo", level="L2", size="full")

    def seen(self) -> str:
        return "\n".join(f"{e['kind']}: {e['text']}" for e in self.store.all("SELECT * FROM events ORDER BY id")) + (self.tmp / "stderr").read_text()

    def check_review(self, run_id: str, *files: str) -> None:
        run = self.store.run(run_id)
        self.assertEqual(run["status"], "review", self.seen())
        self.assertEqual([q["kind"] for q in mail.open_questions(self.store)], ["merge"], self.seen())
        self.assertEqual({t["status"] for t in self.store.tasks(run_id)}, {"done"})
        self.assertEqual(git.out(self.repo, "diff", "--name-only", run["base_sha"], run["branch"]).split(), list(files))
        for name in files:
            self.assertEqual(self.on_branch(name), LINES)

    def check_merged(self) -> None:
        self.assertEqual(self.store.run(self.first)["status"], "merged", self.seen())
        self.assertNotIn(self.first, git.out(self.repo, "worktree", "list") + git.out(self.repo, "branch", "--list"))
        self.assertEqual(git.out(self.repo, "log", "--format=%s", "--merges", "--first-parent").count("\n"), 0, "merged twice")
        self.assertEqual(git.out(self.repo, "status", "--porcelain"), "")
        self.check_review(self.second, "c.py")


@unittest.skipIf(os.name == "nt", "there is no SIGKILL")
class Merging(Restart):
    """The person says yes, and Flock dies while it does it."""

    def ready(self) -> None:
        self.two_jobs()
        self.works()
        self.check_review(self.first, "a.py", "b.py")
        self.session.answer("fusionar")

    def test_a_yes_is_not_lost(self):
        """It was marked as read before the merge began: the job stayed in review with no question left to answer."""
        self.ready()
        self.dies(ENGINE + "merge_run", "before")
        self.works()
        self.check_merged()

    def test_a_merge_that_was_made_and_not_noted_is_not_made_twice(self):
        self.ready()
        self.dies("flock.control.worktrees:merge", "after")
        self.works()
        self.check_merged()

    def test_what_it_was_tidying_up_is_not_left_behind(self):
        """The folders and branches of a job that was already merged stayed for ever."""
        self.ready()
        self.dies("flock.control.worktrees:remove", "after", 1)
        self.works()
        self.check_merged()


if __name__ == "__main__":
    unittest.main()
