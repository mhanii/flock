"""What an agent is told in each turn, and what Flock does with an answer that is not the usual one."""
from __future__ import annotations

import time
import unittest
from unittest import mock

from flock.common import git
from flock.control import mail
from flock.verify import context
from tests.helpers import TeamTest, plan, reply, task


class Words(unittest.TestCase):
    def test_a_role_that_changes_nothing_is_not_told_to_build(self):
        for read_only in (True, False):
            text = context.worker_static({"title": "X", "read_only": read_only, "body": "- y"}, [])
            self.assertEqual("You change no files" in text, read_only)

    def test_a_command_can_be_copied_as_it_is(self):
        text = context.worker_first({**task("a", verify=[["python", "-c", "import a; print(1)"]])}, goal="", team=[], done=[], repo_map="", env="", extra=[])
        self.assertIn("- python -c 'import a; print(1)'", text)


class Prompts(TeamTest):
    def setUp(self):
        super().setUp()
        self.prompts: list[tuple[str, str]] = []
        from flock.adapters import invoke
        original = invoke.invoke

        def spy(tool, turn, **more):
            self.prompts.append((turn.schema, turn.prompt))
            return original(tool, turn, **more)
        patch = mock.patch.object(invoke, "invoke", spy)
        patch.start()
        self.addCleanup(patch.stop)

    def told(self, n: int) -> str:
        return [p for schema, p in self.prompts if schema == "worker_reply"][n]

    def turns(self) -> int:
        return len(self.store.all("SELECT * FROM turns WHERE kind='worker'"))

    def test_the_author_knows_what_the_project_always_checks(self):
        self.session.config["verify"]["commands"] = [["python", "-c", "print('siempre')"]]
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        self.assertIn("siempre", self.told(0))

    def test_who_takes_over_from_another_account_knows_there_is_work(self):
        self.agents({"match": "Task: a.*from human", "write": {"b.txt": "1"}, "reply": reply()},
                    {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply(summary="hecho por el primero")})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        self.question("merge")
        first = self.store.find_task(self.store.last_run()["id"], "a")["session_account"]
        eng.broken[first] = "sin sesión"
        self.session.send("a", "falta b")
        self.wait(lambda: self.turns() == 2)
        self.assertIn("Another agent worked on this task before you", self.told(1))
        self.assertIn("hecho por el primero", self.told(1))

    def test_after_a_pause_it_is_told_to_go_on(self):
        self.agents({"match": "Task: a \\(continued.*finish the whole task", "write": {"b.txt": "2"}, "reply": reply()},
                    {"match": "Task: a \\(continued", "reply": reply()},
                    {"match": "Task: a", "write": {"a.txt": "1"}, "sleep": 60, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        self.wait(lambda: self.store.find_task(self.store.last_run()["id"], "a")["session_id"])
        time.sleep(0.5)
        self.session.pause()
        self.wait(lambda: not self.store.supervisor_alive() or not eng.jobs, timeout=15)
        eng.end()
        self.session.resume()
        self.question("merge")
        self.assertEqual(self.on_branch("b.txt"), "2")

    def test_who_is_woken_knows_which_files_changed_meanwhile(self):
        self.agents({"match": "Task: a \\(continued", "reply": reply()},
                    {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()},
                    {"match": "Task: b", "write": {"b.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.txt"]), task("b", scope=["b.txt"], after=["a"])))
        self.start_engine()
        self.question("merge")
        self.session.send("a", "mira otra vez")
        self.wait(lambda: self.turns() == 3)
        self.assertRegex(self.told(2), r"since your last turn.*b\.txt")

    def test_a_conflict_on_waking_is_told_and_belongs_to_nobody_else(self):
        """The person comments on work that waits for approval, and the rest has changed the same file since."""
        self.agents({"match": "Task: a \\(continued.*conflict markers.*c\\.txt", "write": {"c.txt": "a y b\n"}, "reply": reply()},
                    {"match": "Task: a", "write": {"c.txt": "a\n"}, "reply": reply()})
        self.session.start("x", level="L0", plan=plan(task("a", scope=["c.txt"])))
        self.start_engine()
        question = self.question("delivery")
        tree = self.store.last_run()["worktree"]
        with open(f"{tree}/c.txt", "w") as c, open(f"{tree}/z.txt", "w") as z:
            c.write("b\n")
            z.write("de b\n")
        git.commit_all(tree, "b")
        self.session.answer("con lo de b", question["id"])
        self.question("delivery")
        self.session.answer("ok")
        self.question("merge")
        self.assertEqual((self.on_branch("c.txt"), self.on_branch("z.txt")), ("a y b\n", "de b\n"))

    def test_finished_work_that_is_not_in_the_folder_is_not_said_to_be(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply(summary="listo a")},
                    {"match": "Task: b.*NUEVO", "write": {"b.txt": "1"}, "reply": reply()},
                    {"match": "Task: b", "sleep": 2, "fail": "429 too many requests"})
        self.session.start("x", plan=plan(task("a", scope=["a.txt"]), task("b", scope=["b.txt"])))
        self.start_engine()
        self.wait(lambda: sum("Task: b\n" in p for _, p in self.prompts) == 2)
        self.assertIn("a (not in your folder yet): listo a", [p for _, p in self.prompts if "Task: b\n" in p][1])


