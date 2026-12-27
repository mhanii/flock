"""Commands that hang, that do not want to end, or that leave something behind."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

from flock.common import git, proc
from tests.helpers import running

LINUX = sys.platform == "linux"
SLEEP = "[sys.executable, '-c', 'import time; time.sleep(60)']"


def python(code: str) -> list[str]:
    return [sys.executable, "-c", "import os, signal, subprocess, sys, time\n" + code]


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()

    def pid(self, name: str = "pid", timeout: float = 10) -> int:
        """The one that a command wrote in a file. It is ended with the test, whatever happens."""
        deadline = time.time() + timeout
        while not ((self.tmp / name).is_file() and (self.tmp / name).read_text()):
            self.assertLess(time.time(), deadline, f"nobody wrote {name}")
            time.sleep(0.02)
        pid = int((self.tmp / name).read_text())
        self.addCleanup(lambda: running(pid) and os.kill(pid, 9))
        return pid


@unittest.skipUnless(LINUX, "needs /proc")
class Nested(Folder):
    def test_what_a_command_started_with_flock_ends_with_it(self):
        """A pack starts its server with a mark of its own. If the pack ran out of time, nobody looked for that one."""
        inner = f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\nfrom flock.common import proc\nfrom pathlib import Path\n" \
                f"open('pid', 'w').write(str(proc.Child({SLEEP}, cwd=Path('.')).pid))\ntime.sleep(60)"
        self.assertTrue(proc.run(python(inner), cwd=self.tmp, timeout=3).timed_out)
        self.assertFalse(running(self.pid()))

    def test_the_mark_of_a_child_is_its_own(self):
        child = proc.Child(python("time.sleep(60)"), cwd=self.tmp, env={**os.environ, "FLOCK_CHILD": "other"})
        self.addCleanup(child.popen.stdout.close)
        self.addCleanup(child.popen.stderr.close)
        self.addCleanup(child.kill)
        self.assertEqual(proc.mark_of(child.pid), child._mark)


class Output(Folder):
    def test_a_command_that_never_stops_writing_does_not_fill_the_disk(self):
        """`yes` writes gigabytes a second. It went on until its time was up, and then all of it was read into memory."""
        with mock.patch.object(proc, "FLOOD", 5_000_000):
            done = proc.run(python("while True: print('y' * 1000)"), cwd=self.tmp, timeout=30)
        self.assertEqual((done.code, done.timed_out), (1, False))
        self.assertLess(len(done.output), 1_100_000)
        self.assertIn("STOPPED", done.output)
        self.assertLess(done.duration_s, 15)

    def test_a_slow_command_still_runs_out_of_time(self):
        done = proc.run(python("print('hola', flush=True); time.sleep(60)"), cwd=self.tmp, timeout=1)
        self.assertEqual((done.code, done.timed_out), (124, True))
        self.assertRegex(done.output, "hola\\s+TIMEOUT after 1s")


@unittest.skipIf(proc.WINDOWS, "the hooks of the test are for sh")
class Git(Folder):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git.run(self.repo, "init", "-q")
        (self.repo / "a.txt").write_text("1\n")

    def hook(self, name: str, body: str) -> None:
        file = self.repo / ".git" / "hooks" / name
        file.parent.mkdir(exist_ok=True)
        file.write_text(f"#!/bin/sh\n{body}\n")
        file.chmod(0o755)

    def test_what_a_hook_leaves_in_the_background_is_not_waited_for(self):
        """It kept our pipe open, so a commit lasted as long as the server that the hook had started."""
        self.hook("post-commit", f"sleep 20 & echo $! > {self.tmp}/pid")
        start = time.monotonic()
        self.assertTrue(git.commit_all(self.repo, "uno"))
        self.assertLess(time.monotonic() - start, 10)
        os.kill(self.pid(), 9)

    def test_one_that_never_ends_is_stopped_and_leaves_no_lock(self):
        """A filter that waits for something. The supervisor waited with it for ever."""
        (self.repo / ".gitattributes").write_text("a.txt filter=slow\n")
        git.run(self.repo, "config", "filter.slow.clean", f"echo $$ > {self.tmp}/pid; sleep 60; cat")
        with mock.patch.object(git, "TIMEOUT_S", 1), self.assertRaisesRegex(git.GitError, "stopped after 1s"):
            git.commit_all(self.repo, "uno")
        self.assertFalse((self.repo / ".git" / "index.lock").exists())
        self.assertNotIn(self.pid(), proc._table())

    def test_a_key_that_waits_for_its_password_does_not_stop_the_work(self):
        gpg = self.tmp / "gpg"
        gpg.write_text("#!/bin/sh\nsleep 60\n")
        gpg.chmod(0o755)
        for key, value in (("commit.gpgsign", "true"), ("gpg.program", str(gpg)), ("user.signingkey", "x")):
            git.run(self.repo, "config", key, value)
        with mock.patch.object(git, "SIGNING_S", 1):
            self.assertTrue(git.commit_all(self.repo, "uno"))

    def test_what_is_written_to_it_arrives_whole(self):
        text = "año\n" * 100_000
        sha = git.run(self.repo, "hash-object", "-w", "--stdin", input=text).stdout.strip()
        self.assertEqual(git.run(self.repo, "cat-file", "-p", sha).stdout, text)


if __name__ == "__main__":
    unittest.main()
