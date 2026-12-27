"""Repositories in the state in which people really have them."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from flock.common import git, paths, proc
from flock.control import engine, worktrees
from flock.guards import hooks
from tests.helpers import TeamTest, plan, reply, task


class Environment(TeamTest):
    """Flock started by Git itself: an alias, a hook, `rebase --exec`."""

    def test_an_alias_in_a_linked_worktree_does_not_touch_the_repo_of_the_person(self):
        tree = worktrees.create(self.repo, "x", "flock/x", "HEAD")
        (self.repo / "README.md").write_text("sin guardar\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.repo / ".git"), "GIT_WORK_TREE": str(self.repo), "GIT_INDEX_FILE": str(self.repo / ".git" / "index")}):
            (tree / "a.txt").write_text("a", encoding="utf-8")
            git.commit_all(tree, "del agente")
            git.run(tree, "reset", "--hard", "-q")
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "sin guardar\n")
        self.assertEqual(git.out(self.repo, "log", "--format=%s", "main"), "inicio")
        self.assertEqual(git.out(tree, "log", "-1", "--format=%s"), "del agente")

    def test_the_agents_and_the_checks_do_not_inherit_it_either(self):
        tree = worktrees.create(self.repo, "x", "flock/x", "HEAD")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.repo / ".git"), "GIT_AUTHOR_DATE": "@1 +0000", "GIT_AUTHOR_NAME": "Ana"}):
            found = proc.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=tree, timeout=30)
            env = proc.clean_env()
        self.assertEqual(found.output.strip(), "flock/x")
        self.assertNotIn("GIT_AUTHOR_DATE", env)
        self.assertEqual(env["GIT_AUTHOR_NAME"], "Ana")  # Who they are is theirs to say.

    def test_what_changes_the_answers_of_git_is_not_inherited(self):
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        (self.repo / "inner").mkdir()
        git.run(self.repo / "inner", "init", "-q")
        with mock.patch.dict(os.environ, {"GIT_LITERAL_PATHSPECS": "1", "GIT_EXTERNAL_DIFF": "false", "GIT_DIFF_OPTS": "-u0", "GIT_TRACE": "1"}):
            self.assertIn("+a", git.snapshot_diff(self.repo, "HEAD"))
            self.assertIn("a.txt", git.out(self.repo, "diff"))
            with self.assertRaisesRegex(git.GitError, "^git show nada: fatal"):
                git.run(self.repo, "show", "nada")

    def test_the_hook_looks_at_what_is_being_committed(self):
        """With -a or with a name, Git gives the hook an index of its own."""
        hooks.install(self.repo)
        key = "ghp_" + "a1B2" * 9
        linked = self.tmp / "otra"
        git.run(self.repo, "worktree", "add", "-q", "-b", "otra", str(linked))

        def commit(where: Path, *args: str) -> int:
            return subprocess.run(["git", "commit", "-q", "-m", "x", *args], cwd=where, capture_output=True).returncode
        for root in (self.repo, linked):
            (root / "sub").mkdir()
            for name in ("README.md", "sub/b.txt"):
                (root / name).write_text("bien\n", encoding="utf-8")
            git.run(root, "add", ".")
            self.assertEqual(commit(root), 0)
            (root / "sub" / "b.txt").write_text(key + "\n", encoding="utf-8")
            self.assertEqual(commit(root, "-a"), 1)
            self.assertEqual(commit(root / "sub", "b.txt"), 1)
            git.run(root, "add", ".")
            (root / "README.md").write_text("otra vez\n", encoding="utf-8")
            self.assertEqual(commit(root, "README.md"), 0)  # The key is prepared, but it is not in this commit.
            self.assertEqual(commit(root / "sub"), 1)
