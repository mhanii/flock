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
        for flag in ("--skip-worktree", "--assume-unchanged"):
            self.hidden(run, flag)
        self.merge(run)
        self.assertEqual((self.repo / "README.md").read_text(), "del agente\n")

    def hidden(self, run: dict, flag: str) -> None:
        git.run(self.repo, "update-index", flag, "README.md")
        (self.repo / "README.md").write_text("mío\n")
        with self.assertRaisesRegex(ValueError, "la fusión los borraría: README.md"):
            self.merge(run)
        self.assertEqual((self.repo / "README.md").read_text(), "mío\n")
        (self.repo / "README.md").write_text("hola\n")
        git.run(self.repo, "update-index", flag.replace("--", "--no-"), "README.md")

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


REFUSES = "grep -q '^feat' \"$1\" || { echo 'mensaje no convencional' >&2; exit 1; }"


class Hooks(TeamTest):
    """Husky, commitlint, lefthook, pre-commit or Git LFS, with a relative core.hooksPath that every folder shares."""

    accounts = {"uno": {"tool": "mock"}}

    def husky(self, **scripts: str) -> None:
        folder = self.repo / ".husky"
        folder.mkdir(exist_ok=True)
        for name, text in scripts.items():
            hook = folder / name.replace("_", "-")
            hook.write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8", newline="\n")
            hook.chmod(0o755)
        git.commit_all(self.repo, "chore: hooks")
        git.run(self.repo, "config", "core.hooksPath", ".husky")

    def finished(self) -> dict:
        """A job with two tasks, ready to be merged."""
        hooks.exclude_runtime_files(self.repo)
        self.session.start("algo", level="L2", plan=plan(task("a"), task("b", after=["a"])))
        self.start_engine()
        self.question("merge")
        return self.store.last_run()

    def test_the_work_of_the_team_does_not_go_through_the_hooks_of_the_person(self):
        """Each of these stopped the first task with an internal error, and "reintentar" did the same again."""
        self.husky(commit_msg=REFUSES, pre_merge_commit="exit 1", prepare_commit_msg="exit 1", post_checkout="echo x > generado.txt; exit 1",
                   post_commit="echo x > generado.txt", reference_transaction="exit 1")
        run = self.finished()
        self.assertEqual((self.on_branch("a.txt"), self.on_branch("b.txt")), ("Contenido de a\n", "Contenido de b\n"))
        self.assertFalse(git.ok(self.repo, "cat-file", "-e", f"{run['branch']}:generado.txt"), "it is not the work of an agent")

    def test_the_merge_into_their_branch_does_and_says_what_to_do_if_one_refuses(self):
        run = self.finished()
        self.husky(commit_msg=REFUSES)
        before = git.head(self.repo)
        with self.assertRaisesRegex(ValueError, f"(?s)no se ha cambiado nada.*mensaje no convencional.*git merge --no-verify {run['branch']}"):
            self.session.merge()
        self.assertEqual((git.head(self.repo), git.changed_files(self.repo, "HEAD")), (before, []))
        git.run(self.repo, "merge", "--no-verify", "-q", "--no-edit", run["branch"])
        self.session.merge()
        self.assertEqual(self.store.last_run()["status"], "merged")


