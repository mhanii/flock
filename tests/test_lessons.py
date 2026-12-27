"""What the person corrects once is not repeated by the next jobs."""
from __future__ import annotations

from pathlib import Path
import time
import unittest

from flock.common import git
from flock.control import lessons, mail
from flock.verify import lessons as checks
from tests.helpers import TeamTest, plan, reply, task

BLUE, GREEN = "a { color: blue }\n", "a { color: green }\n"
RULE = {"rule": "Nada de azul en los estilos", "why": "Dijo: nada de azul", "check": {"pattern": r"\bblue\b", "files": "*.css"}, "replaces": None}
ASKED = "You find out what the person had to correct"


def learns(*rules: dict) -> dict:
    return {"match": ASKED, "reply": {"rules": list(rules)}}


class Lessons(TeamTest):
    def job(self, goal="una web"):
        self.session.start(goal, plan=plan(task("web")))
        self.start_engine()

    def say(self, text: str, message_id: str | None = None):
        """Like the commands of the person: the supervisor rests while a job waits for them, and their answer starts it again."""
        self.wait(lambda: not self.store.supervisor_alive(), what="the supervisor to rest")
        self.session.answer(text, message_id)
        self.start_engine()

    def learning_ends(self):
        self.wait(lambda: not lessons.due(self.store) and not self.store.supervisor_alive(), what="the end of the learning")

    def corrected_job(self, *rules: dict):
        """The agent writes blue, the person says no, it writes green and they merge it."""
        self.agents(learns(*rules), {"match": "nada de azul", "write": {"web.css": GREEN}, "reply": reply()},
                    {"match": "Task: web", "write": {"web.css": BLUE}, "reply": reply()})
        self.job()
        first = self.question("merge")
        self.say("web: nada de azul", first["id"])
        self.wait(lambda: any(q["kind"] == "merge" and q["id"] != first["id"] for q in mail.open_questions(self.store)))
        self.say("fusionar")
        self.learning_ends()

    def turns(self, kind: str) -> int:
        return self.store.one("SELECT COUNT(*) n FROM turns WHERE kind=?", kind)["n"]

    # ---------------------------------------------------------------- the promise
    def test_the_same_request_does_not_make_the_same_mistake_again(self):
        self.corrected_job(RULE)
        asked = self.question("lesson")
        self.assertIn("Nada de azul", asked["text"])
        self.assertIn("La comprueba el código", asked["text"])
        self.session.answer("guardar")
        (self.repo / "web.css").unlink()
        git.commit_all(self.repo, "desde cero")
        # An agent that reads the rule and ignores it: only the check can stop it.
        self.agents({"match": "did not pass this check.*Nada de azul", "write": {"web.css": GREEN}, "reply": reply()},
                    {"match": "Task: web.*corrected this before.*Nada de azul", "write": {"web.css": BLUE}, "reply": reply()})
        self.job()
        self.question("merge")
        self.assertEqual(self.on_branch("web.css"), GREEN)
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM gates WHERE gate='lessons' AND verdict='FAIL'")["n"], 1)

    def test_without_a_yes_nothing_is_saved_and_the_mistake_comes_back(self):
        self.corrected_job(RULE)
        self.session.answer("no guardar")
        self.assertEqual(lessons.read(self.store), [])
        (self.repo / "web.css").unlink()
        git.commit_all(self.repo, "desde cero")
        self.agents({"match": "corrected this before", "write": {"web.css": GREEN}, "reply": reply()},
                    {"match": "Task: web", "write": {"web.css": BLUE}, "reply": reply()})
        self.job()
        self.question("merge")
        self.assertEqual(self.on_branch("web.css"), BLUE)

    def test_a_job_without_corrections_calls_no_model(self):
        self.agents(learns(RULE))
        self.job()
        self.question("merge")
        self.say("fusionar")
        self.learning_ends()
        self.assertEqual(self.turns("learn"), 0)
        self.assertEqual(mail.open_questions(self.store), [])

    def test_the_planner_knows_the_rules(self):
        lessons.add(self.store, RULE)
        self.agents({"match": "You plan work.*corrected this before.*Nada de azul", "reply": plan(task("con-reglas"))}, {"match": "You plan work", "reply": plan(task("sin"))})
        self.session.start("una web", size="full")
        self.start_engine()
        self.assertIn("con-reglas", self.question("plan")["text"])

    # ---------------------------------------------------------------- changes by hand
    def test_what_the_person_changes_by_hand_is_a_correction(self):
        self.agents(learns(RULE), {"match": "Task: web", "write": {"web.css": BLUE}, "reply": reply()})
        self.job()
        self.question("merge")
        self.say("fusionar")
        self.learning_ends()
        with self.assertRaises(ValueError):
            self.session.learn_now()
        (self.repo / "web.css").write_text(GREEN)
        status = git.out(self.repo, "status", "--porcelain")
        self.assertTrue(lessons.ask_now(self.store))
        self.start_engine()
        self.assertIn("La comprueba el código", self.question("lesson")["text"])
        self.assertEqual(git.out(self.repo, "status", "--porcelain"), status, "their folder and their index are not touched")

    def test_changes_by_hand_are_seen_when_the_next_job_closes(self):
        self.agents(learns(RULE), {"match": "Task: web", "write": {"web.css": BLUE}, "reply": reply()})
        self.job()
        self.question("merge")
        self.say("fusionar")
        self.learning_ends()
        (self.repo / "web.css").write_text(GREEN)
        git.commit_all(self.repo, "a mano")
        self.session.start("otra cosa", plan=plan(task("otra")))
        self.start_engine()
        self.question("merge")
        self.say("fusionar")
        self.assertIn("La comprueba el código", self.question("lesson")["text"])

    def test_a_password_written_by_hand_reaches_no_model(self):
        self.agents({"match": "Task: web", "write": {"web.css": BLUE}, "reply": reply()})
        self.job()
        self.question("merge")
        self.say("fusionar")
        self.learning_ends()
        (self.repo / "web.css").write_text("key = AKIA" + "Q3EXAMPLE7XYZ2LM"[:16] + "\n")
        self.assertFalse(lessons.ask_now(self.store))

    # ---------------------------------------------------------------- the check
    def test_a_check_that_does_not_tell_right_from_wrong_is_only_a_sentence(self):
        wrong, right = [("a.css", 1, BLUE.strip())], [("a.css", 1, GREEN.strip())]
        proven = lambda pattern, files="*.css": lessons._proven({"pattern": pattern, "files": files}, wrong, right)
        self.assertTrue(proven("blue"))
        self.assertTrue(proven("blue", "*.html, *.css"))
        for bad in ("color", "red", "(", ""):
            self.assertIsNone(proven(bad), bad)
        self.assertIsNone(proven("blue", "*.html"))

    def test_a_pattern_that_never_ends_blames_nobody(self):
        from unittest import mock
        (self.repo / "a.txt").write_text("a" * 60 + "!\n")
        rule = {"id": 1, "rule": "x", "why": "y", "check": {"pattern": "(a+)+$", "files": "*"}}
        began = time.time()
        with mock.patch.object(checks, "SECONDS", 1):
            res = checks.check([rule], self.repo, "HEAD")
        self.assertEqual(res["verdict"], "ESCALATE")
        self.assertLess(time.time() - began, 15)

    def test_who_insists_is_let_through_and_the_person_knows(self):
        lessons.add(self.store, RULE)
        self.agents({"match": "Task: web", "write": {"web.css": BLUE}, "reply": reply()})
        self.job("una web azul")
        text = self.question("merge")["text"]
        self.assertIn("No cumple una regla aprendida, y su autor insiste: Nada de azul", text)
        self.assertEqual(self.turns("worker"), 1 + lessons.STRIKES)

    def test_rejected_lines(self):
        old = "uno\n-- dos\ntres\n"
        (self.repo / "x.sql").write_text(old)
        base = git.commit_all(self.repo, "a")
        (self.repo / "x.sql").write_text("uno\n++ dos\ntres\ncuatro\n")
        git.commit_all(self.repo, "b")
        self.assertEqual(lessons._rejected(lessons._diff(self.repo, base, "HEAD")), [("x.sql", 2, "-- dos")])

    # ---------------------------------------------------------------- the person decides
    def test_other_words_are_shown_again_before_saving(self):
        self.corrected_job(RULE)
        self.session.answer("solo verdes suaves en los estilos")
        self.assertEqual(lessons.read(self.store), [])
        self.assertIn("solo verdes suaves", self.question("lesson")["text"])
        self.session.answer("ok")
        saved = lessons.read(self.store)
        self.assertEqual([(r["rule"], r["check"]) for r in saved], [("solo verdes suaves en los estilos", None)])

    def test_a_proposal_does_not_get_in_the_way_of_the_open_job(self):
        self.corrected_job(RULE)
        self.job("otra")
        self.question("merge")
        self.say("fusionar")
        self.wait(lambda: self.store.last_run()["status"] == "merged")
        self.assertEqual(lessons.read(self.store), [])
        self.assertEqual([q["kind"] for q in mail.open_questions(self.store)], ["lesson"])

    def test_few_rules(self):
        for n in range(lessons.MOST):
            lessons.add(self.store, {**RULE, "rule": f"regla {n}"})
        self.corrected_job(RULE)
        with self.assertRaises(ValueError):
            self.session.answer("guardar")
        self.assertEqual(len(mail.open_questions(self.store)), 1, "it is still there to be answered")
        lessons.remove(self.store, 1)
        self.session.answer("guardar")
        self.assertEqual([r["id"] for r in lessons.read(self.store)], list(range(2, lessons.MOST + 2)))
        lessons.add(self.store, {**RULE, "rule": "mejor así", "replaces": 5})
        self.assertNotIn(5, [r["id"] for r in lessons.read(self.store)])
        self.assertEqual(len(lessons.read(self.store)), lessons.MOST)

    def test_a_failure_is_told_once_and_can_be_tried_again(self):
        self.corrected_job()
        self.assertEqual(mail.open_questions(self.store), [])
        self.agents({"match": ASKED, "reply": {"rules": "no"}})
        self.assertTrue(lessons.ask_now(self.store))
        self.start_engine()
        self.learning_ends()
        self.assertEqual(sum("No he podido aprender" in e for e in self.events("learn")), 1)

    def test_it_can_be_turned_off(self):
        self.session.config["context"]["learn"] = False
        self.corrected_job(RULE)
        self.assertEqual(self.turns("learn"), 0)
        self.assertFalse(self.session.learning())


if __name__ == "__main__":
    unittest.main()
