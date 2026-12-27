"""Commands that hang, that do not want to end, or that leave something behind."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

from flock.common import proc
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


if __name__ == "__main__":
    unittest.main()
