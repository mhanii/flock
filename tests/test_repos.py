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
from flock.verify import gates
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


class NamesTest(TeamTest):
    """Odd names, links and kinds of file."""

    def finished(self, change) -> dict:
        """A job with its work on its branch, ready to be merged. `change` receives the folder where it is done."""
        run = self.store.run(self.session.start("algo", single={"key": "uno", "title": "Uno", "what": "algo"}))
        tree = self.idle_engine()._integration(run)
        change(tree)
        git.run(tree, "add", "--all", "--force")
        git.run(tree, "commit", "-q", "-m", "trabajo")
        return self.store.run(run["id"])

    def merge(self, run: dict) -> str:
        return engine.merge_run(self.store, self.repo, run)

    def ignore(self, *rules: str) -> None:
        with (self.repo / ".git" / "info" / "exclude").open("a") as f:
            f.write("\n".join(("", *rules, "")))

    def test_a_merge_never_writes_over_what_git_ignores(self):
        def work(tree):
            (tree / "notas [1].txt").write_text("del agente\n")
            (tree / "datos").mkdir()
            (tree / "datos" / "x").write_text("del agente\n")
            (tree / "salida").write_text("del agente\n")
        run = self.finished(work)
        self.ignore("notas*", "datos", "*.local")
        (self.repo / "salida").mkdir()
        mine = [self.repo / "notas [1].txt", self.repo / "datos", self.repo / "salida" / "a.local"]
        for left in range(len(mine), 0, -1):
            for file in mine[:left]:
                file.write_text("mío\n")
            with self.assertRaisesRegex(ValueError, "la fusión los borraría"):
                self.merge(run)
            self.assertEqual([f.read_text() for f in mine[:left]], ["mío\n"] * left)
            mine[left - 1].unlink()
        self.merge(run)
        self.assertEqual((self.repo / "notas [1].txt").read_text(), "del agente\n")

    @unittest.skipUnless(sys.platform == "linux", "only Linux takes names that are not UTF-8")
    def test_nor_over_an_ignored_file_whose_name_is_not_utf8(self):
        name = os.fsdecode(b"a\xf1o.txt")
        run = self.finished(lambda tree: (tree / name).write_text("del agente\n"))
        self.ignore("*.txt")
        (self.repo / name).write_text("mío\n")
        with self.assertRaisesRegex(ValueError, "la fusión los borraría: a\ufffdo.txt"):
            self.merge(run)
        self.assertEqual((self.repo / name).read_text(), "mío\n")

    def test_nor_over_a_change_that_git_was_told_not_to_look_at(self):
        run = self.finished(lambda tree: (tree / "README.md").write_text("del agente\n"))
        git.run(self.repo, "update-index", "--assume-unchanged", "README.md")
        (self.repo / "README.md").write_text("mío\n")
        with self.assertRaisesRegex(ValueError, "la fusión los borraría: README.md"):
            self.merge(run)
        self.assertEqual((self.repo / "README.md").read_text(), "mío\n")
        (self.repo / "README.md").write_text("hola\n")
        self.merge(run)
        self.assertEqual((self.repo / "README.md").read_text(), "del agente\n")

    def test_a_clash_is_seen_whatever_the_name_and_even_if_the_file_was_moved(self):
        odd = 'año "1"\t[x].md' if os.name != "nt" else "año [x].md"
        (self.repo / odd).write_text("uno\n")
        git.commit_all(self.repo, "otro")
        run = self.finished(lambda tree: ((tree / odd).write_text("dos\n"), (tree / "README.md").rename(tree / "LEEME.md")))
        for name, was in ((odd, "uno\n"), ("README.md", "hola\n")):
            (self.repo / name).write_text("mío\n")
            with self.assertRaises(ValueError) as said:
                self.merge(run)
            self.assertEqual(str(said.exception), f"Tienes cambios sin guardar en archivos que se van a fusionar: {name}")
            (self.repo / name).write_text(was)
        self.merge(run)

    def test_what_is_staged_is_named_before_git_refuses(self):
        run = self.finished(lambda tree: (tree / "README.md").write_text("dos\n"))
        (self.repo / "mío.txt").write_text("mío\n")
        git.run(self.repo, "add", "mío.txt")
        with self.assertRaisesRegex(ValueError, "preparados con git add y sin guardar: mío.txt"):
            self.merge(run)
        self.assertIn("A  mío.txt", git.out(self.repo, "status", "--short"))
