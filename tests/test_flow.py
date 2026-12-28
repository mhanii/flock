"""What a person does at a bad moment: pause, cancel, reopen and answer while something is half done."""
from __future__ import annotations

import json
import sys
import time
from unittest import mock

from flock.common import git
from flock.control import engine, mail, size as sizes
from tests.helpers import TeamTest, plan, reply, task


class Flow(TeamTest):
    def stopped(self, eng) -> None:
        """Nothing is at work, and the supervisor has ended."""
        self.wait(lambda: not any(j.thread.is_alive() for k, j in eng.jobs.items() if k != "quota"), timeout=15, what="everything to stop")
        eng.end()

    def slow(self, name: str) -> list[str]:
        """A check that says that it has begun and takes a minute, unless `quick` exists."""
        code = (f"import pathlib, time; t = pathlib.Path({str(self.tmp)!r}); (t / {name!r}).write_text('x'); "
                f"[time.sleep(0.1) for _ in range(600) if not (t / 'quick').exists()]")
        return [sys.executable, "-c", code]

    def began(self, name: str) -> None:
        self.wait((self.tmp / name).exists, what=f"{name} to begin")

    def quick(self) -> None:
        (self.tmp / "quick").write_text("")


class SlowChecks(Flow):
    def checking(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()}, {"match": "Task: b", "write": {"b.txt": "2"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", verify=[self.slow("check")])))
        eng = self.start_engine()
        self.began("check")
        return eng

    def test_a_pause_also_stops_the_check_and_it_is_repeated_later(self):
        """The command went on for minutes, up to its time limit."""
        eng = self.checking()
        self.session.pause()
        self.stopped(eng)
        self.assertEqual(self.status("a"), "to_check")
        self.quick()
        self.session.resume()
        self.question("merge")
        self.assertEqual(self.on_branch("a.txt"), "1")
        self.assertEqual(len(self.store.all("SELECT 1 FROM turns WHERE kind='worker'")), 1, "the agent does not work twice")

    def test_the_next_job_does_not_wait_for_the_check_of_a_cancelled_one(self):
        self.checking()
        second = self.session.start("y", plan=plan(task("b")))
        self.session.stop()
        self.wait(lambda: self.store.run(second)["status"] != "queued", timeout=15, what="the next job")

    def test_an_integration_that_is_cut_off_leaves_nothing_behind(self):
        """Its merge was already in the folder of the team."""
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()}, {"match": "Task: b", "write": {"b.txt": "2"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.txt"]), task("b", scope=["b.txt"], after=["a"])))
        run = self.store.last_run()
        # What `a` checks is repeated when `b` arrives.
        original = engine.commands.verify

        def verify(commands, *args, name="verify", **more):
            return original([self.slow("together")] if name == "integration" else commands, *args, name=name, **more)
        with mock.patch.object(engine.commands, "verify", verify), mock.patch.object(engine, "_dedupe", lambda items: [["x"]]):
            eng = self.start_engine()
            self.began("together")
            good = self.store.meta(f"good:{run['id']}")
            self.session.pause()
            self.stopped(eng)
            self.assertEqual(self.status("a"), "approved")
            self.assertEqual(git.head(self.store.run(run["id"])["worktree"]), good)
            self.quick()
            self.session.resume()
            self.question("merge")
        self.assertEqual((self.on_branch("a.txt"), self.on_branch("b.txt")), ("1", "2"))


class FinalReviewPaused(Flow):
    settings = {"critic": {"mode": "final"}}

    def test_a_pause_stops_the_final_review(self):
        """It went on spending, and then its answer was thrown away and it was paid for again."""
        self.agents({"match": "Task: a", "write": {"a.py": "".join(f"x{n} = {n}\n" for n in range(30))}, "reply": reply()},
                    {"match": "You review a change", "times": 1, "sleep": 60, "reply": {"verdict": "PASS", "summary": "", "issues": []}},
                    {"match": "You review a change", "reply": {"verdict": "PASS", "summary": "bien", "issues": []}})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        self.wait(lambda: self.store.one("SELECT 1 x FROM chats WHERE kind='review'"), what="the review")
        self.session.pause()
        self.stopped(eng)
        self.session.resume()
        self.assertIn("bien", self.question("merge")["text"])


class Reopened(Flow):
    def test_a_plan_that_was_refused_can_be_approved_after_reopening(self):
        """It came back waiting for an answer to a question that nobody could see."""
        self.agents({"match": "Goal:", "reply": plan(task("a"))}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x")
        eng = self.start_engine()
        self.question("plan")
        self.session.answer("cancelar")
        self.wait(lambda: self.store.last_run()["status"] == "cancelled")
        self.stopped(eng)
        self.session.resume()
        self.question("plan")
        self.session.answer("ok")
        self.session.ensure_supervisor()
        self.question("merge")

    def test_a_task_that_ended_the_job_asks_again(self):
        self.agents({"match": "Task: a", "times": 1, "reply": reply("blocked", "no puedo")}, {"match": "Task: a", "times": 1, "reply": reply("blocked", "no puedo")},
                    {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        self.question("stalled")
        self.session.answer("parar")
        self.wait(lambda: self.store.last_run()["status"] == "cancelled")
        self.stopped(eng)
        self.session.resume()
        self.question("stalled")
        self.session.answer("reintentar")
        self.session.ensure_supervisor()
        self.question("merge")

    def test_what_was_answered_during_the_pause_still_counts(self):
        """Pause, answer, cancel, reopen: the answer was marked as read by a job that was closed."""
        self.agents({"match": "Task: a(?s:.*)muy azul", "write": {"a.txt": "azul"}, "reply": reply()},
                    {"match": "Task: a", "reply": reply("question", question={"text": "¿Color?", "options": []})})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        self.question("worker")
        self.session.pause()
        self.session.answer("muy azul")
        self.session.stop()
        eng.end()
        self.idle_engine().tick()
        self.session.resume()
        self.question("merge")
        self.assertEqual(self.on_branch("a.txt"), "azul")

    def test_a_merge_that_was_not_done_is_asked_again(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        question = self.question("merge")
        self.stopped(eng)
        self.session.answer("fusionar")
        self.session.stop()
        self.idle_engine().tick()
        self.session.resume()
        self.assertEqual(self.question("merge")["id"], question["id"])
        self.assertFalse((self.repo / "a.txt").exists())

    def test_an_alert_that_is_not_of_the_job_stays_as_it_is(self):
        self.session.start("x", plan=plan(task("a")))
        alert = mail.alert(self.store, run_id=None, text="de otro portátil")
        self.session.stop()
        mail.close(self.store, alert, "visto")
        engine.reopen_run(self.store, self.repo, self.store.last_run())
        self.assertEqual(mail.alerts(self.store), [])

    def test_two_jobs_are_never_open_at_once(self):
        """The queue may move on while the person decides to reopen."""
        first = self.session.start("x", plan=plan(task("a")))
        self.session.start("y", plan=plan(task("b")))
        self.session.stop()
        closed = self.store.run(first)
        engine.start_next(self.store, self.repo)
        with self.assertRaisesRegex(ValueError, "abierto"):
            engine.reopen_run(self.store, self.repo, closed)
        self.assertEqual(self.store.run(first)["status"], "cancelled")

    def test_a_task_that_nobody_is_on_goes_on(self):
        """Cancelled and reopened before the supervisor looked: what its agent said was not kept, and it was `running` for ever."""
        run = self.session.start("x", plan=plan(task("a"), task("b"), task("c")))
        eng = self.idle_engine()
        for key, status in (("a", "running"), ("b", "checking"), ("c", "integrating")):
            self.store.update("tasks", self.store.find_task(run, key)["id"], status=status)
        with mock.patch.object(eng, "_launch"):
            eng._schedule(self.store.run(run))
        self.assertEqual([self.status(k) for k in "abc"], ["ready", "to_check", "approved"])


class AtTheSameTime(Flow):
    """Two processes decide at once. Each one read the job before the other wrote."""

    def test_a_job_that_has_been_merged_is_not_cancelled(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.stopped_at_merge()
        before = self.store.active_run()
        self.session.merge()
        engine.close_run(self.store, before, "cancelled", "Cancelado por el usuario")
        self.assertEqual(self.store.last_run()["status"], "merged")

    def stopped_at_merge(self) -> None:
        eng = self.start_engine()
        self.question("merge")
        self.stopped(eng)

    def test_a_cancelled_job_does_not_come_back_asking_to_be_merged(self):
        run = self.session.start("x", plan=plan(task("a")))
        self.session.stop()
        self.idle_engine()._ask_merge(self.store.run(run))
        self.assertEqual((self.store.run(run)["status"], mail.open_questions(self.store)), ("cancelled", []))

    def test_what_is_taken_out_of_the_queue_does_not_start(self):
        self.session.start("x", plan=plan(task("a")))
        second = self.session.start("y", plan=plan(task("b")))
        waiting = self.store.queue()
        self.session.queued(second, "remove")
        self.session.stop()
        with mock.patch.object(self.store, "queue", side_effect=[waiting, []]):
            engine.start_next(self.store, self.repo)
        self.assertEqual(self.store.run(second)["status"], "cancelled")

    def test_corrections_do_not_undo_a_pause(self):
        run = self.session.start("x", plan=plan(task("a")))
        eng, before = self.idle_engine(), self.store.run(run)
        self.session.pause()
        eng._fix(before, "ajustes", "más azul", "más azul", sender="human")
        self.assertEqual(self.store.run(run)["status"], "paused")
        self.session.resume()
        self.assertIsNotNone(self.store.find_task(run, "ajustes"))

    def test_a_finished_task_is_not_cancelled(self):
        """Its work was already in the result, and it was shown as if it were not."""
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.stopped_at_merge()
        with self.assertRaisesRegex(ValueError, "ya ha terminado"):
            self.session.cancel_task("a")
        self.assertEqual(self.status("a"), "done")

    def test_a_task_cancelled_at_the_last_moment_is_not_delivered(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        run = self.session.start("x", plan=plan(task("a"), task("b", after=["a"])))
        meta = self.store.meta

        def late(key, value=None):
            if key.startswith("good:") and value and self.status("a") == "integrating":
                self.session.cancel_task("a")  # From another process, just after it was looked at.
            return meta(key, value)
        with mock.patch.object(self.store, "meta", late):
            self.start_engine()
            self.wait(lambda: self.status("a") in ("cancelled", "done"))
            time.sleep(1)
        delivered = git.ok(self.repo, "cat-file", "-e", f"flock/{run}/main:a.txt")
        self.assertEqual(delivered, self.status("a") == "done")


class OldCode(Flow):
    def test_after_an_update_a_pause_and_a_cancellation_are_still_obeyed(self):
        """While it waited for the running turns to end, nobody looked at what the person asked for."""
        for order in ("pause", "stop"):
            self.agents({"match": "Task: a", "sleep": 60, "reply": reply()})
            self.session.start("x", plan=plan(task("a")))
            eng = self.start_engine()
            self.wait(lambda: self.status("a") == "running" and self.store.find_task(self.store.last_run()["id"], "a")["session_id"])
            eng.outdated = True
            getattr(self.session, order)()
            self.stopped(eng)
            if order == "pause":
                self.session.stop()


class SizeWhilePaused(Flow):
    def small(self) -> str:
        run = self.session.start("arregla esto", size="small")
        self.store.add_task(run, {"key": "cambio", "title": "x", "what": "arregla esto"})
        self.store.update("runs", run, status="running")
        return run

    def test_who_the_person_added_waits_for_the_plan(self):
        """The plan replaces every task, so an agent added to a job that was paused while it planned disappeared."""
        self.session.start("algo")
        self.session.pause()
        with self.assertRaisesRegex(ValueError, "plan"):
            self.session.spawn({"key": "extra", "what": "algo más"})

    def test_a_finished_change_is_looked_at_whole_also_in_a_pause(self):
        run = self.small()
        cambio = self.store.find_task(run, "cambio")["id"]
        self.store.update("tasks", cambio, status="done", summary="hecho")
        self.idle_engine()._ask_merge(self.store.run(run))
        self.session.pause()
        self.assertIn("Se revisa entero", self.session.set_size("full"))
        self.assertEqual((self.status("cambio"), self.store.run(run)["status"]), ("to_check", "paused"))
        self.assertEqual(self.store.meta(f"paused:{run}"), "running")

    def test_what_the_person_wrote_to_the_small_change_reaches_the_plan(self):
        """Its task goes away, and what they had told it went with it."""
        self.agents({"match": "Goal:(?s:.*)en azul", "reply": plan(task("a"))}, {"match": "Goal:", "reply": plan(task("perdido"))})
        run = self.small()
        self.session.send("cambio", "en azul")
        self.session.set_size("full")
        self.start_engine()
        self.question("plan")
        self.assertIsNotNone(self.store.find_task(run, "a"))
