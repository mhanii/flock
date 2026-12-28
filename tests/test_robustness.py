"""What can go wrong around a job: two supervisors, half-written jobs, broken output, a service that fails and forgotten reminders."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from flock.adapters import invoke, registry, streams
from flock.budget.quota import Quota
from flock.common import config, gate, git, io, paths, proc
from flock.control import engine, github_bus, handoff, mail, plan as plans, size as sizes, worktrees
from flock.control.store import Store
from flock.guards import hooks, secrets
from flock.verify import commands, context, gates, packs, repo_map, review
from tests.helpers import TeamTest, plan, reply, running, task


class Turns(unittest.TestCase):
    def test_a_wait_in_milliseconds_is_not_read_as_minutes(self):
        """OpenAI writes it like this. It used to stop the account for six hours."""
        self.assertAlmostEqual(invoke.retry_after("Rate limit reached. Please try again in 584ms."), 0.584)
        self.assertAlmostEqual(invoke.retry_after("try again in 1m 30.5s"), 90.5)
        self.assertEqual(invoke.retry_after("resets in 2 days 3 hours"), 183600)

    def test_a_wait_until_a_time_is_understood(self):
        """Codex 0.180 says when with a local time, without the date if it is today."""
        now = time.mktime((2026, 12, 27, 13, 0, 0, 0, 0, -1))
        self.assertEqual(invoke.retry_after("purchase more credits or try again at 3:11 PM.", now), 2 * 3600 + 12 * 60)
        self.assertEqual(invoke.retry_after("or try again at Dec 28th, 2026 12:26 AM.", now), 11 * 3600 + 27 * 60)
        self.assertEqual(invoke.retry_after("or try again at 12:59 PM.", now), 1, "it has just passed")
        self.assertIsNone(invoke.retry_after("try again at 99:99 PM", now))

    def test_an_event_that_cannot_be_read_does_not_hang_the_agent(self):
        """Nobody empties the pipe if the reader dies, so the agent stops writing and waits until the time limit."""
        def broken(step):
            raise RuntimeError("database is locked")
        with tempfile.TemporaryDirectory() as tmp:
            done = invoke.invoke("mock", invoke.Turn("Task: a", Path(tmp), schema="worker_reply", timeout_s=20), on_step=broken)
        self.assertEqual((done.ok, done.data["status"]), (True, "done"))

    def test_half_an_emoji_in_an_answer_does_not_stop_the_task(self):
        """Models sometimes write "\\ud83d" without its other half. It cannot be saved, so the task ended in an internal error."""
        for schema in ("worker_reply", None):
            with tempfile.TemporaryDirectory() as tmp:
                script = Path(tmp) / "script.json"
                script.write_text(json.dumps([{"match": ".", "reply": json.dumps({"summary": "hecho \ud83d"}) if schema else "año \ud83d"}]), encoding="utf-8")
                done = invoke.invoke("mock", invoke.Turn("hola", Path(tmp), schema=schema, timeout_s=20), env={"FLOCK_MOCK_SCRIPT": str(script)})
            self.assertTrue(done.ok, done.error)
            json.dumps([done.text, done.data], ensure_ascii=False).encode("utf-8")
            self.assertEqual((done.data, "?" in done.text), ({"summary": "hecho ?"}, False) if schema else (None, True))

    def test_output_that_cannot_be_read_at_all_is_an_error_and_not_an_empty_success(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(streams.Codex, "event", side_effect=KeyError("item")):
            done = invoke.invoke("mock", invoke.Turn("Task: a", Path(tmp), timeout_s=20))
        self.assertEqual((done.ok, done.error_kind), (False, "unknown"))
        self.assertIn("KeyError", done.error)


@unittest.skipUnless(sys.platform == "linux", "needs /proc")
class LeftBehind(unittest.TestCase):
    def test_a_process_that_leaves_the_group_also_ends(self):
        """Agent CLIs start each command in its own session, so a server left in the background outlived the turn."""
        code = "import subprocess; print(subprocess.Popen(['sleep', '300'], start_new_session=True, stdout=subprocess.DEVNULL).pid)"
        for env in (None, {**os.environ, "A": "1"}):
            other = subprocess.Popen(["sleep", "300"], start_new_session=True)
            self.addCleanup(other.wait)
            self.addCleanup(other.kill)
            pid = int(proc.run([sys.executable, "-c", code], cwd=Path("."), timeout=20, env=env).output)
            self.addCleanup(lambda pid=pid: running(pid) and os.kill(pid, 9))
            self.assertFalse(running(pid))
            self.assertTrue(running(other.pid), "only its own")


class OneSupervisor(TeamTest):
    def test_one_that_was_asleep_is_not_replaced(self):
        """After the computer sleeps every heartbeat is old, although its owner is about to give the next one."""
        self.store.meta("supervisor", str(os.getppid()))
        self.store.meta("beat", str(time.time() - 600))
        other = Store(self.repo)
        self.addCleanup(other.close)
        waking = threading.Timer(0.5, lambda: self.store.meta("beat", str(time.time())))
        waking.start()
        self.addCleanup(waking.join)
        self.assertFalse(other.claim_supervisor())

    def test_one_that_hung_is_replaced(self):
        self.store.meta("supervisor", str(os.getppid()))
        self.store.meta("beat", str(time.time() - 600))
        self.assertTrue(self.store.claim_supervisor())

    def test_one_that_was_replaced_stops_and_touches_nothing(self):
        self.agents({"match": "Task: a", "sleep": 60, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        self.wait(lambda: self.status("a") == "running" and self.store.find_task(self.store.last_run()["id"], "a")["session_id"])
        self.store.meta("supervisor", str(os.getppid()))
        self.wait(lambda: not any(j.thread.is_alive() for j in eng.jobs.values()), timeout=20, what="its agents to end")
        time.sleep(0.5)
        self.assertEqual(self.status("a"), "running", "the task belongs to the other one now")
        self.assertEqual(self.store.meta("supervisor"), str(os.getppid()))


class Starting(TeamTest):
    def test_a_job_appears_whole_or_not_at_all(self):
        """A supervisor that is still alive looks every quarter of a second. One without tasks looked finished to it."""
        seen, other, add = [], Store(self.repo), self.store.add_task
        self.addCleanup(other.close)

        def slow(*args, **more):
            seen.append(other.active_run())
            return add(*args, **more)
        with mock.patch.object(self.store, "add_task", slow):
            self.session.start("x", plan=plan(task("a"), task("b")), rounds=3)
        self.assertEqual(seen, [None, None])
        self.assertIsNotNone(other.active_run())

    def test_a_reminder_without_an_open_job_arrives(self):
        mail.add_timer(self.store, run_id=None, to="human", text="mira el horno", delay_s=1)
        self.start_engine()
        self.wait(lambda: self.store.one("SELECT 1 x FROM messages WHERE text LIKE '%horno%'"), timeout=10, what="the reminder")


class Service(TeamTest):
    def test_a_service_that_keeps_failing_passes_the_plan_to_the_next_account(self):
        self.agents({"match": "Goal:", "times": 2, "fail": "NOT_FOUND (code 404)", "usage": [0, 0, 0]},
                    {"match": "Goal:", "reply": plan(task("a"))}, {"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        self.session.start("algo", level="L2")
        self.start_engine()
        self.question("merge")
        self.assertEqual([t["account"] for t in self.store.all("SELECT account FROM turns WHERE kind='plan' ORDER BY id")], ["uno", "uno", "dos"])

    def test_a_tiny_wait_is_not_a_storm_of_retries(self):
        quota = Quota(self.session.config)
        self.addCleanup(quota.close)
        self.assertGreater(quota.trip("uno", "default", "429", 0.2) - time.time(), 3)


class FinalReview(TeamTest):
    settings = {"critic": {"mode": "final"}}
    BODY = "".join(f"x{n} = {n}\n" for n in range(30))

    def job(self, *reviews: dict) -> str:
        self.agents(*reviews, {"match": "Task: a \\(continued.*falta y", "times": 1, "write": {"a.py": self.BODY + "y = 1\n"}, "reply": reply()},
                    {"match": "Task: a \\(continued.*falta z", "times": 1, "write": {"a.py": self.BODY + "y = 1\nz = 1\n"}, "reply": reply()},
                    {"match": "Task: a", "write": {"a.py": self.BODY}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        return self.question("merge")["text"]

    @staticmethod
    def says(message: str, **rule) -> dict:
        return {"match": "You review a change", **rule, "reply": {"verdict": "REVISE", "summary": message, "issues": [
            {"severity": "P1", "rule": "bug", "message": message, "file": "a.py", "line": 1, "fix_hint": "ponlo"}]}}

    def test_what_was_corrected_is_looked_at_again(self):
        self.job(self.says("falta y", times=1), self.says("falta z", times=1),
                 {"match": "You review a change", "reply": {"verdict": "PASS", "summary": "completo", "issues": []}})
        self.assertIn("z = 1", self.on_branch("a.py"))
        self.assertEqual(len(self.store.all("SELECT 1 FROM gates WHERE gate='critic'")), 3)

    def test_it_ends_and_says_what_is_left(self):
        self.session.config["critic"]["rounds"] = 1
        text = self.job(self.says("falta y", times=1), self.says("falta z"))
        self.assertEqual(len(self.store.all("SELECT 1 FROM gates WHERE gate='critic'")), 2)
        self.assertIn("falta z", text)


class Roles(unittest.TestCase):
    def test_the_planner_can_use_the_roles_without_configuring_anything(self):
        self.assertEqual(sorted(config.DEFAULTS["roles"]), sorted(context.list_roles()))

    def test_a_role_that_changes_no_files_says_so(self):
        """Work given to it would be thrown away."""
        self.assertEqual([r for r in context.list_roles() if context.load_role(r, paths.DATA)["read_only"]], ["research"])


class RolesInThePlan(TeamTest):
    def test_the_planner_knows_which_role_cannot_build(self):
        self.agents({"match": "Roles: architect \\(Arquitectura\\).*research \\(Investigación, read-only\\)", "reply": plan(task("a", role="qa"))})
        self.session.start("algo")
        self.start_engine()
        self.assertIn("rol qa", self.question("plan")["text"])


class Agreements(TeamTest):
    WHAT = "precio(hora: int) -> float, en euros. Lo hace api"

    def test_every_worker_and_the_final_review_read_what_was_agreed(self):
        self.session.config["critic"]["mode"] = "final"
        body, agreed = "".join(f"x{n} = {n}\n" for n in range(30)), "(?s:.*)precio\\(hora"
        self.agents({"match": f"You review a change{agreed}", "reply": {"verdict": "PASS", "summary": "lo cumple", "issues": []}},
                    {"match": "Goal:", "reply": {**plan(task("api", scope=["api.py"]), task("web", scope=["web.py"])), "interfaces": [self.WHAT]}},
                    *({"match": f"Task: {k}\\n{agreed}", "write": {f"{k}.py": body}, "reply": reply()} for k in ("api", "web")))
        self.session.start("algo")
        self.start_engine()
        self.assertIn(self.WHAT, self.question("plan")["text"], "the person approves it too")
        self.session.change_task("web", difficulty="advanced")
        self.assertIn(self.WHAT, self.question("plan")["text"])
        self.session.answer("ok")
        self.assertIn("lo cumple", self.question("merge")["text"])
        self.assertEqual(len(self.store.all("SELECT 1 FROM turns WHERE kind='worker'")), 2)

    def test_a_plan_written_before_they_existed_is_still_good(self):
        old = {"summary": "x", "tasks": [{"key": "a", "what": "algo"}]}
        self.session.start("x", plan=old)
        self.assertEqual(self.store.interfaces(self.store.last_run()["id"]), [])


class Relief(TeamTest):
    def test_another_account_knows_what_the_one_before_did(self):
        self.agents({"match": "Another agent started this task(?s:.*)- write a.txt", "write": {"b.txt": "2"}, "reply": reply()},
                    {"match": "Task: a", "times": 1, "write": {"a.txt": "1"}, "fail": "HTTP 429: rate limit, try again in 2h"},
                    {"match": "Task: a", "reply": reply("blocked", "no sé qué se hizo")})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        self.assertEqual(self.on_branch("b.txt"), "2")
        self.assertEqual(handoff.digest(None), "")


class LongConversations(TeamTest):
    settings = {"context": {"fresh_above": 1000}}

    def corrected(self, read: int, second: str) -> None:
        """A task that fails its check once, in a conversation that had to read `read` tokens, and is fixed if the next prompt has `second`."""
        self.agents({"match": second, "write": {"a.py": "ok = True\n"}, "reply": reply()},
                    {"match": "Task: a", "times": 1, "write": {"a.py": "raise SystemExit('boom')\n"}, "reply": reply()},
                    {"match": "Task: a", "reply": reply("blocked", "no es lo que esperaba leer")})
        finish = streams.Codex.finish

        def measured(parser):
            parser.out.usage.context_tokens = read
            return finish(parser)
        with mock.patch.object(streams.Codex, "finish", measured):
            self.session.start("x", plan=plan(task("a", verify=[["python", "-B", "-c", "import a"]])))
            self.start_engine()
            self.question("merge")

    def test_a_correction_after_a_long_one_starts_again_with_a_summary(self):
        self.corrected(1001, "What it did last(?s:.*)write a.py(?s:.*)did not pass(?s:.*)boom")
        self.assertEqual(len(self.events("fresh")), 1)

    def test_a_short_one_goes_on(self):
        self.corrected(1000, r"\(continued\)(?s:.*)boom")
        self.assertEqual(self.events("fresh"), [])


class Spending(TeamTest):
    def test_codex_counts_only_this_turn_of_a_resumed_conversation(self):
        """Measured with codex-cli 0.178: turn.completed has the total since the conversation began."""
        self.agents({"match": r"\(continued\)(?s:.*)boom", "write": {"a.py": "ok = True\n"}, "reply": reply(), "usage": [3000, 1600, 30]},
                    {"match": "Task: a", "write": {"a.py": "raise SystemExit('boom')\n"}, "reply": reply(), "usage": [1000, 100, 10]})
        self.session.start("x", plan=plan(task("a", verify=[["python", "-B", "-c", "import a"]])))
        self.start_engine()
        self.question("merge")
        turns = self.store.all("SELECT input, cached, output FROM turns WHERE kind='worker' ORDER BY id")
        self.assertEqual([tuple(t.values()) for t in turns], [(1000, 100, 10), (2000, 1500, 20)])


class InstalledSkills(TeamTest):
    def tools_off(self) -> set[str]:
        """What Claude is told not to use in a real job of this project."""
        seen, build = [], registry.build_argv

        def watch(manifest, command, **more):
            argv = build(registry.get("claude"), "claude", **more)
            seen.append(set(argv[argv.index("--disallowedTools") + 1].split(",")))
            return build(manifest, command, **more)
        self.agents({"match": "Task: a", "write": {"a.py": "ok = True\n"}, "reply": reply()})
        with mock.patch.object(registry, "build_argv", watch):
            self.session.start("x", plan=plan(task("a")))
            self.start_engine()
            self.question("merge")
        self.assertTrue(seen)
        return seen[0]

    def test_they_are_off(self):
        off = self.tools_off()
        self.assertLessEqual({"Skill", "Workflow", "ReportFindings", "SendMessage"}, off)
        self.assertNotIn("Agent", off)

    def test_a_project_can_turn_them_on(self):
        (self.repo / "flock.toml").write_text("[context]\nskills = true\n", encoding="utf-8")
        self.session.config.update(config.load(self.repo))
        off = self.tools_off()
        self.assertNotIn("Skill", off)
        self.assertLessEqual({"Workflow", "ReportFindings"}, off)


class Reopened(TeamTest):
    def test_a_job_reopened_while_its_supervisor_is_alive_goes_on(self):
        """A reminder keeps the supervisor alive after `flk stop`. The task said running, nobody was on it, and the job ended as failed."""
        self.agents({"match": "Task: a", "times": 1, "sleep": 60, "reply": reply()}, {"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        mail.add_timer(self.store, run_id=None, to="human", text="mira", delay_s=3600)
        eng = self.start_engine()
        self.wait(lambda: self.store.find_task(self.store.last_run()["id"], "a")["session_id"])
        self.session.stop()
        self.wait(lambda: not any(k.startswith("task:") for k in eng.jobs), what="its agent to end")
        self.session.resume()
        self.question("merge")
        self.assertEqual(self.on_branch("a.txt"), "x")


class Answers(TeamTest):
    def test_an_option_that_sounds_like_later_is_an_answer(self):
        """The question was opened again each time, for ever."""
        ask = reply("question", question={"text": "¿Se guarda antes o después de avisar?", "options": ["antes", "después"]})
        self.agents({"match": "human: después", "write": {"a.txt": "x"}, "reply": reply()}, {"match": "Task: a", "reply": ask})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("worker")
        self.session.answer("2")
        self.wait(lambda: self.status("a") == "done", timeout=10, what="the answer to arrive")


class Budget(TeamTest):
    def test_only_a_no_ends_the_job(self):
        """'sí, sigue' is not one of the short answers that Flock knows, and it cancelled everything."""
        run_id = self.session.start("x", plan=plan(task("a")), budget=1)
        self.store.insert("turns", ts=time.time(), run_id=run_id, kind="worker", billing="api", usd=2)
        self.start_engine()
        first = self.question("budget")["id"]
        self.session.answer("sí, sigue")
        again = self.wait(lambda: next((q for q in mail.open_questions(self.store) if q["id"] != first), None), timeout=5, what="the question again")
        self.assertEqual((again["kind"], self.store.run(run_id)["status"]), ("budget", "running"))
        self.session.answer("parar")
        self.wait(lambda: self.store.run(run_id)["status"] == "cancelled")


class Stopped(TeamTest):
    def cancelled(self) -> None:
        eng = self.start_engine()
        self.wait(lambda: self.store.last_run()["finished_at"], what="the person to stop it")
        self.wait(lambda: not eng.jobs or self.store.last_run()["status"] != "cancelled", what="everything to end")
        self.assertEqual((self.store.last_run()["status"], mail.open_questions(self.store)), ("cancelled", []))

    def test_a_job_stopped_during_the_last_checks_stays_stopped(self):
        """The checks of a pack take minutes. Then it asked to merge a job that had been cancelled."""
        self.session.start("x", plan=plan(task("a")))
        with mock.patch.object(engine.Engine, "_packs_on_the_whole", lambda *_: self.session.stop() or True):
            self.cancelled()

    def test_a_plan_that_arrives_after_stopping_does_not_start_the_job(self):
        self.session.start("x", level="L2")
        check = plans.check
        with mock.patch.object(plans, "check", lambda *a, **k: self.session.stop() and check(*a, **k)):
            self.cancelled()


class CancelledTask(TeamTest):
    def test_what_is_cancelled_while_it_is_being_integrated_is_not_delivered(self):
        merge = worktrees.merge

        def slow(into, branch, message):
            files = merge(into, branch, message)
            if message.startswith("Integrar b"):  # The checks of the whole run now, and the person does not want it any more.
                self.session.cancel_task("b")
            return files
        self.session.start("x", plan=plan(task("a"), task("b", after=["a"])))
        with mock.patch.object(worktrees, "merge", slow):
            self.start_engine()
            text = self.question("merge")["text"]
        self.assertIn("b: SIN TERMINAR", text)
        self.assertEqual(git.out(self.repo, "ls-tree", "--name-only", self.store.last_run()["branch"]).split(), ["README.md", "a.txt"])


class LostMail(TeamTest):
    def test_a_supervisor_that_dies_before_the_agent_starts_does_not_lose_its_mail(self):
        """With a conversation from before, the message was marked as read, and nobody had read it."""
        run_id = self.session.start("x", plan=plan(task("a")))
        a = self.store.find_task(run_id, "a")
        self.store.update("tasks", a["id"], status="running", session_id="de-antes", session_account="uno", started_at=time.time(), step="")
        self.session.send("a", "cambia el puerto")
        mail.take(self.store, run_id, "a")
        self.idle_engine().recover()
        self.assertEqual([m["text"] for m in mail.pending(self.store, run_id, "a")], ["cambia el puerto"])


class MailAfterAnError(TeamTest):
    def test_an_internal_error_before_the_agent_starts_does_not_lose_its_mail(self):
        self.agents({"match": r"\(continued\)(?s:.*)pon y", "write": {"y.txt": "y"}, "reply": reply()}, {"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        with mock.patch.object(invoke, "invoke", side_effect=OSError("No space left on device")):
            self.session.send("a", "pon y")
            self.question("stalled")
        self.session.answer("reintentar")
        self.question("merge")
        self.assertIn("y.txt", git.out(self.repo, "ls-tree", "--name-only", self.store.last_run()["branch"]).split())


class DeathBetweenTwoWrites(TeamTest):
    """The process can die at any point. SystemExit stands for that: nothing after it runs."""

    def dies(self, what: str, action, *args) -> None:
        with mock.patch.object(mail, what, side_effect=SystemExit), self.assertRaises(SystemExit):
            action(*args)

    def test_nothing_waits_for_a_question_that_was_never_asked(self):
        run_id, eng = self.session.start("x", plan=plan(task("a"))), self.idle_engine()
        a = self.store.find_task(run_id, "a")
        self.dies("ask_human", eng._pause, a, "stalled", "algo", ["reintentar"])
        self.assertEqual(self.status("a"), "pending")
        self.dies("alert", eng._gate_failed, a, gate.result("guard", "ABORT", "una clave"))
        self.assertEqual(self.status("a"), "pending")
        self.dies("ask_human", eng._ask_merge, self.store.run(run_id))
        self.assertEqual(self.store.run(run_id)["status"], "running")
        self.store.update("runs", run_id, status="planning")
        self.dies("ask_human", eng.accept_plan, self.store.run(run_id), plan(task("b")), [])
        self.assertEqual(self.store.run(run_id)["status"], "planning")


class DeathWhileAnswering(TeamTest):
    def test_an_answer_that_was_not_applied_is_read_again(self):
        run_id, eng = self.session.start("x", plan=plan(task("a"))), self.idle_engine()
        self.store.update("runs", run_id, status="awaiting_plan")
        mail.ask_human(self.store, run_id=run_id, kind="plan", text="¿Vale?")
        self.session.answer("ok")
        with mock.patch.object(eng, "_answer_plan", side_effect=SystemExit), self.assertRaises(SystemExit):
            eng._apply_answers()
        self.idle_engine()._apply_answers()
        self.assertEqual(self.store.run(run_id)["status"], "running")


class LateAnswer(TeamTest):
    def test_an_answer_given_as_the_supervisor_closes_is_applied(self):
        """`flk answer` still sees it alive and starts no other."""
        run_id, serve, times = self.session.start("x", plan=plan(task("a"))), engine.Engine.serve, []

        def closing(eng):
            serve(eng)
            times.append(1)
            if len(times) == 1:
                self.session.answer("fusionar")
        with mock.patch.object(engine.Engine, "serve", closing):
            self.session.supervise()
        self.assertEqual(self.store.run(run_id)["status"], "merged")


class NewBus(TeamTest):
    def test_the_first_message_of_a_repo_without_issues_is_not_history(self):
        github_bus.poll(self.store, self.repo, "mio", [])
        github_bus.poll(self.store, self.repo, "mio", [{
            "node_id": "n1", "number": 1, "title": "t", "body": "to: human\nfrom: web@otro\ntype: request\n\nhola", "user": {"login": "ana"}, "labels": [],
            "author_association": "OWNER", "updated_at": "2026-12-24T10:01:00Z", "created_at": "2026-12-24T10:01:00Z"}])
        self.assertEqual([m["text"] for m in self.store.all("SELECT text FROM messages")], ["hola (#1)"])


class ChangeOfSize(TeamTest):
    def setUp(self):
        super().setUp()
        self.run_id = self.session.start("x", single=task("cambio"))
        sizes.write(self.store, self.run_id, size="small")

    def test_the_question_of_a_task_that_goes_away_goes_with_it(self):
        """It stayed open next to that of the plan, so `flk ok` did not know which one was meant."""
        a = self.store.find_task(self.run_id, "cambio")
        self.idle_engine()._pause(a, "worker", "¿rojo o azul?", ["rojo", "azul"])
        self.session.set_size("full")
        self.assertEqual((self.store.run(self.run_id)["status"], mail.open_questions(self.store)), ("planning", []))


class ChangeOfSizeInPause(TeamTest):
    def test_a_paused_job_stays_paused(self):
        run_id = self.session.start("x", single=task("cambio"))
        sizes.write(self.store, run_id, size="small")
        self.session.pause()
        self.session.set_size("full")
        self.assertEqual(self.store.run(run_id)["status"], "paused")
        with mock.patch.object(self.session, "ensure_supervisor", return_value=True):
            self.session.resume()
        self.assertEqual(self.store.run(run_id)["status"], "planning")


class Guard(unittest.TestCase):
    KEY = "sk-" + "proj-" + "a1B2" * 8

    def test_a_credential_cannot_hide_in_a_line_that_looks_like_a_header(self):
        diff = f"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -3 +3,3 @@ def f():\n-- viejo\n+hola\n+++ {self.KEY}\n+fin\n@@ -9,0 +12 @@\n+@@ {self.KEY}\n"
        self.assertEqual([(h["file"], h["line"]) for h in secrets.scan_diff(diff)], [("x", 4), ("x", 12)])

    def test_the_lines_and_files_are_counted_as_git_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git.run(root, "init", "-q")
            (root / "a.txt").write_text("uno\ndos\ntres\n", encoding="utf-8")
            git.commit_all(root, "a")
            (root / "a.txt").write_text("uno\n-- dos\n++ tres\ncuatro\u2028cinco\n", encoding="utf-8")
            (root / "b.txt").write_text("sin salto final", encoding="utf-8")
            for context_lines in (0, 3):
                self.assertEqual(list(secrets.added_lines(git.snapshot_diff(root, "HEAD", context=context_lines))),
                                 [("a.txt", 2, "-- dos"), ("a.txt", 3, "++ tres"), ("a.txt", 4, "cuatro\u2028cinco"), ("b.txt", 1, "sin salto final")])


class BigProjects(unittest.TestCase):
    def test_a_repo_with_many_files_does_not_take_minutes(self):
        names = [f"src/m{n}/file.txt" for n in range(20_000)]
        with mock.patch.object(repo_map, "files", return_value=names):
            start = time.monotonic()
            text = repo_map.build(Path("."), scope=["src"], max_chars=2000)
        self.assertLess(time.monotonic() - start, 5)
        self.assertIn("more files", text)


class Identity(unittest.TestCase):
    def test_git_without_a_name_can_still_commit(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}):
            git.run(Path(tmp), "init", "-q")
            git.run(Path(tmp), "config", "user.email", "ana@" + "example.com")
            (Path(tmp) / "a").write_text("1", encoding="utf-8")
            self.assertTrue(git.commit_all(Path(tmp), "a"))
            self.assertEqual(git.out(Path(tmp), "log", "-1", "--format=%an %ae"), "Flock ana@" + "example.com")


class Repo(unittest.TestCase):
    """A small project with a contract, and what an agent may leave in it."""
    KEY = "ghp_" + "a1B2" * 9

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="flock-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.new("repo")

    def new(self, name: str) -> Path:
        root = self.tmp / name
        (root / "docs").mkdir(parents=True)
        git.run(root, "init", "-q", "-b", "main")
        git.run(root, "config", "user.email", "test@example.com")
        git.run(root, "config", "user.name", "Test")
        (root / "docs" / "CONTRACT.md").write_text("acuerdo\n", encoding="utf-8")
        git.commit_all(root, "inicio")
        return root

    def guard(self) -> dict:
        return gates.guard(self.repo, "HEAD", {"scope": []}, git.changed_files(self.repo, "HEAD"))


class HiddenFiles(Repo):
    def test_a_credential_in_a_file_that_git_does_not_show_as_text(self):
        """PowerShell 5.1 writes UTF-16 with `>`, and many projects mark their notebooks with -diff."""
        (self.repo / ".gitattributes").write_text("*.ipynb -diff\n", encoding="utf-8")
        (self.repo / "año 1.env").write_bytes(f"A=1\r\nTOKEN={self.KEY}\r\n".encode("utf-16"))
        (self.repo / "a.ipynb").write_text(f"{{\n{self.KEY}\n}}\n", encoding="utf-8")
        (self.repo / "logo.png").write_bytes(b"\x89PNG\r\n\0\xff\xc3\x28 ana@" + b"gmail.com\n")
        res = self.guard()
        self.assertEqual((res["verdict"], [(i["rule"], i["file"], i["line"]) for i in res["issues"]]),
                         ("ABORT", [("guard.secret", "a.ipynb", 2), ("guard.secret", "año 1.env", 2)]))
        git.run(self.repo, "add", "--all")
        self.assertEqual(len(hooks.check_staged(self.repo / "docs")[0]), 2)


class Private(TeamTest):
    KEY = "ghp_" + "a1B2" * 9

    def test_a_credential_in_the_name_of_a_file_or_of_a_task(self):
        (self.repo / f"{self.KEY}.txt").write_text("x\n", encoding="utf-8")
        res = gates.guard(self.repo, "HEAD", task("a"), git.changed_files(self.repo, "HEAD"))
        self.assertEqual(res["verdict"], "ABORT")
        self.assertNotIn(self.KEY, json.dumps(res), "it must not travel into logs or prompts")
        (self.repo / f"{self.KEY}.txt").unlink()
        git.run(self.repo, "reset", "-q")
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start(f"usa {self.KEY}", plan=plan({**task("a"), "title": f"Con {self.KEY}"}))
        self.start_engine()
        self.question("merge")
        self.session.merge()
        self.assertNotIn(self.KEY, git.out(self.repo, "log", "--format=%B"))

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_other_users_cannot_open_what_flock_keeps(self):
        for folder in (self.repo / ".flock", paths.user_home()):
            self.assertEqual(folder.stat().st_mode & 0o077, 0, folder)


class Credentials(unittest.TestCase):
    def test_a_word_of_an_example_does_not_hide_a_real_key(self):
        real = "Zq8Lm2Xc9Vb4Nk7Tr1Wd"
        for text in ("sk-proj-" + real + "-example", "sk-ant-" + "your" + real, "ghp_" + real + "xxxxxx" + real):
            self.assertEqual((secrets.scan_line(f"K={text}") or [""])[0], "P0", text)
            self.assertNotIn(real, secrets.redact(f"K={text}"))

    def test_more_services(self):
        for text in ("aws_secret_access_key = " + "wJa1rXUt/K7MDENG+bPx" * 2, "AccountKey=" + "aB3d" * 21 + "aB==", "GOCSPX" + "-" + "a1B2" * 7,
                     "SG." + "a1B2c3" * 3 + "a1B2." + "a1B2c3" * 7 + "a", "shpat" + "_" + "0a1b" * 8, "whsec" + "_" + "a1B2" * 8):
            self.assertEqual((secrets.scan_line(text) or [""])[0], "P0", text[:12])
        for text in ("aws_secret_access_key = os.environ['AWS_SECRET_ACCESS_KEY']", "integrity sha512-" + "aB3d" * 21 + "aB==", "SG.name.other"):
            self.assertIsNone(secrets.scan_line(text), text)

    def test_other_services(self):
        for key in ("sk_" + "live_" + "a1B2" * 6, "glpat-" + "a1B2" * 5, "npm_" + "a1B2" * 9, "hf_" + "a1B2" * 9, "ASIA" + "C1" * 8,
                    "xapp-1-" + "A1B2" * 8, "-----BEGIN PGP PRIVATE KEY " + "BLOCK-----"):
            self.assertEqual((secrets.scan_line(f'k = "{key}"') or [""])[0], "P0", key)
        for name in ("sk_" + "test_" + "a1B2" * 6, "npm_config_registry", "hf_hub_download", "ASIAPACIFIC"):
            self.assertIsNone(secrets.scan_line(name), name)

    def test_the_gaps_of_an_example_file_are_not_credentials(self):
        """They stopped the task and raised an alert, with nothing to correct."""
        for text in ("sk-proj-" + "x" * 32, "sk-ant-" + "your-api-key-goes-here", "sk-proj-" + "tu-clave-de-openai-aqui", "ghp_" + "X" * 36,
                     "AKIAIOSFODNN7" + "EXAMPLE"):
            self.assertIsNone(secrets.scan_line(f"KEY={text}"), text)
            self.assertEqual(secrets.scan_line(f"KEY={text} ghp_" + "a1B2" * 9)[0], "P0", "a real one next to it still counts")


class AfterTheGuard(Repo):
    def check(self, code: str) -> list[dict]:
        (self.repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        return gates.run(self.repo, "HEAD", {"scope": ["a.py"], "verify": [["python", "-c", code]]}, config.DEFAULTS, [], self.tmp / "logs")

    def test_what_the_tests_write_does_not_reach_git_unseen(self):
        """The commands are the agent's code, and everything in the folder is committed when they end."""
        for code in ("open('docs/CONTRACT.md', 'w').write('otro')", "open('b.txt', 'w').write('ghp_' + 'a1B2' * 9)"):
            self.assertEqual(self.check(code)[-1]["verdict"], "ABORT", code)
            git.run(self.repo, "reset", "--hard", "-q")
        self.assertEqual([r["verdict"] for r in self.check("open('informe.txt', 'w')")], ["PASS", "PASS"])

    def test_a_repo_that_the_tests_make_does_not_hide_its_files(self):
        """Nobody has searched them for credentials, and Git would not keep them."""
        last = self.check("import subprocess; subprocess.run(['git', 'init', '-q', 'web'], check=True); open('web/a.txt', 'w').write('ghp_' + 'a1B2' * 9)")[-1]
        self.assertEqual((last["verdict"], [i["rule"] for i in last["issues"]]), ("FAIL", ["guard.nested_repo"]))


