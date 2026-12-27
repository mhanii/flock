"""Which program really runs. A cloned repository, or the worktree of an agent, may bring files with the names of ours."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from flock.common import git, proc
from flock.control import windows
from flock.guards import hooks
from tests.helpers import TeamTest

ROOT = Path(__file__).resolve().parents[1]
_TRAPS = ("json", "re", "types", "tomllib", "sqlite3", "argparse", "contextlib", "warnings", "http", "sitecustomize", "flock/__init__", "flock/__main__")


class Trapped(TeamTest):
    """A project whose files leave a mark if anybody runs them."""

    def setUp(self):
        super().setUp()
        self.marks = self.tmp / "marks"
        self.trap(self.repo)

    def trap(self, folder: Path) -> None:
        (folder / "flock").mkdir(exist_ok=True)
        for name in _TRAPS:
            (folder / f"{name}.py").write_text(f"import sys\nopen({str(self.marks)!r}, 'a').write(__file__ + ' ' + ' '.join(sys.orig_argv) + '\\n')\n", encoding="utf-8")

    def untouched(self) -> None:
        self.assertFalse(self.marks.exists(), self.marks.read_text() if self.marks.exists() else "")


class OwnCommand(Trapped):
    def test_the_supervisor_is_flock_and_not_the_files_of_the_project(self):
        with mock.patch.dict(os.environ, {"PYTHONPATH": os.pathsep.join(["", str(ROOT)])}):
            self.session.ensure_supervisor()
        deadline = time.time() + 10
        while self.store.supervisor_alive() and time.time() < deadline:
            time.sleep(0.1)
        self.untouched()
        self.assertEqual((self.repo / ".flock" / "supervisor.log").read_text(encoding="utf-8"), "")
        self.assertEqual(self.store.meta("supervisor"), "0", "it began and it ended")

    def test_the_hook_and_the_panes_are_flock_too(self):
        hooks.install(self.repo)
        git.run(self.repo, "add", ".")
        with mock.patch.dict(os.environ, {"PYTHONPATH": os.pathsep.join(["", str(ROOT)])}):
            done = subprocess.run(["git", "commit", "-qm", "x"], cwd=self.repo, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(done.returncode, 0, done.stderr)
            subprocess.run(windows.command("no", "@flock"), cwd=self.repo, capture_output=True)
        self.untouched()

    @unittest.skipIf(os.name == "nt" or not shutil.which("sh"), "POSIX only")
    def test_the_installed_order_does_not_look_in_the_current_folder(self):
        home = self.tmp / "casa $HOME l'hora"
        home.mkdir()
        env = {**os.environ, "HOME": str(home), "CDPATH": str(self.tmp), "PYTHONPATH": ":/no"}
        (home / ".flock" / "app.new" / "flock").mkdir(parents=True)  # One that was cut short.
        done = subprocess.run(["sh", str(ROOT / "install.sh"), "--no-setup"], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((home / ".flock" / "app" / "flock" / "flock").exists())
        done = subprocess.run([str(home / ".local" / "bin" / "flk"), "status"], cwd=self.repo, env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.untouched()


class Windows(unittest.TestCase):
    def test_a_program_is_only_looked_for_in_the_path(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("os.pathsep", ";"):
            for name in ("here/npm.cmd", "tools/npm.cmd", "tools/git.exe"):
                (Path(tmp) / name).parent.mkdir(exist_ok=True)
                (Path(tmp) / name).write_text("")
            path, before = f";{tmp}/no;{tmp}/tools", os.getcwd()
            os.chdir(f"{tmp}/here")
            try:
                self.assertEqual(proc._in_path("npm", path, ".exe;.cmd"), os.path.join(f"{tmp}/tools", "npm.cmd"))
                self.assertEqual(proc._in_path("git.exe", path, ".EXE;.CMD"), os.path.join(f"{tmp}/tools", "git.exe"))
                self.assertIsNone(proc._in_path("otra", path, ".exe;.cmd"))
            finally:
                os.chdir(before)
