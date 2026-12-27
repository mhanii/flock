"""Many things at once: several projects, commands and panels, and supervisors that freeze or lose their folder."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from flock.budget.quota import Quota
from flock.common import config, git, paths
from flock.control import projects, store as stores
from flock.control.session import Session
from flock.control.store import Store
from tests.helpers import TeamTest, plan, reply, task

CODE = str(Path(__file__).resolve().parents[1])


class AtTheSameInstant(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="flock-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def together(self, code: str, count: int = 6) -> str:
        """Run the same code in several processes that begin at once. `n` says which one it is. Returns what they complain about."""
        ready = "import sys, time\nfrom pathlib import Path\nfrom flock.budget.quota import Quota\nfrom flock.control import projects\n" \
                "from flock.control.store import Store\nn, tmp, go = int(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[2]) / 'go'\n" \
                "(tmp / f'ready{n}').touch()\nwhile not go.exists(): time.sleep(0.001)\n"
        env = {**os.environ, "PYTHONPATH": CODE, "FLOCK_HOME": str(self.tmp / "home")}
        team = [subprocess.Popen([sys.executable, "-c", ready + code, str(n), str(self.tmp)], env=env, stderr=subprocess.PIPE, text=True)
                for n in range(count)]
        deadline = time.time() + 30
        while len(list(self.tmp.glob("ready*"))) < count and time.time() < deadline:
            time.sleep(0.01)
        (self.tmp / "go").touch()
        said = "".join(p.communicate(timeout=60)[1] for p in team)
        for file in (*self.tmp.glob("ready*"), self.tmp / "go"):
            file.unlink()
        return said

    def test_the_first_commands_of_a_project_do_not_collide(self):
        """Choosing WAL does not wait for its turn, and an old project got the same column twice."""
        for n in range(4):
            folder = self.tmp / f"repo{n}" / ".flock"
            folder.mkdir(parents=True)
            if n % 2:
                with sqlite3.connect(folder / "flock.db") as old:
                    for table in ("runs", "tasks", "turns"):
                        old.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY, run_id TEXT)")
                old.close()
            self.assertEqual(self.together(f"Store(tmp / 'repo{n}').close()\nQuota({{}}, tmp / 'quota{n}.db').close()"), "")
            Store(folder.parent).close()

    def test_every_project_stays_on_the_list(self):
        for n in range(6):
            (self.tmp / f"p{n}").mkdir()
        self.assertEqual(self.together("projects.register(tmp / f'p{n}')"), "")
        with mock.patch.dict(os.environ, FLOCK_HOME=str(self.tmp / "home")):
            self.assertEqual(sorted(p["name"] for p in projects.listing()), [f"p{n}" for n in range(6)])



class Frozen(TeamTest):
    def other(self) -> Store:
        """Another supervisor takes over, as if this one had been frozen for a long time."""
        store = Store(self.repo)
        self.addCleanup(store.close)
        store.meta("supervisor", str(os.getppid()))
        store.meta("beat", str(time.time()))
        return store

    def test_one_that_wakes_up_writes_nothing(self):
        """It learnt of it with its next heartbeat. Until then it answered questions, started agents and merged, next to the other one."""
        self.session.start("x", plan=plan(task("a")))
        run = self.store.last_run()
        self.assertTrue(self.store.claim_supervisor())
        self.store.event("x", "still mine")
        self.other()
        for write in (lambda: self.store.update("runs", run["id"], status="failed"), lambda: self.store.event("x", "no"),
                      lambda: self.store.open_chat(None, run_id="", task_id="", kind="", account="", tool="", model="")):
            with self.assertRaises(stores.Replaced):
                write()
        self.assertFalse(self.store.keep_supervisor())
        self.store.release_supervisor()
        self.assertEqual(self.store.meta("supervisor"), str(os.getppid()), "nor does it take the place of the other one away")
        self.assertEqual(self.store.last_run()["status"], "running")

    def test_it_does_not_apply_an_answer_nor_say_that_it_failed(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        question = self.question("merge")
        eng.end()
        self.assertTrue(self.store.claim_supervisor())
        idle = self.idle_engine()
        idle.recover()
        other = self.other()
        other.update("messages", question["id"], answer="fusionar", closed_at=time.time())
        with self.assertRaises(stores.Replaced):
            idle.tick()
        idle.serve()
        self.assertTrue(idle.lost)
        self.assertFalse((self.repo / "a.txt").exists())
        self.assertEqual(self.store.one("SELECT kind FROM messages WHERE id=?", question["id"])["kind"], "merge")
        self.assertFalse((self.repo / ".flock" / "last-error.txt").exists())


if __name__ == "__main__":
    unittest.main()