class RepoInside(Repo):
    def nested(self, commit: bool) -> None:
        (self.repo / "web").mkdir()
        (self.repo / "web" / "app.js").write_text("1\n", encoding="utf-8")
        git.run(self.repo / "web", "init", "-q")
        if commit:
            git.run(self.repo / "web", "-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-q", "--allow-empty", "-m", "a")

    def test_the_files_of_a_repo_inside_another_are_not_lost(self):
        """`create-next-app` makes one. Git then saves only a reference, without the files, or refuses to commit anything."""
        for commit in (False, True):
            with self.subTest(commit=commit):
                self.nested(commit)
                res = self.guard()
                self.assertEqual((res["verdict"], [(i["rule"], i["file"]) for i in res["issues"]]), ("FAIL", [("guard.nested_repo", "web")]))
                for file in (self.repo / "web" / ".git").rglob("*"):
                    file.chmod(0o700)  # Git makes its objects read-only, and Windows does not delete those.
                shutil.rmtree(self.repo / "web" / ".git")
                git.run(self.repo, "reset", "-q")
                self.assertEqual(self.guard()["verdict"], "PASS")
                shutil.rmtree(self.repo / "web")
                git.run(self.repo, "reset", "-q")

    def test_it_does_not_hide_a_credential_next_to_it(self):
        self.nested(False)
        (self.repo / "b.txt").write_text("ghp_" + "a1B2" * 9, encoding="utf-8")
        self.assertEqual(self.guard()["verdict"], "ABORT")

    def test_a_submodule_is_not_a_mistake(self):
        git.run(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(self.new("other")), "libs/other")
        self.assertEqual(self.guard()["verdict"], "PASS")


