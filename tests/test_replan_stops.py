"""Planning again halfway while the person answers, cancels, pauses or reopens the job, or the supervisor dies."""
from __future__ import annotations

import unittest
from unittest import mock

from flock.control import mail, size as sizes
from flock.control.replan import DROPPED
from tests.helpers import TeamTest, reply, task
from tests.test_replan import HALFWAY, NEW, OLD, agreed, ask


class Meanwhile(TeamTest):
    def thinking(self) -> None:
        self.wait(lambda: self.store.one("SELECT 1 x FROM chats WHERE kind='plan' AND ended_at IS NULL"), what="the planner")

    def rest(self) -> None:
        self.wait(lambda: not self.store.supervisor_alive(), what="the supervisor to rest")

    def delivered(self, answer: str) -> None:
        """At L0, web waits for its approval, and the planner is told that it is finished."""
        self.agents({"match": f"{HALFWAY}(?s:.*)Finished tasks:\\n- web:", "sleep": 3, "reply": agreed(NEW, task("api", scope=["api.txt"]))},
                    {"match": "más contraste", "write": {"web.txt": "2"}, "reply": reply()},
                    {"match": "Task: web", "write": {"web.txt": "1"}, "reply": reply()}, {"match": "Task: api", "sleep": 1.5, "reply": ask()})
        self.session.start("una tienda", plan=agreed(OLD, task("api", scope=["api.txt"]), task("web", scope=["web.txt"])), level="L0")
        self.start_engine()
        self.question("delivery")
        self.thinking()
        self.session.answer(answer)
        self.assertNotIn("ya no hacen falta", self.question("plan")["text"])

    def test_work_approved_while_the_planner_thinks_is_not_dropped(self):
        self.delivered("aprobar")
        self.session.answer("ok")
        self.wait(lambda: self.status("web") == "done", timeout=15, what="web to be merged")
        self.assertEqual(self.on_branch("web.txt"), "1")

    def test_work_sent_back_while_the_planner_thinks_is_not_dropped(self):
        self.delivered("más contraste")
        self.session.answer("ok")
        self.question("delivery")
        web = self.store.find_task(self.store.last_run()["id"], "web")
        self.assertEqual((web["status"], open(f"{web['worktree']}/web.txt").read()), ("waiting_human", "2"))

    def test_a_planner_that_fails_does_not_approve_the_plan_that_the_person_corrected(self):
        self.agents({"match": f"{HALFWAY}(?s:.*)sin cache", "reply": "no es un plan"},
                    {"match": HALFWAY, "reply": agreed(NEW, task("api"), task("cache", after=["api"]))},
                    {"match": "-> int", "write": {"api.txt": "1"}, "reply": reply()}, {"match": "Task: api", "reply": ask()})
        run_id = self.session.start("una tienda", plan=agreed(OLD, task("api")), level="L1")
        self.start_engine()
        first = self.question("plan")
        self.session.answer("sin cache")
        again = self.wait(lambda: next((q for q in mail.open_questions(self.store) if q["id"] != first["id"]), None), what="to be asked again")
        self.assertEqual((again["kind"], self.store.run(run_id)["status"]), ("plan", "awaiting_plan"))
        self.assertIn("El plan no es válido", again["text"])
        self.assertIn("cache", again["text"])

    def test_the_new_plan_that_was_cancelled_is_asked_again_when_the_job_is_reopened(self):
        self.agents({"match": HALFWAY, "reply": agreed(NEW, task("api"))}, {"match": "-> int", "write": {"api.txt": "1"}, "reply": reply()},
                    {"match": "Task: api", "reply": ask()})
        self.session.start("una tienda", plan=agreed(OLD, task("api")), level="L1")
        self.start_engine()
        self.question("plan")
        self.session.answer("cancelar")
        self.rest()
        self.assertEqual(self.store.last_run()["status"], "cancelled")
        with mock.patch.object(self.session, "ensure_supervisor", return_value=True):
            self.session.resume()
        self.start_engine()
        self.assertEqual([q["kind"] for q in mail.open_questions(self.store)], ["plan"])
        self.session.answer("ok")
        self.question("merge")

    def test_the_stalled_task_that_ended_the_job_is_asked_again_when_it_is_reopened(self):
        self.agents({"match": HALFWAY, "reply": "no es un plan"}, {"match": "Task: api", "reply": ask()})
        self.session.start("una tienda", plan=agreed(OLD, task("api")))
        self.start_engine()
        self.question("stalled")
        self.session.answer("parar")
        self.rest()
        with mock.patch.object(self.session, "ensure_supervisor", return_value=True):
            self.session.resume()
        self.assertEqual((self.status("api"), [q["kind"] for q in mail.open_questions(self.store)]), ("waiting_human", ["stalled"]))

    def test_paused_and_then_cancelled_while_the_planner_thinks(self):
        self.agents({"match": HALFWAY, "times": 2, "sleep": 20, "reply": "tarde"}, {"match": HALFWAY, "reply": agreed(NEW, task("api"))},
                    {"match": "-> int", "write": {"api.txt": "1"}, "reply": reply()}, {"match": "Task: api", "reply": ask()})
        run_id = self.session.start("una tienda", plan=agreed(OLD, task("api")), level="L2")
        for stop in (self.session.pause, self.session.stop):
            self.start_engine()
            self.thinking()
            stop()
            self.rest()
            with mock.patch.object(self.session, "ensure_supervisor", return_value=True):
                self.session.resume()
        eng = self.start_engine()
        self.question("merge")
        self.assertEqual((self.on_branch("api.txt"), eng._again(run_id)["count"], eng._again(run_id)["open"]), ("1", 1, False))


