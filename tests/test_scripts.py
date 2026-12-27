"""The older shell tools in scripts/. Their behaviour is in scripts/smoke_test.sh; here, only what other people could abuse."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@unittest.skipIf(os.name == "nt", "shell scripts")
class Scripts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="flock-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {"HOME": str(self.tmp / "home"), "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "TEAM_DEVICE": "mio"}
        (self.tmp / "home").mkdir()
        (self.tmp / "bin").mkdir()

    def fake(self, name: str, body: str) -> None:
        path = self.tmp / "bin" / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def run_it(self, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(argv, cwd=self.tmp, env=self.env, capture_output=True, text=True, timeout=60)

    def test_quota_is_not_asked_from_the_shared_temporary_folder(self):
        """Claude runs the hooks of the folder it starts in, and anybody can write in /tmp."""
        self.fake("claude", f'pwd > "{self.tmp}/where"; echo "{{}}"')
        self.env["TMPDIR"] = str(self.tmp / "shared")
        (self.tmp / "shared").mkdir()
        done = self.run_it("python3", "-c", f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import usage; usage.call('claude', '-p', '/usage')")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.tmp / "where").read_text().strip(), str(self.tmp / "home" / ".cache" / "teamwork"))

    def test_the_folder_of_the_team_tmux_must_be_ours(self):
        user = f"test-{os.getpid()}"
        folder = Path(f"/tmp/teamwork-{user}")
        self.fake("id", f"echo {user}")
        self.fake("tmux", f'touch "{self.tmp}/connected"')
        self.addCleanup(lambda: folder.unlink() if folder.is_symlink() else shutil.rmtree(folder, True))
        folder.symlink_to(self.tmp)
        self.assertIn("belongs to somebody else", self.run_it("bash", str(SCRIPTS / "tmux.sh"), "list-sessions").stderr)
        self.assertFalse((self.tmp / "connected").exists())
        folder.unlink()
        self.assertEqual(self.run_it("bash", str(SCRIPTS / "tmux.sh"), "list-sessions").returncode, 0)
        self.assertTrue((self.tmp / "connected").exists())
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)

    def test_a_credential_does_not_reach_an_issue(self):
        self.fake("gh", f'echo "$@" >> "{self.tmp}/posted"')
        post = ("bash", str(SCRIPTS / "gh_bus.sh"), "post", "@main", "--label", "fyi", "--from", "main")
        done = self.run_it(*post, "usa\nghp_" + "a1B2" * 9)
        self.assertIn("credential", done.stderr)
        self.assertNotIn("a1B2", done.stderr)
        self.assertFalse((self.tmp / "posted").exists())
        self.assertEqual(self.run_it(*post, "task-with-a-long-name-and-many-words and sk-loading-placeholder-of-the-card is ready").returncode, 0)
        self.assertIn("is ready", (self.tmp / "posted").read_text())


if __name__ == "__main__":
    unittest.main()