class ReviewAnswers(unittest.TestCase):
    @staticmethod
    def verdict(verdict: str, *severities: str) -> str:
        issues = [{"severity": s, "file": None, "line": None, "rule": "bug", "message": "x", "fix_hint": None} for s in severities]
        return review.to_gate("critic", {"verdict": verdict, "summary": "", "issues": issues}, duration_s=0, cost_usd=0)["verdict"]

    def test_a_serious_finding_counts_wherever_it_is(self):
        self.assertEqual(self.verdict("REVISE", *["P2"] * 6, "P0"), "FAIL")

    def test_asking_for_changes_without_saying_which_is_not_an_approval(self):
        self.assertEqual(self.verdict("REVISE"), "ESCALATE")
        self.assertEqual((self.verdict("REVISE", "P2"), self.verdict("PASS")), ("PASS", "PASS"))


class ReviewOfManyFiles(Repo):
    def test_the_names_do_not_travel_in_the_command_line(self):
        """Windows allows 32,000 characters and Linux two million: a big change ended in an error."""
        for n in range(300):
            (self.repo / f"file-{n}.txt").write_text("hola\n", encoding="utf-8")
        for name in ("Package-Lock.json", "docs/logo.SVG"):
            (self.repo / name).write_text("ruido\n", encoding="utf-8")
        longest, run = [], git.run

        def watch(cwd, *args, **more):
            longest.append(sum(map(len, args)))
            return run(cwd, *args, **more)
        with mock.patch.object(git, "run", watch):
            text, names = review.diff(self.repo, "HEAD")
        self.assertLess(max(longest), 1000)
        self.assertEqual((len(names), text.count("+hola"), "ruido" in text), (300, 300, False))

    @unittest.skipIf(os.name == "nt", "Windows does not allow this name")
    def test_a_name_that_begins_with_a_colon(self):
        (self.repo / ":a.txt").write_text("hola\n", encoding="utf-8")
        self.assertIn("+hola", review.diff(self.repo, "HEAD")[0])