class Again(TeamTest):
    def replan(self, eng, run_id: str, key: str, new: dict) -> None:
        """One change of plan, from the task that asks for it to the job running with it."""
        eng._ask_replan(self.store.find_task(run_id, key), "no se puede")
        self.assertTrue(eng._replan_due(self.store.run(run_id)))
        eng.accept_plan(self.store.run(run_id), new, [])
        self.assertFalse(eng._replan_due(self.store.run(run_id)))

    def test_what_an_approved_plan_said_and_nobody_read_yet_still_arrives(self):
        """A supervisor that died before the turn began puts the letter back, and the next plan threw it away."""
        run_id, eng = self.session.start("x", plan=agreed(OLD, task("api"), task("web")), level="L2"), self.idle_engine()
        api = self.store.find_task(run_id, "api")
        self.store.update("tasks", api["id"], session_id="s", started_at=1.0)
        new = agreed(NEW, task("api", what="Return cents"), task("web"))
        self.replan(eng, run_id, "web", new)
        mail.take(self.store, run_id, "api")
        self.store.update("tasks", api["id"], status="running")
        eng.recover()
        self.assertEqual(self.status("api"), "ready")
        self.replan(eng, run_id, "web", new)
        self.assertIn("Return cents", mail.render(mail.pending(self.store, run_id, "api")))

    def test_what_a_small_change_asked_does_not_change_the_plan_that_replaced_it(self):
        run_id, eng = self.session.start("x", single=task("cambio"), level="L2"), self.idle_engine()
        sizes.write(self.store, run_id, size="small")
        self.session.set_size("full")
        eng._ask_replan(self.store.find_task(run_id, "cambio"), "no se puede")  # Its turn was just ending.
        eng.accept_plan(self.store.run(run_id), agreed(NEW, task("api")), [])
        self.assertFalse(eng._replan_due(self.store.run(run_id)))
        self.assertEqual(self.store.run(run_id)["status"], "running")

    def test_a_dropped_task_is_not_in_the_team(self):
        run_id, eng = self.session.start("x", plan=agreed(OLD, task("api"), task("extra", packs=["frontend"])), level="L2"), self.idle_engine()
        self.replan(eng, run_id, "api", agreed(NEW, task("api")))
        self.assertEqual(self.store.find_task(run_id, "extra")["reason"], DROPPED)
        api = {**self.store.find_task(run_id, "api"), "worktree": str(self.repo)}
        self.assertNotIn("Tarea extra", eng._prompt(self.store.run(run_id), api, None, [], False))
        self.assertEqual(eng._delegated(api), frozenset(), "nobody else will answer for its pack")

    def test_a_task_with_other_instructions_is_reviewed_again(self):
        run_id, eng = self.session.start("x", plan=agreed(OLD, task("api", scope=["a"]), task("web", scope=["w"])), level="L2"), self.idle_engine()
        for key in ("api", "web"):
            self.store.meta(f"looks:{self.store.find_task(run_id, key)['id']}", '{"looks": 3, "ts": 1, "versions": []}')
        self.replan(eng, run_id, "api", agreed(NEW, task("api", what="Return cents", scope=["a"]), task("web", scope=["w"])))
        self.assertEqual([eng._looks(self.store.find_task(run_id, k), "x")[0] for k in ("api", "web")], [0, 3])


if __name__ == "__main__":
    unittest.main()
