"""A full disk, a database that somebody else holds, and a damaged one: the work waits, nothing is lost and the person knows why."""
from __future__ import annotations

from contextlib import closing
import errno
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from flock.adapters import invoke
from flock.budget.quota import Quota
from flock.common import db, git, paths
from flock.control import engine, mail, web, worktrees
from flock.control.store import Replaced
from tests.helpers import TeamTest, plan, reply, running, task

ROOT = Path(__file__).resolve().parents[1]
HOLD = ("import sqlite3, sys\ndb = sqlite3.connect(sys.argv[1], timeout=20, isolation_level=None)\ndb.execute('BEGIN EXCLUSIVE')\n"
        "print('mine', flush=True)\nsys.stdin.read()\n")


def full(*_args, **_more):
    raise OSError(errno.ENOSPC, "No space left on device")


def sqlite_error(code: int, text: str) -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError(text)
    exc.sqlite_errorcode = code
    return exc


class Storage(TeamTest):
    def setUp(self):
        super().setUp()
        self.store._db.execute("PRAGMA busy_timeout=100")
        for name, value in (("RETRY_S", 0.1), ("RETRIES", 3)):
            patch = mock.patch.object(engine, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def engine(self) -> engine.Engine:
        make = Quota.__init__

        def impatient(quota, *args):
            make(quota, *args)
            quota._db.execute("PRAGMA busy_timeout=100")
        with mock.patch.object(Quota, "__init__", impatient):
            return self.start_engine()

    def hold(self, path: Path) -> subprocess.Popen:
        """Another program that has the file for itself until it is told to let go."""
        other = subprocess.Popen([sys.executable, "-c", HOLD, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.let_go, other)
        self.assertEqual(other.stdout.readline(), "mine\n")
        return other

    @staticmethod
    def let_go(other: subprocess.Popen) -> None:
        if other.poll() is None:
            other.communicate("")
        other.stdout.close()

    def job(self, key="a") -> dict:
        return self.store.find_task(self.store.last_run()["id"], key)

    def turns(self, kind="worker") -> int:
        return len(self.store.all("SELECT id FROM turns WHERE kind=?", kind))

    def fails(self, target, name: str, times: int, error=full):
        """Make something fail the first times. Returns how many times it was asked."""
        real, seen = getattr(target, name), []

        def sometimes(*args, **more):
            seen.append(args)
            return error() if len(seen) <= times else real(*args, **more)
        patch = mock.patch.object(target, name, sometimes)
        patch.start()
        self.addCleanup(patch.stop)
        return seen


class Transactions(Storage):
    def test_a_full_disk_is_said_as_it_is(self):
        """SQLite had already undone it, and undoing it again hid the reason: "no transaction is active"."""
        self.store._db.execute(f"PRAGMA max_page_count={self.store._db.execute('PRAGMA page_count').fetchone()[0]}")
        with self.assertRaises(sqlite3.OperationalError) as seen, self.store.tx():
            for n in range(200):
                self.store.meta(f"k{n}", "x" * 4000)
        self.assertTrue(db.no_room(seen.exception), seen.exception)
        self.store._db.execute("PRAGMA max_page_count=1000000")
        self.assertIsNone(self.store.meta("k0"), "all or nothing")
        self.store.meta("k0", "ya")

    def test_a_reading_of_the_quota_that_fails_does_not_leave_it_locked(self):
        """The transaction stayed open, so every other project waited for it, and this one failed ever after."""
        quota = Quota(self.session.config)
        self.addCleanup(quota.close)
        row = {"pool": "default", "window": "5h", "used_pct": 1}
        with self.assertRaises(sqlite3.Error):
            quota.record_windows("uno", [row, row])
        quota.record_windows("uno", [row])
        self.assertEqual(len(quota._all("SELECT * FROM windows")), 1)

    def test_what_passes_and_what_does_not(self):
        self.assertTrue(db.passing(OSError(errno.ENOSPC, "x")))
        self.assertTrue(db.passing(git.GitError("fatal: write error: No space left on device")))
        said = "error: untracked files would be overwritten:\n" + "a/long/name.txt\n" * 99 + "fatal: sha1 file 'index.lock' write error. Out of diskspace\nfatal: read-tree failed\n"
        self.assertTrue(db.passing(git.GitError(git.short(said))), "Git says it at the end")
        self.assertTrue(db.passing(sqlite_error(sqlite3.SQLITE_BUSY_SNAPSHOT, "database is locked")))
        for exc in (OSError(errno.EACCES, "x"), git.GitError("fatal: bad object"), sqlite_error(sqlite3.SQLITE_CORRUPT, "x"),
                    sqlite_error(sqlite3.SQLITE_IOERR_READ, "disk I/O error"), sqlite3.ProgrammingError("x"), ValueError("x")):
            self.assertFalse(db.passing(exc), exc)


class Turns(unittest.TestCase):
    def test_a_log_that_cannot_be_written_does_not_lose_the_answer(self):
        class Full:
            write = staticmethod(full)
            close = staticmethod(lambda: None)
        real = open
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                invoke, "open", lambda path, *a, **k: Full if str(path).endswith("turn.log") else real(path, *a, **k), create=True):
            steps = []
            done = invoke.invoke("mock", invoke.Turn("Task: a", Path(tmp), schema="worker_reply", timeout_s=20, log_path=Path(tmp) / "turn.log"),
                                 on_step=steps.append)
        self.assertEqual((done.ok, done.data and done.data["status"]), (True, "done"), done.error)

    @unittest.skipUnless(sys.platform == "linux", "needs /proc")
    def test_an_agent_that_nobody_can_watch_does_not_go_on_alone(self):
        pids = []

        def broken(pid):
            pids.append(pid)
            raise sqlite_error(sqlite3.SQLITE_BUSY, "database is locked")
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "script.json"
            script.write_text('[{"match": ".", "sleep": 60, "reply": {}}]')
            with self.assertRaises(sqlite3.Error):
                invoke.invoke("mock", invoke.Turn("hola", Path(tmp), timeout_s=60), env={"FLOCK_MOCK_SCRIPT": str(script)}, on_start=broken)
        self.assertFalse(running(pids[0]))


class Waiting(Storage):
    def test_a_database_that_somebody_holds_only_delays_the_work(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "x"}, "sleep": 1, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.engine()
        self.wait(lambda: self.job()["pid"])
        other = self.hold(paths.state_dir(self.repo) / "flock.db")
        time.sleep(3)  # The agent ends meanwhile.
        self.assertFalse(eng.stopping.is_set())
        self.let_go(other)
        self.question("merge")
        self.assertEqual((self.on_branch("a.txt"), self.turns()), ("x", 1), "the answer is not paid twice")
        self.assertTrue(any("Otro programa" in e for e in self.events("error")))

    def test_the_accounts_held_by_somebody_do_not_stop_the_orders_of_the_person(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        Quota(self.session.config).close()  # So that there is a file.
        other = self.hold(paths.user_home() / "quota.db")
        self.session.start("x", plan=plan(task("a")))
        eng = self.engine()
        self.wait(lambda: any("Otro programa" in e for e in self.events("error")))
        self.session.pause()
        self.wait(eng.stopping.is_set, timeout=10, what="the supervisor to see the pause")
        self.assertEqual((self.job()["status"], self.turns()), ("ready", 0))
        self.let_go(other)
        with mock.patch.object(self.session, "ensure_supervisor", return_value=True):
            self.session.resume()
        eng.end()
        self.engine()
        self.question("merge")

    def test_a_supervisor_that_begins_with_the_disk_full_waits_too(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        calls = self.fails(engine.Engine, "recover", 2)
        self.engine()
        self.question("merge")
        self.assertEqual(len(calls), 3)

    def test_every_step_is_done_again_and_not_blamed_on_the_task(self):
        self.agents({"match": "Goal:", "reply": plan(task("a"))}, {"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        calls = [self.fails(where, name, 2) for where, name in (
            (engine.plans, "check"), (engine.Engine, "_prompt"), (engine.gates, "run"), (engine.worktrees, "merge"), (engine.Engine, "_packs_on_the_whole"))]
        self.session.start("algo", level="L2")
        self.engine()
        self.question("merge")
        self.assertEqual([len(c) for c in calls], [3] * 5)
        self.assertEqual((self.job()["attempt"], self.turns(), self.on_branch("a.txt")), (0, 1, "x"))
        self.assertFalse([q for q in mail.open_questions(self.store) if q["kind"] == "stalled"])

    def test_the_mail_of_a_turn_that_never_began_is_not_lost(self):
        self.agents({"match": "usa azul", "write": {"a.txt": "azul"}, "reply": reply()}, {"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        self.fails(engine.invoke, "invoke", 1)
        self.fails(mail, "put_back", 1, self.fail_busy)
        self.session.start("x", plan=plan(task("a")))
        self.session.send("a", "usa azul")
        self.engine()
        self.question("merge")
        self.assertEqual(self.on_branch("a.txt"), "azul")

    @staticmethod
    def fail_busy():
        raise sqlite_error(sqlite3.SQLITE_BUSY, "database is locked")

    def test_an_integration_that_was_cut_off_leaves_the_folder_clean(self):
        """Git had already written a new file, which would stop every later merge: "untracked files would be overwritten"."""
        self.agents({"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        real, seen = worktrees.merge, []

        def cut(into, branch, message):
            seen.append(git.changed_files(into, "HEAD"))
            if len(seen) == 1:
                (into / "a.txt").write_text("a medias")
                (into / "README.md").write_text("a medias")
                raise git.GitError("git merge: error: unable to write file b.txt: No space left on device")
            return real(into, branch, message)
        with mock.patch.object(worktrees, "merge", cut):
            self.session.start("x", plan=plan(task("a")))
            self.engine()
            self.question("merge")
        self.assertEqual(seen, [[], []])
        self.assertEqual(self.on_branch("a.txt"), "x")

    def test_cleaning_never_touches_the_folder_of_the_person(self):
        """Without a common folder yet, an empty path means the current one."""
        self.session.start("x", plan=plan(task("a")))
        eng, a = self.idle_engine(), self.job()
        self.store.update("tasks", a["id"], status="integrating")
        (self.repo / "README.md").write_text("a medio escribir")
        (self.repo / "nuevo.txt").write_text("mío")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        eng._repeat(f"task:{a['id']}")
        self.assertEqual(self.status("a"), "approved")
        self.assertEqual(((self.repo / "README.md").read_text(), (self.repo / "nuevo.txt").read_text()), ("a medio escribir", "mío"))

    def cut_once(self, eng, name: str, error=full) -> None:
        calls = []
        eng._spawn(name, lambda: calls.append(1) or error()).thread.join(20)
        self.assertFalse(eng.jobs[name].thread.is_alive())

    def test_what_is_extra_or_made_again_stays_as_it_was(self):
        run = self.session.start("x", plan=plan(task("a")))
        eng = self.idle_engine()
        eng._direction(run, {"status": "todo"})
        self.cut_once(eng, f"direction:{run}")
        self.assertEqual(eng._direction(run), {"status": "todo"}, "the next pass does it again")
        self.store.update("runs", run, status="planning")
        eng._again(run, open=True, asked={"a": "x"})
        self.cut_once(eng, f"plan:{run}")
        self.assertEqual((self.store.run(run)["status"], eng._again(run)["open"]), ("planning", True))

    def test_learning_never_changes_the_job_that_has_ended(self):
        run = self.session.start("x", plan=plan(task("a")))
        self.store.update("runs", run, status="merged", summary="bien")
        self.store.meta(f"learn:{run}", "due")
        eng = self.idle_engine()
        for error in (full, lambda: 1 / 0):
            for _ in range(engine.RETRIES + 1):
                self.cut_once(eng, f"learn:{run}", error)
            self.assertEqual((self.store.run(run)["status"], self.store.run(run)["summary"]), ("merged", "bien"))
            self.assertEqual(self.store.meta(f"learn:{run}"), "done", "it is not tried for ever")

    def test_a_merge_that_could_not_be_noted_is_finished_later(self):
        """Git had merged, but the job stayed in review without a question, for ever."""
        self.agents({"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.engine()
        self.question("merge")
        eng.end()
        self.session.answer("fusionar")
        self.fails(engine, "close_run", 1, self.fail_busy)
        self.engine()
        self.wait(lambda: self.store.last_run()["status"] == "merged", timeout=15)
        self.assertEqual((self.repo / "a.txt").read_text(), "x")


class Ending(Storage):
    """Nothing that waits may hang, go round in circles, or hide what a person has to know."""

    def test_trouble_that_does_not_pass_ends_up_with_the_person(self):
        self.session.start("x", plan=plan(task("a")))
        calls = self.fails(engine.Engine, "_prepare", 99)
        self.engine()
        self.assertIn("No space left", self.question("stalled")["text"])
        self.assertEqual(len(calls), engine.RETRIES + 1)

    def test_another_error_is_told_at_once(self):
        self.session.start("x", plan=plan(task("a")))
        calls = self.fails(engine.Engine, "_prepare", 99, lambda: 1 / 0)
        self.engine()
        self.assertIn("ZeroDivisionError", self.question("stalled")["text"])
        self.assertEqual(len(calls), 1)
        self.assertIn("ZeroDivisionError", (paths.state_dir(self.repo) / "last-error.txt").read_text())

    def test_what_goes_wrong_while_putting_it_right_is_told_too(self):
        self.session.start("x", plan=plan(task("a")))
        self.fails(engine.Engine, "_prepare", 99)
        self.fails(engine.Engine, "_repeat", 99, lambda: 1 / 0)
        self.engine()
        self.assertIn("ZeroDivisionError", self.question("stalled")["text"])

    def stuck(self) -> tuple[engine.Engine, list]:
        self.agents({"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.room = False
        patch = mock.patch.object(engine, "_room", lambda root: self.room)
        patch.start()
        self.addCleanup(patch.stop)
        calls = self.fails(engine.Engine, "_prepare", 1)
        eng = self.engine()
        self.wait(lambda: any("Sin espacio" in e for e in self.events("error")))
        time.sleep(1)
        self.assertEqual((len(calls), len(self.events("error"))), (1, 1), "it waits, and says it once")
        return eng, calls

    def test_the_work_goes_on_when_there_is_room(self):
        self.stuck()
        self.room = True
        self.question("merge")

    def test_an_order_to_stop_does_not_wait_for_room(self):
        eng, _ = self.stuck()
        self.session.pause()
        self.wait(eng.stopping.is_set, timeout=5, what="the supervisor to see the pause")
        self.assertEqual(self.status("a"), "ready")

    def test_a_job_that_is_cancelled_does_not_come_back_when_there_is_room(self):
        eng, _ = self.stuck()
        self.session.stop()
        self.wait(eng.stopping.is_set, timeout=5, what="the supervisor to end")
        self.assertEqual(self.status("a"), "cancelled")

    def test_closing_does_not_wait_for_room(self):
        eng, _ = self.stuck()
        began = time.time()
        eng.end()
        self.assertLess(time.time() - began, 5)
        self.assertFalse(any(j.thread.is_alive() for j in eng.jobs.values()))
        self.assertFalse(self.store.supervisor_alive())

    def test_closing_does_not_wait_for_the_database(self):
        self.agents({"match": "Task: a", "sleep": 1, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.engine()
        self.wait(lambda: self.job()["pid"])
        other = self.hold(paths.state_dir(self.repo) / "flock.db")
        time.sleep(2)
        began = time.time()
        eng.end()
        self.assertLess(time.time() - began, 10)
        self.assertFalse(any(j.thread.is_alive() for j in eng.jobs.values()))
        self.let_go(other)
        self.assertEqual(self.job()["status"], "running", "the next supervisor picks it up")

    def test_a_disk_that_says_it_has_no_room_but_works_stops_nothing(self):
        """Some network folders always say zero."""
        self.agents({"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        with mock.patch.object(engine.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
            self.engine()
            self.question("merge")

    def turn(self, eng):
        run = self.session.start("x", plan=plan(task("a")))
        return eng._invoke(run, None, "worker", engine.Route("uno", "mock", "mock", ""), invoke.Turn("hola", self.repo, timeout_s=20))

    def test_the_first_error_is_not_hidden_by_the_ones_that_follow(self):
        eng = self.idle_engine()
        with mock.patch.object(engine.invoke, "invoke", side_effect=RuntimeError("lo primero")), \
                mock.patch.object(self.store, "close_chat", side_effect=sqlite_error(sqlite3.SQLITE_CORRUPT, "malformed")), \
                self.assertRaisesRegex(RuntimeError, "lo primero"):
            self.turn(eng)

    def test_an_answer_that_can_never_be_saved_is_an_error_and_not_a_wait(self):
        eng, meta = self.idle_engine(), self.store.meta

        def broken(key, value=None):
            if key == "writable":
                raise sqlite_error(sqlite3.SQLITE_CORRUPT, "malformed")
            return meta(key, value)
        with mock.patch.object(self.store, "meta", broken):
            self.assertTrue(self.turn(eng).ok)  # Whoever writes next says it.

    def test_one_that_was_replaced_stops_waiting(self):
        eng = self.idle_engine()
        self.session.start("x", plan=plan(task("a")))
        with mock.patch.object(eng, "_repeat", side_effect=Replaced):
            job = eng._spawn(f"task:{self.job()['id']}", full)
            job.thread.join(10)
        self.assertFalse(job.thread.is_alive())

    def test_the_accounts_that_cannot_be_noted_do_not_lose_the_answer(self):
        eng = self.idle_engine()
        for name in ("record_usage", "reset_breaker"):
            with mock.patch.object(eng.quota, name, self.fail_quota):
                self.assertTrue(self.turn(eng).ok)
            self.session.stop()
        self.assertTrue(any("No se ha podido anotar" in e for e in self.events("quota")))

    @staticmethod
    def fail_quota(*_args):
        raise sqlite_error(sqlite3.SQLITE_CORRUPT, "database disk image is malformed")


class Damaged(Storage):
    """The person reads what has happened, never a traceback, and nobody touches their file."""

    def flk(self, *args) -> str:
        done = subprocess.run([sys.executable, "-m", "flock", *args], cwd=self.repo, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                              env={**os.environ, "PYTHONPATH": str(ROOT), "NO_COLOR": "1"}, timeout=60)
        self.assertNotIn("Traceback", done.stderr + done.stdout, args)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def damage(self, path: Path, how: str) -> bytes:
        data = path.read_bytes()
        path.write_bytes(b"esto no es una base de datos" * 200 if how == "other" else data[:len(data) // 2] if how == "cut" else data[:100] + b"\xff" * (len(data) - 100))
        for end in ("-wal", "-shm"):
            path.with_name(path.name + end).unlink(missing_ok=True)
        return path.read_bytes()

    def fill(self) -> tuple[Path, Path]:
        self.session.start("x", plan=plan(task("a")))
        quota = Quota(self.session.config)
        quota.record_windows("uno", [{"pool": "default", "window": "5h", "used_pct": 1}])
        quota.close()
        jobs, accounts = paths.state_dir(self.repo) / "flock.db", paths.user_home() / "quota.db"
        for path in (jobs, accounts):
            with closing(sqlite3.connect(path, isolation_level=None)) as now:
                now.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.session.close()
        return jobs, accounts

    def test_the_jobs(self):
        jobs, _ = self.fill()
        whole = jobs.read_bytes()
        for how in ("other", "cut", "scrambled"):
            jobs.write_bytes(whole)
            now = self.damage(jobs, how)
            for args in (["status"], ["run", "algo", "--detach"], ["stop"], ["resume"], ["supervise"], ["wait", "--timeout", "5s"]):
                with self.subTest(how=how, args=args):
                    said = self.flk(*args)
                    self.assertIn(f"{jobs} está dañado", said)
                    self.assertEqual(jobs.read_bytes(), now, "it is theirs")

    def test_the_accounts(self):
        _, accounts = self.fill()
        now = self.damage(accounts, "other")
        for args in (["quota"], ["models"], ["supervise"], ["dashboard", "--no-open"]):
            with self.subTest(args=args):
                self.assertIn(f"{accounts} está dañado", self.flk(*args))
                self.assertEqual(accounts.read_bytes(), now)

    def test_the_command_says_why_the_supervisor_did_not_start(self):
        """It waited fifteen seconds and then said that the team was at work."""
        _, accounts = self.fill()
        self.damage(accounts, "other")
        said = self.flk("run", "algo", "--detach")
        self.assertIn("está dañado", said)
        self.assertIn("flk resume", said)

    def test_the_panel_shows_the_other_projects(self):
        hub = web.Hub(self.session)
        self.addCleanup(hub.close)
        with mock.patch.object(web.Hub, "_card", side_effect=sqlite_error(sqlite3.SQLITE_CORRUPT, "malformed")):
            self.assertIn("está dañado", hub.overview()["flows"][0]["error"])

    def test_a_file_that_cannot_be_written(self):
        jobs, accounts = Path("p/.flock/flock.db"), Path("h/quota.db")
        self.assertIn("permisos", db.explain(sqlite_error(sqlite3.SQLITE_READONLY, "attempt to write a readonly database"), jobs, accounts))
        self.assertIn("permisos", db.explain(PermissionError(errno.EACCES, "Permission denied", "p/.flock"), jobs, accounts))
        self.assertIn("espacio", db.explain(OSError(errno.ENOSPC, "x"), jobs, accounts))
        self.assertIn("Otro programa", db.explain(sqlite_error(sqlite3.SQLITE_BUSY, "database is locked"), None, accounts))


if __name__ == "__main__":
    unittest.main()
