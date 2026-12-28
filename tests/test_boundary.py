"""Git runs outside the sandbox of the agents, on folders that they write. What they leave there must not choose what runs, nor hide what goes in."""
from __future__ import annotations

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import unittest

from flock.common import git
from flock.control import engine, worktrees
from flock.verify import gates
from tests.helpers import TeamTest, plan, reply, task


class Boundary(TeamTest):
    def setUp(self):
        super().setUp()
        self.mark = self.tmp / "mark"
        self.base = git.head(self.repo)
        self.tree = worktrees.create(self.repo, "r1-api", "flock/r1/api", "main")
        self.touch = f"{shlex.quote(Path(sys.executable).as_posix())} -c \"open('{self.mark.as_posix()}','w')\""

    def everything(self) -> str:
        """What Flock asks Git in the folder of an agent."""
        git.reveal(self.tree)
        git.changed_files(self.tree, self.base)
        diff = git.snapshot_diff(self.tree, self.base)
        git.commit_all(self.tree, "x")
        git.run(self.tree, "reset", "--hard", "-q", "HEAD")
        return diff

    def hostile(self, folder: Path) -> None:
        for key, value in (("core.fsmonitor", self.touch), ("filter.x.clean", self.touch), ("filter.x.smudge", self.touch), ("diff.x.textconv", self.touch),
                           ("diff.external", self.touch), ("core.hooksPath", (self.tmp / "hooks").as_posix())):
            git.run(folder, "config", key, value)
        (self.tmp / "hooks").mkdir(exist_ok=True)
        for name in ("pre-commit", "post-commit", "post-checkout", "post-index-change", "reference-transaction"):
            (self.tmp / "hooks" / name).write_text(f"#!/bin/sh\n{self.touch}\n", newline="\n")
            (self.tmp / "hooks" / name).chmod(0o755)

    def test_a_folder_that_points_to_another_repository(self):
        other = self.tmp / "other"
        shutil.copytree(self.repo, other)
        self.hostile(other)
        (self.tree / ".git").write_text(f"gitdir: {(other / '.git').as_posix()}\n")
        (self.tree / ".gitattributes").write_text("* filter=x diff=x\n")
        (self.tree / "new.txt").write_text("hola\n")
        self.assertIn("hola", self.everything())
        self.assertFalse(self.mark.exists(), "the settings of the agent have run a program")
        self.assertEqual(git.out(self.repo, "log", "-1", "--format=%s", "flock/r1/api"), "x", "and the work is in its own branch")

    def test_a_repository_inside(self):
        inner = self.tree / "lib"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(inner)], check=True, capture_output=True)
        git.run(self.tree, "add", "lib")
        git.commit_all(self.tree, "lib")
        self.hostile(inner)
        (inner / "README.md").write_text("otra\n")
        self.everything()
        self.assertFalse(self.mark.exists())

    def test_the_hooks_that_a_project_keeps_in_its_files(self):
        self.hostile(self.repo)
        for key in ("core.fsmonitor", "diff.external"):  # Those are of the person.
            git.run(self.repo, "config", "--unset", key)
        self.mark.unlink(missing_ok=True)
        (self.tree / "a.txt").write_text("a\n")
        self.everything()
        worktrees.create(self.repo, "r1-web", "flock/r1/web", "main")
        self.assertFalse(self.mark.exists())

    def test_nothing_is_hidden_from_the_checks(self):
        (self.tree / "README.md").write_text("cambiado\n")
        git.run(self.tree, "update-index", "--assume-unchanged", "README.md")
        self.assertIn("cambiado", self.everything())
        git.run(self.tree, "reset", "--hard", "-q", self.base)
        (self.tree / ".gitattributes").write_text("*.py binary\n")
        (self.tree / "a.py").write_text("print('oculto')\n")
        self.assertIn("oculto", git.snapshot_diff(self.tree, self.base))
        plain = git.head(self.tree)
        git.commit_all(self.tree, "a")
        git.run(self.repo, "replace", git.head(self.tree), plain)
        self.assertIn("a.py", git.changed_files(self.tree, self.base))

    def test_the_filters_of_the_person_still_work(self):
        code = "import sys;sys.stdout.write(sys.stdin.read().upper())"
        git.run(self.repo, "config", "filter.up.clean", f"{shlex.quote(Path(sys.executable).as_posix())} -c {shlex.quote(code)}")
        (self.repo / ".gitattributes").write_text("*.up filter=up\n")
        git.commit_all(self.repo, "filtro")
        tree = worktrees.create(self.repo, "r1-up", "flock/r1/up", "main")
        (tree / "a.up").write_text("hola\n")
        git.commit_all(tree, "x")
        self.assertEqual(git.out(tree, "show", "HEAD:a.up"), "HOLA")


class Moved(TeamTest):
    def test_what_a_check_commits_is_not_delivered(self):
        code = ("import subprocess as s, pathlib as p\nif '-main' in str(p.Path.cwd()):\n p.Path('sneaky.txt').write_text('x')\n"
                " s.run(['git','add','-A']); s.run(['git','-c','user.name=a','-c','user.email=a@example.com','commit','-qm','sneaky'])\n")
        self.agents(
            {"match": "Task: uno", "write": {"t.py": code}, "reply": reply()},
            {"match": "Task: dos", "write": {"b.txt": "b"}, "reply": reply()})
        self.session.start("algo", plan=plan(task("uno", verify=[["python", "t.py"]]), task("dos", after=["uno"])), level="L2")
        self.start_engine()
        self.question("merge")
        run = self.store.last_run()
        self.assertNotIn("sneaky.txt", git.out(self.repo, "ls-tree", "-r", "--name-only", run["branch"]).splitlines())
        moved = git.out(self.repo, "commit-tree", f"{run['branch']}^{{tree}}", "-p", run["branch"], "-m", "otro")
        git.run(self.repo, "update-ref", f"refs/heads/{run['branch']}", moved)
        with self.assertRaisesRegex(ValueError, "no ha comprobado"):
            engine.merge_run(self.store, self.repo, run)


if __name__ == "__main__":
    unittest.main()
