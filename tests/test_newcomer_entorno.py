"""The same orders in untidy places: one line that says what to do, and never a traceback."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import unittest

from flock.common import git, paths
from tests.helpers import TeamTest

ROOT = Path(__file__).resolve().parents[1]


class Places(TeamTest):
    def flk(self, *args: str, cwd: Path | None = None, code: int = 0, **options) -> str:
        env = {**os.environ, "PYTHONPATH": str(ROOT), "FLOCK_NO_GUI": "1", **options.pop("env", {})}
        done = subprocess.run([sys.executable, "-m", "flock", *args], cwd=cwd or self.repo, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=60, **options)
        said = done.stdout.decode("utf-8", "replace")
        self.assertEqual(done.returncode, code, said)
        self.assertNotIn("Traceback", said)
        return said

    def test_a_folder_that_holds_everything_is_not_a_project(self):
        home = self.tmp / "casa"
        home.mkdir()
        said = self.flk("init", cwd=home, code=1, env={"HOME": str(home), "USERPROFILE": str(home)})
        self.assertIn("no puede ser un proyecto", said)
        self.assertFalse((home / ".git").exists())

    def test_a_bare_repository(self):
        bare = self.tmp / "b.git"
        git.run(self.tmp, "init", "-q", "--bare", str(bare))
        self.assertIn("git clone", self.flk("status", cwd=bare, code=1))

    @unittest.skipIf(os.name == "nt", "Windows does not delete a folder in use")
    def test_a_folder_that_was_deleted(self):
        gone = self.tmp / "borrada"
        gone.mkdir()
        shell = f'cd "{gone}" && rmdir "{gone}" && exec "{sys.executable}" -m flock status'
        done = subprocess.run(["sh", "-c", shell], env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=60)
        self.assertIn("ya no existe", done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_a_damaged_database_is_named(self):
        self.session.close()
        file = paths.state_dir(self.repo) / "flock.db"
        for rest in ("-wal", "-shm"):
            Path(f"{file}{rest}").unlink(missing_ok=True)
        file.write_bytes(b"esto no es una base de datos" * 50)
        said = self.flk("status", code=1)
        self.assertIn(f"{file} está dañado. Cámbiale el nombre", said)
        self.assertIn("Traceback", (paths.state_dir(self.repo) / "last-error.txt").read_text(encoding="utf-8"))

    @unittest.skipIf(os.name == "nt", "Needs a shell with a pipe that closes")
    def test_a_pipe_that_closes_early(self):
        shell = f'"{sys.executable}" -m flock --help | true'
        done = subprocess.run(["sh", "-c", shell], env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stderr, "")

    @unittest.skipIf(os.name == "nt", "Closing descriptors is of POSIX")
    def test_without_input_or_output(self):
        done = subprocess.run(["sh", "-c", f'"{sys.executable}" -m flock status <&- >&-'], cwd=self.repo, env={**os.environ, "PYTHONPATH": str(ROOT)},
                              stderr=subprocess.PIPE, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_relative_home_is_the_same_from_every_folder(self):
        inside = self.repo / "dentro"
        inside.mkdir()
        self.flk("status", cwd=inside, env={"FLOCK_HOME": "../aqui"})
        self.assertFalse((self.tmp / "aqui").exists())  # From the root of the project it would be this one.

    def test_accents_with_an_ascii_terminal(self):
        self.flk("--help", env={"LC_ALL": "C", "PYTHONIOENCODING": "ascii"})
