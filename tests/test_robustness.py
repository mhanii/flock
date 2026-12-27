"""What can go wrong around a job: two supervisors, half-written jobs, broken output, a service that fails and forgotten reminders."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from flock.adapters import invoke, registry, streams
from flock.budget.quota import Quota
from flock.common import config, gate, git, paths
from flock.control import engine, github_bus, handoff, mail, plan as plans, size as sizes, worktrees
from flock.control.store import Store
from flock.guards import secrets
from flock.verify import context, repo_map
from tests.helpers import TeamTest, plan, reply, task


class Turns(unittest.TestCase):
    def test_a_wait_in_milliseconds_is_not_read_as_minutes(self):
        """OpenAI writes it like this. It used to stop the account for six hours."""
        self.assertAlmostEqual(invoke.retry_after("Rate limit reached. Please try again in 584ms."), 0.584)
        self.assertAlmostEqual(invoke.retry_after("try again in 1m 30.5s"), 90.5)
        self.assertEqual(invoke.retry_after("resets in 2 days 3 hours"), 183600)

    def test_an_event_that_cannot_be_read_does_not_hang_the_agent(self):
        """Nobody empties the pipe if the reader dies, so the agent stops writing and waits until the time limit."""
        def broken(step):
            raise RuntimeError("database is locked")
        with tempfile.TemporaryDirectory() as tmp:
            done = invoke.invoke("mock", invoke.Turn("Task: a", Path(tmp), schema="worker_reply", timeout_s=20), on_step=broken)
        self.assertEqual((done.ok, done.data["status"]), (True, "done"))

    def test_output_that_cannot_be_read_at_all_is_an_error_and_not_an_empty_success(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(streams.Codex, "event", side_effect=KeyError("item")):
            done = invoke.invoke("mock", invoke.Turn("Task: a", Path(tmp), timeout_s=20))
        self.assertEqual((done.ok, done.error_kind), (False, "unknown"))
        self.assertIn("KeyError", done.error)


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
            if branch.endswith("/b"):  # The checks of the whole run now, and the person does not want it any more.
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