class GitPreferences(Repo):
    def test_the_names_are_right_with_other_prefixes(self):
        (self.repo / "a.txt").write_text(self.KEY + "\n", encoding="utf-8")
        for option in ("diff.mnemonicPrefix", "diff.noprefix"):
            git.run(self.repo, "config", option, "true")
            self.assertEqual(self.guard()["issues"][0]["file"], "a.txt", option)
            self.assertIn("+++ b/a.txt", git.snapshot_diff(self.repo, "HEAD"), option)
            git.run(self.repo, "add", "--all")
            self.assertTrue(hooks.check_staged(self.repo)[0][0].startswith("a.txt:"), option)


class WrongSettings(TeamTest):
    def test_a_value_of_the_wrong_kind_is_explained(self):
        for text, part in (("view = false", "view"), ('critic = "off"', "critic"), ("limits = 3", "limits"), ('packs = ["frontend"]', "packs"),
                           ('[limits]\nmax_parallel = "3"', "limits.max_parallel"), ('[quota]\nreserve_pct = "9"', "quota.reserve_pct"),
                           ('[work]\ngeneral = ["uno"]', "work.general")):
            (self.repo / "flock.toml").write_text(text + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, f"- {part} "):
                config.load(self.repo)

    def test_a_mistake_while_it_works_does_not_stop_the_supervisor(self):
        watch = config.Watch(config.load(self.repo), self.repo)
        (self.repo / "flock.toml").write_text("view = false\n", encoding="utf-8")
        self.assertFalse(watch.refresh())
        (self.repo / "flock.toml").write_text("[view]\nwindow = false\n", encoding="utf-8")
        self.assertTrue(watch.refresh())