class RepositoryLayouts(TeamTest):
    def other(self, name: str = "other", text: str = "hola\n") -> Path:
        """Another repository, with one file."""
        folder = self.tmp / name
        folder.mkdir()
        git.run(folder, "init", "-q", "-b", "main")
        (folder / "a.txt").write_text(text, encoding="utf-8")
        git.commit_all(folder, "inicio")
        return folder

    def with_submodule(self) -> None:
        git.run(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(self.other()), "libs/other")
        git.commit_all(self.repo, "submódulo")

    def rules(self, tree: Path) -> list[str]:
        return [i["rule"] for i in gates.guard(tree, "HEAD", {}, git.changed_files(tree, "HEAD"))["issues"]]

    def test_what_is_written_in_a_submodule_does_not_vanish(self):
        """A new worktree has its folder empty. Git does not see what is put there, and the task ended as done without it."""
        self.with_submodule()
        self.agents({"match": "Task: a", "write": {"libs/other/new.txt": "trabajo\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.assertIn("guard.submodule libs/other", self.question("stalled")["text"])

    def test_a_commit_that_only_exists_in_a_submodule_is_not_delivered(self):
        """It goes away with the folder of the task, and the person was left with a number that leads nowhere."""
        self.with_submodule()
        inner = self.repo / "libs" / "other"
        self.assertEqual(self.rules(self.repo), [])
        (inner / "__pycache__").mkdir()
        (inner / "__pycache__" / "a.pyc").write_text("x", encoding="utf-8")
        hooks.exclude_runtime_files(self.repo)
        self.assertEqual(self.rules(self.repo), [])
        (inner / "a.txt").write_text("otra cosa\n", encoding="utf-8")
        self.assertEqual(self.rules(self.repo), ["guard.submodule"])
        git.run(inner, *git.identity(inner), "commit", "-qam", "mío")
        self.assertEqual(self.rules(self.repo), ["guard.submodule"])
        git.run(inner, "update-ref", "refs/remotes/origin/main", "HEAD")  # As a push does.
        self.assertEqual(self.rules(self.repo), [])


class LineEndings(TeamTest):
    """Text saved with CRLF before somebody wrote `*.txt text`. Git calls those files modified, and nobody has touched them."""

    def setUp(self):
        super().setUp()
        hooks.exclude_runtime_files(self.repo)
        git.run(self.repo, "config", "core.autocrlf", "false")  # Git for Windows brings it on, and would save them without the CR.
        for name in ("a.txt", "b.txt"):
            (self.repo / name).write_bytes(b"uno\r\ndos\r\n")
        git.commit_all(self.repo, "crlf")
        (self.repo / ".gitattributes").write_text("*.txt text\n", encoding="utf-8")
        git.run(self.repo, "add", ".gitattributes")
        git.run(self.repo, "commit", "-qm", "atributos")

    def noisy(self, tree: Path) -> None:
        for name in ("a.txt", "b.txt"):  # What an editor, a copy or an install does to the date of a file is enough.
            os.utime(tree / name, (1, 1))
        self.assertIn("a.txt", git.out(tree, "diff", "--name-only"), "Git calls it modified")

    def test_what_nobody_touched_is_not_a_change(self):
        self.noisy(self.repo)
        self.assertEqual(git.changed_files(self.repo, "HEAD"), [])
        self.assertEqual(git.snapshot_diff(self.repo, "HEAD"), "")
        (self.repo / "a.txt").write_bytes(b"uno\r\ntres\r\n")
        self.assertEqual(git.changed_files(self.repo, "HEAD"), ["a.txt"])
        git.commit_all(self.repo, "solo a")
        self.assertEqual(git.out(self.repo, "show", "--name-only", "--format=", "HEAD"), "a.txt")

    def test_nor_does_it_stop_the_merge_of_the_person(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "nuevo\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.txt"])))
        self.start_engine()
        self.question("merge")
        self.noisy(self.repo)
        (self.repo / "a.txt").write_bytes(b"mio\r\n")
        with self.assertRaisesRegex(ValueError, "cambios sin guardar.*: a.txt$"):
            self.session.merge()
        self.assertEqual((self.repo / "a.txt").read_bytes(), b"mio\r\n")
        (self.repo / "a.txt").write_bytes(b"uno\r\ndos\r\n")
        self.noisy(self.repo)
        self.session.merge()
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "nuevo\n")
        self.assertEqual((self.repo / "b.txt").read_bytes(), b"uno\r\ndos\r\n")
        self.assertEqual(git.out(self.repo, "diff", "--name-only", f"{self.store.last_run()['base_sha']}", "HEAD"), "a.txt")

    def test_a_warning_about_line_endings_does_not_stop_a_commit(self):
        git.run(self.repo, "config", "core.safecrlf", "true")
        git.run(self.repo, "config", "core.autocrlf", "input")
        (self.repo / "c.txt").write_bytes(b"uno\r\ndos\n")
        self.assertTrue(git.commit_all(self.repo, "c"))


class AgentsThatUseGit(TeamTest):
    """They are told not to, and they do. The work of each one must reach the branch all the same."""

    accounts = {key: {"tool": "mock"} for key in ("uno", "dos", "tres", "cuatro")}

    def test_whatever_they_do_their_work_is_delivered(self):
        """The first two ended as done with nothing delivered, and the rest stopped with an internal error."""
        me = ["git", "-c", "user.name=a", "-c", "user.email=a@example.com"]
        save = [[*me, "add", "-A"], [*me, "commit", "-qm", "x"]]
        lose = [sys.executable, "-c", "import os; os.remove('.git')"]
        cases = {"switch": [[*me, "checkout", "-q", "-b", "otra"], *save], "detach": [[*me, "checkout", "-q", "--detach"], *save],
                 "rename": [[*me, "branch", "-m", "otronombre"]], "unlink": [lose], "init": [lose, ["git", "init", "-q"], *save],
                 "forget": [lose, ["git", "-C", str(self.repo), "worktree", "prune"]],
                 "hide": [[*me, "update-index", "--skip-worktree", "README.md"], [*me, "update-index", "--assume-unchanged", "README.md"]],
                 "stash": [[*me, "stash", "-u"]]}
        write = {key: {f"{key}.txt": key} for key in cases} | {"hide": {"hide.txt": "hide", "README.md": "cambiado\n"}}
        self.agents({"match": "git stash pop", "run": [["git", "stash", "pop"]], "reply": reply()},
                    *({"match": f"Task: {key}\\b", "write": write[key], "run": run, "reply": reply()} for key, run in cases.items()))
        self.session.start("x", level="L2", plan=plan(*(task(key, scope=list(write[key])) for key in cases)))
        self.start_engine()
        self.question("merge")
        self.assertEqual({key: git.run(self.repo, "show", f"{self.store.last_run()['branch']}:{key}.txt", check=False).stdout for key in cases}, {key: key for key in cases})
        self.assertEqual(self.on_branch("README.md"), "cambiado\n")
        self.assertEqual(git.out(self.repo, "stash", "list"), "")

    def test_a_home_that_is_a_repository_is_not_touched(self):
        """Many people keep theirs in Git. Without its .git file, what was run in the folder of a task went up to it."""
        git.run(self.tmp, "init", "-q")
        tree = worktrees.create(self.repo, "x", "flock/x", "HEAD")
        (tree / ".git").unlink()
        self.assertFalse(git.ok(tree, "rev-parse", "HEAD"))
        (tree / "a.txt").write_text("a", encoding="utf-8")
        worktrees.settle(self.repo, tree, "flock/x")
        self.assertEqual(git.changed_files(tree, "HEAD"), ["a.txt"])