class Answers(TeamTest):
    def turns(self) -> int:
        return len(self.store.all("SELECT * FROM turns WHERE kind='worker'"))

    def test_an_answer_that_cannot_be_read_is_asked_again_once(self):
        for bad in ("Ahora voy a ejecutar las pruebas.", {"status": "in_progress", "summary": "a medias"}):
            with self.subTest(bad):
                self.agents({"match": "not the JSON object", "write": {"b.txt": "2"}, "reply": reply()},
                            {"match": "Task: a", "write": {"a.txt": "1"}, "reply": bad})
                self.session.start("x", plan=plan(task("a")))
                eng = self.start_engine()
                self.question("merge")
                self.assertEqual(self.on_branch("b.txt"), "2")
                self.session.stop()
                eng.end()
                for used in self.tmp.glob("script.json.*"):
                    used.unlink()

    def test_an_agent_that_never_answers_well_does_not_block_its_work(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": "he terminado"})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.assertIn("he terminado", self.question("merge")["text"])
        self.assertEqual(self.turns(), 2)

    def test_a_question_without_its_field_still_reaches_the_person(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply("question", summary="¿Con IVA o sin IVA?")})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.assertIn("IVA", self.question("worker")["text"])

    def test_a_request_to_the_person_is_a_question(self):
        self.agents({"match": "answer from human: azul", "write": {"a.txt": "azul"}, "reply": reply()},
                    {"match": "Task: a", "reply": reply("waiting", messages=[{"to": "human", "type": "request", "text": "¿Color?"}])})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.assertIn("¿Color?", self.question("worker")["text"])
        self.session.answer("azul")
        self.question("merge")

    def waits_for(self, to: str, *others: dict) -> None:
        """`a` waits for somebody who cannot answer, while `b` is busy for a long time."""
        self.agents({"match": "Nobody can answer", "write": {"a.txt": "1"}, "reply": reply()},
                    {"match": "Task: a", "reply": reply("waiting", messages=[{"to": to, "type": "request", "text": "¿puerto?"}] if to else [])},
                    {"match": "Task: b", "sleep": 60, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.txt"]), task("b", scope=["b.txt"]), *others))
        self.start_engine()
        self.wait(lambda: self.status("a") == "done", timeout=20)
        self.assertEqual(self.status("b"), "running")

    def test_nobody_waits_for_nothing(self):
        self.waits_for("")

    def test_nobody_waits_for_a_name_that_does_not_exist(self):
        self.waits_for("nadie")

    def test_nobody_waits_for_a_task_that_needs_it(self):
        self.waits_for("c", task("c", scope=["c.txt"], after=["a"]))

    def test_an_agent_that_only_waits_does_not_spend_for_ever(self):
        self.agents({"match": "Task: a", "reply": reply("waiting", summary="espero")})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.assertIn("nadie puede contestarle", self.question("stalled")["text"])
        self.assertEqual(self.turns(), 4)

    def test_an_agent_that_only_asks_does_not_spend_for_ever_in_l3(self):
        self.agents({"match": "Task: a", "reply": reply("question", question={"text": "¿?", "options": []})})
        self.session.start("x", level="L3", plan=plan(task("a")))
        self.start_engine()
        self.wait(lambda: self.status("a") == "failed")
        self.assertEqual(self.turns(), 4)

    def test_corrections_never_go_to_who_cannot_change_files(self):
        self.agents({"match": "Task: ajustes", "write": {"a.txt": "2"}, "reply": reply()},
                    {"match": "Task: mirar", "reply": reply(summary="visto")},
                    {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("mirar", role="research"), task("a", after=["mirar"])))
        self.start_engine()
        run = self.store.run(self.store.last_run()["id"])
        self.question("merge")
        self.store.execute("UPDATE tasks SET status='failed' WHERE key='a'")
        self.session.answer("ponlo en 2")
        self.wait(lambda: self.store.find_task(run["id"], "ajustes"))
        self.assertEqual(mail.delivered(self.store, run["id"], "mirar") + mail.pending(self.store, run["id"], "mirar"), [])


if __name__ == "__main__":
    unittest.main()