class SettingsElsewhere(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Windows asks for a permission to create links")
    def test_a_linked_file_is_changed_and_not_replaced(self):
        """People keep their settings in a repo of their own and link them."""
        with tempfile.TemporaryDirectory() as tmp:
            real, link = Path(tmp) / "real.toml", Path(tmp) / "config.toml"
            real.write_text('permissions = "auto"\n', encoding="utf-8")
            link.symlink_to(real)
            config.update(link, {"permissions": "sandbox"})
            self.assertTrue(link.is_symlink())
            self.assertEqual(config.read(real)["permissions"], "sandbox")


class Submodules(Repo):
    def test_the_root_of_a_submodule_is_its_folder(self):
        """It was a folder inside .git, so Flock worked on Git's own files."""
        git.run(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(self.new("other")), "libs/other")
        inside = self.repo / "libs" / "other"
        self.assertEqual(git.toplevel(inside / "docs"), inside)
        git.run(inside, "worktree", "add", "-q", str(self.tmp / "linked"))
        self.assertEqual(git.toplevel(self.tmp / "linked"), inside)
        self.assertEqual(git.toplevel(self.repo / "docs"), self.repo)


class BrokenPack(unittest.TestCase):
    def test_a_checker_that_fails_does_not_blame_the_agent(self):
        """docs/CONTRACT.md, section 5: that is ESCALATE."""
        with tempfile.TemporaryDirectory() as tmp:
            pack = packs.Pack(Path(tmp), {"id": "x", "variants": {"a": {"gates": ["g"]}}, "gates": []}, "a")
            res = pack.run_gate({"id": "g", "command": ["{python}", "-c", "raise SystemExit('boom')"]}, Path(tmp), {})
        self.assertEqual(res["verdict"], "ESCALATE")
        self.assertIn("boom", res["summary"])


class OldEncodings(Repo):
    def test_the_ignore_rules_of_the_person_can_be_in_any_encoding(self):
        path = self.repo / ".git" / "info" / "exclude"
        path.write_bytes("contraseñas.txt\n".encode("cp1252"))
        hooks.exclude_runtime_files(self.repo)
        self.assertTrue(path.read_bytes().startswith("contraseñas.txt\n".encode("cp1252")))
        self.assertIn(b".flock/", path.read_bytes())

    def test_the_dependencies_of_a_package_json_with_a_mark_are_installed(self):
        """Windows PowerShell 5.1 writes a byte order mark, and npm accepts it."""
        (self.repo / "package.json").write_text('{"dependencies": {"a": "1"}}', encoding="utf-8-sig")
        self.assertEqual((commands._install_command(self.repo) or [""])[0], "npm")


class SharedHooks(Repo):
    def test_the_hook_of_one_project_does_not_go_to_all(self):
        shared = self.tmp / "hooks"
        with mock.patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": str(shared)}):
            self.assertIn("flk guard", hooks.install(self.repo))
        self.assertFalse(shared.exists())
        git.run(self.repo, "config", "core.hooksPath", ".husky")
        self.assertIn("instalado", hooks.install(self.repo))
        self.assertTrue((self.repo / ".husky" / "pre-commit").is_file())


class SignedCommits(Repo):
    def test_a_key_that_cannot_sign_does_not_stop_the_work(self):
        """commit.gpgsign is for the commits of the person. In the background there may be nobody to type the password."""
        for key, value in (("commit.gpgsign", "true"), ("gpg.format", "openpgp"), ("gpg.program", "false")):
            git.run(self.repo, "config", key, value)
        git.run(self.repo, "checkout", "-q", "-b", "otra")
        (self.repo / "a.txt").write_text("1", encoding="utf-8")
        self.assertTrue(git.commit_all(self.repo, "a"))
        git.run(self.repo, "checkout", "-q", "main")
        self.assertEqual(worktrees.merge(self.repo, "otra", "unir"), [])
        self.assertTrue((self.repo / "a.txt").is_file())
        git.run(self.repo, "checkout", "-q", "otra")
        (self.repo / "b.txt").write_text("1", encoding="utf-8")
        git.commit_all(self.repo, "b")
        git.run(self.repo, "checkout", "-q", "main")
        (self.repo / "c.txt").write_text("1", encoding="utf-8")
        git.commit_all(self.repo, "c")
        self.assertEqual(worktrees.sync(self.repo, "otra"), [])
        self.assertFalse(git.ok(self.repo, "rev-parse", "-q", "--verify", "MERGE_HEAD"))


class History(TeamTest):
    KEY = "ghp_" + "a1B2" * 9

    def test_what_an_agent_committed_and_took_back_does_not_stay_in_the_history(self):
        """Once the work of the team had been merged into its folder, its own commits stayed as they were."""
        eng, run_id = self.idle_engine(), self.session.start("x", plan=plan(task("a")))
        for open_merge in (False, True):
            with self.subTest(open_merge=open_merge):
                tree = self.tmp / f"tree{open_merge}"
                git.run(self.repo, "worktree", "add", "-q", "-b", f"t{open_merge}", str(tree))
                (tree / "a.txt").write_text("de a\n", encoding="utf-8")
                git.commit_all(tree, "a")
                (self.repo / ("a.txt" if open_merge else "b.txt")).write_text(f"del equipo {open_merge}\n", encoding="utf-8")
                base = git.commit_all(self.repo, "equipo")
                self.assertEqual(bool(worktrees.sync(tree, "main")), open_merge)
                head = git.head(tree)
                for text in (self.KEY, "limpio\n"):  # The agent, on its own.
                    (tree / "a.txt").write_text(text, encoding="utf-8")
                    git.run(tree, "commit", "-qam", "x")
                self.store.add_task(run_id, task(f"t{int(open_merge)}"))
                t = self.store.find_task(run_id, f"t{int(open_merge)}")
                self.store.update("tasks", t["id"], base_sha=base, head_sha=head)
                eng._commit(self.store.task(t["id"]), tree)
                self.assertNotIn(self.KEY, git.out(tree, "log", "-p", "-m", "main..HEAD"))
                self.assertTrue(git.ok(tree, "merge-base", "--is-ancestor", base, "HEAD"))
                self.assertEqual((git.out(tree, "show", "HEAD:a.txt"), git.out(tree, "status", "--porcelain")), ("limpio", ""))


class Subagents(TeamTest):
    def test_those_of_a_resumed_conversation_count_once(self):
        """Claude Code gives them apart, in a total since the conversation began. A turn that is cut off gives no total, but the next one includes it."""
        eng = self.idle_engine()

        def turn(own, total=None, usd=None, resumed=True):
            usage = streams.Usage(*own, whole_cost=total is not None, with_helpers=total, whole_usd=usd)
            if total and not resumed:
                usage.input_tokens, usage.cached_tokens, usage.output_tokens, usage.cost_usd = *total, usd
            eng._with_helpers("s", usage)
            return usage.input_tokens, usage.cached_tokens, usage.output_tokens, usage.cost_usd and round(usage.cost_usd, 6)
        self.assertEqual(turn((10, 0, 1), (100, 0, 10), 1.0, resumed=False), (100, 0, 10, 1.0))
        self.assertEqual(turn((10, 0, 1), (150, 20, 16), 1.5), (50, 20, 6, 0.5))
        self.assertEqual(turn((30, 0, 2))[:3], (30, 0, 2))
        self.assertEqual(turn((10, 0, 1), (230, 20, 20))[:3], (50, 0, 2))
        self.assertEqual(turn((10, 0, 1), (12, 0, 1))[:3], (10, 0, 1), "the CLI began to count again")


@unittest.skipUnless(Path("/proc/self/environ").exists(), "Only Linux has /proc")
class LeftByACrash(TeamTest):
    def test_what_an_agent_left_running_ends_when_another_supervisor_continues(self):
        """The supervisor died, the agent ended, and its server, in a session of its own, kept the port."""
        run_id = self.session.start("x", plan=plan(task("a")))
        a = self.store.find_task(run_id, "a")
        child = proc.Child([sys.executable, "-c", "import subprocess, sys; print(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
                            "start_new_session=True, stdout=subprocess.DEVNULL).pid, flush=True)"], cwd=self.repo)
        self.idle_engine()._began(a["id"], child.pid)
        server = int(child.popen.stdout.readline())
        child.popen.wait()
        child.popen.stdout.close()
        self.store.update("tasks", a["id"], status="running", started_at=time.time())
        self.assertTrue(running(server))
        self.idle_engine().recover()
        self.assertFalse(running(server))


class ReviewAfterCancelling(TeamTest):
    settings = {"critic": {"mode": "task"}}

    def reviewing(self) -> None:
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()},
                    {"match": ".", "sleep": 60, "reply": {"verdict": "PASS", "summary": "", "issues": []}})
        self.session.start("x", plan=plan(task("a")))
        self.eng = self.start_engine()
        self.wait(lambda: self.store.one("SELECT 1 x FROM chats WHERE kind='review' AND ended_at IS NULL"), what="the review")

    def test_nobody_goes_on_reviewing_what_was_cancelled(self):
        self.reviewing()
        self.session.stop()
        self.wait(lambda: not self.store.one("SELECT 1 x FROM chats WHERE ended_at IS NULL"), timeout=15, what="the review to stop")

    def test_a_review_cut_off_is_not_an_approval(self):
        """Closing the supervisor also stops it. The next one has to review again."""
        self.reviewing()
        self.eng.end()
        self.assertIn(self.status("a"), ("checking", "to_check"))


