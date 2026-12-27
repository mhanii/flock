"""What only fails when several features work together: profiles, planning again, learning and the checks."""
from __future__ import annotations

import unittest

from flock.common import config, git
from flock.control import lessons
from tests.helpers import TeamTest, plan, reply, task
from tests.test_lessons import ASKED, BLUE, GREEN, RULE, learns
from tests.test_replan import HALFWAY, NEW, OLD, agreed, ask


class Replanned(TeamTest):
    def plans(self) -> int:
        return self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='plan'")["n"]

    def test_a_review_halfway_ends_before_the_new_plan(self):
        """Stopping it would send its task to be checked again, and that review would be stopped too, for ever."""
        self.session.config["critic"]["mode"] = "task"
        self.agents({"match": HALFWAY, "reply": agreed(NEW, task("api", scope=["api.txt"]))},
                    {"match": "You review a change", "sleep": 1.5, "reply": {"verdict": "PASS", "summary": "bien", "issues": []}},
                    {"match": "Task: api(?s:.*)-> int", "write": {"api.txt": "1"}, "reply": reply()},
                    {"match": "Task: api", "sleep": 1, "reply": ask()},
                    {"match": "Task: web", "write": {"web.txt": "1"}, "reply": reply()})
        self.session.start("una tienda", plan=agreed(OLD, task("api", scope=["api.txt"]), task("web", scope=["web.txt"])), level="L2")
        self.start_engine()
        self.wait(lambda: self.plans(), timeout=20, what="the new plan")
        self.question("merge")
        cut = self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='review' AND outcome='interrupted'")["n"]
        self.assertEqual((cut, self.plans(), self.status("web")), (0, 1, "done"))

    def test_a_kind_that_the_settings_no_longer_have(self):
        """The planner is told to copy word for word what does not change, and copying it was not a valid plan."""
        old = [task("api", scope=["a.txt"]), task("web", scope=["w.txt"], after=["api"], kind="frontend")]
        same = [old[0], {**old[1], "kind": "general"}]
        self.agents({"match": f'{HALFWAY}(?s:.*)"kind": "frontend"', "reply": agreed(NEW, *old)}, {"match": HALFWAY, "reply": agreed(NEW, *same)},
                    {"match": "Task: api", "reply": ask()})
        self.session.start("una tienda", plan=agreed(OLD, *old), level="L1")
        self.session.config["kinds"]["frontend"] = False
        self.start_engine()
        text = self.wait(lambda: next((q["text"] for q in self.store.all("SELECT * FROM messages WHERE type='question'")), None))
        self.assertIn("se rehace el plan", text)
        self.assertNotIn("cambia lo que se pide", text, "nothing changed for anybody")

    def test_the_limit_of_tasks_leaves_room_for_those_there_are(self):
        self.session.config["limits"]["max_tasks"] = 2
        three = [task(k, scope=[f"{k}.txt"]) for k in ("api", "web", "extra")]
        self.agents({"match": f"Never more than 3(?s:.*){HALFWAY}", "reply": agreed(NEW, *three)}, {"match": HALFWAY, "reply": agreed(NEW, *three)},
                    {"match": "-> int", "reply": reply()}, {"match": "Task: api", "reply": ask()}, {"match": "Task:", "sleep": 20, "reply": reply()})
        self.session.start("una tienda", plan=agreed(OLD, *three[:2]), level="L1")
        self.session.spawn(three[2])
        self.start_engine()
        text = self.wait(lambda: next((q["text"] for q in self.store.all("SELECT * FROM messages WHERE type='question'")), None))
        self.assertIn("se rehace el plan", text)
        self.assertEqual(self.plans(), 1)

    def test_instructions_that_disappear_do_not_lose_a_job_halfway(self):
        own = self.repo / "own.md"
        own.write_text("- Mine.\n", encoding="utf-8")
        self.session.config["instructions"]["planner"] = str(own)
        self.agents({"match": "Task: api", "reply": ask()})
        run_id = self.session.start("una tienda", plan=agreed(OLD, task("api")), level="L2")
        own.unlink()
        self.start_engine()
        self.wait(lambda: self.store.run(run_id)["status"] == "failed" or self.store.one("SELECT 1 x FROM messages WHERE kind='stalled'"))
        self.assertEqual(self.store.run(run_id)["status"], "running")
        self.assertIn("own.md", self.question("stalled")["text"])


class Limit(unittest.TestCase):
    def test_times_that_a_plan_is_made_again(self):
        for value, good in ((0, True), (3, True), (-1, False), (2.5, False), (float("inf"), False), (True, False), ("3", False)):
            found = config.validate(config.merge(config.DEFAULTS, {"limits": {"max_replans": value}}))
            self.assertEqual(len(found), 0 if good else 1, f"{value}: {found}")


class Learned(TeamTest):
    def test_with_other_prefixes_in_the_diffs_of_git(self):
        """`diff.mnemonicPrefix` of the person: c/web.css and w/web.css were two different files."""
        git.run(self.repo, "config", "diff.mnemonicPrefix", "true")
        self.agents(learns({**RULE, "check": {**RULE["check"], "files": "web.css"}}), {"match": "Task: web", "write": {"web.css": BLUE}, "reply": reply()})
        self.session.start("una web", plan=plan(task("web")))
        self.start_engine()
        self.question("merge")
        self.wait(lambda: not self.store.supervisor_alive())
        self.session.answer("fusionar")
        self.start_engine()
        self.wait(lambda: self.store.last_run()["status"] == "merged" and not self.store.supervisor_alive())
        (self.repo / "web.css").write_text(GREEN)
        self.assertTrue(lessons.ask_now(self.store))
        self.start_engine()
        self.assertIn("La comprueba el código", self.question("lesson")["text"])

    def test_no_prompt_of_a_job_supposes_that_it_is_code(self):
        from flock.control import replan
        for text in (lessons.RUBRIC, replan.RULES):
            self.assertNotRegex(text.lower(), r"\bcod(e|ing)\b")


if __name__ == "__main__":
    unittest.main()