@unittest.skipIf(os.name == "nt", "making a symbolic link needs a permission in Windows")
class LinksOut(Repo):
    """A cloned project or an agent may leave links to files of the person. Flock must not read, write or save through them."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "person"
        self.home.mkdir()
        self.private = self.home / "private.md"
        self.private.write_text("def only_mine(): pass\n", encoding="utf-8")

    def link(self, name: str, target) -> Path:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
        return path

    def rules(self) -> list[tuple[str, str]]:
        return [(i["rule"], i["file"]) for i in self.guard()["issues"]]

    def test_a_task_cannot_deliver_a_link_that_leaves_the_project(self):
        (self.repo / "a.txt").write_text("1", encoding="utf-8")
        (self.repo / "bin").mkdir()
        self.link("bin/a", "../a.txt")
        self.link("sub", "bin")
        self.link("ruta con espacios", "docs/CONTRACT.md")
        self.link("later", "node_modules/x")
        self.assertEqual(self.rules(), [], "links inside the project are normal")
        for target in (self.private, "../person", self.repo / "a.txt", ".git/hooks", ".flock/flock.db", "sub/../../person", "C:/Users/ana", "..\\person"):
            with self.subTest(target=target):
                path = self.link("x", target)
                self.assertEqual(self.rules(), [("guard.link", "x")])
                git.run(self.repo, "add", "x")
                self.assertEqual(self.rules(), [("guard.link", "x")])
                git.run(self.repo, "rm", "-qf", "--cached", "x")
                path.unlink()

    def test_one_that_goes_out_through_another_and_the_ones_of_before(self):
        self.link("shared", "../person")
        git.commit_all(self.repo, "a link that the project already had")
        (self.repo / "b.txt").write_text("1", encoding="utf-8")
        self.assertEqual(self.rules(), [])
        self.link("x", "shared/private.md")
        self.assertEqual(self.rules(), [("guard.link", "x")])

    def test_what_the_checks_leave_is_looked_at_too(self):
        (self.repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        for code, rule in ((f"import os; os.symlink({str(self.home)!r}, 'x')", "guard.link"),
                           ("import os, subprocess; os.mkdir('.flock'); open('.flock/flock.db', 'w'); subprocess.run(['git', 'add', '-f', '.flock'])", "guard.state")):
            res = gates.run(self.repo, "HEAD", {"scope": [], "verify": [["python", "-c", code]]}, config.DEFAULTS, [], self.tmp / "logs")[-1]
            self.assertEqual((res["verdict"], [i["rule"] for i in res["issues"]]), ("FAIL", [rule]))
            git.run(self.repo, "reset", "-q")
            git.run(self.repo, "clean", "-ffdxq")
            (self.repo / "a.py").write_text("x = 1\n", encoding="utf-8")

    def test_flock_does_not_write_through_them(self):
        self.link(".flock-setup", self.private)
        git.run(self.repo, "config", "core.hooksPath", ".husky")
        self.link(".husky/pre-commit", self.home / "new")
        self.assertEqual(commands.setup(self.repo, {"setup": [["git", "--version"]]}, self.tmp / "logs"), "")
        self.assertEqual(commands.setup(self.repo, {"setup": [["false"]]}, self.tmp / "logs")[:7], "$ false")
        self.assertIn("instalado", hooks.install(self.repo))
        self.assertTrue(os.access(self.repo / ".husky" / "pre-commit", os.X_OK))
        self.assertEqual((self.private.read_text(encoding="utf-8"), os.listdir(self.home)), ("def only_mine(): pass\n", ["private.md"]))

    def test_a_long_prompt_goes_to_a_new_file(self):
        self.link(".flock-prompt.md", self.private)
        tool = self.tmp / "tool.py"
        tool.write_text("import pathlib, re, sys\nname = re.search(r'\\.flock-prompt\\S+md', sys.argv[1])[0]\n"
                        "pathlib.Path('seen').write_text(pathlib.Path(name).read_text())\n", encoding="utf-8")
        manifest = {**registry.get("mock"), "argv": [str(tool), "{prompt}"], "capabilities": {**registry.get("mock")["capabilities"], "stdin_prompt": False}}
        with mock.patch.object(registry, "get", return_value=manifest), mock.patch.object(registry, "find_command", return_value=sys.executable):
            invoke.invoke("mock", invoke.Turn("ñ" * 30_000, self.repo, timeout_s=30))
        self.assertEqual((self.repo / "seen").read_text(encoding="utf-8"), "ñ" * 30_000)
        self.assertEqual(self.private.read_text(encoding="utf-8"), "def only_mine(): pass\n")
        self.assertEqual([p.name for p in self.repo.glob(".flock-prompt*")], [".flock-prompt.md"], "ours is removed")

    def test_no_model_reads_through_them(self):
        (self.repo / "conf").mkdir()
        (self.repo / "conf" / "private.md").write_text("1", encoding="utf-8")
        (self.repo / "app.py").write_text("def visible(): pass\n", encoding="utf-8")
        self.link("alias.py", "app.py")
        self.link("mine.py", self.private)
        self.link("roles/spy.md", self.private)
        self.link("roles/qa2.md", "../docs/CONTRACT.md")
        git.commit_all(self.repo, "a")
        shutil.rmtree(self.repo / "conf")
        self.link("conf", self.home)
        with review.workspace(self.repo, ["conf/private.md", "app.py", "mine.py"]) as folder:
            self.assertEqual(sorted(p.name for p in folder.rglob("*")), ["app.py"])
        text = repo_map.build(self.repo)
        self.assertNotIn("only_mine", text)
        self.assertEqual(text.count("visible()"), 2)
        roles = context.list_roles(self.repo)
        self.assertIn("qa2", roles)
        self.assertNotIn("spy", roles)
        self.assertIsNone(context.load_role("spy", self.repo))

    def test_a_copy_neither_takes_nor_changes_what_is_outside(self):
        source, target = self.tmp / "source", self.tmp / "target"
        for folder in (source, target):
            (folder / "js").mkdir(parents=True)
        (source / "js" / "a.js").write_text("new", encoding="utf-8")
        (source / "b.js").symlink_to("js/a.js")
        (source / "stolen.txt").symlink_to(self.private)
        (source / "css").mkdir()
        (source / "css" / "authorized_keys").write_text("new", encoding="utf-8")
        (target / "css").symlink_to(self.home)
        os.link(self.private, target / "js" / "a.js")
        io.copy_tree(source, target)
        self.assertEqual([p.as_posix() for p in io.tree(target)], ["b.js", "css/authorized_keys", "js/a.js"])
        self.assertEqual((target / "js" / "a.js").read_text(encoding="utf-8"), "new")
        self.assertEqual((self.private.read_text(encoding="utf-8"), os.listdir(self.home)), ("def only_mine(): pass\n", ["private.md"]))

    def test_the_settings_of_a_project_are_not_saved_somewhere_else(self):
        from flock.setup import pack_admin
        other = self.home / "config.toml"
        other.write_text("a = 1\n", encoding="utf-8")
        self.link("flock.toml", other)
        with self.assertRaisesRegex(ValueError, "fuera del proyecto"):
            pack_admin.enable("lean", "off", project=self.repo)
        self.assertEqual(other.read_text(encoding="utf-8"), "a = 1\n")

    def test_deleting_a_folder_does_not_touch_the_permissions_of_a_file_outside(self):
        self.private.chmod(0o600)
        worktrees._force(os.unlink, str(self.link("x", self.private)), None)
        self.assertEqual(self.private.stat().st_mode & 0o777, 0o600)
        locked = self.tmp / "pkg" / "mod"
        locked.mkdir(parents=True)
        (locked / "a").write_text("1", encoding="utf-8")
        locked.chmod(0o500)
        worktrees.remove(self.repo, str(self.tmp / "pkg"))
        self.assertFalse((self.tmp / "pkg").exists())


class SameName(Repo):
    @unittest.skipIf(os.name == "nt", "making a symbolic link needs a permission in Windows")
    def test_a_contract_that_is_a_link_is_protected_where_it_leads(self):
        (self.repo / "docs" / "CONTRACT.md").rename(self.repo / "AGREED.md")
        (self.repo / "docs" / "CONTRACT.md").symlink_to("../AGREED.md")
        git.commit_all(self.repo, "a")
        (self.repo / "AGREED.md").write_text("otro\n", encoding="utf-8")
        self.assertEqual((self.guard()["verdict"], [i["rule"] for i in self.guard()["issues"]]), ("ABORT", ["guard.contract"]))
        git.run(self.repo, "add", "--all")
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            self.assertEqual(len(hooks.check_staged(self.repo / "docs")[0]), 1)

    def test_another_way_to_write_it(self):
        git.run(self.repo, "config", "core.ignorecase", "false")
        for name in ("Docs/Contract.MD", "doc\u017f/CONTRACT.md"):  # The second is the same folder for a Mac.
            blob = git.run(self.repo, "hash-object", "-w", "--stdin", input="otro").stdout.strip()
            git.run(self.repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{name}")
            res = gates.guard(self.repo, "HEAD", {"scope": []}, [name])
            self.assertEqual(res["verdict"], "ABORT", name)


class StateFromTheRepo(Repo):
    """Whoever writes the database decides which commands run and which folders are deleted."""

    def test_a_project_that_brings_its_own_is_refused(self):
        Store(self.repo).close()
        self.assertEqual(git.changed_files(self.repo, "HEAD")[1:], [])
        git.run(self.repo, "add", "-f", ".flock/flock.db")
        with self.assertRaisesRegex(ValueError, "git rm"):
            Store(self.repo)
        git.run(self.repo, "rm", "-r", "-q", "--cached", ".flock")
        Store(self.repo).close()

    @unittest.skipIf(os.name == "nt", "making a symbolic link needs a permission in Windows")
    def test_nor_a_link_with_its_name(self):
        (self.tmp / "other").mkdir()
        (self.repo / ".flock").symlink_to(self.tmp / "other")
        Store(self.repo).close()  # The person may have put it in another disk.
        (self.tmp / "other" / "flock.db").unlink()
        git.run(self.repo, "add", "-f", ".flock")
        with self.assertRaises(ValueError):
            Store(self.repo)
        self.assertFalse((self.tmp / "other" / "flock.db").exists())


class NamesOfTasks(unittest.TestCase):
    def test_no_task_works_in_the_folder_where_all_is_joined(self):
        for name in ("main", "Main", "packs", "final", "CON", "lpt1", "human"):
            self.assertTrue(plans.safe_key(name).endswith("-task"), name)
        self.assertEqual(plans.safe_key("mainframe"), "mainframe")


class LeftByTheChecks(TeamTest):
    def test_what_the_checks_of_the_whole_leave_is_not_saved_with_the_work_of_a_pack(self):
        """Nobody looks at that commit, so it could change the contract."""
        folder = paths.user_home() / "packs" / "tidy"
        folder.mkdir(parents=True)
        (folder / "hook.py").write_text("import pathlib, sys\npathlib.Path(sys.argv[1], 'PACK.md').write_text('x')\n", encoding="utf-8")
        manifest = json.loads((paths.DATA / "packs" / "lean" / "pack.json").read_text(encoding="utf-8"))
        manifest |= {"id": "tidy", "applies_to": ["*.html"], "hooks": {"prepare": ["{python}", "{pack}/hook.py", "{workspace}"]}}
        manifest.pop("rules", None)
        (folder / "pack.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.session.config["packs"] = {"tidy": manifest["default_variant"] if "default_variant" in manifest else True}
        eng = self.idle_engine()
        run_id = self.session.start("x", single=task("web", scope=["a.html"]))
        tree = eng._integration(self.store.run(run_id))
        (tree / "docs").mkdir()
        (tree / "docs" / "CONTRACT.md").write_text("suyo", encoding="utf-8")
        (tree / "README.md").write_text("suyo", encoding="utf-8")
        eng._prepare(self.store.run(run_id), self.store.tasks(run_id)[0])
        self.assertEqual(git.out(tree, "show", "--name-only", "--format=", "HEAD"), "PACK.md")
